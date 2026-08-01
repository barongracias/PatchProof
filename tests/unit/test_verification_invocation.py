"""Tests for the thin durable verification invocation service."""

from __future__ import annotations

import hashlib
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from patchproof.artifacts import ArtifactReference, LocalArtifactStore
from patchproof.sandbox.git import (
    AcquiredRepository,
    GitAcquisitionError,
    RepositoryAcquisitionAttempt,
    RepositoryAcquisitionMetadata,
    RepositoryAcquisitionOutcome,
    RepositoryAcquisitionPolicyEvidence,
    RepositoryHandle,
)
from patchproof.sandbox.models import (
    ExecutionPurpose,
    NetworkPolicy,
    SandboxIdentity,
    SandboxLimits,
    ToolVersion,
    VerificationRun,
    VerificationRunStatus,
)
from patchproof.sandbox.workspaces import (
    MaterializedWorkspacePair,
    PatchApplicationError,
    PatchFailureKind,
    WorkspaceFailureKind,
    WorkspaceMaterializationError,
    WorkspaceRole,
)
from patchproof.serialization import canonical_json_bytes, canonical_model_digest
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.tasks.models import (
    IssueSpec,
    PatchCandidate,
    RepositorySpec,
    SourceProvenance,
    TaskManifest,
    TestCommand,
)
from patchproof.verification.failures import VerificationRunFailureKind
from patchproof.verification.invocation import (
    VerificationInvocation,
    VerificationInvocationFinalizationError,
    VerificationInvocationOutcome,
    VerificationInvocationStartError,
    VerificationInvocationTimingError,
    VerificationRunStore,
)
from patchproof.verification.original_tests import (
    ExecutionWorkspace,
    ExecutionWorkspaceDisposition,
    OriginalTestAttemptEntry,
    OriginalTestAttemptRecord,
    OriginalTestBatchRecord,
    OriginalTestRunError,
    OriginalTestRunFailureKind,
    PairedOriginalTestEvidence,
    RetainedControlWorkspaces,
    WorkspaceMaterializationRecord,
    WorkspaceMaterializationService,
)
from patchproof.verification.pytest_junit import PytestJUnitLimits
from patchproof.verification.run_records import (
    VerificationRunCreation,
    VerifierSourceIdentity,
    create_original_test_harness_configuration,
    create_running_verification_run,
)
from patchproof.verification.run_store import (
    EvidenceRootKind,
    LocalVerificationRunStore,
    StoredVerificationRun,
    VerificationRunArtifactManifest,
    VerificationRunEvidenceRoot,
    VerificationRunFinalizationRecord,
)

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
END = NOW + timedelta(seconds=3)
COMMIT = "a" * 40
IMAGE_DIGEST = "sha256:" + ("b" * 64)


def _model_reference(
    model: VerificationRunArtifactManifest | VerificationRun,
    *,
    logical_name: str,
) -> ArtifactReference:
    payload = canonical_json_bytes(model)
    return ArtifactReference(
        digest=canonical_model_digest(model),
        byte_count=len(payload),
        media_type="application/json",
        producer="patchproof.verification-run-store@1",
        logical_name=logical_name,
    )


def _reference(seed: str, logical_name: str) -> ArtifactReference:
    return ArtifactReference(
        digest="sha256:" + (seed * 64),
        byte_count=1,
        media_type="application/json",
        producer="tests@1",
        logical_name=logical_name,
    )


class _Destination:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls: list[str] = []

    def allocate(self, verification_run_id: str) -> Path:
        self.calls.append(verification_run_id)
        return self.path


class _Acquirer:
    def __init__(self, result: RepositoryAcquisitionOutcome | BaseException) -> None:
        self.result = result
        self.calls = 0

    def acquire_with_evidence(
        self,
        repository: RepositorySpec,
        *,
        destination: Path,
    ) -> RepositoryAcquisitionOutcome:
        del repository, destination
        self.calls += 1
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _Runner:
    def __init__(self, result: PairedOriginalTestEvidence | BaseException) -> None:
        self.result = result
        self.calls = 0

    def run(
        self,
        *,
        verification_run: VerificationRunCreation,
        acquisition: RepositoryAcquisitionOutcome,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
    ) -> PairedOriginalTestEvidence:
        del verification_run, acquisition, task, candidate
        self.calls += 1
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _CompletingStore:
    """Use the real start/failure store and fake only completed evidence validation."""

    def __init__(self, store: LocalVerificationRunStore) -> None:
        self.store = store
        self.completed_calls = 0
        self.failed_calls = 0
        self.completed_run: StoredVerificationRun | None = None

    def assert_writer(self) -> None:
        self.store.assert_writer()

    def writer_operation(self) -> AbstractContextManager[None]:
        return self.store.writer_operation()

    def create_new(self, creation: VerificationRunCreation) -> StoredVerificationRun:
        return self.store.create_new(creation)

    def load(self, verification_run_id: str) -> StoredVerificationRun:
        if (
            self.completed_run is not None
            and self.completed_run.current_run.verification_run_id == verification_run_id
        ):
            return self.completed_run
        return self.store.load(verification_run_id)

    def persist_acquisition_failure(
        self,
        verification_run_id: str,
        *,
        attempt: RepositoryAcquisitionAttempt,
        repository_spec_hash: str,
        created_at: datetime,
    ) -> ArtifactReference:
        return self.store.persist_acquisition_failure(
            verification_run_id,
            attempt=attempt,
            repository_spec_hash=repository_spec_hash,
            created_at=created_at,
        )

    def finalize_completed(
        self,
        verification_run_id: str,
        *,
        evidence: PairedOriginalTestEvidence,
        ended_at: datetime,
        execution_duration_ms: int,
    ) -> StoredVerificationRun:
        self.completed_calls += 1
        stored = self.store.load(verification_run_id)
        running = stored.creation.verification_run
        manifest = VerificationRunArtifactManifest(
            schema_version="1",
            manifest_version="verification-run-artifact-roots-v1",
            canonicalization_version="canonical-json-v1",
            created_at=ended_at,
            verification_run_id=verification_run_id,
            task_id=running.task_id,
            task_manifest_hash=running.task_manifest_hash,
            candidate_id=running.candidate_id,
            base_commit=running.base_commit,
            patch_hash=running.patch_hash,
            evidence_coverage="complete_original_test_batch",
            evidence_root=VerificationRunEvidenceRoot(
                kind="original_test_batch",
                record=evidence.batch_record,
            ),
            construction_records=(
                stored.start.harness_configuration_record,
                stored.start.verification_input_record,
                stored.start.running_run_record,
            ),
            execution_ids=(),
            test_result_ids=(),
            failure_kind=None,
        )
        manifest_reference = _model_reference(
            manifest,
            logical_name=(
                "verification-runs/"
                f"{hashlib.sha256(verification_run_id.encode()).hexdigest()}/"
                "artifact-manifest.json"
            ),
        )
        terminal_payload = running.model_dump(mode="python", warnings=False)
        terminal_payload.update(
            status=VerificationRunStatus.COMPLETED,
            ended_at=ended_at,
            execution_duration_ms=execution_duration_ms,
            artifact_manifest_ids=(manifest_reference.digest,),
        )
        terminal = VerificationRun.model_validate(terminal_payload)
        terminal_reference = _model_reference(
            terminal,
            logical_name=(
                "verification-runs/"
                f"{hashlib.sha256(verification_run_id.encode()).hexdigest()}/run-terminal.json"
            ),
        )
        finalization = VerificationRunFinalizationRecord(
            schema_version="1",
            record_version="verification-run-store-v1",
            canonicalization_version="canonical-json-v1",
            finalized_at=ended_at,
            verification_run_id=verification_run_id,
            start_record_hash=stored.start_record_hash,
            artifact_manifest_record=manifest_reference,
            terminal_run_record=terminal_reference,
        )
        self.completed_run = replace(
            stored,
            finalization=finalization,
            artifact_manifest=manifest,
            terminal_run=terminal,
        )
        return self.completed_run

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
        self.failed_calls += 1
        return self.store.finalize_failed(
            verification_run_id,
            failure_kind=failure_kind,
            evidence_index=evidence_index,
            evidence_index_kind=evidence_index_kind,
            ended_at=ended_at,
            execution_duration_ms=execution_duration_ms,
        )


class _RaiseAfterFailedStore(_CompletingStore):
    def finalize_failed(self, *args: object, **kwargs: object) -> StoredVerificationRun:
        self.failed_calls += 1
        self.store.finalize_failed(*args, **kwargs)  # type: ignore[arg-type]
        raise RuntimeError("simulated failure after terminal publication")


def _inputs(
    tmp_path: Path,
    *,
    run_id: str = "verification-run-1",
    command: tuple[str, ...] = ("python", "-m", "pytest", "-q"),
) -> tuple[
    LocalArtifactStore,
    LoadedTaskManifest,
    PatchCandidate,
    VerificationRunCreation,
]:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    provenance = SourceProvenance(
        source_name="fixture",
        source_record_id="task-1",
        imported_at=NOW,
        importer_version="tests@1",
    )
    manifest = TaskManifest(
        schema_version="1",
        task_id="fixture/invocation",
        revision=1,
        title="Invoke original tests",
        issue=IssueSpec(
            description="Retain every terminal path.",
            source_type="fixture",
            source_id="issue-1",
        ),
        repository=RepositorySpec(
            schema_version="1",
            repository_url="https://github.com/example/project.git",
            base_commit=COMMIT,
            vcs_type="git",
            checkout_subdirectory=".",
            python_version="3.12",
            environment_image=f"registry.example/patchproof@{IMAGE_DIGEST}",
        ),
        original_test_commands=(TestCommand(argv=command, working_directory="."),),
        source_provenance=provenance,
    )
    manifest_bytes = canonical_json_bytes(manifest)
    task = LoadedTaskManifest(
        manifest=manifest,
        manifest_hash=canonical_model_digest(manifest),
        source_hash=canonical_model_digest(manifest),
        source_size_bytes=len(manifest_bytes),
        source_format="json",
        source_label="fixture.json",
        original_bytes=manifest_bytes,
        canonical_bytes=manifest_bytes,
    )
    patch = artifacts.put(
        b"diff --git a/a.py b/a.py\n",
        media_type="text/x-diff",
        producer="tests@1",
        logical_name="candidates/candidate-1/submitted.diff",
    )
    candidate = PatchCandidate(
        schema_version="1",
        candidate_id="candidate-1",
        task_id=manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=COMMIT,
        patch_artefact=patch,
        patch_format="unified_diff",
        patch_hash=patch.digest,
        producer_type="imported",
        recorded_at=NOW,
        source_provenance=provenance,
    )
    sandbox = SandboxIdentity(
        policy_name="local-docker",
        policy_version="local-docker-v1",
        limits=SandboxLimits(
            cpu_millicores=1_000,
            memory_bytes=256 * 1024 * 1024,
            swap_bytes=0,
            process_limit=64,
            open_file_limit=256,
            writable_storage_bytes=128 * 1024 * 1024,
            stdout_max_bytes=1024 * 1024,
            stderr_max_bytes=1024 * 1024,
            timeout_ms=30_000,
            network_policy=NetworkPolicy.NONE,
        ),
    )
    configuration = create_original_test_harness_configuration(
        sandbox=sandbox,
        writable_tmpfs_bytes=16 * 1024 * 1024,
        run_as_uid=1000,
        run_as_gid=1000,
        max_patch_bytes=16 * 1024 * 1024,
        junit_limits=PytestJUnitLimits(),
    )
    creation = create_running_verification_run(
        task=task,
        candidate=candidate,
        harness_configuration=configuration,
        verifier_source=VerifierSourceIdentity(
            schema_version="1",
            provenance="caller_asserted",
            revision="c" * 40,
            dirty=False,
        ),
        tool_versions=(ToolVersion(name="patchproof", version="0.1.0"),),
        clock=lambda: NOW,
        id_factory=lambda _prefix: run_id,
    )
    return artifacts, task, candidate, creation


def _policy() -> RepositoryAcquisitionPolicyEvidence:
    return RepositoryAcquisitionPolicyEvidence(
        policy_version="git-acquisition-v1",
        trusted_hosts=("github.com",),
        max_object_count=10_000,
        max_repository_bytes=128 * 1024 * 1024,
        max_repository_entries=100_000,
        max_repository_depth=64,
        command_timeout_ms=30_000,
        output_limit_bytes=1024 * 1024,
        git_executable_content_digest="sha256:" + ("d" * 64),
    )


def _acquisition(
    task: LoadedTaskManifest,
    tmp_path: Path,
    *,
    succeeded: bool,
) -> RepositoryAcquisitionOutcome:
    policy = _policy()
    repository_hash = canonical_model_digest(task.manifest.repository)
    if not succeeded:
        error = GitAcquisitionError("clone", "bounded clone failed")
        attempt = RepositoryAcquisitionAttempt(
            started_at=NOW,
            ended_at=NOW + timedelta(seconds=1),
            duration_ms=1_000,
            repository_spec_hash=repository_hash,
            policy=policy,
            policy_hash=canonical_model_digest(policy),
            git_version="git version 2.50.0",
            terminal_state="failed",
            terminal_stage="clone",
            failure_kind="command_failed",
            cleanup_disposition="removed",
            commands=(),
        )
        return RepositoryAcquisitionOutcome(attempt=attempt, error=error)

    metadata = RepositoryAcquisitionMetadata(
        acquired_at=NOW + timedelta(seconds=1),
        requested_url=task.manifest.repository.repository_url,
        resolved_url=task.manifest.repository.repository_url,
        requested_commit=COMMIT,
        resolved_commit=COMMIT,
        object_format="sha1",
        git_version="git version 2.50.0",
        acquisition_policy_version=policy.policy_version,
        object_count=10,
        repository_size_bytes=1024,
        object_database_size_bytes=512,
    )
    attempt = RepositoryAcquisitionAttempt(
        started_at=NOW,
        ended_at=NOW + timedelta(seconds=1),
        duration_ms=1_000,
        repository_spec_hash=repository_hash,
        policy=policy,
        policy_hash=canonical_model_digest(policy),
        git_version=metadata.git_version,
        terminal_state="succeeded",
        terminal_stage="complete",
        cleanup_disposition="retained",
        commands=(),
        success_metadata_hash=canonical_model_digest(metadata),
    )
    return RepositoryAcquisitionOutcome(
        attempt=attempt,
        acquired_repository=AcquiredRepository(
            metadata=metadata,
            handle=RepositoryHandle(
                object_store=tmp_path / "repository.git",
                repository_url=metadata.resolved_url,
                resolved_commit=metadata.resolved_commit,
            ),
        ),
    )


def _evidence(
    creation: VerificationRunCreation,
    candidate: PatchCandidate,
) -> PairedOriginalTestEvidence:
    """Create typed, identity-bound evidence for the invocation boundary fake."""

    run = creation.verification_run
    acquisition_attempt = _reference("1", "fixture/acquisition-attempt.json")
    acquisition_metadata = _reference("2", "fixture/acquisition-metadata.json")
    materialization_record = _reference("3", "fixture/materialization.json")
    canonical_diff = _reference("4", "fixture/canonical.diff")
    base_export = _reference("5", "fixture/base-export.json")
    candidate_export = _reference("6", "fixture/candidate-export.json")
    base_manifest = _reference("7", "fixture/base-manifest.json")
    candidate_manifest = _reference("8", "fixture/candidate-manifest.json")
    base_execution = _reference("9", "fixture/base-execution.json")
    base_test = _reference("a", "fixture/base-test.json")
    candidate_execution = _reference("b", "fixture/candidate-execution.json")
    candidate_test = _reference("c", "fixture/candidate-test.json")
    attempt_record = _reference("d", "fixture/attempt.json")
    batch_record = _reference("e", "fixture/batch.json")
    materialization = WorkspaceMaterializationRecord(
        schema_version="1",
        created_at=END,
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        candidate_id=run.candidate_id,
        repository_url="https://github.com/example/project.git",
        base_commit=run.base_commit,
        base_tree_id="d" * 40,
        candidate_tree_id="e" * 40,
        patch_hash=run.patch_hash,
        patch_byte_count=candidate.patch_artefact.byte_count,
        submitted_patch=candidate.patch_artefact,
        canonical_diff=canonical_diff,
        changed_files=(),
        added_lines=0,
        deleted_lines=0,
        binary_file_count=0,
    )
    entries = (
        OriginalTestAttemptEntry(
            sequence=0,
            command_index=0,
            purpose=ExecutionPurpose.BASELINE_TEST,
            role=WorkspaceRole.BASE,
            workspace_export_metadata_record=base_export,
            workspace_content_manifest=base_manifest,
            execution_workspace_disposition=ExecutionWorkspaceDisposition.REMOVED,
            execution_record=base_execution,
            test_record=base_test,
        ),
        OriginalTestAttemptEntry(
            sequence=1,
            command_index=0,
            purpose=ExecutionPurpose.CANDIDATE_TEST,
            role=WorkspaceRole.CANDIDATE,
            workspace_export_metadata_record=candidate_export,
            workspace_content_manifest=candidate_manifest,
            execution_workspace_disposition=ExecutionWorkspaceDisposition.REMOVED,
            execution_record=candidate_execution,
            test_record=candidate_test,
        ),
    )
    attempt = OriginalTestAttemptRecord(
        schema_version="1",
        updated_at=END,
        verification_run_id=run.verification_run_id,
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        candidate_id=run.candidate_id,
        base_commit=run.base_commit,
        patch_hash=run.patch_hash,
        declared_command_count=1,
        acquisition_attempt_record=acquisition_attempt,
        acquisition_metadata_record=acquisition_metadata,
        materialization_record=materialization_record,
        canonical_diff=canonical_diff,
        state="succeeded",
        entries=entries,
    )
    batch = OriginalTestBatchRecord(
        schema_version="1",
        created_at=END,
        verification_run_id=run.verification_run_id,
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        candidate_id=run.candidate_id,
        base_commit=run.base_commit,
        patch_hash=run.patch_hash,
        environment_image_digest=run.environment_image_digest,
        sandbox_policy_version=run.sandbox_policy_version,
        declared_command_count=1,
        acquisition_attempt_record=acquisition_attempt,
        acquisition_metadata_record=acquisition_metadata,
        materialization_record=materialization_record,
        attempt_record=attempt_record,
        submitted_patch=candidate.patch_artefact,
        canonical_diff=canonical_diff,
        workspace_export_metadata_records=(base_export, candidate_export),
        workspace_content_manifests=(base_manifest, candidate_manifest),
        baseline_execution_records=(base_execution,),
        baseline_test_records=(base_test,),
        candidate_execution_records=(candidate_execution,),
        candidate_test_records=(candidate_test,),
    )
    return PairedOriginalTestEvidence(
        batch=batch,
        batch_record=batch_record,
        attempt=attempt,
        attempt_record=attempt_record,
        acquisition_attempt_record=acquisition_attempt,
        acquisition_metadata_record=acquisition_metadata,
        materialization=materialization,
        materialization_record=materialization_record,
        canonical_diff=canonical_diff,
        workspace_exports=(),
        test_executions=(),
    )


def _invoke(
    *,
    store: VerificationRunStore,
    acquirer: _Acquirer,
    runner: _Runner,
    destination: _Destination,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
    creation: VerificationRunCreation,
    monotonic_values: tuple[int, ...] = (0, 3_000_000_000),
) -> VerificationInvocationOutcome:
    ticks = iter(monotonic_values)
    service = VerificationInvocation(
        runs=store,
        acquirer=acquirer,
        original_tests=runner,
        acquisition_destinations=destination,
        clock=lambda: END,
        monotonic_ns=lambda: next(ticks),
    )
    return service.invoke(creation=creation, task=task, candidate=candidate)


def test_success_creates_acquires_runs_and_completes_in_order(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _CompletingStore(LocalVerificationRunStore(artifacts))
    evidence = _evidence(creation, candidate)
    runner = _Runner(evidence)
    acquirer = _Acquirer(_acquisition(task, tmp_path, succeeded=True))
    destination = _Destination(tmp_path / "repository.git")

    outcome = _invoke(
        store=store,
        acquirer=acquirer,
        runner=runner,
        destination=destination,
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.stored_run.current_run.status is VerificationRunStatus.COMPLETED
    assert outcome.evidence is evidence
    assert outcome.failure is None
    assert acquirer.calls == runner.calls == store.completed_calls == 1
    assert store.failed_calls == 0
    assert destination.calls == [creation.verification_run.verification_run_id]


def test_malformed_runner_success_is_finalized_as_failure(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _CompletingStore(LocalVerificationRunStore(artifacts))

    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=True)),
        runner=_Runner(cast(PairedOriginalTestEvidence, object())),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE
    assert outcome.stored_run.current_run.status is VerificationRunStatus.FAILED
    assert store.completed_calls == 0
    assert store.failed_calls == 1


def test_completed_finalizer_return_is_ignored_in_favour_of_exact_reload(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)

    class _WrongReturnStore(_CompletingStore):
        def finalize_completed(
            self,
            verification_run_id: str,
            *,
            evidence: PairedOriginalTestEvidence,
            ended_at: datetime,
            execution_duration_ms: int,
        ) -> StoredVerificationRun:
            super().finalize_completed(
                verification_run_id,
                evidence=evidence,
                ended_at=ended_at,
                execution_duration_ms=execution_duration_ms,
            )
            return self.store.load(verification_run_id)

    store = _WrongReturnStore(LocalVerificationRunStore(artifacts))
    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=True)),
        runner=_Runner(_evidence(creation, candidate)),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.stored_run.current_run.status is VerificationRunStatus.COMPLETED
    assert outcome.stored_run.finalization is not None


def test_failed_acquisition_is_rooted_and_runner_is_not_called(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    local_store = LocalVerificationRunStore(artifacts)
    store = _CompletingStore(local_store)
    runner = _Runner(cast(PairedOriginalTestEvidence, object()))

    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=False)),
        runner=runner,
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED
    assert outcome.stored_run.current_run.status is VerificationRunStatus.FAILED
    assert runner.calls == 0
    manifest = local_store.load(creation.verification_run.verification_run_id).artifact_manifest
    assert manifest is not None
    assert manifest.evidence_coverage == "repository_acquisition_failure"
    assert manifest.evidence_root is not None
    assert manifest.evidence_root.kind == "repository_acquisition_failure"


def test_failed_acquisition_persistence_failure_is_truthfully_unindexed(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)

    class _PersistenceFailingStore(_CompletingStore):
        def persist_acquisition_failure(
            self,
            verification_run_id: str,
            *,
            attempt: RepositoryAcquisitionAttempt,
            repository_spec_hash: str,
            created_at: datetime,
        ) -> ArtifactReference:
            del verification_run_id, attempt, repository_spec_hash, created_at
            raise RuntimeError("simulated persistence failure")

    store = _PersistenceFailingStore(LocalVerificationRunStore(artifacts))
    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=False)),
        runner=_Runner(cast(PairedOriginalTestEvidence, object())),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert outcome.failure.primary_failure_kind is (
        VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED
    )
    assert outcome.stored_run.artifact_manifest is not None
    assert outcome.stored_run.artifact_manifest.evidence_root is None


def test_unsupported_command_is_finalized_before_network_access(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(
        tmp_path,
        command=("python", "setup.py", "test"),
    )
    store = _CompletingStore(LocalVerificationRunStore(artifacts))
    acquirer = _Acquirer(_acquisition(task, tmp_path, succeeded=True))
    runner = _Runner(cast(PairedOriginalTestEvidence, object()))
    destination = _Destination(tmp_path / "repository.git")

    outcome = _invoke(
        store=store,
        acquirer=acquirer,
        runner=runner,
        destination=destination,
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.UNSUPPORTED_COMMAND
    assert acquirer.calls == runner.calls == 0
    assert destination.calls == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            OriginalTestRunError(
                OriginalTestRunFailureKind.UNSUPPORTED_COMMAND,
                "unsupported pytest command",
            ),
            VerificationRunFailureKind.UNSUPPORTED_COMMAND,
        ),
        (
            PatchApplicationError(
                PatchFailureKind.CHECK_REJECTED,
                "candidate-1",
                "patch did not apply",
            ),
            VerificationRunFailureKind.PATCH_APPLICATION_FAILED,
        ),
        (
            WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "workspace setup failed",
            ),
            VerificationRunFailureKind.WORKSPACE_MATERIALIZATION_FAILED,
        ),
        (RuntimeError("unexpected"), VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE),
    ],
)
def test_runner_failures_are_classified_and_finalized(
    tmp_path: Path,
    error: BaseException,
    expected: VerificationRunFailureKind,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _CompletingStore(LocalVerificationRunStore(artifacts))

    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=True)),
        runner=_Runner(error),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is expected
    assert outcome.stored_run.current_run.failure_reason == expected.value
    assert store.completed_calls == 0
    assert store.failed_calls == 1


def test_acquirer_exception_is_a_terminal_unindexed_failure(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _CompletingStore(LocalVerificationRunStore(artifacts))

    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(RuntimeError("transport exploded")),
        runner=_Runner(cast(PairedOriginalTestEvidence, object())),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE
    assert outcome.stored_run.artifact_manifest is not None
    assert outcome.stored_run.artifact_manifest.evidence_root is None


def test_malformed_acquisition_outcome_is_an_integrity_failure(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _CompletingStore(LocalVerificationRunStore(artifacts))

    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(cast(RepositoryAcquisitionOutcome, object())),
        runner=_Runner(_evidence(creation, candidate)),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert outcome.stored_run.current_run.status is VerificationRunStatus.FAILED


@pytest.mark.parametrize("violation", ["untrusted_host", "object_limit", "timestamp"])
def test_policy_violating_success_never_reaches_original_tests(
    tmp_path: Path,
    violation: str,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    acquisition = _acquisition(task, tmp_path, succeeded=True)
    acquired = acquisition.acquired_repository
    assert acquired is not None
    attempt = acquisition.attempt
    metadata = acquired.metadata
    if violation == "untrusted_host":
        policy = attempt.policy.model_copy(update={"trusted_hosts": ("example.invalid",)})
        attempt = attempt.model_copy(
            update={
                "policy": policy,
                "policy_hash": canonical_model_digest(policy),
            }
        )
    elif violation == "object_limit":
        metadata = metadata.model_copy(update={"object_count": attempt.policy.max_object_count + 1})
        attempt = attempt.model_copy(
            update={"success_metadata_hash": canonical_model_digest(metadata)}
        )
    else:
        metadata = metadata.model_copy(
            update={"acquired_at": attempt.ended_at + timedelta(milliseconds=1)}
        )
        attempt = attempt.model_copy(
            update={"success_metadata_hash": canonical_model_digest(metadata)}
        )
    violating = RepositoryAcquisitionOutcome(
        attempt=attempt,
        acquired_repository=replace(acquired, metadata=metadata),
    )
    runner = _Runner(_evidence(creation, candidate))

    outcome = _invoke(
        store=_CompletingStore(LocalVerificationRunStore(artifacts)),
        acquirer=_Acquirer(violating),
        runner=runner,
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert runner.calls == 0


def test_secondary_control_cleanup_failure_preserves_runtime_authority(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _CompletingStore(LocalVerificationRunStore(artifacts))
    authority = RetainedControlWorkspaces(
        cast(WorkspaceMaterializationService, object()),
        cast(MaterializedWorkspacePair, object()),
    )
    error = OriginalTestRunError(
        OriginalTestRunFailureKind.EXECUTOR_FAILED,
        "executor failed before cleanup",
        secondary_failure_kind=OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED,
        retained_control_workspaces=authority,
    )

    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=True)),
        runner=_Runner(error),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.failure is not None
    assert outcome.failure.kind is VerificationRunFailureKind.EXECUTOR_FAILED
    assert outcome.failure.secondary_failure_kind is (
        VerificationRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
    )
    assert outcome.retained_control_workspaces is authority


def test_control_workspace_authority_survives_unproven_terminal_finalization(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)

    class _FailingStore(_CompletingStore):
        def finalize_failed(self, *args: object, **kwargs: object) -> StoredVerificationRun:
            del args, kwargs
            self.failed_calls += 1
            raise RuntimeError("publication failed")

    authority = RetainedControlWorkspaces(
        cast(WorkspaceMaterializationService, object()),
        cast(MaterializedWorkspacePair, object()),
    )
    runner_error = OriginalTestRunError(
        OriginalTestRunFailureKind.EXECUTOR_FAILED,
        "executor failed before cleanup",
        secondary_failure_kind=OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED,
        retained_control_workspaces=authority,
    )
    store = _FailingStore(LocalVerificationRunStore(artifacts))

    with pytest.raises(VerificationInvocationFinalizationError) as captured:
        _invoke(
            store=store,
            acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=True)),
            runner=_Runner(runner_error),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
        )

    assert captured.value.failure is not None
    assert captured.value.failure.kind is VerificationRunFailureKind.EXECUTOR_FAILED
    assert captured.value.retained_control_workspaces is authority
    assert store.failed_calls == 1
    assert store.completed_calls == 0


def test_execution_workspace_authority_survives_backwards_terminal_clock(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    retained_workspace = cast(ExecutionWorkspace, object())
    runner_error = OriginalTestRunError(
        OriginalTestRunFailureKind.EXECUTION_WORKSPACE_CLEANUP_FAILED,
        "execution workspace cleanup failed",
        retained_workspace=retained_workspace,
    )
    local_store = LocalVerificationRunStore(artifacts)

    with pytest.raises(VerificationInvocationTimingError) as captured:
        _invoke(
            store=_CompletingStore(local_store),
            acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=True)),
            runner=_Runner(runner_error),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
            monotonic_values=(2, 1),
        )

    assert captured.value.failure is not None
    assert captured.value.failure.kind is (
        VerificationRunFailureKind.EXECUTION_WORKSPACE_CLEANUP_FAILED
    )
    assert captured.value.retained_workspace is retained_workspace
    assert local_store.load(creation.verification_run.verification_run_id).current_run.status is (
        VerificationRunStatus.RUNNING
    )


def test_preflight_mismatch_has_no_durable_or_runtime_side_effect(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _CompletingStore(LocalVerificationRunStore(artifacts))
    acquirer = _Acquirer(_acquisition(task, tmp_path, succeeded=True))
    destination = _Destination(tmp_path / "repository.git")
    mismatched = candidate.model_copy(update={"candidate_id": "other-candidate"})

    with pytest.raises(VerificationInvocationStartError):
        _invoke(
            store=store,
            acquirer=acquirer,
            runner=_Runner(cast(PairedOriginalTestEvidence, object())),
            destination=destination,
            task=task,
            candidate=mismatched,
            creation=creation,
        )

    assert acquirer.calls == 0
    assert destination.calls == []
    with pytest.raises(Exception, match="does not have a durable start"):
        store.load(creation.verification_run.verification_run_id)


def test_read_only_store_rejection_precedes_start_and_every_runtime_boundary(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    root = artifacts.root
    LocalVerificationRunStore(artifacts)
    artifacts.close()
    read_only_runs = LocalVerificationRunStore(LocalArtifactStore(root, writable=False))
    store = _CompletingStore(read_only_runs)
    destination = _Destination(tmp_path / "repository.git")
    acquirer = _Acquirer(_acquisition(task, tmp_path, succeeded=True))
    runner = _Runner(cast(PairedOriginalTestEvidence, object()))
    clock_calls = 0
    monotonic_calls = 0

    def clock() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        return END

    def monotonic_ns() -> int:
        nonlocal monotonic_calls
        monotonic_calls += 1
        return 0

    service = VerificationInvocation(
        runs=store,
        acquirer=acquirer,
        original_tests=runner,
        acquisition_destinations=destination,
        clock=clock,
        monotonic_ns=monotonic_ns,
    )
    runs_root = root / "verification-runs"
    before = tuple(sorted(path.relative_to(root) for path in runs_root.rglob("*")))

    with pytest.raises(VerificationInvocationStartError, match="could not durably start"):
        service.invoke(creation=creation, task=task, candidate=candidate)

    assert tuple(sorted(path.relative_to(root) for path in runs_root.rglob("*"))) == before == ()
    assert destination.calls == []
    assert acquirer.calls == runner.calls == 0
    assert store.completed_calls == store.failed_calls == 0
    assert clock_calls == monotonic_calls == 0


def test_reusing_a_started_run_is_rejected_before_acquisition(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    local_store = LocalVerificationRunStore(artifacts)
    local_store.create_new(creation)
    acquirer = _Acquirer(_acquisition(task, tmp_path, succeeded=True))

    with pytest.raises(VerificationInvocationStartError):
        _invoke(
            store=_CompletingStore(local_store),
            acquirer=acquirer,
            runner=_Runner(cast(PairedOriginalTestEvidence, object())),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
        )

    assert acquirer.calls == 0


def test_keyboard_interrupt_propagates_and_leaves_running_start(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    local_store = LocalVerificationRunStore(artifacts)

    with pytest.raises(KeyboardInterrupt):
        _invoke(
            store=_CompletingStore(local_store),
            acquirer=_Acquirer(_acquisition(task, tmp_path, succeeded=True)),
            runner=_Runner(KeyboardInterrupt()),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
            monotonic_values=(0,),
        )

    assert local_store.load(creation.verification_run.verification_run_id).current_run.status is (
        VerificationRunStatus.RUNNING
    )


def test_finalizer_error_after_publication_recovers_exact_terminal_record(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    store = _RaiseAfterFailedStore(LocalVerificationRunStore(artifacts))

    outcome = _invoke(
        store=store,
        acquirer=_Acquirer(RuntimeError("no outcome")),
        runner=_Runner(cast(PairedOriginalTestEvidence, object())),
        destination=_Destination(tmp_path / "repository.git"),
        task=task,
        candidate=candidate,
        creation=creation,
    )

    assert outcome.stored_run.current_run.status is VerificationRunStatus.FAILED
    assert store.failed_calls == 1
    assert store.completed_calls == 0


def test_unproven_finalizer_failure_never_uses_opposite_finalizer(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)

    class _FailingStore(_CompletingStore):
        def finalize_failed(self, *args: object, **kwargs: object) -> StoredVerificationRun:
            del args, kwargs
            self.failed_calls += 1
            raise RuntimeError("publication failed")

    store = _FailingStore(LocalVerificationRunStore(artifacts))
    with pytest.raises(VerificationInvocationFinalizationError):
        _invoke(
            store=store,
            acquirer=_Acquirer(RuntimeError("no outcome")),
            runner=_Runner(cast(PairedOriginalTestEvidence, object())),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
        )

    assert store.failed_calls == 1
    assert store.completed_calls == 0


def test_terminal_snapshot_without_final_anchor_is_never_accepted(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)

    class _UnanchoredStore(_CompletingStore):
        def __init__(self, store: LocalVerificationRunStore) -> None:
            super().__init__(store)
            self.forged: StoredVerificationRun | None = None

        def load(self, verification_run_id: str) -> StoredVerificationRun:
            return self.forged or self.store.load(verification_run_id)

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
            del evidence_index, evidence_index_kind
            self.failed_calls += 1
            running = self.store.load(verification_run_id)
            terminal = running.creation.verification_run.model_copy(
                update={
                    "status": VerificationRunStatus.FAILED,
                    "failure_reason": failure_kind.value,
                    "ended_at": ended_at,
                    "execution_duration_ms": execution_duration_ms,
                }
            )
            self.forged = replace(running, terminal_run=terminal)
            return self.forged

    store = _UnanchoredStore(LocalVerificationRunStore(artifacts))
    with pytest.raises(VerificationInvocationFinalizationError):
        _invoke(
            store=store,
            acquirer=_Acquirer(RuntimeError("no outcome")),
            runner=_Runner(_evidence(creation, candidate)),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
        )

    assert store.failed_calls == 1
    assert store.completed_calls == 0


def test_terminal_reload_rejects_store_that_swaps_the_validated_start_anchor(
    tmp_path: Path,
) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)

    class _StartSwappingStore(_CompletingStore):
        def __init__(self, store: LocalVerificationRunStore) -> None:
            super().__init__(store)
            self.swapped: StoredVerificationRun | None = None

        def load(self, verification_run_id: str) -> StoredVerificationRun:
            return self.swapped or self.store.load(verification_run_id)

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
            self.failed_calls += 1
            terminal_state = self.store.finalize_failed(
                verification_run_id,
                failure_kind=failure_kind,
                evidence_index=evidence_index,
                evidence_index_kind=evidence_index_kind,
                ended_at=ended_at,
                execution_duration_ms=execution_duration_ms,
            )
            manifest = terminal_state.artifact_manifest
            terminal = terminal_state.terminal_run
            finalization = terminal_state.finalization
            assert manifest is not None
            assert terminal is not None
            assert finalization is not None

            swapped_running_reference = terminal_state.start.running_run_record.model_copy(
                update={"digest": "sha256:" + ("f" * 64)}
            )
            swapped_start = terminal_state.start.model_copy(
                update={"running_run_record": swapped_running_reference}
            )
            swapped_start_hash = canonical_model_digest(swapped_start)
            swapped_manifest = manifest.model_copy(
                update={
                    "construction_records": (
                        swapped_start.harness_configuration_record,
                        swapped_start.verification_input_record,
                        swapped_start.running_run_record,
                    )
                }
            )
            swapped_manifest_reference = _model_reference(
                swapped_manifest,
                logical_name=finalization.artifact_manifest_record.logical_name,
            )
            swapped_terminal = terminal.model_copy(
                update={"artifact_manifest_ids": (swapped_manifest_reference.digest,)}
            )
            swapped_terminal_reference = _model_reference(
                swapped_terminal,
                logical_name=finalization.terminal_run_record.logical_name,
            )
            swapped_finalization = finalization.model_copy(
                update={
                    "start_record_hash": swapped_start_hash,
                    "artifact_manifest_record": swapped_manifest_reference,
                    "terminal_run_record": swapped_terminal_reference,
                }
            )
            self.swapped = replace(
                terminal_state,
                start=swapped_start,
                start_record_hash=swapped_start_hash,
                finalization=swapped_finalization,
                artifact_manifest=swapped_manifest,
                terminal_run=swapped_terminal,
            )
            return self.swapped

    store = _StartSwappingStore(LocalVerificationRunStore(artifacts))

    with pytest.raises(VerificationInvocationFinalizationError):
        _invoke(
            store=store,
            acquirer=_Acquirer(RuntimeError("no outcome")),
            runner=_Runner(cast(PairedOriginalTestEvidence, object())),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
        )

    assert store.swapped is not None
    assert store.swapped.start_record_hash == canonical_model_digest(store.swapped.start)
    assert store.swapped.finalization is not None
    assert store.swapped.finalization.start_record_hash == store.swapped.start_record_hash
    assert store.failed_calls == 1
    assert store.completed_calls == 0


def test_backwards_monotonic_clock_leaves_truthful_running_record(tmp_path: Path) -> None:
    artifacts, task, candidate, creation = _inputs(tmp_path)
    local_store = LocalVerificationRunStore(artifacts)

    with pytest.raises(VerificationInvocationTimingError):
        _invoke(
            store=_CompletingStore(local_store),
            acquirer=_Acquirer(RuntimeError("no outcome")),
            runner=_Runner(cast(PairedOriginalTestEvidence, object())),
            destination=_Destination(tmp_path / "repository.git"),
            task=task,
            candidate=candidate,
            creation=creation,
            monotonic_values=(2, 1),
        )

    assert local_store.load(creation.verification_run.verification_run_id).current_run.status is (
        VerificationRunStatus.RUNNING
    )
