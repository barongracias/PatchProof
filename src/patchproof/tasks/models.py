"""Strict, immutable models for PatchProof task inputs.

These models validate verifier-visible metadata only. They do not load files,
acquire repositories, apply patches, or calculate semantic record hashes.
"""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timedelta
from typing import Annotated, ClassVar, Literal, Self
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from patchproof.artifacts import ArtifactReference
from patchproof.sandbox.image_reference import (
    ImageReferenceError,
    validate_digest_pinned_image_reference,
)

CURRENT_SCHEMA_VERSION = "1"

SchemaVersion = Literal["1"]
VcsType = Literal["git"]
PatchFormat = Literal["unified_diff"]
ProducerType = Literal["agent", "human", "imported", "synthetic"]

_GIT_OBJECT_ID_PATTERN = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SHA256_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}\Z")
_PYTHON_VERSION_PATTERN = re.compile(r"3\.12(?:\.\d+)?\Z")
_WINDOWS_DRIVE_PATTERN = re.compile(r"[A-Za-z]:")
_TASK_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*\Z")
_MAX_TASK_ID_LENGTH = 255
_SECRET_OPTION_PATTERN = re.compile(
    r"(?:^|[=,\s])--(?:access[-_]?key|api[-_]?key|auth|authorization|credential|password|secret|token)"
    r"(?:=|$)",
    re.IGNORECASE,
)
_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?:^|[=,\s?&#;])(?:[A-Z0-9_]*_)?"
    r"(?:ACCESS_KEY|API_KEY|AUTHORIZATION|CREDENTIAL|PASSWORD|SECRET|TOKEN)=",
    re.IGNORECASE,
)
_SECRET_HEADER_PATTERN = re.compile(
    r"(?:^|[=,\s])(?:-H)?"
    r"(?:proxy-authorization|authorization|x-api-key|api-key|x-auth-token)\s*:",
    re.IGNORECASE,
)
_URL_START_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


def _validate_non_blank(value: str) -> str:
    if "\x00" in value:
        raise ValueError("must not contain NUL bytes")
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _validate_git_object_id(value: str) -> str:
    if _GIT_OBJECT_ID_PATTERN.fullmatch(value) is None:
        raise ValueError("must be a lowercase full 40- or 64-character Git object ID")
    return value


def _validate_task_id(value: str) -> str:
    if len(value) > _MAX_TASK_ID_LENGTH or _TASK_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(
            "must be a safe dataset-qualified identifier of at most 255 ASCII characters"
        )
    return value


def _validate_sha256_digest(value: str) -> str:
    if _SHA256_DIGEST_PATTERN.fullmatch(value) is None:
        raise ValueError("must have the form sha256:<64 lowercase hexadecimal characters>")
    return value


def _validate_utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("must be timezone-aware")
    if value.utcoffset() != timedelta(0):
        raise ValueError("must use UTC")
    return value


def _validate_repository_url(value: str) -> str:
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127 for character in value
    ):
        raise ValueError("must not contain whitespace or control characters")
    if "\\" in value:
        raise ValueError("must use URL separators")

    parsed = urlsplit(value)
    if parsed.scheme != "https":
        raise ValueError("must use HTTPS")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("must not contain credentials")
    if parsed.hostname is None:
        raise ValueError("must include a hostname")
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise ValueError("must not identify a local host")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise ValueError("must not identify a non-public IP address")
    if parsed.query or parsed.fragment:
        raise ValueError("must not contain a query or fragment")
    if parsed.path in {"", "/"}:
        raise ValueError("must identify a repository path")

    try:
        _ = parsed.port
    except ValueError as error:
        raise ValueError("contains an invalid port") from error
    return value


def _validate_logical_relative_path(value: str) -> str:
    if value == ".":
        return value
    if not value:
        raise ValueError("must not be empty; use '.' for the logical root")
    if "\x00" in value or any(ord(character) < 32 for character in value):
        raise ValueError("must not contain control characters")
    if value.startswith("/") or value.startswith("\\"):
        raise ValueError("must be relative")
    if "\\" in value:
        raise ValueError("must use POSIX separators")
    if _WINDOWS_DRIVE_PATTERN.fullmatch(value.split("/", maxsplit=1)[0]) is not None:
        raise ValueError("must not contain a Windows drive prefix")

    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("must be a normalized logical relative path")
    return value


def _validate_environment_image(value: str) -> str:
    try:
        return validate_digest_pinned_image_reference(value)
    except ImageReferenceError as error:
        raise ValueError(str(error)) from error


def _validate_python_version(value: str) -> str:
    if _PYTHON_VERSION_PATTERN.fullmatch(value) is None:
        raise ValueError("must identify Python 3.12, optionally with an exact patch version")
    return value


NonBlankStr = Annotated[str, AfterValidator(_validate_non_blank)]
GitObjectId = Annotated[str, AfterValidator(_validate_git_object_id)]
TaskId = Annotated[str, AfterValidator(_validate_task_id)]
Sha256Digest = Annotated[str, AfterValidator(_validate_sha256_digest)]
UtcDatetime = Annotated[datetime, AfterValidator(_validate_utc_datetime)]
RepositoryUrl = Annotated[str, AfterValidator(_validate_repository_url)]
LogicalRelativePath = Annotated[str, AfterValidator(_validate_logical_relative_path)]
EnvironmentImage = Annotated[str, AfterValidator(_validate_environment_image)]
PythonVersion = Annotated[str, AfterValidator(_validate_python_version)]
PositiveInt = Annotated[int, Field(gt=0)]


class _TaskInputModel(BaseModel):
    """Common trust-boundary policy for immutable task input records."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class SourceProvenance(_TaskInputModel):
    """Origin and import metadata retained for an input record."""

    source_name: NonBlankStr
    source_record_id: NonBlankStr
    imported_at: UtcDatetime
    importer_version: NonBlankStr
    upstream_license: NonBlankStr | None = None
    usage_note: NonBlankStr | None = None


class IssueComment(_TaskInputModel):
    """Verbatim issue comment with its upstream identity and timestamp."""

    source_id: NonBlankStr
    body: NonBlankStr
    recorded_at: UtcDatetime
    author_label: NonBlankStr | None = None


class IssueSpec(_TaskInputModel):
    """Verifier-visible issue text and its upstream identity."""

    description: NonBlankStr
    source_type: NonBlankStr
    source_id: NonBlankStr
    comments: tuple[IssueComment, ...] = ()


class TestCommand(_TaskInputModel):
    """One shell-free command invocation relative to the repository checkout."""

    __test__: ClassVar[bool] = False

    argv: tuple[str, ...]
    working_directory: LogicalRelativePath

    @field_validator("argv")
    @classmethod
    def validate_argv(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("must contain at least one argument")
        if not value[0].strip():
            raise ValueError("executable must not be blank")
        if any("\x00" in argument for argument in value):
            raise ValueError("arguments must not contain NUL bytes")
        if any(
            any(ord(character) < 32 or ord(character) == 127 for character in argument)
            for argument in value
        ):
            raise ValueError("arguments must not contain control characters")
        if any(_argument_may_embed_secret(argument) for argument in value):
            raise ValueError(
                "arguments must not embed credentials or secret-bearing options; "
                "task manifests are persisted verbatim"
            )
        return value


def _argument_may_embed_secret(argument: str) -> bool:
    if (
        _SECRET_OPTION_PATTERN.search(argument) is not None
        or _SECRET_ASSIGNMENT_PATTERN.search(argument) is not None
        or _SECRET_HEADER_PATTERN.search(argument) is not None
    ):
        return True
    for match in _URL_START_PATTERN.finditer(argument):
        candidate = argument[match.start() :]
        try:
            parsed = urlsplit(candidate)
            _ = parsed.port
        except ValueError:
            return True
        if parsed.username is not None or parsed.password is not None:
            return True
    return False


class RepositorySpec(_TaskInputModel):
    """Immutable coordinates and approved environment for one repository state."""

    schema_version: SchemaVersion
    repository_url: RepositoryUrl
    base_commit: GitObjectId
    vcs_type: VcsType
    checkout_subdirectory: LogicalRelativePath
    python_version: PythonVersion
    environment_image: EnvironmentImage


class TaskManifest(_TaskInputModel):
    """One reproducible issue, repository state, and baseline command set."""

    schema_version: SchemaVersion
    task_id: TaskId
    revision: PositiveInt = 1
    title: NonBlankStr
    issue: IssueSpec
    repository: RepositorySpec
    original_test_commands: tuple[TestCommand, ...]
    source_provenance: SourceProvenance
    relevant_test_selectors: tuple[NonBlankStr, ...] = ()
    tags: tuple[NonBlankStr, ...] = ()
    difficulty_stratum: NonBlankStr | None = None
    selection_stratum: NonBlankStr | None = None
    redistribution_constraints: NonBlankStr | None = None
    curator_notes: NonBlankStr | None = None

    @field_validator("original_test_commands")
    @classmethod
    def validate_original_test_commands(
        cls, value: tuple[TestCommand, ...]
    ) -> tuple[TestCommand, ...]:
        if not value:
            raise ValueError("must contain at least one test command")
        return value


class PatchCandidate(_TaskInputModel):
    """Exact candidate patch metadata bound to an immutable task revision."""

    schema_version: SchemaVersion
    candidate_id: NonBlankStr
    task_id: TaskId
    task_manifest_hash: Sha256Digest
    base_commit: GitObjectId
    patch_artefact: ArtifactReference
    patch_format: PatchFormat
    patch_hash: Sha256Digest
    producer_type: ProducerType
    recorded_at: UtcDatetime
    source_provenance: SourceProvenance
    agent_run_id: NonBlankStr | None = None
    external_submission_id: NonBlankStr | None = None
    author_label: NonBlankStr | None = None
    parent_candidate_id: NonBlankStr | None = None
    declared_message: NonBlankStr | None = None

    @model_validator(mode="after")
    def patch_hash_matches_artefact(self) -> Self:
        if self.patch_hash != self.patch_artefact.digest:
            raise ValueError(
                "patch_hash must equal patch_artefact.digest for the exact patch bytes"
            )
        return self


__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "IssueComment",
    "IssueSpec",
    "PatchCandidate",
    "RepositorySpec",
    "SourceProvenance",
    "TaskManifest",
    "TestCommand",
]
