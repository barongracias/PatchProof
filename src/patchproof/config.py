"""Validated PatchProof configuration."""

import os
from pathlib import Path
from typing import Self

from dotenv.parser import parse_stream
from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict, SettingsError

_ENV_PREFIX = "PATCHPROOF_"
DEFAULT_ARTIFACT_DIR = Path.home() / ".patchproof" / "artifacts"
DEFAULT_RUNTIME_DIR = Path.home() / ".patchproof" / "runtime"
DEFAULT_DOCKER_EXECUTABLE = Path("/usr/bin/docker")
DEFAULT_DOCKER_SOCKET = Path("/run/docker.sock")
DEFAULT_GIT_EXECUTABLE = Path("/usr/bin/git")


class ConfigurationError(ValueError):
    """Raised when reserved PatchProof configuration is ambiguous or misspelled."""


class EnvironmentFileError(ConfigurationError):
    """Raised when an explicitly selected dotenv file cannot be trusted."""


class Settings(BaseSettings):
    """Trusted control-plane settings loaded from explicit sources only."""

    model_config = SettingsConfigDict(
        env_prefix=_ENV_PREFIX,
        extra="forbid",
        validate_default=True,
    )

    artifact_dir: Path = Field(default_factory=lambda: DEFAULT_ARTIFACT_DIR)
    runtime_dir: Path = Field(default_factory=lambda: DEFAULT_RUNTIME_DIR)
    docker_executable: Path = Field(default_factory=lambda: DEFAULT_DOCKER_EXECUTABLE)
    docker_socket: Path = Field(default_factory=lambda: DEFAULT_DOCKER_SOCKET)
    git_executable: Path = Field(default_factory=lambda: DEFAULT_GIT_EXECUTABLE)
    doctor_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)

    @field_validator("artifact_dir", mode="before")
    @classmethod
    def validate_artifact_dir(cls, value: object) -> object:
        """Reject ambiguous or dangerously broad artefact paths."""

        if not isinstance(value, (str, Path)):
            return value
        if isinstance(value, str) and not value.strip():
            raise ValueError("artifact directory must not be empty")

        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("artifact directory must be absolute")
        if path == Path("."):
            raise ValueError("artifact directory must not be the current working directory")
        if ".." in path.parts:
            raise ValueError("artifact directory must not contain parent traversal")
        if path.anchor and path == Path(path.anchor):
            raise ValueError("artifact directory must not be a filesystem root")
        return path

    @field_validator(
        "runtime_dir",
        "docker_executable",
        "docker_socket",
        "git_executable",
        mode="before",
    )
    @classmethod
    def validate_control_path(cls, value: object) -> object:
        """Require explicit absolute paths for every trusted control-plane dependency."""

        if not isinstance(value, (str, Path)):
            return value
        if isinstance(value, str) and not value.strip():
            raise ValueError("control-plane path must not be empty")
        path = Path(value).expanduser()
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("control-plane path must be absolute and normalized")
        if path == Path(path.anchor):
            raise ValueError("control-plane path must not be a filesystem root")
        return path

    @model_validator(mode="after")
    def validate_storage_roots_are_disjoint(self) -> Self:
        """Keep persistent evidence outside every disposable runtime subtree."""

        if _is_same_or_descendant(self.artifact_dir, self.runtime_dir) or _is_same_or_descendant(
            self.runtime_dir,
            self.artifact_dir,
        ):
            raise ValueError("artifact and runtime directories must be disjoint")
        return self


def _is_same_or_descendant(path: Path, possible_parent: Path) -> bool:
    try:
        resolved_path = path.resolve(strict=False)
        resolved_parent = possible_parent.resolve(strict=False)
    except (OSError, RuntimeError) as error:
        raise ValueError("storage paths must have resolvable existing ancestors") from error
    path_parts = tuple(part.casefold() for part in resolved_path.parts)
    parent_parts = tuple(part.casefold() for part in resolved_parent.parts)
    return len(path_parts) >= len(parent_parts) and path_parts[: len(parent_parts)] == parent_parts


_KNOWN_ENVIRONMENT_NAMES = frozenset(
    f"{_ENV_PREFIX}{field_name}".upper() for field_name in Settings.model_fields
)


def _unknown_environment_names() -> list[str]:
    return sorted(
        name
        for name in os.environ
        if name.upper().startswith(_ENV_PREFIX) and name.upper() not in _KNOWN_ENVIRONMENT_NAMES
    )


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from trusted environment variables and an optional explicit file."""

    unknown_names = _unknown_environment_names()
    if unknown_names:
        joined_names = ", ".join(unknown_names)
        raise ConfigurationError(f"unknown reserved environment variables: {joined_names}")
    if env_file is not None:
        _validate_explicit_env_file(env_file)
    try:
        # BaseSettings supports this runtime source override, but its generated signature omits it.
        return Settings(_env_file=env_file, _env_file_encoding="utf-8")  # type: ignore[call-arg]
    except ValidationError as error:
        raise ConfigurationError(_settings_validation_detail(error)) from error
    except SettingsError as error:
        raise ConfigurationError("configured settings source could not be parsed") from error


def _validate_explicit_env_file(env_file: Path) -> None:
    """Reject syntax that python-dotenv would otherwise warn about and skip."""

    try:
        with env_file.open("r", encoding="utf-8") as stream:
            bindings = tuple(parse_stream(stream))
    except (OSError, UnicodeError) as error:
        raise EnvironmentFileError(
            "explicit environment file could not be read as UTF-8 text"
        ) from error

    invalid_lines = tuple(binding.original.line for binding in bindings if binding.error)
    if invalid_lines:
        displayed_lines = ", ".join(str(line) for line in invalid_lines[:5])
        suffix = " or later" if len(invalid_lines) > 5 else ""
        noun = "line" if len(invalid_lines) == 1 else "lines"
        raise EnvironmentFileError(
            f"explicit environment file has invalid dotenv syntax at {noun} "
            f"{displayed_lines}{suffix}"
        )

    valueless_lines = tuple(
        binding.original.line
        for binding in bindings
        if binding.key is not None and binding.value is None
    )
    if valueless_lines:
        raise EnvironmentFileError(
            "explicit environment file has a valueless assignment at "
            f"{_line_summary(valueless_lines)}"
        )

    first_line_by_key: dict[str, int] = {}
    duplicate_lines: list[int] = []
    for binding in bindings:
        if binding.key is None:
            continue
        normalized_key = binding.key.casefold()
        first_line = first_line_by_key.setdefault(normalized_key, binding.original.line)
        if first_line != binding.original.line:
            if first_line not in duplicate_lines:
                duplicate_lines.append(first_line)
            duplicate_lines.append(binding.original.line)
    if duplicate_lines:
        raise EnvironmentFileError(
            "explicit environment file has a duplicate key at "
            f"{_line_summary(tuple(duplicate_lines))}"
        )


def _line_summary(lines: tuple[int, ...]) -> str:
    displayed = ", ".join(str(line) for line in lines[:5])
    suffix = " or later" if len(lines) > 5 else ""
    noun = "line" if len(lines) == 1 else "lines"
    return f"{noun} {displayed}{suffix}"


def _settings_validation_detail(error: ValidationError) -> str:
    """Render bounded validation facts without raw inputs, URLs, or framework prose."""

    details: list[str] = []
    for issue in error.errors(include_input=False, include_url=False)[:3]:
        location = ".".join(str(part) for part in issue.get("loc", ())) or "settings"
        message = " ".join(str(issue.get("msg", "invalid value")).split())
        if message.casefold().startswith("value error, "):
            message = message[len("value error, ") :]
        details.append(f"{location}: {message[:180]}")
    if not details:
        return "configured settings are invalid"
    suffix = "; additional errors omitted" if error.error_count() > len(details) else ""
    return f"invalid settings: {'; '.join(details)}{suffix}"
