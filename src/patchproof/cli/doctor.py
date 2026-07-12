"""Environment diagnostics used by the CLI."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from patchproof.config import ConfigurationError, load_settings

_DEFAULT_TIMEOUT_SECONDS = 5.0
_MAX_DETAIL_CHARACTERS = 2_000


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    """One environment diagnostic and its human-readable evidence."""

    name: str
    passed: bool
    detail: str


def _diagnostic_environment() -> dict[str, str]:
    """Return the small host environment needed to locate trusted development tools."""

    allowed_names = (
        "PATH",
        "HOME",
        "DOCKER_CONFIG",
        "DOCKER_CERT_PATH",
        "DOCKER_CONTEXT",
        "DOCKER_HOST",
        "DOCKER_TLS_VERIFY",
        "SystemRoot",
        "XDG_RUNTIME_DIR",
    )
    return {name: os.environ[name] for name in allowed_names if name in os.environ}


def _command_detail(completed: subprocess.CompletedProcess[str]) -> str:
    """Select and bound the most useful diagnostic output."""

    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    detail = (stdout or stderr) if completed.returncode == 0 else (stderr or stdout)
    if not detail:
        return f"exit code {completed.returncode}"
    first_line = detail.splitlines()[0]
    if len(first_line) <= _MAX_DETAIL_CHARACTERS:
        return first_line
    return f"{first_line[:_MAX_DETAIL_CHARACTERS]}… (truncated)"


def _run_version_command(command: list[str], timeout_seconds: float) -> DoctorCheck:
    executable = shutil.which(command[0])
    name = command[0]
    if executable is None:
        return DoctorCheck(name=name, passed=False, detail="executable not found on PATH")

    try:
        completed = subprocess.run(
            [executable, *command[1:]],
            check=False,
            capture_output=True,
            cwd=Path.cwd(),
            env=_diagnostic_environment(),
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return DoctorCheck(name=name, passed=False, detail=f"timed out after {timeout_seconds:g}s")
    except OSError as error:
        return DoctorCheck(name=name, passed=False, detail=f"could not execute: {error}")

    return DoctorCheck(
        name=name,
        passed=completed.returncode == 0,
        detail=_command_detail(completed),
    )


def _check_artifact_directory(path: Path) -> DoctorCheck:
    current = Path(path.anchor) if path.is_absolute() else Path.cwd()
    path_parts = path.parts[1:] if path.anchor else path.parts
    for part in path_parts:
        current /= part
        if current.is_symlink():
            return DoctorCheck(
                name="artifact directory",
                passed=False,
                detail=f"{path}: symlink component is not allowed ({current})",
            )

    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        metadata = path.lstat()
        if not stat.S_ISDIR(metadata.st_mode):
            return DoctorCheck(
                name="artifact directory",
                passed=False,
                detail=f"{path}: path is not a directory",
            )
        if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
            return DoctorCheck(
                name="artifact directory",
                passed=False,
                detail=f"{path}: directory is not owned by the current user",
            )
        mode = stat.S_IMODE(metadata.st_mode)
        if os.name == "posix" and mode & 0o7077:
            return DoctorCheck(
                name="artifact directory",
                passed=False,
                detail=f"{path}: unsafe permissions {mode:#05o}; require owner-only access",
            )
        with tempfile.NamedTemporaryFile(dir=path, prefix=".doctor-", delete=True):
            pass
    except OSError as error:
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
    artifact_check: DoctorCheck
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
        artifact_check = DoctorCheck(
            name="artifact directory",
            passed=False,
            detail="not checked because configuration is invalid",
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
        artifact_check = _check_artifact_directory(settings.artifact_dir)

    checks.extend(
        [
            _run_version_command(
                ["docker", "version", "--format", "{{.Server.Version}}"],
                timeout_seconds,
            ),
            _run_version_command(["git", "--version"], timeout_seconds),
            artifact_check,
        ]
    )
    return checks
