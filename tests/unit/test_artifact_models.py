"""Tests for persisted artefact references."""

from typing import Any

import pytest
from pydantic import ValidationError

from patchproof.artifacts.models import ArtifactReference

_VALID_REFERENCE: dict[str, Any] = {
    "digest": f"sha256:{'a' * 64}",
    "byte_count": 12,
    "media_type": "text/plain; charset=utf-8",
    "producer": "sandbox.stdout/v1",
    "logical_name": "runs/run-1/stdout.log",
}


def test_artifact_reference_accepts_canonical_values() -> None:
    reference = ArtifactReference.model_validate(_VALID_REFERENCE)

    assert reference.digest == f"sha256:{'a' * 64}"
    assert reference.byte_count == 12
    assert reference.logical_name == "runs/run-1/stdout.log"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("digest", f"sha256:{'A' * 64}"),
        ("digest", "a" * 64),
        ("byte_count", -1),
        ("byte_count", True),
        ("media_type", "plain-text"),
        ("producer", "producer\nspoofed"),
    ],
)
def test_artifact_reference_rejects_invalid_fields(field: str, value: object) -> None:
    payload = {**_VALID_REFERENCE, field: value}

    with pytest.raises(ValidationError):
        ArtifactReference.model_validate(payload)


@pytest.mark.parametrize(
    "logical_name",
    [
        "",
        "/stdout.log",
        "../stdout.log",
        "logs/../stdout.log",
        "logs//stdout.log",
        "logs\\x",
        "C:/stdout.log",
    ],
)
def test_artifact_reference_rejects_unsafe_logical_names(logical_name: str) -> None:
    with pytest.raises(ValidationError, match="logical name"):
        ArtifactReference.model_validate({**_VALID_REFERENCE, "logical_name": logical_name})


def test_artifact_reference_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ArtifactReference.model_validate({**_VALID_REFERENCE, "host_path": "/tmp/output"})
