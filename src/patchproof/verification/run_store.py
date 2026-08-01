"""Durable local start and terminal records for Phase 1 verification runs.

This module deliberately does not own execution. A caller or the injected invocation service
creates a durable run, invokes the bounded execution path, and then records one orderly completed
or failed transition. Writable handles now require one root-exclusive local writer
lease; incremental checkpoints, process-crash recovery, resume, migration,
retention, and shared-writer coordination remain outside this bounded store.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import BaseModel, ValidationError, field_validator, model_validator

from patchproof.artifacts import ArtefactStoreError, ArtifactReference, LocalArtifactStore
from patchproof.sandbox.git import RepositoryAcquisitionAttempt
from patchproof.sandbox.models import (
    GitObjectId,
    NonEmptyString,
    PersistedModel,
    SchemaVersion,
    Sha256Digest,
    UtcDateTime,
    VerificationRun,
    VerificationRunStatus,
)
from patchproof.serialization import canonical_json_bytes, canonical_model_digest
from patchproof.verification._run_anchor import VerificationRunAnchorMixin
from patchproof.verification._run_evidence import VerificationEvidenceGraphMixin
from patchproof.verification._run_store_errors import (
    VerificationRunNotFoundError,
    VerificationRunStoreError,
)
from patchproof.verification.failures import (
    RepositoryAcquisitionFailureRecord,
    VerificationRunFailureKind,
    normalize_verification_run_failure_kind,
)
from patchproof.verification.original_tests import (
    OriginalTestRunFailureKind,
    PairedOriginalTestEvidence,
)
from patchproof.verification.run_records import (
    OriginalTestHarnessConfiguration,
    VerificationInputIdentity,
    VerificationRunConstructionError,
    VerificationRunCreation,
)

_PRODUCER = "patchproof.verification-run-store@1"
_INVOCATION_PRODUCER = "patchproof.verification-invocation@1"
_STORE_RECORD_VERSION: Final[Literal["verification-run-store-v1"]] = "verification-run-store-v1"
_MANIFEST_VERSION: Final[Literal["verification-run-artifact-roots-v1"]] = (
    "verification-run-artifact-roots-v1"
)
_CANONICALIZATION_VERSION: Final[Literal["canonical-json-v1"]] = "canonical-json-v1"
_MAX_JSON_RECORD_BYTES = 16 * 1024 * 1024
_MAX_RUN_ID_LENGTH = 255

EvidenceRootKind = Literal[
    "original_test_batch",
    "original_test_attempt",
    "repository_acquisition_failure",
]
EvidenceCoverage = Literal[
    "complete_original_test_batch",
    "partial_original_test_attempt",
    "repository_acquisition_failure",
    "no_durable_original_test_index",
]


class VerificationRunStartRecord(PersistedModel):
    """Atomic discovery anchor for the three canonical construction records."""

    schema_version: SchemaVersion
    record_version: Literal["verification-run-store-v1"]
    canonicalization_version: Literal["canonical-json-v1"]
    verification_run_id: str
    harness_configuration_record: ArtifactReference
    verification_input_record: ArtifactReference
    running_run_record: ArtifactReference

    @field_validator("verification_run_id")
    @classmethod
    def validate_run_id(cls, value: str) -> str:
        _validate_run_id(value)
        return value


class VerificationRunEvidenceRoot(PersistedModel):
    """One durable execution/acquisition index from which child evidence is reachable."""

    kind: EvidenceRootKind
    record: ArtifactReference


class VerificationRunArtifactManifest(PersistedModel):
    """Bounded root manifest for one orderly Phase 1 finalization.

    This is intentionally a root index, not a complete flat inventory.  The
    original-test batch/attempt or acquisition-failure record retains transitive references.
    """

    schema_version: SchemaVersion
    manifest_version: Literal["verification-run-artifact-roots-v1"]
    canonicalization_version: Literal["canonical-json-v1"]
    created_at: UtcDateTime
    verification_run_id: str
    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    candidate_id: NonEmptyString
    base_commit: GitObjectId
    patch_hash: Sha256Digest
    evidence_coverage: EvidenceCoverage
    evidence_root: VerificationRunEvidenceRoot | None
    construction_records: tuple[ArtifactReference, ArtifactReference, ArtifactReference]
    execution_ids: tuple[NonEmptyString, ...]
    test_result_ids: tuple[NonEmptyString, ...]
    failure_kind: VerificationRunFailureKind | None = None

    @field_validator("verification_run_id")
    @classmethod
    def validate_run_id(cls, value: str) -> str:
        _validate_run_id(value)
        return value

    @model_validator(mode="after")
    def validate_coverage(self) -> Self:
        if self.evidence_coverage == "no_durable_original_test_index":
            if self.evidence_root is not None:
                raise ValueError("unindexed evidence cannot declare an evidence root")
        elif self.evidence_root is None:
            raise ValueError("indexed evidence requires an evidence root")
        elif (
            self.evidence_coverage == "complete_original_test_batch"
            and self.evidence_root.kind != "original_test_batch"
        ):
            raise ValueError("complete original-test evidence requires a batch root")
        elif (
            self.evidence_coverage == "partial_original_test_attempt"
            and self.evidence_root.kind != "original_test_attempt"
        ):
            raise ValueError("partial original-test evidence requires an attempt root")
        elif (
            self.evidence_coverage == "repository_acquisition_failure"
            and self.evidence_root.kind != "repository_acquisition_failure"
        ):
            raise ValueError("repository-acquisition evidence requires its failure root")
        if self.failure_kind is None and self.evidence_coverage != "complete_original_test_batch":
            raise ValueError("non-complete evidence requires a failure kind")
        if (
            self.evidence_coverage == "repository_acquisition_failure"
            and self.failure_kind is not VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED
        ):
            raise ValueError(
                "repository-acquisition evidence requires repository acquisition failure"
            )
        if len(self.execution_ids) != len(set(self.execution_ids)):
            raise ValueError("manifest execution IDs must be unique")
        if len(self.test_result_ids) != len(set(self.test_result_ids)):
            raise ValueError("manifest test-result IDs must be unique")
        if set(self.execution_ids).intersection(self.test_result_ids):
            raise ValueError("manifest execution and test-result ID namespaces must be disjoint")
        return self


class VerificationRunFinalizationRecord(PersistedModel):
    """Atomic terminal commit marker referring to already durable records."""

    schema_version: SchemaVersion
    record_version: Literal["verification-run-store-v1"]
    canonicalization_version: Literal["canonical-json-v1"]
    finalized_at: UtcDateTime
    verification_run_id: str
    start_record_hash: Sha256Digest
    artifact_manifest_record: ArtifactReference
    terminal_run_record: ArtifactReference

    @field_validator("verification_run_id")
    @classmethod
    def validate_run_id(cls, value: str) -> str:
        _validate_run_id(value)
        return value


@dataclass(frozen=True, slots=True)
class StoredVerificationRun:
    """Strictly reloaded durable state for one verification invocation."""

    start: VerificationRunStartRecord
    creation: VerificationRunCreation
    start_record_hash: str
    finalization: VerificationRunFinalizationRecord | None = None
    artifact_manifest: VerificationRunArtifactManifest | None = None
    terminal_run: VerificationRun | None = None

    @property
    def current_run(self) -> VerificationRun:
        """Return the terminal snapshot when present, otherwise the running one."""

        return self.terminal_run or self.creation.verification_run


class LocalVerificationRunStore(
    VerificationEvidenceGraphMixin,
    VerificationRunAnchorMixin,
):
    """Persist bounded run anchors beside an existing local artefact store.

    One writable local handle holds a fail-fast process lease across the complete
    root. Read-only handles never create layout. Atomic no-replace publication
    prevents torn anchors but does not provide shared-writer or recovery semantics.
    """

    def __init__(self, artifact_store: LocalArtifactStore) -> None:
        if not isinstance(artifact_store, LocalArtifactStore):
            raise TypeError("artifact_store must be a LocalArtifactStore")
        self._artifacts = artifact_store
        self._root = artifact_store.root
        self._runs_root = self._root / "verification-runs"
        operation = self.writer_operation if artifact_store.writable else self.read_operation
        with operation():
            self._validate_owner_directory(self._root, label="artefact store root")
            if artifact_store.writable:
                self._ensure_owner_directory(
                    self._runs_root,
                    label="verification-run directory",
                )
            else:
                self._validate_owner_directory(
                    self._runs_root,
                    label="verification-run directory",
                )
            self._root_identity = self._directory_identity(
                self._root,
                label="artefact store root",
            )
            self._runs_root_identity = self._directory_identity(
                self._runs_root,
                label="verification-run directory",
            )

    @contextmanager
    def read_operation(self) -> Iterator[None]:
        """Keep the backing artefact session open for one complete run read."""

        stack = ExitStack()
        try:
            stack.enter_context(self._artifacts.read_operation())
        except ArtefactStoreError as error:
            raise VerificationRunStoreError(
                "verification-run access requires an open artefact-store session"
            ) from error
        with stack:
            yield

    @contextmanager
    def writer_operation(self) -> Iterator[None]:
        """Retain the root writer lease for one complete lifecycle mutation."""

        stack = ExitStack()
        try:
            stack.enter_context(self._artifacts.writer_operation())
        except ArtefactStoreError as error:
            raise VerificationRunStoreError(
                "verification-run mutation requires the active artefact-root writer lease"
            ) from error
        with stack:
            yield

    def assert_writer(self) -> None:
        """Require active root-wide writer authority for every mutation."""

        try:
            self._artifacts.assert_writer()
        except ArtefactStoreError as error:
            raise VerificationRunStoreError(
                "verification-run mutation requires the active artefact-root writer lease"
            ) from error

    def create(self, creation: VerificationRunCreation) -> StoredVerificationRun:
        """Durably publish the canonical construction records and start anchor."""

        return self._create(creation, require_absent=False)

    def create_new(self, creation: VerificationRunCreation) -> StoredVerificationRun:
        """Create a fresh run, rejecting every pre-existing lifecycle anchor."""

        return self._create(creation, require_absent=True)

    def _create(
        self,
        creation: VerificationRunCreation,
        *,
        require_absent: bool,
    ) -> StoredVerificationRun:
        """Publish one validated start bundle under the selected replay policy."""

        with self.writer_operation():
            return self._create_with_writer(creation, require_absent=require_absent)

    def _create_with_writer(
        self,
        creation: VerificationRunCreation,
        *,
        require_absent: bool,
    ) -> StoredVerificationRun:
        canonical_creation = _revalidate_creation(creation)
        run = canonical_creation.verification_run
        _validate_run_id(run.verification_run_id)
        run_directory = self._run_directory(run.verification_run_id)
        self._ensure_run_directory(run_directory)

        existing = self._try_load(run.verification_run_id)
        if existing is not None:
            if require_absent:
                raise VerificationRunStoreError(
                    "verification run ID already has a durable start record"
                )
            if existing.creation == canonical_creation:
                return existing
            raise VerificationRunStoreError(
                "verification run ID already belongs to different construction records"
            )

        run_key = run_directory.name
        configuration_reference = self._put_model(
            canonical_creation.harness_configuration,
            logical_name=f"verification-runs/{run_key}/harness-configuration.json",
        )
        input_reference = self._put_model(
            canonical_creation.verification_input,
            logical_name=f"verification-runs/{run_key}/verification-input.json",
        )
        running_reference = self._put_model(
            canonical_creation.verification_run,
            logical_name=f"verification-runs/{run_key}/run-start.json",
        )
        start = VerificationRunStartRecord(
            schema_version="1",
            record_version=_STORE_RECORD_VERSION,
            canonicalization_version=_CANONICALIZATION_VERSION,
            verification_run_id=run.verification_run_id,
            harness_configuration_record=configuration_reference,
            verification_input_record=input_reference,
            running_run_record=running_reference,
        )
        self._publish_anchor(run_directory / "start.json", canonical_json_bytes(start))
        return self.load(run.verification_run_id)

    def load(self, verification_run_id: str) -> StoredVerificationRun:
        """Reload authoritative lifecycle state and its indexed evidence graph."""

        with self.read_operation():
            _validate_run_id(verification_run_id)
            loaded = self._try_load(verification_run_id)
            if loaded is None:
                raise VerificationRunNotFoundError(
                    "verification run does not have a durable start record"
                )
            return loaded

    def persist_acquisition_failure(
        self,
        verification_run_id: str,
        *,
        attempt: RepositoryAcquisitionAttempt,
        repository_spec_hash: str,
        created_at: datetime,
    ) -> ArtifactReference:
        """Persist and validate a run-bound failed repository-acquisition root.

        The immutable attempt is published before its wrapper.  A process failure
        between those writes can leave only an unreachable content-addressed blob;
        lifecycle discovery remains controlled by the later final anchor.
        """

        with self.writer_operation():
            return self._persist_acquisition_failure_with_writer(
                verification_run_id,
                attempt=attempt,
                repository_spec_hash=repository_spec_hash,
                created_at=created_at,
            )

    def _persist_acquisition_failure_with_writer(
        self,
        verification_run_id: str,
        *,
        attempt: RepositoryAcquisitionAttempt,
        repository_spec_hash: str,
        created_at: datetime,
    ) -> ArtifactReference:
        if not isinstance(attempt, RepositoryAcquisitionAttempt):
            raise TypeError("attempt must be a RepositoryAcquisitionAttempt")
        try:
            canonical_attempt = RepositoryAcquisitionAttempt.model_validate(
                attempt.model_dump(mode="python", warnings=False)
            )
        except (AttributeError, ValidationError) as error:
            raise VerificationRunStoreError(
                "repository acquisition attempt failed strict validation"
            ) from error
        if canonical_attempt != attempt:
            raise VerificationRunStoreError("repository acquisition attempt is not canonical")
        if canonical_attempt.terminal_state != "failed":
            raise VerificationRunStoreError(
                "repository acquisition failure root requires a failed attempt"
            )
        if canonical_attempt.repository_spec_hash != repository_spec_hash:
            raise VerificationRunStoreError(
                "repository acquisition attempt does not bind the repository specification"
            )

        stored = self.load(verification_run_id)
        if stored.finalization is not None:
            raise VerificationRunStoreError(
                "cannot persist acquisition failure for a finalized verification run"
            )
        running = stored.creation.verification_run
        if canonical_attempt.started_at < running.started_at:
            raise VerificationRunStoreError(
                "repository acquisition attempt precedes the verification run"
            )
        if not isinstance(created_at, datetime):
            raise TypeError("created_at must be a datetime")
        if created_at.tzinfo is None or created_at.utcoffset() != timedelta(0):
            raise ValueError("created_at must be timezone-aware UTC")
        if created_at < canonical_attempt.ended_at:
            raise ValueError("acquisition failure record cannot precede its attempt")

        run_key = self._run_directory(verification_run_id).name
        attempt_reference = self._put_invocation_model(
            canonical_attempt,
            logical_name=f"verification-runs/{run_key}/repository/acquisition-attempt.json",
        )
        failure = RepositoryAcquisitionFailureRecord(
            schema_version="1",
            record_version="repository-acquisition-failure-v1",
            canonicalization_version=_CANONICALIZATION_VERSION,
            created_at=created_at,
            verification_run_id=running.verification_run_id,
            task_id=running.task_id,
            task_manifest_hash=running.task_manifest_hash,
            candidate_id=running.candidate_id,
            base_commit=running.base_commit,
            patch_hash=running.patch_hash,
            repository_spec_hash=repository_spec_hash,
            acquisition_attempt_record=attempt_reference,
        )
        failure_reference = self._put_invocation_model(
            failure,
            logical_name=f"verification-runs/{run_key}/repository/acquisition-failure.json",
        )
        validated = self._load_repository_acquisition_failure(stored, failure_reference)
        if validated.failure != failure or validated.attempt != canonical_attempt:
            raise VerificationRunStoreError(
                "persisted repository acquisition failure changed during validation"
            )
        return failure_reference

    def finalize_completed(
        self,
        verification_run_id: str,
        *,
        evidence: PairedOriginalTestEvidence,
        ended_at: datetime,
        execution_duration_ms: int,
    ) -> StoredVerificationRun:
        """Commit a completed lifecycle after validating its identity-bearing evidence graph."""

        with self.writer_operation():
            return self._finalize_completed_with_writer(
                verification_run_id,
                evidence=evidence,
                ended_at=ended_at,
                execution_duration_ms=execution_duration_ms,
            )

    def _finalize_completed_with_writer(
        self,
        verification_run_id: str,
        *,
        evidence: PairedOriginalTestEvidence,
        ended_at: datetime,
        execution_duration_ms: int,
    ) -> StoredVerificationRun:
        if not isinstance(evidence, PairedOriginalTestEvidence):
            raise TypeError("evidence must be PairedOriginalTestEvidence")
        _validate_terminal_timing(ended_at, execution_duration_ms)
        batch_reference = _revalidate_reference(evidence.batch_record, label="completed batch")
        stored = self.load(verification_run_id)
        if ended_at < stored.creation.verification_run.started_at:
            raise ValueError("terminal time must not precede the run start")
        (
            batch,
            execution_ids,
            test_result_ids,
            latest_evidence_at,
        ) = self._validate_completed_evidence(stored, evidence)
        if ended_at < latest_evidence_at:
            raise ValueError("terminal time must not precede completed evidence")
        if stored.finalization is not None:
            root = stored.artifact_manifest.evidence_root if stored.artifact_manifest else None
            if (
                stored.terminal_run is not None
                and stored.terminal_run.status is VerificationRunStatus.COMPLETED
                and stored.terminal_run.ended_at == ended_at
                and stored.terminal_run.execution_duration_ms == execution_duration_ms
                and root is not None
                and root.kind == "original_test_batch"
                and root.record == batch_reference
            ):
                return stored
            raise VerificationRunStoreError("verification run is already finalized differently")

        return self._finalize(
            stored,
            status=VerificationRunStatus.COMPLETED,
            ended_at=ended_at,
            execution_duration_ms=execution_duration_ms,
            evidence_coverage="complete_original_test_batch",
            evidence_root=VerificationRunEvidenceRoot(
                kind="original_test_batch",
                record=batch_reference,
            ),
            execution_ids=execution_ids,
            test_result_ids=test_result_ids,
            failure_kind=None,
            expected_root_record=batch,
        )

    def finalize_failed(
        self,
        verification_run_id: str,
        *,
        failure_kind: VerificationRunFailureKind | OriginalTestRunFailureKind,
        evidence_index: ArtifactReference | None,
        evidence_index_kind: EvidenceRootKind | None,
        ended_at: datetime,
        execution_duration_ms: int,
    ) -> StoredVerificationRun:
        """Commit a stable infrastructure failure with any durable evidence index."""

        with self.writer_operation():
            return self._finalize_failed_with_writer(
                verification_run_id,
                failure_kind=failure_kind,
                evidence_index=evidence_index,
                evidence_index_kind=evidence_index_kind,
                ended_at=ended_at,
                execution_duration_ms=execution_duration_ms,
            )

    def _finalize_failed_with_writer(
        self,
        verification_run_id: str,
        *,
        failure_kind: VerificationRunFailureKind | OriginalTestRunFailureKind,
        evidence_index: ArtifactReference | None,
        evidence_index_kind: EvidenceRootKind | None,
        ended_at: datetime,
        execution_duration_ms: int,
    ) -> StoredVerificationRun:
        normalized_failure_kind = normalize_verification_run_failure_kind(failure_kind)
        _validate_terminal_timing(ended_at, execution_duration_ms)
        if (evidence_index is None) != (evidence_index_kind is None):
            raise ValueError("failure evidence index and kind must be supplied together")
        if evidence_index_kind not in {
            None,
            "original_test_batch",
            "original_test_attempt",
            "repository_acquisition_failure",
        }:
            raise ValueError("failure evidence index kind is unsupported")
        if evidence_index is not None:
            evidence_index = _revalidate_reference(evidence_index, label="failure evidence index")

        stored = self.load(verification_run_id)
        if ended_at < stored.creation.verification_run.started_at:
            raise ValueError("terminal time must not precede the run start")
        if stored.finalization is not None:
            root = stored.artifact_manifest.evidence_root if stored.artifact_manifest else None
            if evidence_index is None:
                expected_root = None
            else:
                if evidence_index_kind is None:
                    raise AssertionError("validated failure evidence kind was lost")
                expected_root = VerificationRunEvidenceRoot(
                    kind=evidence_index_kind, record=evidence_index
                )
            if (
                stored.terminal_run is not None
                and stored.terminal_run.status is VerificationRunStatus.FAILED
                and stored.terminal_run.failure_reason == normalized_failure_kind.value
                and stored.terminal_run.ended_at == ended_at
                and stored.terminal_run.execution_duration_ms == execution_duration_ms
                and root == expected_root
            ):
                return stored
            raise VerificationRunStoreError("verification run is already finalized differently")

        evidence_root: VerificationRunEvidenceRoot | None = None
        execution_ids: tuple[str, ...] = ()
        test_result_ids: tuple[str, ...] = ()
        expected_root_record: PersistedModel | None = None
        if evidence_index is None:
            coverage: EvidenceCoverage = "no_durable_original_test_index"
        elif evidence_index_kind == "original_test_batch":
            if (
                normalized_failure_kind
                is not VerificationRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
            ):
                raise VerificationRunStoreError(
                    "a complete batch failure root requires control-workspace cleanup failure"
                )
            batch, execution_ids, test_result_ids, latest_evidence_at = self._load_batch_graph(
                stored, evidence_index, require_succeeded_attempt=True
            )
            if ended_at < latest_evidence_at:
                raise ValueError("terminal time must not precede batch evidence")
            expected_root_record = batch
            coverage = "complete_original_test_batch"
            evidence_root = VerificationRunEvidenceRoot(
                kind="original_test_batch", record=evidence_index
            )
        elif evidence_index_kind == "repository_acquisition_failure":
            if (
                normalized_failure_kind
                is not VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED
            ):
                raise VerificationRunStoreError(
                    "a repository acquisition root requires repository acquisition failure"
                )
            acquisition_failure = self._load_repository_acquisition_failure(
                stored,
                evidence_index,
            )
            if ended_at < acquisition_failure.latest_evidence_at:
                raise ValueError("terminal time must not precede repository acquisition evidence")
            expected_root_record = acquisition_failure.failure
            coverage = "repository_acquisition_failure"
            evidence_root = VerificationRunEvidenceRoot(
                kind="repository_acquisition_failure",
                record=evidence_index,
            )
        else:
            if evidence_index_kind != "original_test_attempt":
                raise AssertionError("validated failure evidence kind was lost")
            graph = self._load_attempt_graph(stored, evidence_index, require_succeeded=False)
            if ended_at < graph.latest_evidence_at:
                raise ValueError("terminal time must not precede attempt evidence")
            if graph.attempt.state == "failed":
                if graph.attempt.failure_kind != normalized_failure_kind.value:
                    raise VerificationRunStoreError(
                        "failed attempt kind does not match the run failure"
                    )
            elif (
                graph.attempt.state == "succeeded"
                and normalized_failure_kind
                is not VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED
            ):
                raise VerificationRunStoreError(
                    "a successful attempt root can index only evidence-integrity failure"
                )
            elif graph.attempt.state == "running" and graph.attempt.failure_kind is not None:
                raise VerificationRunStoreError(
                    "running fallback attempt unexpectedly carries a failure kind"
                )
            expected_root_record = graph.attempt
            execution_ids = graph.execution_ids
            test_result_ids = graph.test_result_ids
            coverage = "partial_original_test_attempt"
            evidence_root = VerificationRunEvidenceRoot(
                kind="original_test_attempt", record=evidence_index
            )

        return self._finalize(
            stored,
            status=VerificationRunStatus.FAILED,
            ended_at=ended_at,
            execution_duration_ms=execution_duration_ms,
            evidence_coverage=coverage,
            evidence_root=evidence_root,
            execution_ids=execution_ids,
            test_result_ids=test_result_ids,
            failure_kind=normalized_failure_kind,
            expected_root_record=expected_root_record,
        )

    def _try_load(self, verification_run_id: str) -> StoredVerificationRun | None:
        self._validate_roots()
        run_directory = self._run_directory(verification_run_id)
        try:
            run_directory.lstat()
        except FileNotFoundError:
            return None
        self._validate_owner_directory(run_directory, label="verification-run directory")

        start_bytes = self._try_read_anchor(run_directory / "start.json")
        if start_bytes is None:
            return None
        start = _parse_canonical_record(
            start_bytes, VerificationRunStartRecord, label="verification-run start anchor"
        )
        if start.verification_run_id != verification_run_id:
            raise VerificationRunStoreError("start anchor belongs to a different run ID")
        self._validate_start_reference_names(start, run_directory.name)
        configuration = self._read_model(
            start.harness_configuration_record,
            OriginalTestHarnessConfiguration,
            label="harness configuration record",
        )
        verification_input = self._read_model(
            start.verification_input_record,
            VerificationInputIdentity,
            label="verification input record",
        )
        running_run = self._read_model(
            start.running_run_record,
            VerificationRun,
            label="running verification-run record",
        )
        try:
            creation = VerificationRunCreation(
                harness_configuration=configuration,
                verification_input=verification_input,
                verification_run=running_run,
            )
        except VerificationRunConstructionError as error:
            raise VerificationRunStoreError("durable start records are inconsistent") from error
        start_hash = canonical_model_digest(start)

        final_bytes = self._try_read_anchor(run_directory / "final.json")
        if final_bytes is None:
            return StoredVerificationRun(
                start=start,
                creation=creation,
                start_record_hash=start_hash,
            )
        finalization = _parse_canonical_record(
            final_bytes,
            VerificationRunFinalizationRecord,
            label="verification-run final anchor",
        )
        if (
            finalization.verification_run_id != verification_run_id
            or finalization.start_record_hash != start_hash
        ):
            raise VerificationRunStoreError("final anchor does not bind the durable start record")
        self._validate_final_reference_names(finalization, run_directory.name)
        manifest = self._read_model(
            finalization.artifact_manifest_record,
            VerificationRunArtifactManifest,
            label="verification-run artifact manifest",
        )
        terminal = self._read_model(
            finalization.terminal_run_record,
            VerificationRun,
            label="terminal verification-run record",
        )
        self._validate_loaded_finalization(
            creation=creation,
            start=start,
            finalization=finalization,
            manifest=manifest,
            terminal=terminal,
        )
        self._validate_manifest_evidence(creation, manifest)
        return StoredVerificationRun(
            start=start,
            creation=creation,
            start_record_hash=start_hash,
            finalization=finalization,
            artifact_manifest=manifest,
            terminal_run=terminal,
        )

    def _finalize(
        self,
        stored: StoredVerificationRun,
        *,
        status: Literal[VerificationRunStatus.COMPLETED, VerificationRunStatus.FAILED],
        ended_at: datetime,
        execution_duration_ms: int,
        evidence_coverage: EvidenceCoverage,
        evidence_root: VerificationRunEvidenceRoot | None,
        execution_ids: tuple[str, ...],
        test_result_ids: tuple[str, ...],
        failure_kind: VerificationRunFailureKind | None,
        expected_root_record: PersistedModel | None,
    ) -> StoredVerificationRun:
        running = stored.creation.verification_run
        manifest = VerificationRunArtifactManifest(
            schema_version="1",
            manifest_version=_MANIFEST_VERSION,
            canonicalization_version=_CANONICALIZATION_VERSION,
            created_at=ended_at,
            verification_run_id=running.verification_run_id,
            task_id=running.task_id,
            task_manifest_hash=running.task_manifest_hash,
            candidate_id=running.candidate_id,
            base_commit=running.base_commit,
            patch_hash=running.patch_hash,
            evidence_coverage=evidence_coverage,
            evidence_root=evidence_root,
            construction_records=(
                stored.start.harness_configuration_record,
                stored.start.verification_input_record,
                stored.start.running_run_record,
            ),
            execution_ids=execution_ids,
            test_result_ids=test_result_ids,
            failure_kind=failure_kind,
        )
        run_directory = self._run_directory(running.verification_run_id)
        run_key = run_directory.name
        manifest_reference = self._put_model(
            manifest,
            logical_name=f"verification-runs/{run_key}/artifact-manifest.json",
        )
        terminal_payload = running.model_dump(mode="python", warnings=False)
        terminal_payload.update(
            status=status,
            ended_at=ended_at,
            execution_duration_ms=execution_duration_ms,
            failure_reason=None if failure_kind is None else failure_kind.value,
            execution_ids=execution_ids,
            test_result_ids=test_result_ids,
            artifact_manifest_ids=(manifest_reference.digest,),
        )
        try:
            terminal = VerificationRun.model_validate(terminal_payload)
        except ValidationError as error:
            raise VerificationRunStoreError("terminal lifecycle values are invalid") from error
        terminal_reference = self._put_model(
            terminal,
            logical_name=f"verification-runs/{run_key}/run-terminal.json",
        )
        finalization = VerificationRunFinalizationRecord(
            schema_version="1",
            record_version=_STORE_RECORD_VERSION,
            canonicalization_version=_CANONICALIZATION_VERSION,
            finalized_at=ended_at,
            verification_run_id=running.verification_run_id,
            start_record_hash=stored.start_record_hash,
            artifact_manifest_record=manifest_reference,
            terminal_run_record=terminal_reference,
        )
        if expected_root_record is not None and evidence_root is not None:
            observed = self._read_model(
                evidence_root.record,
                type(expected_root_record),
                label="finalization evidence root",
            )
            if observed != expected_root_record:
                raise VerificationRunStoreError("finalization evidence root changed before commit")
        self._publish_anchor(run_directory / "final.json", canonical_json_bytes(finalization))
        return self.load(running.verification_run_id)

    def _validate_manifest_evidence(
        self,
        creation: VerificationRunCreation,
        manifest: VerificationRunArtifactManifest,
    ) -> None:
        stored = StoredVerificationRun(
            start=VerificationRunStartRecord(
                schema_version="1",
                record_version=_STORE_RECORD_VERSION,
                canonicalization_version=_CANONICALIZATION_VERSION,
                verification_run_id=creation.verification_run.verification_run_id,
                harness_configuration_record=manifest.construction_records[0],
                verification_input_record=manifest.construction_records[1],
                running_run_record=manifest.construction_records[2],
            ),
            creation=creation,
            start_record_hash="",
        )
        root = manifest.evidence_root
        if root is None:
            if manifest.execution_ids or manifest.test_result_ids:
                raise VerificationRunStoreError("unindexed manifest claims child record IDs")
            return
        if root.kind == "original_test_batch":
            _batch, execution_ids, test_result_ids, latest_evidence_at = self._load_batch_graph(
                stored, root.record, require_succeeded_attempt=True
            )
            if (
                manifest.failure_kind is not None
                and manifest.failure_kind
                is not VerificationRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
            ):
                raise VerificationRunStoreError(
                    "failed batch root has an unsupported outer failure kind"
                )
        elif root.kind == "original_test_attempt":
            graph = self._load_attempt_graph(stored, root.record, require_succeeded=False)
            execution_ids = graph.execution_ids
            test_result_ids = graph.test_result_ids
            latest_evidence_at = graph.latest_evidence_at
            if graph.attempt.state == "failed":
                if (
                    manifest.failure_kind is None
                    or graph.attempt.failure_kind != manifest.failure_kind.value
                ):
                    raise VerificationRunStoreError(
                        "failed attempt root has an inconsistent outer failure kind"
                    )
            elif (
                graph.attempt.state == "succeeded"
                and manifest.failure_kind
                is not VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED
            ):
                raise VerificationRunStoreError(
                    "successful attempt root has an unsupported outer failure kind"
                )
        else:
            if (
                manifest.failure_kind
                is not VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED
            ):
                raise VerificationRunStoreError(
                    "repository acquisition root has an inconsistent outer failure kind"
                )
            acquisition_failure = self._load_repository_acquisition_failure(
                stored,
                root.record,
            )
            execution_ids = ()
            test_result_ids = ()
            latest_evidence_at = acquisition_failure.latest_evidence_at
        if execution_ids != manifest.execution_ids or test_result_ids != manifest.test_result_ids:
            raise VerificationRunStoreError("manifest child IDs do not match its evidence root")
        if manifest.created_at < latest_evidence_at:
            raise VerificationRunStoreError(
                "manifest time precedes evidence reachable from its root"
            )

    @staticmethod
    def _validate_loaded_finalization(
        *,
        creation: VerificationRunCreation,
        start: VerificationRunStartRecord,
        finalization: VerificationRunFinalizationRecord,
        manifest: VerificationRunArtifactManifest,
        terminal: VerificationRun,
    ) -> None:
        running = creation.verification_run
        try:
            _validate_terminal_timing(
                finalization.finalized_at,
                terminal.execution_duration_ms,
            )
        except (TypeError, ValueError) as error:
            raise VerificationRunStoreError("terminal lifecycle timing is invalid") from error
        if finalization.finalized_at != terminal.ended_at:
            raise VerificationRunStoreError("terminal time differs from finalization time")
        if finalization.finalized_at < running.started_at:
            raise VerificationRunStoreError("terminal time precedes the run start")
        if manifest.created_at != finalization.finalized_at:
            raise VerificationRunStoreError("manifest time differs from finalization time")
        if (
            manifest.verification_run_id != running.verification_run_id
            or manifest.task_id != running.task_id
            or manifest.task_manifest_hash != running.task_manifest_hash
            or manifest.candidate_id != running.candidate_id
            or manifest.base_commit != running.base_commit
            or manifest.patch_hash != running.patch_hash
            or manifest.construction_records
            != (
                start.harness_configuration_record,
                start.verification_input_record,
                start.running_run_record,
            )
        ):
            raise VerificationRunStoreError("artifact manifest does not bind to the start record")
        immutable_fields = (
            "schema_version",
            "created_at",
            "verification_run_id",
            "verification_input_identity_version",
            "verification_input_hash",
            "task_id",
            "task_manifest_hash",
            "candidate_id",
            "base_commit",
            "patch_hash",
            "verifier_source_revision",
            "verifier_source_dirty",
            "harness_configuration_identity_version",
            "harness_configuration_hash",
            "module_schedule",
            "risk_policy_version",
            "environment_image_digest",
            "sandbox_policy_version",
            "tool_versions",
            "random_seeds",
            "started_at",
            "source_agent_run_id",
            "experiment_run_id",
            "capability_warnings",
            "finding_ids",
            "risk_assessment_ids",
            "report_ids",
            "final_risk_assessment_id",
            "final_report_id",
            "stopping_reason",
        )
        if any(getattr(running, field) != getattr(terminal, field) for field in immutable_fields):
            raise VerificationRunStoreError("terminal run changed immutable start fields")
        if terminal.status is VerificationRunStatus.RUNNING:
            raise VerificationRunStoreError("final anchor references a running run")
        if terminal.status not in {
            VerificationRunStatus.COMPLETED,
            VerificationRunStatus.FAILED,
        }:
            raise VerificationRunStoreError("run-store v1 supports only completed or failed runs")
        manifest_digest = canonical_model_digest(manifest)
        if terminal.artifact_manifest_ids != (manifest_digest,):
            raise VerificationRunStoreError("terminal run does not identify its exact manifest")
        if (
            terminal.execution_ids != manifest.execution_ids
            or terminal.test_result_ids != manifest.test_result_ids
        ):
            raise VerificationRunStoreError("terminal child IDs differ from the manifest")
        if terminal.status is VerificationRunStatus.COMPLETED:
            if (
                terminal.failure_reason is not None
                or manifest.failure_kind is not None
                or manifest.evidence_coverage != "complete_original_test_batch"
            ):
                raise VerificationRunStoreError("completed finalization has failure semantics")
        elif (
            manifest.failure_kind is None or terminal.failure_reason != manifest.failure_kind.value
        ):
            raise VerificationRunStoreError("failed finalization has inconsistent failure reason")

    def _put_model(self, model: PersistedModel, *, logical_name: str) -> ArtifactReference:
        data = canonical_json_bytes(model)
        if len(data) > _MAX_JSON_RECORD_BYTES:
            raise VerificationRunStoreError(
                f"canonical record exceeds {_MAX_JSON_RECORD_BYTES} bytes"
            )
        return self._artifacts.put(
            data,
            media_type="application/json",
            producer=_PRODUCER,
            logical_name=logical_name,
        )

    def _put_invocation_model(
        self,
        model: BaseModel,
        *,
        logical_name: str,
    ) -> ArtifactReference:
        data = canonical_json_bytes(model)
        if len(data) > _MAX_JSON_RECORD_BYTES:
            raise VerificationRunStoreError(
                f"canonical record exceeds {_MAX_JSON_RECORD_BYTES} bytes"
            )
        return self._artifacts.put(
            data,
            media_type="application/json",
            producer=_INVOCATION_PRODUCER,
            logical_name=logical_name,
        )

    def _read_model[ModelT: BaseModel](
        self,
        reference: ArtifactReference,
        model_type: type[ModelT],
        *,
        label: str,
        max_bytes: int = _MAX_JSON_RECORD_BYTES,
    ) -> ModelT:
        reference = _revalidate_reference(reference, label=label)
        if reference.media_type != "application/json":
            raise VerificationRunStoreError(f"{label} must use application/json")
        if reference.byte_count > max_bytes:
            raise VerificationRunStoreError(f"{label} exceeds the {max_bytes}-byte limit")
        try:
            data = self._artifacts.read(reference, max_bytes=reference.byte_count)
        except Exception as error:
            raise VerificationRunStoreError(f"{label} failed integrity validation") from error
        return _parse_canonical_record(data, model_type, label=label)

    def _validate_start_reference_names(
        self, start: VerificationRunStartRecord, run_key: str
    ) -> None:
        expected = (
            (
                start.harness_configuration_record,
                f"verification-runs/{run_key}/harness-configuration.json",
            ),
            (
                start.verification_input_record,
                f"verification-runs/{run_key}/verification-input.json",
            ),
            (start.running_run_record, f"verification-runs/{run_key}/run-start.json"),
        )
        if any(
            reference.producer != _PRODUCER or reference.logical_name != logical_name
            for reference, logical_name in expected
        ):
            raise VerificationRunStoreError("start anchor contains unexpected record metadata")

    def _validate_final_reference_names(
        self, finalization: VerificationRunFinalizationRecord, run_key: str
    ) -> None:
        expected = (
            (
                finalization.artifact_manifest_record,
                f"verification-runs/{run_key}/artifact-manifest.json",
            ),
            (
                finalization.terminal_run_record,
                f"verification-runs/{run_key}/run-terminal.json",
            ),
        )
        if any(
            reference.producer != _PRODUCER or reference.logical_name != logical_name
            for reference, logical_name in expected
        ):
            raise VerificationRunStoreError("final anchor contains unexpected record metadata")

    def _run_directory(self, verification_run_id: str) -> Path:
        key = hashlib.sha256(verification_run_id.encode("utf-8")).hexdigest()
        return self._runs_root / key


def _revalidate_creation(creation: VerificationRunCreation) -> VerificationRunCreation:
    if not isinstance(creation, VerificationRunCreation):
        raise TypeError("creation must be a VerificationRunCreation")
    try:
        return VerificationRunCreation(
            harness_configuration=OriginalTestHarnessConfiguration.model_validate(
                creation.harness_configuration.model_dump(mode="python", warnings=False)
            ),
            verification_input=VerificationInputIdentity.model_validate(
                creation.verification_input.model_dump(mode="python", warnings=False)
            ),
            verification_run=VerificationRun.model_validate(
                creation.verification_run.model_dump(mode="python", warnings=False)
            ),
        )
    except (AttributeError, ValidationError, VerificationRunConstructionError) as error:
        raise VerificationRunStoreError(
            "verification construction failed strict validation"
        ) from error


def _revalidate_reference(reference: ArtifactReference, *, label: str) -> ArtifactReference:
    try:
        canonical = ArtifactReference.model_validate(
            reference.model_dump(mode="python", warnings=False)
        )
    except (AttributeError, ValidationError) as error:
        raise VerificationRunStoreError(f"{label} has an invalid artefact reference") from error
    if canonical != reference:
        raise VerificationRunStoreError(f"{label} artefact reference is not canonical")
    return canonical


def _parse_canonical_record[ModelT: BaseModel](
    data: bytes,
    model_type: type[ModelT],
    *,
    label: str,
) -> ModelT:
    if not data:
        raise VerificationRunStoreError(f"{label} is empty")
    try:
        text = data.decode("utf-8")
        json.loads(text, object_pairs_hook=_unique_json_object)
        model = model_type.model_validate_json(data, strict=True)
    except Exception as error:
        raise VerificationRunStoreError(f"{label} is not valid strict JSON") from error
    if canonical_json_bytes(model) != data:
        raise VerificationRunStoreError(f"{label} is not canonical JSON")
    return model


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _validate_run_id(value: str) -> None:
    try:
        encoded = value.encode("utf-8") if isinstance(value, str) else b""
    except UnicodeEncodeError as error:
        raise ValueError("verification run ID must be valid UTF-8 text") from error
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > _MAX_RUN_ID_LENGTH
        or len(encoded) > _MAX_RUN_ID_LENGTH
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError(
            "verification run ID must be trimmed, control-free UTF-8 text of at most 255 bytes"
        )


def validate_verification_run_id(value: str) -> str:
    """Validate and return one externally supplied durable verification-run ID."""

    _validate_run_id(value)
    return value


def _validate_terminal_timing(ended_at: datetime, execution_duration_ms: int | None) -> None:
    if not isinstance(ended_at, datetime):
        raise TypeError("ended_at must be a datetime")
    if ended_at.tzinfo is None or ended_at.utcoffset() != timedelta(0):
        raise ValueError("ended_at must be timezone-aware UTC")
    if (
        isinstance(execution_duration_ms, bool)
        or not isinstance(execution_duration_ms, int)
        or execution_duration_ms < 0
    ):
        raise ValueError("execution_duration_ms must be a non-negative integer")


__all__ = [
    "EvidenceCoverage",
    "EvidenceRootKind",
    "LocalVerificationRunStore",
    "RepositoryAcquisitionFailureRecord",
    "StoredVerificationRun",
    "VerificationRunArtifactManifest",
    "VerificationRunEvidenceRoot",
    "VerificationRunFailureKind",
    "VerificationRunFinalizationRecord",
    "VerificationRunNotFoundError",
    "VerificationRunStartRecord",
    "VerificationRunStoreError",
    "validate_verification_run_id",
]
