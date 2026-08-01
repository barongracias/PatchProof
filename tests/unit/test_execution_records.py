"""Tests for Docker outcome recording and pytest semantic classification."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from patchproof.artifacts import LocalArtifactStore
from patchproof.sandbox.docker import (
    LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
    DockerCapabilityLimitation,
    DockerCleanupOutcome,
    DockerCleanupReason,
    DockerExecutionOutcome,
    DockerTerminalReason,
)
from patchproof.sandbox.models import (
    BaseWorkspace,
    CandidateWorkspace,
    EnvironmentFailureCategory,
    EnvironmentImage,
    ExecutionPurpose,
    ExecutionStartState,
    ExecutionTerminalState,
    ExecutionTimingScope,
    NetworkPolicy,
    ParseCompleteness,
    RepositoryState,
    SandboxIdentity,
    SandboxLimits,
)
from patchproof.sandbox.models import (
    TestStatus as ResultStatus,
)
from patchproof.sandbox.models import (
    TestSuiteRole as SuiteRole,
)
from patchproof.sandbox.process import CapturedStream, ProcessTerminalReason
from patchproof.serialization import canonical_json_bytes
from patchproof.verification.execution_records import (
    TestExecutionContext as ExecutionContext,
)
from patchproof.verification.execution_records import (
    record_docker_test_execution,
)
from patchproof.verification.pytest_junit import PytestJUnitLimits

NOW = datetime(2026, 7, 21, 12, tzinfo=UTC)
DIGEST_A = "sha256:" + ("a" * 64)
DIGEST_B = "sha256:" + ("b" * 64)
DIGEST_C = "sha256:" + ("c" * 64)


def _stream(data: bytes = b"", *, truncated: bool = False) -> CapturedStream:
    return CapturedStream(
        data=data,
        total_bytes=len(data) + int(truncated),
        truncated=truncated,
    )


def _outcome(
    reason: DockerTerminalReason = DockerTerminalReason.EXITED,
    *,
    command_started: bool | None = True,
    exit_code: int | None = 0,
    stdout: CapturedStream | None = None,
    stderr: CapturedStream | None = None,
    cleanup_succeeded: bool | None = True,
    detail: str | None = None,
) -> DockerExecutionOutcome:
    if cleanup_succeeded is None:
        cleanup = DockerCleanupOutcome(
            reason=DockerCleanupReason.NOT_REQUIRED,
            attempted=False,
            confirmed_absent=None,
        )
    elif cleanup_succeeded:
        cleanup = DockerCleanupOutcome(
            reason=DockerCleanupReason.CONFIRMED_ABSENT,
            attempted=True,
            confirmed_absent=True,
        )
    else:
        cleanup = DockerCleanupOutcome(
            reason=DockerCleanupReason.STILL_PRESENT,
            attempted=True,
            confirmed_absent=False,
        )
    return DockerExecutionOutcome(
        terminal_reason=reason,
        image_id=DIGEST_B if reason is not DockerTerminalReason.IMAGE_UNAVAILABLE else None,
        container_name="patchproof-" + ("d" * 32) if cleanup_succeeded is not None else None,
        container_id="e" * 64 if cleanup_succeeded is not None else None,
        command_started=command_started,
        exit_code=exit_code,
        oom_killed=(None if command_started is None else reason is DockerTerminalReason.OOM_KILLED),
        stdout=stdout or _stream(b"raw stdout"),
        stderr=stderr or _stream(),
        attach_terminal_reason=(
            ProcessTerminalReason.EXITED if command_started is not False else None
        ),
        cleanup=cleanup,
        capability_limitations=LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
        detail=detail,
    )


def _context() -> ExecutionContext:
    limits = SandboxLimits(
        cpu_millicores=2_000,
        memory_bytes=4 * 1024**3,
        swap_bytes=0,
        process_limit=256,
        open_file_limit=1_024,
        writable_storage_bytes=10 * 1024**3,
        stdout_max_bytes=10 * 1024**2,
        stderr_max_bytes=10 * 1024**2,
        timeout_ms=600_000,
        network_policy=NetworkPolicy.NONE,
    )
    return ExecutionContext(
        execution_id="execution-1",
        test_result_id="test-result-1",
        verification_run_id="verification-run-1",
        purpose=ExecutionPurpose.BASELINE_TEST,
        suite_role=SuiteRole.ORIGINAL,
        command=("python", "-m", "pytest", "--junitxml=/workspace/result.xml"),
        test_command=("python", "-m", "pytest"),
        logical_cwd=".",
        environment=(("PYTHONHASHSEED", "0"), ("TZ", "UTC")),
        repository_state=RepositoryState(
            task_id="fixture/task",
            task_manifest_hash=DIGEST_A,
            base_commit="1" * 40,
            workspace_digest=DIGEST_B,
            dirty_state_digest=DIGEST_B,
        ),
        environment_image=EnvironmentImage(
            reference=f"registry.example/patchproof@{DIGEST_C}",
            digest=DIGEST_C,
        ),
        sandbox=SandboxIdentity(
            policy_name="local-docker",
            policy_version="1",
            limits=limits,
            capability_warnings=(
                "writable storage is enforced by polling and can overshoot transiently",
            ),
        ),
        run_as_uid=1000,
        run_as_gid=1000,
        writable_tmpfs_bytes=8 * 1024 * 1024,
        writable_shm_bytes=8 * 1024 * 1024,
        workspace=BaseWorkspace(
            workspace_type="base",
            base_commit="1" * 40,
            workspace_digest=DIGEST_B,
        ),
        observed_started_at=NOW,
        observed_ended_at=NOW + timedelta(seconds=1),
        observed_duration_ms=1_000,
    )


def _junit(*, failures: int = 0, errors: int = 0) -> bytes:
    if failures:
        testcase = '<testcase name="test_one"><failure /></testcase>'
    elif errors:
        testcase = '<testcase name="test_one"><error /></testcase>'
    else:
        testcase = '<testcase name="test_one" />'
    return (
        f'<testsuites><testsuite tests="1" failures="{failures}" errors="{errors}" '
        f'skipped="0">{testcase}</testsuite></testsuites>'
    ).encode()


def test_records_raw_evidence_and_complete_passing_junit(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)

    recorded = record_docker_test_execution(
        store=store,
        context=_context(),
        outcome=_outcome(),
        junit_xml=_junit(),
    )

    assert recorded.execution_result.terminal_state is ExecutionTerminalState.EXITED
    assert recorded.execution_result.timing_scope is ExecutionTimingScope.EXECUTOR_LIFECYCLE
    assert recorded.test_result.status is ResultStatus.PASSED
    assert recorded.test_result.parse_completeness is ParseCompleteness.COMPLETE
    assert recorded.test_result.counts.passed == 1
    assert recorded.execution_result.command != recorded.test_result.test_command
    assert recorded.test_result.junit_xml is not None
    assert recorded.execution_result.produced_artifacts == (recorded.test_result.junit_xml,)
    assert recorded.execution_result.run_as_uid == 1000
    assert recorded.execution_result.writable_tmpfs_bytes == 8 * 1024 * 1024
    assert recorded.execution_result.writable_shm_bytes == 8 * 1024 * 1024
    assert recorded.execution_result.sandbox.limits.writable_storage_scope == "workspace_tree"
    assert recorded.execution_result.resolved_environment_image_id == DIGEST_B
    assert recorded.execution_result.executor_instance_id == "e" * 64
    assert recorded.execution_result.stdout_total_bytes == len(b"raw stdout")
    assert recorded.test_result.logical_cwd == "."
    assert dict(recorded.test_result.parser_configuration.values)["max_testcases"] == 100_000
    assert store.read(recorded.execution_result.stdout, max_bytes=100) == b"raw stdout"
    assert store.read(recorded.test_result.junit_xml, max_bytes=10_000) == _junit()
    assert store.read(recorded.execution_record, max_bytes=100_000) == canonical_json_bytes(
        recorded.execution_result
    )
    assert store.read(recorded.test_record, max_bytes=100_000) == canonical_json_bytes(
        recorded.test_result
    )
    persisted = recorded.execution_result.model_dump(mode="json")
    assert str(tmp_path) not in str(persisted)


def test_recorder_rejects_validation_bypassing_docker_limitation_set(
    tmp_path: Path,
) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    outcome = _outcome()
    object.__setattr__(
        outcome,
        "capability_limitations",
        (DockerCapabilityLimitation.WRITABLE_STORAGE_POLLING,),
    )

    with pytest.raises(ValueError, match="complete ordered"):
        record_docker_test_execution(
            store=store,
            context=_context(),
            outcome=outcome,
            junit_xml=_junit(),
        )

    assert not tuple((store.root / "blobs").iterdir())


@pytest.mark.parametrize(
    "mutation",
    ["cleanup", "stdout", "terminal_reason", "string_limitations"],
)
def test_recorder_strictly_revalidates_the_complete_docker_outcome_before_writes(
    tmp_path: Path,
    mutation: str,
) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    outcome = _outcome()
    if mutation == "cleanup":
        object.__setattr__(outcome.cleanup, "attempted", False)
    elif mutation == "stdout":
        object.__setattr__(outcome.stdout, "total_bytes", -1)
    elif mutation == "terminal_reason":
        object.__setattr__(outcome, "terminal_reason", outcome.terminal_reason.value)
    else:
        object.__setattr__(
            outcome,
            "capability_limitations",
            tuple(item.value for item in LOCAL_DOCKER_CAPABILITY_LIMITATIONS),
        )

    with pytest.raises((TypeError, ValueError)):
        record_docker_test_execution(
            store=store,
            context=_context(),
            outcome=outcome,
            junit_xml=_junit(),
        )

    assert not tuple((store.root / "blobs").iterdir())


@pytest.mark.parametrize(
    ("junit", "exit_code", "expected"),
    [
        (_junit(failures=1), 1, ResultStatus.FAILED),
        (_junit(errors=1), 1, ResultStatus.ERROR),
        (b"not XML but terminal text might say passed", 0, ResultStatus.INCONCLUSIVE),
    ],
)
def test_semantics_come_only_from_validated_junit(
    tmp_path: Path,
    junit: bytes,
    exit_code: int,
    expected: ResultStatus,
) -> None:
    recorded = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
        context=_context(),
        outcome=_outcome(exit_code=exit_code),
        junit_xml=junit,
    )

    assert recorded.test_result.status is expected
    if expected is ResultStatus.INCONCLUSIVE:
        assert recorded.test_result.parse_completeness is ParseCompleteness.NOT_PARSED
        assert recorded.test_result.counts.collected == 0


def test_all_skipped_junit_is_complete_but_inconclusive(tmp_path: Path) -> None:
    junit = (
        b'<testsuites><testsuite tests="1" failures="0" errors="0" skipped="1">'
        b'<testcase name="test_one"><skipped /></testcase></testsuite></testsuites>'
    )

    recorded = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
        context=_context(),
        outcome=_outcome(exit_code=0),
        junit_xml=junit,
    )

    assert recorded.test_result.parse_completeness is ParseCompleteness.COMPLETE
    assert recorded.test_result.status is ResultStatus.INCONCLUSIVE
    assert "only skipped tests" in " ".join(recorded.test_result.parsing_warnings)
    assert recorded.execution_result.parsing_warnings == recorded.test_result.parsing_warnings


def test_behavioral_runtime_and_parser_inputs_change_record_identities(tmp_path: Path) -> None:
    base = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "base", writable=True),
        context=_context(),
        outcome=_outcome(),
        junit_xml=_junit(),
    )
    different_runtime = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "runtime", writable=True),
        context=replace(_context(), run_as_uid=1001),
        outcome=_outcome(),
        junit_xml=_junit(),
    )
    different_definition = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "definition", writable=True),
        context=replace(
            _context(),
            logical_cwd="tests",
            junit_limits=PytestJUnitLimits(max_testcases=99_999),
        ),
        outcome=_outcome(),
        junit_xml=_junit(),
    )

    assert (
        base.execution_result.execution_input_hash
        != different_runtime.execution_result.execution_input_hash
    )
    assert (
        base.test_result.test_definition_hash == different_runtime.test_result.test_definition_hash
    )
    assert (
        base.test_result.test_definition_hash
        != different_definition.test_result.test_definition_hash
    )
    assert (
        base.test_result.parser_configuration_hash
        != different_definition.test_result.parser_configuration_hash
    )


@pytest.mark.parametrize(
    ("reason", "started", "expected_execution", "expected_test"),
    [
        (
            DockerTerminalReason.IMAGE_UNAVAILABLE,
            False,
            ExecutionTerminalState.NOT_STARTED,
            ResultStatus.NOT_RUN,
        ),
        (
            DockerTerminalReason.TIMED_OUT,
            True,
            ExecutionTerminalState.TIMED_OUT,
            ResultStatus.TIMED_OUT,
        ),
        (
            DockerTerminalReason.OOM_KILLED,
            True,
            ExecutionTerminalState.OOM_KILLED,
            ResultStatus.ENVIRONMENT_ERROR,
        ),
    ],
)
def test_infrastructure_outcomes_do_not_become_patch_test_failures(
    tmp_path: Path,
    reason: DockerTerminalReason,
    started: bool,
    expected_execution: ExecutionTerminalState,
    expected_test: ResultStatus,
) -> None:
    outcome = _outcome(
        reason,
        command_started=started,
        exit_code=None,
        cleanup_succeeded=True if started else None,
    )

    recorded = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
        context=_context(),
        outcome=outcome,
        junit_xml=None,
    )

    assert recorded.execution_result.terminal_state is expected_execution
    assert recorded.test_result.status is expected_test
    assert recorded.test_result.status is not ResultStatus.FAILED
    assert recorded.test_result.environment_failure is not None


def test_unverified_cleanup_is_recorded_without_rewriting_primary_test_evidence(
    tmp_path: Path,
) -> None:
    recorded = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
        context=_context(),
        outcome=_outcome(exit_code=0, cleanup_succeeded=False),
        junit_xml=_junit(),
    )

    assert recorded.execution_result.terminal_state is ExecutionTerminalState.EXITED
    assert recorded.execution_result.exit_code == 0
    assert recorded.execution_result.cleanup_attempted is True
    assert recorded.execution_result.cleanup_confirmed_absent is False
    assert recorded.test_result.status is ResultStatus.PASSED
    assert "container cleanup was not verified" in recorded.test_result.parsing_warnings


def test_unknown_command_start_is_preserved_as_timed_sandbox_error(
    tmp_path: Path,
) -> None:
    detail = "container state inspection failed"
    recorded = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
        context=_context(),
        outcome=_outcome(
            DockerTerminalReason.CLIENT_ERROR,
            command_started=None,
            exit_code=None,
            detail=detail,
        ),
        junit_xml=None,
    )

    execution = recorded.execution_result
    assert execution.terminal_state is ExecutionTerminalState.SANDBOX_ERROR
    assert execution.started_at == NOW
    assert execution.ended_at == NOW + timedelta(seconds=1)
    assert execution.execution_duration_ms == 1_000
    assert execution.exit_code is None
    assert execution.command_start_state is ExecutionStartState.UNKNOWN
    assert execution.termination_reason == "docker client_error"
    assert recorded.test_result.status is ResultStatus.ENVIRONMENT_ERROR
    assert recorded.test_result.environment_failure is EnvironmentFailureCategory.SANDBOX


@pytest.mark.parametrize(
    ("reason", "detail", "expected_prefix"),
    [
        (
            DockerTerminalReason.IMAGE_UNAVAILABLE,
            "local image inspection failed",
            "docker image_unavailable",
        ),
        (
            DockerTerminalReason.TIMED_OUT,
            "container kill raised RuntimeError",
            "container command timed out",
        ),
    ],
)
def test_abnormal_execution_persists_only_typed_summary(
    tmp_path: Path,
    reason: DockerTerminalReason,
    detail: str,
    expected_prefix: str,
) -> None:
    started = reason is not DockerTerminalReason.IMAGE_UNAVAILABLE
    recorded = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
        context=_context(),
        outcome=_outcome(
            reason,
            command_started=started,
            exit_code=None,
            cleanup_succeeded=True if started else None,
            detail=detail,
        ),
        junit_xml=None,
    )

    assert recorded.execution_result.termination_reason == expected_prefix


def test_record_context_refuses_non_allowlisted_environment_values() -> None:
    with pytest.raises(ValueError, match="non-allowlisted"):
        replace(_context(), environment=(("API_TOKEN", "secret"),))


def test_docker_details_reject_host_path_separators_before_recording() -> None:
    with pytest.raises(ValueError, match="host-path separators"):
        _outcome(
            DockerTerminalReason.CLIENT_ERROR,
            command_started=None,
            exit_code=None,
            detail="/private/host/path",
        )
    with pytest.raises(ValueError, match="host-path separators"):
        DockerCleanupOutcome(
            reason=DockerCleanupReason.STILL_PRESENT,
            attempted=True,
            confirmed_absent=False,
            detail=r"C:\host\path",
        )


def test_record_context_cross_binds_workspace_repository_identity() -> None:
    context = _context()
    mismatches = (
        (
            BaseWorkspace(
                workspace_type="base",
                base_commit="2" * 40,
                workspace_digest=DIGEST_B,
            ),
            "base commit",
        ),
        (
            BaseWorkspace(
                workspace_type="base",
                base_commit="1" * 40,
                workspace_digest=DIGEST_C,
            ),
            "workspace digest",
        ),
    )
    for workspace, message in mismatches:
        with pytest.raises(ValueError, match=message):
            replace(context, workspace=workspace)


def test_record_context_rejects_contradictory_workspace_role_and_patch() -> None:
    base = _context()
    candidate_workspace = CandidateWorkspace(
        workspace_type="candidate",
        candidate_id="candidate-1",
        base_commit=base.repository_state.base_commit,
        patch_hash=DIGEST_A,
        workspace_digest=base.repository_state.workspace_digest,
    )

    with pytest.raises(ValueError, match="patch hash"):
        replace(base, workspace=candidate_workspace)

    candidate_state = base.repository_state.model_copy(update={"patch_hash": DIGEST_A})
    candidate = replace(
        base,
        purpose=ExecutionPurpose.CANDIDATE_TEST,
        repository_state=candidate_state,
        workspace=candidate_workspace,
    )
    assert isinstance(candidate.workspace, CandidateWorkspace)


def test_recording_rejects_oversized_retained_streams_before_persistence(
    tmp_path: Path,
) -> None:
    context = _context()
    limits = context.sandbox.limits.model_copy(update={"stdout_max_bytes": 4})
    bounded_context = replace(
        context,
        sandbox=context.sandbox.model_copy(update={"limits": limits}),
    )

    with pytest.raises(ValueError, match="retained stdout"):
        record_docker_test_execution(
            store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
            context=bounded_context,
            outcome=_outcome(stdout=_stream(b"12345")),
            junit_xml=None,
        )


def test_oversized_junit_is_not_persisted_or_hashed(
    tmp_path: Path,
) -> None:
    context = replace(_context(), junit_limits=PytestJUnitLimits(max_bytes=4))
    recorded = record_docker_test_execution(
        store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
        context=context,
        outcome=_outcome(),
        junit_xml=b"12345",
    )

    assert recorded.test_result.junit_xml is None
    assert recorded.execution_result.produced_artifacts == ()
    assert recorded.test_result.parse_completeness is ParseCompleteness.NOT_PARSED
    assert "exceeds the 4-byte" in " ".join(recorded.test_result.parsing_warnings)
