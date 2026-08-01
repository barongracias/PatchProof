"""Fail-fast process coordination for one owner-controlled artefact root.

Writer authority is a kernel advisory lock on the already validated root-directory
descriptor. There is no PID file, age heuristic, or path to delete when a process
dies: the kernel releases the lease after the last inherited descriptor closes.
"""

from __future__ import annotations

import errno
import os
import stat
from contextlib import suppress
from pathlib import Path
from types import TracebackType

from patchproof.artifacts._errors import (
    ArtefactStoreBusyError,
    ArtefactStoreWriterLockError,
)

_DIRECTORY_MODE = 0o700


class LocalArtifactRootWriterLease:
    """One process-held exclusive writer lease for an existing local root."""

    __slots__ = (
        "_descriptor",
        "_entered",
        "_owner_pid",
        "_root",
        "_root_identity",
    )

    def __init__(
        self,
        *,
        descriptor: int,
        root: Path,
        root_identity: tuple[int, int],
    ) -> None:
        self._descriptor = descriptor
        self._entered = False
        self._root = root
        self._root_identity = root_identity
        self._owner_pid = os.getpid()

    @classmethod
    def acquire(cls, root: Path) -> LocalArtifactRootWriterLease:
        """Acquire one non-blocking kernel lease without writing stored metadata."""

        normalized_root = _normalize_root(root)
        root_identity = _owner_directory_identity(normalized_root)
        descriptor = _open_root_directory(normalized_root)
        try:
            opened = os.fstat(descriptor)
            _validate_root_metadata(opened)
            current = normalized_root.lstat()
            _validate_root_metadata(current)
            if (opened.st_dev, opened.st_ino) != root_identity or (
                current.st_dev,
                current.st_ino,
            ) != root_identity:
                raise ArtefactStoreWriterLockError(
                    "artefact root changed while writer authority was being acquired"
                )
            _lock_exclusive_nonblocking(descriptor)
            current_after_lock = normalized_root.lstat()
            _validate_root_metadata(current_after_lock)
            if (current_after_lock.st_dev, current_after_lock.st_ino) != root_identity:
                raise ArtefactStoreWriterLockError(
                    "artefact root changed while writer authority was being locked"
                )
        except (ArtefactStoreBusyError, ArtefactStoreWriterLockError):
            with suppress(OSError):
                os.close(descriptor)
            raise
        except OSError as error:
            with suppress(OSError):
                os.close(descriptor)
            raise ArtefactStoreWriterLockError(
                "could not validate the artefact-root writer lease"
            ) from error
        return cls(
            descriptor=descriptor,
            root=normalized_root,
            root_identity=root_identity,
        )

    @property
    def root(self) -> Path:
        """Return the exact root path this lease authorizes."""

        return self._root

    @property
    def closed(self) -> bool:
        """Whether this process handle has released its descriptor."""

        return self._descriptor < 0

    def assert_authorizes(self, root: Path) -> None:
        """Fail closed unless this process still owns the exact root lease."""

        if self.closed:
            raise ArtefactStoreWriterLockError("artefact-root writer lease is closed")
        if os.getpid() != self._owner_pid:
            raise ArtefactStoreWriterLockError(
                "artefact-root writer lease cannot be inherited across a process fork"
            )
        normalized_root = _normalize_root(root)
        if normalized_root != self._root:
            raise ArtefactStoreWriterLockError(
                "artefact-root writer lease does not authorize this store root"
            )
        if _owner_directory_identity(normalized_root) != self._root_identity:
            raise ArtefactStoreWriterLockError(
                "artefact root changed after writer authority was acquired"
            )
        try:
            opened = os.fstat(self._descriptor)
            _validate_root_metadata(opened)
        except OSError as error:
            raise ArtefactStoreWriterLockError(
                "could not validate the active artefact-root writer lease"
            ) from error
        if (opened.st_dev, opened.st_ino) != self._root_identity:
            raise ArtefactStoreWriterLockError(
                "artefact-root writer descriptor changed after authority was acquired"
            )

    def close(self) -> None:
        """Release this process descriptor; no lock path needs cleanup."""

        descriptor = self._descriptor
        if descriptor < 0:
            return
        self._descriptor = -1
        self._entered = False
        try:
            os.close(descriptor)
        except OSError as error:
            raise ArtefactStoreWriterLockError(
                "could not close the artefact-root writer lease descriptor"
            ) from error

    def __enter__(self) -> LocalArtifactRootWriterLease:
        self.assert_authorizes(self._root)
        if self._entered:
            raise ArtefactStoreWriterLockError(
                "artefact-root writer lease does not support nested context entry"
            )
        self._entered = True
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc_value, traceback
        self.close()

    def __del__(self) -> None:
        descriptor = getattr(self, "_descriptor", -1)
        if descriptor >= 0:
            self._descriptor = -1
            with suppress(OSError):
                os.close(descriptor)


def _normalize_root(root: Path) -> Path:
    if not isinstance(root, Path):
        raise TypeError("artefact root must be a pathlib.Path")
    normalized = Path(os.path.abspath(root.expanduser()))
    if normalized == Path(normalized.anchor):
        raise ArtefactStoreWriterLockError(
            "artefact-root writer lease cannot target a filesystem root"
        )
    return normalized


def _owner_directory_identity(root: Path) -> tuple[int, int]:
    _reject_symlink_components(root)
    try:
        metadata = root.lstat()
    except OSError as error:
        raise ArtefactStoreWriterLockError(
            "artefact-root writer lease requires an existing safe directory"
        ) from error
    _validate_root_metadata(metadata)
    return metadata.st_dev, metadata.st_ino


def _validate_root_metadata(metadata: os.stat_result) -> None:
    if not stat.S_ISDIR(metadata.st_mode):
        raise ArtefactStoreWriterLockError("artefact-root writer lease requires a real directory")
    if os.name == "posix":
        if os.getuid() != os.geteuid():
            raise ArtefactStoreWriterLockError(
                "artefact-root writer leases do not support set-ID execution"
            )
        if metadata.st_uid != os.getuid():
            raise ArtefactStoreWriterLockError(
                "artefact-root writer lease requires current-user ownership"
            )
        if stat.S_IMODE(metadata.st_mode) != _DIRECTORY_MODE:
            raise ArtefactStoreWriterLockError(
                "artefact-root writer lease requires root mode 0o700"
            )


def _reject_symlink_components(path: Path) -> None:
    current = Path(path.anchor)
    parts = path.parts[1:] if path.anchor else path.parts
    for part in parts:
        current /= part
        try:
            metadata = current.lstat()
        except OSError as error:
            raise ArtefactStoreWriterLockError(
                "artefact-root writer lease path is not safely inspectable"
            ) from error
        trusted_system_ancestor = os.name == "posix" and metadata.st_uid == 0 and current != path
        if stat.S_ISLNK(metadata.st_mode) and not trusted_system_ancestor:
            raise ArtefactStoreWriterLockError(
                "artefact-root writer lease path must not traverse symlinks"
            )


def _open_root_directory(root: Path) -> int:
    if os.name != "posix" or not hasattr(os, "O_DIRECTORY"):
        raise ArtefactStoreWriterLockError(
            "exclusive artefact-root writer leases require POSIX directory flock support"
        )
    flags = os.O_RDONLY | os.O_DIRECTORY
    for optional_flag in ("O_CLOEXEC", "O_NOFOLLOW", "O_NONBLOCK"):
        flags |= getattr(os, optional_flag, 0)
    try:
        descriptor = os.open(root, flags)
    except OSError as error:
        raise ArtefactStoreWriterLockError(
            "artefact root is not a safe lockable directory"
        ) from error
    try:
        os.set_inheritable(descriptor, False)
        if os.get_inheritable(descriptor):
            raise OSError("writer descriptor remained inheritable")
    except OSError as error:
        with suppress(OSError):
            os.close(descriptor)
        raise ArtefactStoreWriterLockError(
            "artefact-root writer descriptor could not be made close-on-exec"
        ) from error
    return descriptor


def _lock_exclusive_nonblocking(descriptor: int) -> None:
    try:
        import fcntl
    except ImportError as error:  # pragma: no cover - guarded by the supported POSIX profile
        raise ArtefactStoreWriterLockError(
            "exclusive artefact-root writer leases require POSIX directory flock support"
        ) from error
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
            raise ArtefactStoreBusyError("artefact root already has an active writer") from None
        raise ArtefactStoreWriterLockError(
            "could not acquire the artefact-root writer lease"
        ) from error


__all__: list[str] = []
