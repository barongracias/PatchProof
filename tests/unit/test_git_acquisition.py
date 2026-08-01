"""Unit tests for trusted-host Git repository acquisition."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Never

import pytest

from patchproof.sandbox.git import (
    AcquiredRepository,
    BoundedGitCommandRunner,
    GitAcquisitionError,
    GitAcquisitionPolicy,
    GitCommandResult,
    GitPolicyError,
    GitRepositoryAcquirer,
)
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessResult,
    CapturedStream,
    DirectorySizeLimit,
    ProcessTerminalReason,
)
from patchproof.sandbox.workspaces import TrustedBareRepositoryHandle
from patchproof.serialization import canonical_model_digest, sha256_digest
from patchproof.tasks import RepositorySpec

BASE_COMMIT = "a" * 40
IMAGE_DIGEST = f"sha256:{'b' * 64}"
REPOSITORY_URL = "https://github.com/example/project.git"
ACQUIRED_AT = datetime(2026, 7, 20, 14, tzinfo=UTC)
_TEST_GIT_EXECUTABLE: Path | None = None


@pytest.fixture(autouse=True)
def trusted_git_executable(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Keep fake-runner unit tests independent of the host Git installation."""

    global _TEST_GIT_EXECUTABLE
    executable = tmp_path_factory.mktemp("trusted-git-executables") / "trusted-git"
    executable.write_bytes(b"fixture Git executable")
    executable.chmod(0o700)
    _TEST_GIT_EXECUTABLE = executable
    try:
        yield
    finally:
        _TEST_GIT_EXECUTABLE = None


@dataclass(frozen=True, slots=True)
class RecordedCall:
    """One command observed by the fake runner."""

    argv: tuple[str, ...]
    cwd: Path
    environment: dict[str, str]
    timeout_ms: int
    output_limit_bytes: int
    directory_limit: DirectorySizeLimit | None


class FakeGitRunner:
    """Command-aware fake that creates only the requested bare destination."""

    def __init__(self, overrides: Mapping[str, GitCommandResult] | None = None) -> None:
        self.overrides = dict(overrides or {})
        self.calls: list[RecordedCall] = []

    def run(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        environment: Mapping[str, str],
        timeout_ms: int,
        output_limit_bytes: int,
        directory_limit: DirectorySizeLimit | None,
    ) -> GitCommandResult:
        self.calls.append(
            RecordedCall(
                argv=argv,
                cwd=cwd,
                environment=dict(environment),
                timeout_ms=timeout_ms,
                output_limit_bytes=output_limit_bytes,
                directory_limit=directory_limit,
            )
        )
        operation = _operation(argv)
        result = self.overrides.get(operation, _default_result(operation))
        if (
            operation == "clone"
            and result.returncode == 0
            and result.terminal_reason is ProcessTerminalReason.EXITED
        ):
            Path(argv[-1]).mkdir(mode=0o700, exist_ok=True)
        return result


def _operation(argv: tuple[str, ...]) -> str:
    if argv[-1] == "--version":
        return "git-version"
    if "rev-parse" in argv and "--is-shallow-repository" in argv:
        return "shallow-check"
    if "rev-parse" in argv and "--show-object-format=storage" in argv:
        return "object-format"
    for operation in (
        "clone",
        "remote",
        "rev-parse",
        "fsck",
        "count-objects",
        "for-each-ref",
        "ls-tree",
    ):
        if operation in argv:
            return operation
    raise AssertionError(f"unexpected Git command: {argv!r}")


def _default_result(operation: str) -> GitCommandResult:
    outputs = {
        "git-version": "git version 2.45.2\n",
        "clone": "",
        "remote": f"{REPOSITORY_URL}\n",
        "shallow-check": "false\n",
        "object-format": "sha1\n",
        "rev-parse": f"{BASE_COMMIT}\n",
        "fsck": "",
        "count-objects": (
            "count: 2\n"
            "size: 4\n"
            "in-pack: 8\n"
            "packs: 1\n"
            "size-pack: 16\n"
            "prune-packable: 0\n"
            "garbage: 0\n"
            "size-garbage: 0\n"
        ),
        "for-each-ref": "",
        "ls-tree": "100644\n100755\n120000\n",
    }
    return GitCommandResult(
        returncode=0,
        stdout=outputs[operation],
        monitored_directory_bytes=20 * 1024 if operation == "clone" else None,
    )


def repository_spec(**changes: object) -> RepositorySpec:
    values: dict[str, object] = {
        "schema_version": "1",
        "repository_url": REPOSITORY_URL,
        "base_commit": BASE_COMMIT,
        "vcs_type": "git",
        "checkout_subdirectory": ".",
        "python_version": "3.12",
        "environment_image": f"ghcr.io/patchproof/python:3.12@{IMAGE_DIGEST}",
    }
    values.update(changes)
    return RepositorySpec.model_validate(values)


def policy(
    *,
    max_object_count: int = 100,
    max_repository_bytes: int = 100 * 1024,
    max_repository_entries: int = 1_000_000,
    max_repository_depth: int = 256,
    git_executable: Path | None = None,
) -> GitAcquisitionPolicy:
    selected_executable = git_executable or _TEST_GIT_EXECUTABLE
    if selected_executable is None:
        raise AssertionError("trusted Git fixture was not initialized")
    return GitAcquisitionPolicy(
        trusted_hosts=frozenset({"github.com"}),
        max_object_count=max_object_count,
        max_repository_bytes=max_repository_bytes,
        git_executable=selected_executable,
        command_timeout_ms=1234,
        output_limit_bytes=5678,
        max_repository_entries=max_repository_entries,
        max_repository_depth=max_repository_depth,
        policy_version="fixture-policy-v1",
    )


def acquire(
    tmp_path: Path,
    *,
    repository: RepositorySpec | None = None,
    acquisition_policy: GitAcquisitionPolicy | None = None,
    overrides: Mapping[str, GitCommandResult] | None = None,
) -> tuple[FakeGitRunner, AcquiredRepository]:
    tmp_path.chmod(0o700)
    runner = FakeGitRunner(overrides)
    acquirer = GitRepositoryAcquirer(
        runner=runner,
        policy=acquisition_policy or policy(),
        clock=lambda: ACQUIRED_AT,
    )
    acquired = acquirer.acquire(repository or repository_spec(), destination=tmp_path / "repo.git")
    return runner, acquired


def repository_identity(handle: TrustedBareRepositoryHandle) -> tuple[str, str, Path]:
    """Exercise the structural handoff to workspace materialisation."""

    return handle.repository_url, handle.resolved_commit, handle.bare_path


def test_bounded_runner_adapter_preserves_limits_environment_and_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory_limit = DirectorySizeLimit(
        path=tmp_path / "repo.git",
        max_bytes=4096,
        allow_missing=True,
    )

    def fake_process(
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        limits: BoundedProcessLimits,
        stdin: bytes | None = None,
    ) -> BoundedProcessResult:
        assert tuple(argv) == ("/usr/bin/git", "--version")
        assert cwd == tmp_path
        assert dict(env) == {"LANG": "C"}
        assert limits.timeout_seconds == 1.5
        assert limits.stdout_max_bytes == 128
        assert limits.stderr_max_bytes == 128
        assert limits.directory == directory_limit
        assert stdin is None
        return BoundedProcessResult(
            argv=tuple(argv),
            cwd=cwd,
            process_started=True,
            terminal_reason=ProcessTerminalReason.EXITED,
            return_code=0,
            duration_ms=2,
            stdout=CapturedStream(data=b"git version 2.45.2\n", total_bytes=19, truncated=False),
            stderr=CapturedStream(data=b"", total_bytes=0, truncated=False),
            monitored_directory_bytes=42,
        )

    monkeypatch.setattr("patchproof.sandbox.git.run_trusted_process", fake_process)
    result = BoundedGitCommandRunner().run(
        ("/usr/bin/git", "--version"),
        cwd=tmp_path,
        environment={"LANG": "C"},
        timeout_ms=1500,
        output_limit_bytes=128,
        directory_limit=directory_limit,
    )

    assert result.returncode == 0
    assert result.stdout == "git version 2.45.2\n"
    assert result.monitored_directory_bytes == 42
    assert result.terminal_reason is ProcessTerminalReason.EXITED
    assert result.process_started
    assert result.duration_ms == 2
    assert result.stdout_captured_bytes == 19
    assert result.stdout_total_bytes == 19
    assert result.stdout_digest == sha256_digest(b"git version 2.45.2\n")
    assert result.stderr_digest == sha256_digest(b"")


def test_success_records_persistable_metadata_and_separate_local_handle(tmp_path: Path) -> None:
    runner, acquired = acquire(tmp_path)

    assert acquired.metadata.requested_url == REPOSITORY_URL
    assert acquired.metadata.resolved_commit == BASE_COMMIT
    assert acquired.metadata.object_count == 10
    assert acquired.metadata.repository_size_bytes == 20 * 1024
    assert acquired.metadata.object_database_size_bytes == 20 * 1024
    assert acquired.metadata.acquired_at == ACQUIRED_AT
    assert acquired.metadata.redirect_count == 0
    assert acquired.handle.object_store == (tmp_path / "repo.git").resolve()
    assert acquired.handle.bare_path == acquired.handle.object_store
    assert acquired.handle.repository_url == REPOSITORY_URL
    assert acquired.handle.resolved_commit == BASE_COMMIT
    assert repository_identity(acquired.handle) == (
        REPOSITORY_URL,
        BASE_COMMIT,
        acquired.handle.object_store,
    )

    persisted = acquired.metadata.model_dump(mode="json")
    assert "object_store" not in persisted
    assert str(tmp_path) not in str(persisted)
    assert len(runner.calls) == 10


def test_commands_and_environment_are_hardened_and_bounded(tmp_path: Path) -> None:
    runner, _ = acquire(tmp_path)

    clone = next(call for call in runner.calls if "clone" in call.argv)
    assert _TEST_GIT_EXECUTABLE is not None
    assert clone.argv[0] == str(_TEST_GIT_EXECUTABLE)
    assert "--bare" in clone.argv
    assert "--origin=origin" in clone.argv
    assert "--no-tags" in clone.argv
    assert "--reject-shallow" in clone.argv
    assert "--no-recurse-submodules" in clone.argv
    assert clone.argv[-3:] == ("--", REPOSITORY_URL, str(tmp_path / "repo.git"))

    configs = {clone.argv[index + 1] for index, value in enumerate(clone.argv) if value == "-c"}
    assert "-c" not in configs
    assert "credential.helper=" in configs
    assert "core.hooksPath=/dev/null" in configs
    assert "filter.lfs.process=" in configs
    assert "protocol.allow=never" in configs
    assert "protocol.https.allow=always" in configs
    assert "http.followRedirects=false" in configs
    assert "submodule.recurse=false" in configs
    assert "fetch.recurseSubmodules=false" in configs
    assert clone.directory_limit == DirectorySizeLimit(
        path=tmp_path / "repo.git",
        max_bytes=100 * 1024,
        allow_missing=False,
    )

    for call in runner.calls:
        assert call.timeout_ms == 1234
        assert call.output_limit_bytes == 5678
        assert call.environment["GIT_CONFIG_NOSYSTEM"] == "1"
        assert call.environment["GIT_TERMINAL_PROMPT"] == "0"
        assert call.environment["GIT_ALLOW_PROTOCOL"] == "https"
        assert call.environment["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert call.environment["GIT_SSH_COMMAND"] == "/usr/bin/false"
        assert "HTTP_PROXY" not in call.environment
        assert "HTTPS_PROXY" not in call.environment
        assert "SSH_AUTH_SOCK" not in call.environment

    operations = {_operation(call.argv) for call in runner.calls}
    assert operations == {
        "git-version",
        "clone",
        "remote",
        "shallow-check",
        "object-format",
        "rev-parse",
        "fsck",
        "count-objects",
        "for-each-ref",
        "ls-tree",
    }
    assert not any("checkout" in call.argv or "submodule" in call.argv for call in runner.calls)


@pytest.mark.parametrize(
    "repository_url",
    [
        "https://gitlab.com/example/project.git",
        "https://github.com:8443/example/project.git",
    ],
)
def test_policy_rejects_untrusted_host_and_non_default_port_before_running(
    tmp_path: Path, repository_url: str
) -> None:
    tmp_path.chmod(0o700)
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    with pytest.raises(GitPolicyError, match="input-policy"):
        acquirer.acquire(
            repository_spec(repository_url=repository_url), destination=tmp_path / "repo.git"
        )

    assert runner.calls == []


@pytest.mark.parametrize(
    ("repository_url", "message"),
    [
        ("https://user:secret@github.com/example/project.git", "credentials"),
        ("https://github.com/example/project name.git", "whitespace"),
        ("https://github.com/example/project\u00a0name.git", "whitespace"),
        ("https://github.com/example/project.git\x00suffix", "control characters"),
        ("https://github.com/example/project.git\x01suffix", "control characters"),
    ],
)
def test_policy_defensively_rejects_unsafe_constructed_model_url(
    tmp_path: Path,
    repository_url: str,
    message: str,
) -> None:
    tmp_path.chmod(0o700)
    unsafe = RepositorySpec.model_construct(
        **{
            **repository_spec().model_dump(),
            "repository_url": repository_url,
        }
    )
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    with pytest.raises(GitPolicyError, match=message):
        acquirer.acquire(unsafe, destination=tmp_path / "repo.git")

    assert runner.calls == []


def test_policy_version_rejects_control_characters() -> None:
    with pytest.raises(ValueError, match="control characters"):
        replace(policy(), policy_version="fixture-policy\nv1")


def test_acquirer_rejects_symlinked_or_writable_git_executable(tmp_path: Path) -> None:
    executable = tmp_path / "git"
    executable.write_bytes(b"fixture")
    executable.chmod(0o700)
    linked = tmp_path / "linked-git"
    linked.symlink_to(executable)

    with pytest.raises(GitPolicyError, match="executable-policy"):
        GitRepositoryAcquirer(
            runner=FakeGitRunner(),
            policy=policy(git_executable=linked),
            clock=lambda: ACQUIRED_AT,
        )

    executable.chmod(0o722)
    with pytest.raises(GitPolicyError, match="executable-policy"):
        GitRepositoryAcquirer(
            runner=FakeGitRunner(),
            policy=policy(git_executable=executable),
            clock=lambda: ACQUIRED_AT,
        )


def test_acquirer_persists_content_identity_and_rejects_replacement(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    executable = tmp_path / "git"
    executable.write_bytes(b"first trusted Git binary")
    executable.chmod(0o700)
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(
        runner=runner,
        policy=policy(git_executable=executable),
        clock=lambda: ACQUIRED_AT,
    )

    executable.write_bytes(b"changed trusted Git binary")
    outcome = acquirer.acquire_with_evidence(
        repository_spec(),
        destination=tmp_path / "repo.git",
    )

    assert outcome.acquired_repository is None
    assert outcome.attempt.terminal_stage == "git-version"
    assert outcome.attempt.policy.git_executable_content_digest == sha256_digest(
        b"first trusted Git binary"
    )
    assert runner.calls == []


def test_executable_change_during_command_is_a_validation_failure_with_command_evidence(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "git"
    executable.write_bytes(b"first trusted Git binary")
    executable.chmod(0o700)

    class MutatingRunner(FakeGitRunner):
        def run(
            self,
            argv: tuple[str, ...],
            *,
            cwd: Path,
            environment: Mapping[str, str],
            timeout_ms: int,
            output_limit_bytes: int,
            directory_limit: DirectorySizeLimit | None,
        ) -> GitCommandResult:
            result = super().run(
                argv,
                cwd=cwd,
                environment=environment,
                timeout_ms=timeout_ms,
                output_limit_bytes=output_limit_bytes,
                directory_limit=directory_limit,
            )
            executable.write_bytes(b"changed trusted Git binary")
            return result

    acquirer = GitRepositoryAcquirer(
        runner=MutatingRunner(),
        policy=policy(git_executable=executable),
        clock=lambda: ACQUIRED_AT,
    )

    outcome = acquirer.acquire_with_evidence(
        repository_spec(),
        destination=tmp_path / "repo.git",
    )

    assert outcome.acquired_repository is None
    assert outcome.attempt.failure_kind == "validation_failed"
    assert outcome.attempt.process_terminal_reason is None
    assert len(outcome.attempt.commands) == 1
    assert outcome.attempt.commands[0].stage == "git-version"
    assert outcome.attempt.commands[0].process_terminal_reason is ProcessTerminalReason.EXITED


def test_executable_change_is_detected_when_the_runner_raises(tmp_path: Path) -> None:
    executable = tmp_path / "git"
    executable.write_bytes(b"first trusted Git binary")
    executable.chmod(0o700)

    class MutatingFailingRunner(FakeGitRunner):
        def run(
            self,
            argv: tuple[str, ...],
            *,
            cwd: Path,
            environment: Mapping[str, str],
            timeout_ms: int,
            output_limit_bytes: int,
            directory_limit: DirectorySizeLimit | None,
        ) -> GitCommandResult:
            super().run(
                argv,
                cwd=cwd,
                environment=environment,
                timeout_ms=timeout_ms,
                output_limit_bytes=output_limit_bytes,
                directory_limit=directory_limit,
            )
            executable.write_bytes(b"changed trusted Git binary")
            raise RuntimeError("simulated runner failure")

    acquirer = GitRepositoryAcquirer(
        runner=MutatingFailingRunner(),
        policy=policy(git_executable=executable),
        clock=lambda: ACQUIRED_AT,
    )

    outcome = acquirer.acquire_with_evidence(
        repository_spec(),
        destination=tmp_path / "repo.git",
    )

    assert outcome.acquired_repository is None
    assert outcome.attempt.failure_kind == "validation_failed"
    assert outcome.attempt.terminal_stage == "git-version"
    assert outcome.attempt.process_terminal_reason is None
    assert len(outcome.attempt.commands) == 1
    assert not outcome.attempt.commands[0].process_started


def test_existing_destination_is_preserved_and_rejected_before_running(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    destination = tmp_path / "repo.git"
    destination.mkdir()
    marker = destination / "owned-by-caller"
    marker.write_text("preserve")
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=destination)

    assert isinstance(outcome.error, GitPolicyError)
    assert outcome.attempt.terminal_stage == "destination-policy"
    assert outcome.attempt.cleanup_disposition == "not_created"
    assert marker.read_text() == "preserve"
    assert runner.calls == []


def test_symlinked_destination_parent_is_rejected_without_touching_target(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir(mode=0o700)
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    outcome = acquirer.acquire_with_evidence(
        repository_spec(), destination=linked_parent / "repo.git"
    )

    assert isinstance(outcome.error, GitPolicyError)
    assert outcome.attempt.terminal_stage == "destination-policy"
    assert outcome.attempt.cleanup_disposition == "not_created"
    assert list(real_parent.iterdir()) == []
    assert runner.calls == []


def test_non_owner_only_destination_parent_is_rejected_before_running(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    unsafe_parent = tmp_path / "unsafe-parent"
    unsafe_parent.mkdir(mode=0o755)
    unsafe_parent.chmod(0o755)
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    outcome = acquirer.acquire_with_evidence(
        repository_spec(), destination=unsafe_parent / "repo.git"
    )

    assert isinstance(outcome.error, GitPolicyError)
    assert outcome.attempt.terminal_stage == "destination-policy"
    assert outcome.attempt.cleanup_disposition == "not_created"
    assert list(unsafe_parent.iterdir()) == []
    assert runner.calls == []


def test_failure_after_destination_creation_records_inode_bound_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    destination = tmp_path / "repo.git"
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    def fail_permission_restriction(file_descriptor: int, mode: int) -> Never:
        del file_descriptor, mode
        raise OSError("simulated fchmod failure at /private/host/path")

    monkeypatch.setattr("patchproof.sandbox.git.os.fchmod", fail_permission_restriction)

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=destination)

    assert isinstance(outcome.error, GitPolicyError)
    assert outcome.attempt.terminal_stage == "destination-policy"
    assert outcome.attempt.cleanup_disposition == "removed"
    assert outcome.attempt.cleanup_failure_kind is None
    assert not destination.exists()
    assert runner.calls == []
    persisted = str(outcome.attempt.model_dump(mode="json"))
    assert str(tmp_path) not in persisted
    assert "/private/host/path" not in persisted


def test_resolved_remote_must_exactly_match_the_requested_origin(tmp_path: Path) -> None:
    overrides = {
        "remote": GitCommandResult(
            returncode=0,
            stdout="https://evil.example/example/project.git\n",
        )
    }

    with pytest.raises(GitAcquisitionError, match="resolved remote differs"):
        acquire(tmp_path, overrides=overrides)


def test_resolved_commit_must_exactly_match_requested_full_commit(tmp_path: Path) -> None:
    overrides = {"rev-parse": GitCommandResult(returncode=0, stdout=f"{'c' * 40}\n")}

    with pytest.raises(GitAcquisitionError, match="does not exactly match"):
        acquire(tmp_path, overrides=overrides)


@pytest.mark.parametrize(
    ("limit_changes", "message"),
    [
        ({"max_object_count": 9}, "object count"),
        ({"max_repository_bytes": 20 * 1024 - 1}, "repository bytes"),
    ],
)
def test_repository_limits_are_enforced(
    tmp_path: Path, limit_changes: dict[str, object], message: str
) -> None:
    max_object_count = limit_changes.get("max_object_count", 100)
    max_repository_bytes = limit_changes.get("max_repository_bytes", 100 * 1024)
    assert isinstance(max_object_count, int)
    assert isinstance(max_repository_bytes, int)
    with pytest.raises(GitAcquisitionError, match=message):
        acquire(
            tmp_path,
            acquisition_policy=policy(
                max_object_count=max_object_count,
                max_repository_bytes=max_repository_bytes,
            ),
        )


@pytest.mark.parametrize(
    "accounting",
    [
        "count: 2\nsize: 4\nin-pack: 8\n",
        "count: two\nsize: 4\nin-pack: 8\nsize-pack: 16\n",
        "count: 2\nsize: 4\nin-pack: 8\nsize-pack: 16\nalternate: /secret\n",
        "count: 2\nsize: 4\nin-pack: 8\nsize-pack: 16\ngarbage: 1\n",
    ],
)
def test_malformed_or_unsafe_object_accounting_is_rejected(tmp_path: Path, accounting: str) -> None:
    overrides = {"count-objects": GitCommandResult(returncode=0, stdout=accounting)}

    with pytest.raises(GitAcquisitionError, match="object-accounting"):
        acquire(tmp_path, overrides=overrides)


def test_gitlinks_are_rejected_without_checking_out_repository_content(tmp_path: Path) -> None:
    overrides = {"ls-tree": GitCommandResult(returncode=0, stdout="100644\n160000\n")}

    with pytest.raises(GitAcquisitionError, match="forbidden gitlink"):
        acquire(tmp_path, overrides=overrides)


def test_tag_references_are_rejected(tmp_path: Path) -> None:
    overrides = {"for-each-ref": GitCommandResult(returncode=0, stdout="refs/tags/unexpected\n")}

    with pytest.raises(GitAcquisitionError, match="tag references"):
        acquire(tmp_path, overrides=overrides)


def test_active_clone_directory_limit_stops_before_repository_inspection(tmp_path: Path) -> None:
    result = GitCommandResult(
        returncode=-9,
        terminal_reason=ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED,
        monitored_directory_bytes=100 * 1024 + 1,
    )
    tmp_path.chmod(0o700)
    runner = FakeGitRunner({"clone": result})
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    with pytest.raises(GitAcquisitionError, match="directory_limit_exceeded") as captured:
        acquirer.acquire(repository_spec(), destination=tmp_path / "repo.git")

    assert captured.value.stage == "clone"
    assert [_operation(call.argv) for call in runner.calls] == ["git-version", "clone"]


def test_process_monitor_failure_is_a_command_failure_with_persisted_typed_evidence(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    runner = FakeGitRunner(
        {
            "clone": GitCommandResult(
                returncode=-9,
                terminal_reason=ProcessTerminalReason.PROCESS_MONITOR_ERROR,
            )
        }
    )
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=tmp_path / "repo.git")

    assert isinstance(outcome.error, GitAcquisitionError)
    assert outcome.attempt.failure_kind == "command_failed"
    assert outcome.attempt.process_terminal_reason is ProcessTerminalReason.PROCESS_MONITOR_ERROR
    assert outcome.attempt.commands[-1].process_terminal_reason is (
        ProcessTerminalReason.PROCESS_MONITOR_ERROR
    )
    assert outcome.attempt.cleanup_disposition == "removed"


def test_shallow_repository_postcondition_is_enforced(tmp_path: Path) -> None:
    overrides = {"shallow-check": GitCommandResult(returncode=0, stdout="true\n")}

    with pytest.raises(GitAcquisitionError, match="shallow repositories are forbidden"):
        acquire(tmp_path, overrides=overrides)


@pytest.mark.parametrize(
    "result",
    [
        GitCommandResult(returncode=1, stderr="secret server text"),
        GitCommandResult(returncode=-1, terminal_reason=ProcessTerminalReason.TIMED_OUT),
        GitCommandResult(returncode=0, stdout_truncated=True),
    ],
)
def test_failed_bounded_commands_stop_acquisition_without_repeating_raw_output(
    tmp_path: Path, result: GitCommandResult
) -> None:
    with pytest.raises(GitAcquisitionError) as captured:
        acquire(tmp_path, overrides={"clone": result})

    assert captured.value.stage == "clone"
    assert "secret server text" not in str(captured.value)


def test_connectivity_failure_is_distinct_and_terminal(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    runner = FakeGitRunner({"fsck": GitCommandResult(returncode=2)})
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)
    with pytest.raises(GitAcquisitionError) as captured:
        acquirer.acquire(repository_spec(), destination=tmp_path / "repo.git")

    assert captured.value.stage == "connectivity"
    assert not any(_operation(call.argv) == "count-objects" for call in runner.calls)


def test_successful_attempt_records_host_path_free_policy_and_command_evidence(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    timestamps = iter(
        (
            datetime(2026, 7, 20, 14, 0, 0, tzinfo=UTC),
            datetime(2026, 7, 20, 14, 0, 1, tzinfo=UTC),
            datetime(2026, 7, 20, 14, 0, 2, tzinfo=UTC),
        )
    )
    monotonic_values = iter((1_000_000_000, 1_123_000_000))
    acquirer = GitRepositoryAcquirer(
        runner=FakeGitRunner(),
        policy=policy(),
        clock=lambda: next(timestamps),
        monotonic_ns=lambda: next(monotonic_values),
    )

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=tmp_path / "repo.git")

    assert outcome.error is None
    assert outcome.acquired_repository is not None
    assert outcome.attempt.terminal_state == "succeeded"
    assert outcome.attempt.terminal_stage == "complete"
    assert outcome.attempt.duration_ms == 123
    assert outcome.attempt.git_version == "git version 2.45.2"
    assert outcome.attempt.cleanup_disposition == "retained"
    assert outcome.attempt.policy.max_object_count == 100
    assert outcome.attempt.policy.max_repository_bytes == 100 * 1024
    assert outcome.attempt.policy.max_repository_entries == 1_000_000
    assert outcome.attempt.policy.max_repository_depth == 256
    assert outcome.attempt.policy.command_timeout_ms == 1234
    assert outcome.attempt.policy.output_limit_bytes == 5678
    assert outcome.attempt.policy_hash == canonical_model_digest(outcome.attempt.policy)
    assert outcome.attempt.success_metadata_hash == canonical_model_digest(
        outcome.acquired_repository.metadata
    )
    assert len(outcome.attempt.commands) == 10
    assert outcome.attempt.commands[0].stage == "git-version"
    assert outcome.attempt.commands[0].stdout.total_byte_count == 19
    assert outcome.attempt.commands[0].stdout.captured_digest == sha256_digest(
        b"git version 2.45.2\n"
    )

    persisted = outcome.attempt.model_dump(mode="json")
    assert str(tmp_path) not in str(persisted)
    assert "/usr/bin/git" not in str(persisted)
    assert REPOSITORY_URL not in str(persisted)

    invalid_stage = outcome.attempt.model_copy(update={"terminal_stage": "completed"})
    with pytest.raises(ValueError, match="terminal stage 'complete'"):
        type(outcome.attempt).model_validate(
            invalid_stage.model_dump(mode="python", warnings=False)
        )


def test_failed_post_clone_attempt_removes_destination_and_retains_only_output_digest(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    remote_output = "https://user:secret@evil.example/project.git\n"
    runner = FakeGitRunner(
        {"remote": GitCommandResult(returncode=0, stdout=remote_output, duration_ms=7)}
    )
    monotonic_values = iter((2_000_000_000, 2_005_000_000))
    acquirer = GitRepositoryAcquirer(
        runner=runner,
        policy=policy(),
        clock=lambda: ACQUIRED_AT,
        monotonic_ns=lambda: next(monotonic_values),
    )
    destination = tmp_path / "repo.git"

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=destination)

    assert outcome.acquired_repository is None
    assert isinstance(outcome.error, GitAcquisitionError)
    assert outcome.attempt.terminal_state == "failed"
    assert outcome.attempt.terminal_stage == "remote-url"
    assert outcome.attempt.failure_kind == "validation_failed"
    assert outcome.attempt.duration_ms == 5
    assert outcome.attempt.cleanup_disposition == "removed"
    assert not destination.exists()
    remote_evidence = outcome.attempt.commands[-1]
    assert remote_evidence.stage == "remote-url"
    assert remote_evidence.duration_ms == 7
    assert remote_evidence.stdout.total_byte_count == len(remote_output.encode())
    assert remote_evidence.stdout.captured_digest == sha256_digest(remote_output.encode())
    persisted = str(outcome.attempt.model_dump(mode="json"))
    assert "secret" not in persisted
    assert "evil.example" not in persisted
    assert str(tmp_path) not in persisted


def test_policy_rejection_returns_evidence_without_persisting_credentials(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    unsafe = RepositorySpec.model_construct(
        **{
            **repository_spec().model_dump(),
            "repository_url": "https://user:top-secret@github.com/example/project.git",
        }
    )
    runner = FakeGitRunner()
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    outcome = acquirer.acquire_with_evidence(unsafe, destination=tmp_path / "repo.git")

    assert isinstance(outcome.error, GitPolicyError)
    assert outcome.attempt.failure_kind == "policy_rejected"
    assert outcome.attempt.terminal_stage == "input-policy"
    assert outcome.attempt.cleanup_disposition == "not_created"
    assert outcome.attempt.commands == ()
    assert runner.calls == []
    assert "top-secret" not in str(outcome.attempt.model_dump(mode="json"))


def test_cleanup_failure_quarantines_partial_destination_and_is_explicit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    runner = FakeGitRunner(
        {
            "remote": GitCommandResult(
                returncode=0,
                stdout="https://evil.example/project.git\n",
            )
        }
    )
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    def fail_removal(
        parent_fd: int,
        name: str,
        *,
        expected_identity: tuple[int, int],
        max_entries: int,
        max_depth: int,
    ) -> None:
        del parent_fd, name, expected_identity, max_entries, max_depth
        raise OSError("simulated removal failure at /private/host/path")

    monkeypatch.setattr("patchproof.sandbox.git._remove_entry_no_follow", fail_removal)
    destination = tmp_path / "repo.git"
    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=destination)

    assert outcome.attempt.cleanup_disposition == "quarantined"
    assert outcome.attempt.cleanup_failure_kind == "removal_failed"
    assert not destination.exists()
    quarantine_entries = list(tmp_path.iterdir())
    assert len(quarantine_entries) == 1
    assert quarantine_entries[0].name.startswith(".patchproof-quarantine-")
    persisted = str(outcome.attempt.model_dump(mode="json"))
    assert str(tmp_path) not in persisted
    assert "private/host/path" not in persisted


def test_truncated_command_stream_records_total_size_and_digest_before_cleanup(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    captured = "abcd"
    runner = FakeGitRunner(
        {
            "clone": GitCommandResult(
                returncode=0,
                stdout=captured,
                stdout_captured_bytes=4,
                stdout_total_bytes=12,
                stdout_truncated=True,
                stdout_digest=sha256_digest(captured.encode()),
            )
        }
    )
    acquirer = GitRepositoryAcquirer(runner=runner, policy=policy(), clock=lambda: ACQUIRED_AT)

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=tmp_path / "repo.git")

    assert outcome.attempt.failure_kind == "command_failed"
    assert outcome.attempt.process_terminal_reason is ProcessTerminalReason.EXITED
    assert outcome.attempt.cleanup_disposition == "removed"
    stream = outcome.attempt.commands[-1].stdout
    assert stream.captured_byte_count == 4
    assert stream.total_byte_count == 12
    assert stream.truncated
    assert stream.captured_digest == sha256_digest(captured.encode())


def test_destination_replacement_is_retained_and_reported_as_identity_mismatch(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    destination = tmp_path / "repo.git"
    displaced = tmp_path / "displaced-owned-repository"

    class ReplacingRunner(FakeGitRunner):
        def run(
            self,
            argv: tuple[str, ...],
            *,
            cwd: Path,
            environment: Mapping[str, str],
            timeout_ms: int,
            output_limit_bytes: int,
            directory_limit: DirectorySizeLimit | None,
        ) -> GitCommandResult:
            result = super().run(
                argv,
                cwd=cwd,
                environment=environment,
                timeout_ms=timeout_ms,
                output_limit_bytes=output_limit_bytes,
                directory_limit=directory_limit,
            )
            if _operation(argv) == "clone":
                assert destination.is_dir()
                destination.rename(displaced)
                destination.mkdir(mode=0o700)
                (destination / "replacement-marker").write_text("must survive")
            return result

    acquirer = GitRepositoryAcquirer(
        runner=ReplacingRunner(),
        policy=policy(),
        clock=lambda: ACQUIRED_AT,
    )

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=destination)

    assert isinstance(outcome.error, GitAcquisitionError)
    assert outcome.attempt.terminal_stage == "clone"
    assert outcome.attempt.cleanup_disposition == "identity_mismatch"
    assert outcome.attempt.cleanup_failure_kind == "identity_mismatch"
    assert (destination / "replacement-marker").read_text() == "must survive"
    persisted = str(outcome.attempt.model_dump(mode="json"))
    assert str(tmp_path) not in persisted
    assert "replacement-marker" not in persisted


@pytest.mark.parametrize(
    ("max_entries", "max_depth", "make_tree"),
    [
        (2, 16, "wide"),
        (16, 2, "deep"),
    ],
)
def test_cleanup_traversal_limits_quarantine_partial_repository(
    tmp_path: Path,
    max_entries: int,
    max_depth: int,
    make_tree: str,
) -> None:
    tmp_path.chmod(0o700)
    destination = tmp_path / "repo.git"

    class PopulatingRunner(FakeGitRunner):
        def run(
            self,
            argv: tuple[str, ...],
            *,
            cwd: Path,
            environment: Mapping[str, str],
            timeout_ms: int,
            output_limit_bytes: int,
            directory_limit: DirectorySizeLimit | None,
        ) -> GitCommandResult:
            result = super().run(
                argv,
                cwd=cwd,
                environment=environment,
                timeout_ms=timeout_ms,
                output_limit_bytes=output_limit_bytes,
                directory_limit=directory_limit,
            )
            if _operation(argv) == "remote":
                if make_tree == "wide":
                    for name in ("one", "two", "three"):
                        (destination / name).touch()
                else:
                    nested = destination
                    for name in ("one", "two", "three"):
                        nested = nested / name
                        nested.mkdir()
            return result

    runner = PopulatingRunner(
        {"remote": GitCommandResult(returncode=0, stdout="https://evil.example/repo.git\n")}
    )
    acquirer = GitRepositoryAcquirer(
        runner=runner,
        policy=policy(
            max_repository_entries=max_entries,
            max_repository_depth=max_depth,
        ),
        clock=lambda: ACQUIRED_AT,
    )

    outcome = acquirer.acquire_with_evidence(repository_spec(), destination=destination)

    assert outcome.attempt.cleanup_disposition == "quarantined"
    assert outcome.attempt.cleanup_failure_kind == "removal_failed"
    assert not destination.exists()
    quarantine_entries = list(tmp_path.glob(".patchproof-quarantine-*"))
    assert len(quarantine_entries) == 1
