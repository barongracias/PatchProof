"""Tests for bounded ingestion and deterministic post-snapshot candidate identity."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

import patchproof.tasks.candidates as candidate_ingestion
from patchproof.artifacts import ArtefactStoreError, ArtifactReference, LocalArtifactStore
from patchproof.serialization import canonical_json_bytes
from patchproof.tasks import (
    MAX_PATCH_BYTES,
    CandidateIngestionError,
    PatchCandidate,
    ingest_patch_candidate,
    parse_task_manifest,
)
from patchproof.tasks.loader import LoadedTaskManifest

COMMIT = "a" * 40
IMAGE_DIGEST = "b" * 64
PATCH_BYTES = (
    b"diff --git a/value.py b/value.py\n--- a/value.py\n+++ b/value.py\n@@ -1 +1 @@\n-old\n+new\n"
)
NOW = datetime(2026, 8, 1, 10, 30, tzinfo=UTC)
INGESTION_COMPONENT = "patchproof.patch-candidate-ingestion@1"


def _task(*, task_id: str = "fixture/candidate-ingestion") -> LoadedTaskManifest:
    payload = {
        "schema_version": "1",
        "task_id": task_id,
        "revision": 1,
        "title": "Ingest an exact candidate",
        "issue": {
            "description": "Change the value.",
            "source_type": "fixture",
            "source_id": "issue-1",
        },
        "repository": {
            "schema_version": "1",
            "repository_url": "https://github.com/example/project.git",
            "base_commit": COMMIT,
            "vcs_type": "git",
            "checkout_subdirectory": ".",
            "python_version": "3.12",
            "environment_image": f"ghcr.io/patchproof/python:3.12@sha256:{IMAGE_DIGEST}",
        },
        "original_test_commands": [{"argv": ["pytest", "-q"], "working_directory": "."}],
        "source_provenance": {
            "source_name": "patchproof-fixtures",
            "source_record_id": "candidate-ingestion",
            "imported_at": "2026-08-01T10:00:00Z",
            "importer_version": "fixture-importer@1",
        },
    }
    return parse_task_manifest(json.dumps(payload).encode(), source_format="json")


def _write_patch(path: Path, data: bytes = PATCH_BYTES) -> Path:
    path.write_bytes(data)
    return path


def test_read_only_store_is_rejected_before_candidate_source_is_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    patch_path = _write_patch(tmp_path / "private-source.patch")
    root = tmp_path / "artifacts"
    writable = LocalArtifactStore(root, writable=True)
    writable.close()
    store = LocalArtifactStore(root, writable=False)
    read_calls = 0

    def unexpected_read(path: Path, *, max_bytes: int) -> bytes:
        nonlocal read_calls
        del path, max_bytes
        read_calls += 1
        return PATCH_BYTES

    monkeypatch.setattr(candidate_ingestion, "_read_bounded_regular_file", unexpected_read)

    with pytest.raises(CandidateIngestionError, match=r"requires active.*writer authority"):
        ingest_patch_candidate(
            patch_path,
            task=_task(),
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )

    assert read_calls == 0
    assert not tuple((root / "blobs").iterdir())


def test_ingestion_persists_exact_patch_and_canonical_candidate_record(tmp_path: Path) -> None:
    patch_path = _write_patch(tmp_path / "submitted.patch")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    task = _task()

    ingested = ingest_patch_candidate(
        patch_path,
        task=task,
        store=store,
        recorded_at=NOW,
        importer_version="patchproof@0.1.0",
    )

    candidate = ingested.candidate
    assert candidate.candidate_id == (
        "candidate-v1-93f15d2e2c62bbd86f07d7eb505721aa15428c005c53fe202762ebc1971d6cae"
    )
    assert re.fullmatch(r"candidate-v1-[0-9a-f]{64}", candidate.candidate_id)
    assert candidate.task_id == task.manifest.task_id
    assert candidate.task_manifest_hash == task.manifest_hash
    assert candidate.base_commit == COMMIT
    assert candidate.patch_format == "unified_diff"
    assert candidate.patch_hash == candidate.patch_artefact.digest
    assert candidate.producer_type == "imported"
    assert candidate.recorded_at == NOW
    assert candidate.source_provenance.source_name == INGESTION_COMPONENT
    assert candidate.source_provenance.source_record_id == candidate.candidate_id
    assert candidate.source_provenance.imported_at == NOW
    assert candidate.source_provenance.importer_version == "patchproof@0.1.0"
    assert candidate.patch_artefact.producer == INGESTION_COMPONENT
    assert ingested.candidate_record.producer == INGESTION_COMPONENT
    assert store.read(candidate.patch_artefact, max_bytes=MAX_PATCH_BYTES) == PATCH_BYTES

    record_bytes = store.read(ingested.candidate_record, max_bytes=64 * 1024)
    assert record_bytes == canonical_json_bytes(candidate)
    assert PatchCandidate.model_validate_json(record_bytes) == candidate


def test_stable_snapshots_have_deterministic_identity_and_canonical_records(
    tmp_path: Path,
) -> None:
    first_path = _write_patch(tmp_path / "first.patch")
    second_path = _write_patch(tmp_path / "renamed.patch")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    task = _task()

    first = ingest_patch_candidate(
        first_path,
        task=task,
        store=store,
        recorded_at=NOW,
        importer_version="patchproof@0.1.0",
    )
    replayed = ingest_patch_candidate(
        second_path,
        task=task,
        store=store,
        recorded_at=NOW,
        importer_version="patchproof@0.1.0",
    )
    changed_provenance = ingest_patch_candidate(
        second_path,
        task=task,
        store=store,
        recorded_at=datetime(2026, 8, 1, 11, tzinfo=UTC),
        importer_version="patchproof@0.2.0",
    )

    # Filesystem reads acquire stable snapshots rather than promising that a
    # mutable path will always contain these bytes. Once equal bytes and metadata
    # have been acquired, identity and canonical serialization are deterministic.
    assert replayed.candidate == first.candidate
    assert replayed.candidate_record.digest == first.candidate_record.digest
    assert changed_provenance.candidate.candidate_id == first.candidate.candidate_id
    assert changed_provenance.candidate.patch_hash == first.candidate.patch_hash
    # Acquisition time/importer provenance remain part of the canonical record.
    assert changed_provenance.candidate_record.digest != first.candidate_record.digest


def test_candidate_identity_changes_with_exact_patch_or_task_identity(tmp_path: Path) -> None:
    first_path = _write_patch(tmp_path / "first.patch")
    second_path = _write_patch(tmp_path / "second.patch", PATCH_BYTES + b"# exact-byte-change\n")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)

    first = ingest_patch_candidate(
        first_path,
        task=_task(),
        store=store,
        recorded_at=NOW,
        importer_version="patchproof@0.1.0",
    )
    changed_patch = ingest_patch_candidate(
        second_path,
        task=_task(),
        store=store,
        recorded_at=NOW,
        importer_version="patchproof@0.1.0",
    )
    changed_task = ingest_patch_candidate(
        first_path,
        task=_task(task_id="fixture/other-task"),
        store=store,
        recorded_at=NOW,
        importer_version="patchproof@0.1.0",
    )

    assert changed_patch.candidate.candidate_id != first.candidate.candidate_id
    assert changed_task.candidate.candidate_id != first.candidate.candidate_id


def test_persisted_candidate_metadata_never_contains_the_local_source_path(tmp_path: Path) -> None:
    patch_path = _write_patch(tmp_path / "private-worktree-secret-name.patch")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)

    ingested = ingest_patch_candidate(
        patch_path,
        task=_task(),
        store=store,
        recorded_at=NOW,
        importer_version="patchproof@0.1.0",
    )

    record_bytes = store.read(ingested.candidate_record, max_bytes=64 * 1024)
    assert str(patch_path).encode() not in record_bytes
    assert patch_path.name.encode() not in record_bytes
    assert patch_path.name not in ingested.candidate.patch_artefact.logical_name
    assert patch_path.name not in ingested.candidate_record.logical_name


def test_ingestion_rejects_symlinks_non_regular_files_and_missing_files(tmp_path: Path) -> None:
    target = _write_patch(tmp_path / "target.patch")
    symlink = tmp_path / "candidate.patch"
    symlink.symlink_to(target)
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    task = _task()

    with pytest.raises(CandidateIngestionError, match="must not be a symlink"):
        ingest_patch_candidate(
            symlink,
            task=task,
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )
    with pytest.raises(CandidateIngestionError, match="must be a regular file"):
        ingest_patch_candidate(
            tmp_path,
            task=task,
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )
    with pytest.raises(CandidateIngestionError, match="cannot inspect patch"):
        ingest_patch_candidate(
            tmp_path / "missing.patch",
            task=task,
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )


def test_ingestion_bounds_patch_bytes_before_and_during_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    oversized = _write_patch(tmp_path / "oversized.patch", b"x" * 9)
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    task = _task()
    with pytest.raises(CandidateIngestionError, match="limit is 8 bytes"):
        ingest_patch_candidate(
            oversized,
            task=task,
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
            max_bytes=8,
        )

    patch_path = _write_patch(tmp_path / "growing.patch", b"12345678")
    original_read = os.read
    read_count = 0

    def append_during_read(descriptor: int, size: int) -> bytes:
        nonlocal read_count
        chunk = original_read(descriptor, size)
        read_count += 1
        if read_count == 1:
            with patch_path.open("ab") as stream:
                stream.write(b"9")
        return chunk

    monkeypatch.setattr("patchproof.tasks.candidates.os.read", append_during_read)
    with pytest.raises(CandidateIngestionError, match="exceeds the 8-byte limit"):
        ingest_patch_candidate(
            patch_path,
            task=task,
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
            max_bytes=8,
        )


def test_ingestion_rejects_a_file_changed_while_reading(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    patch_path = _write_patch(tmp_path / "changing.patch")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    original_read = os.read
    changed = False

    def mutate_during_read(descriptor: int, size: int) -> bytes:
        nonlocal changed
        chunk = original_read(descriptor, size)
        if not changed:
            changed = True
            replacement = PATCH_BYTES.replace(b"+new", b"+NEW")
            assert len(replacement) == len(PATCH_BYTES)
            patch_path.write_bytes(replacement)
        return chunk

    monkeypatch.setattr("patchproof.tasks.candidates.os.read", mutate_during_read)
    with pytest.raises(CandidateIngestionError, match="changed while it was being read"):
        ingest_patch_candidate(
            patch_path,
            task=_task(),
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )


@pytest.mark.skipif(
    not hasattr(os, "O_NONBLOCK") or not hasattr(os, "mkfifo"),
    reason="requires POSIX non-blocking FIFO support",
)
def test_file_type_swap_cannot_block_patch_open(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    patch_path = _write_patch(tmp_path / "candidate.patch")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    original_open = os.open

    def swap_to_fifo(path: Path, flags: int) -> int:
        patch_path.unlink()
        os.mkfifo(patch_path)
        return original_open(path, flags)

    monkeypatch.setattr("patchproof.tasks.candidates.os.open", swap_to_fifo)
    with pytest.raises(CandidateIngestionError, match="regular file"):
        ingest_patch_candidate(
            patch_path,
            task=_task(),
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )


@pytest.mark.parametrize("max_bytes", [True, 0, -1, MAX_PATCH_BYTES + 1])
def test_maximum_patch_size_is_positive_and_cannot_exceed_the_global_limit(
    tmp_path: Path,
    max_bytes: int,
) -> None:
    patch_path = _write_patch(tmp_path / "candidate.patch")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)

    with pytest.raises(ValueError, match="max_bytes must be an integer between"):
        ingest_patch_candidate(
            patch_path,
            task=_task(),
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
            max_bytes=max_bytes,
        )


def test_ingestion_rejects_inconsistent_task_identity(tmp_path: Path) -> None:
    patch_path = _write_patch(tmp_path / "candidate.patch")
    task = _task()
    forged = LoadedTaskManifest(
        manifest=task.manifest,
        manifest_hash=f"sha256:{'f' * 64}",
        source_hash=task.source_hash,
        source_size_bytes=task.source_size_bytes,
        source_format=task.source_format,
        source_label=task.source_label,
        original_bytes=task.original_bytes,
        canonical_bytes=task.canonical_bytes,
    )

    with pytest.raises(CandidateIngestionError, match="task manifest identity is inconsistent"):
        ingest_patch_candidate(
            patch_path,
            task=forged,
            store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )


def test_ingestion_requires_a_pathlib_path(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match=r"path must be a pathlib\.Path"):
        ingest_patch_candidate(
            cast(Path, str(tmp_path / "candidate.patch")),
            task=_task(),
            store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )


@pytest.mark.parametrize(
    ("recorded_at", "importer_version"),
    [
        (datetime(2026, 8, 1, 10, 30), "patchproof@0.1.0"),
        (NOW, "  "),
    ],
)
def test_invalid_import_provenance_is_reported_as_ingestion_failure(
    tmp_path: Path,
    recorded_at: datetime,
    importer_version: str,
) -> None:
    patch_path = _write_patch(tmp_path / "candidate.patch")

    with pytest.raises(CandidateIngestionError, match="patch candidate import metadata is invalid"):
        ingest_patch_candidate(
            patch_path,
            task=_task(),
            store=LocalArtifactStore(tmp_path / "artifacts", writable=True),
            recorded_at=recorded_at,
            importer_version=importer_version,
        )


@pytest.mark.parametrize("failing_put", [1, 2])
def test_artifact_store_failures_are_normalized_without_leaking_detail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failing_put: int,
) -> None:
    patch_path = _write_patch(tmp_path / "private-source.patch")
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    original_put = LocalArtifactStore.put
    put_count = 0

    def fail_selected_put(
        self: LocalArtifactStore,
        data: bytes,
        *,
        media_type: str,
        producer: str,
        logical_name: str,
    ) -> ArtifactReference:
        nonlocal put_count
        put_count += 1
        if put_count == failing_put:
            raise ArtefactStoreError(f"sensitive path: {patch_path}")
        return original_put(
            self,
            data,
            media_type=media_type,
            producer=producer,
            logical_name=logical_name,
        )

    monkeypatch.setattr(LocalArtifactStore, "put", fail_selected_put)

    with pytest.raises(CandidateIngestionError) as raised:
        ingest_patch_candidate(
            patch_path,
            task=_task(),
            store=store,
            recorded_at=NOW,
            importer_version="patchproof@0.1.0",
        )

    assert str(raised.value) == "could not persist patch candidate evidence"
    assert isinstance(raised.value.__cause__, ArtefactStoreError)
    assert str(patch_path) not in str(raised.value)
