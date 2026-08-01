"""Tests for environment diagnostics."""

import os
from pathlib import Path

import pytest

from patchproof.artifacts import LocalArtifactStore
from patchproof.cli import doctor
from patchproof.config import (
    DEFAULT_ARTIFACT_DIR,
    ConfigurationError,
    EnvironmentFileError,
    Settings,
    load_settings,
)
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessResult,
    CapturedStream,
    ProcessTerminalReason,
)


def _result(
    *,
    reason: ProcessTerminalReason = ProcessTerminalReason.EXITED,
    return_code: int | None = 0,
    stdout: bytes = b"",
    stderr: bytes = b"",
) -> BoundedProcessResult:
    return BoundedProcessResult(
        argv=("/trusted/tool",),
        cwd=Path("/trusted/runtime"),
        process_started=reason is not ProcessTerminalReason.START_FAILED,
        terminal_reason=reason,
        return_code=return_code,
        duration_ms=1,
        stdout=CapturedStream(stdout, len(stdout), False),
        stderr=CapturedStream(stderr, len(stderr), False),
        monitored_directory_bytes=None,
    )


def test_version_command_prefers_failure_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "patchproof.cli.doctor.run_trusted_process",
        lambda *_args, **_kwargs: _result(
            return_code=1,
            stderr=b"cannot connect to Docker daemon\nmore detail",
        ),
    )

    check = doctor._run_version_command(
        name="docker",
        executable=Path("/usr/bin/docker"),
        arguments=("version",),
        cwd=Path("/trusted/runtime"),
        environment={},
        timeout_seconds=1.0,
    )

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
    artifact_dir = tmp_path / "trusted-artifacts"
    env_file.write_text(f"PATCHPROOF_ARTIFACT_DIR={artifact_dir}\n", encoding="utf-8")

    settings = load_settings(env_file=env_file)

    assert settings.artifact_dir == artifact_dir


def test_settings_strictly_reject_malformed_explicit_dotenv(tmp_path: Path) -> None:
    env_file = tmp_path / "malformed.env"
    env_file.write_text(
        "not valid ???\nPATCHPROOF_ARTIFACT_DIR='unterminated\n",
        encoding="utf-8",
    )

    with pytest.raises(
        EnvironmentFileError,
        match=r"invalid dotenv syntax at lines 1, 2$",
    ):
        load_settings(env_file=env_file)


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        (
            "PATCHPROOF_ARTIFACT_DIR\n",
            r"valueless assignment at line 1$",
        ),
        (
            "patchproof_artifact_dir=/first\nPATCHPROOF_ARTIFACT_DIR=/second\n",
            r"duplicate key at lines 1, 2$",
        ),
    ],
)
def test_settings_reject_ambiguous_explicit_dotenv_bindings(
    tmp_path: Path,
    contents: str,
    expected: str,
) -> None:
    env_file = tmp_path / "ambiguous.env"
    env_file.write_text(contents, encoding="utf-8")

    with pytest.raises(EnvironmentFileError, match=expected):
        load_settings(env_file=env_file)


def test_settings_validation_error_omits_raw_inputs_and_framework_details(tmp_path: Path) -> None:
    env_file = tmp_path / "trusted.env"
    raw_value = "relative-private-store-name"
    env_file.write_text(f"PATCHPROOF_ARTIFACT_DIR={raw_value}\n", encoding="utf-8")

    with pytest.raises(ConfigurationError) as raised:
        load_settings(env_file=env_file)

    detail = str(raised.value)
    assert detail.startswith("invalid settings: artifact_dir:")
    assert "must be absolute" in detail
    assert raw_value not in detail
    assert "validation error" not in detail.casefold()
    assert "pydantic.dev" not in detail


def test_settings_reject_non_utf8_explicit_dotenv_without_leaking_source(tmp_path: Path) -> None:
    env_file = tmp_path / "private-name.env"
    env_file.write_bytes(b"PATCHPROOF_ARTIFACT_DIR=/tmp/\xff\n")

    with pytest.raises(EnvironmentFileError) as raised:
        load_settings(env_file=env_file)

    assert str(raised.value) == "explicit environment file could not be read as UTF-8 text"
    assert env_file.name not in str(raised.value)


def test_settings_reject_unknown_reserved_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATCHPROOF_DOCTOR_TIMEOUT_SECOND", "1")

    with pytest.raises(ConfigurationError, match="PATCHPROOF_DOCTOR_TIMEOUT_SECOND"):
        load_settings()


@pytest.mark.parametrize("value", ["", ".", "relative", "../artifacts", "/"])
def test_settings_reject_unsafe_artifact_directories(value: str) -> None:
    with pytest.raises(ValueError, match="artifact directory"):
        Settings.model_validate({"artifact_dir": value})


@pytest.mark.parametrize(
    "field",
    ["runtime_dir", "docker_executable", "docker_socket", "git_executable"],
)
@pytest.mark.parametrize("value", ["relative/path", "../escape", "/"])
def test_settings_require_absolute_normalized_control_paths(field: str, value: str) -> None:
    with pytest.raises(ValueError, match="control-plane path"):
        Settings.model_validate({field: value})


@pytest.mark.parametrize(
    ("artifact", "runtime"),
    [
        ("shared", "shared"),
        ("runtime/artifacts", "runtime"),
        ("evidence", "evidence/runtime"),
        ("Evidence", "evidence/runtime"),
    ],
)
def test_settings_require_disjoint_persistent_and_runtime_roots(
    tmp_path: Path,
    artifact: str,
    runtime: str,
) -> None:
    with pytest.raises(ValueError, match="must be disjoint"):
        Settings(
            artifact_dir=tmp_path / artifact,
            runtime_dir=tmp_path / runtime,
        )


def test_settings_detect_disjointness_through_a_path_alias(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(actual, target_is_directory=True)

    with pytest.raises(ValueError, match="must be disjoint"):
        Settings(
            artifact_dir=alias / "runtime" / "artifacts",
            runtime_dir=actual / "runtime",
        )


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics required")
def test_runtime_directory_is_owner_only_and_rejects_symlinks(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"

    assert doctor._check_runtime_directory(runtime).passed
    assert stat_mode(runtime) == 0o700

    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    linked = tmp_path / "linked"
    linked.symlink_to(target, target_is_directory=True)
    check = doctor._check_runtime_directory(linked)
    assert not check.passed
    assert "real directory" in check.detail


def stat_mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_artifact_directory_is_created_owner_only(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"

    check = doctor._check_artifact_directory(artifact_dir)

    assert check.passed is True
    assert (artifact_dir / "blobs").is_dir()
    if os.name == "posix":
        assert artifact_dir.stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "O_DIRECTORY"),
    reason="exclusive writer coordination requires POSIX directory flock support",
)
def test_artifact_directory_reports_an_active_writer_distinctly(tmp_path: Path) -> None:
    artifact_dir = tmp_path / "artifacts"

    with LocalArtifactStore(artifact_dir, writable=True):
        check = doctor._check_artifact_directory(artifact_dir)

    assert check.passed is False
    assert "writer lease is busy" in check.detail
    assert "another PatchProof writer is active" in check.detail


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
    monkeypatch.setattr(
        "patchproof.cli.doctor.run_trusted_process",
        lambda *_args, **_kwargs: _result(
            reason=ProcessTerminalReason.START_FAILED,
            return_code=None,
        ),
    )

    check = doctor._run_version_command(
        name="missing",
        executable=Path("/missing"),
        arguments=("--version",),
        cwd=Path("/trusted/runtime"),
        environment={},
        timeout_seconds=1.0,
    )

    assert check == doctor.DoctorCheck(
        name="missing",
        passed=False,
        detail="start_failed; exit code None; stdout=0 bytes; stderr=0 bytes",
    )


def test_version_command_reports_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "patchproof.cli.doctor.run_trusted_process",
        lambda *_args, **_kwargs: _result(
            reason=ProcessTerminalReason.TIMED_OUT,
            return_code=-15,
        ),
    )

    check = doctor._run_version_command(
        name="tool",
        executable=Path("/bin/tool"),
        arguments=("--version",),
        cwd=Path("/trusted/runtime"),
        environment={},
        timeout_seconds=1.0,
    )

    assert check.passed is False
    assert check.detail == "timed_out; exit code -15; stdout=0 bytes; stderr=0 bytes"


def test_version_command_can_require_a_direct_trusted_executable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = tmp_path / "git"
    executable.write_bytes(b"fixture")
    executable.chmod(0o700)
    linked = tmp_path / "linked-git"
    linked.symlink_to(executable)

    def fail_if_called(*_args: object, **_kwargs: object) -> BoundedProcessResult:
        pytest.fail("unsafe executable must be rejected before process start")

    monkeypatch.setattr("patchproof.cli.doctor.run_trusted_process", fail_if_called)

    check = doctor._run_version_command(
        name="git",
        executable=linked,
        arguments=("--version",),
        cwd=tmp_path,
        environment={},
        timeout_seconds=1.0,
        validate_executable=True,
    )

    assert check.passed is False
    assert "unsafe trusted executable" in check.detail


def test_exception_detail_is_single_line_and_bounded() -> None:
    detail = doctor._exception_detail(ValueError("first\nsecond\x00" + ("x" * 3_000)))

    assert detail.startswith("ValueError: first second x")
    assert "\n" not in detail
    assert "\x00" not in detail
    assert detail.endswith("… (truncated)")
    assert len(detail) < 2_100


def test_docker_probe_uses_explicit_socket_empty_config_and_no_host_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    executable = tmp_path / "docker"
    executable.write_text("fixture", encoding="utf-8")
    socket_path = tmp_path / "docker.sock"
    captured_executable: list[Path] = []
    captured_cwd: list[Path] = []
    captured_environment: list[tuple[tuple[str, str], ...]] = []
    captured_arguments: list[tuple[str, ...]] = []
    captured_limits: list[BoundedProcessLimits] = []

    class FakeLocalDockerClient:
        def __init__(
            self,
            *,
            executable: Path,
            control_cwd: Path,
            environment: tuple[tuple[str, str], ...],
        ) -> None:
            captured_executable.append(executable)
            captured_cwd.append(control_cwd)
            captured_environment.append(environment)

        def invoke(
            self,
            arguments: tuple[str, ...],
            *,
            limits: BoundedProcessLimits,
        ) -> BoundedProcessResult:
            captured_arguments.append(arguments)
            captured_limits.append(limits)
            config = Path(dict(captured_environment[-1])["DOCKER_CONFIG"])
            assert config.is_dir()
            assert not any(config.iterdir())
            return _result(stdout=b"27.0.0\n")

    monkeypatch.setenv("DOCKER_CONTEXT", "remote")
    monkeypatch.setenv("DOCKER_TLS_VERIFY", "1")
    monkeypatch.setenv("HTTPS_PROXY", "http://secret@example.invalid")
    monkeypatch.setattr("patchproof.cli.doctor.LocalDockerClient", FakeLocalDockerClient)
    settings = Settings(
        runtime_dir=runtime,
        docker_executable=executable.resolve(),
        docker_socket=socket_path.resolve(),
    )

    check = doctor._check_docker(settings)

    assert check == doctor.DoctorCheck(name="docker", passed=True, detail="27.0.0")
    assert captured_executable == [executable.resolve()]
    assert captured_cwd == [runtime]
    environment = dict(captured_environment[-1])
    assert environment["DOCKER_HOST"] == f"unix://{socket_path.resolve()}"
    assert set(environment) == {"DOCKER_HOST", "DOCKER_CONFIG"}
    assert not Path(environment["DOCKER_CONFIG"]).exists()
    assert captured_arguments == [("version", "--format", "{{.Server.Version}}")]
    assert captured_limits[-1].stdout_max_bytes == 64 * 1024


def test_docker_probe_reports_sanitized_client_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    executable = tmp_path / "docker"
    executable.write_text("fixture", encoding="utf-8")

    class FailingLocalDockerClient:
        def __init__(self, **_kwargs: object) -> None:
            raise RuntimeError("socket unavailable\nsecond line")

    monkeypatch.setattr("patchproof.cli.doctor.LocalDockerClient", FailingLocalDockerClient)
    settings = Settings(
        runtime_dir=runtime,
        docker_executable=executable.resolve(),
        docker_socket=(tmp_path / "docker.sock").resolve(),
    )

    check = doctor._check_docker(settings)

    assert check == doctor.DoctorCheck(
        name="docker",
        passed=False,
        detail=("explicit local Docker probe failed: RuntimeError: socket unavailable second line"),
    )
    assert not any(runtime.iterdir())


def test_invalid_configuration_does_not_probe_artifact_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATCHPROOF_UNKNOWN_SETTING", "unsafe")

    def fail_if_called(_path: Path) -> doctor.DoctorCheck:
        pytest.fail("artifact path must not be touched after invalid configuration")

    monkeypatch.setattr("patchproof.cli.doctor._check_artifact_directory", fail_if_called)

    checks = doctor.collect_doctor_checks()

    assert checks[1].name == "configuration"
    assert checks[1].passed is False
    assert checks[-1] == doctor.DoctorCheck(
        name="artifact directory",
        passed=False,
        detail="not checked because trusted configuration or runtime is invalid",
    )
