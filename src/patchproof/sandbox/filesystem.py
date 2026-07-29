"""Descriptor-relative filesystem primitives shared by sandbox control planes."""

from __future__ import annotations

import os
import stat
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Protocol

_MAX_TRUSTED_EXECUTABLE_BYTES = 256 * 1024 * 1024
_HASH_CHUNK_BYTES = 1024 * 1024


class TrustedExecutableError(ValueError):
    """Raised when a control-plane executable is not a stable trusted file."""


@dataclass(frozen=True, slots=True)
class _TrustedDirectoryIdentity:
    device: int
    inode: int
    owner_uid: int
    mode: int


@dataclass(frozen=True, slots=True)
class TrustedExecutableIdentity:
    """Runtime identity and content digest for one direct trusted executable."""

    parent_directories: tuple[_TrustedDirectoryIdentity, ...]
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int
    owner_uid: int
    mode: int
    content_digest: str


class _DirectoryEntries(Protocol):
    def __next__(self) -> os.DirEntry[str]: ...

    def close(self) -> None: ...


@dataclass(slots=True)
class _CleanupFrame:
    parent_fd: int | None
    name: str | None
    directory_fd: int
    entries: _DirectoryEntries
    depth: int
    identity: tuple[int, int]


def inspect_trusted_executable(path: Path) -> TrustedExecutableIdentity:
    """Validate and hash one bounded executable through a trusted parent chain."""

    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or path.anchor != os.path.sep
        or ".." in path.parts
        or len(path.parts) < 2
    ):
        raise TrustedExecutableError(
            "trusted executable must use an absolute normalized POSIX path"
        )
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_flag = getattr(os, "O_DIRECTORY", None)
    if os.name != "posix" or not isinstance(no_follow, int) or not isinstance(directory_flag, int):
        raise TrustedExecutableError("trusted executable validation requires POSIX no-follow I/O")
    directory_flags = os.O_RDONLY | no_follow | directory_flag | getattr(os, "O_CLOEXEC", 0)
    executable_flags = (
        os.O_RDONLY | no_follow | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    parent_descriptors: list[int] = []
    executable_descriptor: int | None = None
    try:
        parent_descriptors, parent_identities = _open_trusted_parent_chain(
            path,
            flags=directory_flags,
        )
        parent_descriptor = parent_descriptors[-1]
        path_metadata = os.stat(
            path.name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        if not stat.S_ISREG(path_metadata.st_mode):
            raise TrustedExecutableError("trusted executable must be a direct regular file")
        executable_descriptor = os.open(
            path.name,
            executable_flags,
            dir_fd=parent_descriptor,
        )
        before = os.fstat(executable_descriptor)
        _validate_trusted_executable_metadata(before)
        if (before.st_dev, before.st_ino) != (
            path_metadata.st_dev,
            path_metadata.st_ino,
        ):
            raise TrustedExecutableError("trusted executable identity changed while opening")
        digest = sha256()
        total_bytes = 0
        while True:
            chunk = os.read(executable_descriptor, _HASH_CHUNK_BYTES)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > _MAX_TRUSTED_EXECUTABLE_BYTES:
                raise TrustedExecutableError("trusted executable exceeds its byte limit")
            digest.update(chunk)
        if total_bytes != before.st_size:
            raise TrustedExecutableError("trusted executable size changed while hashing")
        after = os.fstat(executable_descriptor)
        if _executable_stat_identity(after) != _executable_stat_identity(before):
            raise TrustedExecutableError("trusted executable changed while hashing")
        current = os.stat(
            path.name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        if _executable_stat_identity(current) != _executable_stat_identity(before):
            raise TrustedExecutableError("trusted executable path identity changed while hashing")
        for descriptor, expected_parent in zip(
            parent_descriptors,
            parent_identities,
            strict=True,
        ):
            if _trusted_directory_identity(os.fstat(descriptor)) != expected_parent:
                raise TrustedExecutableError(
                    "trusted executable parent directory changed while hashing"
                )
        verification_descriptors, current_parents = _open_trusted_parent_chain(
            path,
            flags=directory_flags,
        )
        try:
            if current_parents != parent_identities:
                raise TrustedExecutableError(
                    "trusted executable parent path identity changed while hashing"
                )
            verified_path = os.stat(
                path.name,
                dir_fd=verification_descriptors[-1],
                follow_symlinks=False,
            )
            if _executable_stat_identity(verified_path) != _executable_stat_identity(before):
                raise TrustedExecutableError(
                    "trusted executable path identity changed while hashing"
                )
        finally:
            _close_descriptors(verification_descriptors)
        return TrustedExecutableIdentity(
            parent_directories=parent_identities,
            device=before.st_dev,
            inode=before.st_ino,
            size=before.st_size,
            modified_ns=before.st_mtime_ns,
            changed_ns=before.st_ctime_ns,
            owner_uid=before.st_uid,
            mode=stat.S_IMODE(before.st_mode),
            content_digest=f"sha256:{digest.hexdigest()}",
        )
    except TrustedExecutableError:
        raise
    except (OSError, ValueError) as error:
        raise TrustedExecutableError(
            f"trusted executable inspection failed ({type(error).__name__})"
        ) from error
    finally:
        if executable_descriptor is not None:
            with suppress(OSError):
                os.close(executable_descriptor)
        _close_descriptors(parent_descriptors)


def require_unchanged_trusted_executable(
    path: Path,
    expected: TrustedExecutableIdentity,
) -> None:
    """Fail closed unless a trusted executable retains its exact validated identity."""

    if inspect_trusted_executable(path) != expected:
        raise TrustedExecutableError("trusted executable identity or contents changed")


def _validate_trusted_executable_metadata(metadata: os.stat_result) -> None:
    mode = stat.S_IMODE(metadata.st_mode)
    if not stat.S_ISREG(metadata.st_mode):
        raise TrustedExecutableError("trusted executable must be a regular file")
    if metadata.st_size <= 0:
        raise TrustedExecutableError("trusted executable must not be empty")
    if metadata.st_size > _MAX_TRUSTED_EXECUTABLE_BYTES:
        raise TrustedExecutableError("trusted executable exceeds its byte limit")
    if metadata.st_uid not in {0, os.geteuid()}:
        raise TrustedExecutableError("trusted executable has an untrusted owner")
    if mode & 0o022:
        raise TrustedExecutableError("trusted executable must not be group- or world-writable")
    if mode & 0o111 == 0:
        raise TrustedExecutableError("trusted executable has no executable mode bit")
    if metadata.st_mode & (stat.S_ISUID | stat.S_ISGID):
        raise TrustedExecutableError("trusted executable must not be set-ID")


def _open_trusted_parent_chain(
    path: Path,
    *,
    flags: int,
) -> tuple[list[int], tuple[_TrustedDirectoryIdentity, ...]]:
    descriptors: list[int] = []
    identities: list[_TrustedDirectoryIdentity] = []
    try:
        current = os.open(os.path.sep, flags)
        descriptors.append(current)
        root_identity = _trusted_directory_identity(os.fstat(current))
        _validate_trusted_directory_identity(root_identity)
        identities.append(root_identity)
        for component in path.parts[1:-1]:
            current = os.open(component, flags, dir_fd=current)
            descriptors.append(current)
            identity = _trusted_directory_identity(os.fstat(current))
            _validate_trusted_directory_identity(identity)
            identities.append(identity)
        return descriptors, tuple(identities)
    except Exception:
        _close_descriptors(descriptors)
        raise


def _trusted_directory_identity(metadata: os.stat_result) -> _TrustedDirectoryIdentity:
    if not stat.S_ISDIR(metadata.st_mode):
        raise TrustedExecutableError("trusted executable parent must be a directory")
    return _TrustedDirectoryIdentity(
        device=metadata.st_dev,
        inode=metadata.st_ino,
        owner_uid=metadata.st_uid,
        mode=stat.S_IMODE(metadata.st_mode),
    )


def _validate_trusted_directory_identity(identity: _TrustedDirectoryIdentity) -> None:
    if identity.owner_uid not in {0, os.geteuid()}:
        raise TrustedExecutableError("trusted executable has an untrusted parent owner")
    if identity.mode & 0o022:
        raise TrustedExecutableError(
            "trusted executable parent must not be group- or world-writable"
        )


def _close_descriptors(descriptors: list[int]) -> None:
    for descriptor in reversed(descriptors):
        with suppress(OSError):
            os.close(descriptor)


def _executable_stat_identity(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
        metadata.st_uid,
        stat.S_IMODE(metadata.st_mode),
    )


def remove_directory_contents_no_follow(
    directory_fd: int,
    *,
    expected_device: int,
    max_entries: int,
    max_depth: int,
) -> None:
    """Remove a bounded tree iteratively without following links or crossing devices.

    ``directory_fd`` itself remains open and is not removed. Every descendant
    directory is inode-checked before descent and again before removal. Portable
    POSIX APIs cannot make the final same-UID lookup/unlink pair atomic; callers
    must keep the containing root owner-only and treat concurrent host mutation as
    outside this boundary.
    """

    for label, value in (("cleanup entry limit", max_entries), ("cleanup depth limit", max_depth)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{label} must be a positive integer")

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    root_fd = os.dup(directory_fd)
    root_metadata = os.fstat(root_fd)
    if not stat.S_ISDIR(root_metadata.st_mode) or root_metadata.st_dev != expected_device:
        os.close(root_fd)
        raise OSError("cleanup root is not the expected directory")
    try:
        root_entries = os.scandir(root_fd)
    except Exception:
        os.close(root_fd)
        raise

    frames = [
        _CleanupFrame(
            parent_fd=None,
            name=None,
            directory_fd=root_fd,
            entries=root_entries,
            depth=0,
            identity=(root_metadata.st_dev, root_metadata.st_ino),
        )
    ]
    entry_count = 0
    try:
        while frames:
            frame = frames[-1]
            try:
                entry = next(frame.entries)
            except StopIteration:
                opened = os.fstat(frame.directory_fd)
                if (opened.st_dev, opened.st_ino) != frame.identity:
                    raise OSError("cleanup directory identity changed") from None
                if frame.parent_fd is not None and frame.name is not None:
                    current = os.stat(
                        frame.name,
                        dir_fd=frame.parent_fd,
                        follow_symlinks=False,
                    )
                    if (current.st_dev, current.st_ino) != frame.identity:
                        raise OSError("cleanup directory path identity changed") from None
                frame.entries.close()
                os.close(frame.directory_fd)
                frames.pop()
                if frame.parent_fd is not None and frame.name is not None:
                    os.rmdir(frame.name, dir_fd=frame.parent_fd)
                continue

            entry_count += 1
            if entry_count > max_entries:
                raise OSError("cleanup tree exceeded its entry limit")
            entry_depth = frame.depth + 1
            if entry_depth > max_depth:
                raise OSError("cleanup tree exceeded its depth limit")

            try:
                metadata = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            identity = (metadata.st_dev, metadata.st_ino)
            if metadata.st_dev != expected_device:
                raise OSError("cleanup tree crossed a filesystem boundary")
            if stat.S_ISDIR(metadata.st_mode):
                try:
                    child_fd = os.open(entry.name, flags, dir_fd=frame.directory_fd)
                except FileNotFoundError:
                    continue
                try:
                    opened = os.fstat(child_fd)
                    if (
                        not stat.S_ISDIR(opened.st_mode)
                        or (opened.st_dev, opened.st_ino) != identity
                    ):
                        raise OSError("cleanup directory entry identity changed")
                    child_entries = os.scandir(child_fd)
                except Exception:
                    os.close(child_fd)
                    raise
                frames.append(
                    _CleanupFrame(
                        parent_fd=frame.directory_fd,
                        name=entry.name,
                        directory_fd=child_fd,
                        entries=child_entries,
                        depth=entry_depth,
                        identity=identity,
                    )
                )
                continue

            current = os.stat(
                entry.name,
                dir_fd=frame.directory_fd,
                follow_symlinks=False,
            )
            if (current.st_dev, current.st_ino) != identity:
                raise OSError("cleanup entry identity changed")
            os.unlink(entry.name, dir_fd=frame.directory_fd)
    finally:
        for frame in reversed(frames):
            frame.entries.close()
            with suppress(OSError):
                os.close(frame.directory_fd)


__all__ = [
    "TrustedExecutableError",
    "TrustedExecutableIdentity",
    "inspect_trusted_executable",
    "remove_directory_contents_no_follow",
    "require_unchanged_trusted_executable",
]
