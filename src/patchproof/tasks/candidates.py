"""Safe local ingestion for exact patch-candidate bytes.

Once a stable byte snapshot has been read, candidate identity and canonical record
serialization are deterministic.  Reading a caller-controlled mutable filesystem
path is an acquisition step, however, and is guarded against races rather than
claimed to be deterministic.
"""

from __future__ import annotations

import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from patchproof.artifacts import ArtefactStoreError, ArtifactReference, LocalArtifactStore
from patchproof.serialization import canonical_json_bytes, sha256_digest
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.tasks.models import PatchCandidate, SourceProvenance

MAX_PATCH_BYTES = 16 * 1024 * 1024

_CANDIDATE_ID_VERSION: Literal["patch-candidate-identity-v1"] = "patch-candidate-identity-v1"
_CANDIDATE_ID_PREFIX = "candidate-v1-"
_PATCH_FORMAT: Literal["unified_diff"] = "unified_diff"
_INGESTION_COMPONENT = "patchproof.patch-candidate-ingestion@1"
_READ_CHUNK_BYTES = 64 * 1024


class CandidateIngestionError(ValueError):
    """Raised when patch bytes cannot be safely ingested as a candidate."""


class _CandidateIdentityV1(BaseModel):
    """Versioned semantic preimage for deterministic candidate IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    identity_version: Literal["patch-candidate-identity-v1"] = _CANDIDATE_ID_VERSION
    task_id: str
    task_manifest_hash: str
    base_commit: str
    patch_hash: str
    patch_format: Literal["unified_diff"] = _PATCH_FORMAT


@dataclass(frozen=True, slots=True)
class IngestedPatchCandidate:
    """A validated candidate and its persisted canonical metadata record."""

    candidate: PatchCandidate
    candidate_record: ArtifactReference


def ingest_patch_candidate(
    path: Path,
    *,
    task: LoadedTaskManifest,
    store: LocalArtifactStore,
    recorded_at: datetime,
    importer_version: str,
    max_bytes: int = MAX_PATCH_BYTES,
) -> IngestedPatchCandidate:
    """Safely ingest exact local patch bytes and persist their candidate record.

    The local source path is used only to acquire one stable byte snapshot. That
    filesystem acquisition is not itself a reproducibility claim. Persisted
    provenance names this versioned ingestion component, while candidate identity
    and logical artefact names are derived deterministically from immutable content
    identity and do not disclose the caller's filesystem layout.
    """

    if not isinstance(task, LoadedTaskManifest):
        raise TypeError("task must be a LoadedTaskManifest")
    if not isinstance(store, LocalArtifactStore):
        raise TypeError("store must be a LocalArtifactStore")
    if not isinstance(path, Path):
        raise TypeError("path must be a pathlib.Path")
    _validate_max_bytes(max_bytes)
    _validate_task_identity(task)
    operation = ExitStack()
    try:
        operation.enter_context(store.writer_operation())
    except ArtefactStoreError as error:
        raise CandidateIngestionError(
            "patch candidate ingestion requires active artefact-root writer authority"
        ) from error
    with operation:
        return _ingest_with_writer(
            path,
            task=task,
            store=store,
            recorded_at=recorded_at,
            importer_version=importer_version,
            max_bytes=max_bytes,
        )


def _ingest_with_writer(
    path: Path,
    *,
    task: LoadedTaskManifest,
    store: LocalArtifactStore,
    recorded_at: datetime,
    importer_version: str,
    max_bytes: int,
) -> IngestedPatchCandidate:

    patch_bytes = _read_bounded_regular_file(path, max_bytes=max_bytes)
    patch_hash = sha256_digest(patch_bytes)
    candidate_id = _candidate_id(task=task, patch_hash=patch_hash)
    candidate_key = candidate_id.removeprefix(_CANDIDATE_ID_PREFIX)

    try:
        provenance = SourceProvenance(
            source_name=_INGESTION_COMPONENT,
            source_record_id=candidate_id,
            imported_at=recorded_at,
            importer_version=importer_version,
        )
    except (TypeError, ValueError) as error:
        raise CandidateIngestionError("patch candidate import metadata is invalid") from error

    try:
        patch_artefact = store.put(
            patch_bytes,
            media_type="text/x-diff",
            producer=_INGESTION_COMPONENT,
            logical_name=f"candidates/{candidate_key}/submitted.patch",
        )
        candidate = PatchCandidate(
            schema_version="1",
            candidate_id=candidate_id,
            task_id=task.manifest.task_id,
            task_manifest_hash=task.manifest_hash,
            base_commit=task.manifest.repository.base_commit,
            patch_artefact=patch_artefact,
            patch_format=_PATCH_FORMAT,
            patch_hash=patch_hash,
            producer_type="imported",
            recorded_at=recorded_at,
            source_provenance=provenance,
        )
        candidate_record = store.put(
            canonical_json_bytes(candidate),
            media_type="application/json",
            producer=_INGESTION_COMPONENT,
            logical_name=f"candidates/{candidate_key}/candidate.json",
        )
    except ArtefactStoreError as error:
        raise CandidateIngestionError("could not persist patch candidate evidence") from error
    except (TypeError, ValueError) as error:
        raise CandidateIngestionError("patch candidate metadata is invalid") from error

    return IngestedPatchCandidate(candidate=candidate, candidate_record=candidate_record)


def _candidate_id(*, task: LoadedTaskManifest, patch_hash: str) -> str:
    identity = _CandidateIdentityV1(
        task_id=task.manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=task.manifest.repository.base_commit,
        patch_hash=patch_hash,
    )
    digest = sha256_digest(canonical_json_bytes(identity)).removeprefix("sha256:")
    return f"{_CANDIDATE_ID_PREFIX}{digest}"


def _validate_task_identity(task: LoadedTaskManifest) -> None:
    canonical_bytes = canonical_json_bytes(task.manifest)
    if task.canonical_bytes != canonical_bytes or task.manifest_hash != sha256_digest(
        canonical_bytes
    ):
        raise CandidateIngestionError("task manifest identity is inconsistent")


def _validate_max_bytes(max_bytes: int) -> None:
    if (
        isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or max_bytes <= 0
        or max_bytes > MAX_PATCH_BYTES
    ):
        raise ValueError(f"max_bytes must be an integer between 1 and {MAX_PATCH_BYTES}")


def _read_bounded_regular_file(path: Path, *, max_bytes: int) -> bytes:
    """Read one stable regular file without following its final symlink."""

    try:
        before_open = path.lstat()
    except OSError as error:
        raise CandidateIngestionError(f"{path}: cannot inspect patch: {error}") from error
    if stat.S_ISLNK(before_open.st_mode):
        raise CandidateIngestionError(f"{path}: patch must not be a symlink")
    if not stat.S_ISREG(before_open.st_mode):
        raise CandidateIngestionError(f"{path}: patch must be a regular file")
    if before_open.st_size > max_bytes:
        raise CandidateIngestionError(
            f"{path}: patch is {before_open.st_size} bytes; limit is {max_bytes} bytes"
        )

    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise CandidateIngestionError(f"{path}: cannot safely open patch: {error}") from error

    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise CandidateIngestionError(f"{path}: patch must be a regular file")
        if (opened.st_dev, opened.st_ino) != (before_open.st_dev, before_open.st_ino):
            raise CandidateIngestionError(f"{path}: patch changed while it was being opened")
        if opened.st_size > max_bytes:
            raise CandidateIngestionError(
                f"{path}: patch is {opened.st_size} bytes; limit is {max_bytes} bytes"
            )

        chunks: list[bytes] = []
        byte_count = 0
        while byte_count <= max_bytes:
            chunk = os.read(descriptor, min(_READ_CHUNK_BYTES, max_bytes + 1 - byte_count))
            if not chunk:
                break
            chunks.append(chunk)
            byte_count += len(chunk)
        if byte_count > max_bytes:
            raise CandidateIngestionError(f"{path}: patch exceeds the {max_bytes}-byte limit")

        after_read = os.fstat(descriptor)
        current = path.lstat()
        stable_fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(opened, field) != getattr(after_read, field) for field in stable_fields):
            raise CandidateIngestionError(f"{path}: patch changed while it was being read")
        if byte_count != after_read.st_size:
            raise CandidateIngestionError(f"{path}: could not read the exact patch bytes")
        if stat.S_ISLNK(current.st_mode) or any(
            getattr(after_read, field) != getattr(current, field) for field in stable_fields
        ):
            raise CandidateIngestionError(f"{path}: patch path changed while it was being read")
        return b"".join(chunks)
    except CandidateIngestionError:
        raise
    except OSError as error:
        raise CandidateIngestionError(f"{path}: cannot read patch: {error}") from error
    finally:
        os.close(descriptor)


__all__ = [
    "MAX_PATCH_BYTES",
    "CandidateIngestionError",
    "IngestedPatchCandidate",
    "ingest_patch_candidate",
]
