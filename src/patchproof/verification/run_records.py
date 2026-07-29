"""Canonical construction records for one running verification invocation.

The persisted :class:`~patchproof.sandbox.models.VerificationRun` remains
deserializable on its own, but normal construction derives hashes through this
module and execution revalidates the full bundle against actual runner inputs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Self

from pydantic import ValidationError, field_validator, model_validator

from patchproof.sandbox.docker import derive_writable_shm_bytes
from patchproof.sandbox.models import (
    GitObjectId,
    NetworkPolicy,
    NonEmptyString,
    PersistedModel,
    PositiveInteger,
    RandomSeed,
    SandboxIdentity,
    SchemaVersion,
    Sha256Digest,
    ToolVersion,
    VerificationRun,
    VerificationRunStatus,
)
from patchproof.serialization import canonical_model_digest
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.tasks.models import PatchCandidate, PatchFormat, TaskManifest
from patchproof.verification.pytest_junit import PytestJUnitLimits

_HARNESS_IDENTITY_VERSION = "original-test-harness-v1"
_VERIFICATION_INPUT_IDENTITY_VERSION = "verification-input-v1"
_MODULE_SCHEDULE = ("original-tests",)
_RISK_POLICY_VERSION = "evidence-only-v1"
_PYTEST_EVIDENCE_WARNING = (
    "pytest JUnit is writable and semantically influenced by repository-controlled code; "
    "it is structured, not independently authenticated evidence"
)
_TIMING_SCOPE_WARNING = (
    "recorded test timestamps measure the full Docker executor lifecycle, not the container "
    "process interval"
)
_REQUIRED_RUNNER_WARNINGS = frozenset({_PYTEST_EVIDENCE_WARNING, _TIMING_SCOPE_WARNING})

IdFactory = Callable[[str], str]
Clock = Callable[[], datetime]


class VerificationRunConstructionError(ValueError):
    """Raised when immutable inputs cannot form one consistent run identity."""


class OriginalTestJUnitConfiguration(PersistedModel):
    """Complete effective configuration for the supported pytest JUnit parser."""

    schema_version: SchemaVersion
    parser_name: Literal["patchproof-pytest-junit"]
    parser_version: Literal["1"]
    max_bytes: PositiveInteger
    max_elements: PositiveInteger
    max_testcases: PositiveInteger
    max_suites: PositiveInteger
    max_depth: PositiveInteger

    def to_limits(self) -> PytestJUnitLimits:
        """Create the runtime parser limits represented by this record."""

        return PytestJUnitLimits(
            max_bytes=self.max_bytes,
            max_elements=self.max_elements,
            max_testcases=self.max_testcases,
            max_suites=self.max_suites,
            max_depth=self.max_depth,
        )


class OriginalTestHarnessConfiguration(PersistedModel):
    """Caller-selectable execution settings accepted by ``OriginalTestRunner``.

    Policies hidden behind injected acquisition, materialisation, and export
    services are deliberately not asserted here. Their independent evidence must
    be bound by a later orchestration/store slice. The schema has no dedicated
    host-path or credential fields; trusted producers remain responsible for
    sanitising its bounded free-form labels and warnings. Fixed environment,
    command-instrumentation, and result-path semantics are represented
    transitively by the runner version and verifier source identity rather than
    repeated as individually selectable fields.
    """

    schema_version: SchemaVersion
    identity_version: Literal["original-test-harness-v1"]
    canonicalization_version: Literal["canonical-json-v1"]
    runner_version: Literal["original-tests-v1"]
    sandbox: SandboxIdentity
    writable_tmpfs_bytes: PositiveInteger
    writable_shm_bytes: PositiveInteger
    run_as_uid: PositiveInteger
    run_as_gid: PositiveInteger
    max_patch_bytes: PositiveInteger
    junit: OriginalTestJUnitConfiguration

    @field_validator("sandbox")
    @classmethod
    def revalidate_sandbox(cls, value: SandboxIdentity) -> SandboxIdentity:
        return SandboxIdentity.model_validate(value.model_dump(mode="python", warnings=False))

    @field_validator("junit")
    @classmethod
    def revalidate_junit(
        cls, value: OriginalTestJUnitConfiguration
    ) -> OriginalTestJUnitConfiguration:
        return OriginalTestJUnitConfiguration.model_validate(
            value.model_dump(mode="python", warnings=False)
        )

    @model_validator(mode="after")
    def validate_phase_one_execution_policy(self) -> Self:
        if self.sandbox.limits.network_policy is not NetworkPolicy.NONE:
            raise ValueError("original-test configuration requires network policy 'none'")
        if self.sandbox.limits.swap_bytes != 0:
            raise ValueError("original-test configuration requires zero additional swap")
        if self.writable_tmpfs_bytes > self.sandbox.limits.memory_bytes:
            raise ValueError("writable tmpfs bytes cannot exceed the sandbox memory limit")
        if self.writable_shm_bytes != derive_writable_shm_bytes(self.writable_tmpfs_bytes):
            raise ValueError("writable shared-memory bytes do not match the Docker allocation")
        warnings = self.sandbox.capability_warnings
        if warnings != tuple(sorted(set(warnings))):
            raise ValueError("sandbox capability warnings must be sorted and unique")
        if not _REQUIRED_RUNNER_WARNINGS.issubset(warnings):
            raise ValueError("sandbox capability warnings omit required runner limitations")
        _validate_persisted_text(self.sandbox.policy_name, label="sandbox policy name")
        _validate_persisted_text(self.sandbox.policy_version, label="sandbox policy version")
        for warning in warnings:
            _validate_persisted_text(warning, label="sandbox capability warning", max_length=500)
        return self


class VerifierSourceIdentity(PersistedModel):
    """Caller-asserted clean verifier source revision used to construct a run."""

    schema_version: SchemaVersion
    provenance: Literal["caller_asserted"]
    revision: GitObjectId
    dirty: Literal[False]


class VerificationInputIdentity(PersistedModel):
    """Canonical hash preimage for one immutable verification input."""

    schema_version: SchemaVersion
    identity_version: Literal["verification-input-v1"]
    canonicalization_version: Literal["canonical-json-v1"]
    task_id: NonEmptyString
    task_revision: PositiveInteger
    task_manifest_hash: Sha256Digest
    candidate_id: NonEmptyString
    base_commit: GitObjectId
    patch_hash: Sha256Digest
    patch_format: PatchFormat
    verifier_source: VerifierSourceIdentity
    harness_configuration_hash: Sha256Digest
    module_schedule: tuple[NonEmptyString, ...]
    risk_policy_version: NonEmptyString
    environment_image_digest: Sha256Digest
    sandbox_policy_version: NonEmptyString
    tool_versions_provenance: Literal["caller_asserted"]
    tool_versions: tuple[ToolVersion, ...]
    random_seeds: tuple[RandomSeed, ...]
    source_agent_run_id: NonEmptyString | None

    @field_validator("module_schedule")
    @classmethod
    def validate_module_schedule(
        cls, value: tuple[NonEmptyString, ...]
    ) -> tuple[NonEmptyString, ...]:
        if value != _MODULE_SCHEDULE:
            raise ValueError("Phase 1 verification input requires only the original-tests module")
        return value

    @field_validator("tool_versions")
    @classmethod
    def validate_tool_versions(cls, value: tuple[ToolVersion, ...]) -> tuple[ToolVersion, ...]:
        canonical = tuple(
            ToolVersion.model_validate(tool.model_dump(mode="python", warnings=False))
            for tool in value
        )
        names = tuple(tool.name for tool in canonical)
        if not value:
            raise ValueError("tool versions must contain at least one tool")
        if names != tuple(sorted(names)) or len(names) != len(set(names)):
            raise ValueError("tool versions must be sorted by unique name")
        for tool in canonical:
            _validate_persisted_text(tool.name, label="tool name", max_length=128)
            _validate_persisted_text(tool.version, label="tool version", max_length=256)
        return canonical

    @field_validator("verifier_source")
    @classmethod
    def revalidate_verifier_source(cls, value: VerifierSourceIdentity) -> VerifierSourceIdentity:
        return VerifierSourceIdentity.model_validate(
            value.model_dump(mode="python", warnings=False)
        )

    @field_validator("random_seeds")
    @classmethod
    def validate_random_seeds(cls, value: tuple[RandomSeed, ...]) -> tuple[RandomSeed, ...]:
        names = tuple(seed.name for seed in value)
        if names != tuple(sorted(names)) or len(names) != len(set(names)):
            raise ValueError("random seeds must be sorted by unique name")
        if value:
            raise ValueError("deterministic Phase 1 verification must not declare random seeds")
        return value

    @model_validator(mode="after")
    def validate_fixed_policy(self) -> Self:
        if self.risk_policy_version != _RISK_POLICY_VERSION:
            raise ValueError("Phase 1 verification uses the evidence-only policy")
        return self


@dataclass(frozen=True, slots=True)
class VerificationRunCreation:
    """Factory output retaining both canonical hash preimages and the run record."""

    harness_configuration: OriginalTestHarnessConfiguration
    verification_input: VerificationInputIdentity
    verification_run: VerificationRun

    def __post_init__(self) -> None:
        configuration = _revalidate_model(
            self.harness_configuration,
            OriginalTestHarnessConfiguration,
            label="harness configuration",
        )
        verification_input = _revalidate_model(
            self.verification_input,
            VerificationInputIdentity,
            label="verification input",
        )
        run = _revalidate_model(
            self.verification_run,
            VerificationRun,
            label="verification run",
        )
        if (
            configuration != self.harness_configuration
            or verification_input != self.verification_input
            or run != self.verification_run
        ):
            raise VerificationRunConstructionError("construction records are not canonical")
        configuration_hash = canonical_model_digest(configuration)
        input_hash = canonical_model_digest(verification_input)
        expected = (
            (
                configuration_hash,
                verification_input.harness_configuration_hash,
                "verification input configuration hash",
            ),
            (
                configuration_hash,
                run.harness_configuration_hash,
                "verification run configuration hash",
            ),
            (input_hash, run.verification_input_hash, "verification input hash"),
            (verification_input.task_id, run.task_id, "task ID"),
            (verification_input.task_manifest_hash, run.task_manifest_hash, "task hash"),
            (verification_input.candidate_id, run.candidate_id, "candidate ID"),
            (verification_input.base_commit, run.base_commit, "base commit"),
            (verification_input.patch_hash, run.patch_hash, "patch hash"),
            (
                verification_input.verifier_source.revision,
                run.verifier_source_revision,
                "verifier source revision",
            ),
            (
                verification_input.verifier_source.dirty,
                run.verifier_source_dirty,
                "verifier source dirty state",
            ),
            (verification_input.module_schedule, run.module_schedule, "module schedule"),
            (
                verification_input.risk_policy_version,
                run.risk_policy_version,
                "risk policy version",
            ),
            (
                verification_input.environment_image_digest,
                run.environment_image_digest,
                "environment image digest",
            ),
            (
                verification_input.sandbox_policy_version,
                run.sandbox_policy_version,
                "sandbox policy version",
            ),
            (verification_input.tool_versions, run.tool_versions, "tool versions"),
            (verification_input.random_seeds, run.random_seeds, "random seeds"),
            (
                verification_input.source_agent_run_id,
                run.source_agent_run_id,
                "source agent run ID",
            ),
            (configuration.sandbox.capability_warnings, run.capability_warnings, "warnings"),
            (run.created_at, run.started_at, "initial timestamp"),
        )
        mismatch = next((label for left, right, label in expected if left != right), None)
        if mismatch is not None:
            raise VerificationRunConstructionError(f"{mismatch} is inconsistent")
        if run.status is not VerificationRunStatus.RUNNING:
            raise VerificationRunConstructionError("factory output must contain a running run")
        if run.harness_configuration_identity_version != _HARNESS_IDENTITY_VERSION:
            raise VerificationRunConstructionError(
                "verification run harness identity version is inconsistent"
            )
        if run.verification_input_identity_version != _VERIFICATION_INPUT_IDENTITY_VERSION:
            raise VerificationRunConstructionError(
                "verification run input identity version is inconsistent"
            )


def create_original_test_harness_configuration(
    *,
    sandbox: SandboxIdentity,
    writable_tmpfs_bytes: int,
    run_as_uid: int,
    run_as_gid: int,
    max_patch_bytes: int,
    junit_limits: PytestJUnitLimits,
) -> OriginalTestHarnessConfiguration:
    """Capture the runner's canonical caller-selectable execution settings."""

    sandbox = SandboxIdentity.model_validate(sandbox.model_dump(mode="python", warnings=False))
    sandbox = sandbox.model_copy(
        update={
            "capability_warnings": tuple(
                sorted(
                    {
                        *sandbox.capability_warnings,
                        _PYTEST_EVIDENCE_WARNING,
                        _TIMING_SCOPE_WARNING,
                    }
                )
            )
        }
    )
    return OriginalTestHarnessConfiguration(
        schema_version="1",
        identity_version="original-test-harness-v1",
        canonicalization_version="canonical-json-v1",
        runner_version="original-tests-v1",
        sandbox=sandbox,
        writable_tmpfs_bytes=writable_tmpfs_bytes,
        writable_shm_bytes=derive_writable_shm_bytes(writable_tmpfs_bytes),
        run_as_uid=run_as_uid,
        run_as_gid=run_as_gid,
        max_patch_bytes=max_patch_bytes,
        junit=OriginalTestJUnitConfiguration(
            schema_version="1",
            parser_name="patchproof-pytest-junit",
            parser_version="1",
            max_bytes=junit_limits.max_bytes,
            max_elements=junit_limits.max_elements,
            max_testcases=junit_limits.max_testcases,
            max_suites=junit_limits.max_suites,
            max_depth=junit_limits.max_depth,
        ),
    )


def create_running_verification_run(
    *,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
    harness_configuration: OriginalTestHarnessConfiguration,
    verifier_source: VerifierSourceIdentity,
    tool_versions: tuple[ToolVersion, ...],
    clock: Clock,
    id_factory: IdFactory,
    experiment_run_id: str | None = None,
) -> VerificationRunCreation:
    """Derive both content hashes and create one invocation-specific running record."""

    _validate_task_candidate_binding(task=task, candidate=candidate)
    harness_configuration = _revalidate_model(
        harness_configuration,
        OriginalTestHarnessConfiguration,
        label="harness configuration",
    )
    verifier_source = _revalidate_model(
        verifier_source,
        VerifierSourceIdentity,
        label="verifier source identity",
    )
    configuration_hash = canonical_model_digest(harness_configuration)
    verification_input = _build_verification_input(
        task=task,
        candidate=candidate,
        harness_configuration=harness_configuration,
        verifier_source=verifier_source,
        tool_versions=tool_versions,
    )
    image_digest = verification_input.environment_image_digest
    started_at = clock()
    run_id = id_factory("verification-run")
    verification_run = VerificationRun(
        schema_version="1",
        created_at=started_at,
        verification_run_id=run_id,
        verification_input_identity_version="verification-input-v1",
        verification_input_hash=canonical_model_digest(verification_input),
        task_id=task.manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        candidate_id=candidate.candidate_id,
        base_commit=candidate.base_commit,
        patch_hash=candidate.patch_hash,
        verifier_source_revision=verifier_source.revision,
        verifier_source_dirty=verifier_source.dirty,
        harness_configuration_identity_version="original-test-harness-v1",
        harness_configuration_hash=configuration_hash,
        module_schedule=_MODULE_SCHEDULE,
        risk_policy_version=_RISK_POLICY_VERSION,
        environment_image_digest=image_digest,
        sandbox_policy_version=harness_configuration.sandbox.policy_version,
        tool_versions=verification_input.tool_versions,
        random_seeds=(),
        started_at=started_at,
        status=VerificationRunStatus.RUNNING,
        source_agent_run_id=candidate.agent_run_id,
        experiment_run_id=experiment_run_id,
        capability_warnings=harness_configuration.sandbox.capability_warnings,
    )
    return VerificationRunCreation(
        harness_configuration=harness_configuration,
        verification_input=verification_input,
        verification_run=verification_run,
    )


def validate_verification_run_creation(
    *,
    creation: VerificationRunCreation,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
    harness_configuration: OriginalTestHarnessConfiguration,
) -> VerificationRunCreation:
    """Strictly rebind a construction bundle to the actual runner inputs."""

    if not isinstance(creation, VerificationRunCreation):
        raise VerificationRunConstructionError(
            "original tests require a verification construction bundle"
        )
    _validate_task_candidate_binding(task=task, candidate=candidate)
    configuration = _revalidate_model(
        harness_configuration,
        OriginalTestHarnessConfiguration,
        label="harness configuration",
    )
    creation_configuration = _revalidate_model(
        creation.harness_configuration,
        OriginalTestHarnessConfiguration,
        label="creation harness configuration",
    )
    if creation_configuration != configuration:
        raise VerificationRunConstructionError(
            "verification run harness configuration does not match the runner"
        )
    verification_input = _revalidate_model(
        creation.verification_input,
        VerificationInputIdentity,
        label="verification input",
    )
    verification_run = _revalidate_model(
        creation.verification_run,
        VerificationRun,
        label="verification run",
    )
    expected_input = _build_verification_input(
        task=task,
        candidate=candidate,
        harness_configuration=configuration,
        verifier_source=verification_input.verifier_source,
        tool_versions=verification_input.tool_versions,
    )
    if verification_input != expected_input:
        raise VerificationRunConstructionError(
            "verification input does not match the task, candidate, and runner"
        )
    return VerificationRunCreation(
        harness_configuration=configuration,
        verification_input=verification_input,
        verification_run=verification_run,
    )


def _build_verification_input(
    *,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
    harness_configuration: OriginalTestHarnessConfiguration,
    verifier_source: VerifierSourceIdentity,
    tool_versions: tuple[ToolVersion, ...],
) -> VerificationInputIdentity:
    canonical_tools = _canonical_tools(tool_versions)
    image_digest = task.manifest.repository.environment_image.rsplit("@", maxsplit=1)[1]
    return VerificationInputIdentity(
        schema_version="1",
        identity_version="verification-input-v1",
        canonicalization_version="canonical-json-v1",
        task_id=task.manifest.task_id,
        task_revision=task.manifest.revision,
        task_manifest_hash=task.manifest_hash,
        candidate_id=candidate.candidate_id,
        base_commit=candidate.base_commit,
        patch_hash=candidate.patch_hash,
        patch_format=candidate.patch_format,
        verifier_source=verifier_source,
        harness_configuration_hash=canonical_model_digest(harness_configuration),
        module_schedule=_MODULE_SCHEDULE,
        risk_policy_version=_RISK_POLICY_VERSION,
        environment_image_digest=image_digest,
        sandbox_policy_version=harness_configuration.sandbox.policy_version,
        tool_versions_provenance="caller_asserted",
        tool_versions=canonical_tools,
        random_seeds=(),
        source_agent_run_id=candidate.agent_run_id,
    )


def _validate_task_candidate_binding(
    *,
    task: LoadedTaskManifest,
    candidate: PatchCandidate,
) -> None:
    try:
        TaskManifest.model_validate(task.manifest.model_dump(mode="python", warnings=False))
        PatchCandidate.model_validate(candidate.model_dump(mode="python", warnings=False))
    except ValidationError as error:
        raise VerificationRunConstructionError(
            "task or candidate failed strict revalidation"
        ) from error
    if canonical_model_digest(task.manifest) != task.manifest_hash:
        raise VerificationRunConstructionError("loaded task semantic hash is invalid")
    expected = (
        (candidate.task_id, task.manifest.task_id, "task ID"),
        (candidate.task_manifest_hash, task.manifest_hash, "task manifest hash"),
        (candidate.base_commit, task.manifest.repository.base_commit, "base commit"),
    )
    mismatch = next((label for left, right, label in expected if left != right), None)
    if mismatch is not None:
        raise VerificationRunConstructionError(
            f"candidate {mismatch} does not match the loaded task"
        )


def _canonical_tools(tool_versions: tuple[ToolVersion, ...]) -> tuple[ToolVersion, ...]:
    if not isinstance(tool_versions, tuple):
        raise VerificationRunConstructionError("tool versions must be supplied as a tuple")
    canonical = tuple(
        _revalidate_model(tool, ToolVersion, label="tool version") for tool in tool_versions
    )
    names = tuple(tool.name for tool in canonical)
    if not tool_versions:
        raise VerificationRunConstructionError("tool versions must contain at least one tool")
    if len(names) != len(set(names)):
        raise VerificationRunConstructionError("tool versions must have unique names")
    return tuple(sorted(canonical, key=lambda tool: tool.name))


def _revalidate_model[ModelT: PersistedModel](
    model: ModelT,
    model_type: type[ModelT],
    *,
    label: str,
) -> ModelT:
    try:
        return model_type.model_validate(model.model_dump(mode="python", warnings=False))
    except (AttributeError, ValidationError) as error:
        raise VerificationRunConstructionError(f"{label} failed strict revalidation") from error


def _validate_persisted_text(value: str, *, label: str, max_length: int = 128) -> None:
    if len(value) > max_length or any(
        ord(character) < 32 or ord(character) == 127 for character in value
    ):
        raise ValueError(f"{label} must be bounded text without control characters")


__all__ = [
    "OriginalTestHarnessConfiguration",
    "OriginalTestJUnitConfiguration",
    "VerificationInputIdentity",
    "VerificationRunConstructionError",
    "VerificationRunCreation",
    "VerifierSourceIdentity",
    "create_original_test_harness_configuration",
    "create_running_verification_run",
    "validate_verification_run_creation",
]
