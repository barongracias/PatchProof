"""Deterministic no-follow export of Git control workspaces for execution.

The control workspaces contain trusted Git metadata and are never mounted into an
execution container.  This module snapshots their stage-zero index, validates the
corresponding working tree through directory descriptors, and copies only tracked
entries into a fresh owner-only tree with no ``.git`` metadata.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
import threading
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from patchproof.sandbox.filesystem import remove_directory_contents_no_follow
from patchproof.sandbox.workspace_runtime import SecureWorkspaceManager
from patchproof.sandbox.workspaces import (
    GitCommandOutcome,
    GitTerminalState,
    MaterializedBaseWorkspace,
    MaterializedCandidateWorkspace,
    RuntimeWorkspaceHandle,
    WorkspaceGitClient,
    WorkspaceRole,
)
from patchproof.serialization import canonical_json_bytes, canonical_model_digest, sha256_digest

MAX_WORKSPACE_CONTENT_MANIFEST_BYTES: Final[int] = 64 * 1024 * 1024
_OWNER_ONLY_DIRECTORY_MODE = 0o700
_OWNER_ONLY_FILE_MODE = 0o600
_OWNER_ONLY_EXECUTABLE_MODE = 0o700
_TOKEN_BYTES = 16
_COPY_CHUNK_BYTES = 64 * 1024
_DEFAULT_CLEANUP_MAX_ENTRIES = 1_000_000
_DEFAULT_CLEANUP_MAX_DEPTH = 4_096
_GIT_OBJECT_ID_PATTERN = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SHA256_PATTERN = re.compile(r"sha256:[0-9a-f]{64}\Z")
_WINDOWS_DRIVE_PATTERN = re.compile(r"[A-Za-z]:")
_WINDOWS_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{number}" for number in range(1, 10)}
    | {f"lpt{number}" for number in range(1, 10)}
)
_RESULT_DIRECTORY_NAME = ".patchproof-results"
_PYTEST_JUNIT_FILE_NAME = "pytest-junit.xml"
_PYTEST_JUNIT_LOGICAL_PATH: Final[Literal[".patchproof-results/pytest-junit.xml"]] = (
    ".patchproof-results/pytest-junit.xml"
)


class WorkspaceExportFailureKind(StrEnum):
    """Stable, non-patch classifications for execution-workspace export."""

    SOURCE_BINDING_MISMATCH = "source_binding_mismatch"
    SOURCE_GIT_FAILED = "source_git_failed"
    SOURCE_DIRTY = "source_dirty"
    SOURCE_CHANGED = "source_changed"
    MALFORMED_INDEX = "malformed_index"
    UNSAFE_PATH = "unsafe_path"
    UNSUPPORTED_ENTRY = "unsupported_entry"
    UNTRACKED_ENTRY = "untracked_entry"
    UNSAFE_SYMLINK = "unsafe_symlink"
    LIMIT_EXCEEDED = "limit_exceeded"
    SOURCE_SECURITY_VIOLATION = "source_security_violation"
    ALLOCATION_FAILED = "allocation_failed"
    DESTINATION_SECURITY_VIOLATION = "destination_security_violation"
    CLEANUP_FAILED = "cleanup_failed"


class WorkspaceExportError(RuntimeError):
    """An export failure whose detail is safe for host-independent metadata."""

    def __init__(self, kind: WorkspaceExportFailureKind, detail: str) -> None:
        self.kind = kind
        self.detail = detail
        super().__init__(f"{kind.value}: {detail}")


class WorkspaceEntryKind(StrEnum):
    """Git entry kinds supported by the execution exporter."""

    REGULAR = "regular"
    SYMLINK = "symlink"


class WorkspaceExportPolicy(BaseModel):
    """Persistable logical bounds for one deterministic export."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    policy_version: str = "workspace-export-v2"
    max_files: int = Field(default=100_000, gt=0)
    max_entries: int = Field(default=150_000, gt=0)
    max_manifest_bytes: int = Field(
        default=MAX_WORKSPACE_CONTENT_MANIFEST_BYTES,
        gt=0,
        le=MAX_WORKSPACE_CONTENT_MANIFEST_BYTES,
    )
    max_file_bytes: int = Field(default=32 * 1024 * 1024, gt=0)
    max_total_content_bytes: int = Field(default=512 * 1024 * 1024, gt=0)
    max_path_bytes: int = Field(default=4096, gt=0)
    max_component_bytes: int = Field(default=255, gt=0)
    max_depth: int = Field(default=64, gt=0)
    max_symlink_target_bytes: int = Field(default=4096, gt=0)

    @field_validator("policy_version")
    @classmethod
    def validate_policy_version(cls, value: str) -> str:
        if not value or value != value.strip() or _contains_control(value):
            raise ValueError("policy version must be non-empty, trimmed, and printable")
        return value

    @model_validator(mode="after")
    def validate_related_limits(self) -> Self:
        if self.max_entries < self.max_files:
            raise ValueError("max_entries must be at least max_files")
        if self.max_total_content_bytes < self.max_file_bytes:
            raise ValueError("total content limit must be at least the per-file limit")
        return self


Sha256Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
GitObjectId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]


class WorkspaceContentEntry(BaseModel):
    """One tracked execution entry with Git and exact exported-byte identity."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    path: str
    kind: WorkspaceEntryKind
    git_mode: Literal["100644", "100755", "120000"]
    git_object_id: GitObjectId
    byte_count: int = Field(ge=0)
    content_digest: Sha256Digest

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return _validate_logical_path(value, policy=None)

    @model_validator(mode="after")
    def validate_mode_kind(self) -> Self:
        expected_kind = (
            WorkspaceEntryKind.SYMLINK if self.git_mode == "120000" else WorkspaceEntryKind.REGULAR
        )
        if self.kind is not expected_kind:
            raise ValueError("entry kind does not match its Git mode")
        return self


class WorkspaceContentManifest(BaseModel):
    """Canonical content-only identity of an exported execution tree."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    canonicalization_version: Literal["workspace-content-v1"] = "workspace-content-v1"
    entries: tuple[WorkspaceContentEntry, ...]

    @model_validator(mode="after")
    def validate_entry_order(self) -> Self:
        paths = tuple(entry.path for entry in self.entries)
        if paths != tuple(sorted(paths, key=lambda value: value.encode("utf-8"))):
            raise ValueError("workspace entries must use canonical UTF-8 byte order")
        if len(paths) != len(set(paths)):
            raise ValueError("workspace entries must not contain duplicate paths")
        return self


class ExecutionWorkspaceExportMetadata(BaseModel):
    """Host-path-free provenance and size facts for one execution export."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    created_at: datetime
    source_role: WorkspaceRole
    task_id: str
    task_manifest_hash: Sha256Digest
    candidate_id: str | None
    base_commit: GitObjectId
    patch_hash: Sha256Digest | None
    source_tree_id: GitObjectId
    source_index_digest: Sha256Digest
    workspace_digest: Sha256Digest
    content_manifest_byte_count: int = Field(ge=0)
    file_count: int = Field(ge=0)
    directory_count: int = Field(ge=0)
    executable_file_count: int = Field(ge=0)
    symlink_count: int = Field(ge=0)
    total_content_bytes: int = Field(ge=0)
    maximum_depth: int = Field(ge=0)
    exporter_version: Literal["workspace-exporter-v2"] = "workspace-exporter-v2"
    policy: WorkspaceExportPolicy
    policy_version: str
    policy_hash: Sha256Digest

    @field_validator("created_at")
    @classmethod
    def validate_created_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("created_at must be timezone-aware UTC")
        return value

    @field_validator("task_id", "policy_version")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        if not value or value != value.strip() or _contains_control(value):
            raise ValueError("identity values must be non-empty, trimmed, and printable")
        return value

    @model_validator(mode="after")
    def validate_role_identity_and_policy(self) -> Self:
        if self.source_role is WorkspaceRole.BASE:
            if self.candidate_id is not None or self.patch_hash is not None:
                raise ValueError("base exports must not carry candidate identity")
        elif self.candidate_id is None or self.patch_hash is None:
            raise ValueError("candidate exports require candidate and patch identity")
        if self.policy_version != self.policy.policy_version:
            raise ValueError("export policy version does not match the embedded policy")
        if self.policy_hash != canonical_model_digest(self.policy):
            raise ValueError("export policy hash does not match the embedded policy")
        return self


@dataclass(slots=True)
class RuntimeExecutionWorkspaceHandle:
    """Ephemeral execution path; this object must never be serialized."""

    workspace_id: str
    role: WorkspaceRole
    host_path: Path
    _usable: bool = field(default=True, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.workspace_id or self.workspace_id != self.workspace_id.strip():
            raise ValueError("workspace ID must be non-empty and trimmed")
        if not isinstance(self.host_path, Path) or not self.host_path.is_absolute():
            raise ValueError("execution workspace path must be absolute")

    @property
    def is_usable(self) -> bool:
        return self._usable

    def require_usable_path(self) -> Path:
        if not self._usable:
            raise RuntimeError(f"execution workspace {self.workspace_id} is unusable")
        return self.host_path

    def mark_unusable(self) -> None:
        self._usable = False


@dataclass(frozen=True, slots=True)
class PytestJUnitResultToken:
    """Runtime-only inode identity for PatchProof's reserved JUnit output file."""

    workspace_id: str
    logical_path: Literal[".patchproof-results/pytest-junit.xml"]
    max_bytes: int
    _directory_device: int = field(repr=False)
    _directory_inode: int = field(repr=False)
    _file_device: int = field(repr=False)
    _file_inode: int = field(repr=False)


@dataclass(frozen=True, slots=True)
class CapturedPytestJUnit:
    """Bounded exact JUnit bytes captured after inode revalidation."""

    logical_path: Literal[".patchproof-results/pytest-junit.xml"]
    data: bytes
    byte_count: int
    digest: str


@dataclass(slots=True)
class _ExecutionAllocation:
    workspace_id: str
    role: WorkspaceRole
    directory_name: str
    host_path: Path
    device: int
    inode: int
    handle: RuntimeExecutionWorkspaceHandle
    pytest_junit_token: PytestJUnitResultToken | None = None
    quarantined: bool = False


@dataclass(frozen=True, slots=True)
class _RetiredExecutionHandle:
    role: WorkspaceRole
    host_path: Path


class SecureExecutionWorkspaceManager:
    """Own and remove fresh 0700 execution trees without following links."""

    def __init__(
        self,
        root: Path,
        *,
        cleanup_max_entries: int = _DEFAULT_CLEANUP_MAX_ENTRIES,
        cleanup_max_depth: int = _DEFAULT_CLEANUP_MAX_DEPTH,
    ) -> None:
        _require_platform_support()
        for label, value in (
            ("cleanup entry limit", cleanup_max_entries),
            ("cleanup depth limit", cleanup_max_depth),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{label} must be a positive integer")
        self._root = _require_absolute_normalized_path(root, label="execution workspace root")
        root_metadata = _validate_owned_directory(self._root, required_mode=0o700)
        self._root_device = root_metadata.st_dev
        self._root_inode = root_metadata.st_ino
        self._allocations: dict[str, _ExecutionAllocation] = {}
        self._retired: dict[str, _RetiredExecutionHandle] = {}
        self._cleanup_max_entries = cleanup_max_entries
        self._cleanup_max_depth = cleanup_max_depth
        self._lock = threading.RLock()

    @classmethod
    def create(
        cls,
        root: Path,
        *,
        cleanup_max_entries: int = _DEFAULT_CLEANUP_MAX_ENTRIES,
        cleanup_max_depth: int = _DEFAULT_CLEANUP_MAX_DEPTH,
    ) -> SecureExecutionWorkspaceManager:
        _require_platform_support()
        normalized = _require_absolute_normalized_path(root, label="execution workspace root")
        _validate_owned_directory(normalized.parent, required_mode=None)
        try:
            os.mkdir(normalized, mode=0o700)
        except OSError as error:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.ALLOCATION_FAILED,
                f"could not create execution workspace root ({type(error).__name__})",
            ) from error
        try:
            os.chmod(normalized, 0o700, follow_symlinks=False)
            return cls(
                normalized,
                cleanup_max_entries=cleanup_max_entries,
                cleanup_max_depth=cleanup_max_depth,
            )
        except Exception:
            with suppress(OSError):
                os.rmdir(normalized)
            raise

    @property
    def root(self) -> Path:
        return self._root

    def reserve(self, role: WorkspaceRole) -> RuntimeExecutionWorkspaceHandle:
        if not isinstance(role, WorkspaceRole):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.ALLOCATION_FAILED,
                "execution workspace role is invalid",
            )
        with self._lock:
            root_fd = self._open_verified_root()
            try:
                for _attempt in range(100):
                    workspace_id = f"execution-{role.value}-{secrets.token_hex(_TOKEN_BYTES)}"
                    try:
                        os.mkdir(workspace_id, mode=0o700, dir_fd=root_fd)
                    except FileExistsError:
                        continue
                    break
                else:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.ALLOCATION_FAILED,
                        "could not allocate a unique execution workspace",
                    )
                allocation_fd = -1
                try:
                    allocation_fd = _open_directory_at(root_fd, workspace_id)
                    os.fchmod(allocation_fd, 0o700)
                    metadata = os.fstat(allocation_fd)
                    _validate_directory_metadata(
                        metadata,
                        label="execution workspace",
                        required_mode=0o700,
                    )
                    if metadata.st_dev != self._root_device:
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                            "execution workspace crosses its manager device",
                        )
                except Exception:
                    if allocation_fd >= 0:
                        os.close(allocation_fd)
                    with suppress(OSError):
                        os.rmdir(workspace_id, dir_fd=root_fd)
                    raise
                else:
                    os.close(allocation_fd)

                host_path = self._root / workspace_id
                handle = RuntimeExecutionWorkspaceHandle(workspace_id, role, host_path)
                self._allocations[workspace_id] = _ExecutionAllocation(
                    workspace_id=workspace_id,
                    role=role,
                    directory_name=workspace_id,
                    host_path=host_path,
                    device=metadata.st_dev,
                    inode=metadata.st_ino,
                    handle=handle,
                )
                return handle
            finally:
                os.close(root_fd)

    @contextmanager
    def open_for_population(
        self,
        handle: RuntimeExecutionWorkspaceHandle,
    ) -> Iterator[int]:
        with self._lock:
            allocation = self._allocation_for(handle)
            root_fd = self._open_verified_root()
            allocation_fd = -1
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                yield allocation_fd
            finally:
                if allocation_fd >= 0:
                    os.close(allocation_fd)
                os.close(root_fd)

    def invalidate(self, handle: RuntimeExecutionWorkspaceHandle) -> None:
        if not isinstance(handle, RuntimeExecutionWorkspaceHandle):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.CLEANUP_FAILED,
                "only execution workspace handles may be invalidated",
            )
        handle.mark_unusable()
        with self._lock:
            allocation = self._allocations.get(handle.workspace_id)
            if allocation is None:
                retired = self._retired.get(handle.workspace_id)
                if retired is None:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.CLEANUP_FAILED,
                        "execution workspace is not owned by this manager",
                    )
                if retired.role != handle.role or retired.host_path != handle.host_path:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.CLEANUP_FAILED,
                        "retired execution workspace identity changed",
                    )
                return
            self._validate_handle_identity(handle, allocation)
            root_fd = self._open_verified_root()
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                try:
                    remove_directory_contents_no_follow(
                        allocation_fd,
                        expected_device=allocation.device,
                        max_entries=self._cleanup_max_entries,
                        max_depth=self._cleanup_max_depth,
                    )
                finally:
                    os.close(allocation_fd)
                os.rmdir(allocation.directory_name, dir_fd=root_fd)
            except FileNotFoundError:
                pass
            except WorkspaceExportError:
                raise
            except OSError as error:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.CLEANUP_FAILED,
                    f"execution cleanup failed ({type(error).__name__})",
                ) from error
            finally:
                os.close(root_fd)
            self._allocations.pop(handle.workspace_id)
            self._retired[handle.workspace_id] = _RetiredExecutionHandle(
                role=allocation.role,
                host_path=allocation.host_path,
            )

    def quarantine(self, handle: RuntimeExecutionWorkspaceHandle) -> None:
        """Retain an unusable owned tree when container absence is unverified.

        Renaming within the owner-only root removes the original mount path without
        unlinking an inode that a surviving container may still hold. The manager
        keeps the allocation identity so a later explicit ``invalidate`` can remove
        it after container absence has been established independently.
        """

        if not isinstance(handle, RuntimeExecutionWorkspaceHandle):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.CLEANUP_FAILED,
                "only execution workspace handles may be quarantined",
            )
        handle.mark_unusable()
        with self._lock:
            allocation = self._allocations.get(handle.workspace_id)
            if allocation is None:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.CLEANUP_FAILED,
                    "execution workspace is not owned by this manager",
                )
            self._validate_handle_identity(handle, allocation)
            if allocation.quarantined:
                return

            root_fd = self._open_verified_root()
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                os.close(allocation_fd)
                quarantine_name: str | None = None
                for _attempt in range(16):
                    candidate = f".patchproof-quarantine-{secrets.token_hex(_TOKEN_BYTES)}"
                    try:
                        os.stat(candidate, dir_fd=root_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        quarantine_name = candidate
                        break
                if quarantine_name is None:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.CLEANUP_FAILED,
                        "could not reserve an execution-workspace quarantine name",
                    )
                os.rename(
                    allocation.directory_name,
                    quarantine_name,
                    src_dir_fd=root_fd,
                    dst_dir_fd=root_fd,
                )
                allocation.directory_name = quarantine_name
                allocation.host_path = self._root / quarantine_name
                allocation.handle.host_path = allocation.host_path
                allocation.quarantined = True
                quarantined = os.stat(
                    quarantine_name,
                    dir_fd=root_fd,
                    follow_symlinks=False,
                )
                if (
                    quarantined.st_dev != allocation.device
                    or quarantined.st_ino != allocation.inode
                ):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.CLEANUP_FAILED,
                        "quarantined execution workspace identity changed",
                    )
            except WorkspaceExportError:
                raise
            except OSError as error:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.CLEANUP_FAILED,
                    f"execution quarantine failed ({type(error).__name__})",
                ) from error
            finally:
                os.close(root_fd)

    def prepare_pytest_junit(
        self,
        handle: RuntimeExecutionWorkspaceHandle,
        *,
        max_bytes: int,
    ) -> PytestJUnitResultToken:
        """Precreate the one reserved JUnit file and retain its inode identity."""

        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                "JUnit byte limit must be a positive integer",
            )
        with self._lock:
            allocation = self._allocation_for(handle)
            if allocation.pytest_junit_token is not None:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    "JUnit output was already reserved for this execution workspace",
                )
            root_fd = self._open_verified_root()
            allocation_fd = -1
            result_directory_fd = -1
            result_file_fd = -1
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                os.mkdir(_RESULT_DIRECTORY_NAME, mode=0o700, dir_fd=allocation_fd)
                result_directory_fd = _open_directory_at(
                    allocation_fd,
                    _RESULT_DIRECTORY_NAME,
                )
                os.fchmod(result_directory_fd, 0o700)
                directory_metadata = os.fstat(result_directory_fd)
                _validate_directory_metadata(
                    directory_metadata,
                    label="reserved result directory",
                    required_mode=0o700,
                )
                if directory_metadata.st_dev != allocation.device:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "reserved result directory crosses the workspace device",
                    )
                result_file_fd = os.open(
                    _PYTEST_JUNIT_FILE_NAME,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | getattr(os, "O_CLOEXEC", 0),
                    0o600,
                    dir_fd=result_directory_fd,
                )
                os.fchmod(result_file_fd, 0o600)
                os.fsync(result_file_fd)
                file_metadata = os.fstat(result_file_fd)
                _validate_regular_destination(
                    file_metadata,
                    expected_mode=0o600,
                    expected_device=allocation.device,
                )
                if file_metadata.st_size != 0:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "reserved JUnit output was not created empty",
                    )
                token = PytestJUnitResultToken(
                    workspace_id=handle.workspace_id,
                    logical_path=_PYTEST_JUNIT_LOGICAL_PATH,
                    max_bytes=max_bytes,
                    _directory_device=directory_metadata.st_dev,
                    _directory_inode=directory_metadata.st_ino,
                    _file_device=file_metadata.st_dev,
                    _file_inode=file_metadata.st_ino,
                )
                allocation.pytest_junit_token = token
                return token
            except WorkspaceExportError:
                raise
            except OSError as error:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    f"could not reserve JUnit output ({type(error).__name__})",
                ) from error
            finally:
                if result_file_fd >= 0:
                    os.close(result_file_fd)
                if result_directory_fd >= 0:
                    os.close(result_directory_fd)
                if allocation_fd >= 0:
                    os.close(allocation_fd)
                os.close(root_fd)

    def read_pytest_junit(
        self,
        handle: RuntimeExecutionWorkspaceHandle,
        token: PytestJUnitResultToken,
    ) -> CapturedPytestJUnit:
        """Read bounded JUnit bytes only if the reserved path retained its inode."""

        with self._lock:
            allocation = self._allocation_for(handle)
            if (
                allocation.pytest_junit_token is not token
                or token.workspace_id != handle.workspace_id
            ):
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    "JUnit result token is not owned by this execution workspace",
                )
            root_fd = self._open_verified_root()
            allocation_fd = -1
            directory_fd = -1
            file_fd = -1
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                directory_fd = _open_directory_at(allocation_fd, _RESULT_DIRECTORY_NAME)
                directory_metadata = os.fstat(directory_fd)
                _validate_directory_metadata(
                    directory_metadata,
                    label="reserved result directory",
                    required_mode=0o700,
                )
                if (
                    directory_metadata.st_dev != token._directory_device
                    or directory_metadata.st_ino != token._directory_inode
                ):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "reserved result directory identity changed",
                    )
                file_fd = os.open(
                    _PYTEST_JUNIT_FILE_NAME,
                    os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                    dir_fd=directory_fd,
                )
                before = os.fstat(file_fd)
                _validate_regular_destination(
                    before,
                    expected_mode=0o600,
                    expected_device=token._file_device,
                )
                if before.st_ino != token._file_inode:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "reserved JUnit output file identity changed",
                    )
                if before.st_size > token.max_bytes:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                        "JUnit output exceeds its byte limit",
                    )
                chunks: list[bytes] = []
                byte_count = 0
                while True:
                    chunk = os.read(file_fd, min(_COPY_CHUNK_BYTES, token.max_bytes + 1))
                    if not chunk:
                        break
                    byte_count += len(chunk)
                    if byte_count > token.max_bytes:
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                            "JUnit output exceeds its byte limit",
                        )
                    chunks.append(chunk)
                after = os.fstat(file_fd)
                if (
                    after.st_dev != before.st_dev
                    or after.st_ino != before.st_ino
                    or after.st_size != before.st_size
                    or after.st_mtime_ns != before.st_mtime_ns
                    or after.st_ctime_ns != before.st_ctime_ns
                    or byte_count != before.st_size
                ):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "JUnit output changed while it was being read",
                    )
                data = b"".join(chunks)
                return CapturedPytestJUnit(
                    logical_path=_PYTEST_JUNIT_LOGICAL_PATH,
                    data=data,
                    byte_count=len(data),
                    digest=sha256_digest(data),
                )
            except WorkspaceExportError:
                raise
            except OSError as error:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    f"could not read reserved JUnit output ({type(error).__name__})",
                ) from error
            finally:
                if file_fd >= 0:
                    os.close(file_fd)
                if directory_fd >= 0:
                    os.close(directory_fd)
                if allocation_fd >= 0:
                    os.close(allocation_fd)
                os.close(root_fd)

    def _allocation_for(
        self,
        handle: RuntimeExecutionWorkspaceHandle,
    ) -> _ExecutionAllocation:
        allocation = self._allocations.get(handle.workspace_id)
        if allocation is None or not handle.is_usable:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                "execution workspace handle is not a live allocation",
            )
        self._validate_handle_identity(handle, allocation)
        return allocation

    @staticmethod
    def _validate_handle_identity(
        handle: RuntimeExecutionWorkspaceHandle,
        allocation: _ExecutionAllocation,
    ) -> None:
        if (
            handle is not allocation.handle
            or handle.role is not allocation.role
            or handle.host_path != allocation.host_path
        ):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                "execution workspace handle identity changed",
            )

    def _open_verified_root(self) -> int:
        metadata = _validate_owned_directory(self._root, required_mode=0o700)
        if metadata.st_dev != self._root_device or metadata.st_ino != self._root_inode:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                "execution workspace root identity changed",
            )
        root_fd = _open_directory(self._root)
        opened = os.fstat(root_fd)
        if opened.st_dev != self._root_device or opened.st_ino != self._root_inode:
            os.close(root_fd)
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                "opened execution workspace root identity changed",
            )
        return root_fd

    @staticmethod
    def _open_verified_allocation(
        root_fd: int,
        allocation: _ExecutionAllocation,
    ) -> int:
        allocation_fd = _open_directory_at(root_fd, allocation.directory_name)
        metadata = os.fstat(allocation_fd)
        try:
            _validate_directory_metadata(
                metadata,
                label="execution workspace",
                required_mode=0o700,
            )
            if metadata.st_dev != allocation.device or metadata.st_ino != allocation.inode:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    "execution workspace identity changed",
                )
        except Exception:
            os.close(allocation_fd)
            raise
        return allocation_fd


@dataclass(slots=True)
class ExecutionWorkspaceLease:
    """Successful export whose manager remains the sole cleanup authority."""

    runtime: RuntimeExecutionWorkspaceHandle
    metadata: ExecutionWorkspaceExportMetadata
    content_manifest_bytes: bytes
    _manager: SecureExecutionWorkspaceManager = field(repr=False)

    def close(self) -> None:
        self._manager.invalidate(self.runtime)

    def quarantine(self) -> None:
        self._manager.quarantine(self.runtime)

    def prepare_pytest_junit(self, *, max_bytes: int) -> PytestJUnitResultToken:
        return self._manager.prepare_pytest_junit(self.runtime, max_bytes=max_bytes)

    def read_pytest_junit(self, token: PytestJUnitResultToken) -> CapturedPytestJUnit:
        return self._manager.read_pytest_junit(self.runtime, token)

    def __enter__(self) -> ExecutionWorkspaceLease:
        self.runtime.require_usable_path()
        return self

    def __exit__(self, _type: object, _value: object, _traceback: object) -> None:
        self.close()


@dataclass(frozen=True, slots=True)
class _TrackedEntry:
    path: str
    parts: tuple[str, ...]
    mode: Literal["100644", "100755", "120000"]
    object_id: str

    @property
    def kind(self) -> WorkspaceEntryKind:
        return WorkspaceEntryKind.SYMLINK if self.mode == "120000" else WorkspaceEntryKind.REGULAR


@dataclass(frozen=True, slots=True)
class _NodeSnapshot:
    path: str
    kind: Literal["directory", "regular", "symlink"]
    device: int
    inode: int
    mode: int
    uid: int
    link_count: int
    byte_count: int
    mtime_ns: int
    ctime_ns: int
    symlink_target: bytes | None = None


@dataclass(frozen=True, slots=True)
class _GitSnapshot:
    head: str
    tree: str
    index_bytes: bytes


class WorkspaceExporter:
    """Copy one revalidated control workspace into a bounded execution lease."""

    def __init__(
        self,
        *,
        git: WorkspaceGitClient,
        control_workspaces: SecureWorkspaceManager,
        execution_workspaces: SecureExecutionWorkspaceManager,
        policy: WorkspaceExportPolicy,
        clock: Callable[[], datetime],
    ) -> None:
        self._git = git
        self._control_workspaces = control_workspaces
        self._execution_workspaces = execution_workspaces
        self._policy = policy
        self._clock = clock

    def export(
        self,
        source: MaterializedBaseWorkspace | MaterializedCandidateWorkspace,
    ) -> ExecutionWorkspaceLease:
        runtime, role, expected_tree = _validate_source_binding(source)
        initial_git = self._git_snapshot(runtime)
        if initial_git.head != source.metadata.base_commit or initial_git.tree != expected_tree:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_BINDING_MISMATCH,
                "control workspace commit or tree does not match its materialized identity",
            )
        tracked, directories = _parse_index(initial_git.index_bytes, self._policy)

        destination: RuntimeExecutionWorkspaceHandle | None = None
        try:
            with self._control_workspaces.open_materialized_directory(runtime) as source_fd:
                source_metadata = os.fstat(source_fd)
                _validate_directory_metadata(
                    source_metadata,
                    label="control workspace",
                    required_mode=0o700,
                )
                first_tree = _scan_control_tree(
                    source_fd,
                    tracked,
                    directories,
                    self._policy,
                )
                _validate_symlinks(tracked, directories, first_tree)
                destination = self._execution_workspaces.reserve(role)
                _require_disjoint_paths(runtime.host_path, destination.host_path)
                with self._execution_workspaces.open_for_population(destination) as destination_fd:
                    content_entries = _copy_entries(
                        source_fd=source_fd,
                        destination_fd=destination_fd,
                        tracked=tracked,
                        directories=directories,
                        source_snapshot=first_tree,
                        policy=self._policy,
                    )
                    try:
                        _verify_execution_tree(
                            destination_fd,
                            content_entries,
                            directories,
                        )
                    except OSError as error:
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                            f"could not verify the exported tree ({type(error).__name__})",
                        ) from error
                second_tree = _scan_control_tree(
                    source_fd,
                    tracked,
                    directories,
                    self._policy,
                )
                if second_tree != first_tree:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.SOURCE_CHANGED,
                        "control workspace changed while it was being exported",
                    )

            final_git = self._git_snapshot(runtime)
            if final_git != initial_git:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.SOURCE_CHANGED,
                    "control workspace index or tree changed while it was being exported",
                )
            manifest = WorkspaceContentManifest(entries=content_entries)
            manifest_bytes = canonical_json_bytes(manifest)
            if len(manifest_bytes) > self._policy.max_manifest_bytes:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                    "workspace content manifest exceeds the export policy",
                )
            metadata = _build_metadata(
                source=source,
                git_snapshot=initial_git,
                manifest=manifest,
                manifest_bytes=manifest_bytes,
                directories=directories,
                policy=self._policy,
                created_at=self._clock(),
            )
            return ExecutionWorkspaceLease(
                runtime=destination,
                metadata=metadata,
                content_manifest_bytes=manifest_bytes,
                _manager=self._execution_workspaces,
            )
        except WorkspaceExportError as error:
            _cleanup_failed_export(self._execution_workspaces, destination, error)
            raise
        except Exception as error:
            wrapped = WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                f"unexpected export boundary failure ({type(error).__name__})",
            )
            _cleanup_failed_export(self._execution_workspaces, destination, wrapped)
            raise wrapped from error

    def _git_snapshot(self, runtime: RuntimeWorkspaceHandle) -> _GitSnapshot:
        head = self._run_git(runtime, ("rev-parse", "--verify", "HEAD^{commit}"))
        tree = self._run_git(runtime, ("write-tree",))
        index = self._run_git(runtime, ("ls-files", "--stage", "-v", "-z"))
        unstaged = self._run_git(
            runtime,
            ("diff", "--quiet", "--no-ext-diff", "--no-textconv", "--"),
            permit_dirty=True,
        )
        if unstaged.returncode == 1:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_DIRTY,
                "control workspace contains tracked changes outside its index",
            )
        return _GitSnapshot(
            head=_parse_object_id(head.stdout),
            tree=_parse_object_id(tree.stdout),
            index_bytes=index.stdout,
        )

    def _run_git(
        self,
        runtime: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
        *,
        permit_dirty: bool = False,
    ) -> GitCommandOutcome:
        try:
            outcome = self._git.run_workspace(runtime, arguments)
        except Exception as error:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_GIT_FAILED,
                f"trusted Git inspection failed ({type(error).__name__})",
            ) from error
        if (
            outcome.terminal_state is not GitTerminalState.EXITED
            or outcome.returncode is None
            or outcome.stdout_truncated
            or outcome.stderr_truncated
            or outcome.monitored_workspace_bytes is None
        ):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_GIT_FAILED,
                f"bounded Git inspection ended as {outcome.terminal_state.value}",
            )
        if outcome.returncode != 0 and not (permit_dirty and outcome.returncode == 1):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_GIT_FAILED,
                "trusted Git inspection exited unsuccessfully",
            )
        return outcome


def _validate_source_binding(
    source: MaterializedBaseWorkspace | MaterializedCandidateWorkspace,
) -> tuple[RuntimeWorkspaceHandle, WorkspaceRole, str]:
    if isinstance(source, MaterializedBaseWorkspace):
        runtime = source.runtime
        role = WorkspaceRole.BASE
        expected_tree = source.metadata.tree_id
    elif isinstance(source, MaterializedCandidateWorkspace):
        runtime = source.runtime
        role = WorkspaceRole.CANDIDATE
        expected_tree = source.metadata.tree_id
    else:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_BINDING_MISMATCH,
            "export source must be a materialized base or candidate workspace",
        )
    if (
        not runtime.is_usable
        or runtime.role is not role
        or source.metadata.workspace_id != runtime.workspace_id
    ):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_BINDING_MISMATCH,
            "materialized workspace runtime identity does not match its metadata",
        )
    return runtime, role, expected_tree


def _parse_index(
    output: bytes,
    policy: WorkspaceExportPolicy,
) -> tuple[tuple[_TrackedEntry, ...], frozenset[str]]:
    if not output:
        return (), frozenset()
    if not output.endswith(b"\0"):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.MALFORMED_INDEX,
            "Git index listing is not NUL terminated",
        )

    entries: list[_TrackedEntry] = []
    seen_paths: set[str] = set()
    collision_keys: dict[tuple[str, ...], str] = {}
    directories: set[str] = set()
    for record in output[:-1].split(b"\0"):
        index_state, separator, stage_record = record.partition(b" ")
        if not separator or len(index_state) != 1:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.MALFORMED_INDEX,
                "Git index entry is missing its tracked-state marker",
            )
        if index_state != b"H":
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                "Git index contains assume-unchanged, skip-worktree, or unsupported state",
            )
        try:
            header, path_bytes = stage_record.split(b"\t", maxsplit=1)
            mode_bytes, object_id_bytes, stage = header.split(b" ")
            mode_text = mode_bytes.decode("ascii")
            object_id = object_id_bytes.decode("ascii")
        except (UnicodeDecodeError, ValueError) as error:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.MALFORMED_INDEX,
                "Git index entry has an invalid shape",
            ) from error
        if stage != b"0":
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
                "Git index contains a non-stage-zero entry",
            )
        if mode_text == "160000":
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
                "Git index contains an unsupported gitlink",
            )
        if mode_text not in {"100644", "100755", "120000"}:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
                "Git index contains an unsupported entry mode",
            )
        if _GIT_OBJECT_ID_PATTERN.fullmatch(object_id) is None or set(object_id) == {"0"}:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.MALFORMED_INDEX,
                "Git index contains an invalid object ID",
            )
        try:
            path_text = path_bytes.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSAFE_PATH,
                "tracked path is not valid UTF-8",
            ) from error
        path_text = _validate_logical_path(path_text, policy=policy)
        if path_text in seen_paths:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.MALFORMED_INDEX,
                "Git index contains a duplicate tracked path",
            )
        seen_paths.add(path_text)
        parts = tuple(path_text.split("/"))
        for depth in range(1, len(parts) + 1):
            prefix_path = "/".join(parts[:depth])
            collision_key = tuple(part.casefold() for part in parts[:depth])
            previous = collision_keys.get(collision_key)
            if previous is not None and previous != prefix_path:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.UNSAFE_PATH,
                    "tracked paths collide under portable case folding",
                )
            collision_keys[collision_key] = prefix_path
        for depth in range(1, len(parts)):
            directories.add("/".join(parts[:depth]))
        entries.append(
            _TrackedEntry(
                path=path_text,
                parts=parts,
                mode=mode_text,  # type: ignore[arg-type]
                object_id=object_id,
            )
        )

    entries.sort(key=lambda entry: entry.path.encode("utf-8"))
    leaf_keys = {tuple(part.casefold() for part in entry.parts) for entry in entries}
    for key in leaf_keys:
        if any(key[:depth] in leaf_keys for depth in range(1, len(key))):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSAFE_PATH,
                "tracked paths contain a portable file/directory collision",
            )
    if len(entries) > policy.max_files:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.LIMIT_EXCEEDED,
            "tracked file count exceeds the export policy",
        )
    if len(entries) + len(directories) > policy.max_entries:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.LIMIT_EXCEEDED,
            "materialized entry count exceeds the export policy",
        )
    return tuple(entries), frozenset(directories)


def _scan_control_tree(
    root_fd: int,
    tracked: tuple[_TrackedEntry, ...],
    directories: frozenset[str],
    policy: WorkspaceExportPolicy,
) -> Mapping[str, _NodeSnapshot]:
    expected = {entry.path: entry for entry in tracked}
    root_metadata = os.fstat(root_fd)
    root_device = root_metadata.st_dev
    snapshots: dict[str, _NodeSnapshot] = {}
    git_seen = False

    def walk(directory_fd: int, prefix: tuple[str, ...]) -> None:
        nonlocal git_seen
        with os.scandir(directory_fd) as iterator:
            directory_entries = sorted(iterator, key=lambda item: os.fsencode(item.name))
        for directory_entry in directory_entries:
            name_bytes = os.fsencode(directory_entry.name)
            try:
                name = name_bytes.decode("utf-8")
            except UnicodeDecodeError as error:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.UNSAFE_PATH,
                    "workspace entry name is not valid UTF-8",
                ) from error
            parts = (*prefix, name)
            path = "/".join(parts)
            if not prefix and name == ".git":
                metadata = directory_entry.stat(follow_symlinks=False)
                if not stat.S_ISDIR(metadata.st_mode):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                        "control workspace .git entry is not a real directory",
                    )
                if metadata.st_dev != root_device or metadata.st_uid != os.geteuid():
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                        "control workspace .git ownership or device changed",
                    )
                git_seen = True
                continue
            _validate_logical_path(path, policy=policy)
            metadata = directory_entry.stat(follow_symlinks=False)
            _validate_node_identity(metadata, root_device=root_device, path_kind="source")
            if stat.S_ISDIR(metadata.st_mode):
                if path not in directories:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.UNTRACKED_ENTRY,
                        "control workspace contains an untracked directory",
                    )
                if stat.S_IMODE(metadata.st_mode) & 0o022:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                        "control workspace directory is writable by group or other users",
                    )
                child_fd = _open_directory_at(directory_fd, name)
                try:
                    opened = os.fstat(child_fd)
                    if opened.st_dev != metadata.st_dev or opened.st_ino != metadata.st_ino:
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                            "control workspace directory changed during traversal",
                        )
                    snapshots[path] = _node_snapshot(path, "directory", opened)
                    walk(child_fd, parts)
                finally:
                    os.close(child_fd)
                continue

            tracked_entry = expected.get(path)
            if tracked_entry is None:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.UNTRACKED_ENTRY,
                    "control workspace contains an untracked entry",
                )
            if tracked_entry.kind is WorkspaceEntryKind.REGULAR:
                if not stat.S_ISREG(metadata.st_mode):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
                        "tracked regular entry is a link or special file",
                    )
                if metadata.st_nlink != 1:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                        "tracked regular entry has an unexpected hard link",
                    )
                executable = bool(stat.S_IMODE(metadata.st_mode) & 0o111)
                if executable != (tracked_entry.mode == "100755"):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.SOURCE_DIRTY,
                        "tracked executable semantics do not match the Git index",
                    )
                if stat.S_IMODE(metadata.st_mode) & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
                        "tracked regular entry has special permission bits",
                    )
                if metadata.st_size > policy.max_file_bytes:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                        "tracked regular entry exceeds the per-file byte limit",
                    )
                snapshots[path] = _node_snapshot(path, "regular", metadata)
            elif tracked_entry.kind is WorkspaceEntryKind.SYMLINK:
                if not stat.S_ISLNK(metadata.st_mode) or metadata.st_nlink != 1:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
                        "tracked symlink entry has an unexpected filesystem type",
                    )
                target = os.readlink(name_bytes, dir_fd=directory_fd)
                if not isinstance(
                    target, bytes
                ):  # pragma: no cover - bytes input requires bytes output
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                        "symlink target was not returned as bytes",
                    )
                if len(target) > policy.max_symlink_target_bytes:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                        "tracked symlink target exceeds the byte limit",
                    )
                snapshots[path] = _node_snapshot(
                    path,
                    "symlink",
                    metadata,
                    byte_count=len(target),
                    symlink_target=target,
                )
            else:  # pragma: no cover - enum exhaustiveness
                raise AssertionError("unsupported tracked entry kind")

    walk(root_fd, ())
    if not git_seen:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
            "control workspace is missing its expected .git directory",
        )
    expected_nodes = set(expected) | set(directories)
    if set(snapshots) != expected_nodes:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
            "control workspace does not exactly match its stage-zero index",
        )
    total_bytes = sum(
        snapshot.byte_count
        for snapshot in snapshots.values()
        if snapshot.kind in {"regular", "symlink"}
    )
    if total_bytes > policy.max_total_content_bytes:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.LIMIT_EXCEEDED,
            "tracked content exceeds the total export byte limit",
        )
    return snapshots


def _validate_symlinks(
    tracked: tuple[_TrackedEntry, ...],
    directories: frozenset[str],
    snapshots: Mapping[str, _NodeSnapshot],
) -> None:
    tracked_paths = {entry.path for entry in tracked}
    valid_targets = tracked_paths | set(directories)
    lexical_targets: dict[str, tuple[str, ...]] = {}
    for entry in tracked:
        if entry.kind is not WorkspaceEntryKind.SYMLINK:
            continue
        target_bytes = snapshots[entry.path].symlink_target
        if target_bytes is None:  # pragma: no cover - scan invariant
            raise AssertionError("symlink snapshot lacks a target")
        try:
            target = target_bytes.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSAFE_SYMLINK,
                "symlink target is not valid UTF-8",
            ) from error
        if (
            not target
            or target.startswith(("/", "\\"))
            or "\\" in target
            or _contains_control(target)
            or unicodedata.normalize("NFC", target) != target
            or _WINDOWS_DRIVE_PATTERN.fullmatch(target.split("/", maxsplit=1)[0]) is not None
        ):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSAFE_SYMLINK,
                "symlink target must be a printable NFC relative POSIX path",
            )
        resolved = list(entry.parts[:-1])
        for part in target.split("/"):
            if part in {"", "."}:
                continue
            if part == "..":
                if not resolved:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.UNSAFE_SYMLINK,
                        "symlink target escapes the tracked execution tree",
                    )
                resolved.pop()
            else:
                _validate_path_component(part)
                resolved.append(part)
        resolved_path = "/".join(resolved)
        if not resolved_path or resolved_path not in valid_targets:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSAFE_SYMLINK,
                "symlink target does not identify a tracked internal entry",
            )
        lexical_targets[entry.path] = tuple(resolved)

    for source_path, target_parts in lexical_targets.items():
        pending = list(target_parts)
        visited = {source_path}
        while pending:
            matched_path: str | None = None
            matched_depth = 0
            for depth in range(1, len(pending) + 1):
                candidate = "/".join(pending[:depth])
                if candidate in lexical_targets:
                    matched_path = candidate
                    matched_depth = depth
                    break
            if matched_path is None:
                break
            if matched_path in visited:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.UNSAFE_SYMLINK,
                    "tracked symlinks contain a resolution cycle",
                )
            visited.add(matched_path)
            pending = [*lexical_targets[matched_path], *pending[matched_depth:]]
            if len(visited) > len(lexical_targets) + 1:  # pragma: no cover - defensive bound
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.UNSAFE_SYMLINK,
                    "tracked symlink resolution exceeded its bound",
                )
        resolved_path = "/".join(pending)
        if resolved_path not in valid_targets:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.UNSAFE_SYMLINK,
                "symlink resolution leaves the tracked execution tree",
            )


def _copy_entries(
    *,
    source_fd: int,
    destination_fd: int,
    tracked: tuple[_TrackedEntry, ...],
    directories: frozenset[str],
    source_snapshot: Mapping[str, _NodeSnapshot],
    policy: WorkspaceExportPolicy,
) -> tuple[WorkspaceContentEntry, ...]:
    destination_device = os.fstat(destination_fd).st_dev
    destination_directories: dict[str, tuple[int, int]] = {}
    for directory in sorted(directories, key=lambda value: (value.count("/"), value.encode())):
        parts = tuple(directory.split("/"))
        parent_fd = _open_directory_chain(
            destination_fd,
            parts[:-1],
            destination_directories,
            expected_device=destination_device,
            source_snapshots=None,
        )
        try:
            name = parts[-1]
            os.mkdir(name, mode=0o700, dir_fd=parent_fd)
            child_fd = _open_directory_at(parent_fd, name)
            try:
                os.fchmod(child_fd, 0o700)
                metadata = os.fstat(child_fd)
                _validate_directory_metadata(
                    metadata,
                    label="exported directory",
                    required_mode=0o700,
                )
                if metadata.st_dev != destination_device:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "exported directory crosses the destination device",
                    )
                destination_directories[directory] = (metadata.st_dev, metadata.st_ino)
            finally:
                os.close(child_fd)
        except OSError as error:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                f"could not create an exported directory ({type(error).__name__})",
            ) from error
        finally:
            os.close(parent_fd)

    content_entries: list[WorkspaceContentEntry] = []
    total_bytes = 0
    for tracked_entry in tracked:
        source_parent_fd = _open_source_parent(source_fd, tracked_entry.parts, source_snapshot)
        destination_parent_fd = _open_directory_chain(
            destination_fd,
            tracked_entry.parts[:-1],
            destination_directories,
            expected_device=destination_device,
            source_snapshots=None,
        )
        try:
            snapshot = source_snapshot[tracked_entry.path]
            if tracked_entry.kind is WorkspaceEntryKind.REGULAR:
                content_digest, byte_count = _copy_regular_file(
                    source_parent_fd=source_parent_fd,
                    destination_parent_fd=destination_parent_fd,
                    name=tracked_entry.parts[-1],
                    snapshot=snapshot,
                    executable=tracked_entry.mode == "100755",
                    destination_device=destination_device,
                    policy=policy,
                    current_total=total_bytes,
                )
            else:
                content_digest, byte_count = _copy_symlink(
                    source_parent_fd=source_parent_fd,
                    destination_parent_fd=destination_parent_fd,
                    name=tracked_entry.parts[-1],
                    snapshot=snapshot,
                    destination_device=destination_device,
                )
            total_bytes += byte_count
            if total_bytes > policy.max_total_content_bytes:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                    "copied content exceeded the total export byte limit",
                )
            content_entries.append(
                WorkspaceContentEntry(
                    path=tracked_entry.path,
                    kind=tracked_entry.kind,
                    git_mode=tracked_entry.mode,
                    git_object_id=tracked_entry.object_id,
                    byte_count=byte_count,
                    content_digest=content_digest,
                )
            )
        finally:
            os.close(source_parent_fd)
            os.close(destination_parent_fd)
    return tuple(content_entries)


def _copy_regular_file(
    *,
    source_parent_fd: int,
    destination_parent_fd: int,
    name: str,
    snapshot: _NodeSnapshot,
    executable: bool,
    destination_device: int,
    policy: WorkspaceExportPolicy,
    current_total: int,
) -> tuple[str, int]:
    source_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    destination_flags = (
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        source_file_fd = os.open(name, source_flags, dir_fd=source_parent_fd)
    except OSError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
            f"could not open a tracked file without following links ({type(error).__name__})",
        ) from error
    destination_file_fd = -1
    try:
        opened_source = os.fstat(source_file_fd)
        _require_same_snapshot(opened_source, snapshot)
        output_mode = _OWNER_ONLY_EXECUTABLE_MODE if executable else _OWNER_ONLY_FILE_MODE
        destination_file_fd = os.open(
            name,
            destination_flags,
            output_mode,
            dir_fd=destination_parent_fd,
        )
        os.fchmod(destination_file_fd, output_mode)
        opened_destination = os.fstat(destination_file_fd)
        _validate_regular_destination(
            opened_destination,
            expected_mode=output_mode,
            expected_device=destination_device,
        )
        digest = hashlib.sha256()
        copied = 0
        while True:
            chunk = os.read(source_file_fd, _COPY_CHUNK_BYTES)
            if not chunk:
                break
            copied += len(chunk)
            if (
                copied > snapshot.byte_count
                or copied > policy.max_file_bytes
                or current_total + copied > policy.max_total_content_bytes
            ):
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                    "tracked file changed size or exceeded an export byte limit",
                )
            digest.update(chunk)
            _write_all(destination_file_fd, chunk)
        if copied != snapshot.byte_count:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.SOURCE_CHANGED,
                "tracked file changed size during export",
            )
        os.fsync(destination_file_fd)
        _require_same_snapshot(os.fstat(source_file_fd), snapshot)
        final_destination = os.fstat(destination_file_fd)
        _validate_regular_destination(
            final_destination,
            expected_mode=output_mode,
            expected_device=destination_device,
        )
        if (
            final_destination.st_ino != opened_destination.st_ino
            or final_destination.st_size != copied
        ):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                "exported file identity or size changed while it was written",
            )
        return f"sha256:{digest.hexdigest()}", copied
    except OSError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            f"could not copy a tracked file safely ({type(error).__name__})",
        ) from error
    finally:
        if destination_file_fd >= 0:
            os.close(destination_file_fd)
        os.close(source_file_fd)


def _copy_symlink(
    *,
    source_parent_fd: int,
    destination_parent_fd: int,
    name: str,
    snapshot: _NodeSnapshot,
    destination_device: int,
) -> tuple[str, int]:
    target = snapshot.symlink_target
    if target is None:  # pragma: no cover - scan invariant
        raise AssertionError("symlink snapshot lacks a target")
    current_metadata = os.stat(name, dir_fd=source_parent_fd, follow_symlinks=False)
    _require_same_snapshot(current_metadata, snapshot)
    current_target = os.readlink(os.fsencode(name), dir_fd=source_parent_fd)
    if current_target != target:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_CHANGED,
            "tracked symlink target changed during export",
        )
    try:
        os.symlink(target, os.fsencode(name), dir_fd=destination_parent_fd)
        destination_metadata = os.stat(name, dir_fd=destination_parent_fd, follow_symlinks=False)
    except OSError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            f"could not create a tracked symlink safely ({type(error).__name__})",
        ) from error
    if (
        not stat.S_ISLNK(destination_metadata.st_mode)
        or destination_metadata.st_uid != os.geteuid()
        or destination_metadata.st_dev != destination_device
        or destination_metadata.st_nlink != 1
        or os.readlink(os.fsencode(name), dir_fd=destination_parent_fd) != target
    ):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            "exported symlink identity or target is invalid",
        )
    return sha256_digest(target), len(target)


def _verify_execution_tree(
    root_fd: int,
    entries: tuple[WorkspaceContentEntry, ...],
    directories: frozenset[str],
) -> None:
    expected = {entry.path: entry for entry in entries}
    root_device = os.fstat(root_fd).st_dev
    observed: set[str] = set()

    def walk(directory_fd: int, prefix: tuple[str, ...]) -> None:
        with os.scandir(directory_fd) as iterator:
            children = sorted(iterator, key=lambda item: os.fsencode(item.name))
        for child in children:
            name_bytes = os.fsencode(child.name)
            try:
                name = name_bytes.decode("utf-8")
            except UnicodeDecodeError as error:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    "exported entry name is not valid UTF-8",
                ) from error
            path = "/".join((*prefix, name))
            metadata = child.stat(follow_symlinks=False)
            if metadata.st_dev != root_device or metadata.st_uid != os.geteuid():
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    "exported entry ownership or device is invalid",
                )
            if stat.S_ISDIR(metadata.st_mode):
                if path not in directories or stat.S_IMODE(metadata.st_mode) != 0o700:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "exported directory is unexpected or has an unsafe mode",
                    )
                child_fd = _open_directory_at(directory_fd, name)
                try:
                    opened = os.fstat(child_fd)
                    _validate_directory_metadata(
                        opened,
                        label="exported directory",
                        required_mode=0o700,
                    )
                    if opened.st_dev != root_device or opened.st_ino != metadata.st_ino:
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                            "exported directory changed during verification",
                        )
                    walk(child_fd, (*prefix, name))
                    after = os.fstat(child_fd)
                    if _stable_stat_fields(after) != _stable_stat_fields(opened):
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                            "exported directory changed during verification",
                        )
                finally:
                    os.close(child_fd)
                observed.add(path)
                continue
            entry = expected.get(path)
            if entry is None:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                    "execution workspace contains an unexpected entry",
                )
            if entry.kind is WorkspaceEntryKind.REGULAR:
                expected_mode = 0o700 if entry.git_mode == "100755" else 0o600
                _validate_regular_destination(
                    metadata,
                    expected_mode=expected_mode,
                    expected_device=root_device,
                )
                file_fd = os.open(
                    name,
                    os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                    dir_fd=directory_fd,
                )
                try:
                    opened = os.fstat(file_fd)
                    _validate_regular_destination(
                        opened,
                        expected_mode=expected_mode,
                        expected_device=root_device,
                    )
                    if opened.st_ino != metadata.st_ino:
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                            "exported file changed during verification",
                        )
                    digest, byte_count = _digest_file(file_fd)
                    after = os.fstat(file_fd)
                    if _stable_stat_fields(after) != _stable_stat_fields(opened):
                        raise WorkspaceExportError(
                            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                            "exported file changed during verification",
                        )
                finally:
                    os.close(file_fd)
                if digest != entry.content_digest or byte_count != entry.byte_count:
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "exported file content does not match its manifest",
                    )
            else:
                target = os.readlink(name_bytes, dir_fd=directory_fd)
                after = child.stat(follow_symlinks=False)
                if (
                    not stat.S_ISLNK(metadata.st_mode)
                    or metadata.st_nlink != 1
                    or _stable_stat_fields(after) != _stable_stat_fields(metadata)
                    or sha256_digest(target) != entry.content_digest
                    or len(target) != entry.byte_count
                ):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "exported symlink does not match its manifest",
                    )
            observed.add(path)

    walk(root_fd, ())
    if observed != set(expected) | set(directories):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            "execution workspace does not exactly match its content manifest",
        )


def _build_metadata(
    *,
    source: MaterializedBaseWorkspace | MaterializedCandidateWorkspace,
    git_snapshot: _GitSnapshot,
    manifest: WorkspaceContentManifest,
    manifest_bytes: bytes,
    directories: frozenset[str],
    policy: WorkspaceExportPolicy,
    created_at: datetime,
) -> ExecutionWorkspaceExportMetadata:
    executable_count = sum(entry.git_mode == "100755" for entry in manifest.entries)
    symlink_count = sum(entry.kind is WorkspaceEntryKind.SYMLINK for entry in manifest.entries)
    maximum_depth = max((entry.path.count("/") + 1 for entry in manifest.entries), default=0)
    if isinstance(source, MaterializedBaseWorkspace):
        candidate_id = None
        patch_hash = None
        task_id = source.metadata.task_id
        task_manifest_hash = source.metadata.task_manifest_hash
        base_commit = source.metadata.base_commit
        role = WorkspaceRole.BASE
    else:
        candidate_id = source.metadata.candidate_id
        patch_hash = source.metadata.patch_hash
        task_id = source.metadata.task_id
        task_manifest_hash = source.metadata.task_manifest_hash
        base_commit = source.metadata.base_commit
        role = WorkspaceRole.CANDIDATE
    return ExecutionWorkspaceExportMetadata(
        created_at=created_at,
        source_role=role,
        task_id=task_id,
        task_manifest_hash=task_manifest_hash,
        candidate_id=candidate_id,
        base_commit=base_commit,
        patch_hash=patch_hash,
        source_tree_id=git_snapshot.tree,
        source_index_digest=sha256_digest(git_snapshot.index_bytes),
        workspace_digest=sha256_digest(manifest_bytes),
        content_manifest_byte_count=len(manifest_bytes),
        file_count=len(manifest.entries),
        directory_count=len(directories),
        executable_file_count=executable_count,
        symlink_count=symlink_count,
        total_content_bytes=sum(entry.byte_count for entry in manifest.entries),
        maximum_depth=maximum_depth,
        policy=policy,
        policy_version=policy.policy_version,
        policy_hash=canonical_model_digest(policy),
    )


def _open_source_parent(
    root_fd: int,
    parts: tuple[str, ...],
    snapshots: Mapping[str, _NodeSnapshot],
) -> int:
    return _open_directory_chain(
        root_fd,
        parts[:-1],
        {},
        expected_device=os.fstat(root_fd).st_dev,
        source_snapshots=snapshots,
    )


def _open_directory_chain(
    root_fd: int,
    parts: tuple[str, ...],
    expected_directories: Mapping[str, tuple[int, int]],
    *,
    expected_device: int,
    source_snapshots: Mapping[str, _NodeSnapshot] | None,
) -> int:
    current_fd = os.dup(root_fd)
    traversed: list[str] = []
    try:
        for part in parts:
            next_fd = _open_directory_at(current_fd, part)
            os.close(current_fd)
            current_fd = next_fd
            traversed.append(part)
            path = "/".join(traversed)
            metadata = os.fstat(current_fd)
            if metadata.st_dev != expected_device:
                raise WorkspaceExportError(
                    WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
                    "directory traversal crossed a filesystem device",
                )
            if source_snapshots is not None:
                snapshot = source_snapshots[path]
                _require_same_snapshot(metadata, snapshot)
            else:
                identity = expected_directories.get(path)
                if identity is None or identity != (metadata.st_dev, metadata.st_ino):
                    raise WorkspaceExportError(
                        WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                        "exported directory identity changed during traversal",
                    )
        return current_fd
    except Exception:
        os.close(current_fd)
        raise


def _node_snapshot(
    path: str,
    kind: Literal["directory", "regular", "symlink"],
    metadata: os.stat_result,
    *,
    byte_count: int | None = None,
    symlink_target: bytes | None = None,
) -> _NodeSnapshot:
    return _NodeSnapshot(
        path=path,
        kind=kind,
        device=metadata.st_dev,
        inode=metadata.st_ino,
        mode=metadata.st_mode,
        uid=metadata.st_uid,
        link_count=metadata.st_nlink,
        byte_count=metadata.st_size if byte_count is None else byte_count,
        mtime_ns=metadata.st_mtime_ns,
        ctime_ns=metadata.st_ctime_ns,
        symlink_target=symlink_target,
    )


def _stable_stat_fields(metadata: os.stat_result) -> tuple[int, ...]:
    """Return inode facts that must remain stable across one bounded read."""

    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_uid,
        metadata.st_gid,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _require_same_snapshot(metadata: os.stat_result, snapshot: _NodeSnapshot) -> None:
    current = _node_snapshot(snapshot.path, snapshot.kind, metadata)
    comparable = (
        current.device,
        current.inode,
        current.mode,
        current.uid,
        current.link_count,
        current.byte_count,
        current.mtime_ns,
        current.ctime_ns,
    )
    expected = (
        snapshot.device,
        snapshot.inode,
        snapshot.mode,
        snapshot.uid,
        snapshot.link_count,
        snapshot.byte_count,
        snapshot.mtime_ns,
        snapshot.ctime_ns,
    )
    if comparable != expected:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_CHANGED,
            "control workspace entry identity changed during export",
        )


def _validate_node_identity(
    metadata: os.stat_result,
    *,
    root_device: int,
    path_kind: str,
) -> None:
    if metadata.st_uid != os.geteuid() or metadata.st_dev != root_device:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION,
            f"{path_kind} entry ownership or device is invalid",
        )


def _validate_regular_destination(
    metadata: os.stat_result,
    *,
    expected_mode: int,
    expected_device: int,
) -> None:
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_dev != expected_device
        or metadata.st_nlink != 1
        or stat.S_IMODE(metadata.st_mode) != expected_mode
    ):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            "exported regular file identity or mode is invalid",
        )


def _digest_file(file_fd: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    byte_count = 0
    while True:
        chunk = os.read(file_fd, _COPY_CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
        byte_count += len(chunk)
    return f"sha256:{digest.hexdigest()}", byte_count


def _write_all(file_fd: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(file_fd, remaining)
        if written <= 0:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
                "short write while exporting a tracked file",
            )
        remaining = remaining[written:]


def _parse_object_id(output: bytes) -> str:
    try:
        object_id = output.decode("ascii").strip()
    except UnicodeDecodeError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_GIT_FAILED,
            "Git returned a non-ASCII object ID",
        ) from error
    if _GIT_OBJECT_ID_PATTERN.fullmatch(object_id) is None:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.SOURCE_GIT_FAILED,
            "Git returned an invalid full object ID",
        )
    return object_id


def _validate_logical_path(value: str, *, policy: WorkspaceExportPolicy | None) -> str:
    if unicodedata.normalize("NFC", value) != value:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.UNSAFE_PATH,
            "tracked path is not Unicode NFC-normalized",
        )
    if not value or value.startswith(("/", "\\")) or "\\" in value or _contains_control(value):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.UNSAFE_PATH,
            "tracked path must be a printable relative POSIX path",
        )
    parts = tuple(value.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.UNSAFE_PATH,
            "tracked path must be canonical and must not traverse parents",
        )
    if _WINDOWS_DRIVE_PATTERN.fullmatch(parts[0]) is not None:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.UNSAFE_PATH,
            "tracked path contains a Windows drive prefix",
        )
    if PurePosixPath(value).as_posix() != value:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.UNSAFE_PATH,
            "tracked path is not canonical",
        )
    for part in parts:
        _validate_path_component(part)
    if policy is not None:
        if len(value.encode("utf-8")) > policy.max_path_bytes:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                "tracked path exceeds the export path-byte limit",
            )
        if any(len(part.encode("utf-8")) > policy.max_component_bytes for part in parts):
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                "tracked path component exceeds the export byte limit",
            )
        if len(parts) > policy.max_depth:
            raise WorkspaceExportError(
                WorkspaceExportFailureKind.LIMIT_EXCEEDED,
                "tracked path exceeds the export depth limit",
            )
    return value


def _validate_path_component(component: str) -> None:
    folded = component.casefold()
    reserved_stem = folded.rstrip(" .").split(".", maxsplit=1)[0]
    if (
        folded == ".git"
        or folded == _RESULT_DIRECTORY_NAME
        or component != component.rstrip(" .")
        or ":" in component
        or reserved_stem in _WINDOWS_RESERVED_STEMS
    ):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.UNSAFE_PATH,
            "tracked path contains a reserved component",
        )


def _contains_control(value: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def _require_disjoint_paths(source: Path, destination: Path) -> None:
    if (
        source == destination
        or source.is_relative_to(destination)
        or destination.is_relative_to(source)
    ):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            "control and execution workspace paths must be disjoint",
        )


def _cleanup_failed_export(
    manager: SecureExecutionWorkspaceManager,
    destination: RuntimeExecutionWorkspaceHandle | None,
    error: WorkspaceExportError,
) -> None:
    if destination is None:
        return
    try:
        manager.invalidate(destination)
    except Exception:
        error.add_note("execution workspace cleanup failed; the destination remains unusable")


def _require_platform_support() -> None:
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.ALLOCATION_FAILED,
            "secure execution export requires POSIX no-follow directory descriptors",
        )


def _require_absolute_normalized_path(path: Path, *, label: str) -> Path:
    if not isinstance(path, Path) or not path.is_absolute() or ".." in path.parts:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.ALLOCATION_FAILED,
            f"{label} must be an absolute normalized path",
        )
    if path.parent == path or not path.name:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.ALLOCATION_FAILED,
            f"{label} must not be the filesystem root",
        )
    try:
        parent = path.parent.resolve(strict=True)
    except OSError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.ALLOCATION_FAILED,
            f"{label} parent is unavailable",
        ) from error
    if parent != path.parent:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.ALLOCATION_FAILED,
            f"{label} parent must not traverse symlinks",
        )
    return path


def _validate_owned_directory(path: Path, *, required_mode: int | None) -> os.stat_result:
    try:
        metadata = path.lstat()
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.ALLOCATION_FAILED,
            f"owned directory is unavailable ({type(error).__name__})",
        ) from error
    if resolved != path:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.ALLOCATION_FAILED,
            "owned directory path must not traverse symlinks",
        )
    _validate_directory_metadata(
        metadata,
        label="owned directory",
        required_mode=required_mode,
    )
    return metadata


def _validate_directory_metadata(
    metadata: os.stat_result,
    *,
    label: str,
    required_mode: int | None,
) -> None:
    if not stat.S_ISDIR(metadata.st_mode):
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            f"{label} must be a real directory",
        )
    if metadata.st_uid != os.geteuid():
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            f"{label} must be owned by the current user",
        )
    if required_mode is not None and stat.S_IMODE(metadata.st_mode) != required_mode:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            f"{label} must have mode {required_mode:04o}",
        )


def _open_directory(path: Path) -> int:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(path, flags)
    except OSError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            f"could not open a directory without following links ({type(error).__name__})",
        ) from error


def _open_directory_at(parent_fd: int, name: str) -> int:
    if not name or "/" in name or name in {".", ".."}:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            "directory entry name is not canonical",
        )
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as error:
        raise WorkspaceExportError(
            WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION,
            f"could not open a directory entry without following links ({type(error).__name__})",
        ) from error


__all__ = [
    "MAX_WORKSPACE_CONTENT_MANIFEST_BYTES",
    "CapturedPytestJUnit",
    "ExecutionWorkspaceExportMetadata",
    "ExecutionWorkspaceLease",
    "PytestJUnitResultToken",
    "RuntimeExecutionWorkspaceHandle",
    "SecureExecutionWorkspaceManager",
    "WorkspaceContentEntry",
    "WorkspaceContentManifest",
    "WorkspaceEntryKind",
    "WorkspaceExportError",
    "WorkspaceExportFailureKind",
    "WorkspaceExportPolicy",
    "WorkspaceExporter",
]
