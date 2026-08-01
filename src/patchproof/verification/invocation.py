"""One orderly Phase 1 acquisition and original-test invocation.

This module is an application service over injected boundaries.  It deliberately
does not construct production Git, workspace, Docker, configuration, or retention
policy.  A caller must supply a fresh run identity and an acquisition destination
whose successful lifetime it owns.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from patchproof.artifacts import ArtifactReference
from patchproof.sandbox.git import (
    AcquiredRepository,
    GitAcquisitionError,
    RepositoryAcquisitionAttempt,
    RepositoryAcquisitionMetadata,
    RepositoryAcquisitionOutcome,
    RepositoryHandle,
)
from patchproof.sandbox.models import VerificationRun, VerificationRunStatus
from patchproof.sandbox.workspaces import PatchApplicationError, WorkspaceMaterializationError
from patchproof.serialization import canonical_json_bytes, canonical_model_digest
from patchproof.tasks import PatchCandidate
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.tasks.models import RepositorySpec
from patchproof.verification.failures import VerificationRunFailureKind
from patchproof.verification.original_tests import (
    ExecutionWorkspace,
    OriginalTestAttemptRecord,
    OriginalTestBatchRecord,
    OriginalTestRunError,
    OriginalTestRunFailureKind,
    PairedOriginalTestEvidence,
    RetainedControlWorkspaces,
    WorkspaceMaterializationRecord,
    preflight_original_test_commands,
)
from patchproof.verification.run_records import (
    VerificationRunConstructionError,
    VerificationRunCreation,
    validate_verification_run_creation,
)
from patchproof.verification.run_store import (
    EvidenceRootKind,
    StoredVerificationRun,
    VerificationRunArtifactManifest,
    VerificationRunFinalizationRecord,
    VerificationRunStartRecord,
)

Clock = Callable[[], datetime]
MonotonicClock = Callable[[], int]


class RepositoryAcquirer(Protocol):
    """Narrow acquisition boundary needed by one invocation."""

    def acquire_with_evidence(
        self,
        repository: RepositorySpec,
        *,
        destination: Path,
    ) -> RepositoryAcquisitionOutcome: ...


class OriginalTestService(Protocol):
    """Narrow original-test boundary needed by one invocation."""

    def run(
        self,
        *,
        verification_run: VerificationRunCreation,
        acquisition: RepositoryAcquisitionOutcome,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> PairedOriginalTestEvidence: ...


class AcquisitionDestinationProvider(Protocol):
    """Allocate one absent destination; successful retention remains caller-owned."""

    def allocate(self, verification_run_id: str) -> Path: ...


class VerificationRunStore(Protocol):
    """Lifecycle operations required by the invocation service."""

    def writer_operation(self) -> AbstractContextManager[None]: ...

    def assert_writer(self) -> None: ...

    def create_new(self, creation: VerificationRunCreation) -> StoredVerificationRun: ...

    def load(self, verification_run_id: str) -> StoredVerificationRun: ...

    def persist_acquisition_failure(
        self,
        verification_run_id: str,
        *,
        attempt: RepositoryAcquisitionAttempt,
        repository_spec_hash: str,
        created_at: datetime,
    ) -> ArtifactReference: ...

    def finalize_completed(
        self,
        verification_run_id: str,
        *,
        evidence: PairedOriginalTestEvidence,
        ended_at: datetime,
        execution_duration_ms: int,
    ) -> StoredVerificationRun: ...

    def finalize_failed(
        self,
        verification_run_id: str,
        *,
        failure_kind: VerificationRunFailureKind | OriginalTestRunFailureKind,
        evidence_index: ArtifactReference | None,
        evidence_index_kind: EvidenceRootKind | None,
        ended_at: datetime,
        execution_duration_ms: int,
    ) -> StoredVerificationRun: ...


class VerificationInvocationError(RuntimeError):
    """Base class for an invocation that cannot report a trustworthy outcome."""


class VerificationInvocationStartError(VerificationInvocationError):
    """The durable start record could not be established."""


class VerificationInvocationTerminalError(VerificationInvocationError):
    """Terminal progress failed while possibly retaining runtime cleanup authority."""

    def __init__(self, message: str) -> None:
        self.failure: VerificationInvocationFailure | None = None
        self.retained_workspace: ExecutionWorkspace | None = None
        self.retained_control_workspaces: RetainedControlWorkspaces | None = None
        super().__init__(message)

    def retain_runtime_context(
        self,
        *,
        failure: VerificationInvocationFailure,
        retained_workspace: ExecutionWorkspace | None = None,
        retained_control_workspaces: RetainedControlWorkspaces | None = None,
    ) -> None:
        """Attach non-persistable failure and retry authority before propagation."""

        self.failure = failure
        self.retained_workspace = retained_workspace
        self.retained_control_workspaces = retained_control_workspaces


class VerificationInvocationTimingError(VerificationInvocationTerminalError):
    """The invocation monotonic clock moved backwards."""


class VerificationInvocationFinalizationError(VerificationInvocationTerminalError):
    """Terminal publication was not proven by an exact post-finalizer reload."""

    def __init__(self, verification_run_id: str, intended_status: str) -> None:
        self.verification_run_id = verification_run_id
        self.intended_status = intended_status
        super().__init__(
            f"verification run {verification_run_id!r} could not prove "
            f"{intended_status} finalization"
        )


class _AcquisitionOutcomeValidationError(ValueError):
    """An injected acquisition boundary returned untrustworthy terminal evidence."""


@dataclass(frozen=True, slots=True)
class _EstablishedRunStart:
    """Exact start anchor observed before any external acquisition work."""

    record: VerificationRunStartRecord
    record_hash: str


@dataclass(frozen=True, slots=True)
class VerificationInvocationFailure:
    """Stable lifecycle failure plus runtime-only diagnostic context."""

    kind: VerificationRunFailureKind
    detail: str
    primary_failure_kind: VerificationRunFailureKind | None = None
    secondary_failure_kind: VerificationRunFailureKind | None = None
    cause: BaseException | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class VerificationInvocationOutcome:
    """One durably terminal invocation and any in-memory execution result."""

    stored_run: StoredVerificationRun
    evidence: PairedOriginalTestEvidence | None = None
    failure: VerificationInvocationFailure | None = None
    retained_workspace: ExecutionWorkspace | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    retained_control_workspaces: RetainedControlWorkspaces | None = field(
        default=None,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        status = self.stored_run.current_run.status
        if status is VerificationRunStatus.COMPLETED:
            if self.evidence is None or self.failure is not None:
                raise ValueError("completed invocation requires evidence and no failure")
        elif status is VerificationRunStatus.FAILED:
            if self.failure is None or self.evidence is not None:
                raise ValueError("failed invocation requires a failure and no completed evidence")
        else:
            raise ValueError("invocation outcome requires a terminal stored run")


class VerificationInvocation:
    """Create, execute, and finalize one fresh deterministic Phase 1 run."""

    def __init__(
        self,
        *,
        runs: VerificationRunStore,
        acquirer: RepositoryAcquirer,
        original_tests: OriginalTestService,
        acquisition_destinations: AcquisitionDestinationProvider,
        clock: Clock,
        monotonic_ns: MonotonicClock,
    ) -> None:
        self._runs = runs
        self._acquirer = acquirer
        self._original_tests = original_tests
        self._acquisition_destinations = acquisition_destinations
        self._clock = clock
        self._monotonic_ns = monotonic_ns

    def invoke(
        self,
        *,
        creation: VerificationRunCreation,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> VerificationInvocationOutcome:
        """Run one fresh invocation and return only after durable finalization.

        ``KeyboardInterrupt`` and other ``BaseException`` subclasses deliberately
        propagate. Cleanup is attempted only at boundaries that explicitly guarantee
        it; an interrupted acquisition can leave a partial destination. Crash recovery
        and cancellation finalization remain separate lifecycle work.
        """

        self._preflight(creation=creation, task=task, candidate=candidate)
        operation = ExitStack()
        try:
            operation.enter_context(self._runs.writer_operation())
        except Exception as error:
            run_id = creation.verification_run.verification_run_id
            raise VerificationInvocationStartError(
                f"could not durably start verification run {run_id!r}"
            ) from error
        with operation:
            return self._invoke_with_writer(
                creation=creation,
                task=task,
                candidate=candidate,
            )

    def _invoke_with_writer(
        self,
        *,
        creation: VerificationRunCreation,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> VerificationInvocationOutcome:
        run_id = creation.verification_run.verification_run_id
        try:
            self._runs.assert_writer()
            started_ns = self._monotonic_ns()
            self._runs.create_new(creation)
            started = self._runs.load(run_id)
            if not _validate_running_bundle(stored=started, creation=creation):
                raise ValueError("durable start reload differs from the requested creation")
        except Exception as error:
            raise VerificationInvocationStartError(
                f"could not durably start verification run {run_id!r}"
            ) from error
        established_start = _EstablishedRunStart(
            record=started.start,
            record_hash=started.start_record_hash,
        )

        try:
            preflight_original_test_commands(task)
        except OriginalTestRunError as error:
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=VerificationInvocationFailure(
                    kind=VerificationRunFailureKind(error.kind.value),
                    detail=error.detail,
                    cause=error,
                ),
                started_ns=started_ns,
            )
        except Exception as error:
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=VerificationInvocationFailure(
                    kind=VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE,
                    detail=f"original-test command preflight raised {type(error).__name__}",
                    cause=error,
                ),
                started_ns=started_ns,
            )

        try:
            destination = _validate_acquisition_destination(
                self._acquisition_destinations.allocate(run_id)
            )
            acquisition = self._acquirer.acquire_with_evidence(
                task.manifest.repository,
                destination=destination,
            )
            acquisition = _validate_acquisition_outcome(
                task=task,
                acquisition=acquisition,
                destination=destination,
            )
        except _AcquisitionOutcomeValidationError as error:
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=VerificationInvocationFailure(
                    kind=VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                    detail="repository acquisition boundary returned invalid terminal evidence",
                    cause=error,
                ),
                started_ns=started_ns,
            )
        except Exception as error:
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=VerificationInvocationFailure(
                    kind=VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE,
                    detail=(
                        "repository acquisition boundary raised "
                        f"{type(error).__name__} without terminal evidence"
                    ),
                    cause=error,
                ),
                started_ns=started_ns,
            )

        if acquisition.acquired_repository is None:
            return self._finalize_acquisition_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                task=task,
                acquisition=acquisition,
                started_ns=started_ns,
            )

        try:
            evidence = self._original_tests.run(
                verification_run=creation,
                acquisition=acquisition,
                task=task,
                candidate=candidate,
            )
            evidence = _validate_completed_evidence_shape(
                creation=creation,
                evidence=evidence,
            )
        except OriginalTestRunError as error:
            failure, evidence_index, evidence_index_kind = _original_test_failure(error)
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=failure,
                started_ns=started_ns,
                evidence_index=evidence_index,
                evidence_index_kind=evidence_index_kind,
                retained_workspace=getattr(error, "retained_workspace", None),
                retained_control_workspaces=getattr(
                    error,
                    "retained_control_workspaces",
                    None,
                ),
            )
        except PatchApplicationError as error:
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=VerificationInvocationFailure(
                    kind=VerificationRunFailureKind.PATCH_APPLICATION_FAILED,
                    detail=f"exact candidate patch was rejected ({error.kind.value})",
                    cause=error,
                ),
                started_ns=started_ns,
            )
        except WorkspaceMaterializationError as error:
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=VerificationInvocationFailure(
                    kind=VerificationRunFailureKind.WORKSPACE_MATERIALIZATION_FAILED,
                    detail=f"control workspace materialization failed ({error.kind.value})",
                    cause=error,
                ),
                started_ns=started_ns,
            )
        except Exception as error:
            secondary_kind, retained_control = _runtime_cleanup_context(error)
            return self._finalize_failure(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=VerificationInvocationFailure(
                    kind=VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE,
                    detail=f"original-test boundary raised {type(error).__name__}",
                    secondary_failure_kind=secondary_kind,
                    cause=error,
                ),
                started_ns=started_ns,
                retained_control_workspaces=retained_control,
            )

        ended_at, duration_ms = self._terminal_timing(started_ns)
        stored = self._finalize_completed(
            creation=creation,
            established_start=established_start,
            run_id=run_id,
            evidence=evidence,
            ended_at=ended_at,
            duration_ms=duration_ms,
        )
        return VerificationInvocationOutcome(stored_run=stored, evidence=evidence)

    @staticmethod
    def _preflight(
        *,
        creation: VerificationRunCreation,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> None:
        try:
            validate_verification_run_creation(
                creation=creation,
                task=task,
                candidate=candidate,
                harness_configuration=creation.harness_configuration,
            )
        except (AttributeError, VerificationRunConstructionError) as error:
            raise VerificationInvocationStartError(
                "verification construction does not match the supplied task and candidate"
            ) from error

    def _finalize_acquisition_failure(
        self,
        *,
        creation: VerificationRunCreation,
        established_start: _EstablishedRunStart,
        run_id: str,
        task: LoadedTaskManifest,
        acquisition: RepositoryAcquisitionOutcome,
        started_ns: int,
    ) -> VerificationInvocationOutcome:
        error = acquisition.error
        detail = (
            "repository acquisition failed without a typed error"
            if error is None
            else f"repository acquisition failed during {acquisition.attempt.terminal_stage}"
        )
        failure = VerificationInvocationFailure(
            kind=VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED,
            detail=detail,
            cause=error,
        )
        repository_spec_hash = canonical_model_digest(task.manifest.repository)
        try:
            ended_at, duration_ms = self._terminal_timing(started_ns)
        except VerificationInvocationTimingError as timing_error:
            timing_error.retain_runtime_context(failure=failure)
            raise
        except Exception as clock_error:
            wrapped_timing_error = VerificationInvocationTimingError(
                "invocation terminal clock failed; terminal timing is unknown"
            )
            wrapped_timing_error.retain_runtime_context(failure=failure)
            raise wrapped_timing_error from clock_error
        try:
            root = self._runs.persist_acquisition_failure(
                run_id,
                attempt=acquisition.attempt,
                repository_spec_hash=repository_spec_hash,
                created_at=ended_at,
            )
        except Exception as persistence_error:
            integrity_failure = VerificationInvocationFailure(
                kind=VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                detail=(
                    "repository acquisition failed and its terminal evidence "
                    f"could not be persisted ({type(persistence_error).__name__})"
                ),
                primary_failure_kind=(VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED),
                cause=persistence_error,
            )
            stored = self._finalize_failed_at(
                creation=creation,
                established_start=established_start,
                run_id=run_id,
                failure=integrity_failure,
                evidence_index=None,
                evidence_index_kind=None,
                ended_at=ended_at,
                duration_ms=duration_ms,
            )
            return VerificationInvocationOutcome(stored_run=stored, failure=integrity_failure)

        stored = self._finalize_failed_at(
            creation=creation,
            established_start=established_start,
            run_id=run_id,
            failure=failure,
            evidence_index=root,
            evidence_index_kind="repository_acquisition_failure",
            ended_at=ended_at,
            duration_ms=duration_ms,
        )
        return VerificationInvocationOutcome(stored_run=stored, failure=failure)

    def _finalize_failure(
        self,
        *,
        creation: VerificationRunCreation,
        established_start: _EstablishedRunStart,
        run_id: str,
        failure: VerificationInvocationFailure,
        started_ns: int,
        evidence_index: ArtifactReference | None = None,
        evidence_index_kind: EvidenceRootKind | None = None,
        retained_workspace: ExecutionWorkspace | None = None,
        retained_control_workspaces: RetainedControlWorkspaces | None = None,
    ) -> VerificationInvocationOutcome:
        try:
            ended_at, duration_ms = self._terminal_timing(started_ns)
        except VerificationInvocationTimingError as error:
            error.retain_runtime_context(
                failure=failure,
                retained_workspace=retained_workspace,
                retained_control_workspaces=retained_control_workspaces,
            )
            raise
        except Exception as clock_error:
            timing_error = VerificationInvocationTimingError(
                "invocation terminal clock failed; terminal timing is unknown"
            )
            timing_error.retain_runtime_context(
                failure=failure,
                retained_workspace=retained_workspace,
                retained_control_workspaces=retained_control_workspaces,
            )
            raise timing_error from clock_error
        stored = self._finalize_failed_at(
            creation=creation,
            established_start=established_start,
            run_id=run_id,
            failure=failure,
            evidence_index=evidence_index,
            evidence_index_kind=evidence_index_kind,
            ended_at=ended_at,
            duration_ms=duration_ms,
            retained_workspace=retained_workspace,
            retained_control_workspaces=retained_control_workspaces,
        )
        return VerificationInvocationOutcome(
            stored_run=stored,
            failure=failure,
            retained_workspace=retained_workspace,
            retained_control_workspaces=retained_control_workspaces,
        )

    def _terminal_timing(self, started_ns: int) -> tuple[datetime, int]:
        ended_ns = self._monotonic_ns()
        if ended_ns < started_ns:
            raise VerificationInvocationTimingError(
                "invocation monotonic clock moved backwards; terminal duration is unknown"
            )
        return self._clock(), (ended_ns - started_ns) // 1_000_000

    def _finalize_completed(
        self,
        *,
        creation: VerificationRunCreation,
        established_start: _EstablishedRunStart,
        run_id: str,
        evidence: PairedOriginalTestEvidence,
        ended_at: datetime,
        duration_ms: int,
    ) -> StoredVerificationRun:
        publication_error: Exception | None = None
        try:
            self._runs.finalize_completed(
                run_id,
                evidence=evidence,
                ended_at=ended_at,
                execution_duration_ms=duration_ms,
            )
        except Exception as error:
            publication_error = error
        recovered = self._reload_completed(
            creation=creation,
            established_start=established_start,
            run_id=run_id,
            evidence=evidence,
            ended_at=ended_at,
            duration_ms=duration_ms,
        )
        if recovered is not None:
            return recovered
        finalization_error = VerificationInvocationFinalizationError(run_id, "completed")
        if publication_error is not None:
            raise finalization_error from publication_error
        raise finalization_error

    def _finalize_failed_at(
        self,
        *,
        creation: VerificationRunCreation,
        established_start: _EstablishedRunStart,
        run_id: str,
        failure: VerificationInvocationFailure,
        evidence_index: ArtifactReference | None,
        evidence_index_kind: EvidenceRootKind | None,
        ended_at: datetime,
        duration_ms: int,
        retained_workspace: ExecutionWorkspace | None = None,
        retained_control_workspaces: RetainedControlWorkspaces | None = None,
    ) -> StoredVerificationRun:
        publication_error: Exception | None = None
        try:
            self._runs.finalize_failed(
                run_id,
                failure_kind=failure.kind,
                evidence_index=evidence_index,
                evidence_index_kind=evidence_index_kind,
                ended_at=ended_at,
                execution_duration_ms=duration_ms,
            )
        except Exception as error:
            publication_error = error
        recovered = self._reload_failed(
            creation=creation,
            established_start=established_start,
            run_id=run_id,
            failure=failure,
            evidence_index=evidence_index,
            evidence_index_kind=evidence_index_kind,
            ended_at=ended_at,
            duration_ms=duration_ms,
        )
        if recovered is not None:
            return recovered
        finalization_error = VerificationInvocationFinalizationError(run_id, "failed")
        finalization_error.retain_runtime_context(
            failure=failure,
            retained_workspace=retained_workspace,
            retained_control_workspaces=retained_control_workspaces,
        )
        if publication_error is not None:
            raise finalization_error from publication_error
        raise finalization_error

    def _reload_completed(
        self,
        *,
        creation: VerificationRunCreation,
        established_start: _EstablishedRunStart,
        run_id: str,
        evidence: PairedOriginalTestEvidence,
        ended_at: datetime,
        duration_ms: int,
    ) -> StoredVerificationRun | None:
        try:
            stored = self._runs.load(run_id)
        except Exception:
            return None
        if not _validate_terminal_bundle(
            stored=stored,
            creation=creation,
            established_start=established_start,
            intended_status=VerificationRunStatus.COMPLETED,
        ):
            return None
        run = stored.current_run
        manifest = stored.artifact_manifest
        if manifest is None:  # pragma: no cover - established by bundle validation
            return None
        root = manifest.evidence_root
        if (
            run.status is VerificationRunStatus.COMPLETED
            and run.ended_at == ended_at
            and run.execution_duration_ms == duration_ms
            and root is not None
            and root.kind == "original_test_batch"
            and root.record == evidence.batch_record
        ):
            return stored
        return None

    def _reload_failed(
        self,
        *,
        creation: VerificationRunCreation,
        established_start: _EstablishedRunStart,
        run_id: str,
        failure: VerificationInvocationFailure,
        evidence_index: ArtifactReference | None,
        evidence_index_kind: EvidenceRootKind | None,
        ended_at: datetime,
        duration_ms: int,
    ) -> StoredVerificationRun | None:
        try:
            stored = self._runs.load(run_id)
        except Exception:
            return None
        if not _validate_terminal_bundle(
            stored=stored,
            creation=creation,
            established_start=established_start,
            intended_status=VerificationRunStatus.FAILED,
        ):
            return None
        run = stored.current_run
        manifest = stored.artifact_manifest
        if manifest is None:  # pragma: no cover - established by bundle validation
            return None
        root = manifest.evidence_root
        expected_root = None
        if evidence_index is not None and evidence_index_kind is not None:
            expected_root = (evidence_index_kind, evidence_index)
        observed_root = None if root is None else (root.kind, root.record)
        if (
            run.status is VerificationRunStatus.FAILED
            and run.failure_reason == failure.kind.value
            and run.ended_at == ended_at
            and run.execution_duration_ms == duration_ms
            and observed_root == expected_root
            and manifest.failure_kind is failure.kind
        ):
            return stored
        return None


def _validate_acquisition_destination(destination: object) -> Path:
    if (
        not isinstance(destination, Path)
        or not destination.is_absolute()
        or ".." in destination.parts
    ):
        raise _AcquisitionOutcomeValidationError(
            "acquisition destination must be an absolute normalized path"
        )
    return destination


def _validate_acquisition_outcome(
    *,
    task: LoadedTaskManifest,
    acquisition: object,
    destination: Path,
) -> RepositoryAcquisitionOutcome:
    """Strictly revalidate an injected terminal acquisition result and its task binding."""

    if not isinstance(acquisition, RepositoryAcquisitionOutcome):
        raise _AcquisitionOutcomeValidationError(
            "repository acquisition evidence has an invalid outer record"
        )
    try:
        attempt = RepositoryAcquisitionAttempt.model_validate(
            acquisition.attempt.model_dump(mode="python", warnings=False)
        )
    except (AttributeError, ValidationError) as error:
        raise _AcquisitionOutcomeValidationError(
            "repository acquisition attempt failed strict revalidation"
        ) from error
    if attempt != acquisition.attempt:
        raise _AcquisitionOutcomeValidationError("repository acquisition attempt is not canonical")

    repository = task.manifest.repository
    if attempt.repository_spec_hash != canonical_model_digest(repository):
        raise _AcquisitionOutcomeValidationError(
            "repository acquisition attempt does not bind to the task"
        )

    if attempt.terminal_state == "failed":
        if acquisition.acquired_repository is not None or not isinstance(
            acquisition.error, GitAcquisitionError
        ):
            raise _AcquisitionOutcomeValidationError(
                "failed acquisition requires one typed acquisition error"
            )
        return RepositoryAcquisitionOutcome(attempt=attempt, error=acquisition.error)

    acquired = acquisition.acquired_repository
    if (
        not isinstance(acquired, AcquiredRepository)
        or acquisition.error is not None
        or not isinstance(acquired.handle, RepositoryHandle)
    ):
        raise _AcquisitionOutcomeValidationError(
            "successful acquisition requires canonical metadata and a repository handle"
        )
    try:
        metadata = RepositoryAcquisitionMetadata.model_validate(
            acquired.metadata.model_dump(mode="python", warnings=False)
        )
    except (AttributeError, ValidationError) as error:
        raise _AcquisitionOutcomeValidationError(
            "repository acquisition metadata failed strict revalidation"
        ) from error
    if metadata != acquired.metadata:
        raise _AcquisitionOutcomeValidationError("repository acquisition metadata is not canonical")
    handle = acquired.handle
    expected = (
        (metadata.requested_url, repository.repository_url),
        (metadata.resolved_url, repository.repository_url),
        (metadata.requested_commit, repository.base_commit),
        (metadata.resolved_commit, repository.base_commit),
        (handle.repository_url, metadata.resolved_url),
        (handle.resolved_commit, metadata.resolved_commit),
        (handle.object_store, destination),
        (attempt.policy.policy_version, metadata.acquisition_policy_version),
        (attempt.policy_hash, canonical_model_digest(attempt.policy)),
        (attempt.git_version, metadata.git_version),
        (attempt.success_metadata_hash, canonical_model_digest(metadata)),
    )
    if any(observed != required for observed, required in expected):
        raise _AcquisitionOutcomeValidationError(
            "repository acquisition result does not match its requested task or destination"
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
        raise _AcquisitionOutcomeValidationError(
            "repository acquisition result exceeds or disagrees with its recorded policy"
        )
    return RepositoryAcquisitionOutcome(
        attempt=attempt,
        acquired_repository=AcquiredRepository(metadata=metadata, handle=handle),
    )


def _validate_completed_evidence_shape(
    *,
    creation: VerificationRunCreation,
    evidence: object,
) -> PairedOriginalTestEvidence:
    """Reject false-success values before asking the durable store to traverse their graph."""

    if not isinstance(evidence, PairedOriginalTestEvidence):
        raise TypeError("original-test boundary must return PairedOriginalTestEvidence")
    try:
        batch = OriginalTestBatchRecord.model_validate(
            evidence.batch.model_dump(mode="python", warnings=False)
        )
        attempt = OriginalTestAttemptRecord.model_validate(
            evidence.attempt.model_dump(mode="python", warnings=False)
        )
        materialization = WorkspaceMaterializationRecord.model_validate(
            evidence.materialization.model_dump(mode="python", warnings=False)
        )
        references = tuple(
            ArtifactReference.model_validate(reference.model_dump(mode="python", warnings=False))
            for reference in (
                evidence.batch_record,
                evidence.attempt_record,
                evidence.acquisition_attempt_record,
                evidence.acquisition_metadata_record,
                evidence.materialization_record,
                evidence.canonical_diff,
            )
        )
    except (AttributeError, TypeError, ValidationError) as error:
        raise TypeError("original-test evidence failed strict structural revalidation") from error
    if (
        batch != evidence.batch
        or attempt != evidence.attempt
        or materialization != evidence.materialization
        or references
        != (
            evidence.batch_record,
            evidence.attempt_record,
            evidence.acquisition_attempt_record,
            evidence.acquisition_metadata_record,
            evidence.materialization_record,
            evidence.canonical_diff,
        )
    ):
        raise TypeError("original-test evidence contains non-canonical records")

    running = creation.verification_run
    identity = (
        running.verification_run_id,
        running.task_id,
        running.task_manifest_hash,
        running.candidate_id,
        running.base_commit,
        running.patch_hash,
    )
    if (
        (
            batch.verification_run_id,
            batch.task_id,
            batch.task_manifest_hash,
            batch.candidate_id,
            batch.base_commit,
            batch.patch_hash,
        )
        != identity
        or (
            attempt.verification_run_id,
            attempt.task_id,
            attempt.task_manifest_hash,
            attempt.candidate_id,
            attempt.base_commit,
            attempt.patch_hash,
        )
        != identity
        or attempt.state != "succeeded"
        or batch.attempt_record != evidence.attempt_record
        or batch.acquisition_attempt_record != evidence.acquisition_attempt_record
        or batch.acquisition_metadata_record != evidence.acquisition_metadata_record
        or batch.materialization_record != evidence.materialization_record
        or batch.canonical_diff != evidence.canonical_diff
        or materialization.task_id != running.task_id
        or materialization.task_manifest_hash != running.task_manifest_hash
        or materialization.candidate_id != running.candidate_id
        or materialization.base_commit != running.base_commit
        or materialization.patch_hash != running.patch_hash
    ):
        raise TypeError("original-test evidence does not bind to the verification start")
    if not isinstance(evidence.workspace_exports, tuple) or not isinstance(
        evidence.test_executions, tuple
    ):
        raise TypeError("original-test child evidence collections must be tuples")
    return evidence


def _canonical_hostname(repository_url: str) -> str | None:
    host = urlsplit(repository_url).hostname
    if host is None or host.endswith("."):
        return None
    try:
        return host.encode("idna").decode("ascii").casefold()
    except UnicodeError:
        return None


def _validate_terminal_bundle(
    *,
    stored: object,
    creation: VerificationRunCreation,
    established_start: _EstablishedRunStart,
    intended_status: VerificationRunStatus,
) -> bool:
    """Validate the exact reloaded terminal bundle, including its final anchor."""

    if not isinstance(stored, StoredVerificationRun):
        return False
    if (
        stored.creation != creation
        or stored.start != established_start.record
        or stored.start_record_hash != established_start.record_hash
        or stored.finalization is None
        or stored.artifact_manifest is None
        or stored.terminal_run is None
    ):
        return False
    try:
        start = VerificationRunStartRecord.model_validate(
            stored.start.model_dump(mode="python", warnings=False)
        )
        finalization = VerificationRunFinalizationRecord.model_validate(
            stored.finalization.model_dump(mode="python", warnings=False)
        )
        manifest = VerificationRunArtifactManifest.model_validate(
            stored.artifact_manifest.model_dump(mode="python", warnings=False)
        )
        terminal = VerificationRun.model_validate(
            stored.terminal_run.model_dump(mode="python", warnings=False)
        )
    except (AttributeError, ValidationError):
        return False
    if (
        start != stored.start
        or finalization != stored.finalization
        or manifest != stored.artifact_manifest
        or terminal != stored.terminal_run
        or stored.start_record_hash != canonical_model_digest(start)
        or finalization.start_record_hash != stored.start_record_hash
        or finalization.artifact_manifest_record.digest != canonical_model_digest(manifest)
        or finalization.terminal_run_record.digest != canonical_model_digest(terminal)
        or finalization.finalized_at != manifest.created_at
        or finalization.finalized_at != terminal.ended_at
    ):
        return False

    running = creation.verification_run
    run_key = hashlib.sha256(running.verification_run_id.encode("utf-8")).hexdigest()
    if (
        start.verification_run_id != running.verification_run_id
        or finalization.verification_run_id != running.verification_run_id
        or manifest.verification_run_id != running.verification_run_id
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
        or terminal.status is not intended_status
        or not _reference_matches_model(
            finalization.artifact_manifest_record,
            manifest,
            logical_name=f"verification-runs/{run_key}/artifact-manifest.json",
        )
        or not _reference_matches_model(
            finalization.terminal_run_record,
            terminal,
            logical_name=f"verification-runs/{run_key}/run-terminal.json",
        )
    ):
        return False
    terminal_payload = running.model_dump(mode="python", warnings=False)
    terminal_payload.update(
        status=intended_status,
        ended_at=terminal.ended_at,
        execution_duration_ms=terminal.execution_duration_ms,
        failure_reason=None if manifest.failure_kind is None else manifest.failure_kind.value,
        execution_ids=manifest.execution_ids,
        test_result_ids=manifest.test_result_ids,
        artifact_manifest_ids=(canonical_model_digest(manifest),),
    )
    try:
        expected_terminal = VerificationRun.model_validate(terminal_payload)
    except ValidationError:
        return False
    return terminal == expected_terminal


def _validate_running_bundle(
    *,
    stored: object,
    creation: VerificationRunCreation,
) -> bool:
    """Require an exact, anchor-backed running creation before external work begins."""

    if not isinstance(stored, StoredVerificationRun):
        return False
    if (
        stored.creation != creation
        or stored.finalization is not None
        or stored.artifact_manifest is not None
        or stored.terminal_run is not None
    ):
        return False
    try:
        start = VerificationRunStartRecord.model_validate(
            stored.start.model_dump(mode="python", warnings=False)
        )
    except (AttributeError, ValidationError):
        return False
    run_key = hashlib.sha256(
        creation.verification_run.verification_run_id.encode("utf-8")
    ).hexdigest()
    return (
        start == stored.start
        and stored.start_record_hash == canonical_model_digest(start)
        and start.verification_run_id == creation.verification_run.verification_run_id
        and start.harness_configuration_record.digest
        == canonical_model_digest(creation.harness_configuration)
        and start.verification_input_record.digest
        == canonical_model_digest(creation.verification_input)
        and start.running_run_record.digest == canonical_model_digest(creation.verification_run)
        and _reference_matches_model(
            start.harness_configuration_record,
            creation.harness_configuration,
            logical_name=f"verification-runs/{run_key}/harness-configuration.json",
        )
        and _reference_matches_model(
            start.verification_input_record,
            creation.verification_input,
            logical_name=f"verification-runs/{run_key}/verification-input.json",
        )
        and _reference_matches_model(
            start.running_run_record,
            creation.verification_run,
            logical_name=f"verification-runs/{run_key}/run-start.json",
        )
        and stored.current_run.status is VerificationRunStatus.RUNNING
    )


def _reference_matches_model(
    reference: ArtifactReference,
    model: BaseModel,
    *,
    logical_name: str,
) -> bool:
    payload = canonical_json_bytes(model)
    return (
        reference.digest == canonical_model_digest(model)
        and reference.byte_count == len(payload)
        and reference.media_type == "application/json"
        and reference.producer == "patchproof.verification-run-store@1"
        and reference.logical_name == logical_name
    )


def _runtime_cleanup_context(
    error: Exception,
) -> tuple[VerificationRunFailureKind | None, RetainedControlWorkspaces | None]:
    secondary = getattr(error, "secondary_failure_kind", None)
    retained = getattr(error, "retained_control_workspaces", None)
    kind = (
        VerificationRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
        if secondary is OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
        else None
    )
    return kind, retained if isinstance(retained, RetainedControlWorkspaces) else None


def _original_test_failure(
    error: OriginalTestRunError,
) -> tuple[
    VerificationInvocationFailure,
    ArtifactReference | None,
    EvidenceRootKind | None,
]:
    """Normalize even a mutated injected error without abandoning the running start."""

    try:
        kind = VerificationRunFailureKind(error.kind.value)
        detail = error.detail if isinstance(error.detail, str) else "invalid failure detail"
    except (AttributeError, ValueError):
        return (
            VerificationInvocationFailure(
                kind=VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE,
                detail="original-test boundary raised an invalid typed failure",
                cause=error,
            ),
            None,
            None,
        )
    secondary, _retained = _runtime_cleanup_context(error)
    evidence_index = getattr(error, "evidence_index", None)
    evidence_index_kind = getattr(error, "evidence_index_kind", None)
    if (
        (evidence_index is None) != (evidence_index_kind is None)
        or (evidence_index is not None and not isinstance(evidence_index, ArtifactReference))
        or evidence_index_kind not in {None, "original_test_batch", "original_test_attempt"}
    ):
        return (
            VerificationInvocationFailure(
                kind=VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED,
                detail="original-test failure carried an invalid durable evidence index",
                primary_failure_kind=kind,
                secondary_failure_kind=secondary,
                cause=error,
            ),
            None,
            None,
        )
    normalized_index_kind: EvidenceRootKind | None
    if evidence_index_kind == "original_test_batch":
        normalized_index_kind = "original_test_batch"
    elif evidence_index_kind == "original_test_attempt":
        normalized_index_kind = "original_test_attempt"
    else:
        normalized_index_kind = None
    return (
        VerificationInvocationFailure(
            kind=kind,
            detail=detail,
            secondary_failure_kind=secondary,
            cause=error,
        ),
        evidence_index,
        normalized_index_kind,
    )


__all__ = [
    "AcquisitionDestinationProvider",
    "OriginalTestService",
    "RepositoryAcquirer",
    "VerificationInvocation",
    "VerificationInvocationError",
    "VerificationInvocationFailure",
    "VerificationInvocationFinalizationError",
    "VerificationInvocationOutcome",
    "VerificationInvocationStartError",
    "VerificationInvocationTerminalError",
    "VerificationInvocationTimingError",
    "VerificationRunStore",
]
