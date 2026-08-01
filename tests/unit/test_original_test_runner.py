"""Tests for the paired baseline/candidate original-test orchestration slice."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from patchproof.artifacts import ArtifactReference, LocalArtifactStore
from patchproof.sandbox.docker import (
    LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
    DockerCapabilityLimitation,
    DockerCleanupOutcome,
    DockerCleanupReason,
    DockerClient,
    DockerExecutionOutcome,
    DockerExecutionRequest,
    DockerTerminalReason,
)
from patchproof.sandbox.git import (
    AcquiredRepository,
    RepositoryAcquisitionAttempt,
    RepositoryAcquisitionMetadata,
    RepositoryAcquisitionOutcome,
    RepositoryAcquisitionPolicyEvidence,
    RepositoryHandle,
)
from patchproof.sandbox.models import (
    ExecutionPurpose,
    ExecutionTerminalState,
    NetworkPolicy,
    SandboxIdentity,
    SandboxLimits,
    ToolVersion,
)
from patchproof.sandbox.models import (
    TestStatus as ResultStatus,
)
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessResult,
    CapturedStream,
    ProcessTerminalReason,
)
from patchproof.sandbox.workspace_export import (
    CapturedPytestJUnit,
    ExecutionWorkspaceExportMetadata,
    PytestJUnitResultToken,
    RuntimeExecutionWorkspaceHandle,
    WorkspaceContentManifest,
    WorkspaceExportError,
    WorkspaceExportFailureKind,
    WorkspaceExportPolicy,
)
from patchproof.sandbox.workspaces import (
    BaseWorkspaceMetadata,
    CandidateWorkspaceMetadata,
    MaterializedBaseWorkspace,
    MaterializedCandidateWorkspace,
    MaterializedWorkspacePair,
    RuntimeWorkspaceHandle,
    TrustedBareRepositoryHandle,
    WorkspaceRole,
)
from patchproof.serialization import (
    canonical_json_bytes,
    canonical_model_digest,
    sha256_digest,
)
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.tasks.models import (
    IssueSpec,
    PatchCandidate,
    RepositorySpec,
    SourceProvenance,
    TaskManifest,
)
from patchproof.tasks.models import (
    TestCommand as ManifestTestCommand,
)
from patchproof.verification.original_tests import (
    ExecutionWorkspace,
    ExecutionWorkspaceDisposition,
    OriginalTestAttemptRecord,
    OriginalTestRunError,
    OriginalTestRunFailureKind,
    OriginalTestRunner,
)
from patchproof.verification.pytest_junit import DEFAULT_PYTEST_JUNIT_LIMITS
from patchproof.verification.run_records import (
    OriginalTestHarnessConfiguration,
    VerificationRunCreation,
    VerifierSourceIdentity,
    create_original_test_harness_configuration,
    create_running_verification_run,
)

NOW = datetime(2026, 7, 21, 12, tzinfo=UTC)
BASE_COMMIT = "a" * 40
PATCH_BYTES = b"diff --git a/value.py b/value.py\n"
IMAGE_DIGEST = "sha256:" + ("b" * 64)
IMAGE = f"registry.example/patchproof-python@{IMAGE_DIGEST}"
JUNIT = (
    b'<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0">'
    b'<testcase name="test_one" /></testsuite></testsuites>'
)


@dataclass(slots=True)
class FakeMaterializer:
    pair: MaterializedWorkspacePair
    expected_patch: bytes
    materialize_calls: int = 0
    release_calls: int = 0
    fail_release: bool = False

    def materialize(
        self,
        *,
        repository: TrustedBareRepositoryHandle,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        patch_bytes: bytes,
    ) -> MaterializedWorkspacePair:
        assert repository.resolved_commit == task.manifest.repository.base_commit
        assert candidate.patch_hash == sha256_digest(patch_bytes)
        assert patch_bytes == self.expected_patch
        self.materialize_calls += 1
        return self.pair

    def release(self, pair: MaterializedWorkspacePair) -> None:
        assert pair is self.pair
        self.release_calls += 1
        if self.fail_release:
            raise RuntimeError("fixture cleanup failure")


@dataclass(slots=True)
class FakeLease:
    runtime: RuntimeExecutionWorkspaceHandle
    metadata: ExecutionWorkspaceExportMetadata
    content_manifest_bytes: bytes
    reject_junit: bool
    closed: bool = False
    quarantined: bool = False
    fail_quarantine: bool = False
    token: PytestJUnitResultToken | None = None

    def prepare_pytest_junit(self, *, max_bytes: int) -> PytestJUnitResultToken:
        self.token = PytestJUnitResultToken(
            workspace_id=self.runtime.workspace_id,
            logical_path=".patchproof-results/pytest-junit.xml",
            max_bytes=max_bytes,
            _directory_device=1,
            _directory_inode=2,
            _file_device=1,
            _file_inode=3,
        )
        return self.token

    def read_pytest_junit(self, token: PytestJUnitResultToken) -> CapturedPytestJUnit:
        assert token is self.token
        if self.reject_junit:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                "fixture replaced the reserved result inode",
            )
        return CapturedPytestJUnit(
            logical_path=token.logical_path,
            data=JUNIT,
            byte_count=len(JUNIT),
            digest=sha256_digest(JUNIT),
        )

    def close(self) -> None:
        self.closed = True
        self.runtime.mark_unusable()

    def quarantine(self) -> None:
        if self.fail_quarantine:
            raise RuntimeError("fixture quarantine failure")
        self.quarantined = True
        self.runtime.mark_unusable()


@dataclass(slots=True)
class FakeExporter:
    root: Path
    task: LoadedTaskManifest
    candidate: PatchCandidate
    reject_junit: bool = False
    fail_quarantine: bool = False
    manifest_bytes_override: bytes | None = None
    metadata_updates: dict[str, object] = field(default_factory=dict)
    roles: list[WorkspaceRole] = field(default_factory=list)
    leases: list[FakeLease] = field(default_factory=list)

    def export(
        self,
        source: MaterializedBaseWorkspace | MaterializedCandidateWorkspace,
    ) -> ExecutionWorkspace:
        role = source.runtime.role
        self.roles.append(role)
        sequence = len(self.roles)
        path = self.root / f"execution-{sequence}"
        path.mkdir(mode=0o700)
        content = (
            canonical_json_bytes(WorkspaceContentManifest(entries=()))
            if self.manifest_bytes_override is None
            else self.manifest_bytes_override
        )
        candidate_id = self.candidate.candidate_id if role is WorkspaceRole.CANDIDATE else None
        patch_hash = self.candidate.patch_hash if role is WorkspaceRole.CANDIDATE else None
        export_policy = WorkspaceExportPolicy(policy_version="test-export-v2")
        metadata = ExecutionWorkspaceExportMetadata(
            schema_version="1",
            created_at=NOW,
            source_role=role,
            task_id=self.task.manifest.task_id,
            task_manifest_hash=self.task.manifest_hash,
            candidate_id=candidate_id,
            base_commit=BASE_COMMIT,
            patch_hash=patch_hash,
            source_tree_id=source.metadata.tree_id,
            source_index_digest=sha256_digest(b"index"),
            workspace_digest=sha256_digest(content),
            content_manifest_byte_count=len(content),
            file_count=0,
            directory_count=0,
            executable_file_count=0,
            symlink_count=0,
            total_content_bytes=0,
            maximum_depth=0,
            policy=export_policy,
            policy_version="test-export-v2",
            policy_hash=canonical_model_digest(export_policy),
        )
        if self.metadata_updates:
            metadata = metadata.model_copy(update=self.metadata_updates)
        lease = FakeLease(
            runtime=RuntimeExecutionWorkspaceHandle(
                workspace_id=f"execution-{sequence}",
                role=role,
                host_path=path,
            ),
            metadata=metadata,
            content_manifest_bytes=content,
            reject_junit=self.reject_junit,
            fail_quarantine=self.fail_quarantine,
        )
        self.leases.append(lease)
        return lease


@dataclass(slots=True)
class FakeDockerClient:
    def invoke(
        self,
        _arguments: tuple[str, ...],
        *,
        limits: BoundedProcessLimits,
    ) -> BoundedProcessResult:
        _ = limits
        raise AssertionError("the injected executor must not invoke the fake Docker client")


@dataclass(slots=True)
class FakeExecutor:
    cleanup_reason: DockerCleanupReason = DockerCleanupReason.CONFIRMED_ABSENT
    raise_on_call: int | None = None
    tamper_capability_limitations: bool = False
    tamper_cleanup_evidence: bool = False
    requests: list[DockerExecutionRequest] = field(default_factory=list)

    def __call__(
        self,
        _client: DockerClient,
        request: DockerExecutionRequest,
    ) -> DockerExecutionOutcome:
        self.requests.append(request)
        if self.raise_on_call == len(self.requests):
            raise RuntimeError("fixture executor failure")
        confirmed_absent = self.cleanup_reason is DockerCleanupReason.CONFIRMED_ABSENT
        outcome = DockerExecutionOutcome(
            terminal_reason=DockerTerminalReason.EXITED,
            image_id="sha256:" + ("c" * 64),
            container_name="patchproof-" + ("d" * 32),
            container_id="e" * 64,
            command_started=True,
            exit_code=0,
            oom_killed=False,
            stdout=CapturedStream(data=b"terminal prose ignored", total_bytes=22, truncated=False),
            stderr=CapturedStream(data=b"", total_bytes=0, truncated=False),
            attach_terminal_reason=ProcessTerminalReason.EXITED,
            cleanup=DockerCleanupOutcome(
                reason=self.cleanup_reason,
                attempted=True,
                confirmed_absent=confirmed_absent,
            ),
            capability_limitations=LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
        )
        if self.tamper_capability_limitations:
            object.__setattr__(
                outcome,
                "capability_limitations",
                (DockerCapabilityLimitation.WRITABLE_STORAGE_POLLING,),
            )
        if self.tamper_cleanup_evidence:
            object.__setattr__(outcome.cleanup, "attempted", False)
        return outcome


def _task_and_candidate(
    store: LocalArtifactStore,
    *,
    command_argv: tuple[str, ...] = ("python", "-m", "pytest", "-q"),
    command_argvs: tuple[tuple[str, ...], ...] | None = None,
) -> tuple[LoadedTaskManifest, PatchCandidate]:
    provenance = SourceProvenance(
        source_name="unit-fixture",
        source_record_id="record-1",
        imported_at=NOW,
        importer_version="tests@1",
    )
    manifest = TaskManifest(
        schema_version="1",
        task_id="fixture/original-tests",
        title="Run paired tests",
        issue=IssueSpec(
            description="Verify paired execution.",
            source_type="fixture",
            source_id="fixture-1",
        ),
        repository=RepositorySpec(
            schema_version="1",
            repository_url="https://github.com/example/project.git",
            base_commit=BASE_COMMIT,
            vcs_type="git",
            checkout_subdirectory="source",
            python_version="3.12",
            environment_image=IMAGE,
        ),
        original_test_commands=tuple(
            ManifestTestCommand(argv=argv, working_directory="tests")
            for argv in (command_argvs or (command_argv,))
        ),
        source_provenance=provenance,
    )
    canonical = canonical_json_bytes(manifest)
    task = LoadedTaskManifest(
        manifest=manifest,
        manifest_hash=canonical_model_digest(manifest),
        source_hash=sha256_digest(canonical),
        source_size_bytes=len(canonical),
        source_format="json",
        source_label="fixture.json",
        original_bytes=canonical,
        canonical_bytes=canonical,
    )
    patch = store.put(
        PATCH_BYTES,
        media_type="text/x-diff",
        producer="unit-fixture",
        logical_name="candidates/candidate-1.diff",
    )
    candidate = PatchCandidate(
        schema_version="1",
        candidate_id="candidate-1",
        task_id=manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=BASE_COMMIT,
        patch_artefact=patch,
        patch_format="unified_diff",
        patch_hash=patch.digest,
        producer_type="synthetic",
        recorded_at=NOW,
        source_provenance=provenance,
    )
    return task, candidate


def _pair(
    tmp_path: Path, task: LoadedTaskManifest, candidate: PatchCandidate
) -> MaterializedWorkspacePair:
    base_runtime = RuntimeWorkspaceHandle("base-control", WorkspaceRole.BASE, tmp_path / "base")
    candidate_runtime = RuntimeWorkspaceHandle(
        "candidate-control",
        WorkspaceRole.CANDIDATE,
        tmp_path / "candidate",
    )
    diff_hash = sha256_digest(PATCH_BYTES)
    return MaterializedWorkspacePair(
        base=MaterializedBaseWorkspace(
            runtime=base_runtime,
            metadata=BaseWorkspaceMetadata(
                schema_version="1",
                workspace_id=base_runtime.workspace_id,
                task_id=task.manifest.task_id,
                task_manifest_hash=task.manifest_hash,
                repository_url=task.manifest.repository.repository_url,
                base_commit=BASE_COMMIT,
                tree_id="1" * 40,
            ),
        ),
        candidate=MaterializedCandidateWorkspace(
            runtime=candidate_runtime,
            metadata=CandidateWorkspaceMetadata(
                schema_version="1",
                workspace_id=candidate_runtime.workspace_id,
                task_id=task.manifest.task_id,
                task_manifest_hash=task.manifest_hash,
                candidate_id=candidate.candidate_id,
                repository_url=task.manifest.repository.repository_url,
                base_commit=BASE_COMMIT,
                base_tree_id="1" * 40,
                patch_hash=candidate.patch_hash,
                patch_byte_count=len(PATCH_BYTES),
                tree_id="2" * 40,
                canonical_diff_hash=diff_hash,
                canonical_diff_byte_count=len(PATCH_BYTES),
                changed_files=(),
                added_lines=0,
                deleted_lines=0,
                binary_file_count=0,
            ),
            canonical_diff_bytes=PATCH_BYTES,
        ),
    )


def _configuration() -> OriginalTestHarnessConfiguration:
    return create_original_test_harness_configuration(
        sandbox=_sandbox(),
        writable_tmpfs_bytes=8 * 1024 * 1024,
        run_as_uid=1000,
        run_as_gid=1000,
        max_patch_bytes=1024 * 1024,
        junit_limits=DEFAULT_PYTEST_JUNIT_LIMITS,
    )


def _verification_run(
    task: LoadedTaskManifest, candidate: PatchCandidate
) -> VerificationRunCreation:
    return create_running_verification_run(
        task=task,
        candidate=candidate,
        harness_configuration=_configuration(),
        verifier_source=VerifierSourceIdentity(
            schema_version="1",
            provenance="caller_asserted",
            revision="3" * 40,
            dirty=False,
        ),
        tool_versions=(ToolVersion(name="pytest", version="8"),),
        clock=lambda: NOW,
        id_factory=lambda _prefix: "verification-run-1",
    )


def _acquisition(task: LoadedTaskManifest, tmp_path: Path) -> RepositoryAcquisitionOutcome:
    policy = RepositoryAcquisitionPolicyEvidence(
        schema_version="1",
        policy_version="test-git-v1",
        trusted_hosts=("github.com",),
        max_object_count=10_000,
        max_repository_bytes=10 * 1024 * 1024,
        max_repository_entries=100_000,
        max_repository_depth=64,
        command_timeout_ms=30_000,
        output_limit_bytes=1024 * 1024,
        git_executable_content_digest=sha256_digest(b"git-binary"),
    )
    metadata = RepositoryAcquisitionMetadata(
        schema_version="1",
        acquired_at=NOW,
        requested_url=task.manifest.repository.repository_url,
        resolved_url=task.manifest.repository.repository_url,
        requested_commit=BASE_COMMIT,
        resolved_commit=BASE_COMMIT,
        object_format="sha1",
        git_version="git version 2.45.0",
        acquisition_policy_version=policy.policy_version,
        object_count=3,
        repository_size_bytes=1024,
        object_database_size_bytes=512,
    )
    attempt = RepositoryAcquisitionAttempt(
        schema_version="1",
        started_at=NOW,
        ended_at=NOW,
        duration_ms=0,
        repository_spec_hash=canonical_model_digest(task.manifest.repository),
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
                object_store=tmp_path / "bare.git",
                repository_url=metadata.resolved_url,
                resolved_commit=metadata.resolved_commit,
            ),
        ),
    )


def _sandbox() -> SandboxIdentity:
    return SandboxIdentity(
        policy_name="local-docker",
        policy_version="sandbox-v1",
        limits=SandboxLimits(
            cpu_millicores=1_000,
            memory_bytes=256 * 1024 * 1024,
            swap_bytes=0,
            process_limit=64,
            open_file_limit=256,
            writable_storage_bytes=32 * 1024 * 1024,
            stdout_max_bytes=1024 * 1024,
            stderr_max_bytes=1024 * 1024,
            timeout_ms=30_000,
            network_policy=NetworkPolicy.NONE,
        ),
    )


def _ids() -> Iterator[str]:
    index = 0
    while True:
        yield f"record-{index}"
        index += 1


def _runner(
    tmp_path: Path,
    *,
    executor: FakeExecutor | None = None,
    reject_junit: bool = False,
    fail_quarantine: bool = False,
    command_argv: tuple[str, ...] = ("python", "-m", "pytest", "-q"),
    command_argvs: tuple[tuple[str, ...], ...] | None = None,
) -> tuple[
    OriginalTestRunner,
    LoadedTaskManifest,
    PatchCandidate,
    FakeMaterializer,
    FakeExporter,
    FakeExecutor,
    LocalArtifactStore,
]:
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    task, candidate = _task_and_candidate(
        store,
        command_argv=command_argv,
        command_argvs=command_argvs,
    )
    pair = _pair(tmp_path, task, candidate)
    materializer = FakeMaterializer(pair=pair, expected_patch=PATCH_BYTES)
    exporter = FakeExporter(
        root=tmp_path / "exports",
        task=task,
        candidate=candidate,
        reject_junit=reject_junit,
        fail_quarantine=fail_quarantine,
    )
    exporter.root.mkdir(mode=0o700)
    fake_executor = executor or FakeExecutor()
    identifiers = _ids()
    runner = OriginalTestRunner(
        store=store,
        materializer=materializer,
        exporter=exporter,
        docker_client=FakeDockerClient(),
        configuration=_configuration(),
        executor=fake_executor,
        clock=lambda: NOW,
        monotonic_ns=lambda: 1_000_000,
        id_factory=lambda _prefix: next(identifiers),
    )
    return runner, task, candidate, materializer, exporter, fake_executor, store


def test_read_only_store_fails_before_original_test_side_effects(tmp_path: Path) -> None:
    (
        _writable_runner,
        task,
        candidate,
        materializer,
        exporter,
        executor,
        writable_store,
    ) = _runner(tmp_path)
    root = writable_store.root
    writable_store.close()
    store = LocalArtifactStore(root, writable=False)
    clock_calls = 0
    monotonic_calls = 0
    identifier_calls = 0

    def clock() -> datetime:
        nonlocal clock_calls
        clock_calls += 1
        return NOW

    def monotonic_ns() -> int:
        nonlocal monotonic_calls
        monotonic_calls += 1
        return 1_000_000

    def identifier(_prefix: str) -> str:
        nonlocal identifier_calls
        identifier_calls += 1
        return "unexpected-record"

    runner = OriginalTestRunner(
        store=store,
        materializer=materializer,
        exporter=exporter,
        docker_client=FakeDockerClient(),
        configuration=_configuration(),
        executor=executor,
        clock=clock,
        monotonic_ns=monotonic_ns,
        id_factory=identifier,
    )
    blobs_before = {path.name: path.read_bytes() for path in sorted((root / "blobs").iterdir())}

    with pytest.raises(
        OriginalTestRunError,
        match=r"requires active.*writer authority",
    ) as raised:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert raised.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert materializer.materialize_calls == materializer.release_calls == 0
    assert exporter.roles == []
    assert exporter.leases == []
    assert executor.requests == []
    assert clock_calls == monotonic_calls == identifier_calls == 0
    assert {
        path.name: path.read_bytes() for path in sorted((root / "blobs").iterdir())
    } == blobs_before


def test_runs_fresh_baseline_then_candidate_and_persists_typed_evidence(
    tmp_path: Path,
) -> None:
    runner, task, candidate, materializer, exporter, executor, store = _runner(tmp_path)

    evidence = runner.run(
        verification_run=_verification_run(task, candidate),
        acquisition=_acquisition(task, tmp_path),
        task=task,
        candidate=candidate,
    )

    assert exporter.roles == [WorkspaceRole.BASE, WorkspaceRole.CANDIDATE]
    assert all(lease.closed for lease in exporter.leases)
    assert materializer.materialize_calls == materializer.release_calls == 1
    assert [request.logical_cwd for request in executor.requests] == ["source/tests"] * 2
    assert all(
        "--junitxml=/workspace/.patchproof-results/pytest-junit.xml" in request.argv
        for request in executor.requests
    )
    assert all(
        request.shm_bytes == _configuration().writable_shm_bytes for request in executor.requests
    )
    assert [item.execution_result.purpose for item in evidence.test_executions] == [
        ExecutionPurpose.BASELINE_TEST,
        ExecutionPurpose.CANDIDATE_TEST,
    ]
    assert all(item.test_result.status is ResultStatus.PASSED for item in evidence.test_executions)
    assert all(
        item.execution_result.command != item.test_result.test_command
        for item in evidence.test_executions
    )
    assert all(
        DockerCapabilityLimitation.WRITABLE_STORAGE_POLLING.value
        in item.execution_result.sandbox.capability_warnings
        for item in evidence.test_executions
    )
    assert all(
        "not independently authenticated evidence"
        in " ".join(item.execution_result.sandbox.capability_warnings)
        for item in evidence.test_executions
    )
    batch_bytes = store.read(evidence.batch_record, max_bytes=100_000)
    assert batch_bytes == canonical_json_bytes(evidence.batch)
    assert str(tmp_path).encode() not in batch_bytes
    assert evidence.attempt.state == "succeeded"
    assert all(
        entry.execution_workspace_disposition is ExecutionWorkspaceDisposition.REMOVED
        for entry in evidence.attempt.entries
    )
    assert evidence.batch.attempt_record == evidence.attempt_record
    assert evidence.batch.materialization_record == evidence.materialization_record
    assert evidence.batch.acquisition_attempt_record == evidence.acquisition_attempt_record
    assert evidence.batch.submitted_patch == candidate.patch_artefact
    for reference in (
        evidence.attempt_record,
        evidence.acquisition_attempt_record,
        evidence.acquisition_metadata_record,
        evidence.materialization_record,
    ):
        assert str(tmp_path).encode() not in store.read(reference, max_bytes=100_000)


def test_rejects_validation_bypassing_acquisition_record_before_persistence(
    tmp_path: Path,
) -> None:
    runner, task, candidate, materializer, exporter, _executor, store = _runner(tmp_path)
    acquisition = _acquisition(task, tmp_path)
    tampered_attempt = acquisition.attempt.model_copy(
        update={"started_at": NOW.replace(tzinfo=None)}
    )
    tampered = replace(acquisition, attempt=tampered_attempt)
    blobs_before = tuple((store.root / "blobs").iterdir())

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=tampered,
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH
    assert "strict revalidation" in captured.value.detail
    assert tuple((store.root / "blobs").iterdir()) == blobs_before
    assert materializer.materialize_calls == 0
    assert not exporter.leases


def test_rejects_noncanonical_successful_acquisition_stage_before_persistence(
    tmp_path: Path,
) -> None:
    runner, task, candidate, materializer, exporter, _executor, store = _runner(tmp_path)
    acquisition = _acquisition(task, tmp_path)
    tampered = replace(
        acquisition,
        attempt=acquisition.attempt.model_copy(update={"terminal_stage": "completed"}),
    )
    blobs_before = tuple((store.root / "blobs").iterdir())

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=tampered,
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH
    assert "strict revalidation" in captured.value.detail
    assert tuple((store.root / "blobs").iterdir()) == blobs_before
    assert materializer.materialize_calls == 0
    assert not exporter.leases


@pytest.mark.parametrize("violation", ["untrusted_host", "object_limit", "timestamp"])
def test_rejects_successful_acquisition_policy_violation_before_materialization(
    tmp_path: Path,
    violation: str,
) -> None:
    runner, task, candidate, materializer, exporter, executor, store = _runner(tmp_path)
    acquisition = _acquisition(task, tmp_path)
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
    blobs_before = tuple((store.root / "blobs").iterdir())

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=violating,
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH
    assert "recorded policy" in captured.value.detail
    assert tuple((store.root / "blobs").iterdir()) == blobs_before
    assert materializer.materialize_calls == 0
    assert not exporter.leases
    assert executor.requests == []


@pytest.mark.parametrize(
    "manifest_bytes",
    [
        b"not JSON",
        canonical_json_bytes(WorkspaceContentManifest(entries=())) + b"\n",
    ],
)
def test_rejects_invalid_or_noncanonical_export_manifest_before_execution(
    tmp_path: Path,
    manifest_bytes: bytes,
) -> None:
    runner, task, candidate, materializer, exporter, executor, _store = _runner(tmp_path)
    exporter.manifest_bytes_override = manifest_bytes

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert "content manifest" in captured.value.detail
    assert materializer.release_calls == 1
    assert len(exporter.leases) == 1
    assert exporter.leases[0].closed
    assert not executor.requests


def test_rejects_unsafe_manifest_path_as_evidence_integrity_failure(
    tmp_path: Path,
) -> None:
    runner, task, candidate, materializer, exporter, executor, _store = _runner(tmp_path)
    exporter.manifest_bytes_override = json.dumps(
        {
            "canonicalization_version": "workspace-content-v1",
            "entries": [
                {
                    "byte_count": 0,
                    "content_digest": "sha256:" + ("d" * 64),
                    "git_mode": "100644",
                    "git_object_id": "e" * 40,
                    "kind": "regular",
                    "path": "../escape",
                }
            ],
            "schema_version": "1",
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert "content manifest failed strict validation" in captured.value.detail
    assert materializer.release_calls == 1
    assert exporter.leases[0].closed
    assert not executor.requests


@pytest.mark.parametrize(
    ("metadata_field", "metadata_value", "expected_detail"),
    [
        ("content_manifest_byte_count", 1, "byte count"),
        ("workspace_digest", "sha256:" + ("f" * 64), "digest"),
    ],
)
def test_rejects_manifest_identity_mismatch_before_persistence(
    tmp_path: Path,
    metadata_field: str,
    metadata_value: object,
    expected_detail: str,
) -> None:
    runner, task, candidate, materializer, exporter, executor, store = _runner(tmp_path)
    content = canonical_json_bytes(WorkspaceContentManifest(entries=()))
    exporter.manifest_bytes_override = content
    if metadata_field == "content_manifest_byte_count":
        metadata_value = len(content) + 1
    exporter.metadata_updates[metadata_field] = metadata_value
    content_blob = store.root / "blobs" / sha256_digest(content).removeprefix("sha256:")

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert expected_detail in captured.value.detail
    assert not content_blob.exists()
    assert materializer.release_calls == 1
    assert exporter.leases[0].closed
    assert not executor.requests


def test_rejects_manifest_over_recorded_parse_cap_before_parsing_or_persistence(
    tmp_path: Path,
) -> None:
    runner, task, candidate, materializer, exporter, executor, store = _runner(tmp_path)
    content = b"not JSON"
    policy = WorkspaceExportPolicy(
        policy_version="test-export-v2",
        max_manifest_bytes=1,
    )
    exporter.manifest_bytes_override = content
    exporter.metadata_updates.update(
        policy=policy,
        policy_hash=canonical_model_digest(policy),
    )
    content_blob = store.root / "blobs" / sha256_digest(content).removeprefix("sha256:")

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert "manifest-byte policy" in captured.value.detail
    assert not content_blob.exists()
    assert materializer.release_calls == 1
    assert exporter.leases[0].closed
    assert not executor.requests


@pytest.mark.parametrize(
    "aggregate_field",
    [
        "file_count",
        "directory_count",
        "executable_file_count",
        "symlink_count",
        "total_content_bytes",
        "maximum_depth",
    ],
)
def test_rejects_export_metadata_aggregate_mismatch_before_execution(
    tmp_path: Path,
    aggregate_field: str,
) -> None:
    runner, task, candidate, materializer, exporter, executor, _store = _runner(tmp_path)
    exporter.metadata_updates[aggregate_field] = 1

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert "does not match its content manifest" in captured.value.detail
    assert materializer.release_calls == 1
    assert exporter.leases[0].closed
    assert not executor.requests


def test_rejects_validation_bypassing_export_metadata_copy_before_execution(
    tmp_path: Path,
) -> None:
    runner, task, candidate, materializer, exporter, executor, _store = _runner(tmp_path)
    exporter.metadata_updates["created_at"] = NOW.replace(tzinfo=None)

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert "metadata failed strict revalidation" in captured.value.detail
    assert materializer.release_calls == 1
    assert exporter.leases[0].closed
    assert not executor.requests


def test_rejects_validation_bypassing_executor_limitation_set(
    tmp_path: Path,
) -> None:
    executor = FakeExecutor(tamper_capability_limitations=True)
    runner, task, candidate, materializer, exporter, _executor, store = _runner(
        tmp_path,
        executor=executor,
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert "strict revalidation" in captured.value.detail
    assert materializer.release_calls == 1
    assert exporter.leases[0].quarantined
    assert not exporter.leases[0].closed
    assert captured.value.retained_workspace is exporter.leases[0]
    assert captured.value.evidence_index is not None
    attempt = OriginalTestAttemptRecord.model_validate_json(
        store.read(captured.value.evidence_index, max_bytes=100_000)
    )
    assert attempt.state == "failed"
    assert len(attempt.entries) == 1
    assert attempt.entries[0].execution_record is None
    assert (
        attempt.entries[0].execution_workspace_disposition
        is ExecutionWorkspaceDisposition.QUARANTINED
    )


def test_rejects_invalid_cleanup_evidence_before_choosing_workspace_disposition(
    tmp_path: Path,
) -> None:
    executor = FakeExecutor(tamper_cleanup_evidence=True)
    runner, task, candidate, materializer, exporter, _executor, _store = _runner(
        tmp_path,
        executor=executor,
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert "strict revalidation" in captured.value.detail
    assert materializer.release_calls == 1
    assert len(exporter.leases) == 1
    assert exporter.leases[0].quarantined
    assert not exporter.leases[0].closed
    assert captured.value.retained_workspace is exporter.leases[0]


def test_attempt_record_rejects_incomplete_running_history(tmp_path: Path) -> None:
    runner, task, candidate, _materializer, _exporter, _executor, _store = _runner(tmp_path)
    evidence = runner.run(
        verification_run=_verification_run(task, candidate),
        acquisition=_acquisition(task, tmp_path),
        task=task,
        candidate=candidate,
    )
    incomplete = evidence.attempt.entries[0].model_copy(
        update={"execution_record": None, "test_record": None}
    )
    tampered = evidence.attempt.model_copy(
        update={
            "state": "running",
            "failure_kind": None,
            "failure_sequence": None,
            "entries": (incomplete,),
        }
    )

    with pytest.raises(ValidationError, match="complete removed"):
        OriginalTestAttemptRecord.model_validate(tampered.model_dump(mode="python", warnings=False))


def test_attempt_record_rejects_gap_before_failed_sequence(tmp_path: Path) -> None:
    runner, task, candidate, _materializer, _exporter, _executor, _store = _runner(tmp_path)
    evidence = runner.run(
        verification_run=_verification_run(task, candidate),
        acquisition=_acquisition(task, tmp_path),
        task=task,
        candidate=candidate,
    )
    tampered = evidence.attempt.model_copy(
        update={
            "state": "failed",
            "failure_kind": OriginalTestRunFailureKind.EXECUTOR_FAILED.value,
            "failure_sequence": 1,
            "entries": (),
        }
    )

    with pytest.raises(ValidationError, match="stop at or immediately before"):
        OriginalTestAttemptRecord.model_validate(tampered.model_dump(mode="python", warnings=False))


def test_rejected_junit_inode_is_inconclusive_not_a_terminal_prose_pass(tmp_path: Path) -> None:
    runner, task, candidate, materializer, exporter, _executor, _store = _runner(
        tmp_path,
        reject_junit=True,
    )

    evidence = runner.run(
        verification_run=_verification_run(task, candidate),
        acquisition=_acquisition(task, tmp_path),
        task=task,
        candidate=candidate,
    )

    assert materializer.release_calls == 1
    assert all(lease.closed for lease in exporter.leases)
    assert all(
        item.test_result.status is ResultStatus.INCONCLUSIVE for item in evidence.test_executions
    )
    assert all(
        "destination_security_violation" in " ".join(item.test_result.parsing_warnings)
        for item in evidence.test_executions
    )


def test_unverified_container_cleanup_stops_without_rewriting_primary_result(
    tmp_path: Path,
) -> None:
    executor = FakeExecutor(cleanup_reason=DockerCleanupReason.STILL_PRESENT)
    runner, task, candidate, materializer, exporter, _executor, _store = _runner(
        tmp_path,
        executor=executor,
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.CONTAINER_CLEANUP_UNVERIFIED
    assert captured.value.recorded_execution is not None
    assert (
        captured.value.recorded_execution.execution_result.terminal_state
        is ExecutionTerminalState.EXITED
    )
    assert captured.value.recorded_execution.test_result.status is ResultStatus.PASSED
    assert len(executor.requests) == 1
    assert not exporter.leases[0].closed
    assert exporter.leases[0].quarantined
    assert captured.value.workspace_disposition is ExecutionWorkspaceDisposition.QUARANTINED
    assert captured.value.retained_workspace is exporter.leases[0]
    assert captured.value.evidence_index is not None
    attempt = OriginalTestAttemptRecord.model_validate_json(
        _store.read(captured.value.evidence_index, max_bytes=100_000)
    )
    assert (
        attempt.entries[0].execution_workspace_disposition
        is ExecutionWorkspaceDisposition.QUARANTINED
    )
    captured.value.retained_workspace.close()
    assert exporter.leases[0].closed
    assert materializer.release_calls == 1


def test_quarantine_failure_is_persisted_with_partial_execution(
    tmp_path: Path,
) -> None:
    executor = FakeExecutor(cleanup_reason=DockerCleanupReason.STILL_PRESENT)
    runner, task, candidate, materializer, exporter, _executor, store = _runner(
        tmp_path,
        executor=executor,
        fail_quarantine=True,
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.CONTAINER_CLEANUP_UNVERIFIED
    assert captured.value.workspace_disposition is ExecutionWorkspaceDisposition.QUARANTINE_FAILED
    assert captured.value.retained_workspace is exporter.leases[0]
    assert captured.value.evidence_index is not None
    attempt = OriginalTestAttemptRecord.model_validate_json(
        store.read(captured.value.evidence_index, max_bytes=100_000)
    )
    assert attempt.state == "failed"
    assert len(attempt.entries) == 1
    assert (
        attempt.entries[0].execution_workspace_disposition
        is ExecutionWorkspaceDisposition.QUARANTINE_FAILED
    )
    assert attempt.entries[0].execution_record is not None
    assert not exporter.leases[0].closed
    assert not exporter.leases[0].quarantined
    assert materializer.release_calls == 1


def test_rejects_raw_verification_record_before_materialization(tmp_path: Path) -> None:
    runner, task, candidate, materializer, _exporter, _executor, _store = _runner(tmp_path)
    raw_record = _verification_run(task, candidate).verification_run.model_copy(
        update={"candidate_id": "different-candidate"}
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=cast(VerificationRunCreation, raw_record),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.INPUT_BINDING_MISMATCH
    assert materializer.materialize_calls == 0


def test_rejects_unsupported_command_before_materialization(tmp_path: Path) -> None:
    runner, task, candidate, materializer, _exporter, _executor, _store = _runner(
        tmp_path,
        command_argv=("uv", "run", "pytest"),
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.UNSUPPORTED_COMMAND
    assert materializer.materialize_calls == 0


def test_rejects_materializer_output_not_bound_to_candidate(tmp_path: Path) -> None:
    runner, task, candidate, materializer, _exporter, _executor, _store = _runner(tmp_path)
    materializer.pair = replace(
        materializer.pair,
        candidate=replace(
            materializer.pair.candidate,
            metadata=replace(
                materializer.pair.candidate.metadata,
                candidate_id="different-candidate",
            ),
        ),
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert materializer.release_calls == 1


def test_primary_failure_preserves_control_workspace_cleanup_authority(
    tmp_path: Path,
) -> None:
    runner, task, candidate, materializer, _exporter, _executor, _store = _runner(tmp_path)
    materializer.pair = replace(
        materializer.pair,
        candidate=replace(
            materializer.pair.candidate,
            metadata=replace(
                materializer.pair.candidate.metadata,
                candidate_id="different-candidate",
            ),
        ),
    )
    materializer.fail_release = True

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    error = captured.value
    assert error.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert error.secondary_failure_kind is (
        OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
    )
    assert error.retained_control_workspaces is not None
    assert materializer.release_calls == 1

    materializer.fail_release = False
    error.retained_control_workspaces.release()

    assert error.retained_control_workspaces.released
    assert materializer.release_calls == 2


def test_reports_control_workspace_cleanup_failure_after_recording(tmp_path: Path) -> None:
    runner, task, candidate, materializer, exporter, _executor, _store = _runner(tmp_path)
    materializer.fail_release = True

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
    assert captured.value.evidence_index is not None
    assert b'"attempt_record"' in _store.read(captured.value.evidence_index, max_bytes=100_000)
    assert all(lease.closed for lease in exporter.leases)
    assert materializer.release_calls == 1
    assert captured.value.retained_control_workspaces is not None


def test_mid_batch_failure_persists_index_to_prior_and_partial_evidence(tmp_path: Path) -> None:
    executor = FakeExecutor(raise_on_call=2)
    commands = (
        ("python", "-m", "pytest", "-q", "tests/one"),
        ("python", "-m", "pytest", "-q", "tests/two"),
    )
    runner, task, candidate, materializer, exporter, _executor, store = _runner(
        tmp_path,
        executor=executor,
        command_argvs=commands,
    )

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert captured.value.kind is OriginalTestRunFailureKind.EXECUTOR_FAILED
    assert captured.value.evidence_index is not None
    attempt = OriginalTestAttemptRecord.model_validate_json(
        store.read(captured.value.evidence_index, max_bytes=100_000)
    )
    assert attempt.state == "failed"
    assert attempt.failure_sequence == 1
    assert len(attempt.entries) == 2
    assert attempt.entries[0].execution_record is not None
    assert (
        attempt.entries[0].execution_workspace_disposition is ExecutionWorkspaceDisposition.REMOVED
    )
    assert attempt.entries[1].workspace_export_metadata_record is not None
    assert attempt.entries[1].execution_record is None
    assert (
        attempt.entries[1].execution_workspace_disposition
        is ExecutionWorkspaceDisposition.QUARANTINED
    )
    assert exporter.roles == [WorkspaceRole.BASE, WorkspaceRole.BASE]
    assert exporter.leases[0].closed
    assert not exporter.leases[0].quarantined
    assert not exporter.leases[1].closed
    assert exporter.leases[1].quarantined
    assert materializer.release_calls == 1


def test_progress_index_write_failure_persists_failed_index_with_completed_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner, task, candidate, materializer, exporter, _executor, store = _runner(tmp_path)
    original_put = store.put
    failed_once = False

    def flaky_put(
        data: bytes,
        *,
        media_type: str,
        producer: str,
        logical_name: str,
    ) -> ArtifactReference:
        nonlocal failed_once
        if logical_name.endswith("/original-tests/attempt.json"):
            attempt = OriginalTestAttemptRecord.model_validate_json(data)
            if attempt.state == "running" and len(attempt.entries) == 1 and not failed_once:
                failed_once = True
                raise OSError("simulated progress-index failure")
        return original_put(
            data,
            media_type=media_type,
            producer=producer,
            logical_name=logical_name,
        )

    monkeypatch.setattr(store, "put", flaky_put)

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert failed_once
    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert captured.value.evidence_index is not None
    attempt = OriginalTestAttemptRecord.model_validate_json(
        store.read(captured.value.evidence_index, max_bytes=100_000)
    )
    assert attempt.state == "failed"
    assert attempt.failure_kind == OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED.value
    assert attempt.failure_sequence == 0
    assert len(attempt.entries) == 1
    assert attempt.entries[0].execution_record is not None
    assert (
        attempt.entries[0].execution_workspace_disposition is ExecutionWorkspaceDisposition.REMOVED
    )
    assert exporter.leases[0].closed
    assert materializer.release_calls == 1


def test_final_success_index_write_failure_persists_complete_failed_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner, task, candidate, materializer, exporter, _executor, store = _runner(tmp_path)
    original_put = store.put
    failed_once = False

    def flaky_put(
        data: bytes,
        *,
        media_type: str,
        producer: str,
        logical_name: str,
    ) -> ArtifactReference:
        nonlocal failed_once
        if logical_name.endswith("/original-tests/attempt.json"):
            attempt = OriginalTestAttemptRecord.model_validate_json(data)
            if attempt.state == "succeeded" and not failed_once:
                failed_once = True
                raise OSError("simulated final-index failure")
        return original_put(
            data,
            media_type=media_type,
            producer=producer,
            logical_name=logical_name,
        )

    monkeypatch.setattr(store, "put", flaky_put)

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert failed_once
    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert captured.value.evidence_index is not None
    attempt = OriginalTestAttemptRecord.model_validate_json(
        store.read(captured.value.evidence_index, max_bytes=100_000)
    )
    assert attempt.state == "failed"
    assert attempt.failure_kind == OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED.value
    assert attempt.failure_sequence == 1
    assert len(attempt.entries) == 2
    assert all(entry.execution_record is not None for entry in attempt.entries)
    assert all(
        entry.execution_workspace_disposition is ExecutionWorkspaceDisposition.REMOVED
        for entry in attempt.entries
    )
    assert all(lease.closed for lease in exporter.leases)
    assert materializer.release_calls == 1


def test_batch_write_failure_persists_complete_failed_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner, task, candidate, materializer, exporter, _executor, store = _runner(tmp_path)
    original_put = store.put
    failed_once = False

    def flaky_put(
        data: bytes,
        *,
        media_type: str,
        producer: str,
        logical_name: str,
    ) -> ArtifactReference:
        nonlocal failed_once
        if logical_name.endswith("/original-tests/batch.json") and not failed_once:
            failed_once = True
            raise OSError("simulated batch-index failure")
        return original_put(
            data,
            media_type=media_type,
            producer=producer,
            logical_name=logical_name,
        )

    monkeypatch.setattr(store, "put", flaky_put)

    with pytest.raises(OriginalTestRunError) as captured:
        runner.run(
            verification_run=_verification_run(task, candidate),
            acquisition=_acquisition(task, tmp_path),
            task=task,
            candidate=candidate,
        )

    assert failed_once
    assert captured.value.kind is OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED
    assert captured.value.evidence_index is not None
    attempt = OriginalTestAttemptRecord.model_validate_json(
        store.read(captured.value.evidence_index, max_bytes=100_000)
    )
    assert attempt.state == "failed"
    assert attempt.failure_kind == OriginalTestRunFailureKind.EVIDENCE_INTEGRITY_FAILED.value
    assert attempt.failure_sequence == 1
    assert len(attempt.entries) == 2
    assert all(entry.execution_record is not None for entry in attempt.entries)
    assert all(
        entry.execution_workspace_disposition is ExecutionWorkspaceDisposition.REMOVED
        for entry in attempt.entries
    )
    assert all(lease.closed for lease in exporter.leases)
    assert materializer.release_calls == 1
