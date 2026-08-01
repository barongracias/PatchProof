"""Shared private errors for durable verification-run persistence."""


class VerificationRunStoreError(RuntimeError):
    """Raised when durable run state is invalid, conflicting, or unsafe."""


class VerificationRunNotFoundError(VerificationRunStoreError):
    """Raised when a valid run ID has no durable start anchor."""
