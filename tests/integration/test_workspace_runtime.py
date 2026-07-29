"""Actual-Git integration tests for isolated standalone workspaces."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Never

import pytest

from patchproof.artifacts import ArtifactReference
from patchproof.sandbox.git import RepositoryHandle
from patchproof.sandbox.workspace_export import (
    SecureExecutionWorkspaceManager,
    WorkspaceExporter,
    WorkspaceExportError,
    WorkspaceExportFailureKind,
    WorkspaceExportPolicy,
)
from patchproof.sandbox.workspace_runtime import (
    BoundedWorkspaceGitClient,
    SecureWorkspaceManager,
    WorkspaceRuntimePolicy,
    WorkspaceRuntimeSecurityError,
)
from patchproof.sandbox.workspaces import (
    PatchApplicationError,
    PatchFailureKind,
    WorkspaceMaterializer,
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

GIT_EXECUTABLE = shutil.which("git")
NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)
REPOSITORY_URL = "https://github.com/example/project.git"
PATCH_BYTES = (
    b"diff --git a/example.py b/example.py\n"
    b"--- a/example.py\n"
    b"+++ b/example.py\n"
    b"@@ -1 +1 @@\n"
    b'-value = "old"\n'
    b'+value = "new"\n'
)
TRAVERSAL_PATCH_BYTES = (
    b"diff --git a/example.py b/../escaped.py\n"
    b"--- a/example.py\n"
    b"+++ b/../escaped.py\n"
    b"@@ -1 +1 @@\n"
    b'-value = "old"\n'
    b'+value = "escaped"\n'
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        GIT_EXECUTABLE is None or os.name != "posix",
        reason="requires Git and POSIX no-follow directory operations",
    ),
]


@dataclass(frozen=True, slots=True)
class TrustedRepositoryFixture:
    """Test-local provider output; never accepted through a production manifest URL."""

    handle: RepositoryHandle
    task: LoadedTaskManifest
    bare_path: Path
    git_executable: Path


def _git_path() -> Path:
    assert GIT_EXECUTABLE is not None
    return Path(GIT_EXECUTABLE).resolve(strict=True)


def _run_git(git: Path, cwd: Path, *arguments: str) -> bytes:
    environment = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "HOME": str(cwd),
        "LANG": "C",
        "LC_ALL": "C",
    }
    completed = subprocess.run(
        (str(git), *arguments),
        cwd=cwd,
        env=environment,
        check=False,
        capture_output=True,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"test-local Git command failed: {arguments!r}: "
            f"{completed.stderr.decode('utf-8', errors='replace')}"
        )
    return completed.stdout


def _provide_trusted_repository(tmp_path: Path) -> TrustedRepositoryFixture:
    """Build a tiny local origin and expose only a production RepositoryHandle."""

    git = _git_path()
    source = tmp_path / "fixture-source"
    source.mkdir(mode=0o700)
    _run_git(git, source, "init", "--quiet")
    _run_git(git, source, "config", "user.name", "PatchProof test provider")
    _run_git(git, source, "config", "user.email", "fixture@example.invalid")
    (source / "example.py").write_bytes(b'value = "old"\n')
    (source / "run.sh").write_bytes(b"#!/bin/sh\nexit 0\n")
    (source / "run.sh").chmod(0o755)
    os.symlink("example.py", source / "example-link")
    _run_git(git, source, "add", "--", "example.py", "run.sh", "example-link")
    _run_git(git, source, "commit", "--quiet", "--no-gpg-sign", "-m", "fixture base")
    base_commit = _run_git(git, source, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()

    bare_path = tmp_path / "acquired.git"
    _run_git(git, tmp_path, "clone", "--quiet", "--bare", "--", str(source), str(bare_path))
    bare_path.chmod(0o700)

    provenance = SourceProvenance(
        source_name="integration-fixture",
        source_record_id="local-provider-1",
        imported_at=NOW,
        importer_version="tests@1",
    )
    manifest = TaskManifest(
        schema_version="1",
        task_id="integration/workspace-runtime",
        title="Change the fixture value",
        issue=IssueSpec(
            description="Change the fixture value from old to new.",
            source_type="test_fixture",
            source_id="workspace-runtime-1",
        ),
        repository=RepositorySpec(
            schema_version="1",
            repository_url=REPOSITORY_URL,
            base_commit=base_commit,
            vcs_type="git",
            checkout_subdirectory=".",
            python_version="3.12",
            environment_image=(f"ghcr.io/patchproof/python:3.12@sha256:{'f' * 64}"),
        ),
        original_test_commands=(TestCommand(argv=("pytest", "-q"), working_directory="."),),
        source_provenance=provenance,
    )
    canonical_bytes = canonical_json_bytes(manifest)
    task = LoadedTaskManifest(
        manifest=manifest,
        manifest_hash=canonical_model_digest(manifest),
        source_hash=sha256_digest(canonical_bytes),
        source_size_bytes=len(canonical_bytes),
        source_format="json",
        source_label="integration-fixture.json",
        original_bytes=canonical_bytes,
        canonical_bytes=canonical_bytes,
    )
    return TrustedRepositoryFixture(
        handle=RepositoryHandle(
            object_store=bare_path.resolve(strict=True),
            repository_url=REPOSITORY_URL,
            resolved_commit=base_commit,
        ),
        task=task,
        bare_path=bare_path,
        git_executable=git,
    )


def _candidate(
    task: LoadedTaskManifest,
    patch_bytes: bytes,
    *,
    candidate_id: str,
) -> PatchCandidate:
    digest = sha256_digest(patch_bytes)
    return PatchCandidate(
        schema_version="1",
        candidate_id=candidate_id,
        task_id=task.manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=task.manifest.repository.base_commit,
        patch_artefact=ArtifactReference(
            digest=digest,
            byte_count=len(patch_bytes),
            media_type="text/x-diff",
            producer="integration-fixture",
            logical_name=f"candidates/{candidate_id}.diff",
        ),
        patch_format="unified_diff",
        patch_hash=digest,
        producer_type="synthetic",
        recorded_at=NOW,
        source_provenance=task.manifest.source_provenance,
    )


def _store_fingerprint(root: Path) -> str:
    """Hash names, safe file types, modes, symlink targets, and exact file bytes."""

    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix().encode()
        metadata = path.lstat()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        digest.update(stat.S_IFMT(metadata.st_mode).to_bytes(8, "big"))
        digest.update(stat.S_IMODE(metadata.st_mode).to_bytes(8, "big"))
        if stat.S_ISREG(metadata.st_mode):
            digest.update(path.read_bytes())
        elif stat.S_ISLNK(metadata.st_mode):
            digest.update(os.readlink(path).encode())
    return digest.hexdigest()


def _runtime(
    fixture: TrustedRepositoryFixture,
    tmp_path: Path,
) -> tuple[SecureWorkspaceManager, BoundedWorkspaceGitClient, WorkspaceMaterializer]:
    manager = SecureWorkspaceManager.create(tmp_path / "workspace-root")
    client = BoundedWorkspaceGitClient(
        policy=WorkspaceRuntimePolicy(
            git_executable=fixture.git_executable,
            command_timeout_seconds=10,
            stdout_max_bytes=1024 * 1024,
            stderr_max_bytes=1024 * 1024,
            max_workspace_bytes=8 * 1024 * 1024,
            max_patch_bytes=1024 * 1024,
            poll_interval_seconds=0.005,
            termination_grace_seconds=0.02,
        ),
        workspaces=manager,
    )
    return manager, client, WorkspaceMaterializer(client, manager)


def test_workspace_git_client_rejects_symlinked_executable(tmp_path: Path) -> None:
    executable = tmp_path / "git"
    executable.write_bytes(b"fixture")
    executable.chmod(0o700)
    linked = tmp_path / "linked-git"
    linked.symlink_to(executable)
    manager = SecureWorkspaceManager.create(tmp_path / "workspace-root")

    with pytest.raises(WorkspaceRuntimeSecurityError, match="trusted-file policy"):
        BoundedWorkspaceGitClient(
            policy=WorkspaceRuntimePolicy(git_executable=linked),
            workspaces=manager,
        )


def test_workspace_git_client_revalidates_after_runner_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = tmp_path / "git"
    executable.write_bytes(b"trusted Git fixture")
    executable.chmod(0o700)
    manager = SecureWorkspaceManager.create(tmp_path / "workspace-root")
    client = BoundedWorkspaceGitClient(
        policy=WorkspaceRuntimePolicy(git_executable=executable),
        workspaces=manager,
    )
    cwd = tmp_path / "command-root"
    cwd.mkdir(mode=0o700)

    def failing_runner(*_args: object, **_kwargs: object) -> Never:
        executable.write_bytes(b"changed Git fixture")
        raise RuntimeError("simulated bounded-runner failure")

    monkeypatch.setattr(
        "patchproof.sandbox.workspace_runtime.run_trusted_process",
        failing_runner,
    )

    with pytest.raises(
        WorkspaceRuntimeSecurityError,
        match="identity changed during failed invocation",
    ):
        client._execute(
            cwd=cwd,
            arguments=("status",),
            monitored_path=cwd,
            allow_missing_workspace=False,
        )


def test_actual_git_materializes_isolated_exact_patch_and_cleans_no_follow(
    tmp_path: Path,
) -> None:
    fixture = _provide_trusted_repository(tmp_path)
    store_before = _store_fingerprint(fixture.bare_path)
    accounting_before = _run_git(
        fixture.git_executable,
        fixture.bare_path,
        "count-objects",
        "-v",
    )
    manager, _client, materializer = _runtime(fixture, tmp_path)

    pair = materializer.materialize(
        repository=fixture.handle,
        task=fixture.task,
        candidate=_candidate(fixture.task, PATCH_BYTES, candidate_id="valid-candidate"),
        patch_bytes=PATCH_BYTES,
    )

    assert pair.base.runtime.host_path != pair.candidate.runtime.host_path
    assert (pair.base.runtime.host_path / ".git").is_dir()
    assert (pair.candidate.runtime.host_path / ".git").is_dir()
    assert (pair.base.runtime.host_path / "example.py").read_bytes() == b'value = "old"\n'
    assert (pair.candidate.runtime.host_path / "example.py").read_bytes() == (b'value = "new"\n')
    assert pair.base.metadata.base_commit == fixture.handle.resolved_commit
    assert pair.candidate.metadata.base_commit == fixture.handle.resolved_commit
    assert pair.candidate.metadata.patch_hash == sha256_digest(PATCH_BYTES)
    assert pair.candidate.metadata.changed_files[0].path == "example.py"
    assert _store_fingerprint(fixture.bare_path) == store_before
    assert (
        _run_git(fixture.git_executable, fixture.bare_path, "count-objects", "-v")
        == accounting_before
    )

    outside = tmp_path / "must-survive"
    outside.mkdir()
    marker = outside / "marker.txt"
    marker.write_text("preserved", encoding="utf-8")
    os.symlink(outside, pair.candidate.runtime.host_path / "cleanup-link")
    manager.invalidate(pair.candidate.runtime)
    manager.invalidate(pair.candidate.runtime)
    manager.invalidate(pair.base.runtime)
    manager.invalidate(pair.base.runtime)

    assert marker.read_text(encoding="utf-8") == "preserved"
    assert list(manager.root.iterdir()) == []
    assert _store_fingerprint(fixture.bare_path) == store_before


def test_actual_git_rejects_traversal_patch_without_mutating_acquired_store(
    tmp_path: Path,
) -> None:
    fixture = _provide_trusted_repository(tmp_path)
    store_before = _store_fingerprint(fixture.bare_path)
    accounting_before = _run_git(
        fixture.git_executable,
        fixture.bare_path,
        "count-objects",
        "-v",
    )
    manager, _client, materializer = _runtime(fixture, tmp_path)

    with pytest.raises(PatchApplicationError) as captured:
        materializer.materialize(
            repository=fixture.handle,
            task=fixture.task,
            candidate=_candidate(
                fixture.task,
                TRAVERSAL_PATCH_BYTES,
                candidate_id="traversal-candidate",
            ),
            patch_bytes=TRAVERSAL_PATCH_BYTES,
        )

    assert captured.value.kind is PatchFailureKind.CHECK_REJECTED
    assert not (tmp_path / "escaped.py").exists()
    assert list(manager.root.iterdir()) == []
    assert _store_fingerprint(fixture.bare_path) == store_before
    assert (
        _run_git(fixture.git_executable, fixture.bare_path, "count-objects", "-v")
        == accounting_before
    )


def test_actual_git_exports_distinct_deterministic_git_free_execution_trees(
    tmp_path: Path,
) -> None:
    fixture = _provide_trusted_repository(tmp_path)
    store_before = _store_fingerprint(fixture.bare_path)
    manager, client, materializer = _runtime(fixture, tmp_path)
    pair = materializer.materialize(
        repository=fixture.handle,
        task=fixture.task,
        candidate=_candidate(fixture.task, PATCH_BYTES, candidate_id="export-candidate"),
        patch_bytes=PATCH_BYTES,
    )
    execution_manager = SecureExecutionWorkspaceManager.create(tmp_path / "execution-root")
    exporter = WorkspaceExporter(
        git=client,
        control_workspaces=manager,
        execution_workspaces=execution_manager,
        policy=WorkspaceExportPolicy(
            max_files=100,
            max_entries=200,
            max_file_bytes=1024 * 1024,
            max_total_content_bytes=2 * 1024 * 1024,
            max_path_bytes=1024,
            max_component_bytes=255,
            max_depth=16,
            max_symlink_target_bytes=1024,
        ),
        clock=lambda: NOW,
    )

    base = exporter.export(pair.base)
    repeated_base = exporter.export(pair.base)
    candidate = exporter.export(pair.candidate)

    assert not os.path.lexists(base.runtime.host_path / ".git")
    assert not os.path.lexists(candidate.runtime.host_path / ".git")
    assert (base.runtime.host_path / "example.py").read_bytes() == b'value = "old"\n'
    assert (candidate.runtime.host_path / "example.py").read_bytes() == b'value = "new"\n'
    assert stat.S_IMODE((base.runtime.host_path / "example.py").stat().st_mode) == 0o600
    assert stat.S_IMODE((base.runtime.host_path / "run.sh").stat().st_mode) == 0o700
    assert os.readlink(base.runtime.host_path / "example-link") == "example.py"
    assert base.metadata.workspace_digest == repeated_base.metadata.workspace_digest
    assert base.metadata.workspace_digest != candidate.metadata.workspace_digest
    assert base.runtime.host_path != candidate.runtime.host_path
    assert (base.runtime.host_path / "example.py").stat().st_ino != (
        candidate.runtime.host_path / "example.py"
    ).stat().st_ino
    assert str(tmp_path) not in base.metadata.model_dump_json()
    assert _store_fingerprint(fixture.bare_path) == store_before

    base.close()
    base.close()
    repeated_base.close()
    candidate.close()
    materializer.release(pair)
    materializer.release(pair)
    assert list(execution_manager.root.iterdir()) == []
    assert list(manager.root.iterdir()) == []
    assert _store_fingerprint(fixture.bare_path) == store_before


def test_actual_git_export_rejects_assume_unchanged_tracked_content(tmp_path: Path) -> None:
    fixture = _provide_trusted_repository(tmp_path)
    manager, client, materializer = _runtime(fixture, tmp_path)
    pair = materializer.materialize(
        repository=fixture.handle,
        task=fixture.task,
        candidate=_candidate(fixture.task, PATCH_BYTES, candidate_id="hidden-state-candidate"),
        patch_bytes=PATCH_BYTES,
    )
    _run_git(
        fixture.git_executable,
        pair.base.runtime.host_path,
        "update-index",
        "--assume-unchanged",
        "--",
        "example.py",
    )
    (pair.base.runtime.host_path / "example.py").write_bytes(b'value = "hidden"\n')
    _run_git(
        fixture.git_executable,
        pair.base.runtime.host_path,
        "diff",
        "--quiet",
        "--no-ext-diff",
        "--no-textconv",
        "--",
    )
    execution_manager = SecureExecutionWorkspaceManager.create(tmp_path / "execution-root")
    exporter = WorkspaceExporter(
        git=client,
        control_workspaces=manager,
        execution_workspaces=execution_manager,
        policy=WorkspaceExportPolicy(),
        clock=lambda: NOW,
    )

    with pytest.raises(WorkspaceExportError) as captured:
        exporter.export(pair.base)

    assert captured.value.kind is WorkspaceExportFailureKind.SOURCE_SECURITY_VIOLATION
    assert list(execution_manager.root.iterdir()) == []
    materializer.release(pair)
    assert list(manager.root.iterdir()) == []
