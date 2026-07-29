"""Tests for shared descriptor-relative filesystem primitives."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from patchproof.sandbox import filesystem
from patchproof.sandbox.filesystem import (
    TrustedExecutableError,
    inspect_trusted_executable,
    remove_directory_contents_no_follow,
    require_unchanged_trusted_executable,
)
from patchproof.serialization import sha256_digest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX dir_fd semantics required")


def _executable(path: Path, data: bytes = b"#!/bin/sh\nexit 0\n") -> Path:
    path.write_bytes(data)
    path.chmod(0o700)
    return path


def test_trusted_executable_requires_direct_owned_stable_contents(tmp_path: Path) -> None:
    executable = _executable(tmp_path / "tool")

    identity = inspect_trusted_executable(executable)

    assert identity.content_digest == sha256_digest(b"#!/bin/sh\nexit 0\n")
    require_unchanged_trusted_executable(executable, identity)

    executable.write_bytes(b"#!/bin/sh\nexit 1\n")
    with pytest.raises(TrustedExecutableError, match="changed"):
        require_unchanged_trusted_executable(executable, identity)


def test_trusted_executable_rejects_links_and_untrusted_write_modes(tmp_path: Path) -> None:
    executable = _executable(tmp_path / "tool")
    linked = tmp_path / "linked-tool"
    linked.symlink_to(executable)

    with pytest.raises(TrustedExecutableError, match="direct regular file"):
        inspect_trusted_executable(linked)

    executable.chmod(0o722)
    with pytest.raises(TrustedExecutableError, match="group- or world-writable"):
        inspect_trusted_executable(executable)


def test_trusted_executable_rejects_untrusted_parent_and_nul_path(tmp_path: Path) -> None:
    parent = tmp_path / "bin"
    parent.mkdir(mode=0o700)
    executable = _executable(parent / "tool")
    parent.chmod(0o777)

    with pytest.raises(TrustedExecutableError, match="parent"):
        inspect_trusted_executable(executable)
    with pytest.raises(TrustedExecutableError, match="inspection failed"):
        inspect_trusted_executable(Path("/trusted/\0tool"))


def test_trusted_executable_wraps_hash_failures_and_bounds_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = _executable(tmp_path / "tool")

    def failed_read(_descriptor: int, _byte_count: int) -> bytes:
        raise OSError("do not persist this host detail")

    monkeypatch.setattr(os, "read", failed_read)
    with pytest.raises(TrustedExecutableError, match=r"inspection failed \(OSError\)"):
        inspect_trusted_executable(executable)

    monkeypatch.undo()
    monkeypatch.setattr(filesystem, "_MAX_TRUSTED_EXECUTABLE_BYTES", 4)
    with pytest.raises(TrustedExecutableError, match="byte limit"):
        inspect_trusted_executable(executable)


def test_trusted_executable_detects_parent_metadata_change_while_hashing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = tmp_path / "bin"
    parent.mkdir(mode=0o700)
    executable = _executable(parent / "tool")
    original_read = os.read
    changed = False

    def changing_read(descriptor: int, byte_count: int) -> bytes:
        nonlocal changed
        if not changed:
            changed = True
            parent.chmod(0o500)
        return original_read(descriptor, byte_count)

    monkeypatch.setattr(os, "read", changing_read)
    try:
        with pytest.raises(TrustedExecutableError, match="parent directory changed"):
            inspect_trusted_executable(executable)
    finally:
        parent.chmod(0o700)


def test_bounded_cleanup_is_iterative_and_does_not_follow_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "marker"
    marker.write_text("preserved", encoding="utf-8")
    os.symlink(outside, root / "outside-link")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current_fd = os.open(root, flags)
    try:
        for _depth in range(140):
            os.mkdir("d", mode=0o700, dir_fd=current_fd)
            next_fd = os.open("d", flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        file_fd = os.open("leaf", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=current_fd)
        os.close(file_fd)
    finally:
        os.close(current_fd)

    root_fd = os.open(root, flags)
    previous_limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(100)
        remove_directory_contents_no_follow(
            root_fd,
            expected_device=os.fstat(root_fd).st_dev,
            max_entries=1_000,
            max_depth=200,
        )
    finally:
        sys.setrecursionlimit(previous_limit)
        os.close(root_fd)

    assert list(root.iterdir()) == []
    assert marker.read_text(encoding="utf-8") == "preserved"


def test_bounded_cleanup_refuses_depth_beyond_policy(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    (root / "one").mkdir()
    (root / "one" / "two").mkdir()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(root, flags)
    try:
        with pytest.raises(OSError, match="depth limit"):
            remove_directory_contents_no_follow(
                root_fd,
                expected_device=os.fstat(root_fd).st_dev,
                max_entries=10,
                max_depth=1,
            )
    finally:
        os.close(root_fd)
