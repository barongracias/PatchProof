"""Convert one observed Docker test lifecycle into persisted evidence records."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from patchproof.artifacts import ArtifactReference, LocalArtifactStore
from patchproof.sandbox.docker import (
    DockerExecutionOutcome,
    DockerTerminalReason,
    derive_writable_shm_bytes,
    revalidate_local_docker_execution_outcome,
)
from patchproof.sandbox.models import (
    BaseWorkspace,
    CandidateWorkspace,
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
    TestCounts,
    TestFramework,
    TestResult,
    TestStatus,
    TestSuiteRole,
    TestWorkspace,
    VerificationRunOwner,
)
from patchproof.serialization import canonical_json_bytes, canonical_model_digest
from patchproof.verification.pytest_junit import (
    DEFAULT_PYTEST_JUNIT_LIMITS,
    PytestJUnitError,
    PytestJUnitLimits,
    PytestJUnitSummary,
    parse_pytest_junit,
)

_PRODUCER = "patchproof.execution-recorder@1"
_PARSER_NAME = "patchproof-pytest-junit"
_PARSER_VERSION = "1"
_ALLOWED_ENVIRONMENT_NAMES = frozenset({"PYTHONHASHSEED", "TZ"})
CONTAINER_CLEANUP_UNVERIFIED_WARNING = "container cleanup was not verified"


@dataclass(frozen=True, slots=True)
class TestExecutionContext:
    """Host-path-free context captured around one Docker invocation."""

    execution_id: str
    test_result_id: str
    verification_run_id: str
    purpose: ExecutionPurpose
    suite_role: TestSuiteRole
    command: tuple[str, ...]
    test_command: tuple[str, ...]
    logical_cwd: str
    environment: tuple[tuple[str, str], ...]
    repository_state: RepositoryState
    environment_image: EnvironmentImage
    sandbox: SandboxIdentity
    run_as_uid: int
    run_as_gid: int
    writable_tmpfs_bytes: int
    writable_shm_bytes: int
    workspace: TestWorkspace
    observed_started_at: datetime
    observed_ended_at: datetime
    observed_duration_ms: int
    executor_name: str = "local-docker"
    executor_version: str = "1"
    junit_limits: PytestJUnitLimits = DEFAULT_PYTEST_JUNIT_LIMITS

    def __post_init__(self) -> None:
        if not self.execution_id or not self.test_result_id or not self.verification_run_id:
            raise ValueError("execution, test-result, and verification-run IDs must not be blank")
        if not self.command or not self.command[0] or any("\0" in item for item in self.command):
            raise ValueError("execution command must be a non-empty NUL-free argument vector")
        if (
            not self.test_command
            or not self.test_command[0]
            or any("\0" in item for item in self.test_command)
        ):
            raise ValueError("declared test command must be a non-empty NUL-free argument vector")
        if self.observed_ended_at < self.observed_started_at:
            raise ValueError("observed execution end must not precede its start")
        if (
            isinstance(self.observed_duration_ms, bool)
            or not isinstance(self.observed_duration_ms, int)
            or self.observed_duration_ms < 0
        ):
            raise ValueError("observed duration must be a non-negative integer")
        names = tuple(name for name, _value in self.environment)
        if len(names) != len(set(names)):
            raise ValueError("recorded environment names must be unique")
        if set(names).difference(_ALLOWED_ENVIRONMENT_NAMES):
            raise ValueError("recorded environment contains a non-allowlisted name")
        if self.sandbox.limits.network_policy is not NetworkPolicy.NONE:
            raise ValueError("Phase 1 execution records require the no-network sandbox policy")
        for label, value in (
            ("runtime UID", self.run_as_uid),
            ("runtime GID", self.run_as_gid),
            ("writable tmpfs bytes", self.writable_tmpfs_bytes),
            ("writable shared-memory bytes", self.writable_shm_bytes),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{label} must be a positive integer")
        if self.writable_tmpfs_bytes > self.sandbox.limits.memory_bytes:
            raise ValueError("writable tmpfs bytes exceed the sandbox memory limit")
        if self.writable_shm_bytes > self.sandbox.limits.memory_bytes:
            raise ValueError("writable shared-memory bytes exceed the sandbox memory limit")
        if self.writable_shm_bytes != derive_writable_shm_bytes(self.writable_tmpfs_bytes):
            raise ValueError("writable shared-memory bytes do not match the Docker allocation")
        if self.workspace.base_commit != self.repository_state.base_commit:
            raise ValueError("test workspace base commit does not match repository state")
        if self.workspace.workspace_digest != self.repository_state.workspace_digest:
            raise ValueError("test workspace digest does not match repository state")
        if isinstance(self.workspace, BaseWorkspace):
            if self.repository_state.patch_hash is not None:
                raise ValueError("base test workspace cannot carry a repository patch hash")
            if self.purpose is ExecutionPurpose.CANDIDATE_TEST:
                raise ValueError("candidate test purpose requires a candidate workspace")
        else:
            if self.repository_state.patch_hash != self.workspace.patch_hash:
                raise ValueError("candidate workspace patch hash does not match repository state")
            if self.purpose is ExecutionPurpose.BASELINE_TEST:
                raise ValueError("baseline test purpose requires a base workspace")


@dataclass(frozen=True, slots=True)
class RecordedTestExecution:
    """Semantic and raw records plus their immutable JSON artefact references."""

    execution_result: ExecutionResult
    test_result: TestResult
    execution_record: ArtifactReference
    test_record: ArtifactReference


class _EnvironmentIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    values: tuple[tuple[str, str], ...]


class _ExecutionInputIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    purpose: ExecutionPurpose
    command: tuple[str, ...]
    logical_cwd: str
    environment: _EnvironmentIdentity
    repository_state: RepositoryState
    environment_image: EnvironmentImage
    sandbox: SandboxIdentity
    run_as_uid: int
    run_as_gid: int
    writable_tmpfs_bytes: int
    writable_shm_bytes: int
    executor_name: str
    executor_version: str


class _TestDefinitionIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    command: tuple[str, ...]
    logical_cwd: str
    workspace: BaseWorkspace | CandidateWorkspace
    suite_role: TestSuiteRole
    framework: TestFramework
    parser_name: str
    parser_version: str
    parser_configuration_hash: str


def derive_execution_environment_digest(
    environment: tuple[tuple[str, str], ...],
) -> str:
    """Derive the canonical identity of the exact execution environment values."""

    identity = _EnvironmentIdentity(values=tuple(sorted(environment)))
    return canonical_model_digest(identity)


def derive_execution_input_hash(
    *,
    purpose: ExecutionPurpose,
    command: tuple[str, ...],
    logical_cwd: str,
    environment: tuple[tuple[str, str], ...],
    repository_state: RepositoryState,
    environment_image: EnvironmentImage,
    sandbox: SandboxIdentity,
    run_as_uid: int,
    run_as_gid: int,
    writable_tmpfs_bytes: int,
    writable_shm_bytes: int,
    executor_name: str,
    executor_version: str,
) -> str:
    """Derive the recorder's canonical execution-input identity hash."""

    identity = _ExecutionInputIdentity(
        purpose=purpose,
        command=command,
        logical_cwd=logical_cwd,
        environment=_EnvironmentIdentity(values=tuple(sorted(environment))),
        repository_state=repository_state,
        environment_image=environment_image,
        sandbox=sandbox,
        run_as_uid=run_as_uid,
        run_as_gid=run_as_gid,
        writable_tmpfs_bytes=writable_tmpfs_bytes,
        writable_shm_bytes=writable_shm_bytes,
        executor_name=executor_name,
        executor_version=executor_version,
    )
    return canonical_model_digest(identity)


def derive_test_definition_hash(
    *,
    command: tuple[str, ...],
    logical_cwd: str,
    workspace: TestWorkspace,
    suite_role: TestSuiteRole,
    framework: TestFramework,
    parser_name: str,
    parser_version: str,
    parser_configuration_hash: str,
) -> str:
    """Derive the recorder's canonical semantic test-definition hash."""

    identity = _TestDefinitionIdentity(
        command=command,
        logical_cwd=logical_cwd,
        workspace=workspace,
        suite_role=suite_role,
        framework=framework,
        parser_name=parser_name,
        parser_version=parser_version,
        parser_configuration_hash=parser_configuration_hash,
    )
    return canonical_model_digest(identity)


def record_docker_test_execution(
    *,
    store: LocalArtifactStore,
    context: TestExecutionContext,
    outcome: DockerExecutionOutcome,
    junit_xml: bytes | None,
    additional_warnings: tuple[str, ...] = (),
) -> RecordedTestExecution:
    """Retain bounded stream prefixes/available JUnit and derive records without prose."""

    outcome = revalidate_local_docker_execution_outcome(outcome)
    if len(outcome.stdout.data) > context.sandbox.limits.stdout_max_bytes:
        raise ValueError("retained stdout exceeds the sandbox capture limit")
    if len(outcome.stderr.data) > context.sandbox.limits.stderr_max_bytes:
        raise ValueError("retained stderr exceeds the sandbox capture limit")
    if junit_xml is not None and not isinstance(junit_xml, bytes):
        raise TypeError("JUnit XML must be exact bytes or None")

    terminal_state, resource_limit, termination_reason = _execution_classification(outcome)
    prefix = _logical_record_prefix(context.verification_run_id, context.execution_id)
    stdout_reference = store.put(
        outcome.stdout.data,
        media_type="application/octet-stream",
        producer=_PRODUCER,
        logical_name=f"{prefix}/stdout.bin",
    )
    stderr_reference = store.put(
        outcome.stderr.data,
        media_type="application/octet-stream",
        producer=_PRODUCER,
        logical_name=f"{prefix}/stderr.bin",
    )
    junit_reference: ArtifactReference | None = None
    summary: PytestJUnitSummary | None = None
    if any(
        not warning
        or warning != warning.strip()
        or len(warning) > 500
        or any(ord(character) < 32 or ord(character) == 127 for character in warning)
        for warning in additional_warnings
    ):
        raise ValueError("additional parsing warnings must be bounded, printable, and trimmed")
    parsing_warnings = list(additional_warnings)
    if junit_xml is None:
        parsing_warnings.append("validated JUnit XML was not produced")
    elif len(junit_xml) > context.junit_limits.max_bytes:
        parsing_warnings.append(
            f"JUnit XML exceeds the {context.junit_limits.max_bytes}-byte parser limit"
        )
    else:
        junit_reference = store.put(
            junit_xml,
            media_type="application/xml",
            producer=_PRODUCER,
            logical_name=f"{prefix}/pytest-junit.xml",
        )
        if terminal_state is ExecutionTerminalState.NOT_STARTED:
            parsing_warnings.append("JUnit XML was not parsed because the command did not start")
        else:
            try:
                summary = parse_pytest_junit(junit_xml, limits=context.junit_limits)
            except PytestJUnitError as error:
                parsing_warnings.append(str(error))
            else:
                parsing_warnings.extend(summary.warnings)

    if outcome.cleanup_attempted and outcome.cleanup_succeeded is not True:
        parsing_warnings.append(CONTAINER_CLEANUP_UNVERIFIED_WARNING)
    if summary is not None and summary.counts.collected == 0:
        parsing_warnings.append("validated JUnit XML represented zero tests")
    elif (
        summary is not None
        and summary.counts.passed == 0
        and summary.counts.failed == 0
        and summary.counts.errored == 0
    ):
        parsing_warnings.append("validated JUnit XML represented only skipped tests")

    capability_warnings = tuple(
        dict.fromkeys(
            (
                *context.sandbox.capability_warnings,
                *(limitation.value for limitation in outcome.capability_limitations),
            )
        )
    )
    sandbox = context.sandbox.model_copy(
        update={"capability_warnings": capability_warnings},
    )

    environment = tuple(sorted(context.environment))
    execution_input_hash = derive_execution_input_hash(
        purpose=context.purpose,
        command=context.command,
        logical_cwd=context.logical_cwd,
        environment=environment,
        repository_state=context.repository_state,
        environment_image=context.environment_image,
        sandbox=sandbox,
        run_as_uid=context.run_as_uid,
        run_as_gid=context.run_as_gid,
        writable_tmpfs_bytes=context.writable_tmpfs_bytes,
        writable_shm_bytes=context.writable_shm_bytes,
        executor_name=context.executor_name,
        executor_version=context.executor_version,
    )
    lifecycle_may_include_command = outcome.command_started is not False
    command_start_state = (
        ExecutionStartState.CONFIRMED_STARTED
        if outcome.command_started is True
        else ExecutionStartState.NOT_STARTED
        if outcome.command_started is False
        else ExecutionStartState.UNKNOWN
    )
    started_at = context.observed_started_at if lifecycle_may_include_command else None
    ended_at = context.observed_ended_at if lifecycle_may_include_command else None
    duration_ms = context.observed_duration_ms if lifecycle_may_include_command else None
    exit_code = outcome.exit_code if outcome.command_started is True else None
    produced_artifacts = () if junit_reference is None else (junit_reference,)
    execution_result = ExecutionResult(
        schema_version="1",
        created_at=context.observed_ended_at,
        execution_id=context.execution_id,
        execution_input_hash=execution_input_hash,
        purpose=context.purpose,
        owner=VerificationRunOwner(
            owner_type="verification_run",
            verification_run_id=context.verification_run_id,
        ),
        command=context.command,
        logical_cwd=context.logical_cwd,
        environment_keys=tuple(name for name, _value in environment),
        environment_digest=derive_execution_environment_digest(environment),
        repository_state=context.repository_state,
        environment_image=context.environment_image,
        sandbox=sandbox,
        run_as_uid=context.run_as_uid,
        run_as_gid=context.run_as_gid,
        writable_tmpfs_bytes=context.writable_tmpfs_bytes,
        writable_shm_bytes=context.writable_shm_bytes,
        resolved_environment_image_id=outcome.image_id,
        executor_instance_id=outcome.container_id,
        terminal_state=terminal_state,
        command_start_state=command_start_state,
        timing_scope=ExecutionTimingScope.EXECUTOR_LIFECYCLE,
        started_at=started_at,
        ended_at=ended_at,
        execution_duration_ms=duration_ms,
        exit_code=exit_code,
        termination_reason=termination_reason,
        resource_limit=resource_limit,
        stdout=stdout_reference,
        stderr=stderr_reference,
        stdout_truncated=outcome.stdout.truncated,
        stderr_truncated=outcome.stderr.truncated,
        stdout_total_bytes=outcome.stdout.total_bytes,
        stderr_total_bytes=outcome.stderr.total_bytes,
        produced_artifacts=produced_artifacts,
        cleanup_reason=ExecutionCleanupReason(outcome.cleanup.reason.value),
        cleanup_attempted=outcome.cleanup.attempted,
        cleanup_confirmed_absent=outcome.cleanup.confirmed_absent,
        cleanup_detail=outcome.cleanup.detail,
        executor_name=context.executor_name,
        executor_version=context.executor_version,
        result_origin=ResultOrigin.OBSERVED,
        parsing_warnings=tuple(parsing_warnings),
    )

    counts = summary.counts if summary is not None else _empty_counts()
    parse_completeness = (
        ParseCompleteness.COMPLETE if summary is not None else ParseCompleteness.NOT_PARSED
    )
    status, environment_failure = _test_classification(
        terminal_state=terminal_state,
        exit_code=exit_code,
        counts=counts,
        parsed=summary is not None,
    )
    parser_configuration = ParserConfiguration(
        schema_version="1",
        values=tuple(
            sorted(
                (
                    ("max_bytes", context.junit_limits.max_bytes),
                    ("max_elements", context.junit_limits.max_elements),
                    ("max_testcases", context.junit_limits.max_testcases),
                    ("max_suites", context.junit_limits.max_suites),
                    ("max_depth", context.junit_limits.max_depth),
                )
            )
        ),
    )
    parser_configuration_hash = canonical_model_digest(parser_configuration)
    test_definition_hash = derive_test_definition_hash(
        command=context.test_command,
        logical_cwd=context.logical_cwd,
        workspace=context.workspace,
        suite_role=context.suite_role,
        framework=TestFramework.PYTEST,
        parser_name=_PARSER_NAME,
        parser_version=_PARSER_VERSION,
        parser_configuration_hash=parser_configuration_hash,
    )
    test_result = TestResult(
        schema_version="1",
        created_at=context.observed_ended_at,
        test_result_id=context.test_result_id,
        test_definition_hash=test_definition_hash,
        execution_id=context.execution_id,
        owner=execution_result.owner,
        task_id=context.repository_state.task_id,
        task_manifest_hash=context.repository_state.task_manifest_hash,
        workspace=context.workspace,
        suite_role=context.suite_role,
        test_command=context.test_command,
        logical_cwd=context.logical_cwd,
        framework=TestFramework.PYTEST,
        parser_name=_PARSER_NAME,
        parser_version=_PARSER_VERSION,
        parser_configuration=parser_configuration,
        parser_configuration_hash=parser_configuration_hash,
        parse_completeness=parse_completeness,
        counts=counts,
        status=status,
        execution_terminal_state=terminal_state,
        timing_scope=ExecutionTimingScope.EXECUTOR_LIFECYCLE,
        exit_code=exit_code,
        started_at=started_at,
        ended_at=ended_at,
        execution_duration_ms=duration_ms,
        raw_stdout=stdout_reference,
        raw_stderr=stderr_reference,
        junit_xml=junit_reference,
        result_origin=ResultOrigin.OBSERVED,
        environment_failure=environment_failure,
        parsing_warnings=tuple(parsing_warnings),
    )

    execution_record = store.put(
        canonical_json_bytes(execution_result),
        media_type="application/json",
        producer=_PRODUCER,
        logical_name=f"{prefix}/execution-result.json",
    )
    test_record = store.put(
        canonical_json_bytes(test_result),
        media_type="application/json",
        producer=_PRODUCER,
        logical_name=f"{prefix}/test-result.json",
    )
    return RecordedTestExecution(
        execution_result=execution_result,
        test_result=test_result,
        execution_record=execution_record,
        test_record=test_record,
    )


def _execution_classification(
    outcome: DockerExecutionOutcome,
) -> tuple[ExecutionTerminalState, ResourceLimit | None, str | None]:
    reason = outcome.terminal_reason
    if reason is DockerTerminalReason.EXITED:
        return ExecutionTerminalState.EXITED, None, None
    if reason is DockerTerminalReason.TIMED_OUT:
        return ExecutionTerminalState.TIMED_OUT, None, "container command timed out"
    if reason is DockerTerminalReason.OOM_KILLED:
        return (
            ExecutionTerminalState.OOM_KILLED,
            ResourceLimit.MEMORY,
            "container command was OOM-killed",
        )
    if reason is DockerTerminalReason.OUTPUT_LIMIT_EXCEEDED:
        if outcome.stderr.truncated and not outcome.stdout.truncated:
            resource = ResourceLimit.STDERR
        else:
            resource = ResourceLimit.STDOUT
        return (
            ExecutionTerminalState.RESOURCE_LIMITED,
            resource,
            "container command exceeded a captured-output limit",
        )
    if reason is DockerTerminalReason.WORKSPACE_LIMIT_EXCEEDED:
        return (
            ExecutionTerminalState.RESOURCE_LIMITED,
            ResourceLimit.WRITABLE_STORAGE,
            "container workspace exceeded the polling storage limit",
        )
    if reason in {DockerTerminalReason.IMAGE_UNAVAILABLE, DockerTerminalReason.CREATE_FAILED}:
        return ExecutionTerminalState.NOT_STARTED, None, f"docker {reason.value}"
    if reason in {
        DockerTerminalReason.WORKSPACE_MONITOR_ERROR,
        DockerTerminalReason.CLIENT_ERROR,
    }:
        state = (
            ExecutionTerminalState.SANDBOX_ERROR
            if outcome.command_started is not False
            else ExecutionTerminalState.NOT_STARTED
        )
        return state, None, f"docker {reason.value}"
    raise AssertionError(f"unhandled Docker terminal reason: {reason}")


def _test_classification(
    *,
    terminal_state: ExecutionTerminalState,
    exit_code: int | None,
    counts: TestCounts,
    parsed: bool,
) -> tuple[TestStatus, EnvironmentFailureCategory | None]:
    abnormal = {
        ExecutionTerminalState.NOT_STARTED: (TestStatus.NOT_RUN, EnvironmentFailureCategory.SETUP),
        ExecutionTerminalState.TIMED_OUT: (
            TestStatus.TIMED_OUT,
            EnvironmentFailureCategory.TIMEOUT,
        ),
        ExecutionTerminalState.OOM_KILLED: (
            TestStatus.ENVIRONMENT_ERROR,
            EnvironmentFailureCategory.OOM,
        ),
        ExecutionTerminalState.RESOURCE_LIMITED: (
            TestStatus.ENVIRONMENT_ERROR,
            EnvironmentFailureCategory.RESOURCE_LIMIT,
        ),
        ExecutionTerminalState.SANDBOX_ERROR: (
            TestStatus.ENVIRONMENT_ERROR,
            EnvironmentFailureCategory.SANDBOX,
        ),
        ExecutionTerminalState.CANCELLED: (
            TestStatus.CANCELLED,
            EnvironmentFailureCategory.CANCELLED,
        ),
    }
    if terminal_state in abnormal:
        return abnormal[terminal_state]
    if terminal_state is not ExecutionTerminalState.EXITED:
        raise AssertionError(f"unhandled execution terminal state: {terminal_state}")
    if not parsed or exit_code is None:
        return TestStatus.INCONCLUSIVE, None
    if exit_code == 0:
        if counts.failed or counts.errored or counts.collected == 0 or counts.passed == 0:
            return TestStatus.INCONCLUSIVE, None
        return TestStatus.PASSED, None
    if counts.errored:
        return TestStatus.ERROR, None
    if counts.failed:
        return TestStatus.FAILED, None
    return TestStatus.ERROR, None


def _empty_counts() -> TestCounts:
    return TestCounts(collected=0, passed=0, failed=0, errored=0, skipped=0, deselected=0)


def _logical_record_prefix(verification_run_id: str, execution_id: str) -> str:
    owner_key = hashlib.sha256(verification_run_id.encode("utf-8")).hexdigest()
    execution_key = hashlib.sha256(execution_id.encode("utf-8")).hexdigest()
    return f"verification-runs/{owner_key}/executions/{execution_key}"


__all__ = [
    "CONTAINER_CLEANUP_UNVERIFIED_WARNING",
    "RecordedTestExecution",
    "TestExecutionContext",
    "derive_execution_environment_digest",
    "derive_execution_input_hash",
    "derive_test_definition_hash",
    "record_docker_test_execution",
]
