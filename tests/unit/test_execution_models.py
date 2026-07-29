"""Unit tests for persisted execution-domain contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from patchproof.artifacts.models import ArtifactReference
from patchproof.sandbox.models import (
    AgentRunOwner,
    BaseWorkspace,
    EnvironmentFailureCategory,
    EnvironmentImage,
    ExecutionCleanupReason,
    ExecutionPurpose,
    ExecutionResult,
    ExecutionStartState,
    ExecutionTerminalState,
    ExecutionTimingScope,
    NetworkPolicy,
    ParseCompleteness,
    ParserConfiguration,
    RepositoryState,
    ResourceLimit,
    ResultOrigin,
    SandboxIdentity,
    SandboxLimits,
    ToolVersion,
    VerificationRun,
    VerificationRunOwner,
    VerificationRunStatus,
)
from patchproof.sandbox.models import (
    TestCounts as ParsedTestCounts,
)
from patchproof.sandbox.models import (
    TestFramework as Framework,
)
from patchproof.sandbox.models import (
    TestResult as ParsedTestResult,
)
from patchproof.sandbox.models import (
    TestStatus as ParsedTestStatus,
)
from patchproof.sandbox.models import (
    TestSuiteRole as SuiteRole,
)
from patchproof.serialization import canonical_model_digest

SHA256 = "sha256:" + ("a" * 64)
OTHER_SHA256 = "sha256:" + ("b" * 64)
COMMIT = "c" * 40
STARTED_AT = datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
ENDED_AT = STARTED_AT + timedelta(seconds=2)


def _artifact(logical_name: str, *, byte_count: int = 10) -> ArtifactReference:
    return ArtifactReference(
        digest=SHA256,
        byte_count=byte_count,
        media_type="text/plain",
        producer="sandbox-executor/0.1",
        logical_name=logical_name,
    )


def _run_data() -> dict[str, object]:
    return {
        "schema_version": "1",
        "created_at": STARTED_AT,
        "verification_run_id": "verify-001",
        "verification_input_identity_version": "verification-input-v1",
        "verification_input_hash": SHA256,
        "task_id": "fixture/example-1",
        "task_manifest_hash": SHA256,
        "candidate_id": "candidate-001",
        "base_commit": COMMIT,
        "patch_hash": OTHER_SHA256,
        "verifier_source_revision": COMMIT,
        "verifier_source_dirty": False,
        "harness_configuration_identity_version": "original-test-harness-v1",
        "harness_configuration_hash": SHA256,
        "module_schedule": ("baseline", "original-tests"),
        "risk_policy_version": "risk-v1",
        "environment_image_digest": SHA256,
        "sandbox_policy_version": "sandbox-v1",
        "tool_versions": (ToolVersion(name="git", version="2.45.0"),),
        "started_at": STARTED_AT,
        "status": VerificationRunStatus.RUNNING,
    }


def _limits() -> SandboxLimits:
    return SandboxLimits(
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


def _execution_data() -> dict[str, object]:
    return {
        "schema_version": "1",
        "created_at": ENDED_AT,
        "execution_id": "execution-001",
        "execution_input_hash": SHA256,
        "purpose": ExecutionPurpose.BASELINE_TEST,
        "owner": VerificationRunOwner(
            owner_type="verification_run", verification_run_id="verify-001"
        ),
        "command": ("python", "-m", "pytest", "-q"),
        "logical_cwd": ".",
        "environment_keys": ("HOME", "PATH"),
        "environment_digest": SHA256,
        "repository_state": RepositoryState(
            task_id="fixture/example-1",
            task_manifest_hash=SHA256,
            base_commit=COMMIT,
            workspace_digest=SHA256,
            patch_hash=None,
            dirty_state_digest=SHA256,
        ),
        "environment_image": EnvironmentImage(
            reference="registry.example/patchproof-python@sha256:" + ("a" * 64),
            digest=SHA256,
        ),
        "sandbox": SandboxIdentity(
            policy_name="local-docker",
            policy_version="1",
            limits=_limits(),
        ),
        "terminal_state": ExecutionTerminalState.EXITED,
        "command_start_state": ExecutionStartState.CONFIRMED_STARTED,
        "timing_scope": ExecutionTimingScope.EXECUTOR_LIFECYCLE,
        "started_at": STARTED_AT,
        "ended_at": ENDED_AT,
        "execution_duration_ms": 2_000,
        "exit_code": 0,
        "stdout": _artifact("executions/execution-001/stdout.txt"),
        "stderr": _artifact("executions/execution-001/stderr.txt", byte_count=0),
        "stdout_truncated": False,
        "stderr_truncated": False,
        "stdout_total_bytes": 10,
        "stderr_total_bytes": 0,
        "executor_name": "docker-executor",
        "executor_version": "0.1.0",
        "result_origin": ResultOrigin.OBSERVED,
    }


def _test_result_data() -> dict[str, object]:
    parser_configuration = ParserConfiguration(
        schema_version="1",
        values=(("max_bytes", 1024),),
    )
    return {
        "schema_version": "1",
        "created_at": ENDED_AT,
        "test_result_id": "tests-001",
        "test_definition_hash": SHA256,
        "execution_id": "execution-001",
        "owner": VerificationRunOwner(
            owner_type="verification_run", verification_run_id="verify-001"
        ),
        "task_id": "fixture/example-1",
        "task_manifest_hash": SHA256,
        "workspace": BaseWorkspace(
            workspace_type="base", base_commit=COMMIT, workspace_digest=SHA256
        ),
        "suite_role": SuiteRole.ORIGINAL,
        "test_command": ("python", "-m", "pytest", "-q"),
        "logical_cwd": ".",
        "framework": Framework.PYTEST,
        "parser_name": "pytest-summary",
        "parser_version": "1",
        "parser_configuration": parser_configuration,
        "parser_configuration_hash": canonical_model_digest(parser_configuration),
        "parse_completeness": ParseCompleteness.COMPLETE,
        "counts": ParsedTestCounts(
            collected=2,
            passed=2,
            failed=0,
            errored=0,
            skipped=0,
            deselected=0,
        ),
        "status": ParsedTestStatus.PASSED,
        "execution_terminal_state": ExecutionTerminalState.EXITED,
        "timing_scope": ExecutionTimingScope.EXECUTOR_LIFECYCLE,
        "exit_code": 0,
        "started_at": STARTED_AT,
        "ended_at": ENDED_AT,
        "execution_duration_ms": 2_000,
        "raw_stdout": _artifact("executions/execution-001/stdout.txt"),
        "raw_stderr": _artifact("executions/execution-001/stderr.txt", byte_count=0),
        "junit_xml": _artifact("executions/execution-001/pytest-junit.xml"),
        "result_origin": ResultOrigin.OBSERVED,
    }


def test_verification_run_records_running_and_completed_lifecycle() -> None:
    running = VerificationRun.model_validate(_run_data())
    assert running.status is VerificationRunStatus.RUNNING

    completed_data = _run_data()
    completed_data.update(
        status=VerificationRunStatus.COMPLETED,
        ended_at=ENDED_AT,
        execution_duration_ms=2_000,
        report_ids=("report-001",),
        final_report_id="report-001",
        artifact_manifest_ids=("artefacts-001",),
    )
    completed = VerificationRun.model_validate(completed_data)

    assert completed.final_report_id == "report-001"
    assert completed.ended_at == ENDED_AT


def test_verification_run_loads_legacy_v1_without_identity_versions() -> None:
    legacy = _run_data()
    del legacy["verification_input_identity_version"]
    del legacy["harness_configuration_identity_version"]

    run = VerificationRun.model_validate(legacy)

    assert run.verification_input_identity_version is None
    assert run.harness_configuration_identity_version is None


@pytest.mark.parametrize(
    "updates",
    (
        {"verification_input_identity_version": "unknown-input-v9"},
        {"harness_configuration_identity_version": "unknown-harness-v9"},
        {"harness_configuration_identity_version": None},
    ),
)
def test_verification_run_rejects_unknown_or_partial_identity_versions(
    updates: dict[str, object],
) -> None:
    data = _run_data()
    data.update(updates)

    with pytest.raises(ValidationError):
        VerificationRun.model_validate(data)


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        (
            {"status": VerificationRunStatus.FAILED, "ended_at": ENDED_AT},
            "terminal verification runs require end time and duration",
        ),
        (
            {
                "status": VerificationRunStatus.FAILED,
                "ended_at": ENDED_AT,
                "execution_duration_ms": 2_000,
            },
            "failed verification runs require a failure reason",
        ),
        (
            {
                "status": VerificationRunStatus.CANCELLED,
                "ended_at": ENDED_AT,
                "execution_duration_ms": 2_000,
            },
            "cancelled or abstained runs require a stopping reason",
        ),
        (
            {"module_schedule": ("baseline", "baseline")},
            "module schedule must not contain duplicates",
        ),
    ],
)
def test_verification_run_rejects_incoherent_lifecycle(
    updates: dict[str, object], message: str
) -> None:
    data = _run_data()
    data.update(updates)

    with pytest.raises(ValidationError, match=message):
        VerificationRun.model_validate(data)


def test_persisted_models_are_strict_frozen_and_forbid_extra_fields() -> None:
    data = _run_data()
    data["unexpected"] = True
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        VerificationRun.model_validate(data)

    run = VerificationRun.model_validate(_run_data())
    with pytest.raises(ValidationError, match="Instance is frozen"):
        run.status = VerificationRunStatus.COMPLETED

    execution_data = _execution_data()
    execution_data["command"] = ["pytest"]
    with pytest.raises(ValidationError, match="valid tuple"):
        ExecutionResult.model_validate(execution_data)

    execution_data = _execution_data()
    execution_data["schema_version"] = "2"
    with pytest.raises(ValidationError, match="schema_version"):
        ExecutionResult.model_validate(execution_data)


def test_environment_image_reference_and_digest_must_match() -> None:
    with pytest.raises(ValidationError, match="must end with its immutable digest"):
        EnvironmentImage(
            reference="registry.example/python@sha256:" + ("b" * 64),
            digest=SHA256,
        )

    with pytest.raises(ValidationError, match="must not contain whitespace"):
        EnvironmentImage(
            reference="registry.example/my image@" + SHA256,
            digest=SHA256,
        )

    with pytest.raises(ValidationError, match="one OCI reference"):
        EnvironmentImage(reference="@" + SHA256, digest=SHA256)

    with pytest.raises(ValidationError, match="named reference"):
        EnvironmentImage(reference="--runtime-option@" + SHA256, digest=SHA256)


@pytest.mark.parametrize("environment_key", ["BAD=VALUE", "BAD\nKEY", "9INVALID"])
def test_environment_keys_use_portable_names(environment_key: str) -> None:
    data = _execution_data()
    data["environment_keys"] = (environment_key,)

    with pytest.raises(ValidationError, match="portable variable name"):
        ExecutionResult.model_validate(data)


def test_timestamps_must_be_utc() -> None:
    data = _run_data()
    data["started_at"] = datetime(2026, 1, 2, 12, 0)
    with pytest.raises(ValidationError, match="timezone-aware UTC"):
        VerificationRun.model_validate(data)

    data["started_at"] = datetime(2026, 1, 2, 13, 0, tzinfo=timezone(timedelta(hours=1)))
    with pytest.raises(ValidationError, match="timezone-aware UTC"):
        VerificationRun.model_validate(data)


def test_execution_accepts_both_discriminated_owner_types() -> None:
    verification_execution = ExecutionResult.model_validate(_execution_data())
    assert isinstance(verification_execution.owner, VerificationRunOwner)

    data = _execution_data()
    data["owner"] = AgentRunOwner(owner_type="agent_run", agent_run_id="agent-001")
    agent_execution = ExecutionResult.model_validate(data)
    assert isinstance(agent_execution.owner, AgentRunOwner)

    data["owner"] = {"owner_type": "report", "report_id": "report-001"}
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        ExecutionResult.model_validate(data)


def test_execution_records_runtime_writable_allocations_together() -> None:
    incomplete = _execution_data()
    incomplete.update(
        run_as_uid=1000,
        run_as_gid=1000,
        writable_tmpfs_bytes=8 * 1024 * 1024,
    )
    with pytest.raises(ValidationError, match="shared-memory size"):
        ExecutionResult.model_validate(incomplete)

    complete = dict(incomplete)
    complete["writable_shm_bytes"] = 8 * 1024 * 1024
    execution = ExecutionResult.model_validate(complete)

    assert execution.sandbox.limits.writable_storage_scope == "workspace_tree"
    assert execution.writable_shm_bytes == 8 * 1024 * 1024


def test_execution_distinguishes_not_started_exited_and_timed_out() -> None:
    not_started_data = _execution_data()
    not_started_data.update(
        terminal_state=ExecutionTerminalState.NOT_STARTED,
        command_start_state=ExecutionStartState.NOT_STARTED,
        started_at=None,
        ended_at=None,
        execution_duration_ms=None,
        exit_code=None,
        termination_reason="container runtime unavailable",
    )
    not_started = ExecutionResult.model_validate(not_started_data)
    assert not_started.exit_code is None

    missing_exit_code = _execution_data()
    missing_exit_code["exit_code"] = None
    with pytest.raises(ValidationError, match="exited executions require an exit code"):
        ExecutionResult.model_validate(missing_exit_code)

    timed_out_data = _execution_data()
    timed_out_data.update(
        terminal_state=ExecutionTerminalState.TIMED_OUT,
        exit_code=None,
        termination_reason="command deadline exceeded",
    )
    timed_out = ExecutionResult.model_validate(timed_out_data)
    assert timed_out.terminal_state is ExecutionTerminalState.TIMED_OUT

    unknown_start = _execution_data()
    unknown_start.update(
        terminal_state=ExecutionTerminalState.SANDBOX_ERROR,
        command_start_state=ExecutionStartState.UNKNOWN,
        exit_code=None,
        termination_reason="sandbox lifecycle evidence was incomplete",
    )
    result = ExecutionResult.model_validate(unknown_start)
    assert result.command_start_state is ExecutionStartState.UNKNOWN

    unknown_exit = _execution_data()
    unknown_exit["command_start_state"] = ExecutionStartState.UNKNOWN
    with pytest.raises(ValidationError, match="unknown command start"):
        ExecutionResult.model_validate(unknown_exit)


@pytest.mark.parametrize(
    ("updates", "message"),
    [
        (
            {"ended_at": STARTED_AT - timedelta(milliseconds=1)},
            "execution end time must not precede start time",
        ),
        ({"execution_duration_ms": -1}, "greater than or equal to 0"),
        (
            {"logical_cwd": "../checkout"},
            "logical path must not contain parent traversal",
        ),
        ({"logical_cwd": "C:/checkout"}, "Windows drive prefix"),
        ({"logical_cwd": "checkout\nspoof"}, "control characters"),
        (
            {
                "terminal_state": ExecutionTerminalState.OOM_KILLED,
                "exit_code": 137,
                "termination_reason": "killed",
            },
            "OOM-killed executions require memory-limit evidence",
        ),
    ],
)
def test_execution_rejects_incoherent_process_evidence(
    updates: dict[str, object], message: str
) -> None:
    data = _execution_data()
    data.update(updates)
    with pytest.raises(ValidationError, match=message):
        ExecutionResult.model_validate(data)


def test_execution_records_resource_limit_separately_from_timeout() -> None:
    data = _execution_data()
    data.update(
        terminal_state=ExecutionTerminalState.OOM_KILLED,
        exit_code=137,
        termination_reason="container reported OOM kill",
        resource_limit=ResourceLimit.MEMORY,
    )
    result = ExecutionResult.model_validate(data)
    assert result.resource_limit is ResourceLimit.MEMORY


def test_execution_records_cleanup_without_rewriting_command_termination() -> None:
    data = _execution_data()
    data.update(
        cleanup_reason=ExecutionCleanupReason.STILL_PRESENT,
        cleanup_attempted=True,
        cleanup_confirmed_absent=False,
    )

    result = ExecutionResult.model_validate(data)

    assert result.terminal_state is ExecutionTerminalState.EXITED
    assert result.cleanup_reason is ExecutionCleanupReason.STILL_PRESENT

    data["cleanup_confirmed_absent"] = True
    with pytest.raises(ValidationError, match="unverified cleanup"):
        ExecutionResult.model_validate(data)

    not_required = _execution_data()
    not_required["cleanup_confirmed_absent"] = True
    with pytest.raises(ValidationError, match="not required"):
        ExecutionResult.model_validate(not_required)


def test_execution_stream_totals_reconstruct_truncation() -> None:
    smaller = _execution_data()
    smaller["stdout_total_bytes"] = 9
    with pytest.raises(ValidationError, match="smaller than retained"):
        ExecutionResult.model_validate(smaller)

    inconsistent = _execution_data()
    inconsistent["stdout_total_bytes"] = 11
    with pytest.raises(ValidationError, match="truncation must agree"):
        ExecutionResult.model_validate(inconsistent)

    truncated = _execution_data()
    truncated.update(stdout_total_bytes=11, stdout_truncated=True)
    assert ExecutionResult.model_validate(truncated).stdout_total_bytes == 11


def test_repository_state_explicitly_scopes_pre_execution_digest() -> None:
    with pytest.raises(ValidationError, match="must equal workspace digest"):
        RepositoryState(
            task_id="fixture/example-1",
            task_manifest_hash=SHA256,
            base_commit=COMMIT,
            workspace_digest=SHA256,
            dirty_state_digest=OTHER_SHA256,
        )


def test_baseline_and_candidate_purposes_require_matching_repository_states() -> None:
    baseline_data = _execution_data()
    repository_state = baseline_data["repository_state"]
    assert isinstance(repository_state, RepositoryState)
    baseline_data["repository_state"] = repository_state.model_copy(update={"patch_hash": SHA256})
    with pytest.raises(ValidationError, match="baseline test execution must use an unpatched"):
        ExecutionResult.model_validate(baseline_data)

    candidate_data = _execution_data()
    candidate_data["purpose"] = ExecutionPurpose.CANDIDATE_TEST
    with pytest.raises(ValidationError, match="candidate test execution requires"):
        ExecutionResult.model_validate(candidate_data)

    candidate_data["repository_state"] = repository_state.model_copy(update={"patch_hash": SHA256})
    candidate = ExecutionResult.model_validate(candidate_data)
    assert candidate.repository_state.patch_hash == SHA256


def test_test_result_preserves_semantics_and_raw_evidence() -> None:
    result = ParsedTestResult.model_validate(_test_result_data())

    assert result.status is ParsedTestStatus.PASSED
    assert result.counts.passed == 2
    assert result.raw_stdout.digest == SHA256


def test_test_counts_are_nonnegative_and_bounded_by_collection() -> None:
    with pytest.raises(ValidationError, match="greater than or equal to 0"):
        ParsedTestCounts(
            collected=1,
            passed=-1,
            failed=0,
            errored=0,
            skipped=0,
            deselected=0,
        )

    with pytest.raises(ValidationError, match="exceed collected count"):
        ParsedTestCounts(
            collected=1,
            passed=1,
            failed=1,
            errored=0,
            skipped=0,
            deselected=0,
        )


def test_unparsed_results_cannot_claim_counts() -> None:
    data = _test_result_data()
    data.update(
        parse_completeness=ParseCompleteness.NOT_PARSED,
        status=ParsedTestStatus.INCONCLUSIVE,
        exit_code=2,
    )
    with pytest.raises(ValidationError, match="must not claim parsed counts"):
        ParsedTestResult.model_validate(data)


@pytest.mark.parametrize(
    ("terminal_state", "status", "environment_failure"),
    [
        (
            ExecutionTerminalState.TIMED_OUT,
            ParsedTestStatus.TIMED_OUT,
            EnvironmentFailureCategory.TIMEOUT,
        ),
        (
            ExecutionTerminalState.OOM_KILLED,
            ParsedTestStatus.ENVIRONMENT_ERROR,
            EnvironmentFailureCategory.OOM,
        ),
        (
            ExecutionTerminalState.SANDBOX_ERROR,
            ParsedTestStatus.ENVIRONMENT_ERROR,
            EnvironmentFailureCategory.SANDBOX,
        ),
    ],
)
def test_test_result_keeps_environment_failures_out_of_patch_outcomes(
    terminal_state: ExecutionTerminalState,
    status: ParsedTestStatus,
    environment_failure: EnvironmentFailureCategory,
) -> None:
    data = _test_result_data()
    data.update(
        execution_terminal_state=terminal_state,
        status=status,
        environment_failure=environment_failure,
        exit_code=None,
        parse_completeness=ParseCompleteness.PARTIAL,
    )
    result = ParsedTestResult.model_validate(data)
    assert result.status is not ParsedTestStatus.FAILED


def test_exited_test_result_cannot_be_misclassified_as_timed_out() -> None:
    data = _test_result_data()
    data.update(
        status=ParsedTestStatus.TIMED_OUT,
        environment_failure=EnvironmentFailureCategory.TIMEOUT,
    )
    with pytest.raises(ValidationError, match="environment failure contradicts"):
        ParsedTestResult.model_validate(data)


def test_not_started_test_result_has_no_process_or_parsed_evidence() -> None:
    data = _test_result_data()
    data.update(
        execution_terminal_state=ExecutionTerminalState.NOT_STARTED,
        status=ParsedTestStatus.NOT_RUN,
        environment_failure=EnvironmentFailureCategory.SETUP,
        started_at=None,
        ended_at=None,
        execution_duration_ms=None,
        exit_code=None,
        parse_completeness=ParseCompleteness.NOT_PARSED,
        counts=ParsedTestCounts(
            collected=0,
            passed=0,
            failed=0,
            errored=0,
            skipped=0,
            deselected=0,
        ),
    )
    result = ParsedTestResult.model_validate(data)
    assert result.status is ParsedTestStatus.NOT_RUN


def test_passing_and_failing_test_statuses_require_matching_counts() -> None:
    data = _test_result_data()
    data["counts"] = ParsedTestCounts(
        collected=2,
        passed=1,
        failed=1,
        errored=0,
        skipped=0,
        deselected=0,
    )
    with pytest.raises(ValidationError, match="at least one passed test"):
        ParsedTestResult.model_validate(data)

    data.update(status=ParsedTestStatus.FAILED, exit_code=1)
    result = ParsedTestResult.model_validate(data)
    assert result.status is ParsedTestStatus.FAILED


@pytest.mark.parametrize(
    "counts",
    [
        ParsedTestCounts(
            collected=0,
            passed=0,
            failed=0,
            errored=0,
            skipped=0,
            deselected=0,
        ),
        ParsedTestCounts(
            collected=2,
            passed=0,
            failed=0,
            errored=0,
            skipped=2,
            deselected=0,
        ),
    ],
)
def test_passing_status_requires_at_least_one_passed_test(counts: ParsedTestCounts) -> None:
    data = _test_result_data()
    data["counts"] = counts

    with pytest.raises(ValidationError, match="at least one passed test"):
        ParsedTestResult.model_validate(data)


def test_parsed_pytest_result_requires_retained_junit_evidence() -> None:
    data = _test_result_data()
    data["junit_xml"] = None

    with pytest.raises(ValidationError, match="require retained JUnit"):
        ParsedTestResult.model_validate(data)


def test_restricted_hidden_output_is_only_allowed_for_hidden_suite() -> None:
    data = _test_result_data()
    data["restricted_hidden_result"] = _artifact("hidden/aggregate.json")
    with pytest.raises(ValidationError, match="only valid for hidden suites"):
        ParsedTestResult.model_validate(data)

    data["suite_role"] = SuiteRole.HIDDEN
    result = ParsedTestResult.model_validate(data)
    assert result.restricted_hidden_result is not None
