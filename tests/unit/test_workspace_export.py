"""Unit tests for deterministic no-follow execution workspace export."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from patchproof.sandbox.workspace_export import (
    MAX_WORKSPACE_CONTENT_MANIFEST_BYTES,
    RuntimeExecutionWorkspaceHandle,
    SecureExecutionWorkspaceManager,
    WorkspaceExporter,
    WorkspaceExportError,
    WorkspaceExportFailureKind,
    WorkspaceExportPolicy,
)
from patchproof.sandbox.workspace_runtime import (
    SecureWorkspaceManager,
    WorkspaceRuntimeSecurityError,
    _validate_workspace_command,
)
from patchproof.sandbox.workspaces import (
    BaseWorkspaceMetadata,
    GitTerminalState,
    MaterializedBaseWorkspace,
    RuntimeWorkspaceHandle,
    WorkspaceRole,
)
from patchproof.serialization import canonical_model_digest, sha256_digest

BASE_COMMIT = "a" * 40
TREE_ID = "b" * 40
NOW = datetime(2026, 7, 21, 12, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class FakeOutcome:
    returncode: int | None = 0
    stdout: bytes = b""
    stderr: bytes = b""
    terminal_state: GitTerminalState = GitTerminalState.EXITED
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    monitored_workspace_bytes: int | None = 1


class FakeExportGit:
    def __init__(self, index: bytes) -> None:
        self.index = index
        self.final_index: bytes | None = None
        self.head = BASE_COMMIT
        self.calls: list[tuple[str, ...]] = []
        self._index_reads = 0

    def materialize_workspace(
        self,
        repository: object,
        workspace: RuntimeWorkspaceHandle,
        base_commit: str,
    ) -> FakeOutcome:
        raise AssertionError("export must not materialize another Git workspace")

    def run_workspace(
        self,
        workspace: RuntimeWorkspaceHandle,
        arguments: tuple[str, ...],
        *,
        stdin: bytes | None = None,
    ) -> FakeOutcome:
        assert workspace.is_usable
        assert stdin is None
        self.calls.append(arguments)
        if arguments == ("rev-parse", "--verify", "HEAD^{commit}"):
            return FakeOutcome(stdout=f"{self.head}\n".encode())
        if arguments == ("write-tree",):
            return FakeOutcome(stdout=f"{TREE_ID}\n".encode())
        if arguments == ("ls-files", "--stage", "-v", "-z"):
            self._index_reads += 1
            if self.final_index is not None and self._index_reads > 1:
                return FakeOutcome(stdout=self.final_index)
            return FakeOutcome(stdout=self.index)
        if arguments == ("diff", "--quiet", "--no-ext-diff", "--no-textconv", "--"):
            return FakeOutcome()
        raise AssertionError(f"unexpected Git command: {arguments!r}")


def _index_entry(mode: str, object_character: str, path: bytes, *, stage: int = 0) -> bytes:
    return f"H {mode} {object_character * 40} {stage}\t".encode() + path + b"\0"


def _control_workspace(
    tmp_path: Path,
    *,
    index: bytes,
) -> tuple[SecureWorkspaceManager, MaterializedBaseWorkspace, FakeExportGit]:
    manager = SecureWorkspaceManager.create(tmp_path / "control-root")
    runtime = manager.reserve(WorkspaceRole.BASE)
    runtime.host_path.mkdir(mode=0o700)
    runtime.host_path.chmod(0o700)
    manager.accept_materialized(runtime)
    (runtime.host_path / ".git").mkdir()
    metadata = BaseWorkspaceMetadata(
        schema_version="1",
        workspace_id=runtime.workspace_id,
        task_id="fixture/export",
        task_manifest_hash=f"sha256:{'c' * 64}",
        repository_url="https://github.com/example/project.git",
        base_commit=BASE_COMMIT,
        tree_id=TREE_ID,
    )
    return (
        manager,
        MaterializedBaseWorkspace(runtime=runtime, metadata=metadata),
        FakeExportGit(index),
    )


def _exporter(
    tmp_path: Path,
    manager: SecureWorkspaceManager,
    git: FakeExportGit,
    *,
    policy: WorkspaceExportPolicy | None = None,
) -> tuple[SecureExecutionWorkspaceManager, WorkspaceExporter]:
    execution_manager = SecureExecutionWorkspaceManager.create(tmp_path / "execution-root")
    exporter = WorkspaceExporter(
        git=git,
        control_workspaces=manager,
        execution_workspaces=execution_manager,
        policy=policy or WorkspaceExportPolicy(),
        clock=lambda: NOW,
    )
    return execution_manager, exporter


def test_exports_only_tracked_content_with_deterministic_host_free_metadata(
    tmp_path: Path,
) -> None:
    index = b"".join(
        (
            _index_entry("120000", "d", b"link"),
            _index_entry("100644", "e", b"pkg/data.txt"),
            _index_entry("100755", "f", b"run.sh"),
        )
    )
    manager, source, git = _control_workspace(tmp_path, index=index)
    checkout = source.runtime.host_path
    (checkout / "pkg").mkdir()
    (checkout / "pkg" / "data.txt").write_bytes(b"payload\n")
    (checkout / "run.sh").write_bytes(b"#!/bin/sh\nexit 0\n")
    (checkout / "run.sh").chmod(0o755)
    os.symlink("pkg/data.txt", checkout / "link")
    execution_manager, exporter = _exporter(tmp_path, manager, git)

    first = exporter.export(source)
    second = exporter.export(source)

    first_path = first.runtime.require_usable_path()
    assert not os.path.lexists(first_path / ".git")
    assert (first_path / "pkg" / "data.txt").read_bytes() == b"payload\n"
    assert stat.S_IMODE((first_path / "pkg" / "data.txt").stat().st_mode) == 0o600
    assert stat.S_IMODE((first_path / "run.sh").stat().st_mode) == 0o700
    assert os.readlink(first_path / "link") == "pkg/data.txt"
    assert first.metadata.workspace_digest == second.metadata.workspace_digest
    assert first.content_manifest_bytes == second.content_manifest_bytes
    assert first.metadata.file_count == 3
    assert first.metadata.directory_count == 1
    assert first.metadata.executable_file_count == 1
    assert first.metadata.symlink_count == 1
    assert str(tmp_path) not in first.metadata.model_dump_json()
    assert str(tmp_path) not in first.content_manifest_bytes.decode()
    assert first.metadata.workspace_digest == sha256_digest(first.content_manifest_bytes)
    assert first.metadata.policy == WorkspaceExportPolicy()
    assert first.metadata.policy.policy_version == "workspace-export-v2"
    assert first.metadata.exporter_version == "workspace-exporter-v2"
    assert first.metadata.policy.max_manifest_bytes == MAX_WORKSPACE_CONTENT_MANIFEST_BYTES
    assert first.metadata.policy_hash == canonical_model_digest(first.metadata.policy)
    assert first.metadata.policy_version == first.metadata.policy.policy_version
    assert (first_path / "pkg" / "data.txt").stat().st_ino != (
        second.runtime.host_path / "pkg" / "data.txt"
    ).stat().st_ino

    first.close()
    first.close()
    second.close()
    assert list(execution_manager.root.iterdir()) == []


def test_quarantine_retains_owned_inode_until_explicit_cleanup(tmp_path: Path) -> None:
    index = _index_entry("100644", "d", b"tracked.txt")
    manager, source, git = _control_workspace(tmp_path, index=index)
    (source.runtime.host_path / "tracked.txt").write_bytes(b"tracked")
    execution_manager, exporter = _exporter(tmp_path, manager, git)
    lease = exporter.export(source)
    original_path = lease.runtime.host_path
    original_inode = original_path.stat().st_ino

    lease.quarantine()
    lease.quarantine()

    assert not lease.runtime.is_usable
    assert not original_path.exists()
    assert lease.runtime.host_path.name.startswith(".patchproof-quarantine-")
    assert lease.runtime.host_path.stat().st_ino == original_inode
    assert list(execution_manager.root.iterdir()) == [lease.runtime.host_path]

    lease.close()
    lease.close()
    assert list(execution_manager.root.iterdir()) == []


@pytest.mark.parametrize(
    ("index", "kind"),
    [
        (_index_entry("100644", "d", b"../escape"), WorkspaceExportFailureKind.UNSAFE_PATH),
        (_index_entry("100644", "d", b".Git/config"), WorkspaceExportFailureKind.UNSAFE_PATH),
        (
            _index_entry("100644", "d", b".patchproof-results/result.xml"),
            WorkspaceExportFailureKind.UNSAFE_PATH,
        ),
        (_index_entry("100644", "d", b"bad-\xff"), WorkspaceExportFailureKind.UNSAFE_PATH),
        (
            _index_entry("100644", "d", b"name") + _index_entry("100644", "e", b"NAME"),
            WorkspaceExportFailureKind.UNSAFE_PATH,
        ),
        (
            _index_entry("100644", "d", b"Dir/a") + _index_entry("100644", "e", b"dir/b"),
            WorkspaceExportFailureKind.UNSAFE_PATH,
        ),
        (
            _index_entry("100644", "d", b"conflict", stage=2),
            WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
        ),
        (
            _index_entry("160000", "d", b"vendor/project"),
            WorkspaceExportFailureKind.UNSUPPORTED_ENTRY,
        ),
    ],
)
def test_rejects_unsafe_or_unsupported_index_before_allocation(
    tmp_path: Path,
    index: bytes,
    kind: WorkspaceExportFailureKind,
) -> None:
    manager, source, git = _control_workspace(tmp_path, index=index)
    execution_manager, exporter = _exporter(tmp_path, manager, git)

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)

    assert captured.value.kind is kind
    assert list(execution_manager.root.iterdir()) == []


@pytest.mark.parametrize("state", [b"h", b"S", b"M"])
def test_rejects_hidden_or_unsupported_index_state_before_allocation(
    tmp_path: Path,
    state: bytes,
) -> None:
    index = state + _index_entry("100644", "d", b"tracked.txt")[1:]
    manager, source, git = _control_workspace(tmp_path, index=index)
    (source.runtime.host_path / "tracked.txt").write_bytes(b"tracked")
    execution_manager, exporter = _exporter(tmp_path, manager, git)

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)

    assert captured.value.kind is WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION
    assert list(execution_manager.root.iterdir()) == []


def test_rejects_control_workspace_whose_head_no_longer_matches_binding(tmp_path: Path) -> None:
    manager, source, git = _control_workspace(tmp_path, index=b"")
    git.head = "d" * 40
    execution_manager, exporter = _exporter(tmp_path, manager, git)

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)

    assert captured.value.kind is WorkspaceExportFailureKind.SOURCE_BINDING_MISMATCH
    assert list(execution_manager.root.iterdir()) == []


def test_final_git_snapshot_change_is_rejected_and_export_is_removed(tmp_path: Path) -> None:
    index = _index_entry("100644", "d", b"tracked.txt")
    manager, source, git = _control_workspace(tmp_path, index=index)
    (source.runtime.host_path / "tracked.txt").write_bytes(b"tracked")
    git.final_index = _index_entry("100644", "e", b"tracked.txt")
    execution_manager, exporter = _exporter(tmp_path, manager, git)

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)

    assert captured.value.kind is WorkspaceExportFailureKind.SOURCE_CHANGED
    assert list(execution_manager.root.iterdir()) == []


def test_copy_time_source_change_is_rejected_and_export_is_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = _index_entry("100644", "d", b"tracked.txt")
    manager, source, git = _control_workspace(tmp_path, index=index)
    tracked_path = source.runtime.host_path / "tracked.txt"
    tracked_path.write_bytes(b"tracked")
    execution_manager, exporter = _exporter(tmp_path, manager, git)
    original_reserve = execution_manager.reserve

    def mutating_reserve(role: WorkspaceRole) -> RuntimeExecutionWorkspaceHandle:
        tracked_path.write_bytes(b"changed during export")
        return original_reserve(role)

    monkeypatch.setattr(execution_manager, "reserve", mutating_reserve)

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)

    assert captured.value.kind is WorkspaceExportFailureKind.SOURCE_CHANGED
    assert list(execution_manager.root.iterdir()) == []


def test_rejects_untracked_entries_and_unexpected_hardlinks(tmp_path: Path) -> None:
    index = _index_entry("100644", "d", b"tracked.txt")
    manager, source, git = _control_workspace(tmp_path, index=index)
    (source.runtime.host_path / "tracked.txt").write_bytes(b"tracked")
    (source.runtime.host_path / "ignored.tmp").write_bytes(b"untracked")
    execution_manager, exporter = _exporter(tmp_path, manager, git)

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)
    assert captured.value.kind is WorkspaceExportFailureKind.UNTRACKED_ENTRY
    assert list(execution_manager.root.iterdir()) == []

    (source.runtime.host_path / "ignored.tmp").unlink()
    outside = tmp_path / "outside.txt"
    (source.runtime.host_path / "tracked.txt").unlink()
    outside.write_bytes(b"tracked")
    os.link(outside, source.runtime.host_path / "tracked.txt")

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)
    assert captured.value.kind is WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION
    assert outside.read_bytes() == b"tracked"
    assert list(execution_manager.root.iterdir()) == []


def test_rejects_escaping_symlink_and_exact_file_limit(tmp_path: Path) -> None:
    index = _index_entry("120000", "d", b"link")
    manager, source, git = _control_workspace(tmp_path, index=index)
    os.symlink("../outside", source.runtime.host_path / "link")
    execution_manager, exporter = _exporter(tmp_path, manager, git)

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)
    assert captured.value.kind is WorkspaceExportFailureKind.UNSAFE_SYMLINK
    assert list(execution_manager.root.iterdir()) == []

    source.runtime.host_path.joinpath("link").unlink()
    source.runtime.host_path.joinpath("large.txt").write_bytes(b"1234")
    git.index = _index_entry("100644", "e", b"large.txt")
    limited = WorkspaceExporter(
        git=git,
        control_workspaces=manager,
        execution_workspaces=execution_manager,
        policy=WorkspaceExportPolicy(max_file_bytes=3, max_total_content_bytes=3),
        clock=lambda: NOW,
    )
    with pytest.raises(WorkspaceExportError) as captured:
        limited.export(source)
    assert captured.value.kind is WorkspaceExportFailureKind.LIMIT_EXCEEDED


def test_rejects_content_manifest_larger_than_its_persisted_policy(
    tmp_path: Path,
) -> None:
    manager, source, git = _control_workspace(tmp_path, index=b"")
    execution_manager, exporter = _exporter(
        tmp_path,
        manager,
        git,
        policy=WorkspaceExportPolicy(max_manifest_bytes=1),
    )

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(source)

    assert captured.value.kind is WorkspaceExportFailureKind.LIMIT_EXCEEDED
    assert "content manifest" in captured.value.detail
    assert list(execution_manager.root.iterdir()) == []


def test_execution_cleanup_never_follows_workspace_symlinks(tmp_path: Path) -> None:
    index = _index_entry("100644", "d", b"tracked.txt")
    manager, source, git = _control_workspace(tmp_path, index=index)
    (source.runtime.host_path / "tracked.txt").write_bytes(b"tracked")
    execution_manager, exporter = _exporter(tmp_path, manager, git)
    lease = exporter.export(source)
    outside = tmp_path / "must-survive"
    outside.mkdir()
    marker = outside / "marker.txt"
    marker.write_text("preserved", encoding="utf-8")
    os.symlink(outside, lease.runtime.host_path / "cleanup-link")

    lease.close()
    lease.close()

    assert marker.read_text(encoding="utf-8") == "preserved"
    assert list(execution_manager.root.iterdir()) == []


def test_reserved_junit_capture_requires_original_bounded_regular_inode(tmp_path: Path) -> None:
    index = _index_entry("100644", "d", b"tracked.txt")
    manager, source, git = _control_workspace(tmp_path, index=index)
    (source.runtime.host_path / "tracked.txt").write_bytes(b"tracked")
    _execution_manager, exporter = _exporter(tmp_path, manager, git)
    lease = exporter.export(source)
    token = lease.prepare_pytest_junit(max_bytes=64)
    result_path = lease.runtime.host_path / token.logical_path
    payload = b'<testsuites tests="1" failures="0"/>\n'
    result_path.write_bytes(payload)

    captured = lease.read_pytest_junit(token)

    assert captured.data == payload
    assert captured.byte_count == len(payload)
    assert captured.digest == sha256_digest(payload)

    result_path.unlink()
    outside = tmp_path / "outside.xml"
    outside.write_bytes(b"must survive")
    os.symlink(outside, result_path)
    with pytest.raises(WorkspaceExportError) as replaced:
        lease.read_pytest_junit(token)
    assert replaced.value.kind is WorkspaceExportFailureKind.DESTINATION_SECURITY_VIOLATION
    assert outside.read_bytes() == b"must survive"
    lease.close()


def test_reserved_junit_capture_enforces_its_exact_byte_limit(tmp_path: Path) -> None:
    index = _index_entry("100644", "d", b"tracked.txt")
    manager, source, git = _control_workspace(tmp_path, index=index)
    (source.runtime.host_path / "tracked.txt").write_bytes(b"tracked")
    _execution_manager, exporter = _exporter(tmp_path, manager, git)
    lease = exporter.export(source)
    token = lease.prepare_pytest_junit(max_bytes=3)
    (lease.runtime.host_path / token.logical_path).write_bytes(b"four")

    with pytest.raises(WorkspaceExportError) as captured:
        lease.read_pytest_junit(token)

    assert captured.value.kind is WorkspaceExportFailureKind.LIMIT_EXCEEDED
    lease.close()


def test_workspace_git_command_gate_rejects_write_affecting_extra_options() -> None:
    with pytest.raises(WorkspaceRuntimeSecurityError, match="exact diff"):
        _validate_workspace_command(
            (
                "diff",
                "--quiet",
                "--no-ext-diff",
                "--no-textconv",
                "--output=/tmp/escaped",
                "--",
            ),
            stdin=None,
        )

    patch = b"diff --git a/a b/a\n"
    with pytest.raises(WorkspaceRuntimeSecurityError, match="exact git apply"):
        _validate_workspace_command(
            (
                "apply",
                "--index",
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
                "--build-fake-ancestor=/tmp/escaped",
            ),
            stdin=patch,
        )
