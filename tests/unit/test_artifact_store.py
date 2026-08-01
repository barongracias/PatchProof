"""Tests for local content-addressed artefact persistence."""

import hashlib
import os
import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

from patchproof.artifacts import (
    ArtefactStoreCoordinationError,
    ArtefactStoreError,
    ArtefactStoreReadOnlyError,
    ArtefactStoreWriterLockError,
    ArtifactReference,
    LocalArtifactStore,
)
from patchproof.artifacts.coordination import LocalArtifactRootWriterLease


def _put(store: LocalArtifactStore, data: bytes = b"evidence\n") -> ArtifactReference:
    return store.put(
        data,
        media_type="text/plain",
        producer="unit-test/v1",
        logical_name="runs/run-1/evidence.log",
    )


def _blob_path(store: LocalArtifactStore, data: bytes) -> Path:
    return store.root / "blobs" / hashlib.sha256(data).hexdigest()


def test_store_creates_private_directories_and_blob(tmp_path: Path) -> None:
    data = b"verified evidence\n"
    store = LocalArtifactStore(tmp_path / "nested" / "artefacts", writable=True)

    reference = _put(store, data)

    assert reference.digest == f"sha256:{hashlib.sha256(data).hexdigest()}"
    assert reference.byte_count == len(data)
    assert store.read(reference, max_bytes=len(data)) == data
    assert not list((store.root / "blobs").glob(".pending-*"))
    if os.name == "posix":
        assert stat.S_IMODE(store.root.stat().st_mode) == 0o700
        assert stat.S_IMODE((store.root / "blobs").stat().st_mode) == 0o700
        assert stat.S_IMODE(_blob_path(store, data).stat().st_mode) == 0o600


def test_read_only_store_requires_existing_layout_without_creating_it(
    tmp_path: Path,
) -> None:
    root = tmp_path / "missing-artifacts"

    with pytest.raises(ArtefactStoreError, match="does not exist"):
        LocalArtifactStore(root, writable=False)

    assert not root.exists()


def test_read_only_store_reads_existing_blobs_but_rejects_publication(
    tmp_path: Path,
) -> None:
    root = tmp_path / "artifacts"
    data = b"immutable evidence\n"
    with LocalArtifactStore(root, writable=True) as writer:
        reference = _put(writer, data)
    before = {path.name: path.read_bytes() for path in (root / "blobs").iterdir()}

    with LocalArtifactStore(root, writable=False) as reader:
        assert not reader.writable
        assert reader.read(reference, max_bytes=len(data)) == data
        with pytest.raises(ArtefactStoreReadOnlyError, match="active writer lease"):
            _put(reader, b"must not be published")

    assert {path.name: path.read_bytes() for path in (root / "blobs").iterdir()} == before


def test_closed_store_rejects_reads_and_writes_and_close_is_idempotent(
    tmp_path: Path,
) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    reference = _put(store)

    store.close()
    store.close()

    assert store.closed
    assert not store.writable
    with pytest.raises(ArtefactStoreCoordinationError, match="closed"):
        store.read(reference, max_bytes=reference.byte_count)
    with pytest.raises(ArtefactStoreCoordinationError, match="closed"):
        _put(store)


def test_store_cannot_close_itself_from_inside_an_active_operation(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)

    with store.writer_operation():
        with pytest.raises(ArtefactStoreCoordinationError, match="active operation"):
            store.close()
        store.assert_writer()

    assert not store.closed
    store.close()
    assert store.closed


def test_context_close_failure_preserves_and_annotates_the_primary_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts", writable=True)

    def fail_close(_lease: LocalArtifactRootWriterLease) -> None:
        raise ArtefactStoreWriterLockError("injected descriptor-close failure")

    monkeypatch.setattr(LocalArtifactRootWriterLease, "close", fail_close)

    with pytest.raises(RuntimeError, match="primary failure") as captured, store:
        raise RuntimeError("primary failure")

    assert store.closed
    assert captured.value.__notes__ == [
        "artefact-store context close also failed (ArtefactStoreWriterLockError)"
    ]


def test_store_rejects_nested_context_entry_and_releases_its_writer(
    tmp_path: Path,
) -> None:
    root = tmp_path / "artifacts"
    store = LocalArtifactStore(root, writable=True)

    with (
        pytest.raises(ArtefactStoreCoordinationError, match="nested context"),
        store,
        store,
    ):
        pytest.fail("nested store context unexpectedly entered")

    assert store.closed
    with LocalArtifactStore(root, writable=True) as replacement:
        replacement.assert_writer()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics required")
def test_failed_writer_initialization_releases_the_root_lease(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    blobs = root / "blobs"
    blobs.mkdir(parents=True, mode=0o700)
    root.chmod(0o700)
    blobs.chmod(0o755)

    with pytest.raises(ArtefactStoreError, match="unsafe permissions"):
        LocalArtifactStore(root, writable=True)

    blobs.chmod(0o700)
    with LocalArtifactStore(root, writable=True) as writer:
        writer.assert_writer()


def test_store_deduplicates_identical_bytes(tmp_path: Path) -> None:
    data = b"same bytes"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)

    first = _put(store, data)
    second = store.put(
        data,
        media_type="application/octet-stream",
        producer="another-producer/v2",
        logical_name="different/name.bin",
    )

    assert second.digest == first.digest
    assert second.logical_name != first.logical_name
    assert [path.name for path in (store.root / "blobs").iterdir()] == [
        hashlib.sha256(data).hexdigest()
    ]


def test_put_validates_metadata_before_writing(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)

    with pytest.raises(ValidationError, match="logical name"):
        store.put(
            b"must not be stored",
            media_type="text/plain",
            producer="unit-test/v1",
            logical_name="../escaped.log",
        )

    assert not list((store.root / "blobs").iterdir())


def test_read_enforces_explicit_size_limit(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, b"12345")

    with pytest.raises(ArtefactStoreError, match="exceeding limit 4"):
        store.read(reference, max_bytes=4)
    with pytest.raises(ValueError, match="non-negative integer"):
        store.read(reference, max_bytes=-1)


def test_empty_blob_can_be_read_with_zero_limit(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, b"")

    assert store.read(reference, max_bytes=0) == b""


def test_store_rejects_tampered_blob(tmp_path: Path) -> None:
    data = b"original"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, data)
    _blob_path(store, data).write_bytes(b"modified")

    with pytest.raises(ArtefactStoreError, match="digest verification"):
        store.read(reference, max_bytes=len(data))
    with pytest.raises(ArtefactStoreError, match="digest verification"):
        _put(store, data)


def test_read_rejects_reference_with_wrong_byte_count(tmp_path: Path) -> None:
    data = b"evidence"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, data)
    wrong_reference = ArtifactReference(
        digest=reference.digest,
        byte_count=len(data) - 1,
        media_type=reference.media_type,
        producer=reference.producer,
        logical_name=reference.logical_name,
    )

    with pytest.raises(ArtefactStoreError, match="bytes; expected"):
        store.read(wrong_reference, max_bytes=len(data))


def test_read_revalidates_constructed_reference_before_using_digest_path(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    invalid_reference = ArtifactReference.model_construct(
        digest="sha256:../outside",
        byte_count=0,
        media_type="text/plain",
        producer="unit-test/v1",
        logical_name="safe/name.txt",
    )

    with pytest.raises(ArtefactStoreError, match="invalid artifact reference"):
        store.read(invalid_reference, max_bytes=0)


def test_store_rejects_non_regular_blob_path(tmp_path: Path) -> None:
    data = b"blocked"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    _blob_path(store, data).mkdir(mode=0o700)

    with pytest.raises(ArtefactStoreError, match="regular file"):
        _put(store, data)


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "mkfifo"),
    reason="POSIX FIFO semantics required",
)
def test_read_rejects_fifo_before_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"blocked"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = ArtifactReference(
        digest=f"sha256:{hashlib.sha256(data).hexdigest()}",
        byte_count=len(data),
        media_type="text/plain",
        producer="unit-test/v1",
        logical_name="runs/run-1/fifo.log",
    )
    fifo = _blob_path(store, data)
    os.mkfifo(fifo, mode=0o600)
    original_open = os.open

    def guarded_open(path: str | Path, flags: int) -> int:
        if Path(path) == fifo:
            pytest.fail("FIFO blob path was opened before file-type validation")
        return original_open(path, flags)

    monkeypatch.setattr(os, "open", guarded_open)

    with pytest.raises(ArtefactStoreError, match="regular file"):
        store.read(reference, max_bytes=len(data))


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "O_NONBLOCK"),
    reason="POSIX nonblocking-open semantics required",
)
def test_read_opens_blob_nonblocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"nonblocking"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, data)
    blob = _blob_path(store, data)
    original_open = os.open
    observed_flags: int | None = None

    def recording_open(path: str | Path, flags: int) -> int:
        nonlocal observed_flags
        if Path(path) == blob:
            observed_flags = flags
        return original_open(path, flags)

    monkeypatch.setattr(os, "open", recording_open)

    assert store.read(reference, max_bytes=len(data)) == data
    assert observed_flags is not None
    assert observed_flags & os.O_NONBLOCK


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics required")
def test_store_rejects_symlink_blob_path(tmp_path: Path) -> None:
    data = b"blocked"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    target = tmp_path / "target"
    target.write_bytes(data)
    target.chmod(0o600)
    _blob_path(store, data).symlink_to(target)

    with pytest.raises(ArtefactStoreError, match=r"safe readable file|symlink"):
        _put(store, data)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics required")
def test_store_rejects_permissive_existing_root(tmp_path: Path) -> None:
    root = tmp_path / "artefacts"
    root.mkdir(mode=0o700)
    root.chmod(0o755)

    with pytest.raises(ArtefactStoreError, match="unsafe permissions"):
        LocalArtifactStore(root, writable=True)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission semantics required")
def test_read_rejects_permissive_blob_mode(tmp_path: Path) -> None:
    data = b"private"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, data)
    _blob_path(store, data).chmod(0o644)

    with pytest.raises(ArtefactStoreError, match="unsafe permissions"):
        store.read(reference, max_bytes=len(data))


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics required")
def test_store_rejects_symlink_root(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    root = tmp_path / "artefacts"
    root.symlink_to(target, target_is_directory=True)

    with pytest.raises(ArtefactStoreError, match="symlink path component"):
        LocalArtifactStore(root, writable=True)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics required")
def test_store_rejects_user_controlled_symlink_ancestor(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(target, target_is_directory=True)

    with pytest.raises(ArtefactStoreError, match="symlink path component"):
        LocalArtifactStore(linked_parent / "artefacts", writable=True)


@pytest.mark.skipif(os.name != "posix", reason="POSIX hard-link semantics required")
def test_read_rejects_blob_with_an_unexpected_hard_link(tmp_path: Path) -> None:
    data = b"linked"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, data)
    os.link(_blob_path(store, data), tmp_path / "second-link")

    with pytest.raises(ArtefactStoreError, match="hard-link count"):
        store.read(reference, max_bytes=len(data))


@pytest.mark.skipif(os.name != "posix", reason="POSIX hard-link semantics required")
def test_read_revalidates_hard_link_count_after_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"linked during read"
    store = LocalArtifactStore(tmp_path / "artefacts", writable=True)
    reference = _put(store, data)
    blob = _blob_path(store, data)
    second_link = tmp_path / "second-link"
    original_read = os.read
    linked = False

    def read_then_link(descriptor: int, byte_count: int) -> bytes:
        nonlocal linked
        chunk = original_read(descriptor, byte_count)
        if not linked:
            os.link(blob, second_link)
            linked = True
        return chunk

    monkeypatch.setattr(os, "read", read_then_link)

    with pytest.raises(ArtefactStoreError, match="hard-link count"):
        store.read(reference, max_bytes=len(data))
