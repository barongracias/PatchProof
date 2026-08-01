"""Owner-only atomic discovery anchors for the local verification-run store."""

from __future__ import annotations

import os
import stat
import tempfile
from contextlib import suppress
from pathlib import Path

from patchproof.verification._run_store_errors import VerificationRunStoreError

_DIRECTORY_MODE = 0o700
_FILE_MODE = 0o600
_MAX_ANCHOR_BYTES = 256 * 1024
_READ_CHUNK_BYTES = 64 * 1024


class VerificationRunAnchorMixin:
    """Private safe-file operations used by the lifecycle facade."""

    _root: Path
    _runs_root: Path
    _root_identity: tuple[int, int]
    _runs_root_identity: tuple[int, int]

    def _ensure_run_directory(self, path: Path) -> None:
        self._validate_roots()
        try:
            path.mkdir(mode=_DIRECTORY_MODE)
        except FileExistsError:
            pass
        except OSError as error:
            raise VerificationRunStoreError(
                "could not create verification-run directory"
            ) from error
        else:
            if os.name == "posix":
                path.chmod(_DIRECTORY_MODE)
            self._sync_directory(self._runs_root)
        self._validate_owner_directory(path, label="verification-run directory")

    def _publish_anchor(self, path: Path, data: bytes) -> None:
        if len(data) > _MAX_ANCHOR_BYTES:
            raise VerificationRunStoreError(
                f"run anchor exceeds the {_MAX_ANCHOR_BYTES}-byte limit"
            )
        self._validate_roots()
        self._validate_owner_directory(
            path.parent,
            label="verification-run directory",
        )
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".pending-",
            dir=path.parent,
        )
        temporary_path = Path(temporary_name)
        published = False
        try:
            if os.name == "posix":
                os.fchmod(descriptor, _FILE_MODE)
            with os.fdopen(descriptor, "wb") as output:
                descriptor = -1
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(temporary_path, path, follow_symlinks=False)
            except FileExistsError:
                existing = self._read_anchor(path)
                if existing != data:
                    raise VerificationRunStoreError(
                        "run anchor already exists with other content"
                    ) from None
            else:
                published = True
        except OSError as error:
            raise VerificationRunStoreError("could not publish verification-run anchor") from error
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            with suppress(FileNotFoundError):
                temporary_path.unlink()
        if published:
            self._sync_directory(path.parent)

    def _try_read_anchor(self, path: Path) -> bytes | None:
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        return self._read_anchor(path)

    def _read_anchor(self, path: Path) -> bytes:
        try:
            initial = path.lstat()
        except OSError as error:
            raise VerificationRunStoreError("run anchor is not a safe readable file") from error
        self._validate_file_metadata(initial)
        if initial.st_size > _MAX_ANCHOR_BYTES:
            raise VerificationRunStoreError(
                f"run anchor exceeds the {_MAX_ANCHOR_BYTES}-byte limit"
            )
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        try:
            descriptor = os.open(path, flags)
        except OSError as error:
            raise VerificationRunStoreError("run anchor is not a safe readable file") from error
        try:
            before = os.fstat(descriptor)
            self._validate_file_metadata(before)
            if (initial.st_dev, initial.st_ino, initial.st_size) != (
                before.st_dev,
                before.st_ino,
                before.st_size,
            ):
                raise VerificationRunStoreError("run anchor changed before it was opened")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(
                    descriptor,
                    min(
                        _READ_CHUNK_BYTES,
                        _MAX_ANCHOR_BYTES + 1 - total,
                    ),
                )
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > _MAX_ANCHOR_BYTES:
                    raise VerificationRunStoreError(
                        f"run anchor exceeds the {_MAX_ANCHOR_BYTES}-byte limit"
                    )
            after = os.fstat(descriptor)
            self._validate_file_metadata(after)
            if (before.st_dev, before.st_ino, before.st_size) != (
                after.st_dev,
                after.st_ino,
                after.st_size,
            ):
                raise VerificationRunStoreError("run anchor changed while being read")
            current = path.lstat()
            self._validate_file_metadata(current)
            if (current.st_dev, current.st_ino, current.st_size) != (
                after.st_dev,
                after.st_ino,
                after.st_size,
            ):
                raise VerificationRunStoreError("run anchor changed during access")
        except OSError as error:
            raise VerificationRunStoreError("could not read verification-run anchor") from error
        finally:
            os.close(descriptor)
        return b"".join(chunks)

    @staticmethod
    def _validate_file_metadata(metadata: os.stat_result) -> None:
        if not stat.S_ISREG(metadata.st_mode):
            raise VerificationRunStoreError("run anchor must be a regular file")
        if os.name == "posix":
            if metadata.st_uid != os.getuid():
                raise VerificationRunStoreError("run anchor is not owned by the current user")
            if stat.S_IMODE(metadata.st_mode) != _FILE_MODE:
                raise VerificationRunStoreError("run anchor permissions are unsafe")
            if metadata.st_nlink != 1:
                raise VerificationRunStoreError("run anchor has an unexpected hard-link count")

    def _validate_roots(self) -> None:
        if (
            self._directory_identity(
                self._root,
                label="artefact store root",
            )
            != self._root_identity
            or self._directory_identity(
                self._runs_root,
                label="verification-run directory",
            )
            != self._runs_root_identity
        ):
            raise VerificationRunStoreError("verification-run storage directories changed")

    @classmethod
    def _ensure_owner_directory(cls, path: Path, *, label: str) -> None:
        try:
            path.mkdir(mode=_DIRECTORY_MODE)
        except FileExistsError:
            pass
        except OSError as error:
            raise VerificationRunStoreError(f"could not create {label}") from error
        else:
            if os.name == "posix":
                path.chmod(_DIRECTORY_MODE)
            cls._sync_directory(path.parent)
        cls._validate_owner_directory(path, label=label)

    @staticmethod
    def _validate_owner_directory(path: Path, *, label: str) -> None:
        try:
            metadata = path.lstat()
        except OSError as error:
            raise VerificationRunStoreError(f"could not inspect {label}") from error
        if not stat.S_ISDIR(metadata.st_mode):
            raise VerificationRunStoreError(f"{label} must be a real directory")
        if os.name == "posix":
            if metadata.st_uid != os.getuid():
                raise VerificationRunStoreError(f"{label} is not owned by the current user")
            if stat.S_IMODE(metadata.st_mode) != _DIRECTORY_MODE:
                raise VerificationRunStoreError(f"{label} permissions are unsafe")

    @staticmethod
    def _directory_identity(path: Path, *, label: str) -> tuple[int, int]:
        VerificationRunAnchorMixin._validate_owner_directory(
            path,
            label=label,
        )
        metadata = path.lstat()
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


__all__ = ["VerificationRunAnchorMixin"]
