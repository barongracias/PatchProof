"""Production runtime for bounded Git-only workspace operations.

This module is trusted control-plane code. It accepts only the small Git command
surface required by :mod:`patchproof.sandbox.workspaces`; it never runs files from
the repository. Every Git process has an isolated environment, disables hooks and
known external integrations, forbids transport protocols, and is monitored for
time, output, and active workspace size.

Each checkout is a standalone, run-local control repository whose primary object
directory is local and whose alternates file points at the acquired object store.
Candidate Git objects and index state therefore write only below the disposable
workspace. The command allowlist treats the alternate as read-only and integration
tests prove byte-for-byte stability, but the host user can still write to the cache;
a read-only mount is required for a stronger immutability boundary.
"""

from __future__ import annotations

import os
import re
import secrets
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from patchproof.sandbox.filesystem import (
    TrustedExecutableError,
    inspect_trusted_executable,
    remove_directory_contents_no_follow,
    require_unchanged_trusted_executable,
)
from patchproof.sandbox.git import RepositoryHandle
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessRequestError,
    DirectorySizeLimit,
    ProcessTerminalReason,
    run_trusted_process,
)
from patchproof.sandbox.workspaces import (
    GitCommandOutcome,
    GitTerminalState,
    RuntimeWorkspaceHandle,
    TrustedBareRepositoryHandle,
    WorkspaceRole,
)

_OWNER_ONLY_MODE: Final = 0o700
_TOKEN_BYTES: Final = 16
_CLEANUP_MAX_ENTRIES: Final = 1_000_000
_CLEANUP_MAX_DEPTH: Final = 4_096
_GIT_OBJECT_ID_PATTERN: Final = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_APPLY_POLICY_ARGUMENTS: Final = (
    "--no-unsafe-paths",
    "--no-3way",
    "--no-reject",
    "--no-recount",
    "--no-ignore-space-change",
    "--no-ignore-whitespace",
    "--whitespace=nowarn",
    "--no-allow-overlap",
    "--no-inaccurate-eof",
    "--no-unidiff-zero",
    "--no-allow-empty",
)
_CANONICAL_DIFF_ARGUMENTS: Final = (
    "diff",
    "--cached",
    "--binary",
    "--full-index",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--no-indent-heuristic",
    "--diff-algorithm=myers",
    "--unified=3",
    "--inter-hunk-context=0",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--no-relative",
    "--ignore-submodules=none",
)
_NUMSTAT_DIFF_ARGUMENTS: Final = (
    "diff",
    "--cached",
    "--numstat",
    "-z",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--no-relative",
    "--ignore-submodules=none",
)


class WorkspaceRuntimeError(RuntimeError):
    """Base class for trusted workspace-runtime failures."""


class WorkspaceRuntimeSecurityError(WorkspaceRuntimeError):
    """Raised when a filesystem or command invariant no longer holds."""


@dataclass(frozen=True, slots=True)
class WorkspaceRuntimePolicy:
    """Resource bounds and trusted executable for Git workspace operations."""

    git_executable: Path = Path("/usr/bin/git")
    command_timeout_seconds: float = 120.0
    stdout_max_bytes: int = 16 * 1024 * 1024
    stderr_max_bytes: int = 2 * 1024 * 1024
    max_workspace_bytes: int = 512 * 1024 * 1024
    max_patch_bytes: int = 16 * 1024 * 1024
    poll_interval_seconds: float = 0.01
    termination_grace_seconds: float = 0.1
    policy_version: str = "workspace-runtime-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.git_executable, Path) or not self.git_executable.is_absolute():
            raise ValueError("git_executable must be an absolute pathlib.Path")
        _require_positive_finite("command timeout", self.command_timeout_seconds)
        _require_positive_integer("stdout limit", self.stdout_max_bytes)
        _require_positive_integer("stderr limit", self.stderr_max_bytes)
        _require_positive_integer("workspace limit", self.max_workspace_bytes)
        _require_positive_integer("patch limit", self.max_patch_bytes)
        _require_positive_finite("poll interval", self.poll_interval_seconds)
        _require_nonnegative_finite("termination grace", self.termination_grace_seconds)
        if (
            not isinstance(self.policy_version, str)
            or not self.policy_version
            or self.policy_version != self.policy_version.strip()
        ):
            raise ValueError("policy_version must be non-empty and trimmed")


@dataclass(frozen=True, slots=True)
class RawGitCommandStep:
    """Exact bounded evidence from one underlying Git process."""

    arguments: tuple[str, ...]
    returncode: int | None
    stdout: bytes
    stderr: bytes
    terminal_state: GitTerminalState
    stdout_truncated: bool
    stderr_truncated: bool
    monitored_workspace_bytes: int | None


@dataclass(frozen=True, slots=True)
class RawGitCommandOutcome:
    """Resource-classified Git outcome retaining exact bounded captured prefixes."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    terminal_state: GitTerminalState
    stdout_truncated: bool
    stderr_truncated: bool
    monitored_workspace_bytes: int | None
    steps: tuple[RawGitCommandStep, ...]


@dataclass(slots=True)
class _Allocation:
    workspace_id: str
    role: WorkspaceRole
    directory_name: str
    checkout_path: Path
    directory_device: int
    directory_inode: int
    handle: RuntimeWorkspaceHandle
    checkout_device: int | None = None
    checkout_inode: int | None = None
    alternate_path: Path | None = None
    alternate_device: int | None = None
    alternate_inode: int | None = None


@dataclass(frozen=True, slots=True)
class _RetiredHandle:
    role: WorkspaceRole
    checkout_path: Path


class SecureWorkspaceManager:
    """Own fresh 0700 workspace envelopes and delete them without following links."""

    def __init__(self, root: Path) -> None:
        self._require_platform_support()
        self._root = _require_absolute_normalized_path(root, label="workspace root")
        root_metadata = _validate_owned_directory(self._root, required_mode=_OWNER_ONLY_MODE)
        self._root_device = root_metadata.st_dev
        self._root_inode = root_metadata.st_ino
        self._allocations: dict[str, _Allocation] = {}
        self._retired: dict[str, _RetiredHandle] = {}
        self._lock = threading.RLock()

    @classmethod
    def create(cls, root: Path) -> SecureWorkspaceManager:
        """Atomically create a new owner-only workspace root and manage it."""

        cls._require_platform_support()
        normalized_root = _require_absolute_normalized_path(root, label="workspace root")
        parent = normalized_root.parent
        _validate_owned_directory(parent, required_mode=None)
        try:
            os.mkdir(normalized_root, mode=_OWNER_ONLY_MODE)
        except OSError as error:
            raise WorkspaceRuntimeSecurityError(
                f"could not create fresh workspace root: {type(error).__name__}"
            ) from error
        try:
            os.chmod(normalized_root, _OWNER_ONLY_MODE, follow_symlinks=False)
            return cls(normalized_root)
        except Exception:
            with suppress(OSError):
                os.rmdir(normalized_root)
            raise

    @staticmethod
    def _require_platform_support() -> None:
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
            raise WorkspaceRuntimeSecurityError(
                "secure workspace management requires POSIX no-follow directory descriptors"
            )

    @property
    def root(self) -> Path:
        """Return the runtime-only owner-controlled root path."""

        return self._root

    def reserve(self, role: WorkspaceRole) -> RuntimeWorkspaceHandle:
        """Reserve a fresh 0700 envelope whose checkout path does not yet exist."""

        if not isinstance(role, WorkspaceRole):
            raise WorkspaceRuntimeSecurityError("workspace role must be a WorkspaceRole")
        with self._lock:
            root_fd = self._open_verified_root()
            try:
                for _attempt in range(100):
                    token = secrets.token_hex(_TOKEN_BYTES)
                    workspace_id = f"{role.value}-{token}"
                    directory_name = workspace_id
                    try:
                        os.mkdir(directory_name, mode=_OWNER_ONLY_MODE, dir_fd=root_fd)
                    except FileExistsError:
                        continue
                    break
                else:
                    raise WorkspaceRuntimeError("could not allocate a unique workspace ID")

                directory_fd = -1
                try:
                    directory_fd = _open_directory_at(root_fd, directory_name)
                    os.fchmod(directory_fd, _OWNER_ONLY_MODE)
                    metadata = os.fstat(directory_fd)
                    _validate_owned_directory_metadata(
                        metadata,
                        label="workspace allocation",
                        required_mode=_OWNER_ONLY_MODE,
                    )
                except Exception:
                    if directory_fd >= 0:
                        os.close(directory_fd)
                    os.rmdir(directory_name, dir_fd=root_fd)
                    raise
                else:
                    os.close(directory_fd)

                checkout_path = self._root / directory_name / "checkout"
                handle = RuntimeWorkspaceHandle(
                    workspace_id=workspace_id,
                    role=role,
                    host_path=checkout_path,
                )
                self._allocations[workspace_id] = _Allocation(
                    workspace_id=workspace_id,
                    role=role,
                    directory_name=directory_name,
                    checkout_path=checkout_path,
                    directory_device=metadata.st_dev,
                    directory_inode=metadata.st_ino,
                    handle=handle,
                )
                return handle
            finally:
                os.close(root_fd)

    def reserved_for_path(self, checkout_path: Path) -> RuntimeWorkspaceHandle:
        """Resolve an exact reserved checkout path before ``git worktree add``."""

        normalized = _require_absolute_normalized_path(
            checkout_path,
            label="reserved checkout path",
        )
        with self._lock:
            allocation = next(
                (item for item in self._allocations.values() if item.checkout_path == normalized),
                None,
            )
            if allocation is None:
                raise WorkspaceRuntimeSecurityError(
                    "Git worktree target is not a current workspace reservation"
                )
            self._validate_handle(allocation.handle, allocation)
            root_fd = self._open_verified_root()
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                try:
                    try:
                        os.stat("checkout", dir_fd=allocation_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        raise WorkspaceRuntimeSecurityError(
                            "reserved checkout path unexpectedly already exists"
                        )
                finally:
                    os.close(allocation_fd)
            finally:
                os.close(root_fd)
            return allocation.handle

    def accept_materialized(self, workspace: RuntimeWorkspaceHandle) -> None:
        """Record and restrict the real checkout directory created by Git."""

        with self._lock:
            allocation = self._allocation_for(workspace)
            root_fd = self._open_verified_root()
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                try:
                    checkout_fd = _open_directory_at(allocation_fd, "checkout")
                    try:
                        os.fchmod(checkout_fd, _OWNER_ONLY_MODE)
                        metadata = os.fstat(checkout_fd)
                        _validate_owned_directory_metadata(
                            metadata,
                            label="materialized checkout",
                            required_mode=_OWNER_ONLY_MODE,
                        )
                        if metadata.st_dev != allocation.directory_device:
                            raise WorkspaceRuntimeSecurityError(
                                "materialized checkout crosses the workspace allocation device"
                            )
                        allocation.checkout_device = metadata.st_dev
                        allocation.checkout_inode = metadata.st_ino
                    finally:
                        os.close(checkout_fd)
                finally:
                    os.close(allocation_fd)
            finally:
                os.close(root_fd)

    def configure_read_only_alternate(
        self,
        workspace: RuntimeWorkspaceHandle,
        object_directory: Path,
    ) -> None:
        """Write one exact alternate path into a run-local Git object directory."""

        normalized_object_directory = _require_absolute_normalized_path(
            object_directory,
            label="alternate object directory",
        )
        if (
            normalized_object_directory == self._root
            or normalized_object_directory.is_relative_to(self._root)
            or self._root.is_relative_to(normalized_object_directory)
        ):
            raise WorkspaceRuntimeSecurityError(
                "alternate object directory and workspace root must be disjoint"
            )
        alternate_metadata = _validate_owned_directory(
            normalized_object_directory,
            required_mode=None,
        )
        encoded_path = os.fsencode(normalized_object_directory)
        if b"\0" in encoded_path or b"\n" in encoded_path or b"\r" in encoded_path:
            raise WorkspaceRuntimeSecurityError(
                "alternate object directory contains an unsupported control byte"
            )

        with self._lock:
            allocation = self._allocation_for(workspace)
            if allocation.checkout_device is None or allocation.checkout_inode is None:
                raise WorkspaceRuntimeSecurityError("workspace has not been materialized")
            if allocation.alternate_path is not None:
                raise WorkspaceRuntimeSecurityError("workspace alternate is already configured")

            root_fd = self._open_verified_root()
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                try:
                    checkout_fd = _open_directory_at(allocation_fd, "checkout")
                    try:
                        git_fd = _open_directory_at(checkout_fd, ".git")
                        try:
                            objects_fd = _open_directory_at(git_fd, "objects")
                            try:
                                info_fd = _open_or_create_owned_directory_at(
                                    objects_fd,
                                    "info",
                                )
                                try:
                                    _write_new_file_at(
                                        info_fd,
                                        "alternates",
                                        encoded_path + b"\n",
                                    )
                                finally:
                                    os.close(info_fd)
                            finally:
                                os.close(objects_fd)
                        finally:
                            os.close(git_fd)
                    finally:
                        os.close(checkout_fd)
                finally:
                    os.close(allocation_fd)
            finally:
                os.close(root_fd)

            allocation.alternate_path = normalized_object_directory
            allocation.alternate_device = alternate_metadata.st_dev
            allocation.alternate_inode = alternate_metadata.st_ino

    def validate_materialized(self, workspace: RuntimeWorkspaceHandle) -> Path:
        """Revalidate root, allocation, and checkout identities before each Git call."""

        with self._lock:
            allocation = self._allocation_for(workspace)
            if allocation.checkout_device is None or allocation.checkout_inode is None:
                raise WorkspaceRuntimeSecurityError("workspace has not been materialized")
            if (
                allocation.alternate_path is None
                or allocation.alternate_device is None
                or allocation.alternate_inode is None
            ):
                raise WorkspaceRuntimeSecurityError("workspace alternate is not configured")
            alternate_metadata = _validate_owned_directory(
                allocation.alternate_path,
                required_mode=None,
            )
            if (
                alternate_metadata.st_dev != allocation.alternate_device
                or alternate_metadata.st_ino != allocation.alternate_inode
            ):
                raise WorkspaceRuntimeSecurityError("alternate object directory identity changed")
            root_fd = self._open_verified_root()
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                try:
                    checkout_fd = _open_directory_at(allocation_fd, "checkout")
                    try:
                        metadata = os.fstat(checkout_fd)
                        _validate_owned_directory_metadata(
                            metadata,
                            label="materialized checkout",
                            required_mode=_OWNER_ONLY_MODE,
                        )
                        if (
                            metadata.st_dev != allocation.checkout_device
                            or metadata.st_ino != allocation.checkout_inode
                        ):
                            raise WorkspaceRuntimeSecurityError(
                                "materialized checkout identity changed"
                            )
                    finally:
                        os.close(checkout_fd)
                finally:
                    os.close(allocation_fd)
            finally:
                os.close(root_fd)
            return allocation.checkout_path

    @contextmanager
    def open_materialized_directory(
        self,
        workspace: RuntimeWorkspaceHandle,
    ) -> Iterator[int]:
        """Yield an inode-bound no-follow checkout descriptor while holding its lease."""

        with self._lock:
            allocation = self._allocation_for(workspace)
            if allocation.checkout_device is None or allocation.checkout_inode is None:
                raise WorkspaceRuntimeSecurityError("workspace has not been materialized")
            root_fd = self._open_verified_root()
            allocation_fd = -1
            checkout_fd = -1
            try:
                allocation_fd = self._open_verified_allocation(root_fd, allocation)
                checkout_fd = _open_directory_at(allocation_fd, "checkout")
                metadata = os.fstat(checkout_fd)
                _validate_owned_directory_metadata(
                    metadata,
                    label="materialized checkout",
                    required_mode=_OWNER_ONLY_MODE,
                )
                if (
                    metadata.st_dev != allocation.checkout_device
                    or metadata.st_ino != allocation.checkout_inode
                ):
                    raise WorkspaceRuntimeSecurityError("materialized checkout identity changed")
                yield checkout_fd
            finally:
                if checkout_fd >= 0:
                    os.close(checkout_fd)
                if allocation_fd >= 0:
                    os.close(allocation_fd)
                os.close(root_fd)

    def invalidate(self, workspace: RuntimeWorkspaceHandle) -> None:
        """Permanently invalidate and idempotently remove one owned workspace tree."""

        if not isinstance(workspace, RuntimeWorkspaceHandle):
            raise WorkspaceRuntimeSecurityError(
                "only RuntimeWorkspaceHandle instances may be invalidated"
            )
        workspace.mark_unusable()
        with self._lock:
            allocation = self._allocations.get(workspace.workspace_id)
            if allocation is None:
                retired = self._retired.get(workspace.workspace_id)
                if retired is None:
                    raise WorkspaceRuntimeSecurityError("workspace is not owned by this manager")
                if retired.role != workspace.role or retired.checkout_path != workspace.host_path:
                    raise WorkspaceRuntimeSecurityError("retired workspace handle identity changed")
                return
            self._validate_handle_identity(workspace, allocation)

            root_fd = self._open_verified_root()
            try:
                try:
                    allocation_fd = self._open_verified_allocation(root_fd, allocation)
                except FileNotFoundError:
                    allocation_fd = -1
                if allocation_fd >= 0:
                    try:
                        try:
                            remove_directory_contents_no_follow(
                                allocation_fd,
                                expected_device=allocation.directory_device,
                                max_entries=_CLEANUP_MAX_ENTRIES,
                                max_depth=_CLEANUP_MAX_DEPTH,
                            )
                        except (OSError, ValueError) as error:
                            raise WorkspaceRuntimeSecurityError(
                                "bounded workspace cleanup failed"
                            ) from error
                    finally:
                        os.close(allocation_fd)
                    with suppress(FileNotFoundError):
                        os.rmdir(allocation.directory_name, dir_fd=root_fd)
            finally:
                os.close(root_fd)

            self._allocations.pop(workspace.workspace_id)
            self._retired[workspace.workspace_id] = _RetiredHandle(
                role=allocation.role,
                checkout_path=allocation.checkout_path,
            )

    def _allocation_for(self, workspace: RuntimeWorkspaceHandle) -> _Allocation:
        allocation = self._allocations.get(workspace.workspace_id)
        if allocation is None:
            raise WorkspaceRuntimeSecurityError("workspace is not a live manager allocation")
        self._validate_handle(workspace, allocation)
        return allocation

    @staticmethod
    def _validate_handle(
        workspace: RuntimeWorkspaceHandle,
        allocation: _Allocation,
    ) -> None:
        if not workspace.is_usable:
            raise WorkspaceRuntimeSecurityError("workspace handle is unusable")
        SecureWorkspaceManager._validate_handle_identity(workspace, allocation)

    @staticmethod
    def _validate_handle_identity(
        workspace: RuntimeWorkspaceHandle,
        allocation: _Allocation,
    ) -> None:
        if (
            workspace is not allocation.handle
            or workspace.role != allocation.role
            or workspace.host_path != allocation.checkout_path
        ):
            raise WorkspaceRuntimeSecurityError("workspace handle identity changed")

    def _open_verified_root(self) -> int:
        metadata = _validate_owned_directory(self._root, required_mode=_OWNER_ONLY_MODE)
        if metadata.st_dev != self._root_device or metadata.st_ino != self._root_inode:
            raise WorkspaceRuntimeSecurityError("workspace root identity changed")
        root_fd = _open_directory(self._root)
        opened = os.fstat(root_fd)
        try:
            _validate_owned_directory_metadata(
                opened,
                label="opened workspace root",
                required_mode=_OWNER_ONLY_MODE,
            )
            if opened.st_dev != self._root_device or opened.st_ino != self._root_inode:
                raise WorkspaceRuntimeSecurityError("opened workspace root identity changed")
        except Exception:
            os.close(root_fd)
            raise
        return root_fd

    @staticmethod
    def _open_verified_allocation(root_fd: int, allocation: _Allocation) -> int:
        allocation_fd = _open_directory_at(root_fd, allocation.directory_name)
        metadata = os.fstat(allocation_fd)
        try:
            _validate_owned_directory_metadata(
                metadata,
                label="workspace allocation",
                required_mode=_OWNER_ONLY_MODE,
            )
            if (
                metadata.st_dev != allocation.directory_device
                or metadata.st_ino != allocation.directory_inode
            ):
                raise WorkspaceRuntimeSecurityError("workspace allocation identity changed")
        except Exception:
            os.close(allocation_fd)
            raise
        return allocation_fd


class BoundedWorkspaceGitClient:
    """Production Git client for the narrow workspace orchestration protocol."""

    def __init__(
        self,
        *,
        policy: WorkspaceRuntimePolicy,
        workspaces: SecureWorkspaceManager,
    ) -> None:
        self._policy = policy
        self._workspaces = workspaces
        self._environment = _workspace_git_environment()
        try:
            self._git_executable_identity = inspect_trusted_executable(self._policy.git_executable)
        except TrustedExecutableError as error:
            raise WorkspaceRuntimeSecurityError(
                "Git executable does not satisfy the trusted-file policy"
            ) from error

    def materialize_workspace(
        self,
        repository: TrustedBareRepositoryHandle,
        workspace: RuntimeWorkspaceHandle,
        base_commit: str,
    ) -> GitCommandOutcome:
        """Copy a standalone control repository and detach it at the exact commit."""

        handle = _validate_repository_handle(repository, self._workspaces.root)
        if base_commit != handle.resolved_commit:
            raise WorkspaceRuntimeSecurityError("workspace commit differs from acquired commit")
        checkout_path = workspace.require_usable_path()
        reserved = self._workspaces.reserved_for_path(checkout_path)
        if reserved is not workspace:
            raise WorkspaceRuntimeSecurityError("workspace reservation identity changed")

        init_arguments = (
            "init",
            "--quiet",
            "--initial-branch=patchproof-internal",
            str(checkout_path),
        )
        initialized = self._execute(
            cwd=checkout_path.parent,
            arguments=init_arguments,
            monitored_path=checkout_path,
            allow_missing_workspace=True,
        )
        if not _is_normal_success(initialized):
            return initialized

        self._workspaces.accept_materialized(workspace)
        self._workspaces.configure_read_only_alternate(
            workspace,
            handle.bare_path / "objects",
        )
        self._workspaces.validate_materialized(workspace)
        checkout_arguments = ("checkout", "--detach", "--force", base_commit)
        checkout = self._execute(
            cwd=checkout_path,
            arguments=checkout_arguments,
            monitored_path=checkout_path,
            allow_missing_workspace=False,
        )
        return _combine_outcomes(initialized, checkout)

    def run_workspace(
        self,
        workspace: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
        *,
        stdin: bytes | None = None,
    ) -> GitCommandOutcome:
        """Run one allowlisted, bounded Git inspection or exact patch command."""

        workspace_path = self._workspaces.validate_materialized(workspace)
        _validate_workspace_command(arguments, stdin=stdin)
        if stdin is not None and len(stdin) > self._policy.max_patch_bytes:
            raise WorkspaceRuntimeSecurityError("Git stdin exceeds the workspace patch limit")
        return self._execute(
            cwd=workspace_path,
            arguments=arguments,
            monitored_path=workspace_path,
            allow_missing_workspace=False,
            stdin=stdin,
        )

    def _execute(
        self,
        *,
        cwd: Path,
        arguments: tuple[str, ...],
        monitored_path: Path,
        allow_missing_workspace: bool,
        stdin: bytes | None = None,
    ) -> RawGitCommandOutcome:
        command = (*self._git_prefix(), "-C", str(cwd), *arguments)
        try:
            require_unchanged_trusted_executable(
                self._policy.git_executable,
                self._git_executable_identity,
            )
        except TrustedExecutableError as error:
            raise WorkspaceRuntimeSecurityError(
                "trusted Git executable identity changed before invocation"
            ) from error
        try:
            result = run_trusted_process(
                command,
                cwd=cwd,
                env=self._environment,
                stdin=stdin,
                limits=BoundedProcessLimits(
                    timeout_seconds=self._policy.command_timeout_seconds,
                    stdout_max_bytes=self._policy.stdout_max_bytes,
                    stderr_max_bytes=self._policy.stderr_max_bytes,
                    stdin_max_bytes=self._policy.max_patch_bytes,
                    directory=DirectorySizeLimit(
                        path=monitored_path,
                        max_bytes=self._policy.max_workspace_bytes,
                        allow_missing=allow_missing_workspace,
                    ),
                    poll_interval_seconds=self._policy.poll_interval_seconds,
                    termination_grace_seconds=self._policy.termination_grace_seconds,
                ),
            )
        except BoundedProcessRequestError as error:
            try:
                require_unchanged_trusted_executable(
                    self._policy.git_executable,
                    self._git_executable_identity,
                )
            except TrustedExecutableError as identity_error:
                raise WorkspaceRuntimeSecurityError(
                    "trusted Git executable identity changed during failed invocation"
                ) from identity_error
            raise WorkspaceRuntimeSecurityError("invalid bounded Git process request") from error
        except Exception as error:
            try:
                require_unchanged_trusted_executable(
                    self._policy.git_executable,
                    self._git_executable_identity,
                )
            except TrustedExecutableError as identity_error:
                raise WorkspaceRuntimeSecurityError(
                    "trusted Git executable identity changed during failed invocation"
                ) from identity_error
            raise WorkspaceRuntimeSecurityError(
                f"bounded Git process runner raised {type(error).__name__}"
            ) from error
        try:
            require_unchanged_trusted_executable(
                self._policy.git_executable,
                self._git_executable_identity,
            )
        except TrustedExecutableError as error:
            raise WorkspaceRuntimeSecurityError(
                "trusted Git executable identity changed during invocation"
            ) from error

        terminal_state = _map_terminal_state(result.terminal_reason)
        step = RawGitCommandStep(
            arguments=arguments,
            returncode=result.return_code,
            stdout=result.stdout.data,
            stderr=result.stderr.data,
            terminal_state=terminal_state,
            stdout_truncated=result.stdout.truncated,
            stderr_truncated=result.stderr.truncated,
            monitored_workspace_bytes=result.monitored_directory_bytes,
        )
        return RawGitCommandOutcome(
            returncode=step.returncode,
            stdout=step.stdout,
            stderr=step.stderr,
            terminal_state=step.terminal_state,
            stdout_truncated=step.stdout_truncated,
            stderr_truncated=step.stderr_truncated,
            monitored_workspace_bytes=step.monitored_workspace_bytes,
            steps=(step,),
        )

    def _git_prefix(self) -> tuple[str, ...]:
        return (
            str(self._policy.git_executable),
            "-c",
            "credential.helper=",
            "-c",
            "credential.interactive=never",
            "-c",
            f"core.attributesFile={os.devnull}",
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "core.fsmonitor=",
            "-c",
            "core.untrackedCache=false",
            "-c",
            "diff.external=",
            "-c",
            "filter.lfs.clean=",
            "-c",
            "filter.lfs.smudge=",
            "-c",
            "filter.lfs.process=",
            "-c",
            "filter.lfs.required=false",
            "-c",
            "protocol.allow=never",
            "-c",
            "protocol.file.allow=never",
            "-c",
            "protocol.https.allow=never",
            "-c",
            "submodule.recurse=false",
            "-c",
            "fetch.recurseSubmodules=false",
            "-c",
            "init.templateDir=",
            "-c",
            "core.pager=cat",
        )


def _is_normal_success(outcome: RawGitCommandOutcome) -> bool:
    return (
        outcome.terminal_state is GitTerminalState.EXITED
        and outcome.returncode == 0
        and not outcome.stdout_truncated
        and not outcome.stderr_truncated
        and outcome.monitored_workspace_bytes is not None
    )


def _combine_outcomes(
    first: RawGitCommandOutcome,
    second: RawGitCommandOutcome,
) -> RawGitCommandOutcome:
    measurements = (
        value
        for value in (
            first.monitored_workspace_bytes,
            second.monitored_workspace_bytes,
        )
        if value is not None
    )
    measured_values = tuple(measurements)
    return RawGitCommandOutcome(
        returncode=second.returncode,
        stdout=first.stdout + second.stdout,
        stderr=first.stderr + second.stderr,
        terminal_state=second.terminal_state,
        stdout_truncated=first.stdout_truncated or second.stdout_truncated,
        stderr_truncated=first.stderr_truncated or second.stderr_truncated,
        monitored_workspace_bytes=max(measured_values) if measured_values else None,
        steps=first.steps + second.steps,
    )


def _map_terminal_state(reason: ProcessTerminalReason) -> GitTerminalState:
    mapping = {
        ProcessTerminalReason.EXITED: GitTerminalState.EXITED,
        ProcessTerminalReason.START_FAILED: GitTerminalState.START_FAILED,
        ProcessTerminalReason.TIMED_OUT: GitTerminalState.TIMED_OUT,
        ProcessTerminalReason.STDOUT_LIMIT_EXCEEDED: GitTerminalState.STDOUT_LIMIT_EXCEEDED,
        ProcessTerminalReason.STDERR_LIMIT_EXCEEDED: GitTerminalState.STDERR_LIMIT_EXCEEDED,
        ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED: (GitTerminalState.WORKSPACE_LIMIT_EXCEEDED),
        ProcessTerminalReason.DIRECTORY_MONITOR_ERROR: (GitTerminalState.WORKSPACE_MONITOR_ERROR),
        ProcessTerminalReason.PROCESS_MONITOR_ERROR: GitTerminalState.PROCESS_MONITOR_ERROR,
    }
    return mapping[reason]


def _validate_workspace_command(arguments: tuple[str, ...], *, stdin: bytes | None) -> None:
    if not arguments:
        raise WorkspaceRuntimeSecurityError("empty Git command is forbidden")
    command = arguments[0]
    if command == "rev-parse":
        allowed = {
            ("rev-parse", "--verify", "HEAD^{commit}"),
            ("rev-parse", "--verify", "HEAD^{tree}"),
        }
        if arguments not in allowed or stdin is not None:
            raise WorkspaceRuntimeSecurityError("unsupported rev-parse command")
        return
    if command == "status":
        if arguments != ("status", "--porcelain=v2", "--untracked-files=all", "-z"):
            raise WorkspaceRuntimeSecurityError("unsupported status command")
        if stdin is not None:
            raise WorkspaceRuntimeSecurityError("status does not accept stdin")
        return
    if command == "ls-files":
        if (
            arguments
            not in {
                ("ls-files", "--stage", "-z"),
                ("ls-files", "--stage", "-v", "-z"),
            }
            or stdin is not None
        ):
            raise WorkspaceRuntimeSecurityError("unsupported ls-files command")
        return
    if command == "write-tree":
        if arguments != ("write-tree",) or stdin is not None:
            raise WorkspaceRuntimeSecurityError("unsupported write-tree command")
        return
    if command == "apply":
        _validate_apply_command(arguments, stdin=stdin)
        return
    if command == "diff":
        if stdin is not None:
            raise WorkspaceRuntimeSecurityError("diff does not accept stdin")
        if arguments == ("diff", "--quiet", "--no-ext-diff", "--no-textconv", "--"):
            return
        if _matches_object_diff(arguments, prefix=_CANONICAL_DIFF_ARGUMENTS):
            return
        if _matches_object_diff(arguments, prefix=_NUMSTAT_DIFF_ARGUMENTS):
            return
        raise WorkspaceRuntimeSecurityError("unsupported exact diff command")
    raise WorkspaceRuntimeSecurityError(f"unsupported workspace Git command: {command}")


def _validate_apply_command(arguments: tuple[str, ...], *, stdin: bytes | None) -> None:
    if stdin is None:
        raise WorkspaceRuntimeSecurityError("git apply requires exact patch bytes on stdin")
    allowed = {
        ("apply", "--check", "--index", *_APPLY_POLICY_ARGUMENTS),
        ("apply", "--index", *_APPLY_POLICY_ARGUMENTS),
    }
    if arguments not in allowed:
        raise WorkspaceRuntimeSecurityError("unsupported exact git apply command")


def _matches_object_diff(arguments: tuple[str, ...], *, prefix: tuple[str, ...]) -> bool:
    return (
        len(arguments) == len(prefix) + 2
        and arguments[: len(prefix)] == prefix
        and _GIT_OBJECT_ID_PATTERN.fullmatch(arguments[-2]) is not None
        and arguments[-1] == "--"
    )


def _validate_repository_handle(
    repository: TrustedBareRepositoryHandle,
    workspace_root: Path,
) -> RepositoryHandle:
    if not isinstance(repository, RepositoryHandle):
        raise WorkspaceRuntimeSecurityError(
            "production workspace Git requires an acquired RepositoryHandle"
        )
    bare_path = _require_absolute_normalized_path(repository.bare_path, label="bare repository")
    _validate_owned_directory(bare_path, required_mode=_OWNER_ONLY_MODE)
    if bare_path == workspace_root or bare_path.is_relative_to(workspace_root):
        raise WorkspaceRuntimeSecurityError("bare repository must be outside the workspace root")
    if workspace_root.is_relative_to(bare_path):
        raise WorkspaceRuntimeSecurityError("workspace root must be outside the bare repository")
    if not repository.repository_url or not repository.resolved_commit:
        raise WorkspaceRuntimeSecurityError("repository handle identity is incomplete")
    return repository


def _workspace_git_environment() -> MappingProxyType[str, str]:
    return MappingProxyType(
        {
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_ASKPASS": "/usr/bin/false",
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_DISCOVERY_ACROSS_FILESYSTEM": "0",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_PAGER": "cat",
            "GIT_PROTOCOL_FROM_USER": "0",
            "GIT_SSH_COMMAND": "/usr/bin/false",
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "never",
            "HOME": "/nonexistent/patchproof",
            "LANG": "C",
            "LC_ALL": "C",
            "PAGER": "cat",
            "SSH_ASKPASS": "/usr/bin/false",
            "XDG_CONFIG_HOME": "/nonexistent/patchproof",
        }
    )


def _require_absolute_normalized_path(path: Path, *, label: str) -> Path:
    if not isinstance(path, Path) or not path.is_absolute() or ".." in path.parts:
        raise WorkspaceRuntimeSecurityError(f"{label} must be an absolute normalized path")
    if path.parent == path or not path.name:
        raise WorkspaceRuntimeSecurityError(f"{label} must not be the filesystem root")
    try:
        resolved_parent = path.parent.resolve(strict=True)
    except OSError as error:
        raise WorkspaceRuntimeSecurityError(f"{label} parent is unavailable") from error
    if resolved_parent != path.parent:
        raise WorkspaceRuntimeSecurityError(f"{label} parent must not traverse symlinks")
    return path


def _validate_owned_directory(path: Path, *, required_mode: int | None) -> os.stat_result:
    try:
        metadata = path.lstat()
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise WorkspaceRuntimeSecurityError(
            f"owned directory is unavailable: {type(error).__name__}"
        ) from error
    if resolved != path:
        raise WorkspaceRuntimeSecurityError("owned directory path must not traverse symlinks")
    _validate_owned_directory_metadata(
        metadata,
        label="owned directory",
        required_mode=required_mode,
    )
    return metadata


def _validate_owned_directory_metadata(
    metadata: os.stat_result,
    *,
    label: str,
    required_mode: int | None,
) -> None:
    if not stat.S_ISDIR(metadata.st_mode):
        raise WorkspaceRuntimeSecurityError(f"{label} must be a real directory")
    if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
        raise WorkspaceRuntimeSecurityError(f"{label} must be owned by the current user")
    if required_mode is not None and stat.S_IMODE(metadata.st_mode) != required_mode:
        raise WorkspaceRuntimeSecurityError(f"{label} must have mode {required_mode:04o}")


def _open_directory(path: Path) -> int:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(path, flags)
    except OSError as error:
        raise WorkspaceRuntimeSecurityError(
            f"could not open trusted directory without following links: {type(error).__name__}"
        ) from error


def _open_directory_at(parent_fd: int, name: str) -> int:
    if not name or "/" in name or name in {".", ".."}:
        raise WorkspaceRuntimeSecurityError("directory entry name is not canonical")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as error:
        raise WorkspaceRuntimeSecurityError(
            f"could not open owned directory entry without following links: {type(error).__name__}"
        ) from error


def _open_or_create_owned_directory_at(parent_fd: int, name: str) -> int:
    try:
        directory_fd = _open_directory_at(parent_fd, name)
    except WorkspaceRuntimeSecurityError as first_error:
        try:
            os.mkdir(name, mode=_OWNER_ONLY_MODE, dir_fd=parent_fd)
        except FileExistsError:
            raise first_error from None
        directory_fd = _open_directory_at(parent_fd, name)
    os.fchmod(directory_fd, _OWNER_ONLY_MODE)
    metadata = os.fstat(directory_fd)
    try:
        _validate_owned_directory_metadata(
            metadata,
            label="workspace Git metadata directory",
            required_mode=_OWNER_ONLY_MODE,
        )
    except Exception:
        os.close(directory_fd)
        raise
    return directory_fd


def _write_new_file_at(parent_fd: int, name: str, payload: bytes) -> None:
    if not name or "/" in name or name in {".", ".."}:
        raise WorkspaceRuntimeSecurityError("file entry name is not canonical")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        file_fd = os.open(name, flags, 0o600, dir_fd=parent_fd)
    except OSError as error:
        raise WorkspaceRuntimeSecurityError(
            f"could not create trusted metadata file: {type(error).__name__}"
        ) from error
    try:
        os.fchmod(file_fd, 0o600)
        remaining = memoryview(payload)
        while remaining:
            written = os.write(file_fd, remaining)
            if written <= 0:
                raise WorkspaceRuntimeSecurityError("short write to trusted metadata file")
            remaining = remaining[written:]
        os.fsync(file_fd)
    finally:
        os.close(file_fd)


def _require_positive_integer(label: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")


def _require_positive_finite(label: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a positive finite number")
    if value <= 0 or value == float("inf") or value != value:
        raise ValueError(f"{label} must be a positive finite number")


def _require_nonnegative_finite(label: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a non-negative finite number")
    if value < 0 or value == float("inf") or value != value:
        raise ValueError(f"{label} must be a non-negative finite number")


__all__ = [
    "BoundedWorkspaceGitClient",
    "RawGitCommandOutcome",
    "RawGitCommandStep",
    "SecureWorkspaceManager",
    "WorkspaceRuntimeError",
    "WorkspaceRuntimePolicy",
    "WorkspaceRuntimeSecurityError",
]
