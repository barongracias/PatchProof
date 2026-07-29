"""Shared conservative validation for immutable OCI image references."""

from __future__ import annotations

import re

_IMAGE_NAME_COMPONENT = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
_DIGEST_PINNED_IMAGE = re.compile(
    rf"^{_IMAGE_NAME_COMPONENT}(?::[0-9]{{1,5}})?"
    rf"(?:/{_IMAGE_NAME_COMPONENT})*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"@sha256:[0-9a-f]{64}$"
)
_MAX_IMAGE_REFERENCE_CHARACTERS = 512


class ImageReferenceError(ValueError):
    """Raised when an image reference falls outside PatchProof's safe grammar."""


def validate_digest_pinned_image_reference(image: str) -> str:
    """Validate one conservative OCI named reference with an exact sha256 digest.

    The intentionally narrow grammar excludes URL syntax, option-like or absolute
    values, uppercase repository names, IPv6 registry literals, and invalid ports.
    """

    if not isinstance(image, str):
        raise ImageReferenceError("image must be a string")
    if not image or len(image) > _MAX_IMAGE_REFERENCE_CHARACTERS:
        raise ImageReferenceError("image must be a bounded named reference pinned by sha256 digest")
    try:
        image.encode("ascii")
    except UnicodeEncodeError as error:
        raise ImageReferenceError("image reference must contain only ASCII characters") from error
    if _DIGEST_PINNED_IMAGE.fullmatch(image) is None:
        raise ImageReferenceError("image must be a named reference pinned by sha256 digest")

    named_reference = image.partition("@sha256:")[0]
    if "/" in named_reference:
        registry = named_reference.split("/", 1)[0]
        if ":" in registry:
            port = int(registry.rsplit(":", 1)[1])
            if port == 0 or port > 65_535:
                raise ImageReferenceError("image registry port is outside the valid range")
    return image


__all__ = ["ImageReferenceError", "validate_digest_pinned_image_reference"]
