"""Cross-process tests for exclusive local artefact-root writer coordination."""

from __future__ import annotations

import hashlib
import os
import selectors
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from patchproof.artifacts import (
    ArtefactStoreBusyError,
    ArtefactStoreReadOnlyError,
    ArtefactStoreWriterLockError,
    ArtifactReference,
    LocalArtifactStore,
)
from patchproof.artifacts.coordination import LocalArtifactRootWriterLease
from patchproof.sandbox.models import (
    NetworkPolicy,
    SandboxIdentity,
    SandboxLimits,
    ToolVersion,
)
from patchproof.serialization import canonical_json_bytes, canonical_model_digest
from patchproof.tasks.loader import LoadedTaskManifest
from patchproof.tasks.models import (
    IssueSpec,
    PatchCandidate,
    RepositorySpec,
    SourceProvenance,
    TaskManifest,
    TestCommand,
)
from patchproof.verification.pytest_junit import PytestJUnitLimits
from patchproof.verification.run_records import (
    VerificationRunCreation,
    VerifierSourceIdentity,
    create_original_test_harness_configuration,
    create_running_verification_run,
)
from patchproof.verification.run_store import (
    LocalVerificationRunStore,
    StoredVerificationRun,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.name != "posix" or not hasattr(os, "O_DIRECTORY"),
        reason="exclusive writer coordination requires POSIX directory flock support",
    ),
]

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_CHILD_TIMEOUT_SECONDS = 10
_THREAD_TIMEOUT_SECONDS = 10
_BLOCKED_OPERATION_CHECK_SECONDS = 1

_NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
_COMMIT = "a" * 40
_PATCH_BYTES = b"diff --git a/a.py b/a.py\n"
_PATCH_DIGEST = "sha256:" + hashlib.sha256(_PATCH_BYTES).hexdigest()
_IMAGE_DIGEST = "sha256:" + ("b" * 64)
_IMAGE_REFERENCE = f"registry.example/patchproof@{_IMAGE_DIGEST}"
_VERIFIER_REVISION = "c" * 40

_HOLD_WRITER_SCRIPT = """
import sys
from pathlib import Path
from patchproof.artifacts import LocalArtifactStore

root = Path(sys.argv[1])
with LocalArtifactStore(root, writable=True):
    print("READY", flush=True)
    if sys.stdin.readline() != "release\\n":
        raise SystemExit(3)
"""

_TRY_WRITER_SCRIPT = """
import sys
from pathlib import Path
from patchproof.artifacts import ArtefactStoreBusyError, LocalArtifactStore

root = Path(sys.argv[1])
try:
    store = LocalArtifactStore(root, writable=True)
except ArtefactStoreBusyError:
    print("BUSY", flush=True)
else:
    store.close()
    print("ACQUIRED", flush=True)
    raise SystemExit(4)
"""

_WAIT_AFTER_EXEC_SCRIPT = """
import sys

print("READY", flush=True)
if sys.stdin.readline() != "release\\n":
    raise SystemExit(3)
"""

_FORK_REJECTION_SCRIPT = """
import os
import sys
from pathlib import Path
from patchproof.artifacts import ArtefactStoreWriterLockError
from patchproof.artifacts.coordination import LocalArtifactRootWriterLease

root = Path(sys.argv[1])
root.mkdir(mode=0o700)
root.chmod(0o700)
lease = LocalArtifactRootWriterLease.acquire(root)
read_descriptor, write_descriptor = os.pipe()
child_pid = os.fork()
if child_pid == 0:
    os.close(read_descriptor)
    try:
        lease.assert_authorizes(root)
    except ArtefactStoreWriterLockError:
        os.write(write_descriptor, b"REJECTED")
        child_status = 0
    else:
        os.write(write_descriptor, b"ACCEPTED")
        child_status = 5
    finally:
        lease.close()
        os.close(write_descriptor)
    os._exit(child_status)

os.close(write_descriptor)
observed = os.read(read_descriptor, 64)
os.close(read_descriptor)
_, wait_status = os.waitpid(child_pid, 0)
lease.assert_authorizes(root)
lease.close()
if observed != b"REJECTED" or os.waitstatus_to_exitcode(wait_status) != 0:
    raise SystemExit(6)
print("FORK_REJECTED", flush=True)
"""


def _spawn(script: str, root: Path, *, close_fds: bool = True) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", script, str(root)],
        cwd=_REPOSITORY_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        close_fds=close_fds,
    )


def _read_child_line(process: subprocess.Popen[str]) -> str:
    stdout = process.stdout
    if stdout is None:
        raise AssertionError("child stdout pipe is unavailable")
    with selectors.DefaultSelector() as selector:
        selector.register(stdout, selectors.EVENT_READ)
        if not selector.select(timeout=_CHILD_TIMEOUT_SECONDS):
            _terminate_child(process)
            pytest.fail("child did not report readiness before the test timeout")
    return stdout.readline().rstrip("\n")


def _release_child(process: subprocess.Popen[str]) -> None:
    stdin = process.stdin
    if stdin is None:
        raise AssertionError("child stdin pipe is unavailable")
    stdin.write("release\n")
    stdin.flush()
    stdout, stderr = process.communicate(timeout=_CHILD_TIMEOUT_SECONDS)
    assert process.returncode == 0, (stdout, stderr)


def _terminate_child(process: subprocess.Popen[str]) -> tuple[str, str]:
    if process.poll() is None:
        process.kill()
    try:
        return process.communicate(timeout=_CHILD_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.communicate(timeout=_CHILD_TIMEOUT_SECONDS)


def _put(
    store: LocalArtifactStore,
    data: bytes = b"coordinated evidence\n",
) -> ArtifactReference:
    return store.put(
        data,
        media_type="text/plain",
        producer="artifact-coordination-integration-test@1",
        logical_name="coordination/evidence.txt",
    )


def _verification_creation(
    artifact_store: LocalArtifactStore,
    *,
    run_id: str = "coordination-verification-run",
) -> VerificationRunCreation:
    provenance = SourceProvenance(
        source_name="fixture",
        source_record_id="coordination-task",
        imported_at=_NOW,
        importer_version="artifact-coordination-integration-test@1",
    )
    manifest = TaskManifest(
        schema_version="1",
        task_id="fixture/artifact-coordination",
        revision=1,
        title="Coordinate one durable verification run",
        issue=IssueSpec(
            description="Retain a complete start anchor while closing the writer.",
            source_type="fixture",
            source_id="coordination-issue",
        ),
        repository=RepositorySpec(
            schema_version="1",
            repository_url="https://github.com/example/project.git",
            base_commit=_COMMIT,
            vcs_type="git",
            checkout_subdirectory=".",
            python_version="3.12",
            environment_image=_IMAGE_REFERENCE,
        ),
        original_test_commands=(
            TestCommand(argv=("python", "-m", "pytest"), working_directory="."),
        ),
        source_provenance=provenance,
    )
    manifest_bytes = canonical_json_bytes(manifest)
    task = LoadedTaskManifest(
        manifest=manifest,
        manifest_hash=canonical_model_digest(manifest),
        source_hash=canonical_model_digest(manifest),
        source_size_bytes=len(manifest_bytes),
        source_format="json",
        source_label="coordination-fixture.json",
        original_bytes=manifest_bytes,
        canonical_bytes=manifest_bytes,
    )
    patch = artifact_store.put(
        _PATCH_BYTES,
        media_type="text/x-diff",
        producer="artifact-coordination-integration-test@1",
        logical_name="candidates/coordination-candidate.diff",
    )
    candidate = PatchCandidate(
        schema_version="1",
        candidate_id="coordination-candidate",
        task_id=manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=_COMMIT,
        patch_artefact=patch,
        patch_format="unified_diff",
        patch_hash=_PATCH_DIGEST,
        producer_type="agent",
        recorded_at=_NOW,
        source_provenance=provenance,
        agent_run_id="coordination-agent-run",
    )
    sandbox = SandboxIdentity(
        policy_name="docker-local",
        policy_version="docker-local-v1",
        limits=SandboxLimits(
            cpu_millicores=1_000,
            memory_bytes=256 * 1024 * 1024,
            swap_bytes=0,
            process_limit=64,
            open_file_limit=256,
            writable_storage_bytes=128 * 1024 * 1024,
            stdout_max_bytes=1_024,
            stderr_max_bytes=1_024,
            timeout_ms=30_000,
            network_policy=NetworkPolicy.NONE,
        ),
        capability_warnings=("fixture warning",),
    )
    configuration = create_original_test_harness_configuration(
        sandbox=sandbox,
        writable_tmpfs_bytes=16 * 1024 * 1024,
        run_as_uid=1000,
        run_as_gid=1000,
        max_patch_bytes=1024 * 1024,
        junit_limits=PytestJUnitLimits(),
    )
    return create_running_verification_run(
        task=task,
        candidate=candidate,
        harness_configuration=configuration,
        verifier_source=VerifierSourceIdentity(
            schema_version="1",
            provenance="caller_asserted",
            revision=_VERIFIER_REVISION,
            dirty=False,
        ),
        tool_versions=(ToolVersion(name="python", version="3.12"),),
        clock=lambda: _NOW,
        id_factory=lambda _prefix: run_id,
        experiment_run_id="coordination-experiment",
    )


def _join_threads(*threads: threading.Thread) -> None:
    for thread in threads:
        thread.join(timeout=_THREAD_TIMEOUT_SECONDS)
    for thread in threads:
        assert not thread.is_alive(), f"{thread.name} did not finish before the test timeout"


def test_second_writer_in_same_process_fails_fast(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"

    with LocalArtifactStore(root, writable=True) as writer:
        assert writer.writable
        with pytest.raises(ArtefactStoreBusyError, match="active writer"):
            LocalArtifactStore(root, writable=True)

    with LocalArtifactStore(root, writable=True) as next_writer:
        next_writer.assert_writer()


def test_spawned_process_cannot_acquire_held_root(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"

    with LocalArtifactStore(root, writable=True):
        completed = subprocess.run(
            [sys.executable, "-c", _TRY_WRITER_SCRIPT, str(root)],
            cwd=_REPOSITORY_ROOT,
            capture_output=True,
            text=True,
            timeout=_CHILD_TIMEOUT_SECONDS,
            check=False,
        )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "BUSY"


def test_spawned_writer_releases_root_after_normal_exit(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    process = _spawn(_HOLD_WRITER_SCRIPT, root)
    try:
        assert _read_child_line(process) == "READY"
        with pytest.raises(ArtefactStoreBusyError, match="active writer"):
            LocalArtifactStore(root, writable=True)
        _release_child(process)
    finally:
        if process.poll() is None:
            _terminate_child(process)

    with LocalArtifactStore(root, writable=True) as writer:
        writer.assert_writer()


def test_different_roots_can_have_simultaneous_writers(tmp_path: Path) -> None:
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"

    with (
        LocalArtifactStore(first_root, writable=True) as first,
        LocalArtifactStore(second_root, writable=True) as second,
    ):
        first.assert_writer()
        second.assert_writer()


def test_read_only_store_reads_while_writer_is_active(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    data = b"immutable while writing\n"

    with LocalArtifactStore(root, writable=True) as writer:
        reference = _put(writer, data)
        with LocalArtifactStore(root, writable=False) as reader:
            assert reader.read(reference, max_bytes=len(data)) == data
            with pytest.raises(ArtefactStoreReadOnlyError, match="active writer lease"):
                reader.assert_writer()


def test_normal_context_exit_releases_writer(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"

    with LocalArtifactStore(root, writable=True):
        pass

    with LocalArtifactStore(root, writable=True) as next_writer:
        next_writer.assert_writer()


@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
def test_exceptional_context_exit_releases_writer(
    tmp_path: Path,
    error_type: type[BaseException],
) -> None:
    root = tmp_path / "artifacts"

    with pytest.raises(error_type), LocalArtifactStore(root, writable=True):
        raise error_type("injected context exit")

    with LocalArtifactStore(root, writable=True) as next_writer:
        next_writer.assert_writer()


def test_abrupt_child_exit_releases_writer_without_stale_recovery(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    process = _spawn(_HOLD_WRITER_SCRIPT, root)
    try:
        assert _read_child_line(process) == "READY"
        process.kill()
        process.communicate(timeout=_CHILD_TIMEOUT_SECONDS)
        assert process.returncode is not None and process.returncode != 0
    finally:
        if process.poll() is None:
            _terminate_child(process)

    with LocalArtifactStore(root, writable=True) as writer:
        writer.assert_writer()


def test_writer_descriptor_is_not_retained_across_exec(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    writer = LocalArtifactStore(root, writable=True)
    process = _spawn(_WAIT_AFTER_EXEC_SCRIPT, root, close_fds=False)
    try:
        assert _read_child_line(process) == "READY"
        writer.close()
        with LocalArtifactStore(root, writable=True) as replacement:
            replacement.assert_writer()
        _release_child(process)
    finally:
        writer.close()
        if process.poll() is None:
            _terminate_child(process)


def test_writer_lease_rejects_replaced_root(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    moved_root = tmp_path / "moved-artifacts"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    lease = LocalArtifactRootWriterLease.acquire(root)
    try:
        root.rename(moved_root)
        root.mkdir(mode=0o700)
        root.chmod(0o700)

        with pytest.raises(ArtefactStoreWriterLockError, match="changed"):
            lease.assert_authorizes(root)
    finally:
        lease.close()


def test_writer_lease_rejects_permissive_root(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    root.mkdir(mode=0o700)
    root.chmod(0o755)

    with pytest.raises(ArtefactStoreWriterLockError, match="mode 0o700"):
        LocalArtifactRootWriterLease.acquire(root)


def test_writer_lease_rejects_set_id_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "artifacts"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)

    with pytest.raises(ArtefactStoreWriterLockError, match="set-ID"):
        LocalArtifactRootWriterLease.acquire(root)


def test_writer_lease_rejects_symlink_root(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    target.chmod(0o700)
    root = tmp_path / "artifacts"
    root.symlink_to(target, target_is_directory=True)

    with pytest.raises(ArtefactStoreWriterLockError, match="symlink"):
        LocalArtifactRootWriterLease.acquire(root)


def test_writer_lease_rejects_non_directory_root(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    root.write_bytes(b"not a directory")

    with pytest.raises(ArtefactStoreWriterLockError, match="real directory"):
        LocalArtifactRootWriterLease.acquire(root)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork inheritance requires os.fork")
def test_forked_process_cannot_use_inherited_writer_authority(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"

    completed = subprocess.run(
        [sys.executable, "-c", _FORK_REJECTION_SCRIPT, str(root)],
        cwd=_REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        timeout=_CHILD_TIMEOUT_SECONDS,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "FORK_REJECTED"


def test_close_waits_for_active_put_before_releasing_writer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "artifacts"
    data = b"put remains protected through immutable publication\n"
    writer = LocalArtifactStore(root, writable=True)
    original_validation = writer._validate_store_directories
    validation_finished = threading.Event()
    release_put = threading.Event()
    put_finished = threading.Event()
    close_started = threading.Event()
    close_finished = threading.Event()
    put_results: list[ArtifactReference] = []
    put_errors: list[BaseException] = []
    close_errors: list[BaseException] = []

    def pause_after_validation() -> None:
        original_validation()
        validation_finished.set()
        if not release_put.wait(timeout=_THREAD_TIMEOUT_SECONDS):
            raise AssertionError("put release was not signalled before the test timeout")

    def publish_blob() -> None:
        try:
            put_results.append(_put(writer, data))
        except BaseException as error:
            put_errors.append(error)
        finally:
            put_finished.set()

    def close_writer() -> None:
        close_started.set()
        try:
            writer.close()
        except BaseException as error:
            close_errors.append(error)
        finally:
            close_finished.set()

    monkeypatch.setattr(writer, "_validate_store_directories", pause_after_validation)
    put_thread = threading.Thread(target=publish_blob, name="paused-artifact-put", daemon=True)
    close_thread = threading.Thread(target=close_writer, name="concurrent-store-close", daemon=True)
    put_thread.start()
    try:
        assert validation_finished.wait(timeout=_THREAD_TIMEOUT_SECONDS)
        assert not put_finished.is_set()
        close_thread.start()
        assert close_started.wait(timeout=_THREAD_TIMEOUT_SECONDS)
        assert not close_finished.wait(timeout=_BLOCKED_OPERATION_CHECK_SECONDS)

        with pytest.raises(ArtefactStoreBusyError, match="active writer"):
            LocalArtifactStore(root, writable=True)
        assert not close_finished.is_set()
    finally:
        release_put.set()
        _join_threads(put_thread, close_thread)
        writer.close()

    assert put_errors == []
    assert close_errors == []
    assert len(put_results) == 1
    with LocalArtifactStore(root, writable=True) as replacement:
        replacement.assert_writer()
        assert replacement.read(put_results[0], max_bytes=len(data)) == data


def test_close_waits_for_create_new_start_anchor_before_releasing_writer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "artifacts"
    writer = LocalArtifactStore(root, writable=True)
    run_store = LocalVerificationRunStore(writer)
    creation = _verification_creation(writer)
    run_id = creation.verification_run.verification_run_id
    original_publish = run_store._publish_anchor
    start_publication_reached = threading.Event()
    release_publication = threading.Event()
    create_finished = threading.Event()
    close_started = threading.Event()
    close_finished = threading.Event()
    create_results: list[StoredVerificationRun] = []
    create_errors: list[BaseException] = []
    close_errors: list[BaseException] = []

    def pause_start_publication(path: Path, data: bytes) -> None:
        if path.name == "start.json":
            start_publication_reached.set()
            if not release_publication.wait(timeout=_THREAD_TIMEOUT_SECONDS):
                raise AssertionError(
                    "start-anchor publication was not released before the test timeout"
                )
        original_publish(path, data)

    def create_run() -> None:
        try:
            create_results.append(run_store.create_new(creation))
        except BaseException as error:
            create_errors.append(error)
        finally:
            create_finished.set()

    def close_writer() -> None:
        close_started.set()
        try:
            writer.close()
        except BaseException as error:
            close_errors.append(error)
        finally:
            close_finished.set()

    monkeypatch.setattr(run_store, "_publish_anchor", pause_start_publication)
    create_thread = threading.Thread(target=create_run, name="paused-run-create", daemon=True)
    close_thread = threading.Thread(target=close_writer, name="run-store-close", daemon=True)
    create_thread.start()
    try:
        assert start_publication_reached.wait(timeout=_THREAD_TIMEOUT_SECONDS)
        assert not create_finished.is_set()
        close_thread.start()
        assert close_started.wait(timeout=_THREAD_TIMEOUT_SECONDS)
        assert not close_finished.wait(timeout=_BLOCKED_OPERATION_CHECK_SECONDS)

        with pytest.raises(ArtefactStoreBusyError, match="active writer"):
            LocalArtifactStore(root, writable=True)
        assert not close_finished.is_set()
    finally:
        release_publication.set()
        _join_threads(create_thread, close_thread)
        writer.close()

    assert create_errors == []
    assert close_errors == []
    assert len(create_results) == 1
    assert create_results[0].creation == creation

    with LocalArtifactStore(root, writable=True) as replacement:
        replacement.assert_writer()

    with LocalArtifactStore(root, writable=False) as reader:
        reloaded = LocalVerificationRunStore(reader).load(run_id)

    assert reloaded.creation == creation
    assert reloaded.finalization is None
    assert reloaded.current_run.status == "running"
