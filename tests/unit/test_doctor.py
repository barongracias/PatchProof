"""Tests for environment diagnostics."""

import os
import subprocess
from pathlib import Path

import pytest

from patchproof.cli import doctor
from patchproof.config import DEFAULT_ARTIFACT_DIR, ConfigurationError, Settings, load_settings


def test_version_command_prefers_failure_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("patchproof.cli.doctor.shutil.which", lambda _command: "/usr/bin/docker")

    def fake_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["docker", "version"],
            returncode=1,
            stdout="\n",
            stderr="cannot connect to Docker daemon\nmore detail",
        )

    monkeypatch.setattr("patchproof.cli.doctor.subprocess.run", fake_run)

    check = doctor._run_version_command(["docker", "version"], timeout_seconds=1.0)

    assert check.passed is False
    assert check.detail == "cannot connect to Docker daemon"


def test_settings_reject_unknown_fields() -> None:
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        Settings.model_validate({"docker_timeout_second": 1})


def test_settings_do_not_implicitly_load_cwd_dotenv(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (tmp_path / ".env").write_text(
        "PATCHPROOF_ARTIFACT_DIR=untrusted-artifacts\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PATCHPROOF_ARTIFACT_DIR", raising=False)

    settings = load_settings()

    assert settings.artifact_dir == DEFAULT_ARTIFACT_DIR


def test_settings_load_only_an_explicit_dotenv(tmp_path: Path) -> None:
    env_file = tmp_path / "trusted.env"
    env_file.write_text("PATCHPROOF_ARTIFACT_DIR=trusted-artifacts\n", encoding="utf-8")

    settings = load_settings(env_file=env_file)

    assert settings.artifact_dir == Path("trusted-artifacts")


def test_settings_reject_unknown_reserved_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATCHPROOF_DOCTOR_TIMEOUT_SECOND", "1")

    with pytest.raises(ConfigurationError, match="PATCHPROOF_DOCTOR_TIMEOUT_SECOND"):
        load_settings()


@pytest.mark.parametrize("value", ["", ".", "../artifacts", "/"])
def test_settings_reject_unsafe_artifact_directories(value: str) -> None:
    with pytest.raises(ValueError, match="artifact directory"):
        Settings.model_validate({"artifact_dir": value})


def test_artifact_directory_is_created_owner_only(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"

    check = doctor._check_artifact_directory(artifact_dir)

    assert check.passed is True
    assert (artifact_dir / "blobs").is_dir()
    if os.name == "posix":
        assert artifact_dir.stat().st_mode & 0o777 == 0o700


def test_artifact_directory_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    link = tmp_path / "artifacts"
    link.symlink_to(target, target_is_directory=True)

    check = doctor._check_artifact_directory(link)

    assert check.passed is False
    assert "symlink" in check.detail


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics required")
def test_artifact_directory_rejects_permissive_mode(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir(mode=0o700)
    artifact_dir.chmod(0o755)

    check = doctor._check_artifact_directory(artifact_dir)

    assert check.passed is False
    assert "unsafe permissions" in check.detail


def test_version_command_reports_missing_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("patchproof.cli.doctor.shutil.which", lambda _command: None)

    check = doctor._run_version_command(["missing", "--version"], timeout_seconds=1.0)

    assert check == doctor.DoctorCheck(
        name="missing",
        passed=False,
        detail="executable not found on PATH",
    )


def test_version_command_reports_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("patchproof.cli.doctor.shutil.which", lambda _command: "/bin/tool")

    def raise_timeout(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired(cmd=["tool", "--version"], timeout=1.0)

    monkeypatch.setattr("patchproof.cli.doctor.subprocess.run", raise_timeout)

    check = doctor._run_version_command(["tool", "--version"], timeout_seconds=1.0)

    assert check.passed is False
    assert check.detail == "timed out after 1s"


def test_invalid_configuration_does_not_probe_artifact_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATCHPROOF_UNKNOWN_SETTING", "unsafe")
    monkeypatch.setattr(
        "patchproof.cli.doctor._run_version_command",
        lambda command, _timeout: doctor.DoctorCheck(command[0], True, "available"),
    )

    def fail_if_called(_path: Path) -> doctor.DoctorCheck:
        pytest.fail("artifact path must not be touched after invalid configuration")

    monkeypatch.setattr("patchproof.cli.doctor._check_artifact_directory", fail_if_called)

    checks = doctor.collect_doctor_checks()

    assert checks[1].name == "configuration"
    assert checks[1].passed is False
    assert checks[-1] == doctor.DoctorCheck(
        name="artifact directory",
        passed=False,
        detail="not checked because configuration is invalid",
    )
