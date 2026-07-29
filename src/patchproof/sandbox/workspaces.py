"""Deterministic workspace materialisation and exact patch application.

This module only orchestrates trusted Git operations. It never invokes repository
programs, shells, hooks, dependency installers, or test commands. The supplied Git
client is responsible for the repository-acquisition security policy and for
running Git with isolated configuration and a minimal environment.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Protocol

from patchproof.serialization import canonical_model_digest, sha256_digest
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.tasks.models import PatchCandidate

_GIT_OBJECT_ID_PATTERN = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_WINDOWS_DRIVE_PATTERN = re.compile(r"[A-Za-z]:")

# These options deliberately pin the non-repairing apply policy. In particular,
# do not replace any of the negative options with a Git/config default.
_APPLY_POLICY_ARGUMENTS = (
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

_CANONICAL_DIFF_ARGUMENTS = (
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


class WorkspaceRole(StrEnum):
    """Purpose of one disposable repository workspace."""

    BASE = "base"
    CANDIDATE = "candidate"


class WorkspaceFailureKind(StrEnum):
    """Failure categories before candidate patch application begins."""

    REPOSITORY_BINDING_MISMATCH = "repository_binding_mismatch"
    ALLOCATION_FAILED = "allocation_failed"
    DISTINCT_WORKSPACES_REQUIRED = "distinct_workspaces_required"
    WORKTREE_CREATION_FAILED = "worktree_creation_failed"
    BASE_COMMIT_MISMATCH = "base_commit_mismatch"
    DIRTY_WORKSPACE = "dirty_workspace"
    GITLINK_REJECTED = "gitlink_rejected"
    GIT_INSPECTION_FAILED = "git_inspection_failed"
    GIT_INFRASTRUCTURE_FAILED = "git_infrastructure_failed"


class PatchFailureKind(StrEnum):
    """Stable classifications for candidate patch failures."""

    TASK_BINDING_MISMATCH = "task_binding_mismatch"
    BASE_COMMIT_MISMATCH = "base_commit_mismatch"
    INVALID_PAYLOAD_TYPE = "invalid_payload_type"
    BYTE_COUNT_MISMATCH = "byte_count_mismatch"
    DIGEST_MISMATCH = "digest_mismatch"
    CHECK_REJECTED = "check_rejected"
    APPLY_FAILED = "apply_failed"
    GITLINK_REJECTED = "gitlink_rejected"
    POST_APPLY_VALIDATION_FAILED = "post_apply_validation_failed"


class GitTerminalState(StrEnum):
    """Resource-aware terminal state reported by a trusted Git runtime."""

    EXITED = "exited"
    START_FAILED = "start_failed"
    TIMED_OUT = "timed_out"
    STDOUT_LIMIT_EXCEEDED = "stdout_limit_exceeded"
    STDERR_LIMIT_EXCEEDED = "stderr_limit_exceeded"
    WORKSPACE_LIMIT_EXCEEDED = "workspace_limit_exceeded"
    WORKSPACE_MONITOR_ERROR = "workspace_monitor_error"
    PROCESS_MONITOR_ERROR = "process_monitor_error"


class TrustedBareRepositoryHandle(Protocol):
    """Runtime handle produced by the trusted repository-acquisition service."""

    @property
    def repository_url(self) -> str:
        """Return the validated canonical origin recorded during acquisition."""

    @property
    def resolved_commit(self) -> str:
        """Return the verified full commit object ID available in the bare store."""

    @property
    def bare_path(self) -> Path:
        """Return the host path used only by the trusted Git client."""


class GitCommandOutcome(Protocol):
    """Minimal result surface required from the trusted Git client."""

    @property
    def returncode(self) -> int | None:
        """Return Git's process exit code."""

    @property
    def stdout(self) -> bytes:
        """Return bounded raw standard output."""

    @property
    def stderr(self) -> bytes:
        """Return bounded raw standard error."""

    @property
    def terminal_state(self) -> GitTerminalState:
        """Return normal exit or the exact infrastructure terminal state."""

    @property
    def stdout_truncated(self) -> bool:
        """Return whether standard output exceeded its configured bound."""

    @property
    def stderr_truncated(self) -> bool:
        """Return whether standard error exceeded its configured bound."""

    @property
    def monitored_workspace_bytes(self) -> int | None:
        """Return the last no-follow active-workspace size measurement."""


class WorkspaceGitClient(Protocol):
    """Git-only runner operating under the accepted acquisition security policy."""

    def materialize_workspace(
        self,
        repository: TrustedBareRepositoryHandle,
        workspace: RuntimeWorkspaceHandle,
        base_commit: str,
    ) -> GitCommandOutcome:
        """Create a standalone run-local checkout without mutating the acquired store."""

    def run_workspace(
        self,
        workspace: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
        *,
        stdin: bytes | None = None,
    ) -> GitCommandOutcome:
        """Run one bounded Git command in a disposable worktree."""


class DisposableWorkspaceManager(Protocol):
    """Allocate and invalidate exclusive owner-controlled workspace paths."""

    def reserve(self, role: WorkspaceRole) -> RuntimeWorkspaceHandle:
        """Reserve a fresh, distinct path that Git may materialise."""

    def invalidate(self, workspace: RuntimeWorkspaceHandle) -> None:
        """Make a workspace inaccessible and arrange safe cleanup without following links."""


@dataclass(slots=True)
class RuntimeWorkspaceHandle:
    """Ephemeral host handle; never serialize this object as result metadata."""

    workspace_id: str
    role: WorkspaceRole
    host_path: Path
    _usable: bool = field(default=True, init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.workspace_id or self.workspace_id != self.workspace_id.strip():
            raise ValueError("workspace ID must be non-empty and trimmed")
        if any(ord(character) < 32 or ord(character) == 127 for character in self.workspace_id):
            raise ValueError("workspace ID must not contain control characters")
        if not self.host_path.is_absolute():
            raise ValueError("runtime workspace path must be absolute")

    @property
    def is_usable(self) -> bool:
        """Return whether downstream operations may still use this handle."""

        return self._usable

    def require_usable_path(self) -> Path:
        """Return the host path only while the workspace remains valid."""

        if not self._usable:
            raise RuntimeError(f"workspace {self.workspace_id} is unusable")
        return self.host_path

    def mark_unusable(self) -> None:
        """Permanently invalidate the runtime handle."""

        self._usable = False


@dataclass(frozen=True, slots=True)
class ChangedFile:
    """Line statistics for one changed logical repository path."""

    path: str
    added_lines: int | None
    deleted_lines: int | None
    is_binary: bool

    def __post_init__(self) -> None:
        if self.is_binary:
            if self.added_lines is not None or self.deleted_lines is not None:
                raise ValueError("binary changes must not claim textual line counts")
            return
        if self.added_lines is None or self.deleted_lines is None:
            raise ValueError("text changes require added and deleted line counts")
        if self.added_lines < 0 or self.deleted_lines < 0:
            raise ValueError("line counts must be non-negative")


@dataclass(frozen=True, slots=True)
class BaseWorkspaceMetadata:
    """Host-independent immutable identity of the clean base workspace."""

    schema_version: str
    workspace_id: str
    task_id: str
    task_manifest_hash: str
    repository_url: str
    base_commit: str
    tree_id: str


@dataclass(frozen=True, slots=True)
class CandidateWorkspaceMetadata:
    """Host-independent immutable identity and diff facts for the candidate workspace."""

    schema_version: str
    workspace_id: str
    task_id: str
    task_manifest_hash: str
    candidate_id: str
    repository_url: str
    base_commit: str
    base_tree_id: str
    patch_hash: str
    patch_byte_count: int
    tree_id: str
    canonical_diff_hash: str
    canonical_diff_byte_count: int
    changed_files: tuple[ChangedFile, ...]
    added_lines: int
    deleted_lines: int
    binary_file_count: int


@dataclass(frozen=True, slots=True)
class MaterializedBaseWorkspace:
    """Usable runtime base handle paired with serializable metadata."""

    runtime: RuntimeWorkspaceHandle
    metadata: BaseWorkspaceMetadata


@dataclass(frozen=True, slots=True)
class MaterializedCandidateWorkspace:
    """Usable runtime candidate handle and exact canonical diff evidence."""

    runtime: RuntimeWorkspaceHandle
    metadata: CandidateWorkspaceMetadata
    canonical_diff_bytes: bytes


@dataclass(frozen=True, slots=True)
class MaterializedWorkspacePair:
    """Distinct base and candidate workspaces from one exact base commit."""

    base: MaterializedBaseWorkspace
    candidate: MaterializedCandidateWorkspace


class WorkspaceMaterializationError(RuntimeError):
    """Raised when exact clean workspaces cannot be established."""

    def __init__(self, kind: WorkspaceFailureKind, detail: str) -> None:
        self.kind = kind
        self.detail = detail
        super().__init__(f"{kind.value}: {detail}")


class PatchApplicationError(RuntimeError):
    """Raised when candidate identity, application, or derived state is invalid."""

    def __init__(self, kind: PatchFailureKind, candidate_id: str, detail: str) -> None:
        self.kind = kind
        self.candidate_id = candidate_id
        self.detail = detail
        super().__init__(f"{kind.value} for {candidate_id}: {detail}")


class WorkspaceMaterializer:
    """Create clean base/candidate worktrees and apply exact candidate bytes."""

    def __init__(self, git: WorkspaceGitClient, workspaces: DisposableWorkspaceManager) -> None:
        self._git = git
        self._workspaces = workspaces

    def materialize(
        self,
        *,
        repository: TrustedBareRepositoryHandle,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        patch_bytes: bytes,
    ) -> MaterializedWorkspacePair:
        """Materialise two detached worktrees, applying the patch only to the candidate."""

        self._validate_repository_binding(repository, task)
        self._validate_patch_binding(task, candidate, patch_bytes)

        allocated: list[RuntimeWorkspaceHandle] = []
        try:
            base_runtime = self._reserve(WorkspaceRole.BASE)
            allocated.append(base_runtime)
            base_tree_id = self._materialize_clean_base(
                repository,
                base_runtime,
                task.manifest.repository.base_commit,
            )

            candidate_runtime = self._reserve(WorkspaceRole.CANDIDATE)
            allocated.append(candidate_runtime)
            if (
                candidate_runtime.host_path == base_runtime.host_path
                or candidate_runtime.workspace_id == base_runtime.workspace_id
            ):
                raise WorkspaceMaterializationError(
                    WorkspaceFailureKind.DISTINCT_WORKSPACES_REQUIRED,
                    "base and candidate reservations must have distinct paths and IDs",
                )
            self._materialize_clean_base(
                repository,
                candidate_runtime,
                task.manifest.repository.base_commit,
            )

            candidate_metadata, canonical_diff = self._apply_candidate(
                candidate_runtime,
                task,
                candidate,
                patch_bytes,
                base_tree_id=base_tree_id,
            )
            base_metadata = BaseWorkspaceMetadata(
                schema_version="1",
                workspace_id=base_runtime.workspace_id,
                task_id=task.manifest.task_id,
                task_manifest_hash=task.manifest_hash,
                repository_url=task.manifest.repository.repository_url,
                base_commit=task.manifest.repository.base_commit,
                tree_id=base_tree_id,
            )
            return MaterializedWorkspacePair(
                base=MaterializedBaseWorkspace(runtime=base_runtime, metadata=base_metadata),
                candidate=MaterializedCandidateWorkspace(
                    runtime=candidate_runtime,
                    metadata=candidate_metadata,
                    canonical_diff_bytes=canonical_diff,
                ),
            )
        except (PatchApplicationError, WorkspaceMaterializationError) as error:
            cleanup_failures = self._invalidate_all(reversed(allocated))
            if cleanup_failures:
                error.add_note(
                    "workspace invalidation reported failures for: " + ", ".join(cleanup_failures)
                )
            raise
        except Exception:
            self._invalidate_all(reversed(allocated))
            raise

    def release(self, pair: MaterializedWorkspacePair) -> None:
        """Idempotently invalidate both successful control workspaces."""

        if not isinstance(pair, MaterializedWorkspacePair):
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "only a materialized workspace pair may be released",
            )
        failures = self._invalidate_all((pair.candidate.runtime, pair.base.runtime))
        if failures:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "workspace release failed for: " + ", ".join(failures),
            )

    def _validate_repository_binding(
        self,
        repository: TrustedBareRepositoryHandle,
        task: LoadedTaskManifest,
    ) -> None:
        spec = task.manifest.repository
        if not repository.bare_path.is_absolute():
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.REPOSITORY_BINDING_MISMATCH,
                "trusted bare repository path must be absolute",
            )
        if repository.repository_url != spec.repository_url:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.REPOSITORY_BINDING_MISMATCH,
                "acquired repository URL does not match the task",
            )
        if repository.resolved_commit != spec.base_commit:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.REPOSITORY_BINDING_MISMATCH,
                "acquired repository commit does not match the task base commit",
            )

    def _validate_patch_binding(
        self,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        patch_bytes: bytes,
    ) -> None:
        if not isinstance(patch_bytes, bytes):
            raise PatchApplicationError(
                PatchFailureKind.INVALID_PAYLOAD_TYPE,
                candidate.candidate_id,
                "candidate patch payload must be exact bytes",
            )
        if canonical_model_digest(task.manifest) != task.manifest_hash:
            raise PatchApplicationError(
                PatchFailureKind.TASK_BINDING_MISMATCH,
                candidate.candidate_id,
                "loaded task manifest hash does not match its validated model",
            )
        if candidate.task_id != task.manifest.task_id:
            raise PatchApplicationError(
                PatchFailureKind.TASK_BINDING_MISMATCH,
                candidate.candidate_id,
                "candidate task ID does not match the loaded task",
            )
        if candidate.task_manifest_hash != task.manifest_hash:
            raise PatchApplicationError(
                PatchFailureKind.TASK_BINDING_MISMATCH,
                candidate.candidate_id,
                "candidate task-manifest hash does not match the loaded task",
            )
        if candidate.base_commit != task.manifest.repository.base_commit:
            raise PatchApplicationError(
                PatchFailureKind.BASE_COMMIT_MISMATCH,
                candidate.candidate_id,
                "candidate base commit does not match the task",
            )
        if len(patch_bytes) != candidate.patch_artefact.byte_count:
            raise PatchApplicationError(
                PatchFailureKind.BYTE_COUNT_MISMATCH,
                candidate.candidate_id,
                "candidate patch byte count does not match its artefact reference",
            )
        digest = sha256_digest(patch_bytes)
        if digest != candidate.patch_hash or digest != candidate.patch_artefact.digest:
            raise PatchApplicationError(
                PatchFailureKind.DIGEST_MISMATCH,
                candidate.candidate_id,
                "candidate patch digest does not match its immutable references",
            )

    def _reserve(self, role: WorkspaceRole) -> RuntimeWorkspaceHandle:
        try:
            workspace = self._workspaces.reserve(role)
        except Exception as error:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.ALLOCATION_FAILED,
                f"could not reserve {role.value} workspace: {_exception_detail(error)}",
            ) from error
        if workspace.role != role or not workspace.is_usable:
            cleanup_failures = self._invalidate_all((workspace,))
            cleanup_detail = (
                f"; invalidation also failed for {workspace.workspace_id}"
                if cleanup_failures
                else ""
            )
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.ALLOCATION_FAILED,
                f"workspace manager returned an invalid {role.value} reservation{cleanup_detail}",
            )
        return workspace

    def _materialize_clean_base(
        self,
        repository: TrustedBareRepositoryHandle,
        workspace: RuntimeWorkspaceHandle,
        base_commit: str,
    ) -> str:
        outcome = self._materialize_workspace(repository, workspace, base_commit)
        if outcome.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.WORKTREE_CREATION_FAILED,
                "could not create standalone "
                f"{workspace.role.value} workspace: {_command_detail(outcome)}",
            )

        observed_commit = self._read_object_id(
            workspace,
            ("rev-parse", "--verify", "HEAD^{commit}"),
            WorkspaceFailureKind.GIT_INSPECTION_FAILED,
        )
        if observed_commit != base_commit:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.BASE_COMMIT_MISMATCH,
                f"{workspace.role.value} worktree HEAD does not equal the exact base commit",
            )

        status = self._run_workspace(
            workspace,
            ("status", "--porcelain=v2", "--untracked-files=all", "-z"),
        )
        if status.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INSPECTION_FAILED,
                f"could not inspect {workspace.role.value} worktree: {_command_detail(status)}",
            )
        if status.stdout:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.DIRTY_WORKSPACE,
                f"{workspace.role.value} worktree was not clean at the base commit",
            )

        index = self._run_workspace(workspace, ("ls-files", "--stage", "-z"))
        if index.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INSPECTION_FAILED,
                f"could not inspect {workspace.role.value} index: {_command_detail(index)}",
            )
        try:
            has_gitlink = _index_contains_gitlink(index.stdout)
        except ValueError as error:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INSPECTION_FAILED,
                f"malformed Git index listing: {error}",
            ) from error
        if has_gitlink:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GITLINK_REJECTED,
                f"{workspace.role.value} worktree contains unsupported gitlinks/submodules",
            )

        return self._read_object_id(
            workspace,
            ("rev-parse", "--verify", "HEAD^{tree}"),
            WorkspaceFailureKind.GIT_INSPECTION_FAILED,
        )

    def _apply_candidate(
        self,
        workspace: RuntimeWorkspaceHandle,
        task: LoadedTaskManifest,
        candidate: PatchCandidate,
        patch_bytes: bytes,
        *,
        base_tree_id: str,
    ) -> tuple[CandidateWorkspaceMetadata, bytes]:
        check_arguments = ("apply", "--check", "--index", *_APPLY_POLICY_ARGUMENTS)
        check = self._run_workspace(
            workspace,
            check_arguments,
            stdin=patch_bytes,
        )
        if check.returncode is None or check.returncode < 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "git apply --check was terminated by a signal",
            )
        if check.returncode != 0:
            self._validate_failed_check_workspace(
                workspace,
                expected_commit=task.manifest.repository.base_commit,
                expected_tree=base_tree_id,
            )
            raise PatchApplicationError(
                PatchFailureKind.CHECK_REJECTED,
                candidate.candidate_id,
                f"git apply --check rejected the exact patch: {_command_detail(check)}",
            )

        apply_arguments = ("apply", "--index", *_APPLY_POLICY_ARGUMENTS)
        applied = self._run_workspace(
            workspace,
            apply_arguments,
            stdin=patch_bytes,
        )
        if applied.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "git apply failed after the exact patch had passed its non-mutating check: "
                f"{_command_detail(applied)}",
            )

        observed_commit = self._read_post_apply_object_id(
            workspace,
            ("rev-parse", "--verify", "HEAD^{commit}"),
        )
        if observed_commit != task.manifest.repository.base_commit:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "candidate worktree HEAD changed during patch application",
            )

        index = self._run_workspace(
            workspace,
            ("ls-files", "--stage", "-z"),
        )
        if index.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"could not inspect the candidate index: {_command_detail(index)}",
            )
        try:
            has_gitlink = _index_contains_gitlink(index.stdout)
        except ValueError as error:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"malformed candidate index listing: {error}",
            ) from error
        if has_gitlink:
            raise PatchApplicationError(
                PatchFailureKind.GITLINK_REJECTED,
                candidate.candidate_id,
                "candidate patch produced an unsupported gitlink/submodule",
            )

        unstaged = self._run_workspace(
            workspace,
            ("diff", "--quiet", "--no-ext-diff", "--no-textconv", "--"),
        )
        if unstaged.returncode == 1:
            raise PatchApplicationError(
                PatchFailureKind.POST_APPLY_VALIDATION_FAILED,
                candidate.candidate_id,
                "candidate worktree contains changes not represented by its index",
            )
        if unstaged.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"could not verify candidate worktree state: {_command_detail(unstaged)}",
            )

        tree_id = self._read_post_apply_object_id(workspace, ("write-tree",))
        diff_arguments = (*_CANONICAL_DIFF_ARGUMENTS, candidate.base_commit, "--")
        canonical_diff_result = self._run_workspace(
            workspace,
            diff_arguments,
        )
        if canonical_diff_result.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "could not derive canonical candidate diff: "
                f"{_command_detail(canonical_diff_result)}",
            )
        canonical_diff = canonical_diff_result.stdout

        numstat_arguments = (
            "diff",
            "--cached",
            "--numstat",
            "-z",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--no-relative",
            "--ignore-submodules=none",
            candidate.base_commit,
            "--",
        )
        numstat = self._run_workspace(workspace, numstat_arguments)
        if numstat.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"could not derive candidate line statistics: {_command_detail(numstat)}",
            )
        try:
            changed_files = _parse_numstat(numstat.stdout)
        except ValueError as error:
            raise PatchApplicationError(
                PatchFailureKind.POST_APPLY_VALIDATION_FAILED,
                candidate.candidate_id,
                f"invalid candidate line statistics: {error}",
            ) from error

        added_lines = sum(item.added_lines or 0 for item in changed_files)
        deleted_lines = sum(item.deleted_lines or 0 for item in changed_files)
        binary_file_count = sum(item.is_binary for item in changed_files)
        metadata = CandidateWorkspaceMetadata(
            schema_version="1",
            workspace_id=workspace.workspace_id,
            task_id=task.manifest.task_id,
            task_manifest_hash=task.manifest_hash,
            candidate_id=candidate.candidate_id,
            repository_url=task.manifest.repository.repository_url,
            base_commit=candidate.base_commit,
            base_tree_id=base_tree_id,
            patch_hash=candidate.patch_hash,
            patch_byte_count=len(patch_bytes),
            tree_id=tree_id,
            canonical_diff_hash=sha256_digest(canonical_diff),
            canonical_diff_byte_count=len(canonical_diff),
            changed_files=changed_files,
            added_lines=added_lines,
            deleted_lines=deleted_lines,
            binary_file_count=binary_file_count,
        )
        return metadata, canonical_diff

    def _validate_failed_check_workspace(
        self,
        workspace: RuntimeWorkspaceHandle,
        *,
        expected_commit: str,
        expected_tree: str,
    ) -> None:
        """Prove a normal nonzero apply check left a healthy exact base workspace."""

        observed_commit = self._read_post_apply_object_id(
            workspace,
            ("rev-parse", "--verify", "HEAD^{commit}"),
        )
        if observed_commit != expected_commit:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "candidate worktree HEAD changed during the failed patch check",
            )

        status = self._run_workspace(
            workspace,
            ("status", "--porcelain=v2", "--untracked-files=all", "-z"),
        )
        if status.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "could not validate candidate state after the failed patch check: "
                f"{_command_detail(status)}",
            )
        if status.stdout:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "candidate worktree changed during the failed patch check",
            )

        index = self._run_workspace(workspace, ("ls-files", "--stage", "-z"))
        if index.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "could not validate the candidate index after the failed patch check: "
                f"{_command_detail(index)}",
            )
        try:
            has_gitlink = _index_contains_gitlink(index.stdout)
        except ValueError as error:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"malformed candidate index after the failed patch check: {error}",
            ) from error
        if has_gitlink:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "candidate index changed during the failed patch check",
            )

        observed_tree = self._read_post_apply_object_id(workspace, ("write-tree",))
        if observed_tree != expected_tree:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "candidate index tree changed during the failed patch check",
            )

    def _read_object_id(
        self,
        workspace: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
        failure_kind: WorkspaceFailureKind,
    ) -> str:
        outcome = self._run_workspace(workspace, arguments)
        if outcome.returncode != 0:
            raise WorkspaceMaterializationError(
                failure_kind,
                f"Git object inspection failed: {_command_detail(outcome)}",
            )
        try:
            return _parse_object_id(outcome.stdout)
        except ValueError as error:
            raise WorkspaceMaterializationError(failure_kind, str(error)) from error

    def _read_post_apply_object_id(
        self,
        workspace: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
    ) -> str:
        outcome = self._run_workspace(workspace, arguments)
        if outcome.returncode != 0:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"Git object inspection failed: {_command_detail(outcome)}",
            )
        try:
            return _parse_object_id(outcome.stdout)
        except ValueError as error:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                str(error),
            ) from error

    def _materialize_workspace(
        self,
        repository: TrustedBareRepositoryHandle,
        workspace: RuntimeWorkspaceHandle,
        base_commit: str,
    ) -> GitCommandOutcome:
        try:
            outcome = self._git.materialize_workspace(repository, workspace, base_commit)
        except Exception as error:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"trusted Git client failed: {_exception_detail(error)}",
            ) from error
        self._ensure_infrastructure_success(outcome)
        return outcome

    def _run_workspace(
        self,
        workspace: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
        *,
        stdin: bytes | None = None,
    ) -> GitCommandOutcome:
        try:
            outcome = self._git.run_workspace(workspace, arguments, stdin=stdin)
        except Exception as error:
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                f"trusted Git client failed: {_exception_detail(error)}",
            ) from error
        self._ensure_infrastructure_success(outcome)
        return outcome

    @staticmethod
    def _ensure_infrastructure_success(outcome: GitCommandOutcome) -> None:
        if (
            outcome.terminal_state is not GitTerminalState.EXITED
            or outcome.returncode is None
            or outcome.stdout_truncated
            or outcome.stderr_truncated
            or outcome.monitored_workspace_bytes is None
        ):
            raise WorkspaceMaterializationError(
                WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED,
                "bounded Git execution did not complete normally "
                f"(terminal_state={outcome.terminal_state.value})",
            )

    def _invalidate_all(
        self,
        workspaces: Iterable[RuntimeWorkspaceHandle],
    ) -> list[str]:
        failures: list[str] = []
        seen: set[int] = set()
        for workspace in workspaces:
            identity = id(workspace)
            if identity in seen:
                continue
            seen.add(identity)
            workspace.mark_unusable()
            try:
                self._workspaces.invalidate(workspace)
            except Exception:
                failures.append(workspace.workspace_id)
        return failures


def _parse_object_id(stdout: bytes) -> str:
    try:
        value = stdout.decode("ascii").strip()
    except UnicodeDecodeError as error:
        raise ValueError("Git returned a non-ASCII object ID") from error
    if _GIT_OBJECT_ID_PATTERN.fullmatch(value) is None:
        raise ValueError("Git returned an invalid full object ID")
    return value


def _index_contains_gitlink(output: bytes) -> bool:
    if not output:
        return False
    if not output.endswith(b"\0"):
        raise ValueError("index listing is not NUL terminated")
    for record in output[:-1].split(b"\0"):
        try:
            header, _path = record.split(b"\t", maxsplit=1)
            mode, object_id, stage = header.split(b" ")
        except ValueError as error:
            raise ValueError("index entry has an invalid shape") from error
        if mode not in {b"100644", b"100755", b"120000", b"160000"}:
            raise ValueError("index entry has an unsupported mode")
        try:
            object_id_text = object_id.decode("ascii")
        except UnicodeDecodeError as error:
            raise ValueError("index entry has a non-ASCII object ID") from error
        if _GIT_OBJECT_ID_PATTERN.fullmatch(object_id_text) is None:
            raise ValueError("index entry has an invalid object ID")
        if stage != b"0":
            raise ValueError("index contains an unresolved stage")
        if mode == b"160000":
            return True
    return False


def _parse_numstat(output: bytes) -> tuple[ChangedFile, ...]:
    if not output:
        return ()
    if not output.endswith(b"\0"):
        raise ValueError("numstat output is not NUL terminated")

    changed: list[ChangedFile] = []
    seen_paths: set[str] = set()
    for record in output[:-1].split(b"\0"):
        try:
            added_raw, deleted_raw, path_raw = record.split(b"\t", maxsplit=2)
        except ValueError as error:
            raise ValueError("numstat entry has an invalid shape") from error
        path = _decode_logical_git_path(path_raw)
        if path in seen_paths:
            raise ValueError(f"numstat contains duplicate path {path!r}")
        seen_paths.add(path)

        if added_raw == b"-" or deleted_raw == b"-":
            if added_raw != b"-" or deleted_raw != b"-":
                raise ValueError("binary numstat entry has inconsistent markers")
            changed.append(
                ChangedFile(path=path, added_lines=None, deleted_lines=None, is_binary=True)
            )
            continue

        if not added_raw.isdigit() or not deleted_raw.isdigit():
            raise ValueError("numstat line counts must be unsigned ASCII integers")
        added_lines = int(added_raw)
        deleted_lines = int(deleted_raw)
        changed.append(
            ChangedFile(
                path=path,
                added_lines=added_lines,
                deleted_lines=deleted_lines,
                is_binary=False,
            )
        )
    return tuple(sorted(changed, key=lambda item: item.path))


def _decode_logical_git_path(value: bytes) -> str:
    try:
        path_text = value.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("changed path is not valid UTF-8") from error
    if unicodedata.normalize("NFC", path_text) != path_text:
        raise ValueError("changed path is not Unicode NFC-normalized")
    if not path_text or path_text.startswith(("/", "\\")) or "\\" in path_text:
        raise ValueError("changed path must be a relative POSIX path")
    if any(ord(character) < 32 or ord(character) == 127 for character in path_text):
        raise ValueError("changed path must not contain control characters")
    if _WINDOWS_DRIVE_PATTERN.fullmatch(path_text.split("/", maxsplit=1)[0]) is not None:
        raise ValueError("changed path must not contain a Windows drive prefix")
    path = PurePosixPath(path_text)
    if any(part in {"", ".", ".."} for part in path_text.split("/")):
        raise ValueError("changed path must be canonical and must not traverse parents")
    if path.is_absolute() or path.as_posix() != path_text:
        raise ValueError("changed path must be a canonical relative POSIX path")
    return path_text


def _command_detail(outcome: GitCommandOutcome) -> str:
    raw = outcome.stderr or outcome.stdout
    if not raw:
        return f"Git exited with code {outcome.returncode}"
    return (
        f"Git exited with code {outcome.returncode}; bounded diagnostic "
        f"{sha256_digest(raw)} ({len(raw)} bytes)"
    )


def _exception_detail(error: Exception) -> str:
    return type(error).__name__


__all__ = [
    "BaseWorkspaceMetadata",
    "CandidateWorkspaceMetadata",
    "ChangedFile",
    "DisposableWorkspaceManager",
    "GitCommandOutcome",
    "GitTerminalState",
    "MaterializedBaseWorkspace",
    "MaterializedCandidateWorkspace",
    "MaterializedWorkspacePair",
    "PatchApplicationError",
    "PatchFailureKind",
    "RuntimeWorkspaceHandle",
    "TrustedBareRepositoryHandle",
    "WorkspaceFailureKind",
    "WorkspaceGitClient",
    "WorkspaceMaterializationError",
    "WorkspaceMaterializer",
    "WorkspaceRole",
]
