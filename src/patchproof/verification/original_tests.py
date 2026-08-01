"""Typed baseline/candidate execution for manifest-declared pytest commands.

This is the smallest Phase 1 orchestration slice. It binds one factory-created
running verification to exact task, candidate, and runner-configuration inputs,
materializes isolated Git control repositories, exports a fresh Git-free execution
tree for every command, runs deterministic pytest instrumentation through local
Docker, and persists raw and semantic evidence. It does not make a
patch-correctness or risk decision.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Protocol, Self
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, ValidationError, model_validator

from patchproof.artifacts import ArtefactStoreError, ArtifactReference, LocalArtifactStore
from patchproof.sandbox.docker import (
    DockerCleanupReason,
    DockerClient,
    DockerExecutionOutcome,
    DockerExecutionRequest,
    execute_in_local_docker,
    revalidate_local_docker_execution_outcome,
)
from patchproof.sandbox.git import (
    RepositoryAcquisitionAttempt,
    RepositoryAcquisitionMetadata,
    RepositoryAcquisitionOutcome,
)
from patchproof.sandbox.models import (
    BaseWorkspace,
    CandidateWorkspace,
    EnvironmentImage,
    ExecutionPurpose,
    GitObjectId,
    LogicalPath,
    NonEmptyString,
    PersistedModel,
    RepositoryState,
    SchemaVersion,
    Sha256Digest,
    TestSuiteRole,
    UtcDateTime,
    VerificationRun,
    VerificationRunStatus,
)
from patchproof.sandbox.workspace_export import (
    MAX_WORKSPACE_CONTENT_MANIFEST_BYTES,
    CapturedPytestJUnit,
    ExecutionWorkspaceExportMetadata,
    PytestJUnitResultToken,
    RuntimeExecutionWorkspaceHandle,
    WorkspaceContentManifest,
    WorkspaceEntryKind,
    WorkspaceExportError,
)
from patchproof.sandbox.workspaces import (
    ChangedFile,
    MaterializedBaseWorkspace,
    MaterializedCandidateWorkspace,
    MaterializedWorkspacePair,
    TrustedBareRepositoryHandle,
    WorkspaceRole,
)
from patchproof.serialization import canonical_json_bytes, canonical_model_digest, sha256_digest
from patchproof.tasks import PatchCandidate
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.verification.execution_records import (
    RecordedTestExecution,
    TestExecutionContext,
    record_docker_test_execution,
)
from patchproof.verification.pytest_command import (
    JUNIT_LOGICAL_PATH,
    InstrumentedPytestCommand,
    PytestCommandError,
    instrument_pytest_command,
)
from patchproof.verification.run_records import (
    OriginalTestHarnessConfiguration,
    VerificationRunConstructionError,
    VerificationRunCreation,
    validate_verification_run_creation,
)

_PRODUCER = "patchproof.original-tests@1"
ORIGINAL_TEST_ENVIRONMENT = (("PYTHONHASHSEED", "0"), ("TZ", "UTC"))


class OriginalTestRunFailureKind(StrEnum):
    """Stable orchestration failures that are not candidate test failures."""

    INPUT_BINDING_MISMATCH = "input_binding_mismatch"
    UNSUPPORTED_COMMAND = "unsupported_command"
    EXECUTOR_FAILED = "executor_failed"
    CONTAINER_CLEANUP_UNVERIFIED = "container_cleanup_unverified"
    EXECUTION_WORKSPACE_CLEANUP_FAILED = "execution_workspace_cleanup_failed"
    EXECUTION_WORKSPACE_EXPORT_FAILED = "execution_workspace_export_failed"
    CONTROL_WORKSPACE_CLEANUP_FAILED = "control_workspace_cleanup_failed"
    EVIDENCE_INTEGRITY_FAILED = "evidence_integrity_failed"


class ExecutionWorkspaceDisposition(StrEnum):
    """Host-path-free final disposition of one exported execution tree."""

    REMOVED = "removed"
    QUARANTINED = "quarantined"
    REMOVAL_FAILED = "removal_failed"
    QUARANTINE_FAILED = "quarantine_failed"
    UNKNOWN = "unknown"


class OriginalTestRunError(RuntimeError):
    """Infrastructure/configuration failure around paired original-test execution.

    ``retained_workspace`` and ``retained_control_workspaces`` are runtime-only cleanup
    authorities. A caller must establish container absence independently before asking an
    execution-workspace lease to remove its retained tree.
    """

    def __init__(
        self,
        kind: OriginalTestRunFailureKind,
        detail: str,
        *,
        recorded_execution: RecordedTestExecution | None = None,
        recorded_workspace_export: RecordedWorkspaceExport | None = None,
        workspace_disposition: ExecutionWorkspaceDisposition | None = None,
        retained_workspace: ExecutionWorkspace | None = None,
        retained_control_workspaces: RetainedControlWorkspaces | None = None,
        secondary_failure_kind: OriginalTestRunFailureKind | None = None,
        evidence_index: ArtifactReference | None = None,
        evidence_index_kind: Literal["original_test_batch", "original_test_attempt"] | None = None,
    ) -> None:
        self.kind = kind
        self.detail = detail
        self.recorded_execution = recorded_execution
        self.recorded_workspace_export = recorded_workspace_export
        self.workspace_disposition = workspace_disposition
        self.retained_workspace = retained_workspace
        self.retained_control_workspaces = retained_control_workspaces
        self.secondary_failure_kind = secondary_failure_kind
        self.evidence_index = evidence_index
        self.evidence_index_kind = evidence_index_kind
        if (evidence_index is None) != (evidence_index_kind is None):
            raise ValueError("original-test evidence index and kind must be supplied together")
        super().__init__(f"{kind.value}: {detail}")


class WorkspaceMaterializationService(Protocol):
    """Replaceable exact-materialization boundary used by this slice."""

    def materialize(
        self,
        *,
        repository: TrustedBareRepositoryHandle,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        patch_bytes: bytes,
    ) -> MaterializedWorkspacePair: ...

    def release(self, pair: MaterializedWorkspacePair) -> None: ...


@dataclass(slots=True)
class RetainedControlWorkspaces:
    """Runtime-only authority for retrying release of one materialized pair."""

    _materializer: WorkspaceMaterializationService = field(repr=False)
    _pair: MaterializedWorkspacePair = field(repr=False)
    released: bool = field(default=False, init=False)

    def release(self) -> None:
        """Retry release; retain authority when the materializer raises again."""

        if self.released:
            return
        self._materializer.release(self._pair)
        self.released = True


class WorkspaceExportService(Protocol):
    """Replaceable tracked-content export boundary used by this slice."""

    def export(
        self,
        source: MaterializedBaseWorkspace | MaterializedCandidateWorkspace,
    ) -> ExecutionWorkspace: ...


class ExecutionWorkspace(Protocol):
    """Runtime-only surface of a tracked-content execution export."""

    @property
    def runtime(self) -> RuntimeExecutionWorkspaceHandle: ...

    @property
    def metadata(self) -> ExecutionWorkspaceExportMetadata: ...

    @property
    def content_manifest_bytes(self) -> bytes: ...

    def prepare_pytest_junit(self, *, max_bytes: int) -> PytestJUnitResultToken: ...

    def read_pytest_junit(self, token: PytestJUnitResultToken) -> CapturedPytestJUnit: ...

    def close(self) -> None: ...

    def quarantine(self) -> None: ...


type DockerExecutor = Callable[[DockerClient, DockerExecutionRequest], DockerExecutionOutcome]
type IdFactory = Callable[[str], str]


class MaterializedChangedFileRecord(PersistedModel):
    """Persistable changed-path facts copied from trusted materialization."""

    schema_version: SchemaVersion = "1"
    path: LogicalPath
    added_lines: int | None = Field(default=None, ge=0)
    deleted_lines: int | None = Field(default=None, ge=0)
    is_binary: bool

    @model_validator(mode="after")
    def validate_line_counts(self) -> Self:
        if self.is_binary:
            if self.added_lines is not None or self.deleted_lines is not None:
                raise ValueError("binary changed files cannot claim textual line counts")
        elif self.added_lines is None or self.deleted_lines is None:
            raise ValueError("text changed files require added and deleted line counts")
        return self


class WorkspaceMaterializationRecord(PersistedModel):
    """Host-path-free base/candidate identity and canonical patch evidence."""

    schema_version: SchemaVersion
    created_at: UtcDateTime
    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    candidate_id: NonEmptyString
    repository_url: NonEmptyString
    base_commit: GitObjectId
    base_tree_id: GitObjectId
    candidate_tree_id: GitObjectId
    patch_hash: Sha256Digest
    patch_byte_count: int = Field(ge=0)
    submitted_patch: ArtifactReference
    canonical_diff: ArtifactReference
    changed_files: tuple[MaterializedChangedFileRecord, ...]
    added_lines: int = Field(ge=0)
    deleted_lines: int = Field(ge=0)
    binary_file_count: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_aggregates(self) -> Self:
        if (
            self.submitted_patch.digest != self.patch_hash
            or self.submitted_patch.byte_count != self.patch_byte_count
        ):
            raise ValueError("submitted patch reference does not match patch identity")
        if self.binary_file_count != sum(item.is_binary for item in self.changed_files):
            raise ValueError("binary changed-file count does not match changed paths")
        textual = tuple(item for item in self.changed_files if not item.is_binary)
        if self.added_lines != sum(item.added_lines or 0 for item in textual):
            raise ValueError("added-line count does not match changed paths")
        if self.deleted_lines != sum(item.deleted_lines or 0 for item in textual):
            raise ValueError("deleted-line count does not match changed paths")
        return self


class OriginalTestAttemptEntry(PersistedModel):
    """One exported command input and any execution records completed for it."""

    schema_version: SchemaVersion = "1"
    sequence: int = Field(ge=0)
    command_index: int = Field(ge=0)
    purpose: ExecutionPurpose
    role: WorkspaceRole
    workspace_export_metadata_record: ArtifactReference
    workspace_content_manifest: ArtifactReference
    execution_workspace_disposition: ExecutionWorkspaceDisposition
    execution_record: ArtifactReference | None = None
    test_record: ArtifactReference | None = None

    @model_validator(mode="after")
    def validate_completion(self) -> Self:
        if (self.execution_record is None) != (self.test_record is None):
            raise ValueError("attempt execution and test records must be present together")
        if self.purpose is ExecutionPurpose.BASELINE_TEST and self.role is not WorkspaceRole.BASE:
            raise ValueError("baseline attempt entries require a base export")
        if (
            self.purpose is ExecutionPurpose.CANDIDATE_TEST
            and self.role is not WorkspaceRole.CANDIDATE
        ):
            raise ValueError("candidate attempt entries require a candidate export")
        return self


class OriginalTestAttemptRecord(PersistedModel):
    """Durable index updated as paired original-test evidence is produced."""

    schema_version: SchemaVersion
    updated_at: UtcDateTime
    verification_run_id: NonEmptyString
    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    candidate_id: NonEmptyString
    base_commit: GitObjectId
    patch_hash: Sha256Digest
    declared_command_count: int = Field(gt=0)
    acquisition_attempt_record: ArtifactReference
    acquisition_metadata_record: ArtifactReference
    materialization_record: ArtifactReference
    canonical_diff: ArtifactReference
    state: Literal["running", "failed", "succeeded"]
    failure_kind: NonEmptyString | None = None
    failure_sequence: int | None = Field(default=None, ge=0)
    entries: tuple[OriginalTestAttemptEntry, ...]

    @model_validator(mode="after")
    def validate_attempt_state(self) -> Self:
        paired = 2 * self.declared_command_count
        sequences = tuple(entry.sequence for entry in self.entries)
        if sequences != tuple(range(len(self.entries))) or len(self.entries) > paired:
            raise ValueError("attempt entries must be a bounded contiguous sequence")
        if any(entry.command_index >= self.declared_command_count for entry in self.entries):
            raise ValueError("attempt command index is outside the declared command set")
        for entry in self.entries:
            expected_role = (
                WorkspaceRole.BASE
                if entry.sequence < self.declared_command_count
                else WorkspaceRole.CANDIDATE
            )
            expected_purpose = (
                ExecutionPurpose.BASELINE_TEST
                if expected_role is WorkspaceRole.BASE
                else ExecutionPurpose.CANDIDATE_TEST
            )
            if (
                entry.role is not expected_role
                or entry.purpose is not expected_purpose
                or entry.command_index != entry.sequence % self.declared_command_count
            ):
                raise ValueError("attempt entry ordering does not match paired command order")
        if self.state == "failed":
            if self.failure_kind is None or self.failure_sequence is None:
                raise ValueError("failed attempts require failure kind and sequence")
            if self.failure_sequence >= paired:
                raise ValueError("attempt failure sequence is outside the paired command set")
            included_failure_sequences = {len(self.entries)}
            if self.entries:
                included_failure_sequences.add(len(self.entries) - 1)
            if self.failure_sequence not in included_failure_sequences:
                raise ValueError(
                    "failed attempt entries must stop at or immediately before the failure sequence"
                )
            completed_prefix = self.entries[: self.failure_sequence]
            if any(
                entry.execution_record is None
                or entry.execution_workspace_disposition
                is not ExecutionWorkspaceDisposition.REMOVED
                for entry in completed_prefix
            ):
                raise ValueError("entries before a failed sequence must be complete and removed")
        elif self.failure_kind is not None or self.failure_sequence is not None:
            raise ValueError("non-failed attempts cannot carry failure evidence")
        if self.state == "running" and any(
            entry.execution_record is None
            or entry.execution_workspace_disposition is not ExecutionWorkspaceDisposition.REMOVED
            for entry in self.entries
        ):
            raise ValueError("running attempts can index only complete removed workspaces")
        if self.state == "succeeded" and (
            len(self.entries) != paired
            or any(entry.execution_record is None for entry in self.entries)
            or any(
                entry.execution_workspace_disposition is not ExecutionWorkspaceDisposition.REMOVED
                for entry in self.entries
            )
        ):
            raise ValueError(
                "successful attempts require every paired execution record and removed workspace"
            )
        return self


class OriginalTestBatchRecord(PersistedModel):
    """Host-path-free index of the artefacts emitted by one paired test slice."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: SchemaVersion
    created_at: UtcDateTime
    verification_run_id: NonEmptyString
    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    candidate_id: NonEmptyString
    base_commit: GitObjectId
    patch_hash: Sha256Digest
    environment_image_digest: Sha256Digest
    sandbox_policy_version: NonEmptyString
    declared_command_count: int = Field(gt=0)
    acquisition_attempt_record: ArtifactReference
    acquisition_metadata_record: ArtifactReference
    materialization_record: ArtifactReference
    attempt_record: ArtifactReference
    submitted_patch: ArtifactReference
    canonical_diff: ArtifactReference
    workspace_export_metadata_records: tuple[ArtifactReference, ...]
    workspace_content_manifests: tuple[ArtifactReference, ...]
    baseline_execution_records: tuple[ArtifactReference, ...]
    baseline_test_records: tuple[ArtifactReference, ...]
    candidate_execution_records: tuple[ArtifactReference, ...]
    candidate_test_records: tuple[ArtifactReference, ...]

    @model_validator(mode="after")
    def validate_cardinality(self) -> Self:
        command_count = self.declared_command_count
        paired = 2 * command_count
        if self.submitted_patch.digest != self.patch_hash:
            raise ValueError("submitted patch reference does not match the batch patch hash")
        if len(self.workspace_export_metadata_records) != paired:
            raise ValueError("paired original tests require two workspace exports per command")
        if len(self.workspace_content_manifests) != paired:
            raise ValueError("paired original tests require two workspace manifests per command")
        for records in (
            self.baseline_execution_records,
            self.baseline_test_records,
            self.candidate_execution_records,
            self.candidate_test_records,
        ):
            if len(records) != command_count:
                raise ValueError("paired original-test record counts must match the manifest")
        return self


@dataclass(frozen=True, slots=True)
class RecordedWorkspaceExport:
    """Persisted, host-independent evidence for one disposable export."""

    metadata: ExecutionWorkspaceExportMetadata
    metadata_record: ArtifactReference
    content_manifest: ArtifactReference


@dataclass(frozen=True, slots=True)
class PairedOriginalTestEvidence:
    """All typed outputs produced by a successful paired execution slice."""

    batch: OriginalTestBatchRecord
    batch_record: ArtifactReference
    attempt: OriginalTestAttemptRecord
    attempt_record: ArtifactReference
    acquisition_attempt_record: ArtifactReference
    acquisition_metadata_record: ArtifactReference
    materialization: WorkspaceMaterializationRecord
    materialization_record: ArtifactReference
    canonical_diff: ArtifactReference
    workspace_exports: tuple[RecordedWorkspaceExport, ...]
    test_executions: tuple[RecordedTestExecution, ...]


@dataclass(frozen=True, slots=True)
class _ExecutionSpec:
    purpose: ExecutionPurpose
    role: WorkspaceRole
    source: MaterializedBaseWorkspace | MaterializedCandidateWorkspace
    command_index: int


class OriginalTestRunner:
    """Run all declared pytest commands on fresh base then candidate exports."""

    def __init__(
        self,
        *,
        store: LocalArtifactStore,
        materializer: WorkspaceMaterializationService,
        exporter: WorkspaceExportService,
        docker_client: DockerClient,
        configuration: OriginalTestHarnessConfiguration,
        executor: DockerExecutor = execute_in_local_docker,
        clock: Callable[[], datetime] | None = None,
        monotonic_ns: Callable[[], int] | None = None,
        id_factory: IdFactory | None = None,
    ) -> None:
        configuration = OriginalTestHarnessConfiguration.model_validate(
            configuration.model_dump(mode="python", warnings=False)
        )
        self._store = store
        self._materializer = materializer
        self._exporter = exporter
        self._docker_client = docker_client
        self._configuration = configuration
        self._sandbox = configuration.sandbox
        self._tmpfs_bytes = configuration.writable_tmpfs_bytes
        self._uid = configuration.run_as_uid
        self._gid = configuration.run_as_gid
        self._max_patch_bytes = configuration.max_patch_bytes
        self._junit_limits = configuration.junit.to_limits()
        self._executor = executor
        self._clock = clock or (lambda: datetime.now(UTC))
        self._monotonic_ns = monotonic_ns or time.monotonic_ns
        self._id_factory = id_factory or _random_id

    def run(
        self,
        *,
        verification_run: VerificationRunCreation,
        acquisition: RepositoryAcquisitionOutcome,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> PairedOriginalTestEvidence:
        """Execute the supported paired slice and persist all emitted evidence."""

        operation = ExitStack()
        try:
            operation.enter_context(self._store.writer_operation())
        except ArtefactStoreError as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                "original-test execution requires active artefact-root writer authority",
            ) from error
        with operation:
            return self._run_with_writer(
                verification_run=verification_run,
                acquisition=acquisition,
                task=task,
                candidate=candidate,
            )

    def _run_with_writer(
        self,
        *,
        verification_run: VerificationRunCreation,
        acquisition: RepositoryAcquisitionOutcome,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> PairedOriginalTestEvidence:
        verification_run, image = self._validate_bindings(verification_run, task, candidate)
        run_record = verification_run.verification_run
        instrumented_commands = preflight_original_test_commands(task)
        repository = self._validate_acquisition(task=task, acquisition=acquisition)
        try:
            acquisition_attempt_record, acquisition_metadata_record = self._persist_acquisition(
                verification_run_id=run_record.verification_run_id,
                acquisition=acquisition,
            )
        except Exception as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                f"repository acquisition evidence persistence raised {type(error).__name__}",
            ) from error
        try:
            patch_bytes = self._store.read(
                candidate.patch_artefact,
                max_bytes=self._max_patch_bytes,
            )
        except Exception as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                f"submitted-patch retrieval raised {type(error).__name__}",
            ) from error
        pair = self._materializer.materialize(
            repository=repository,
            task=task,
            candidate=candidate,
            patch_bytes=patch_bytes,
        )
        try:
            evidence = self._run_materialized(
                verification_run=run_record,
                task=task,
                candidate=candidate,
                pair=pair,
                image=image,
                instrumented_commands=instrumented_commands,
                acquisition_attempt_record=acquisition_attempt_record,
                acquisition_metadata_record=acquisition_metadata_record,
            )
        except BaseException as error:
            try:
                self._materializer.release(pair)
            except Exception as cleanup_error:
                retained = RetainedControlWorkspaces(self._materializer, pair)
                if isinstance(error, OriginalTestRunError):
                    error.secondary_failure_kind = (
                        OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
                    )
                    error.retained_control_workspaces = retained
                else:
                    # BaseException subclasses intentionally propagate, but preserve the
                    # retry authority on normal exception objects where Python permits it.
                    try:
                        error.__dict__["secondary_failure_kind"] = (
                            OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
                        )
                        error.__dict__["retained_control_workspaces"] = retained
                    except (AttributeError, TypeError):
                        pass
                error.add_note(
                    f"control-workspace release also failed ({type(cleanup_error).__name__})"
                )
            raise
        try:
            self._materializer.release(pair)
        except Exception as cleanup_error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED,
                f"control-workspace release raised {type(cleanup_error).__name__}",
                retained_control_workspaces=RetainedControlWorkspaces(
                    self._materializer,
                    pair,
                ),
                evidence_index=evidence.batch_record,
                evidence_index_kind="original_test_batch",
            ) from cleanup_error
        return evidence

    def _run_materialized(
        self,
        *,
        verification_run: VerificationRun,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        pair: MaterializedWorkspacePair,
        image: EnvironmentImage,
        instrumented_commands: tuple[InstrumentedPytestCommand, ...],
        acquisition_attempt_record: ArtifactReference,
        acquisition_metadata_record: ArtifactReference,
    ) -> PairedOriginalTestEvidence:
        _validate_materialized_pair(task=task, candidate=candidate, pair=pair)
        run_key = _identity_key(verification_run.verification_run_id)
        try:
            canonical_diff = self._store.put(
                pair.candidate.canonical_diff_bytes,
                media_type="text/x-diff",
                producer=_PRODUCER,
                logical_name=f"verification-runs/{run_key}/candidate/canonical.diff",
            )
        except Exception as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                f"canonical-diff persistence raised {type(error).__name__}",
            ) from error
        if (
            canonical_diff.digest != pair.candidate.metadata.canonical_diff_hash
            or canonical_diff.byte_count != pair.candidate.metadata.canonical_diff_byte_count
        ):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                "canonical candidate diff did not match materialization metadata",
            )

        try:
            materialization = _materialization_record(
                task=task,
                candidate=candidate,
                pair=pair,
                canonical_diff=canonical_diff,
                created_at=self._clock(),
            )
            materialization_record = self._store.put(
                canonical_json_bytes(materialization),
                media_type="application/json",
                producer=_PRODUCER,
                logical_name=(
                    f"verification-runs/{run_key}/candidate/workspace-materialization.json"
                ),
            )
        except OriginalTestRunError:
            raise
        except Exception as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                f"workspace-materialization evidence persistence raised {type(error).__name__}",
            ) from error

        commands = task.manifest.original_test_commands
        specs = (
            *(
                _ExecutionSpec(
                    purpose=ExecutionPurpose.BASELINE_TEST,
                    role=WorkspaceRole.BASE,
                    source=pair.base,
                    command_index=index,
                )
                for index in range(len(commands))
            ),
            *(
                _ExecutionSpec(
                    purpose=ExecutionPurpose.CANDIDATE_TEST,
                    role=WorkspaceRole.CANDIDATE,
                    source=pair.candidate,
                    command_index=index,
                )
                for index in range(len(commands))
            ),
        )
        exports: list[RecordedWorkspaceExport] = []
        executions: list[RecordedTestExecution] = []
        attempt_entries: list[OriginalTestAttemptEntry] = []
        expected_workspace_digests: dict[WorkspaceRole, str] = {}
        issued_ids = set(verification_run.execution_ids) | set(verification_run.test_result_ids)
        try:
            attempt, attempt_record = self._persist_attempt(
                verification_run=verification_run,
                task=task,
                candidate=candidate,
                acquisition_attempt_record=acquisition_attempt_record,
                acquisition_metadata_record=acquisition_metadata_record,
                materialization_record=materialization_record,
                canonical_diff=canonical_diff,
                state="running",
                entries=(),
            )
        except Exception as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                f"initial attempt-index persistence raised {type(error).__name__}",
            ) from error
        for sequence, spec in enumerate(specs):
            try:
                workspace_export, execution, workspace_disposition = self._execute_one(
                    verification_run=verification_run,
                    task=task,
                    candidate=candidate,
                    image=image,
                    spec=spec,
                    sequence=sequence,
                    expected_workspace_digests=expected_workspace_digests,
                    issued_ids=issued_ids,
                    instrumented_commands=instrumented_commands,
                )
            except BaseException as error:
                if isinstance(error, OriginalTestRunError):
                    partial_export = error.recorded_workspace_export
                    partial_execution = error.recorded_execution
                    if partial_export is not None:
                        attempt_entries.append(
                            _attempt_entry(
                                spec=spec,
                                sequence=sequence,
                                workspace_export=partial_export,
                                execution=partial_execution,
                                workspace_disposition=(
                                    error.workspace_disposition
                                    or ExecutionWorkspaceDisposition.UNKNOWN
                                ),
                            )
                        )
                    failure_kind = error.kind.value
                else:
                    wrapped_kind = (
                        OriginalTestRunFailureKind.EXECUTION_WORKSPACE_EXPORT_FAILED
                        if isinstance(error, WorkspaceExportError)
                        else OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
                    )
                    failure_kind = wrapped_kind.value
                try:
                    _failed_attempt, failed_record = self._persist_attempt(
                        verification_run=verification_run,
                        task=task,
                        candidate=candidate,
                        acquisition_attempt_record=acquisition_attempt_record,
                        acquisition_metadata_record=acquisition_metadata_record,
                        materialization_record=materialization_record,
                        canonical_diff=canonical_diff,
                        state="failed",
                        entries=tuple(attempt_entries),
                        failure_kind=failure_kind,
                        failure_sequence=sequence,
                    )
                except Exception as persistence_error:
                    error.add_note(
                        "partial-evidence index persistence also failed "
                        f"({type(persistence_error).__name__})"
                    )
                    failed_record = attempt_record
                if isinstance(error, OriginalTestRunError):
                    error.evidence_index = failed_record
                    error.evidence_index_kind = "original_test_attempt"
                    raise
                if isinstance(error, Exception):
                    raise OriginalTestRunError(
                        wrapped_kind,
                        f"execution slice raised {type(error).__name__}",
                        evidence_index=failed_record,
                        evidence_index_kind="original_test_attempt",
                    ) from error
                error.add_note(f"partial evidence index: {failed_record.digest}")
                raise
            exports.append(workspace_export)
            executions.append(execution)
            attempt_entries.append(
                _attempt_entry(
                    spec=spec,
                    sequence=sequence,
                    workspace_export=workspace_export,
                    execution=execution,
                    workspace_disposition=workspace_disposition,
                )
            )
            try:
                attempt, attempt_record = self._persist_attempt(
                    verification_run=verification_run,
                    task=task,
                    candidate=candidate,
                    acquisition_attempt_record=acquisition_attempt_record,
                    acquisition_metadata_record=acquisition_metadata_record,
                    materialization_record=materialization_record,
                    canonical_diff=canonical_diff,
                    state="running",
                    entries=tuple(attempt_entries),
                )
            except Exception as error:
                failed_record = attempt_record
                try:
                    _failed_attempt, failed_record = self._persist_attempt(
                        verification_run=verification_run,
                        task=task,
                        candidate=candidate,
                        acquisition_attempt_record=acquisition_attempt_record,
                        acquisition_metadata_record=acquisition_metadata_record,
                        materialization_record=materialization_record,
                        canonical_diff=canonical_diff,
                        state="failed",
                        entries=tuple(attempt_entries),
                        failure_kind=(OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED.value),
                        failure_sequence=sequence,
                    )
                except Exception as fallback_error:
                    error.add_note(
                        "failed attempt-index persistence also failed "
                        f"({type(fallback_error).__name__})"
                    )
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                    f"partial-evidence index persistence raised {type(error).__name__}",
                    recorded_execution=execution,
                    recorded_workspace_export=workspace_export,
                    evidence_index=failed_record,
                    evidence_index_kind="original_test_attempt",
                ) from error

        command_count = len(commands)
        baseline = tuple(executions[:command_count])
        candidate_results = tuple(executions[command_count:])
        try:
            attempt, attempt_record = self._persist_attempt(
                verification_run=verification_run,
                task=task,
                candidate=candidate,
                acquisition_attempt_record=acquisition_attempt_record,
                acquisition_metadata_record=acquisition_metadata_record,
                materialization_record=materialization_record,
                canonical_diff=canonical_diff,
                state="succeeded",
                entries=tuple(attempt_entries),
            )
        except Exception as error:
            failed_record = attempt_record
            try:
                _failed_attempt, failed_record = self._persist_attempt(
                    verification_run=verification_run,
                    task=task,
                    candidate=candidate,
                    acquisition_attempt_record=acquisition_attempt_record,
                    acquisition_metadata_record=acquisition_metadata_record,
                    materialization_record=materialization_record,
                    canonical_diff=canonical_diff,
                    state="failed",
                    entries=tuple(attempt_entries),
                    failure_kind=(OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED.value),
                    failure_sequence=len(specs) - 1,
                )
            except Exception as fallback_error:
                error.add_note(
                    "failed attempt-index persistence also failed "
                    f"({type(fallback_error).__name__})"
                )
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                f"final attempt-index persistence raised {type(error).__name__}",
                evidence_index=failed_record,
                evidence_index_kind="original_test_attempt",
            ) from error
        batch = OriginalTestBatchRecord(
            schema_version="1",
            created_at=self._clock(),
            verification_run_id=verification_run.verification_run_id,
            task_id=task.manifest.task_id,
            task_manifest_hash=task.manifest_hash,
            candidate_id=candidate.candidate_id,
            base_commit=candidate.base_commit,
            patch_hash=candidate.patch_hash,
            environment_image_digest=image.digest,
            sandbox_policy_version=self._sandbox.policy_version,
            declared_command_count=command_count,
            acquisition_attempt_record=acquisition_attempt_record,
            acquisition_metadata_record=acquisition_metadata_record,
            materialization_record=materialization_record,
            attempt_record=attempt_record,
            submitted_patch=candidate.patch_artefact,
            canonical_diff=canonical_diff,
            workspace_export_metadata_records=tuple(item.metadata_record for item in exports),
            workspace_content_manifests=tuple(item.content_manifest for item in exports),
            baseline_execution_records=tuple(item.execution_record for item in baseline),
            baseline_test_records=tuple(item.test_record for item in baseline),
            candidate_execution_records=tuple(item.execution_record for item in candidate_results),
            candidate_test_records=tuple(item.test_record for item in candidate_results),
        )
        try:
            batch_record = self._store.put(
                canonical_json_bytes(batch),
                media_type="application/json",
                producer=_PRODUCER,
                logical_name=f"verification-runs/{run_key}/original-tests/batch.json",
            )
        except Exception as error:
            failed_record = attempt_record
            try:
                _failed_attempt, failed_record = self._persist_attempt(
                    verification_run=verification_run,
                    task=task,
                    candidate=candidate,
                    acquisition_attempt_record=acquisition_attempt_record,
                    acquisition_metadata_record=acquisition_metadata_record,
                    materialization_record=materialization_record,
                    canonical_diff=canonical_diff,
                    state="failed",
                    entries=tuple(attempt_entries),
                    failure_kind=(OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED.value),
                    failure_sequence=len(specs) - 1,
                )
            except Exception as fallback_error:
                error.add_note(
                    "failed attempt-index persistence also failed "
                    f"({type(fallback_error).__name__})"
                )
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                f"paired batch persistence raised {type(error).__name__}",
                evidence_index=failed_record,
                evidence_index_kind="original_test_attempt",
            ) from error
        return PairedOriginalTestEvidence(
            batch=batch,
            batch_record=batch_record,
            attempt=attempt,
            attempt_record=attempt_record,
            acquisition_attempt_record=acquisition_attempt_record,
            acquisition_metadata_record=acquisition_metadata_record,
            materialization=materialization,
            materialization_record=materialization_record,
            canonical_diff=canonical_diff,
            workspace_exports=tuple(exports),
            test_executions=tuple(executions),
        )

    def _execute_one(
        self,
        *,
        verification_run: VerificationRun,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        image: EnvironmentImage,
        spec: _ExecutionSpec,
        sequence: int,
        expected_workspace_digests: dict[WorkspaceRole, str],
        issued_ids: set[str],
        instrumented_commands: tuple[InstrumentedPytestCommand, ...],
    ) -> tuple[
        RecordedWorkspaceExport,
        RecordedTestExecution,
        ExecutionWorkspaceDisposition,
    ]:
        lease = self._exporter.export(spec.source)
        pending_error: BaseException | None = None
        result: tuple[RecordedWorkspaceExport, RecordedTestExecution] | None = None
        workspace_export: RecordedWorkspaceExport | None = None
        workspace_removal_safe = True
        workspace_disposition: ExecutionWorkspaceDisposition | None = None
        try:
            _validate_export_binding(
                lease=lease,
                source=spec.source,
                role=spec.role,
                task=task,
                candidate=candidate,
            )
            workspace_export = self._persist_export(
                verification_run_id=verification_run.verification_run_id,
                lease=lease,
                role=spec.role,
                sequence=sequence,
            )
            previous_digest = expected_workspace_digests.setdefault(
                spec.role,
                lease.metadata.workspace_digest,
            )
            if previous_digest != lease.metadata.workspace_digest:
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                    f"fresh {spec.role.value} exports did not have identical content",
                )

            declared = task.manifest.original_test_commands[spec.command_index]
            instrumented = instrumented_commands[spec.command_index]
            token = lease.prepare_pytest_junit(max_bytes=self._junit_limits.max_bytes)
            if token.logical_path != JUNIT_LOGICAL_PATH:
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                    "reserved JUnit output path did not match the command instrumenter",
                )
            logical_cwd = _join_logical_paths(
                task.manifest.repository.checkout_subdirectory,
                declared.working_directory,
            )
            request = DockerExecutionRequest(
                image=task.manifest.repository.environment_image,
                argv=instrumented.argv,
                workspace=lease.runtime.require_usable_path(),
                logical_cwd=logical_cwd,
                uid=self._uid,
                gid=self._gid,
                limits=self._sandbox.limits,
                tmpfs_bytes=self._tmpfs_bytes,
                environment=ORIGINAL_TEST_ENVIRONMENT,
            )
            if request.shm_bytes != self._configuration.writable_shm_bytes:
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                    "Docker shared-memory allocation does not match the runner configuration",
                )
            execution_id = self._next_id("execution", issued_ids)
            test_result_id = self._next_id("test-result", issued_ids)
            started_at = self._clock()
            started_ns = self._monotonic_ns()
            workspace_removal_safe = False
            try:
                outcome = self._executor(self._docker_client, request)
            except Exception as error:
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.EXECUTOR_FAILED,
                    f"Docker executor raised {type(error).__name__}",
                ) from error
            ended_ns = self._monotonic_ns()
            ended_at = self._clock()
            try:
                outcome = revalidate_local_docker_execution_outcome(outcome)
            except (TypeError, ValueError) as error:
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                    "Docker executor outcome failed strict revalidation",
                ) from error
            workspace_removal_safe = outcome.cleanup.reason in {
                DockerCleanupReason.NOT_REQUIRED,
                DockerCleanupReason.CONFIRMED_ABSENT,
            }
            if ended_ns < started_ns:
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                    "monotonic execution clock moved backwards",
                )
            duration_ms = (ended_ns - started_ns) // 1_000_000
            junit, warnings = _capture_junit(lease, token)
            repository_state, test_workspace = _repository_identity(
                task=task,
                candidate=candidate,
                role=spec.role,
                workspace_digest=lease.metadata.workspace_digest,
            )
            context = TestExecutionContext(
                execution_id=execution_id,
                test_result_id=test_result_id,
                verification_run_id=verification_run.verification_run_id,
                purpose=spec.purpose,
                suite_role=TestSuiteRole.ORIGINAL,
                command=instrumented.argv,
                test_command=declared.argv,
                logical_cwd=logical_cwd,
                environment=ORIGINAL_TEST_ENVIRONMENT,
                repository_state=repository_state,
                environment_image=image,
                sandbox=self._sandbox,
                run_as_uid=self._uid,
                run_as_gid=self._gid,
                writable_tmpfs_bytes=self._tmpfs_bytes,
                writable_shm_bytes=request.shm_bytes,
                workspace=test_workspace,
                observed_started_at=started_at,
                observed_ended_at=ended_at,
                observed_duration_ms=duration_ms,
                junit_limits=self._junit_limits,
            )
            recorded = record_docker_test_execution(
                store=self._store,
                context=context,
                outcome=outcome,
                junit_xml=None if junit is None else junit.data,
                additional_warnings=warnings,
            )
            result = (workspace_export, recorded)
            if outcome.cleanup.reason not in {
                DockerCleanupReason.NOT_REQUIRED,
                DockerCleanupReason.CONFIRMED_ABSENT,
            }:
                raise OriginalTestRunError(
                    OriginalTestRunFailureKind.CONTAINER_CLEANUP_UNVERIFIED,
                    f"Docker cleanup ended as {outcome.cleanup.reason.value}",
                    recorded_execution=recorded,
                    recorded_workspace_export=workspace_export,
                )
        except BaseException as error:
            pending_error = error

        try:
            if workspace_removal_safe:
                lease.close()
                workspace_disposition = ExecutionWorkspaceDisposition.REMOVED
            else:
                lease.quarantine()
                workspace_disposition = ExecutionWorkspaceDisposition.QUARANTINED
        except Exception as cleanup_error:
            workspace_disposition = (
                ExecutionWorkspaceDisposition.REMOVAL_FAILED
                if workspace_removal_safe
                else ExecutionWorkspaceDisposition.QUARANTINE_FAILED
            )
            if pending_error is not None:
                pending_error.add_note(
                    "execution-workspace cleanup/quarantine also failed "
                    f"({type(cleanup_error).__name__})"
                )
            else:
                pending_error = OriginalTestRunError(
                    OriginalTestRunFailureKind.EXECUTION_WORKSPACE_CLEANUP_FAILED,
                    f"execution workspace cleanup/quarantine raised {type(cleanup_error).__name__}",
                    recorded_execution=None if result is None else result[1],
                    recorded_workspace_export=workspace_export,
                    workspace_disposition=workspace_disposition,
                )
        if pending_error is not None:
            if isinstance(pending_error, OriginalTestRunError):
                if pending_error.recorded_workspace_export is None:
                    pending_error.recorded_workspace_export = workspace_export
                pending_error.workspace_disposition = workspace_disposition
                if workspace_disposition is not ExecutionWorkspaceDisposition.REMOVED:
                    pending_error.retained_workspace = lease
            elif isinstance(pending_error, Exception):
                kind = (
                    OriginalTestRunFailureKind.EXECUTION_WORKSPACE_EXPORT_FAILED
                    if isinstance(pending_error, WorkspaceExportError)
                    else OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
                )
                raise OriginalTestRunError(
                    kind,
                    f"execution workspace boundary raised {type(pending_error).__name__}",
                    recorded_workspace_export=workspace_export,
                    workspace_disposition=workspace_disposition,
                    retained_workspace=(
                        lease
                        if workspace_disposition is not ExecutionWorkspaceDisposition.REMOVED
                        else None
                    ),
                ) from pending_error
            raise pending_error
        if result is None:  # pragma: no cover - defensive control-flow invariant
            raise AssertionError("execution completed without evidence or an error")
        if workspace_disposition is not ExecutionWorkspaceDisposition.REMOVED:
            raise AssertionError("successful execution did not remove its workspace")
        return (*result, workspace_disposition)

    def _persist_export(
        self,
        *,
        verification_run_id: str,
        lease: ExecutionWorkspace,
        role: WorkspaceRole,
        sequence: int,
    ) -> RecordedWorkspaceExport:
        _validate_export_manifest(lease)
        run_key = _identity_key(verification_run_id)
        prefix = f"verification-runs/{run_key}/workspace-exports/{sequence:04d}-{role.value}"
        content_manifest = self._store.put(
            lease.content_manifest_bytes,
            media_type="application/json",
            producer=_PRODUCER,
            logical_name=f"{prefix}/content-manifest.json",
        )
        if (
            content_manifest.digest != lease.metadata.workspace_digest
            or content_manifest.byte_count != lease.metadata.content_manifest_byte_count
        ):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                "workspace content manifest did not match export metadata",
            )
        metadata_record = self._store.put(
            canonical_json_bytes(lease.metadata),
            media_type="application/json",
            producer=_PRODUCER,
            logical_name=f"{prefix}/export-metadata.json",
        )
        return RecordedWorkspaceExport(
            metadata=lease.metadata,
            metadata_record=metadata_record,
            content_manifest=content_manifest,
        )

    def _persist_attempt(
        self,
        *,
        verification_run: VerificationRun,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        acquisition_attempt_record: ArtifactReference,
        acquisition_metadata_record: ArtifactReference,
        materialization_record: ArtifactReference,
        canonical_diff: ArtifactReference,
        state: Literal["running", "failed", "succeeded"],
        entries: tuple[OriginalTestAttemptEntry, ...],
        failure_kind: str | None = None,
        failure_sequence: int | None = None,
    ) -> tuple[OriginalTestAttemptRecord, ArtifactReference]:
        attempt = OriginalTestAttemptRecord(
            schema_version="1",
            updated_at=self._clock(),
            verification_run_id=verification_run.verification_run_id,
            task_id=task.manifest.task_id,
            task_manifest_hash=task.manifest_hash,
            candidate_id=candidate.candidate_id,
            base_commit=candidate.base_commit,
            patch_hash=candidate.patch_hash,
            declared_command_count=len(task.manifest.original_test_commands),
            acquisition_attempt_record=acquisition_attempt_record,
            acquisition_metadata_record=acquisition_metadata_record,
            materialization_record=materialization_record,
            canonical_diff=canonical_diff,
            state=state,
            failure_kind=failure_kind,
            failure_sequence=failure_sequence,
            entries=entries,
        )
        run_key = _identity_key(verification_run.verification_run_id)
        reference = self._store.put(
            canonical_json_bytes(attempt),
            media_type="application/json",
            producer=_PRODUCER,
            logical_name=f"verification-runs/{run_key}/original-tests/attempt.json",
        )
        return attempt, reference

    def _persist_acquisition(
        self,
        *,
        verification_run_id: str,
        acquisition: RepositoryAcquisitionOutcome,
    ) -> tuple[ArtifactReference, ArtifactReference]:
        acquired = acquisition.acquired_repository
        if acquired is None:  # guarded by _validate_acquisition
            raise AssertionError("validated acquisition did not contain a repository")
        run_key = _identity_key(verification_run_id)
        attempt_record = self._store.put(
            canonical_json_bytes(acquisition.attempt),
            media_type="application/json",
            producer=_PRODUCER,
            logical_name=f"verification-runs/{run_key}/repository/acquisition-attempt.json",
        )
        metadata_record = self._store.put(
            canonical_json_bytes(acquired.metadata),
            media_type="application/json",
            producer=_PRODUCER,
            logical_name=f"verification-runs/{run_key}/repository/acquisition-metadata.json",
        )
        return attempt_record, metadata_record

    def _next_id(self, prefix: str, issued_ids: set[str]) -> str:
        value = self._id_factory(prefix)
        if (
            not isinstance(value, str)
            or not value
            or value != value.strip()
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
        ):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                "execution ID factory returned an unsafe value",
            )
        if value in issued_ids:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                "execution ID factory returned a duplicate value",
            )
        issued_ids.add(value)
        return value

    def _validate_bindings(
        self,
        verification: VerificationRunCreation,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> tuple[VerificationRunCreation, EnvironmentImage]:
        try:
            verification = validate_verification_run_creation(
                creation=verification,
                task=task,
                candidate=candidate,
                harness_configuration=self._configuration,
            )
        except VerificationRunConstructionError as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                str(error),
            ) from error
        verification_run = verification.verification_run
        if verification_run.status is not VerificationRunStatus.RUNNING:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "original tests require a running verification run",
            )
        if canonical_model_digest(task.manifest) != task.manifest_hash:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "loaded task semantic hash is invalid",
            )
        expected = (
            (verification_run.task_id, task.manifest.task_id, "task ID"),
            (verification_run.task_manifest_hash, task.manifest_hash, "task manifest hash"),
            (verification_run.candidate_id, candidate.candidate_id, "candidate ID"),
            (verification_run.base_commit, candidate.base_commit, "base commit"),
            (verification_run.patch_hash, candidate.patch_hash, "patch hash"),
            (
                verification_run.sandbox_policy_version,
                self._sandbox.policy_version,
                "sandbox policy version",
            ),
        )
        mismatch = next((label for left, right, label in expected if left != right), None)
        if mismatch is not None:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                f"verification run {mismatch} does not match the execution input",
            )
        if (
            candidate.task_id != task.manifest.task_id
            or candidate.task_manifest_hash != task.manifest_hash
            or candidate.base_commit != task.manifest.repository.base_commit
        ):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "candidate identity does not match the loaded task",
            )
        image_reference = task.manifest.repository.environment_image
        image_digest = image_reference.rsplit("@", maxsplit=1)[1]
        if verification_run.environment_image_digest != image_digest:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "verification run image digest does not match the task",
            )
        return verification, EnvironmentImage(reference=image_reference, digest=image_digest)

    @staticmethod
    def _validate_acquisition(
        *,
        task: LoadedTaskManifest,
        acquisition: RepositoryAcquisitionOutcome,
    ) -> TrustedBareRepositoryHandle:
        if not isinstance(acquisition, RepositoryAcquisitionOutcome):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "repository acquisition evidence has an invalid outer record",
            )
        acquired = acquisition.acquired_repository
        if (
            acquired is None
            or acquisition.error is not None
            or acquisition.attempt.terminal_state != "succeeded"
        ):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "original tests require a successful repository acquisition",
            )
        try:
            attempt = RepositoryAcquisitionAttempt.model_validate(
                acquisition.attempt.model_dump(mode="python", warnings=False)
            )
            metadata = RepositoryAcquisitionMetadata.model_validate(
                acquired.metadata.model_dump(mode="python", warnings=False)
            )
        except (AttributeError, ValidationError) as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "repository acquisition records failed strict revalidation",
            ) from error
        if attempt != acquisition.attempt or metadata != acquired.metadata:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "repository acquisition records are not canonical",
            )
        handle = acquired.handle
        expected = (
            (metadata.requested_url, task.manifest.repository.repository_url),
            (metadata.resolved_url, task.manifest.repository.repository_url),
            (metadata.requested_commit, task.manifest.repository.base_commit),
            (metadata.resolved_commit, task.manifest.repository.base_commit),
            (handle.repository_url, metadata.resolved_url),
            (handle.resolved_commit, metadata.resolved_commit),
            (
                attempt.repository_spec_hash,
                canonical_model_digest(task.manifest.repository),
            ),
            (attempt.policy.policy_version, metadata.acquisition_policy_version),
            (attempt.policy_hash, canonical_model_digest(attempt.policy)),
            (attempt.git_version, metadata.git_version),
            (attempt.success_metadata_hash, canonical_model_digest(metadata)),
        )
        if any(observed != required for observed, required in expected):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "repository acquisition evidence does not match the loaded task",
            )
        host = _canonical_hostname(metadata.resolved_url)
        if (
            host is None
            or host not in attempt.policy.trusted_hosts
            or metadata.object_count > attempt.policy.max_object_count
            or metadata.repository_size_bytes > attempt.policy.max_repository_bytes
            or metadata.object_database_size_bytes > attempt.policy.max_repository_bytes
            or not (attempt.started_at <= metadata.acquired_at <= attempt.ended_at)
        ):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH,
                "repository acquisition evidence violates its recorded policy",
            )
        return handle


def preflight_original_test_commands(
    task: LoadedTaskManifest,
) -> tuple[InstrumentedPytestCommand, ...]:
    """Validate every declared command before acquisition or materialisation.

    The runner calls this again at its own trust boundary.  The outer invocation
    also calls it immediately after durable start so an unsupported manifest never
    causes network access.
    """

    commands: list[InstrumentedPytestCommand] = []
    for index, declared in enumerate(task.manifest.original_test_commands):
        try:
            commands.append(instrument_pytest_command(declared.argv))
        except PytestCommandError as error:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.UNSUPPORTED_COMMAND,
                f"manifest test command {index} is outside the Phase 1 pytest subset",
            ) from error
    return tuple(commands)


def _capture_junit(
    lease: ExecutionWorkspace,
    token: PytestJUnitResultToken,
) -> tuple[CapturedPytestJUnit | None, tuple[str, ...]]:
    try:
        return lease.read_pytest_junit(token), ()
    except WorkspaceExportError as error:
        warning = f"reserved JUnit output was rejected ({error.kind.value})"
        return None, (warning,)


def _materialization_record(
    *,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
    pair: MaterializedWorkspacePair,
    canonical_diff: ArtifactReference,
    created_at: datetime,
) -> WorkspaceMaterializationRecord:
    metadata = pair.candidate.metadata
    return WorkspaceMaterializationRecord(
        schema_version="1",
        created_at=created_at,
        task_id=task.manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        candidate_id=candidate.candidate_id,
        repository_url=task.manifest.repository.repository_url,
        base_commit=candidate.base_commit,
        base_tree_id=pair.base.metadata.tree_id,
        candidate_tree_id=metadata.tree_id,
        patch_hash=candidate.patch_hash,
        patch_byte_count=metadata.patch_byte_count,
        submitted_patch=candidate.patch_artefact,
        canonical_diff=canonical_diff,
        changed_files=tuple(_changed_file_record(item) for item in metadata.changed_files),
        added_lines=metadata.added_lines,
        deleted_lines=metadata.deleted_lines,
        binary_file_count=metadata.binary_file_count,
    )


def _changed_file_record(changed: ChangedFile) -> MaterializedChangedFileRecord:
    return MaterializedChangedFileRecord(
        path=changed.path,
        added_lines=changed.added_lines,
        deleted_lines=changed.deleted_lines,
        is_binary=changed.is_binary,
    )


def _attempt_entry(
    *,
    spec: _ExecutionSpec,
    sequence: int,
    workspace_export: RecordedWorkspaceExport,
    execution: RecordedTestExecution | None,
    workspace_disposition: ExecutionWorkspaceDisposition,
) -> OriginalTestAttemptEntry:
    return OriginalTestAttemptEntry(
        sequence=sequence,
        command_index=spec.command_index,
        purpose=spec.purpose,
        role=spec.role,
        workspace_export_metadata_record=workspace_export.metadata_record,
        workspace_content_manifest=workspace_export.content_manifest,
        execution_workspace_disposition=workspace_disposition,
        execution_record=None if execution is None else execution.execution_record,
        test_record=None if execution is None else execution.test_record,
    )


def _validate_materialized_pair(
    *,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
    pair: MaterializedWorkspacePair,
) -> None:
    base = pair.base
    patched = pair.candidate
    expected_common = (
        (base.metadata.schema_version, "1"),
        (patched.metadata.schema_version, "1"),
        (base.metadata.task_id, task.manifest.task_id),
        (patched.metadata.task_id, task.manifest.task_id),
        (base.metadata.task_manifest_hash, task.manifest_hash),
        (patched.metadata.task_manifest_hash, task.manifest_hash),
        (base.metadata.repository_url, task.manifest.repository.repository_url),
        (patched.metadata.repository_url, task.manifest.repository.repository_url),
        (base.metadata.base_commit, task.manifest.repository.base_commit),
        (patched.metadata.base_commit, task.manifest.repository.base_commit),
        (patched.metadata.candidate_id, candidate.candidate_id),
        (patched.metadata.patch_hash, candidate.patch_hash),
        (patched.metadata.base_tree_id, base.metadata.tree_id),
        (base.metadata.workspace_id, base.runtime.workspace_id),
        (patched.metadata.workspace_id, patched.runtime.workspace_id),
    )
    if any(observed != expected for observed, expected in expected_common):
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "materialized workspace identities do not match the bound task and candidate",
        )
    if (
        not base.runtime.is_usable
        or not patched.runtime.is_usable
        or base.runtime.role is not WorkspaceRole.BASE
        or patched.runtime.role is not WorkspaceRole.CANDIDATE
        or base.runtime.host_path == patched.runtime.host_path
        or patched.metadata.patch_byte_count != candidate.patch_artefact.byte_count
    ):
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "materialized workspace runtime identities are invalid",
        )
    if (
        sha256_digest(patched.canonical_diff_bytes) != patched.metadata.canonical_diff_hash
        or len(patched.canonical_diff_bytes) != patched.metadata.canonical_diff_byte_count
    ):
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "materialized canonical diff does not match its metadata",
        )


def _validate_export_binding(
    *,
    lease: ExecutionWorkspace,
    source: MaterializedBaseWorkspace | MaterializedCandidateWorkspace,
    role: WorkspaceRole,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
) -> None:
    metadata = lease.metadata
    try:
        canonical_metadata = ExecutionWorkspaceExportMetadata.model_validate(
            metadata.model_dump(mode="python", warnings=False)
        )
    except (AttributeError, ValidationError) as error:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "execution workspace export metadata failed strict revalidation",
        ) from error
    if canonical_metadata != metadata:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "execution workspace export metadata is not canonical",
        )
    expected_candidate_id = candidate.candidate_id if role is WorkspaceRole.CANDIDATE else None
    expected_patch_hash = candidate.patch_hash if role is WorkspaceRole.CANDIDATE else None
    expected = (
        (lease.runtime.role, role),
        (metadata.source_role, role),
        (metadata.task_id, task.manifest.task_id),
        (metadata.task_manifest_hash, task.manifest_hash),
        (metadata.candidate_id, expected_candidate_id),
        (metadata.base_commit, task.manifest.repository.base_commit),
        (metadata.patch_hash, expected_patch_hash),
        (metadata.source_tree_id, source.metadata.tree_id),
    )
    if not lease.runtime.is_usable or any(observed != required for observed, required in expected):
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "execution workspace export does not match its bound source",
        )


def _validate_export_manifest(lease: ExecutionWorkspace) -> None:
    data = lease.content_manifest_bytes
    if not isinstance(data, bytes):
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest must be exact bytes",
        )
    metadata = lease.metadata
    if len(data) > MAX_WORKSPACE_CONTENT_MANIFEST_BYTES:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest exceeds the verifier safety limit",
        )
    if len(data) != metadata.content_manifest_byte_count:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest byte count does not match export metadata",
        )
    if len(data) > metadata.policy.max_manifest_bytes:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest exceeds its recorded manifest-byte policy",
        )
    if sha256_digest(data) != metadata.workspace_digest:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest digest does not match export metadata",
        )
    try:
        manifest = WorkspaceContentManifest.model_validate_json(data, strict=True)
    except (ValidationError, WorkspaceExportError) as error:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest failed strict validation",
        ) from error
    if canonical_json_bytes(manifest) != data:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest is not canonical JSON",
        )

    directories = {
        "/".join(parts[:depth])
        for entry in manifest.entries
        for parts in (entry.path.split("/"),)
        for depth in range(1, len(parts))
    }
    executable_count = sum(entry.git_mode == "100755" for entry in manifest.entries)
    symlink_count = sum(entry.kind is WorkspaceEntryKind.SYMLINK for entry in manifest.entries)
    maximum_depth = max(
        (entry.path.count("/") + 1 for entry in manifest.entries),
        default=0,
    )
    aggregates = (
        (metadata.file_count, len(manifest.entries), "file count"),
        (metadata.directory_count, len(directories), "directory count"),
        (
            metadata.executable_file_count,
            executable_count,
            "executable-file count",
        ),
        (metadata.symlink_count, symlink_count, "symlink count"),
        (
            metadata.total_content_bytes,
            sum(entry.byte_count for entry in manifest.entries),
            "total content bytes",
        ),
        (metadata.maximum_depth, maximum_depth, "maximum depth"),
    )
    mismatch = next(
        (label for observed, expected, label in aggregates if observed != expected), None
    )
    if mismatch is not None:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            f"workspace export metadata {mismatch} does not match its content manifest",
        )

    policy = metadata.policy
    if metadata.file_count > policy.max_files:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest exceeds its recorded file-count policy",
        )
    if metadata.file_count + metadata.directory_count > policy.max_entries:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest exceeds its recorded entry-count policy",
        )
    if metadata.total_content_bytes > policy.max_total_content_bytes:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest exceeds its recorded total-byte policy",
        )
    if metadata.maximum_depth > policy.max_depth:
        raise OriginalTestRunError(
            OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
            "workspace content manifest exceeds its recorded depth policy",
        )
    for entry in manifest.entries:
        entry_limit = (
            policy.max_symlink_target_bytes
            if entry.kind is WorkspaceEntryKind.SYMLINK
            else policy.max_file_bytes
        )
        if entry.byte_count > entry_limit:
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                "workspace content manifest entry exceeds its recorded byte policy",
            )
        encoded_path = entry.path.encode("utf-8")
        if len(encoded_path) > policy.max_path_bytes or any(
            len(component.encode("utf-8")) > policy.max_component_bytes
            for component in entry.path.split("/")
        ):
            raise OriginalTestRunError(
                OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                "workspace content manifest path exceeds its recorded path policy",
            )


def _repository_identity(
    *,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
    role: WorkspaceRole,
    workspace_digest: str,
) -> tuple[RepositoryState, BaseWorkspace | CandidateWorkspace]:
    patch_hash = None if role is WorkspaceRole.BASE else candidate.patch_hash
    repository_state = RepositoryState(
        task_id=task.manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=task.manifest.repository.base_commit,
        workspace_digest=workspace_digest,
        patch_hash=patch_hash,
        dirty_state_digest=workspace_digest,
    )
    if role is WorkspaceRole.BASE:
        workspace: BaseWorkspace | CandidateWorkspace = BaseWorkspace(
            workspace_type="base",
            base_commit=task.manifest.repository.base_commit,
            workspace_digest=workspace_digest,
        )
    else:
        workspace = CandidateWorkspace(
            workspace_type="candidate",
            candidate_id=candidate.candidate_id,
            base_commit=candidate.base_commit,
            patch_hash=candidate.patch_hash,
            workspace_digest=workspace_digest,
        )
    return repository_state, workspace


def _join_logical_paths(first: str, second: str) -> str:
    if first == ".":
        return second
    if second == ".":
        return first
    return f"{first}/{second}"


def _identity_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical_hostname(repository_url: str) -> str | None:
    host = urlsplit(repository_url).hostname
    if host is None or host.endswith("."):
        return None
    try:
        return host.encode("idna").decode("ascii").casefold()
    except UnicodeError:
        return None


def _random_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


__all__ = [
    "ORIGINAL_TEST_ENVIRONMENT",
    "DockerExecutor",
    "ExecutionWorkspace",
    "ExecutionWorkspaceDisposition",
    "MaterializedChangedFileRecord",
    "OriginalTestAttemptEntry",
    "OriginalTestAttemptRecord",
    "OriginalTestBatchRecord",
    "OriginalTestRunError",
    "OriginalTestRunFailureKind",
    "OriginalTestRunner",
    "PairedOriginalTestEvidence",
    "RecordedWorkspaceExport",
    "RetainedControlWorkspaces",
    "WorkspaceExportService",
    "WorkspaceMaterializationRecord",
    "WorkspaceMaterializationService",
    "preflight_original_test_commands",
]
