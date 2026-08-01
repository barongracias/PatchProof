"""Stable failure kinds for the complete verification-run lifecycle."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import field_validator

from patchproof.artifacts import ArtifactReference
from patchproof.sandbox.models import (
    GitObjectId,
    NonEmptyString,
    PersistedModel,
    SchemaVersion,
    Sha256Digest,
    UtcDateTime,
)
from patchproof.verification.original_tests import OriginalTestRunFailureKind


class VerificationRunFailureKind(StrEnum):
    """Stable infrastructure failures across invocation and original-test stages."""

    REPOSITORY_ACQUISITION_FAILED = "repository_acquisition_failed"
    PATCH_APPLICATION_FAILED = "patch_application_failed"
    WORKSPACE_MATERIALIZATION_FAILED = "workspace_materialization_failed"
    UNEXPECTED_INVOCATION_FAILURE = "unexpected_invocation_failure"
    INPUT_BINDING_MISMATCH = "input_binding_mismatch"
    UNSUPPORTED_COMMAND = "unsupported_command"
    EXECUTOR_FAILED = "executor_failed"
    CONTAINER_CLEANUP_UNVERIFIED = "container_cleanup_unverified"
    EXECUTION_WORKSPACE_CLEANUP_FAILED = "execution_workspace_cleanup_failed"
    EXECUTION_WORKSPACE_EXPORT_FAILED = "execution_workspace_export_failed"
    CONTROL_WORKSPACE_CLEANUP_FAILED = "control_workspace_cleanup_failed"
    EVIDENCE_INTEGRITY_FAILED = "evidence_integrity_failed"


class RepositoryAcquisitionFailureRecord(PersistedModel):
    """Run-bound root retaining one failed trusted repository acquisition."""

    schema_version: SchemaVersion
    record_version: Literal["repository-acquisition-failure-v1"]
    canonicalization_version: Literal["canonical-json-v1"]
    created_at: UtcDateTime
    verification_run_id: str
    task_id: NonEmptyString
    task_manifest_hash: Sha256Digest
    candidate_id: NonEmptyString
    base_commit: GitObjectId
    patch_hash: Sha256Digest
    repository_spec_hash: Sha256Digest
    acquisition_attempt_record: ArtifactReference

    @field_validator("verification_run_id")
    @classmethod
    def validate_run_id(cls, value: str) -> str:
        try:
            encoded = value.encode("utf-8") if isinstance(value, str) else b""
        except UnicodeEncodeError as error:
            raise ValueError("verification run ID must be valid UTF-8 text") from error
        if (
            not isinstance(value, str)
            or not value
            or value != value.strip()
            or len(value) > 255
            or len(encoded) > 255
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
        ):
            raise ValueError(
                "verification run ID must be trimmed, control-free UTF-8 text of at most 255 bytes"
            )
        return value


def normalize_verification_run_failure_kind(
    value: VerificationRunFailureKind | OriginalTestRunFailureKind,
) -> VerificationRunFailureKind:
    """Normalize the legacy original-test enum into the lifecycle-wide enum."""

    if isinstance(value, VerificationRunFailureKind):
        return value
    if isinstance(value, OriginalTestRunFailureKind):
        return VerificationRunFailureKind(value.value)
    raise TypeError(
        "failure_kind must be a VerificationRunFailureKind or OriginalTestRunFailureKind"
    )


__all__ = [
    "RepositoryAcquisitionFailureRecord",
    "VerificationRunFailureKind",
    "normalize_verification_run_failure_kind",
]
