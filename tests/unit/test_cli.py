"""Tests for the minimal command-line interface."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from patchproof.artifacts import LocalArtifactStore
from patchproof.cli.doctor import DoctorCheck
from patchproof.cli.main import app
from patchproof.cli.runs import RunInspectionError, _require_existing_run_store
from patchproof.verification.presentation import (
    EvidenceSignalCounts,
    RunOutcomeSummary,
    RunRecordCounts,
    RunStage,
    RunSummaryProjection,
)
from patchproof.verification.run_store import LocalVerificationRunStore, VerificationRunStoreError

runner = CliRunner()


def _inspection_projection() -> RunSummaryProjection:
    statuses = (
        ("Inputs", "complete"),
        ("Prepare", "complete"),
        ("Baseline", "complete"),
        ("Candidate", "complete"),
        ("Verification", "not_run"),
        ("Assessment", "not_run"),
        ("Report", "not_run"),
    )
    return RunSummaryProjection(
        run_id="verification-run-1",
        lifecycle_status="completed",
        task_id="fixture/cli-run",
        candidate_id="candidate-1",
        scope=(
            "Durable lifecycle and root-index metadata only; "
            "child result semantics are not inspected."
        ),
        stages=tuple(
            RunStage.model_validate({"name": name, "status": status, "detail": f"{name} summary."})
            for name, status in statuses
        ),
        record_counts=RunRecordCounts(
            executions=2,
            test_results=2,
            findings=0,
            risk_assessments=0,
            reports=0,
        ),
        outcome=RunOutcomeSummary(
            policy_outcome=None,
            failure_kind=None,
            original_test_evidence_coverage="complete_original_test_batch",
            key_reasons=(
                "Paired original tests finished; child results are outside this view.",
                "No risk assessment or verification report was produced.",
            ),
            signal_counts=EvidenceSignalCounts(
                adverse=None,
                missing=None,
                conflicting=None,
                capability_limitations=2,
            ),
            report_path=None,
            next_action="Review the indexed original-test evidence.",
        ),
    )


def test_doctor_reports_success(monkeypatch: pytest.MonkeyPatch) -> None:
    checks = [
        DoctorCheck(name="python", passed=True, detail="3.12.0"),
        DoctorCheck(name="docker", passed=True, detail="27.0.0"),
    ]
    monkeypatch.setattr("patchproof.cli.main.collect_doctor_checks", lambda _env_file: checks)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "[PASS] python: 3.12.0" in result.stdout
    assert "[PASS] docker: 27.0.0" in result.stdout


def test_doctor_json_fails_when_a_requirement_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks = [DoctorCheck(name="docker", passed=False, detail="executable not found on PATH")]
    monkeypatch.setattr("patchproof.cli.main.collect_doctor_checks", lambda _env_file: checks)

    result = runner.invoke(app, ["doctor", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["checks"] == [
        {
            "detail": "executable not found on PATH",
            "name": "docker",
            "passed": False,
        }
    ]


def test_doctor_passes_only_an_explicit_env_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "trusted.env"
    env_file.write_text("PATCHPROOF_DOCTOR_TIMEOUT_SECONDS=1\n", encoding="utf-8")
    received: list[Path | None] = []

    def fake_checks(path: Path | None) -> list[DoctorCheck]:
        received.append(path)
        return [DoctorCheck(name="configuration", passed=True, detail="loaded")]

    monkeypatch.setattr("patchproof.cli.main.collect_doctor_checks", fake_checks)

    result = runner.invoke(app, ["doctor", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert received == [env_file.resolve()]


def test_task_validate_reports_immutable_input_identities(tmp_path: Path) -> None:
    commit = "a" * 40
    image_digest = "b" * 64
    manifest = tmp_path / "task.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "task_id": "fixture/cli-1",
                "revision": 1,
                "title": "Validate the CLI boundary",
                "issue": {
                    "description": "Keep manifest validation deterministic.",
                    "source_type": "fixture",
                    "source_id": "cli-1",
                },
                "repository": {
                    "schema_version": "1",
                    "repository_url": "https://github.com/example/project.git",
                    "base_commit": commit,
                    "vcs_type": "git",
                    "checkout_subdirectory": ".",
                    "python_version": "3.12",
                    "environment_image": ("ghcr.io/patchproof/python:3.12@sha256:" + image_digest),
                },
                "original_test_commands": [
                    {"argv": ["python", "-m", "pytest"], "working_directory": "."}
                ],
                "source_provenance": {
                    "source_name": "patchproof-fixtures",
                    "source_record_id": "cli-1",
                    "imported_at": "2026-07-20T12:00:00Z",
                    "importer_version": "fixture-importer@1",
                },
            }
        ),
        encoding="utf-8",
    )

    result = runner.invoke(app, ["task", "validate", str(manifest), "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["task_id"] == "fixture/cli-1"
    assert payload["base_commit"] == commit
    assert payload["test_command_count"] == 1
    assert payload["manifest_hash"].startswith("sha256:")
    assert payload["source_hash"].startswith("sha256:")


def test_task_validate_returns_structured_invalid_input_error(tmp_path: Path) -> None:
    manifest = tmp_path / "invalid.yaml"
    manifest.write_text('schema_version: "1"\nunknown: true\n', encoding="utf-8")

    result = runner.invoke(app, ["task", "validate", str(manifest), "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "manifest validation failed" in payload["error"]
    assert "ManifestLoadError" not in payload["error"]


def test_task_validate_json_keeps_path_errors_machine_readable(tmp_path: Path) -> None:
    directory = tmp_path / "task.yaml"
    directory.mkdir()

    result = runner.invoke(app, ["task", "validate", str(directory), "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "regular file" in payload["error"]


def test_task_validate_sanitizes_control_characters_in_source_paths(tmp_path: Path) -> None:
    manifest = tmp_path / "task\n\x1b[31m.yaml"
    manifest.mkdir()

    result = runner.invoke(app, ["task", "validate", str(manifest), "--json"])

    assert result.exit_code == 2
    assert len(result.stdout.splitlines()) == 1
    payload = json.loads(result.stdout)
    assert "\n" not in payload["error"]
    assert "\x1b" not in payload["error"]


def test_run_inspect_json_emits_exactly_one_shared_projection_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projection = _inspection_projection()
    received: list[tuple[str, Path | None]] = []

    def fake_load(run_id: str, *, env_file: Path | None = None) -> RunSummaryProjection:
        received.append((run_id, env_file))
        return projection

    monkeypatch.setattr("patchproof.cli.runs.load_run_projection", fake_load)

    result = runner.invoke(app, ["run", "inspect", "verification-run-1", "--json"])

    assert result.exit_code == 0
    assert len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) == projection.model_dump(mode="json")
    assert received == [("verification-run-1", None)]


def test_run_inspect_text_is_concise_and_keeps_unknown_counts_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "patchproof.cli.runs.load_run_projection",
        lambda _run_id, *, env_file=None: _inspection_projection(),
    )

    result = runner.invoke(app, ["run", "inspect", "verification-run-1"])

    assert result.exit_code == 0
    stage_lines = [line for line in result.stdout.splitlines() if line.startswith("[")]
    assert len(stage_lines) == 7
    stage_names = [
        line.split("]", maxsplit=1)[1].split(":", maxsplit=1)[0].strip() for line in stage_lines
    ]
    assert stage_names == [
        "Inputs",
        "Prepare",
        "Baseline",
        "Candidate",
        "Verification",
        "Assessment",
        "Report",
    ]
    assert "Outcome: unavailable" in result.stdout
    assert "Original tests: baseline and candidate evidence indexed" in result.stdout
    assert "complete_original_test_batch" not in result.stdout
    assert (
        "Signals (child results not inspected): "
        "adverse unknown | missing unknown | conflicting unknown"
    ) in result.stdout
    assert "Capability limitations: 2" in result.stdout
    assert result.stdout.count("Next:") == 1


def test_run_inspect_passes_only_the_explicit_env_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env_file = tmp_path / "trusted.env"
    env_file.write_text("PATCHPROOF_DOCTOR_TIMEOUT_SECONDS=1\n", encoding="utf-8")
    received: list[Path | None] = []

    def fake_load(
        _run_id: str,
        *,
        env_file: Path | None = None,
    ) -> RunSummaryProjection:
        received.append(env_file)
        return _inspection_projection()

    monkeypatch.setattr("patchproof.cli.runs.load_run_projection", fake_load)

    result = runner.invoke(
        app,
        ["run", "inspect", "verification-run-1", "--env-file", str(env_file), "--json"],
    )

    assert result.exit_code == 0
    assert received == [env_file.resolve()]


def test_run_inspect_json_bounds_and_sanitizes_store_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_load(_run_id: str, *, env_file: Path | None = None) -> RunSummaryProjection:
        del env_file
        raise VerificationRunStoreError("bad\n\x00record " + ("é" * 500))

    monkeypatch.setattr("patchproof.cli.runs.load_run_projection", fail_load)

    result = runner.invoke(app, ["run", "inspect", "verification-run-1", "--json"])

    assert result.exit_code == 3
    assert len(result.stdout.splitlines()) == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error_code"] == "inspection_failed"
    assert "VerificationRunStoreError" not in payload["error"]
    assert "\n" not in payload["error"]
    assert "\x00" not in payload["error"]
    assert len(payload["error"].encode("utf-8")) <= 400


def test_run_inspection_preflight_does_not_create_a_missing_store(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "missing-artifacts"

    with pytest.raises(RunInspectionError, match="does not exist"):
        _require_existing_run_store(artifact_dir)

    assert not artifact_dir.exists()


def test_run_inspect_loads_the_configured_stores_and_returns_one_not_found_object(
    tmp_path: Path,
) -> None:
    artifact_dir = tmp_path / "artifacts"
    artifacts = LocalArtifactStore(artifact_dir, writable=True)
    LocalVerificationRunStore(artifacts)
    env_file = tmp_path / "trusted.env"
    env_file.write_text(
        "\n".join(
            (
                f"PATCHPROOF_ARTIFACT_DIR={artifact_dir}",
                f"PATCHPROOF_RUNTIME_DIR={tmp_path / 'runtime'}",
            )
        )
        + "\n",
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["run", "inspect", "unknown-run", "--env-file", str(env_file), "--json"],
    )

    assert result.exit_code == 1
    assert len(result.stdout.splitlines()) == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error_code"] == "run_not_found"
    assert "VerificationRunNotFoundError" not in payload["error"]
    assert "durable start record" in payload["error"]


def test_run_inspect_rejects_invalid_id_before_loading_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_loaded = False

    def fail_if_loaded(*_args: object, **_kwargs: object) -> None:
        nonlocal settings_loaded
        settings_loaded = True
        raise AssertionError("configuration must not be loaded for an invalid run ID")

    monkeypatch.setattr("patchproof.cli.runs.load_settings", fail_if_loaded)

    result = runner.invoke(app, ["run", "inspect", " untrimmed ", "--json"])

    assert result.exit_code == 2
    assert settings_loaded is False
    assert len(result.stdout.splitlines()) == 1
    payload = json.loads(result.stdout)
    assert payload == {
        "error_code": "invalid_request",
        "error": (
            "verification run ID must be trimmed, control-free UTF-8 text of at most 255 bytes"
        ),
        "ok": False,
    }


def test_run_inspect_strictly_rejects_malformed_explicit_dotenv(tmp_path: Path) -> None:
    env_file = tmp_path / "malformed.env"
    env_file.write_text("not valid ???\nPATCHPROOF_ARTIFACT_DIR='unterminated\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["run", "inspect", "verification-run-1", "--env-file", str(env_file), "--json"],
    )

    assert result.exit_code == 3
    assert len(result.stdout.splitlines()) == 1
    payload = json.loads(result.stdout)
    assert payload["error_code"] == "inspection_failed"
    assert payload["ok"] is False
    assert payload["error"] == "explicit environment file has invalid dotenv syntax at lines 1, 2"
    assert "EnvironmentFileError" not in payload["error"]
    assert result.stderr == ""
