"""Persisted contracts for verification, sandbox execution, and test results."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from patchproof.artifacts.models import ArtifactReference

_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


def _validate_non_empty(value: str) -> str:
    if not value.strip():
        raise ValueError("value must not be blank")
    if value != value.strip():
        raise ValueError("value must not have leading or trailing whitespace")
    return value


def _validate_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be timezone-aware UTC")
    return value


def _validate_logical_path(value: str) -> str:
    path = PurePosixPath(value)
    if not value or value.startswith("/") or "\\" in value:
        raise ValueError("logical path must be a non-empty relative POSIX path")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("logical path must not contain control characters")
    if _WINDOWS_DRIVE_PATTERN.match(value) is not None:
        raise ValueError("logical path must not contain a Windows drive prefix")
    if ".." in path.parts:
        raise ValueError("logical path must not contain parent traversal")
    if any(part in {"", "."} for part in path.parts) and value != ".":
        raise ValueError("logical path must be canonical")
    if str(path) != value:
        raise ValueError("logical path must be canonical")
    return value


def _validate_environment_key(value: str) -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) is None:
        raise ValueError("environment key must be a portable variable name")
    return value


NonEmptyString = Annotated[str, AfterValidator(_validate_non_empty)]
UtcDateTime = Annotated[datetime, AfterValidator(_validate_utc)]
Sha256Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
GitObjectId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
LogicalPath = Annotated[str, AfterValidator(_validate_logical_path)]
EnvironmentKey = Annotated[str, AfterValidator(_validate_environment_key)]
NonNegativeMilliseconds = Annotated[int, Field(ge=0)]
PositiveInteger = Annotated[int, Field(gt=0)]
NonNegativeInteger = Annotated[int, Field(ge=0)]
SchemaVersion = Literal["1"]


class PersistedModel(BaseModel):
    """Strict, immutable base for records that cross persistence boundaries."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class VerificationRunStatus(StrEnum):
    """Lifecycle states for a PatchProof verification invocation."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ABSTAINED = "abstained"


class ExecutionPurpose(StrEnum):
    """Supported high-level reasons for starting a sandboxed command."""

    BASELINE_TEST = "baseline_test"
    CANDIDATE_TEST = "candidate_test"
    TARGETED_TEST = "targeted_test"
    STRENGTHENED_TEST = "strengthened_test"
    HIDDEN_TEST = "hidden_test"
    REGRESSION_TEST = "regression_test"
    GENERATED_TEST_VALIDATION = "generated_test_validation"
    MUTATION_TEST = "mutation_test"
    STATIC_CHECK = "static_check"


class ExecutionTerminalState(StrEnum):
    """Terminal classifications required by the sandbox threat model."""

    EXITED = "exited"
    TIMED_OUT = "timed_out"
    OOM_KILLED = "oom_killed"
    RESOURCE_LIMITED = "resource_limited"
    CANCELLED = "cancelled"
    SANDBOX_ERROR = "sandbox_error"
    NOT_STARTED = "not_started"


class NetworkPolicy(StrEnum):
    """Runtime network policies supported by the MVP."""

    NONE = "none"
    LOCAL_FIXTURE = "local_fixture"


class ResourceLimit(StrEnum):
    """Hard resource whose ceiling terminated an execution."""

    CPU = "cpu"
    MEMORY = "memory"
    PROCESS_COUNT = "process_count"
    OPEN_FILES = "open_files"
    WRITABLE_STORAGE = "writable_storage"
    STDOUT = "stdout"
    STDERR = "stderr"


class ResultOrigin(StrEnum):
    """How a persisted result entered PatchProof."""

    OBSERVED = "observed"
    IMPORTED = "imported"


class TestSuiteRole(StrEnum):
    """The verification role played by a test suite."""

    ORIGINAL = "original"
    TARGETED = "targeted"
    STRENGTHENED = "strengthened"
    HIDDEN = "hidden"
    REGRESSION = "regression"
    GENERATED_TEST_VALIDATION = "generated_test_validation"


class TestFramework(StrEnum):
    """Test frameworks supported by the first vertical slice."""

    PYTEST = "pytest"


class ParseCompleteness(StrEnum):
    """Completeness of semantic parsing relative to raw test output."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    NOT_PARSED = "not_parsed"


class TestStatus(StrEnum):
    """Test-semantic status, kept separate from process terminal state."""

    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    TIMED_OUT = "timed_out"
    ENVIRONMENT_ERROR = "environment_error"
    CANCELLED = "cancelled"
    NOT_RUN = "not_run"
    INCONCLUSIVE = "inconclusive"


class EnvironmentFailureCategory(StrEnum):
    """Non-patch failure classifications for test execution."""

    TIMEOUT = "timeout"
    OOM = "oom"
    RESOURCE_LIMIT = "resource_limit"
    SANDBOX = "sandbox"
    CANCELLED = "cancelled"
    ENVIRONMENT_INCOMPATIBLE = "environment_incompatible"
    SETUP = "setup"


class ToolVersion(PersistedModel):
    """Identity of a tool whose behaviour contributes to a run."""

    name: NonEmptyString
    version: NonEmptyString


class RandomSeed(PersistedModel):
    """Named random seed for a model-dependent module."""

    name: NonEmptyString
    value: NonNegativeInteger


class VerificationRun(PersistedModel):
    """Lifecycle parent for one verification of one immutable candidate patch."""

    schema_version: SchemaVersion
    created_at: UtcDateTime
    verification_run_id: NonEmptyString
    verification_input_hash: Sha256Digest
    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    candidate_id: NonEmptyString
    base_commit: GitObjectId
    patch_hash: Sha256Digest
    verifier_source_revision: GitObjectId
    verifier_source_dirty: bool
    harness_configuration_hash: Sha256Digest
    module_schedule: tuple[NonEmptyString, ...]
    risk_policy_version: NonEmptyString
    environment_image_digest: Sha256Digest
    sandbox_policy_version: NonEmptyString
    tool_versions: tuple[ToolVersion, ...]
    random_seeds: tuple[RandomSeed, ...] = ()
    started_at: UtcDateTime
    ended_at: UtcDateTime | None = None
    execution_duration_ms: NonNegativeMilliseconds | None = None
    status: VerificationRunStatus
    stopping_reason: NonEmptyString | None = None
    failure_reason: NonEmptyString | None = None
    execution_ids: tuple[NonEmptyString, ...] = ()
    test_result_ids: tuple[NonEmptyString, ...] = ()
    finding_ids: tuple[NonEmptyString, ...] = ()
    risk_assessment_ids: tuple[NonEmptyString, ...] = ()
    report_ids: tuple[NonEmptyString, ...] = ()
    artifact_manifest_ids: tuple[NonEmptyString, ...] = ()
    source_agent_run_id: NonEmptyString | None = None
    experiment_run_id: NonEmptyString | None = None
    final_risk_assessment_id: NonEmptyString | None = None
    final_report_id: NonEmptyString | None = None
    capability_warnings: tuple[NonEmptyString, ...] = ()

    @model_validator(mode="after")
    def validate_lifecycle(self) -> Self:
        """Require timing and reasons that agree with the lifecycle status."""

        terminal = self.status is not VerificationRunStatus.RUNNING
        if terminal and (self.ended_at is None or self.execution_duration_ms is None):
            raise ValueError("terminal verification runs require end time and duration")
        if not terminal and (self.ended_at is not None or self.execution_duration_ms is not None):
            raise ValueError("running verification runs must not have terminal timing")
        if self.ended_at is not None and self.ended_at < self.started_at:
            raise ValueError("verification run end time must not precede start time")
        if self.status is VerificationRunStatus.FAILED and self.failure_reason is None:
            raise ValueError("failed verification runs require a failure reason")
        if self.status is not VerificationRunStatus.FAILED and self.failure_reason is not None:
            raise ValueError("failure reason is only valid for failed verification runs")
        if (
            self.status in {VerificationRunStatus.CANCELLED, VerificationRunStatus.ABSTAINED}
            and self.stopping_reason is None
        ):
            raise ValueError("cancelled or abstained runs require a stopping reason")
        if self.status is VerificationRunStatus.RUNNING and self.stopping_reason is not None:
            raise ValueError("running verification runs must not have a stopping reason")
        if terminal and not self.artifact_manifest_ids:
            raise ValueError("terminal verification runs require an artefact manifest reference")

        named_groups = (
            ("module schedule", self.module_schedule),
            ("execution references", self.execution_ids),
            ("test-result references", self.test_result_ids),
            ("finding references", self.finding_ids),
            ("risk-assessment references", self.risk_assessment_ids),
            ("report references", self.report_ids),
            ("artefact-manifest references", self.artifact_manifest_ids),
        )
        if not self.module_schedule:
            raise ValueError("module schedule must contain at least one module")
        for label, values in named_groups:
            if len(values) != len(set(values)):
                raise ValueError(f"{label} must not contain duplicates")
        if not self.tool_versions:
            raise ValueError("tool versions must contain at least one tool")
        if len({tool.name for tool in self.tool_versions}) != len(self.tool_versions):
            raise ValueError("tool versions must have unique names")
        if len({seed.name for seed in self.random_seeds}) != len(self.random_seeds):
            raise ValueError("random seeds must have unique names")
        if (
            self.final_risk_assessment_id is not None
            and self.final_risk_assessment_id not in self.risk_assessment_ids
        ):
            raise ValueError("final risk assessment must be present in child references")
        if self.final_report_id is not None and self.final_report_id not in self.report_ids:
            raise ValueError("final report must be present in child references")
        return self


class VerificationRunOwner(PersistedModel):
    """Execution owned by a PatchProof verification run."""

    owner_type: Literal["verification_run"]
    verification_run_id: NonEmptyString


class AgentRunOwner(PersistedModel):
    """Execution owned by a patch-producing agent run."""

    owner_type: Literal["agent_run"]
    agent_run_id: NonEmptyString


type ExecutionOwner = Annotated[
    VerificationRunOwner | AgentRunOwner,
    Field(discriminator="owner_type"),
]


class RepositoryState(PersistedModel):
    """Immutable and dirty-state identities for the logical execution workspace."""

    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    base_commit: GitObjectId
    workspace_digest: Sha256Digest
    patch_hash: Sha256Digest | None = None
    dirty_state_digest: Sha256Digest


class EnvironmentImage(PersistedModel):
    """Trusted prebuilt image selected for sandbox execution."""

    reference: NonEmptyString
    digest: Sha256Digest

    @model_validator(mode="after")
    def validate_reference_digest(self) -> Self:
        if any(character.isspace() or ord(character) < 32 for character in self.reference):
            raise ValueError("environment image reference must not contain whitespace")
        image_name, separator, _digest = self.reference.rpartition("@")
        if "://" in self.reference or not separator or not image_name or "@" in image_name:
            raise ValueError("environment image must be one OCI reference with one digest")
        if not self.reference.endswith(f"@{self.digest}"):
            raise ValueError("environment image reference must end with its immutable digest")
        return self


class SandboxLimits(PersistedModel):
    """Declared hard limits for one isolated command."""

    cpu_millicores: PositiveInteger
    memory_bytes: PositiveInteger
    swap_bytes: NonNegativeInteger
    process_limit: PositiveInteger
    open_file_limit: PositiveInteger
    writable_storage_bytes: PositiveInteger
    stdout_max_bytes: PositiveInteger
    stderr_max_bytes: PositiveInteger
    timeout_ms: PositiveInteger
    network_policy: NetworkPolicy


class SandboxIdentity(PersistedModel):
    """Versioned sandbox policy and the exact limits applied to an execution."""

    policy_name: NonEmptyString
    policy_version: NonEmptyString
    limits: SandboxLimits
    capability_warnings: tuple[NonEmptyString, ...] = ()


class ExecutionResult(PersistedModel):
    """Raw result of one sandboxed process invocation."""

    schema_version: SchemaVersion
    created_at: UtcDateTime
    execution_id: NonEmptyString
    execution_input_hash: Sha256Digest
    purpose: ExecutionPurpose
    owner: ExecutionOwner
    command: tuple[str, ...]
    logical_cwd: LogicalPath
    environment_keys: tuple[EnvironmentKey, ...]
    environment_digest: Sha256Digest
    repository_state: RepositoryState
    environment_image: EnvironmentImage
    sandbox: SandboxIdentity
    terminal_state: ExecutionTerminalState
    started_at: UtcDateTime | None = None
    ended_at: UtcDateTime | None = None
    execution_duration_ms: NonNegativeMilliseconds | None = None
    exit_code: NonNegativeInteger | None = None
    signal: PositiveInteger | None = None
    termination_reason: NonEmptyString | None = None
    resource_limit: ResourceLimit | None = None
    stdout: ArtifactReference
    stderr: ArtifactReference
    stdout_truncated: bool
    stderr_truncated: bool
    executor_name: NonEmptyString
    executor_version: NonEmptyString
    result_origin: ResultOrigin
    retry_parent_id: NonEmptyString | None = None
    parsing_warnings: tuple[NonEmptyString, ...] = ()

    @model_validator(mode="after")
    def validate_execution_semantics(self) -> Self:
        """Keep process timing, exit semantics, and terminal classification coherent."""

        if not self.command or not self.command[0]:
            raise ValueError("command must contain a non-empty executable argument")
        if any("\0" in argument for argument in self.command):
            raise ValueError("command arguments must not contain NUL bytes")
        if len(self.environment_keys) != len(set(self.environment_keys)):
            raise ValueError("environment keys must not contain duplicates")
        if self.purpose is ExecutionPurpose.BASELINE_TEST and self.repository_state.patch_hash:
            raise ValueError("baseline test execution must use an unpatched repository state")
        if self.purpose is ExecutionPurpose.CANDIDATE_TEST and not self.repository_state.patch_hash:
            raise ValueError("candidate test execution requires a candidate patch hash")

        if self.terminal_state is ExecutionTerminalState.NOT_STARTED:
            process_fields = (
                self.started_at,
                self.ended_at,
                self.execution_duration_ms,
                self.exit_code,
                self.signal,
                self.resource_limit,
            )
            if any(value is not None for value in process_fields):
                raise ValueError("not-started executions must not contain process results")
            if self.termination_reason is None:
                raise ValueError("not-started executions require a reason")
            return self

        if self.started_at is None or self.ended_at is None:
            raise ValueError("started executions require start and end timestamps")
        if self.execution_duration_ms is None:
            raise ValueError("started executions require a duration")
        if self.ended_at < self.started_at:
            raise ValueError("execution end time must not precede start time")

        if self.terminal_state is ExecutionTerminalState.EXITED:
            if self.exit_code is None:
                raise ValueError("exited executions require an exit code")
            if self.resource_limit is not None:
                raise ValueError("normally exited executions must not identify a resource limit")
        elif self.termination_reason is None:
            raise ValueError("abnormal execution terminal states require a reason")

        if self.terminal_state is ExecutionTerminalState.TIMED_OUT:
            if self.resource_limit is not None:
                raise ValueError("timeouts are distinct from hard resource-limit terminations")
        elif self.terminal_state is ExecutionTerminalState.OOM_KILLED:
            if self.resource_limit is not ResourceLimit.MEMORY:
                raise ValueError("OOM-killed executions require memory-limit evidence")
        elif self.terminal_state is ExecutionTerminalState.RESOURCE_LIMITED:
            if self.resource_limit is None:
                raise ValueError("resource-limited executions require the triggered limit")
        elif (
            self.resource_limit is not None
            and self.terminal_state is not ExecutionTerminalState.EXITED
        ):
            raise ValueError("resource-limit evidence does not match the terminal state")
        return self


class BaseWorkspace(PersistedModel):
    """Identity of an unpatched base workspace used for testing."""

    workspace_type: Literal["base"]
    base_commit: GitObjectId
    workspace_digest: Sha256Digest


class CandidateWorkspace(PersistedModel):
    """Identity of a candidate-patched workspace used for testing."""

    workspace_type: Literal["candidate"]
    candidate_id: NonEmptyString
    base_commit: GitObjectId
    patch_hash: Sha256Digest
    workspace_digest: Sha256Digest


type TestWorkspace = Annotated[
    BaseWorkspace | CandidateWorkspace,
    Field(discriminator="workspace_type"),
]


class TestCounts(PersistedModel):
    """Parsed aggregate counts from one test invocation."""

    collected: NonNegativeInteger
    passed: NonNegativeInteger
    failed: NonNegativeInteger
    errored: NonNegativeInteger
    skipped: NonNegativeInteger
    deselected: NonNegativeInteger

    @model_validator(mode="after")
    def validate_selected_count(self) -> Self:
        # Collection errors can make ``errored`` exceed collected, so they are intentionally
        # excluded from this selected-item invariant.
        selected_outcomes = self.passed + self.failed + self.skipped + self.deselected
        if selected_outcomes > self.collected:
            raise ValueError("selected test outcomes and deselections exceed collected count")
        return self


class TestResult(PersistedModel):
    """Test-semantic interpretation linked to immutable raw execution evidence."""

    schema_version: SchemaVersion
    created_at: UtcDateTime
    test_result_id: NonEmptyString
    test_definition_hash: Sha256Digest
    execution_id: NonEmptyString
    owner: ExecutionOwner
    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    workspace: TestWorkspace
    suite_role: TestSuiteRole
    test_command: tuple[str, ...]
    framework: TestFramework
    parser_name: NonEmptyString
    parser_version: NonEmptyString
    parse_completeness: ParseCompleteness
    counts: TestCounts
    status: TestStatus
    execution_terminal_state: ExecutionTerminalState
    exit_code: NonNegativeInteger | None = None
    started_at: UtcDateTime | None = None
    ended_at: UtcDateTime | None = None
    execution_duration_ms: NonNegativeMilliseconds | None = None
    raw_stdout: ArtifactReference
    raw_stderr: ArtifactReference
    result_origin: ResultOrigin
    environment_failure: EnvironmentFailureCategory | None = None
    restricted_hidden_result: ArtifactReference | None = None
    parsing_warnings: tuple[NonEmptyString, ...] = ()

    @model_validator(mode="after")
    def validate_test_semantics(self) -> Self:
        """Validate parser, count, process, and environment classifications together."""

        if not self.test_command or not self.test_command[0]:
            raise ValueError("test command must contain a non-empty executable argument")
        if any("\0" in argument for argument in self.test_command):
            raise ValueError("test command arguments must not contain NUL bytes")

        if self.parse_completeness is ParseCompleteness.NOT_PARSED and any(
            count != 0
            for count in (
                self.counts.collected,
                self.counts.passed,
                self.counts.failed,
                self.counts.errored,
                self.counts.skipped,
                self.counts.deselected,
            )
        ):
            raise ValueError("unparsed test results must not claim parsed counts")

        if self.execution_terminal_state is ExecutionTerminalState.NOT_STARTED:
            if self.status is not TestStatus.NOT_RUN:
                raise ValueError("not-started test executions must have not-run status")
            if any(
                value is not None
                for value in (
                    self.started_at,
                    self.ended_at,
                    self.execution_duration_ms,
                    self.exit_code,
                )
            ):
                raise ValueError("not-started test results must not contain process results")
            if self.parse_completeness is not ParseCompleteness.NOT_PARSED:
                raise ValueError("not-started test results cannot have parsed output")
            if self.environment_failure not in {None, EnvironmentFailureCategory.SETUP}:
                raise ValueError("not-started test results can only identify a setup failure")
        else:
            if self.started_at is None or self.ended_at is None:
                raise ValueError("started test executions require start and end timestamps")
            if self.execution_duration_ms is None:
                raise ValueError("started test executions require a duration")
            if self.ended_at < self.started_at:
                raise ValueError("test end time must not precede start time")

        expected_statuses = {
            ExecutionTerminalState.TIMED_OUT: TestStatus.TIMED_OUT,
            ExecutionTerminalState.OOM_KILLED: TestStatus.ENVIRONMENT_ERROR,
            ExecutionTerminalState.RESOURCE_LIMITED: TestStatus.ENVIRONMENT_ERROR,
            ExecutionTerminalState.SANDBOX_ERROR: TestStatus.ENVIRONMENT_ERROR,
            ExecutionTerminalState.CANCELLED: TestStatus.CANCELLED,
        }
        expected_failures = {
            ExecutionTerminalState.TIMED_OUT: EnvironmentFailureCategory.TIMEOUT,
            ExecutionTerminalState.OOM_KILLED: EnvironmentFailureCategory.OOM,
            ExecutionTerminalState.RESOURCE_LIMITED: EnvironmentFailureCategory.RESOURCE_LIMIT,
            ExecutionTerminalState.SANDBOX_ERROR: EnvironmentFailureCategory.SANDBOX,
            ExecutionTerminalState.CANCELLED: EnvironmentFailureCategory.CANCELLED,
        }
        if self.execution_terminal_state in expected_statuses:
            if self.status is not expected_statuses[self.execution_terminal_state]:
                raise ValueError("test status does not match the execution terminal state")
            if self.environment_failure is not expected_failures[self.execution_terminal_state]:
                raise ValueError("environment failure does not match the execution terminal state")

        if self.execution_terminal_state is ExecutionTerminalState.EXITED:
            if self.exit_code is None:
                raise ValueError("exited test executions require an exit code")
            disallowed = {
                EnvironmentFailureCategory.TIMEOUT,
                EnvironmentFailureCategory.OOM,
                EnvironmentFailureCategory.RESOURCE_LIMIT,
                EnvironmentFailureCategory.SANDBOX,
                EnvironmentFailureCategory.CANCELLED,
            }
            if self.environment_failure in disallowed:
                raise ValueError("environment failure contradicts an exited execution")
            normally_exited_statuses = {
                TestStatus.PASSED,
                TestStatus.FAILED,
                TestStatus.ERROR,
                TestStatus.ENVIRONMENT_ERROR,
                TestStatus.INCONCLUSIVE,
            }
            if self.status not in normally_exited_statuses:
                raise ValueError("test status is not valid for a normally exited execution")
            if self.status is TestStatus.ENVIRONMENT_ERROR:
                exited_environment_failures = {
                    EnvironmentFailureCategory.ENVIRONMENT_INCOMPATIBLE,
                    EnvironmentFailureCategory.SETUP,
                }
                if self.environment_failure not in exited_environment_failures:
                    raise ValueError("exited environment errors require environment evidence")
            elif self.environment_failure is not None:
                raise ValueError("environment failure must use environment-error test status")
        elif self.execution_terminal_state is not ExecutionTerminalState.NOT_STARTED:
            if self.status in {TestStatus.PASSED, TestStatus.FAILED, TestStatus.ERROR}:
                raise ValueError("test-semantic outcome requires a normally exited execution")

        if self.status is TestStatus.PASSED:
            if self.exit_code != 0 or self.parse_completeness is not ParseCompleteness.COMPLETE:
                raise ValueError("passing tests require exit code zero and complete parsing")
            if self.counts.failed or self.counts.errored:
                raise ValueError("passing tests cannot contain failed or errored counts")
        elif self.status is TestStatus.FAILED and self.counts.failed == 0:
            raise ValueError("failed test status requires at least one failed test")
        elif self.status is TestStatus.ERROR:
            if self.counts.errored == 0 and self.exit_code == 0:
                raise ValueError("test error status requires error evidence")

        if (
            self.suite_role is not TestSuiteRole.HIDDEN
            and self.restricted_hidden_result is not None
        ):
            raise ValueError("restricted hidden output is only valid for hidden suites")
        return self
