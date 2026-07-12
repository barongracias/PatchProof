"""Validated PatchProof configuration."""

import os
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_PREFIX = "PATCHPROOF_"
DEFAULT_ARTIFACT_DIR = Path.home() / ".patchproof" / "artifacts"


class ConfigurationError(ValueError):
    """Raised when reserved PatchProof configuration is ambiguous or misspelled."""


class Settings(BaseSettings):
    """Trusted control-plane settings loaded from explicit sources only."""

    model_config = SettingsConfigDict(
        env_prefix=_ENV_PREFIX,
        extra="forbid",
    )

    artifact_dir: Path = Field(default_factory=lambda: DEFAULT_ARTIFACT_DIR)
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
        if path == Path("."):
            raise ValueError("artifact directory must not be the current working directory")
        if ".." in path.parts:
            raise ValueError("artifact directory must not contain parent traversal")
        if path.anchor and path == Path(path.anchor):
            raise ValueError("artifact directory must not be a filesystem root")
        return path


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
    # BaseSettings supports this runtime source override, but its generated signature omits it.
    return Settings(_env_file=env_file)  # type: ignore[call-arg]
