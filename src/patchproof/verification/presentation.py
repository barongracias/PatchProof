"""Read-only, summary-first projection of durable verification-run state.

The lifecycle store deliberately exposes only bounded root records.  This module
therefore reports what those records prove and leaves child test semantics,
risk-policy outcomes, and report locations unknown unless a future public typed
surface supplies them.  It never traverses private evidence graphs.
"""

from __future__ import annotations

from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from patchproof.sandbox.models import VerificationRunStatus
from patchproof.verification.failures import VerificationRunFailureKind
from patchproof.verification.run_store import EvidenceCoverage, StoredVerificationRun

StageName = Literal[
    "Inputs",
    "Prepare",
    "Baseline",
    "Candidate",
    "Verification",
    "Assessment",
    "Report",
]
StageStatus = Literal["waiting", "running", "complete", "attention", "stopped", "not_run"]
PolicyOutcome = Literal["accept", "flag", "abstain", "inconclusive"]

_STAGE_ORDER: Final[tuple[StageName, ...]] = (
    "Inputs",
    "Prepare",
    "Baseline",
    "Candidate",
    "Verification",
    "Assessment",
    "Report",
)
_PROJECTION_SCOPE = (
    "Durable lifecycle and root-index metadata only; child result semantics are not inspected."
)
_MAX_IDENTITY_BYTES = 255
_MAX_DETAIL_BYTES = 240
_MAX_ACTION_BYTES = 320


class _ProjectionModel(BaseModel):
    """Strict immutable base for machine-readable presentation records."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class RunStage(_ProjectionModel):
    """One human-facing navigation stage derived from lifecycle records."""

    name: StageName
    status: StageStatus
    detail: str

    @field_validator("detail")
    @classmethod
    def validate_detail(cls, value: str) -> str:
        return _validate_safe_text(value, label="stage detail", max_bytes=_MAX_DETAIL_BYTES)


class EvidenceSignalCounts(_ProjectionModel):
    """Summary counts, with ``None`` preserving unavailable signal semantics."""

    adverse: int | None = Field(default=None, ge=0)
    missing: int | None = Field(default=None, ge=0)
    conflicting: int | None = Field(default=None, ge=0)
    capability_limitations: int = Field(ge=0)


class RunRecordCounts(_ProjectionModel):
    """Child-reference counts exposed directly by the lifecycle parent."""

    executions: int = Field(ge=0)
    test_results: int = Field(ge=0)
    findings: int = Field(ge=0)
    risk_assessments: int = Field(ge=0)
    reports: int = Field(ge=0)


class RunOutcomeSummary(_ProjectionModel):
    """Bounded outcome section shared by text and JSON inspection surfaces."""

    policy_outcome: PolicyOutcome | None
    failure_kind: VerificationRunFailureKind | None
    original_test_evidence_coverage: EvidenceCoverage | None
    key_reasons: tuple[str, ...] = Field(max_length=3)
    signal_counts: EvidenceSignalCounts
    report_path: str | None
    next_action: str

    @field_validator("original_test_evidence_coverage", "report_path")
    @classmethod
    def validate_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_safe_text(value, label="outcome value", max_bytes=_MAX_DETAIL_BYTES)

    @field_validator("key_reasons")
    @classmethod
    def validate_reasons(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(
            _validate_safe_text(reason, label="key reason", max_bytes=_MAX_DETAIL_BYTES)
            for reason in value
        )

    @field_validator("next_action")
    @classmethod
    def validate_next_action(cls, value: str) -> str:
        return _validate_safe_text(value, label="next action", max_bytes=_MAX_ACTION_BYTES)


class RunSummaryProjection(_ProjectionModel):
    """Clean seven-stage view of one durable verification invocation."""

    projection_version: Literal["run-summary-v1"] = "run-summary-v1"
    run_id: str
    lifecycle_status: Literal["running", "completed", "failed", "cancelled", "abstained"]
    task_id: str
    candidate_id: str
    scope: str
    stages: tuple[RunStage, ...]
    record_counts: RunRecordCounts
    outcome: RunOutcomeSummary

    @field_validator("run_id", "task_id", "candidate_id")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        return _validate_safe_text(value, label="display identity", max_bytes=_MAX_IDENTITY_BYTES)

    @field_validator("scope")
    @classmethod
    def validate_scope(cls, value: str) -> str:
        return _validate_safe_text(value, label="projection scope", max_bytes=_MAX_DETAIL_BYTES)

    @model_validator(mode="after")
    def validate_stage_order(self) -> Self:
        if tuple(stage.name for stage in self.stages) != _STAGE_ORDER:
            raise ValueError("run summary must contain the seven presentation stages in order")
        return self


def project_run_summary(stored: StoredVerificationRun) -> RunSummaryProjection:
    """Project public durable run records without loading private child evidence."""

    if not isinstance(stored, StoredVerificationRun):
        raise TypeError("stored must be a StoredVerificationRun")

    run = stored.current_run
    manifest = stored.artifact_manifest
    coverage = None if manifest is None else manifest.evidence_coverage
    root_kind = (
        None if manifest is None or manifest.evidence_root is None else manifest.evidence_root.kind
    )
    complete_pair = (
        coverage == "complete_original_test_batch" and root_kind == "original_test_batch"
    )
    partial_attempt = root_kind == "original_test_attempt"
    acquisition_attempt = root_kind == "repository_acquisition_failure"

    stages = _derive_stages(
        status=run.status,
        failure_reason=run.failure_reason,
        complete_pair=complete_pair,
        partial_attempt=partial_attempt,
        acquisition_attempt=acquisition_attempt,
        indexed_execution_count=len(run.execution_ids),
    )
    policy_outcome: PolicyOutcome | None = None
    failure_kind = _failure_kind(run.failure_reason)
    report_path: str | None = None
    capability_limitation_count = len(run.capability_warnings)

    return RunSummaryProjection(
        run_id=_safe_text(run.verification_run_id, max_bytes=_MAX_IDENTITY_BYTES),
        lifecycle_status=run.status.value,
        task_id=_safe_text(run.task_id, max_bytes=_MAX_IDENTITY_BYTES),
        candidate_id=_safe_text(run.candidate_id, max_bytes=_MAX_IDENTITY_BYTES),
        scope=_PROJECTION_SCOPE,
        stages=stages,
        record_counts=RunRecordCounts(
            executions=len(run.execution_ids),
            test_results=len(run.test_result_ids),
            findings=len(run.finding_ids),
            risk_assessments=len(run.risk_assessment_ids),
            reports=len(run.report_ids),
        ),
        outcome=RunOutcomeSummary(
            policy_outcome=policy_outcome,
            failure_kind=failure_kind,
            original_test_evidence_coverage=coverage,
            key_reasons=_key_reasons(
                status=run.status,
                failure_kind=failure_kind,
                complete_pair=complete_pair,
                partial_attempt=partial_attempt,
                acquisition_attempt=acquisition_attempt,
                capability_limitation_count=capability_limitation_count,
            ),
            signal_counts=EvidenceSignalCounts(
                adverse=None,
                missing=None,
                conflicting=None,
                capability_limitations=capability_limitation_count,
            ),
            report_path=report_path,
            next_action=_next_action(
                status=run.status,
                failure_kind=failure_kind,
                complete_pair=complete_pair,
            ),
        ),
    )


def _derive_stages(
    *,
    status: VerificationRunStatus,
    failure_reason: str | None,
    complete_pair: bool,
    partial_attempt: bool,
    acquisition_attempt: bool,
    indexed_execution_count: int,
) -> tuple[RunStage, ...]:
    input_attention = failure_reason in {"input_binding_mismatch", "unsupported_command"}
    inputs = RunStage(
        name="Inputs",
        status="attention" if input_attention else "complete",
        detail=(
            "Durable inputs loaded; execution rejected their binding or command."
            if input_attention
            else "Durable task, candidate, and harness identities loaded."
        ),
    )

    if status is VerificationRunStatus.RUNNING:
        prepare = RunStage(
            name="Prepare",
            status="running",
            detail=("No terminal record exists; current process activity cannot be established."),
        )
        baseline = RunStage(
            name="Baseline",
            status="waiting",
            detail="Waiting for a durable paired original-test index.",
        )
        candidate = RunStage(
            name="Candidate",
            status="waiting",
            detail="Waiting for baseline and candidate original-test evidence.",
        )
    elif status is VerificationRunStatus.COMPLETED and complete_pair:
        prepare = RunStage(
            name="Prepare",
            status="complete",
            detail="Repository acquisition and workspace preparation are indexed.",
        )
        baseline = RunStage(
            name="Baseline",
            status="complete",
            detail="Baseline original tests finished; child results are not expanded here.",
        )
        candidate = RunStage(
            name="Candidate",
            status="complete",
            detail="Candidate original tests finished; child results are not expanded here.",
        )
    elif complete_pair:
        prepare = RunStage(
            name="Prepare",
            status="attention",
            detail="Preparation finished, but terminal cleanup needs attention.",
        )
        baseline = RunStage(
            name="Baseline",
            status="complete",
            detail="Baseline original tests finished; child results are not expanded here.",
        )
        candidate = RunStage(
            name="Candidate",
            status="complete",
            detail="Candidate original tests finished; child results are not expanded here.",
        )
    elif partial_attempt:
        prepare = RunStage(
            name="Prepare",
            status="complete",
            detail="Repository acquisition and workspace preparation are indexed.",
        )
        baseline = RunStage(
            name="Baseline",
            status="attention" if indexed_execution_count else "stopped",
            detail=(
                "Some original-test records exist; baseline completion is unproven."
                if indexed_execution_count
                else "The paired original-test attempt stopped before indexed execution."
            ),
        )
        candidate = RunStage(
            name="Candidate",
            status="stopped",
            detail="Candidate completion cannot be established from the public run summary.",
        )
    elif acquisition_attempt:
        prepare = RunStage(
            name="Prepare",
            status="attention",
            detail="A durable terminal repository-acquisition attempt is indexed.",
        )
        baseline = RunStage(
            name="Baseline",
            status="stopped",
            detail="Baseline execution did not receive a prepared workspace.",
        )
        candidate = RunStage(
            name="Candidate",
            status="stopped",
            detail="Candidate execution did not receive a prepared workspace.",
        )
    else:
        prepare = RunStage(
            name="Prepare",
            status="stopped",
            detail="No public preparation-completion record is available.",
        )
        baseline = RunStage(
            name="Baseline",
            status="stopped",
            detail="No complete baseline index is available.",
        )
        candidate = RunStage(
            name="Candidate",
            status="stopped",
            detail="No complete candidate index is available.",
        )

    return (
        inputs,
        prepare,
        baseline,
        candidate,
        RunStage(
            name="Verification",
            status="not_run",
            detail="Later verification modules are outside the current Phase 1 run.",
        ),
        RunStage(
            name="Assessment",
            status="not_run",
            detail="No risk assessment was produced by this run.",
        ),
        RunStage(
            name="Report",
            status="not_run",
            detail="No verification report was produced by this run.",
        ),
    )


def _key_reasons(
    *,
    status: VerificationRunStatus,
    failure_kind: VerificationRunFailureKind | None,
    complete_pair: bool,
    partial_attempt: bool,
    acquisition_attempt: bool,
    capability_limitation_count: int,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if status is VerificationRunStatus.RUNNING:
        reasons.append("The invocation has no durable terminal record yet.")
    elif status is VerificationRunStatus.FAILED:
        reasons.append(f"Verification stopped because {_failure_clause(failure_kind)}.")
    elif status in {VerificationRunStatus.CANCELLED, VerificationRunStatus.ABSTAINED}:
        reasons.append(f"The invocation ended with lifecycle status {status.value}.")

    if complete_pair:
        reasons.append(
            "Paired original tests finished, but this summary does not inspect child results."
        )
    elif partial_attempt:
        reasons.append("Only a partial original-test attempt is durably indexed.")
    elif acquisition_attempt:
        reasons.append("Paired original tests did not receive a prepared repository.")
    else:
        reasons.append("Complete paired original-test evidence is not durably indexed.")

    if capability_limitation_count and len(reasons) < 3:
        reasons.append(
            f"The run records {capability_limitation_count} execution capability limitations."
        )
    if len(reasons) < 3:
        reasons.append("No risk assessment or verification report was produced.")
    return tuple(reasons[:3])


def _next_action(
    *,
    status: VerificationRunStatus,
    failure_kind: VerificationRunFailureKind | None,
    complete_pair: bool,
) -> str:
    if status is VerificationRunStatus.RUNNING:
        return "Check the owning process before deciding whether this running start is stale."
    if status is VerificationRunStatus.FAILED:
        if failure_kind is VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED:
            return "Review the durable acquisition attempt before retrying."
        return "Review the durable evidence for this failure before retrying."
    if complete_pair:
        return "Review the indexed original-test evidence before deciding on the patch."
    return "Inspect the durable lifecycle record before starting another verification run."


def _failure_kind(value: str | None) -> VerificationRunFailureKind | None:
    if value is None:
        return None
    try:
        return VerificationRunFailureKind(value)
    except ValueError:
        return None


def _failure_clause(value: VerificationRunFailureKind | None) -> str:
    labels: dict[VerificationRunFailureKind, str] = {
        VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED: (
            "repository acquisition did not complete"
        ),
        VerificationRunFailureKind.PATCH_APPLICATION_FAILED: "the candidate patch did not apply",
        VerificationRunFailureKind.WORKSPACE_MATERIALIZATION_FAILED: (
            "workspace preparation did not complete"
        ),
        VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE: (
            "the invocation ended unexpectedly"
        ),
        VerificationRunFailureKind.INPUT_BINDING_MISMATCH: "input identities did not match",
        VerificationRunFailureKind.UNSUPPORTED_COMMAND: "a test command is unsupported",
        VerificationRunFailureKind.EXECUTOR_FAILED: "the test executor did not complete",
        VerificationRunFailureKind.CONTAINER_CLEANUP_UNVERIFIED: (
            "container cleanup could not be verified"
        ),
        VerificationRunFailureKind.EXECUTION_WORKSPACE_CLEANUP_FAILED: (
            "execution-workspace cleanup did not complete"
        ),
        VerificationRunFailureKind.EXECUTION_WORKSPACE_EXPORT_FAILED: (
            "execution-workspace export did not complete"
        ),
        VerificationRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED: (
            "control-workspace cleanup did not complete"
        ),
        VerificationRunFailureKind.EVIDENCE_INTEGRITY_FAILED: (
            "durable evidence integrity could not be established"
        ),
    }
    return "a lifecycle failure was recorded" if value is None else labels[value]


def _validate_safe_text(value: str, *, label: str, max_bytes: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be text")
    if value != _safe_text(value, max_bytes=max_bytes):
        raise ValueError(f"{label} must be normalized, printable, and bounded")
    return value


def _safe_text(value: str, *, max_bytes: int) -> str:
    normalized = " ".join(
        "".join(character if character.isprintable() else " " for character in value).split()
    )
    if not normalized:
        normalized = "unavailable"
    encoded = normalized.encode("utf-8")
    if len(encoded) <= max_bytes:
        return normalized
    suffix = "…"
    prefix = encoded[: max_bytes - len(suffix.encode("utf-8"))].decode("utf-8", errors="ignore")
    return f"{prefix}{suffix}"
