"""Tests for the conservative durable-run presentation projection."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from patchproof.artifacts import ArtifactReference
from patchproof.sandbox.models import ToolVersion, VerificationRun, VerificationRunStatus
from patchproof.verification.failures import VerificationRunFailureKind
from patchproof.verification.presentation import project_run_summary
from patchproof.verification.run_records import VerificationRunCreation
from patchproof.verification.run_store import (
    StoredVerificationRun,
    VerificationRunArtifactManifest,
    VerificationRunEvidenceRoot,
    VerificationRunStartRecord,
)

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
END = NOW + timedelta(seconds=3)
DIGEST = "sha256:" + ("a" * 64)


@dataclass(frozen=True)
class _CreationStub:
    verification_run: VerificationRun


def _reference(name: str) -> ArtifactReference:
    return ArtifactReference(
        digest=DIGEST,
        byte_count=2,
        media_type="application/json",
        producer="unit-fixture@1",
        logical_name=name,
    )


def _run(
    status: VerificationRunStatus,
    *,
    failure_reason: str | None = None,
    execution_ids: tuple[str, ...] = (),
    test_result_ids: tuple[str, ...] = (),
    capability_warnings: tuple[str, ...] = (),
) -> VerificationRun:
    terminal = status is not VerificationRunStatus.RUNNING
    return VerificationRun(
        schema_version="1",
        created_at=NOW,
        verification_run_id="verification-run-1",
        verification_input_identity_version="verification-input-v1",
        verification_input_hash=DIGEST,
        task_id="fixture/presentation",
        task_manifest_hash=DIGEST,
        candidate_id="candidate-1",
        base_commit="b" * 40,
        patch_hash=DIGEST,
        verifier_source_revision="c" * 40,
        verifier_source_dirty=False,
        harness_configuration_identity_version="original-test-harness-v1",
        harness_configuration_hash=DIGEST,
        module_schedule=("original-tests",),
        risk_policy_version="evidence-only-v1",
        environment_image_digest=DIGEST,
        sandbox_policy_version="docker-local-v1",
        tool_versions=(ToolVersion(name="python", version="3.12"),),
        started_at=NOW,
        ended_at=END if terminal else None,
        execution_duration_ms=3_000 if terminal else None,
        status=status,
        failure_reason=failure_reason,
        execution_ids=execution_ids,
        test_result_ids=test_result_ids,
        artifact_manifest_ids=(DIGEST,) if terminal else (),
        capability_warnings=capability_warnings,
    )


def _manifest(
    *,
    coverage: str,
    root_kind: str | None,
    failure_kind: VerificationRunFailureKind | None,
    execution_ids: tuple[str, ...] = (),
    test_result_ids: tuple[str, ...] = (),
) -> VerificationRunArtifactManifest:
    root = (
        None
        if root_kind is None
        else VerificationRunEvidenceRoot.model_validate(
            {"kind": root_kind, "record": _reference("evidence/root.json")}
        )
    )
    return VerificationRunArtifactManifest.model_validate(
        {
            "schema_version": "1",
            "manifest_version": "verification-run-artifact-roots-v1",
            "canonicalization_version": "canonical-json-v1",
            "created_at": END,
            "verification_run_id": "verification-run-1",
            "task_id": "fixture/presentation",
            "task_manifest_hash": DIGEST,
            "candidate_id": "candidate-1",
            "base_commit": "b" * 40,
            "patch_hash": DIGEST,
            "evidence_coverage": coverage,
            "evidence_root": root,
            "construction_records": (
                _reference("construction/configuration.json"),
                _reference("construction/input.json"),
                _reference("construction/run.json"),
            ),
            "execution_ids": execution_ids,
            "test_result_ids": test_result_ids,
            "failure_kind": failure_kind,
        }
    )


def _stored(
    run: VerificationRun,
    manifest: VerificationRunArtifactManifest | None = None,
) -> StoredVerificationRun:
    creation = cast(VerificationRunCreation, _CreationStub(verification_run=run))
    return StoredVerificationRun(
        start=cast(VerificationRunStartRecord, object()),
        creation=creation,
        start_record_hash=DIGEST,
        artifact_manifest=manifest,
        terminal_run=None if run.status is VerificationRunStatus.RUNNING else run,
    )


def test_running_projection_has_exact_conservative_stage_order() -> None:
    projection = project_run_summary(_stored(_run(VerificationRunStatus.RUNNING)))

    assert [stage.name for stage in projection.stages] == [
        "Inputs",
        "Prepare",
        "Baseline",
        "Candidate",
        "Verification",
        "Assessment",
        "Report",
    ]
    assert [stage.status for stage in projection.stages] == [
        "complete",
        "running",
        "waiting",
        "waiting",
        "not_run",
        "not_run",
        "not_run",
    ]
    assert projection.outcome.policy_outcome is None
    assert projection.outcome.original_test_evidence_coverage is None
    assert projection.outcome.report_path is None
    assert projection.outcome.signal_counts.adverse is None
    assert projection.outcome.signal_counts.missing is None
    assert projection.outcome.signal_counts.conflicting is None
    assert projection.outcome.signal_counts.capability_limitations == 0
    assert "current process activity cannot be established" in projection.stages[1].detail
    assert "running start is stale" in projection.outcome.next_action
    assert len(projection.outcome.key_reasons) <= 3
    assert "child result semantics are not inspected" in projection.scope


def test_completed_pair_marks_only_the_implemented_execution_stages_complete() -> None:
    execution_ids = ("baseline-execution", "candidate-execution")
    test_result_ids = ("baseline-result", "candidate-result")
    run = _run(
        VerificationRunStatus.COMPLETED,
        execution_ids=execution_ids,
        test_result_ids=test_result_ids,
    )
    manifest = _manifest(
        coverage="complete_original_test_batch",
        root_kind="original_test_batch",
        failure_kind=None,
        execution_ids=execution_ids,
        test_result_ids=test_result_ids,
    )

    projection = project_run_summary(_stored(run, manifest))

    assert [stage.status for stage in projection.stages] == [
        "complete",
        "complete",
        "complete",
        "complete",
        "not_run",
        "not_run",
        "not_run",
    ]
    assert projection.outcome.original_test_evidence_coverage == "complete_original_test_batch"
    assert projection.outcome.signal_counts.missing is None
    assert projection.record_counts.executions == 2
    assert projection.record_counts.test_results == 2
    assert projection.outcome.policy_outcome is None
    assert projection.outcome.report_path is None


def test_acquisition_failure_is_visible_without_claiming_test_execution() -> None:
    run = _run(
        VerificationRunStatus.FAILED,
        failure_reason="repository_acquisition_failed",
    )
    manifest = _manifest(
        coverage="repository_acquisition_failure",
        root_kind="repository_acquisition_failure",
        failure_kind=VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED,
    )

    projection = project_run_summary(_stored(run, manifest))

    assert [stage.status for stage in projection.stages] == [
        "complete",
        "attention",
        "stopped",
        "stopped",
        "not_run",
        "not_run",
        "not_run",
    ]
    assert projection.outcome.original_test_evidence_coverage == "repository_acquisition_failure"
    assert projection.outcome.signal_counts.missing is None
    assert projection.outcome.failure_kind is (
        VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED
    )
    assert (
        projection.outcome.next_action == "Review the durable acquisition attempt before retrying."
    )
    assert "repository_acquisition_failed" not in projection.outcome.next_action
    assert "infrastructure failure" not in " ".join(projection.outcome.key_reasons)
    assert json.loads(projection.model_dump_json())["outcome"]["failure_kind"] == (
        "repository_acquisition_failed"
    )


def test_failure_text_is_single_line_and_byte_bounded() -> None:
    external_failure = "bad\n\x00reason " + ("é" * 300)
    run = _run(VerificationRunStatus.FAILED, failure_reason=external_failure)
    manifest = _manifest(
        coverage="no_durable_original_test_index",
        root_kind=None,
        failure_kind=VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE,
    )

    projection = project_run_summary(_stored(run, manifest))

    first_reason = projection.outcome.key_reasons[0]
    assert "\n" not in first_reason
    assert "\x00" not in first_reason
    assert len(first_reason.encode("utf-8")) <= 240
    assert "\n" not in projection.outcome.next_action
    assert "\x00" not in projection.outcome.next_action
    assert len(projection.outcome.next_action.encode("utf-8")) <= 320


def test_projection_surfaces_bounded_run_capability_limitation_count() -> None:
    run = _run(
        VerificationRunStatus.COMPLETED,
        execution_ids=("baseline-execution", "candidate-execution"),
        test_result_ids=("baseline-result", "candidate-result"),
        capability_warnings=(
            "pytest JUnit can be influenced by repository code",
            "executor timing excludes outer invocation setup",
        ),
    )
    manifest = _manifest(
        coverage="complete_original_test_batch",
        root_kind="original_test_batch",
        failure_kind=None,
        execution_ids=run.execution_ids,
        test_result_ids=run.test_result_ids,
    )

    projection = project_run_summary(_stored(run, manifest))

    assert projection.outcome.signal_counts.capability_limitations == 2
    assert any(
        "2 execution capability limitations" in reason for reason in projection.outcome.key_reasons
    )
    assert all(warning not in projection.model_dump_json() for warning in run.capability_warnings)
