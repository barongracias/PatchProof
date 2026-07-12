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
