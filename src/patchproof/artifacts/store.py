"""Local immutable storage for content-addressed artefact bytes."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from contextlib import suppress
from pathlib import Path

from pydantic import ValidationError

from patchproof.artifacts.models import ArtifactReference

_DIRECTORY_MODE = 0o700
_BLOB_MODE = 0o600
_READ_CHUNK_BYTES = 64 * 1024


class ArtefactStoreError(RuntimeError):
    """Raised when local artefact storage or integrity validation fails."""


class LocalArtifactStore:
    """Store immutable blobs below one owner-controlled local directory.

    Phase 1 currently permits one active control-plane process per store root.
    Cross-process coordination and stale-publisher recovery remain part of Q-008.
    """

    def __init__(self, root: Path) -> None:
        self._root = Path(os.path.abspath(root.expanduser()))
        if self._root == Path(self._root.anchor):
            raise ArtefactStoreError("artefact store root must not be a filesystem root")

        self._ensure_owner_directory(self._root, label="artefact store root")
        self._root_identity = self._directory_identity(
            self._root,
            label="artefact store root",
        )

        self._blobs = self._root / "blobs"
        self._ensure_owner_directory(self._blobs, label="blob directory")
        self._blobs_identity = self._directory_identity(self._blobs, label="blob directory")

    @property
    def root(self) -> Path:
        """Return the absolute store root selected at construction."""

        return self._root

    def put(
        self,
        data: bytes,
        *,
        media_type: str,
        producer: str,
        logical_name: str,
    ) -> ArtifactReference:
        """Persist exact bytes atomically and return their validated reference."""

        if not isinstance(data, bytes):
            raise TypeError("artefact data must be bytes")

        self._validate_store_directories()
        digest_hex = hashlib.sha256(data).hexdigest()
        blob_path = self._blobs / digest_hex
        reference = ArtifactReference(
            digest=f"sha256:{digest_hex}",
            byte_count=len(data),
            media_type=media_type,
            producer=producer,
            logical_name=logical_name,
        )

        try:
            self._publish_if_absent(blob_path, data)
            self._read_verified_blob(
                blob_path,
                expected_digest=digest_hex,
                expected_byte_count=len(data),
                max_bytes=len(data),
            )
        except ArtefactStoreError:
            raise
        except OSError as error:
            raise ArtefactStoreError(
                f"could not store artefact sha256:{digest_hex}: {error}"
            ) from error

        return reference

    def read(self, reference: ArtifactReference, *, max_bytes: int) -> bytes:
        """Read and verify a referenced blob without exceeding ``max_bytes``."""

        if not isinstance(reference, ArtifactReference):
            raise TypeError("reference must be an ArtifactReference")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
            raise ValueError("max_bytes must be a non-negative integer")
        try:
            validated_reference = ArtifactReference.model_validate(reference.model_dump())
        except ValidationError as error:
            raise ArtefactStoreError("invalid artifact reference") from error
        if validated_reference.byte_count > max_bytes:
            raise ArtefactStoreError(
                f"artefact declares {validated_reference.byte_count} bytes, "
                f"exceeding limit {max_bytes}"
            )

        self._validate_store_directories()
        digest_hex = validated_reference.digest.removeprefix("sha256:")
        return self._read_verified_blob(
            self._blobs / digest_hex,
            expected_digest=digest_hex,
            expected_byte_count=validated_reference.byte_count,
            max_bytes=max_bytes,
        )

    def _publish_if_absent(self, blob_path: Path, data: bytes) -> None:
        try:
            blob_path.lstat()
        except FileNotFoundError:
            pass
        else:
            return

        descriptor, temporary_name = tempfile.mkstemp(prefix=".pending-", dir=self._blobs)
        temporary_path = Path(temporary_name)
        published = False
        try:
            if os.name == "posix":
                os.fchmod(descriptor, _BLOB_MODE)
            with os.fdopen(descriptor, "wb") as temporary_file:
                descriptor = -1
                temporary_file.write(data)
                temporary_file.flush()
                os.fsync(temporary_file.fileno())

            try:
                os.link(temporary_path, blob_path, follow_symlinks=False)
            except FileExistsError:
                pass
            else:
                published = True
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            with suppress(FileNotFoundError):
                temporary_path.unlink()

        if published:
            self._sync_directory(self._blobs)

    def _read_verified_blob(
        self,
        blob_path: Path,
        *,
        expected_digest: str,
        expected_byte_count: int,
        max_bytes: int,
    ) -> bytes:
        descriptor = self._open_blob(
            blob_path,
            expected_byte_count=expected_byte_count,
        )
        try:
            before = os.fstat(descriptor)
            self._validate_blob_metadata(
                blob_path,
                before,
                expected_byte_count=expected_byte_count,
            )

            chunks: list[bytes] = []
            digest = hashlib.sha256()
            byte_count = 0
            while True:
                remaining_with_sentinel = max_bytes - byte_count + 1
                chunk = os.read(descriptor, min(_READ_CHUNK_BYTES, remaining_with_sentinel))
                if not chunk:
                    break
                byte_count += len(chunk)
                if byte_count > max_bytes:
                    raise ArtefactStoreError(
                        f"blob {blob_path.name} exceeds read limit {max_bytes}"
                    )
                chunks.append(chunk)
                digest.update(chunk)

            after = os.fstat(descriptor)
            self._validate_blob_metadata(
                blob_path,
                after,
                expected_byte_count=expected_byte_count,
            )
            if (before.st_dev, before.st_ino, before.st_size) != (
                after.st_dev,
                after.st_ino,
                after.st_size,
            ):
                raise ArtefactStoreError(f"blob {blob_path.name} changed while it was being read")
            self._validate_current_blob_path(
                blob_path,
                after,
                expected_byte_count=expected_byte_count,
            )
        except OSError as error:
            raise ArtefactStoreError(f"could not read blob {blob_path.name}: {error}") from error
        finally:
            os.close(descriptor)

        if byte_count != expected_byte_count:
            raise ArtefactStoreError(
                f"blob {blob_path.name} has {byte_count} bytes; expected {expected_byte_count}"
            )
        actual_digest = digest.hexdigest()
        if actual_digest != expected_digest:
            raise ArtefactStoreError(
                f"blob {blob_path.name} failed digest verification; "
                f"expected sha256:{expected_digest}"
            )
        return b"".join(chunks)

    def _open_blob(self, blob_path: Path, *, expected_byte_count: int) -> int:
        try:
            pre_open = blob_path.lstat()
        except FileNotFoundError as error:
            raise ArtefactStoreError(f"blob {blob_path.name} does not exist") from error
        except OSError as error:
            raise ArtefactStoreError(
                f"blob {blob_path.name} is not a safe readable file: {error}"
            ) from error
        if stat.S_ISLNK(pre_open.st_mode):
            raise ArtefactStoreError(f"blob {blob_path.name} must not be a symlink")
        self._validate_blob_metadata(
            blob_path,
            pre_open,
            expected_byte_count=expected_byte_count,
        )

        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        try:
            descriptor = os.open(blob_path, flags)
        except FileNotFoundError as error:
            raise ArtefactStoreError(f"blob {blob_path.name} does not exist") from error
        except OSError as error:
            raise ArtefactStoreError(
                f"blob {blob_path.name} is not a safe readable file: {error}"
            ) from error

        try:
            opened = os.fstat(descriptor)
            self._validate_blob_metadata(
                blob_path,
                opened,
                expected_byte_count=expected_byte_count,
            )
            self._validate_current_blob_path(
                blob_path,
                opened,
                expected_byte_count=expected_byte_count,
            )
        except Exception:
            os.close(descriptor)
            raise
        return descriptor

    def _validate_current_blob_path(
        self,
        blob_path: Path,
        opened: os.stat_result,
        *,
        expected_byte_count: int,
    ) -> None:
        try:
            current = blob_path.lstat()
        except FileNotFoundError as error:
            raise ArtefactStoreError(f"blob {blob_path.name} disappeared during access") from error
        if stat.S_ISLNK(current.st_mode):
            raise ArtefactStoreError(f"blob {blob_path.name} must not be a symlink")
        if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
            raise ArtefactStoreError(f"blob {blob_path.name} changed during access")
        self._validate_blob_metadata(
            blob_path,
            current,
            expected_byte_count=expected_byte_count,
        )

    def _validate_blob_metadata(
        self,
        blob_path: Path,
        metadata: os.stat_result,
        *,
        expected_byte_count: int,
    ) -> None:
        if not stat.S_ISREG(metadata.st_mode):
            raise ArtefactStoreError(f"blob {blob_path.name} must be a regular file")
        if metadata.st_size != expected_byte_count:
            raise ArtefactStoreError(
                f"blob {blob_path.name} has {metadata.st_size} bytes; "
                f"expected {expected_byte_count}"
            )
        if os.name == "posix":
            if metadata.st_uid != os.getuid():
                raise ArtefactStoreError(f"blob {blob_path.name} is not owned by the current user")
            mode = stat.S_IMODE(metadata.st_mode)
            if mode != _BLOB_MODE:
                raise ArtefactStoreError(
                    f"blob {blob_path.name} has unsafe permissions {mode:#05o}; require 0o600"
                )
            if metadata.st_nlink != 1:
                raise ArtefactStoreError(
                    f"blob {blob_path.name} has unexpected hard-link count {metadata.st_nlink}"
                )

    def _validate_store_directories(self) -> None:
        self._reject_symlink_components(self._root)
        if self._directory_identity(self._root, label="artefact store root") != self._root_identity:
            raise ArtefactStoreError("artefact store root changed after initialisation")
        if self._directory_identity(self._blobs, label="blob directory") != self._blobs_identity:
            raise ArtefactStoreError("blob directory changed after initialisation")

    @classmethod
    def _ensure_owner_directory(cls, path: Path, *, label: str) -> None:
        missing: list[Path] = []
        current = path
        while True:
            try:
                current.lstat()
            except FileNotFoundError as error:
                missing.append(current)
                if current == current.parent:
                    raise ArtefactStoreError(
                        f"could not find an existing parent for {label}"
                    ) from error
                current = current.parent
            else:
                break

        cls._reject_symlink_components(current, require_real_leaf=False)
        for directory in reversed(missing):
            try:
                directory.mkdir(mode=_DIRECTORY_MODE)
            except FileExistsError:
                pass
            except OSError as error:
                raise ArtefactStoreError(f"could not create {label} {path}: {error}") from error
            else:
                if os.name == "posix":
                    try:
                        directory.chmod(_DIRECTORY_MODE)
                    except OSError as error:
                        raise ArtefactStoreError(
                            f"could not secure newly created {label} {directory}: {error}"
                        ) from error

        cls._reject_symlink_components(path)
        cls._directory_identity(path, label=label)

    @staticmethod
    def _reject_symlink_components(path: Path, *, require_real_leaf: bool = True) -> None:
        current = Path(path.anchor)
        parts = path.parts[1:] if path.anchor else path.parts
        for part in parts:
            current /= part
            try:
                metadata = current.lstat()
            except FileNotFoundError as error:
                raise ArtefactStoreError(f"path component does not exist: {current}") from error
            trusted_system_ancestor = (
                os.name == "posix"
                and metadata.st_uid == 0
                and (current != path or not require_real_leaf)
            )
            if stat.S_ISLNK(metadata.st_mode) and not trusted_system_ancestor:
                raise ArtefactStoreError(f"symlink path component is not allowed: {current}")

    @staticmethod
    def _directory_identity(path: Path, *, label: str) -> tuple[int, int]:
        try:
            metadata = path.lstat()
        except OSError as error:
            raise ArtefactStoreError(f"could not inspect {label} {path}: {error}") from error
        if not stat.S_ISDIR(metadata.st_mode):
            raise ArtefactStoreError(f"{label} must be a real directory: {path}")
        if os.name == "posix":
            if metadata.st_uid != os.getuid():
                raise ArtefactStoreError(f"{label} is not owned by the current user: {path}")
            mode = stat.S_IMODE(metadata.st_mode)
            if mode != _DIRECTORY_MODE:
                raise ArtefactStoreError(
                    f"{label} has unsafe permissions {mode:#05o}; require 0o700: {path}"
                )
        return metadata.st_dev, metadata.st_ino

    @staticmethod
    def _sync_directory(path: Path) -> None:
        if os.name != "posix" or not hasattr(os, "O_DIRECTORY"):
            return
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
