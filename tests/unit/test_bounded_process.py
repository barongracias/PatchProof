"""Tests for bounded trusted control-plane subprocess execution."""

from __future__ import annotations

import os
import sys
import time
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Never, cast

import pytest

from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessRequestError,
    DirectorySizeLimit,
    ProcessTerminalReason,
    run_trusted_process,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process-group contract")


def _limits(
    *,
    timeout_seconds: float = 2.0,
    stdout_max_bytes: int = 4_096,
    stderr_max_bytes: int = 4_096,
    stdin_max_bytes: int = 4_096,
    directory: DirectorySizeLimit | None = None,
) -> BoundedProcessLimits:
    return BoundedProcessLimits(
        timeout_seconds=timeout_seconds,
        stdout_max_bytes=stdout_max_bytes,
        stderr_max_bytes=stderr_max_bytes,
        stdin_max_bytes=stdin_max_bytes,
        directory=directory,
        poll_interval_seconds=0.005,
        termination_grace_seconds=0.02,
    )


def test_process_uses_explicit_cwd_exact_env_and_no_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATCHPROOF_MUST_NOT_LEAK", "inherited")
    literal_argument = "; touch should-not-exist"
    program = (
        "import os, sys; "
        "sys.stdout.write(os.getcwd() + '|' + os.environ.get('VISIBLE', 'missing') + '|' + "
        "os.environ.get('PATCHPROOF_MUST_NOT_LEAK', 'absent') + '|' + sys.argv[1]); "
        "sys.stderr.write('separate')"
    )

    result = run_trusted_process(
        (sys.executable, "-c", program, literal_argument),
        cwd=tmp_path,
        env={"VISIBLE": "present"},
        limits=_limits(),
    )

    assert result.terminal_reason is ProcessTerminalReason.EXITED
    assert result.return_code == 0
    assert result.stdout.data.decode() == f"{tmp_path}|present|absent|{literal_argument}"
    assert result.stderr.data == b"separate"
    assert not (tmp_path / "should-not-exist").exists()
    assert result.stdout.total_bytes == len(result.stdout.data)
    assert result.stderr.total_bytes == len(result.stderr.data)
    assert not result.stdout.truncated
    assert not result.stderr.truncated


def test_nonzero_exit_is_a_normal_terminal_state(tmp_path: Path) -> None:
    result = run_trusted_process(
        (sys.executable, "-c", "raise SystemExit(7)"),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )

    assert result.process_started
    assert result.terminal_reason is ProcessTerminalReason.EXITED
    assert result.return_code == 7


def test_optional_stdin_uses_exact_file_backed_bytes_or_devnull(tmp_path: Path) -> None:
    payload = b"diff --git a/file b/file\n\x00binary-tail"
    with_stdin = run_trusted_process(
        (sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"),
        cwd=tmp_path,
        env={},
        limits=_limits(),
        stdin=payload,
    )
    without_stdin = run_trusted_process(
        (sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )

    assert with_stdin.terminal_reason is ProcessTerminalReason.EXITED
    assert with_stdin.stdout.data == payload
    assert without_stdin.terminal_reason is ProcessTerminalReason.EXITED
    assert without_stdin.stdout.data == b""


def test_oversized_stdin_is_rejected_before_temporary_storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_temporary_file(*args: object, **kwargs: object) -> Never:
        raise AssertionError("temporary storage opened before stdin size validation")

    monkeypatch.setattr(
        "patchproof.sandbox.process.tempfile.TemporaryFile",
        unexpected_temporary_file,
    )

    with pytest.raises(BoundedProcessRequestError, match="stdin exceeds"):
        run_trusted_process(
            (sys.executable, "-c", "pass"),
            cwd=tmp_path,
            env={},
            limits=_limits(stdin_max_bytes=3),
            stdin=b"four",
        )


def test_start_failure_is_returned_consistently(tmp_path: Path) -> None:
    result = run_trusted_process(
        ("/patchproof-command-that-does-not-exist",),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )

    assert not result.process_started
    assert result.terminal_reason is ProcessTerminalReason.START_FAILED
    assert result.return_code is None
    assert result.detail is not None
    assert result.stdout.data == b""
    assert result.stderr.data == b""


def test_stdout_and_stderr_have_independent_caps(tmp_path: Path) -> None:
    program = "import os, time; os.write(1, b'a' * 2000); os.write(2, b'b' * 3000); time.sleep(5)"
    result = run_trusted_process(
        (sys.executable, "-c", program),
        cwd=tmp_path,
        env={},
        limits=_limits(stdout_max_bytes=100, stderr_max_bytes=250),
    )

    assert result.terminal_reason is ProcessTerminalReason.STDOUT_LIMIT_EXCEEDED
    assert result.stdout.data == b"a" * 100
    assert result.stderr.data == b"b" * 250
    assert result.stdout.total_bytes == 2_000
    assert result.stderr.total_bytes == 3_000
    assert result.stdout.truncated
    assert result.stderr.truncated


def test_stderr_overflow_has_its_own_terminal_reason(tmp_path: Path) -> None:
    result = run_trusted_process(
        (sys.executable, "-c", "import os; os.write(2, b'x' * 1000)"),
        cwd=tmp_path,
        env={},
        limits=_limits(stdout_max_bytes=100, stderr_max_bytes=10),
    )

    assert result.terminal_reason is ProcessTerminalReason.STDERR_LIMIT_EXCEEDED
    assert result.stderr.data == b"x" * 10
    assert result.stderr.truncated
    assert not result.stdout.truncated


def test_timeout_terminates_the_entire_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "orphan-survived"
    child_program = (
        "import time; from pathlib import Path; "
        f"time.sleep(0.20); Path({str(marker)!r}).write_text('survived')"
    )
    parent_program = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child_program!r}]); "
        "time.sleep(5)"
    )

    result = run_trusted_process(
        (sys.executable, "-c", parent_program),
        cwd=tmp_path,
        env={},
        limits=_limits(timeout_seconds=0.05),
    )
    time.sleep(0.25)

    assert result.terminal_reason is ProcessTerminalReason.TIMED_OUT
    assert result.process_started
    assert not marker.exists()


def test_normal_leader_exit_terminates_remaining_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "orphan-survived-normal-exit"
    parent_program = "\n".join(
        (
            "import os",
            "import time",
            "from pathlib import Path",
            "if os.fork() == 0:",
            "    time.sleep(0.20)",
            f"    Path({str(marker)!r}).write_text('survived')",
            "    os._exit(0)",
            "os._exit(0)",
        )
    )

    result = run_trusted_process(
        (sys.executable, "-c", parent_program),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )
    time.sleep(0.25)

    assert result.terminal_reason is ProcessTerminalReason.EXITED
    assert result.return_code == 0
    assert result.process_started
    assert not marker.exists()


def test_directory_monitor_stops_a_growing_workspace(tmp_path: Path) -> None:
    program = (
        "import time; from pathlib import Path; "
        "Path('large.bin').write_bytes(b'x' * 4096); time.sleep(5)"
    )
    result = run_trusted_process(
        (sys.executable, "-c", program),
        cwd=tmp_path,
        env={},
        limits=_limits(directory=DirectorySizeLimit(path=tmp_path, max_bytes=128)),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
    assert result.monitored_directory_bytes is not None
    assert result.monitored_directory_bytes > 128


def test_directory_monitor_can_start_before_clone_destination_exists(tmp_path: Path) -> None:
    destination = tmp_path / "clone"
    program = (
        "import time; from pathlib import Path; "
        "destination = Path('clone'); destination.mkdir(); "
        "(destination / 'pack').write_bytes(b'x' * 4096); time.sleep(5)"
    )
    result = run_trusted_process(
        (sys.executable, "-c", program),
        cwd=tmp_path,
        env={},
        limits=_limits(
            directory=DirectorySizeLimit(
                path=destination,
                max_bytes=128,
                allow_missing=True,
            )
        ),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
    assert result.process_started
    assert result.monitored_directory_bytes is not None
    assert result.monitored_directory_bytes > 128


def test_missing_directory_fails_closed_by_default(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(directory=DirectorySizeLimit(path=missing, max_bytes=128)),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_MONITOR_ERROR
    assert not result.process_started


def test_allowed_missing_directory_rejects_a_created_symlink(tmp_path: Path) -> None:
    destination = tmp_path / "clone"
    outside = tmp_path / "outside"
    outside.mkdir()
    program = (
        "import os, time; "
        f"os.symlink({str(outside)!r}, 'clone', target_is_directory=True); time.sleep(5)"
    )
    result = run_trusted_process(
        (sys.executable, "-c", program),
        cwd=tmp_path,
        env={},
        limits=_limits(
            directory=DirectorySizeLimit(
                path=destination,
                max_bytes=128,
                allow_missing=True,
            )
        ),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_MONITOR_ERROR
    assert result.process_started


def test_directory_monitor_does_not_follow_symlinks(tmp_path: Path) -> None:
    monitored = tmp_path / "monitored"
    monitored.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "large.bin").write_bytes(b"x" * 4096)
    (monitored / "outside-link").symlink_to(outside, target_is_directory=True)

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=monitored,
        env={},
        limits=_limits(directory=DirectorySizeLimit(path=monitored, max_bytes=512)),
    )

    assert result.terminal_reason is ProcessTerminalReason.EXITED
    assert result.monitored_directory_bytes is not None
    assert result.monitored_directory_bytes < 512


def test_symlinked_monitor_root_fails_closed_before_start(tmp_path: Path) -> None:
    real_directory = tmp_path / "real"
    real_directory.mkdir()
    linked_directory = tmp_path / "linked"
    linked_directory.symlink_to(real_directory, target_is_directory=True)

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=real_directory,
        env={},
        limits=_limits(directory=DirectorySizeLimit(path=linked_directory, max_bytes=512)),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_MONITOR_ERROR
    assert not result.process_started
    assert result.return_code is None


def test_symlinked_monitor_ancestor_fails_closed_before_start(tmp_path: Path) -> None:
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    monitored = real_parent / "monitored"
    monitored.mkdir()
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(real_parent, target_is_directory=True)

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(
            directory=DirectorySizeLimit(path=linked_parent / "monitored", max_bytes=512)
        ),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_MONITOR_ERROR
    assert not result.process_started


@pytest.mark.parametrize(("max_entries", "max_depth"), [(2, 16), (16, 2)])
def test_directory_traversal_limits_fail_before_process_start(
    tmp_path: Path,
    max_entries: int,
    max_depth: int,
) -> None:
    monitored = tmp_path / "monitored"
    monitored.mkdir()
    for name in ("one", "two", "three"):
        (monitored / name).touch()
    nested = monitored
    for name in ("a", "b", "c"):
        nested = nested / name
        nested.mkdir()

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(
            directory=DirectorySizeLimit(
                path=monitored,
                max_bytes=4096,
                max_entries=max_entries,
                max_depth=max_depth,
            )
        ),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
    assert not result.process_started
    assert result.detail is not None


def test_final_directory_sample_classifies_an_exit_time_overshoot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitored = tmp_path / "monitored"
    monitored.mkdir()
    sample_count = 0
    post_exit_kills: list[tuple[int, bool]] = []

    class ExitedProcess:
        pid = 12345

        def poll(self) -> int:
            return 0

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    def fake_popen(*args: object, **kwargs: object) -> ExitedProcess:
        del args, kwargs
        return ExitedProcess()

    def fake_measure(
        limit: DirectorySizeLimit,
        *,
        expected_identity: tuple[int, int] | None,
        stop_after: int | None,
    ) -> tuple[int, tuple[int, int]]:
        nonlocal sample_count
        del limit, stop_after
        sample_count += 1
        identity = expected_identity or (1, 2)
        return (129 if sample_count == 3 else 0), identity

    def fake_post_exit_kill(
        process: object,
        *,
        leader_identity_retained: bool,
    ) -> None:
        assert isinstance(process, ExitedProcess)
        post_exit_kills.append((process.pid, leader_identity_retained))

    monkeypatch.setattr("patchproof.sandbox.process.subprocess.Popen", fake_popen)
    monkeypatch.setattr("patchproof.sandbox.process._measure_directory", fake_measure)
    monkeypatch.setattr(
        "patchproof.sandbox.process._kill_remaining_process_group_after_leader_exit",
        fake_post_exit_kill,
    )

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(directory=DirectorySizeLimit(path=monitored, max_bytes=128)),
    )

    assert sample_count == 3
    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
    assert result.return_code == 0
    assert result.monitored_directory_bytes == 129
    assert post_exit_kills == [(ExitedProcess.pid, False)]


def test_waitid_observation_retains_leader_identity_until_post_exit_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    post_exit_kills: list[tuple[int, bool]] = []

    class ExitedProcess:
        pid = 23450

        def poll(self) -> Never:
            raise AssertionError("waitid observation unexpectedly reaped the leader")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 9

    def fake_popen(*args: object, **kwargs: object) -> ExitedProcess:
        del args, kwargs
        return ExitedProcess()

    def fake_waitid(id_type: int, process_id: int, options: int) -> object:
        assert id_type == os.P_PID
        assert process_id == ExitedProcess.pid
        assert options == os.WEXITED | os.WNOHANG | os.WNOWAIT
        return object()

    def fake_post_exit_kill(
        process: object,
        *,
        leader_identity_retained: bool,
    ) -> None:
        assert isinstance(process, ExitedProcess)
        post_exit_kills.append((process.pid, leader_identity_retained))

    monkeypatch.setattr("patchproof.sandbox.process.subprocess.Popen", fake_popen)
    monkeypatch.setattr("patchproof.sandbox.process.os.waitid", fake_waitid, raising=False)
    monkeypatch.setattr(
        "patchproof.sandbox.process._kill_remaining_process_group_after_leader_exit",
        fake_post_exit_kill,
    )

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )

    assert result.terminal_reason is ProcessTerminalReason.EXITED
    assert result.return_code == 9
    assert post_exit_kills == [(ExitedProcess.pid, True)]


@pytest.mark.parametrize(
    "shutdown_failure",
    [
        "post-exit process-group SIGKILL could not be confirmed",
        OSError("do not retain this host detail"),
    ],
)
def test_unconfirmed_post_exit_group_cleanup_is_a_monitor_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shutdown_failure: str | OSError,
) -> None:
    class ExitedProcess:
        pid = 23451

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    def fake_popen(*args: object, **kwargs: object) -> ExitedProcess:
        del args, kwargs
        return ExitedProcess()

    def fake_waitid(_id_type: int, _process_id: int, _options: int) -> object:
        return object()

    def failed_post_exit_cleanup(
        _process: object,
        *,
        leader_identity_retained: bool,
    ) -> str:
        assert leader_identity_retained
        if isinstance(shutdown_failure, OSError):
            raise shutdown_failure
        return shutdown_failure

    monkeypatch.setattr("patchproof.sandbox.process.subprocess.Popen", fake_popen)
    monkeypatch.setattr("patchproof.sandbox.process.os.waitid", fake_waitid, raising=False)
    monkeypatch.setattr(
        "patchproof.sandbox.process._kill_remaining_process_group_after_leader_exit",
        failed_post_exit_cleanup,
    )
    monkeypatch.setattr("patchproof.sandbox.process.os.killpg", lambda *_args: None)

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )

    assert result.terminal_reason is ProcessTerminalReason.PROCESS_MONITOR_ERROR
    assert result.return_code == 0
    assert result.detail is not None
    assert "do not retain this host detail" not in result.detail


def test_monitor_exception_after_start_terminates_and_reaps_the_process_group(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitored = tmp_path / "monitored"
    monitored.mkdir()
    sample_count = 0
    terminated: list[tuple[int, float]] = []

    class RunningProcess:
        pid = 23456

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return -9

    def fake_popen(*args: object, **kwargs: object) -> RunningProcess:
        del args, kwargs
        return RunningProcess()

    def fake_measure(
        limit: DirectorySizeLimit,
        *,
        expected_identity: tuple[int, int] | None,
        stop_after: int | None,
    ) -> tuple[int, tuple[int, int]]:
        nonlocal sample_count
        del limit, stop_after
        sample_count += 1
        if sample_count > 1:
            raise RuntimeError("simulated monitor failure")
        return 0, expected_identity or (1, 2)

    def fake_terminate(process: object, grace_seconds: float) -> None:
        assert isinstance(process, RunningProcess)
        terminated.append((process.pid, grace_seconds))

    monkeypatch.setattr("patchproof.sandbox.process.subprocess.Popen", fake_popen)
    monkeypatch.setattr("patchproof.sandbox.process._measure_directory", fake_measure)
    monkeypatch.setattr("patchproof.sandbox.process._terminate_process_group", fake_terminate)

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(directory=DirectorySizeLimit(path=monitored, max_bytes=128)),
    )

    assert result.terminal_reason is ProcessTerminalReason.DIRECTORY_MONITOR_ERROR
    assert result.return_code == -9
    assert result.process_started
    assert terminated == [(RunningProcess.pid, 0.02)]
    assert result.detail == "RuntimeError: unexpected directory monitor failure"


def test_process_poll_failure_after_start_terminates_and_reaps_with_typed_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminated: list[tuple[int, float]] = []

    class PollFailureProcess:
        pid = 34567

        def poll(self) -> Never:
            raise RuntimeError("simulated poll failure with /private/host/path")

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return -9

    def fake_popen(*args: object, **kwargs: object) -> PollFailureProcess:
        del args, kwargs
        return PollFailureProcess()

    def fake_terminate(process: object, grace_seconds: float) -> None:
        assert isinstance(process, PollFailureProcess)
        terminated.append((process.pid, grace_seconds))

    monkeypatch.setattr("patchproof.sandbox.process.subprocess.Popen", fake_popen)
    monkeypatch.setattr("patchproof.sandbox.process._terminate_process_group", fake_terminate)

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )

    assert result.terminal_reason is ProcessTerminalReason.PROCESS_MONITOR_ERROR
    assert result.return_code == -9
    assert result.process_started
    assert terminated == [(PollFailureProcess.pid, 0.02)]
    assert result.detail == "RuntimeError: unexpected process monitor failure"
    assert "/private/host/path" not in result.detail


def test_stream_monitor_failure_after_start_terminates_and_reaps_with_typed_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminated: list[int] = []

    class RunningProcess:
        pid = 45678

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return -9

    def fake_popen(*args: object, **kwargs: object) -> RunningProcess:
        del args, kwargs
        return RunningProcess()

    def fail_stream_size(stream: object) -> Never:
        del stream
        raise OSError(5, "simulated stream failure at /private/host/path")

    def fake_terminate(process: object, grace_seconds: float) -> None:
        del grace_seconds
        assert isinstance(process, RunningProcess)
        terminated.append(process.pid)

    monkeypatch.setattr("patchproof.sandbox.process.subprocess.Popen", fake_popen)
    monkeypatch.setattr("patchproof.sandbox.process._stream_size", fail_stream_size)
    monkeypatch.setattr("patchproof.sandbox.process._terminate_process_group", fake_terminate)

    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=_limits(),
    )

    assert result.terminal_reason is ProcessTerminalReason.PROCESS_MONITOR_ERROR
    assert result.return_code == -9
    assert terminated == [RunningProcess.pid]
    assert result.detail is not None
    assert "errno 5 during process monitoring" in result.detail
    assert "/private/host/path" not in result.detail


@pytest.mark.parametrize(
    "limits",
    [
        BoundedProcessLimits(timeout_seconds=1, stdout_max_bytes=0, stderr_max_bytes=0),
        BoundedProcessLimits(timeout_seconds=1, stdout_max_bytes=1, stderr_max_bytes=1),
    ],
)
def test_result_is_immutable(tmp_path: Path, limits: BoundedProcessLimits) -> None:
    result = run_trusted_process(
        (sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        limits=limits,
    )

    with pytest.raises(FrozenInstanceError):
        result.__setattr__("detail", "changed")


@pytest.mark.parametrize(
    ("timeout_seconds", "stdout_max_bytes", "stderr_max_bytes"),
    [
        (0, 1, 1),
        (float("inf"), 1, 1),
        (1, -1, 1),
        (1, 1, -1),
    ],
)
def test_invalid_limits_are_rejected(
    timeout_seconds: float,
    stdout_max_bytes: int,
    stderr_max_bytes: int,
) -> None:
    with pytest.raises(BoundedProcessRequestError):
        BoundedProcessLimits(
            timeout_seconds=timeout_seconds,
            stdout_max_bytes=stdout_max_bytes,
            stderr_max_bytes=stderr_max_bytes,
        )


@pytest.mark.parametrize(
    ("max_entries", "max_depth"),
    [(-1, 1), (1, -1), (True, 1), (1, True)],
)
def test_invalid_directory_traversal_limits_are_rejected(
    tmp_path: Path,
    max_entries: int,
    max_depth: int,
) -> None:
    with pytest.raises(BoundedProcessRequestError):
        DirectorySizeLimit(
            path=tmp_path,
            max_bytes=1,
            max_entries=max_entries,
            max_depth=max_depth,
        )


def test_request_requires_argument_vector_and_absolute_cwd(tmp_path: Path) -> None:
    with pytest.raises(BoundedProcessRequestError, match="sequence of argument strings"):
        run_trusted_process(
            cast("tuple[str, ...]", "echo unsafe"),
            cwd=tmp_path,
            env={},
            limits=_limits(),
        )

    with pytest.raises(BoundedProcessRequestError, match="absolute path"):
        run_trusted_process(
            (sys.executable, "-c", "pass"),
            cwd=Path("relative"),
            env={},
            limits=_limits(),
        )

    with pytest.raises(BoundedProcessRequestError, match="invalid key or NUL"):
        run_trusted_process(
            (sys.executable, "-c", "pass"),
            cwd=tmp_path,
            env={"INVALID=NAME": "value"},
            limits=_limits(),
        )
