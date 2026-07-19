"""Tests for the persisted canonical JSON identity contract."""

import math

import pytest
from pydantic import BaseModel

from patchproof.serialization import (
    CanonicalizationError,
    canonical_json_bytes,
    canonical_model_digest,
    sha256_digest,
)


class ExampleRecord(BaseModel):
    """Field order deliberately differs from canonical key order."""

    zeta: int
    alpha: str
    optional: str | None = None


def test_canonical_json_sorts_keys_expands_defaults_and_uses_exact_utf8() -> None:
    record = ExampleRecord(zeta=3, alpha="café")

    canonical = canonical_json_bytes(record)

    assert canonical == '{"alpha":"café","optional":null,"zeta":3}'.encode()
    assert canonical_model_digest(record) == (
        "sha256:adae11e99aaca7569a79f166e45b9d9010de0d70798cda98bc04bb7e69383d65"
    )
    assert canonical_model_digest(record) == sha256_digest(canonical)


def test_canonical_json_rejects_non_finite_numbers() -> None:
    class FloatingRecord(BaseModel):
        value: float

    with pytest.raises(CanonicalizationError, match="not canonical-JSON serializable"):
        canonical_json_bytes(FloatingRecord(value=math.nan))


def test_canonical_json_wraps_invalid_utf8_text() -> None:
    record = ExampleRecord(zeta=3, alpha="\ud800")

    with pytest.raises(CanonicalizationError, match="not canonical-JSON serializable"):
        canonical_json_bytes(record)
