"""Versioned canonical serialization and content-digest helpers."""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel

CANONICAL_JSON_VERSION = "canonical-json-v1"


class CanonicalizationError(ValueError):
    """Raised when a model cannot be represented as canonical JSON."""


def sha256_digest(data: bytes) -> str:
    """Return the repository-wide lowercase SHA-256 digest representation."""

    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def canonical_json_bytes(model: BaseModel) -> bytes:
    """Serialize a validated model using PatchProof canonical JSON version 1.

    Version 1 uses Pydantic's JSON-compatible representation followed by UTF-8
    JSON with sorted keys, no insignificant whitespace, and no non-finite floats.
    Storage locations and other derived values must be kept outside the model
    passed to this function when they are not part of semantic identity.
    """

    try:
        payload = model.model_dump(mode="json", by_alias=True, exclude_none=False)
        text = json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        canonical_bytes = text.encode("utf-8")
    except (TypeError, ValueError) as error:
        raise CanonicalizationError(f"model is not canonical-JSON serializable: {error}") from error
    return canonical_bytes


def canonical_model_digest(model: BaseModel) -> str:
    """Hash a validated model's versioned canonical JSON bytes."""

    return sha256_digest(canonical_json_bytes(model))
