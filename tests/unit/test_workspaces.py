"""Unit tests for exact workspace materialisation and patch application."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from patchproof.artifacts import ArtifactReference
from patchproof.sandbox.workspaces import (
    GitCommandOutcome,
    GitTerminalState,
    PatchApplicationError,
    PatchFailureKind,
    RuntimeWorkspaceHandle,
    TrustedBareRepositoryHandle,
    WorkspaceFailureKind,
    WorkspaceMaterializationError,
    WorkspaceMaterializer,
    WorkspaceRole,
)
from patchproof.serialization import canonical_json_bytes, canonical_model_digest, sha256_digest
from patchproof.tasks import (
    IssueSpec,
    PatchCandidate,
    RepositorySpec,
    SourceProvenance,
    TaskManifest,
    TestCommand,
)
from patchproof.tasks.loader import LoadedTaskManifest

BASE_COMMIT = "a" * 40
BASE_TREE = "b" * 40
CANDIDATE_TREE = "c" * 40
INDEX_OBJECT = "d" * 40
OTHER_COMMIT = "e" * 40
NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)
PATCH_BYTES = (
    b"diff --git a/example.py b/example.py\n"
    b"index 7898192..6178079 100644\n"
    b"--- a/example.py\n"
    b"+++ b/example.py\n"
    b"@@ -1 +1 @@\n"
    b"-old\n"
    b"+new\n"
)
CANONICAL_DIFF = (
    b"diff --git a/example.py b/example.py\n"
    + f"index {'1' * 40}..{'2' * 40} 100644\n".encode()
    + b"--- a/example.py\n+++ b/example.py\n@@ -1 +1 @@\n-old\n+new\n"
)
REGULAR_INDEX = f"100644 {INDEX_OBJECT} 0\texample.py\0".encode()
GITLINK_INDEX = f"160000 {INDEX_OBJECT} 0\tvendor/dependency\0".encode()


@dataclass(frozen=True, slots=True)
class FakeOutcome:
    """In-memory Git outcome used by the fake client."""

    returncode: int | None = 0
    stdout: bytes = b""
    stderr: bytes = b""
    terminal_state: GitTerminalState = GitTerminalState.EXITED
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    monitored_workspace_bytes: int | None = 0


@dataclass(frozen=True, slots=True)
class FakeRepository:
    """Trusted-acquisition handle for unit tests."""

    repository_url: str
    resolved_commit: str
    bare_path: Path


@dataclass(frozen=True, slots=True)
class RecordedCall:
    """One call observed by the fake Git boundary."""

    workspace_role: WorkspaceRole | None
    arguments: tuple[str, ...]
    stdin: bytes | None


class FakeGitClient:
    """Return deterministic Git protocol responses without invoking Git."""

    def __init__(self) -> None:
        self.calls: list[RecordedCall] = []
        self.apply_check_returncode = 0
        self.apply_returncode = 0
        self.raise_during_apply = False
        self.apply_check_terminal_state = GitTerminalState.EXITED
        self.failed_check_status_returncode = 0
        self.failed_check_dirty = False
        self.post_apply_gitlink = False
        self.dirty_role: WorkspaceRole | None = None
        self.unstaged_returncode = 0
        self.canonical_diff = CANONICAL_DIFF
        self.numstat = b"2\t1\tsrc/example.py\0-\t-\tassets/image.bin\0"
        self._patch_applied = False
        self._patch_check_failed = False

    def materialize_workspace(
        self,
        repository: TrustedBareRepositoryHandle,
        workspace: RuntimeWorkspaceHandle,
        base_commit: str,
    ) -> GitCommandOutcome:
        assert repository.resolved_commit == BASE_COMMIT
        self.calls.append(
            RecordedCall(
                workspace.role,
                ("materialize-workspace", str(workspace.host_path), base_commit),
                None,
            )
        )
        return FakeOutcome()

    def run_workspace(
        self,
        workspace: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
        *,
        stdin: bytes | None = None,
    ) -> GitCommandOutcome:
        workspace.require_usable_path()
        self.calls.append(RecordedCall(workspace.role, arguments, stdin))

        if arguments[:2] == ("rev-parse", "--verify"):
            object_id = BASE_TREE if arguments[-1] == "HEAD^{tree}" else BASE_COMMIT
            return FakeOutcome(stdout=f"{object_id}\n".encode())
        if arguments[0] == "status":
            if self._patch_check_failed:
                return FakeOutcome(
                    returncode=self.failed_check_status_returncode,
                    stdout=b"? changed-during-check.py\0" if self.failed_check_dirty else b"",
                )
            stdout = b"? untracked.py\0" if workspace.role == self.dirty_role else b""
            return FakeOutcome(stdout=stdout)
        if arguments[:2] == ("ls-files", "--stage"):
            if self._patch_applied and self.post_apply_gitlink:
                return FakeOutcome(stdout=GITLINK_INDEX)
            return FakeOutcome(stdout=REGULAR_INDEX)
        if arguments[0] == "apply":
            if "--check" in arguments:
                self._patch_check_failed = self.apply_check_returncode != 0
                return FakeOutcome(
                    returncode=(
                        self.apply_check_returncode
                        if self.apply_check_terminal_state is GitTerminalState.EXITED
                        else None
                    ),
                    stderr=b"patch does not apply\n",
                    terminal_state=self.apply_check_terminal_state,
                )
            if self.raise_during_apply:
                raise OSError("simulated Git client failure")
            if self.apply_returncode == 0:
                self._patch_applied = True
            return FakeOutcome(
                returncode=self.apply_returncode,
                stderr=b"patch application failed\n",
            )
        if arguments == ("write-tree",):
            tree_id = CANDIDATE_TREE if self._patch_applied else BASE_TREE
            return FakeOutcome(stdout=f"{tree_id}\n".encode())
        if arguments[0] == "diff" and "--quiet" in arguments:
            return FakeOutcome(returncode=self.unstaged_returncode)
        if arguments[0] == "diff" and "--numstat" in arguments:
            return FakeOutcome(stdout=self.numstat)
        if arguments[0] == "diff":
            return FakeOutcome(stdout=self.canonical_diff)
        raise AssertionError(f"unexpected fake Git command: {arguments!r}")


class FakeWorkspaceManager:
    """Allocate deterministic runtime handles beneath a test-owned directory."""

    def __init__(self, root: Path, *, duplicate: bool = False) -> None:
        self.root = root
        self.duplicate = duplicate
        self.created: list[RuntimeWorkspaceHandle] = []
        self.invalidated: list[str] = []
        self._invalidated_handles: set[int] = set()

    def reserve(self, role: WorkspaceRole) -> RuntimeWorkspaceHandle:
        suffix = "shared" if self.duplicate else role.value
        identifier = "shared" if self.duplicate else f"workspace-{role.value}"
        workspace = RuntimeWorkspaceHandle(
            workspace_id=identifier,
            role=role,
            host_path=self.root / suffix,
        )
        self.created.append(workspace)
        return workspace

    def invalidate(self, workspace: RuntimeWorkspaceHandle) -> None:
        assert not workspace.is_usable
        if id(workspace) in self._invalidated_handles:
            return
        self._invalidated_handles.add(id(workspace))
        self.invalidated.append(workspace.workspace_id)


def make_loaded_task() -> LoadedTaskManifest:
    """Build one strict loaded manifest with a valid semantic identity."""

    provenance = SourceProvenance(
        source_name="unit-fixture",
        source_record_id="record-1",
        imported_at=NOW,
        importer_version="tests@1",
    )
    manifest = TaskManifest(
        schema_version="1",
        task_id="fixture/project-1",
        title="Correct the boundary behaviour",
        issue=IssueSpec(
            description="Return the expected value at the lower boundary.",
            source_type="github_issue",
            source_id="example/project#1",
        ),
        repository=RepositorySpec(
            schema_version="1",
            repository_url="https://github.com/example/project.git",
            base_commit=BASE_COMMIT,
            vcs_type="git",
            checkout_subdirectory=".",
            python_version="3.12.4",
            environment_image=(f"ghcr.io/patchproof/python:3.12@sha256:{'f' * 64}"),
        ),
        original_test_commands=(TestCommand(argv=("pytest", "-q"), working_directory="."),),
        source_provenance=provenance,
    )
    canonical_bytes = canonical_json_bytes(manifest)
    return LoadedTaskManifest(
        manifest=manifest,
        manifest_hash=canonical_model_digest(manifest),
        source_hash=sha256_digest(canonical_bytes),
        source_size_bytes=len(canonical_bytes),
        source_format="json",
        source_label="fixture.json",
        original_bytes=canonical_bytes,
        canonical_bytes=canonical_bytes,
    )


def make_candidate(task: LoadedTaskManifest) -> PatchCandidate:
    """Bind a candidate record to the exact fixture patch bytes."""

    digest = sha256_digest(PATCH_BYTES)
    return PatchCandidate(
        schema_version="1",
        candidate_id="candidate-1",
        task_id=task.manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=task.manifest.repository.base_commit,
        patch_artefact=ArtifactReference(
            digest=digest,
            byte_count=len(PATCH_BYTES),
            media_type="text/x-diff",
            producer="agent-run-1",
            logical_name="candidates/candidate-1.diff",
        ),
        patch_format="unified_diff",
        patch_hash=digest,
        producer_type="agent",
        recorded_at=NOW,
        source_provenance=task.manifest.source_provenance,
        agent_run_id="agent-run-1",
    )


def make_repository(tmp_path: Path) -> FakeRepository:
    """Build the matching trusted bare-repository handle."""

    return FakeRepository(
        repository_url="https://github.com/example/project.git",
        resolved_commit=BASE_COMMIT,
        bare_path=tmp_path / "bare.git",
    )


def apply_calls(client: FakeGitClient) -> list[RecordedCall]:
    """Return only the fake client's Git apply calls."""

    return [call for call in client.calls if call.arguments[0] == "apply"]


def test_materializes_distinct_exact_workspaces_and_records_diff_facts(
    tmp_path: Path,
) -> None:
    task = make_loaded_task()
    candidate = make_candidate(task)
    client = FakeGitClient()
    manager = FakeWorkspaceManager(tmp_path)

    result = WorkspaceMaterializer(client, manager).materialize(
        repository=make_repository(tmp_path),
        task=task,
        candidate=candidate,
        patch_bytes=PATCH_BYTES,
    )

    assert result.base.runtime.host_path != result.candidate.runtime.host_path
    assert result.base.metadata.base_commit == BASE_COMMIT
    assert result.base.metadata.tree_id == BASE_TREE
    assert result.candidate.metadata.tree_id == CANDIDATE_TREE
    assert result.candidate.metadata.base_tree_id == BASE_TREE
    assert result.candidate.canonical_diff_bytes == CANONICAL_DIFF
    assert result.candidate.metadata.canonical_diff_hash == sha256_digest(CANONICAL_DIFF)
    assert result.candidate.metadata.added_lines == 2
    assert result.candidate.metadata.deleted_lines == 1
    assert result.candidate.metadata.binary_file_count == 1
    assert [item.path for item in result.candidate.metadata.changed_files] == [
        "assets/image.bin",
        "src/example.py",
    ]
    assert result.candidate.metadata.changed_files[0].is_binary
    assert manager.invalidated == []
    assert str(tmp_path) not in repr(result.base.metadata)
    assert str(tmp_path) not in repr(result.candidate.metadata)

    materialize_calls = [
        call for call in client.calls if call.arguments[0] == "materialize-workspace"
    ]
    assert len(materialize_calls) == 2
    assert {call.workspace_role for call in materialize_calls} == {
        WorkspaceRole.BASE,
        WorkspaceRole.CANDIDATE,
    }
    assert all(call.arguments[-1] == BASE_COMMIT for call in materialize_calls)

    candidate_apply_calls = apply_calls(client)
    assert len(candidate_apply_calls) == 2
    check_call, apply_call = candidate_apply_calls
    assert check_call.arguments[:3] == ("apply", "--check", "--index")
    assert apply_call.arguments[:2] == ("apply", "--index")
    assert check_call.stdin == PATCH_BYTES
    assert apply_call.stdin == PATCH_BYTES
    for required_argument in (
        "--no-unsafe-paths",
        "--no-3way",
        "--no-reject",
        "--no-recount",
        "--no-ignore-whitespace",
        "--whitespace=nowarn",
    ):
        assert required_argument in check_call.arguments
        assert required_argument in apply_call.arguments


def test_patch_identity_mismatch_is_rejected_before_workspace_allocation(
    tmp_path: Path,
) -> None:
    task = make_loaded_task()
    candidate = make_candidate(task)
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(PatchApplicationError) as captured:
        WorkspaceMaterializer(FakeGitClient(), manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=candidate,
            patch_bytes=PATCH_BYTES + b"unexpected",
        )

    assert captured.value.kind is PatchFailureKind.BYTE_COUNT_MISMATCH
    assert captured.value.candidate_id == candidate.candidate_id
    assert manager.created == []


def test_base_commit_binding_is_rejected_before_workspace_allocation(tmp_path: Path) -> None:
    task = make_loaded_task()
    candidate = make_candidate(task).model_copy(update={"base_commit": OTHER_COMMIT})
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(PatchApplicationError) as captured:
        WorkspaceMaterializer(FakeGitClient(), manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=candidate,
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is PatchFailureKind.BASE_COMMIT_MISMATCH
    assert manager.created == []


def test_failed_apply_check_classifies_patch_and_invalidates_both_workspaces(
    tmp_path: Path,
) -> None:
    task = make_loaded_task()
    candidate = make_candidate(task)
    client = FakeGitClient()
    client.apply_check_returncode = 1
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(PatchApplicationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=candidate,
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is PatchFailureKind.CHECK_REJECTED
    assert captured.value.candidate_id == candidate.candidate_id
    assert "patch does not apply" not in captured.value.detail
    assert sha256_digest(b"patch does not apply\n") in captured.value.detail
    assert len(apply_calls(client)) == 1
    assert manager.invalidated == ["workspace-candidate", "workspace-base"]
    assert all(not workspace.is_usable for workspace in manager.created)


def test_signaled_apply_check_is_infrastructure_not_patch_rejection(tmp_path: Path) -> None:
    task = make_loaded_task()
    client = FakeGitClient()
    client.apply_check_returncode = -9
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED
    assert not isinstance(captured.value, PatchApplicationError)
    assert all(not workspace.is_usable for workspace in manager.created)


def test_failed_apply_check_with_unhealthy_workspace_is_infrastructure(
    tmp_path: Path,
) -> None:
    task = make_loaded_task()
    client = FakeGitClient()
    client.apply_check_returncode = 1
    client.failed_check_status_returncode = 128
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED
    assert not isinstance(captured.value, PatchApplicationError)
    assert all(not workspace.is_usable for workspace in manager.created)


def test_failed_apply_check_that_mutates_workspace_is_infrastructure(
    tmp_path: Path,
) -> None:
    task = make_loaded_task()
    client = FakeGitClient()
    client.apply_check_returncode = 1
    client.failed_check_dirty = True
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED
    assert not isinstance(captured.value, PatchApplicationError)
    assert all(not workspace.is_usable for workspace in manager.created)


def test_git_client_exception_during_apply_is_an_infrastructure_failure(
    tmp_path: Path,
) -> None:
    task = make_loaded_task()
    candidate = make_candidate(task)
    client = FakeGitClient()
    client.raise_during_apply = True
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=candidate,
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED
    assert "simulated Git client failure" not in captured.value.detail
    assert "OSError" in captured.value.detail
    assert all(not workspace.is_usable for workspace in manager.created)


def test_normal_git_failure_after_successful_apply_check_is_infrastructure(
    tmp_path: Path,
) -> None:
    task = make_loaded_task()
    client = FakeGitClient()
    client.apply_returncode = 1
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED
    assert not isinstance(captured.value, PatchApplicationError)
    assert all(not workspace.is_usable for workspace in manager.created)


def test_git_timeout_during_apply_check_is_not_a_patch_rejection(tmp_path: Path) -> None:
    task = make_loaded_task()
    client = FakeGitClient()
    client.apply_check_terminal_state = GitTerminalState.TIMED_OUT
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.GIT_INFRASTRUCTURE_FAILED
    assert not isinstance(captured.value, PatchApplicationError)
    assert all(not workspace.is_usable for workspace in manager.created)


def test_resulting_gitlink_is_rejected_and_workspace_is_invalidated(tmp_path: Path) -> None:
    task = make_loaded_task()
    candidate = make_candidate(task)
    client = FakeGitClient()
    client.post_apply_gitlink = True
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(PatchApplicationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=candidate,
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is PatchFailureKind.GITLINK_REJECTED
    assert all(not workspace.is_usable for workspace in manager.created)


def test_dirty_base_state_stops_before_patch_application(tmp_path: Path) -> None:
    task = make_loaded_task()
    client = FakeGitClient()
    client.dirty_role = WorkspaceRole.BASE
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.DIRTY_WORKSPACE
    assert apply_calls(client) == []
    assert manager.invalidated == ["workspace-base"]


def test_duplicate_workspace_reservations_are_rejected_and_invalidated(tmp_path: Path) -> None:
    task = make_loaded_task()
    manager = FakeWorkspaceManager(tmp_path, duplicate=True)

    with pytest.raises(WorkspaceMaterializationError) as captured:
        WorkspaceMaterializer(FakeGitClient(), manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is WorkspaceFailureKind.DISTINCT_WORKSPACES_REQUIRED
    assert manager.invalidated == ["shared", "shared"]
    assert all(not workspace.is_usable for workspace in manager.created)


def test_unsafe_changed_path_is_a_post_apply_validation_failure(tmp_path: Path) -> None:
    task = make_loaded_task()
    client = FakeGitClient()
    client.numstat = b"1\t0\t../outside.py\0"
    manager = FakeWorkspaceManager(tmp_path)

    with pytest.raises(PatchApplicationError) as captured:
        WorkspaceMaterializer(client, manager).materialize(
            repository=make_repository(tmp_path),
            task=task,
            candidate=make_candidate(task),
            patch_bytes=PATCH_BYTES,
        )

    assert captured.value.kind is PatchFailureKind.POST_APPLY_VALIDATION_FAILED
    assert "traverse" in captured.value.detail
    assert all(not workspace.is_usable for workspace in manager.created)


def test_successful_workspace_pair_has_idempotent_explicit_release(tmp_path: Path) -> None:
    task = make_loaded_task()
    manager = FakeWorkspaceManager(tmp_path)
    materializer = WorkspaceMaterializer(FakeGitClient(), manager)
    pair = materializer.materialize(
        repository=make_repository(tmp_path),
        task=task,
        candidate=make_candidate(task),
        patch_bytes=PATCH_BYTES,
    )

    materializer.release(pair)
    materializer.release(pair)

    assert manager.invalidated == ["workspace-candidate", "workspace-base"]
    assert not pair.base.runtime.is_usable
    assert not pair.candidate.runtime.is_usable
