"""Validated records for persisted artefacts."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

Sha256Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
ByteCount = Annotated[int, Field(ge=0)]

_MEDIA_TYPE_PATTERN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+/[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")
_MAX_TEXT_FIELD_LENGTH = 255
_MAX_LOGICAL_NAME_LENGTH = 1_024


class ArtifactReference(BaseModel):
    """An immutable, provenance-bearing reference to exact artefact bytes."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    digest: Sha256Digest
    byte_count: ByteCount
    media_type: str
    producer: str
    logical_name: str

    @field_validator("media_type")
    @classmethod
    def validate_media_type(cls, value: str) -> str:
        """Require a bounded MIME type without control characters."""

        if not value or value != value.strip() or len(value) > _MAX_TEXT_FIELD_LENGTH:
            raise ValueError(
                "media type must be a non-empty, trimmed value of at most 255 characters"
            )
        if _contains_control_character(value):
            raise ValueError("media type must not contain control characters")
        base_type = value.split(";", maxsplit=1)[0].strip()
        if _MEDIA_TYPE_PATTERN.fullmatch(base_type) is None:
            raise ValueError("media type must begin with a valid type/subtype")
        return value

    @field_validator("producer")
    @classmethod
    def validate_producer(cls, value: str) -> str:
        """Require a bounded, display-safe producer identifier."""

        if not value or value != value.strip() or len(value) > _MAX_TEXT_FIELD_LENGTH:
            raise ValueError(
                "producer must be a non-empty, trimmed value of at most 255 characters"
            )
        if _contains_control_character(value):
            raise ValueError("producer must not contain control characters")
        return value

    @field_validator("logical_name")
    @classmethod
    def validate_logical_name(cls, value: str) -> str:
        """Accept only canonical relative POSIX paths suitable for metadata."""

        if not value or len(value) > _MAX_LOGICAL_NAME_LENGTH:
            raise ValueError("logical name must contain between 1 and 1024 characters")
        if _contains_control_character(value):
            raise ValueError("logical name must not contain control characters")
        if "\\" in value:
            raise ValueError("logical name must use POSIX '/' separators")
        if _WINDOWS_DRIVE_PATTERN.match(value) is not None:
            raise ValueError("logical name must not contain a Windows drive prefix")

        logical_path = PurePosixPath(value)
        if logical_path.is_absolute():
            raise ValueError("logical name must be relative")
        if any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("logical name must not contain empty, current, or parent segments")
        if logical_path.as_posix() != value:
            raise ValueError("logical name must be a canonical POSIX path")
        return value


def _contains_control_character(value: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in value)
