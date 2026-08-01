"""Environment diagnostics used by the CLI."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from patchproof.artifacts import ArtefactStoreBusyError, ArtefactStoreError, LocalArtifactStore
from patchproof.config import ConfigurationError, Settings, load_settings
from patchproof.sandbox.docker import LocalDockerClient
from patchproof.sandbox.filesystem import (
    TrustedExecutableError,
    inspect_trusted_executable,
    require_unchanged_trusted_executable,
)
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessResult,
    ProcessTerminalReason,
    run_trusted_process,
)

_DEFAULT_TIMEOUT_SECONDS = 5.0
_CONTROL_OUTPUT_BYTES = 64 * 1024
_MAX_DETAIL_CHARACTERS = 2_000
_OWNER_DIRECTORY_MODE = 0o700


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    """One environment diagnostic and its human-readable evidence."""

    name: str
    passed: bool
    detail: str


def _command_detail(result: BoundedProcessResult) -> str:
    """Select and bound the most useful diagnostic output."""

    stdout = result.stdout.data.decode("utf-8", errors="replace").strip()
    stderr = result.stderr.data.decode("utf-8", errors="replace").strip()
    detail = (stdout or stderr) if result.return_code == 0 else (stderr or stdout)
    if not detail:
        return (
            f"{result.terminal_reason.value}; "
            f"exit code {result.return_code}; stdout={result.stdout.total_bytes} bytes; "
            f"stderr={result.stderr.total_bytes} bytes"
        )
    first_line = " ".join(
        "".join(
            character if character.isprintable() else " " for character in detail.splitlines()[0]
        ).split()
    )
    if len(first_line) <= _MAX_DETAIL_CHARACTERS:
        return first_line
    return f"{first_line[:_MAX_DETAIL_CHARACTERS]}… (truncated)"


def _exception_detail(error: Exception) -> str:
    text = " ".join(
        "".join(character if character.isprintable() else " " for character in str(error)).split()
    )
    if not text:
        return type(error).__name__
    if len(text) > _MAX_DETAIL_CHARACTERS:
        text = f"{text[:_MAX_DETAIL_CHARACTERS]}… (truncated)"
    return f"{type(error).__name__}: {text}"


def _limits(timeout_seconds: float) -> BoundedProcessLimits:
    return BoundedProcessLimits(
        timeout_seconds=timeout_seconds,
        stdout_max_bytes=_CONTROL_OUTPUT_BYTES,
        stderr_max_bytes=_CONTROL_OUTPUT_BYTES,
    )


def _run_version_command(
    *,
    name: str,
    executable: Path,
    arguments: tuple[str, ...],
    cwd: Path,
    environment: dict[str, str],
    timeout_seconds: float,
    validate_executable: bool = False,
) -> DoctorCheck:
    """Run one explicitly located trusted tool with exact environment and bounded output."""

    executable_identity = None
    if validate_executable:
        try:
            executable_identity = inspect_trusted_executable(executable)
        except TrustedExecutableError as error:
            return DoctorCheck(
                name=name,
                passed=False,
                detail=f"unsafe trusted executable: {type(error).__name__}",
            )
    try:
        result = run_trusted_process(
            (os.fspath(executable), *arguments),
            cwd=cwd,
            env=environment,
            limits=_limits(timeout_seconds),
        )
    except (OSError, ValueError) as error:
        return DoctorCheck(
            name=name,
            passed=False,
            detail=f"probe request failed: {type(error).__name__}",
        )
    if executable_identity is not None:
        try:
            require_unchanged_trusted_executable(executable, executable_identity)
        except TrustedExecutableError as error:
            return DoctorCheck(
                name=name,
                passed=False,
                detail=f"trusted executable identity changed: {type(error).__name__}",
            )
    return DoctorCheck(
        name=name,
        passed=(result.terminal_reason is ProcessTerminalReason.EXITED and result.return_code == 0),
        detail=_command_detail(result),
    )


def _check_docker(settings: Settings) -> DoctorCheck:
    config_path: Path | None = None
    result: BoundedProcessResult | None = None
    failure: str | None = None
    try:
        config_path = Path(
            tempfile.mkdtemp(prefix=".docker-config-", dir=settings.runtime_dir)
        ).resolve(strict=True)
        os.chmod(config_path, _OWNER_DIRECTORY_MODE, follow_symlinks=False)
        client = LocalDockerClient(
            executable=settings.docker_executable,
            control_cwd=settings.runtime_dir,
            environment=(
                ("DOCKER_HOST", f"unix://{settings.docker_socket}"),
                ("DOCKER_CONFIG", os.fspath(config_path)),
            ),
        )
        result = client.invoke(
            ("version", "--format", "{{.Server.Version}}"),
            limits=_limits(settings.doctor_timeout_seconds),
        )
    except Exception as error:
        failure = f"explicit local Docker probe failed: {_exception_detail(error)}"
    finally:
        if config_path is not None:
            try:
                if any(config_path.iterdir()):
                    failure = "Docker modified its required empty isolated config directory"
                else:
                    config_path.rmdir()
            except OSError as error:
                failure = f"Docker config cleanup failed: {type(error).__name__}"

    if failure is not None:
        return DoctorCheck(name="docker", passed=False, detail=failure)
    if result is None:
        return DoctorCheck(name="docker", passed=False, detail="Docker probe produced no result")
    return DoctorCheck(
        name="docker",
        passed=(result.terminal_reason is ProcessTerminalReason.EXITED and result.return_code == 0),
        detail=_command_detail(result),
    )


def _check_runtime_directory(path: Path) -> DoctorCheck:
    created = False
    try:
        path.mkdir(mode=_OWNER_DIRECTORY_MODE, parents=True)
        created = True
    except FileExistsError:
        pass
    except OSError as error:
        return DoctorCheck(
            name="runtime directory",
            passed=False,
            detail=f"could not create owner-only runtime directory ({type(error).__name__})",
        )
    try:
        if created:
            os.chmod(path, _OWNER_DIRECTORY_MODE, follow_symlinks=False)
        metadata = path.lstat()
        if path.is_symlink() or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError("must be a real directory")
        if path.resolve(strict=True) != path:
            raise ValueError("must not traverse symlinks")
        if metadata.st_uid != os.geteuid():
            raise ValueError("must be owned by the effective user")
        if stat.S_IMODE(metadata.st_mode) != _OWNER_DIRECTORY_MODE:
            raise ValueError("must have exact mode 0700")
    except (OSError, ValueError) as error:
        return DoctorCheck(
            name="runtime directory",
            passed=False,
            detail=f"unsafe runtime directory: {error}",
        )
    return DoctorCheck(
        name="runtime directory",
        passed=True,
        detail="owner-only real directory is available",
    )


def _check_artifact_directory(path: Path) -> DoctorCheck:
    try:
        with (
            LocalArtifactStore(path, writable=True) as store,
            tempfile.NamedTemporaryFile(dir=store.root, prefix=".doctor-", delete=True),
        ):
            pass
    except ArtefactStoreBusyError:
        return DoctorCheck(
            name="artifact directory",
            passed=False,
            detail=f"{path}: writer lease is busy; another PatchProof writer is active",
        )
    except (ArtefactStoreError, OSError) as error:
        return DoctorCheck(
            name="artifact directory",
            passed=False,
            detail=f"{path}: not writable ({error})",
        )
    return DoctorCheck(
        name="artifact directory",
        passed=True,
        detail=f"{path}: writable with owner-only access",
    )


def _configuration_error_detail(error: ValidationError | ConfigurationError) -> str:
    if isinstance(error, ValidationError):
        messages = [
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors(include_input=False, include_url=False)
        ]
        return "; ".join(messages)
    return str(error)


def _skipped_check(name: str) -> DoctorCheck:
    return DoctorCheck(
        name=name,
        passed=False,
        detail="not checked because trusted configuration or runtime is invalid",
    )


def collect_doctor_checks(env_file: Path | None = None) -> list[DoctorCheck]:
    """Run non-destructive checks of required local development capabilities."""

    python_version = ".".join(str(part) for part in sys.version_info[:3])
    checks = [
        DoctorCheck(
            name="python",
            passed=sys.version_info >= (3, 12),
            detail=f"{python_version} (requires >=3.12)",
        )
    ]

    timeout_seconds = _DEFAULT_TIMEOUT_SECONDS
    settings: Settings | None = None
    try:
        settings = load_settings(env_file=env_file)
    except (ConfigurationError, ValidationError) as error:
        checks.append(
            DoctorCheck(
                name="configuration",
                passed=False,
                detail=f"validation failed: {_configuration_error_detail(error)}",
            )
        )
    else:
        timeout_seconds = settings.doctor_timeout_seconds
        checks.append(
            DoctorCheck(
                name="configuration",
                passed=True,
                detail=(
                    f"loaded explicit file {env_file}, PATCHPROOF_ environment variables, "
                    "and defaults"
                    if env_file is not None
                    else "loaded PATCHPROOF_ environment variables and defaults"
                ),
            )
        )

    if settings is None:
        checks.extend(
            (
                _skipped_check("runtime directory"),
                _skipped_check("docker"),
                _skipped_check("git"),
                _skipped_check("artifact directory"),
            )
        )
        return checks

    runtime_check = _check_runtime_directory(settings.runtime_dir)
    checks.append(runtime_check)
    if runtime_check.passed:
        checks.append(_check_docker(settings))
        checks.append(
            _run_version_command(
                name="git",
                executable=settings.git_executable,
                arguments=("--version",),
                cwd=settings.runtime_dir,
                environment={"LANG": "C", "LC_ALL": "C"},
                timeout_seconds=timeout_seconds,
                validate_executable=True,
            )
        )
    else:
        checks.extend((_skipped_check("docker"), _skipped_check("git")))
    checks.append(_check_artifact_directory(settings.artifact_dir))
    return checks
