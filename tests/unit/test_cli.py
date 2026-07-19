"""Tests for the minimal command-line interface."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from patchproof.cli.doctor import DoctorCheck
from patchproof.cli.main import app

runner = CliRunner()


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


def test_task_validate_json_keeps_path_errors_machine_readable(tmp_path: Path) -> None:
    directory = tmp_path / "task.yaml"
    directory.mkdir()

    result = runner.invoke(app, ["task", "validate", str(directory), "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert "regular file" in payload["error"]
