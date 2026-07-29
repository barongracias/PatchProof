"""Bounded subprocess execution for trusted PatchProof control-plane tools.

This module is deliberately not an executor for repository, patch, test, or model-generated
code. Those inputs require the container sandbox described by the security architecture.
"""

from __future__ import annotations

import errno
import math
import os
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO


class BoundedProcessRequestError(ValueError):
    """Raised when a trusted caller supplies an invalid process request."""


class ProcessTerminalReason(StrEnum):
    """Why monitoring of a bounded subprocess ended."""

    EXITED = "exited"
    START_FAILED = "start_failed"
    TIMED_OUT = "timed_out"
    STDOUT_LIMIT_EXCEEDED = "stdout_limit_exceeded"
    STDERR_LIMIT_EXCEEDED = "stderr_limit_exceeded"
    DIRECTORY_LIMIT_EXCEEDED = "directory_limit_exceeded"
    DIRECTORY_MONITOR_ERROR = "directory_monitor_error"
    PROCESS_MONITOR_ERROR = "process_monitor_error"


@dataclass(frozen=True, slots=True)
class DirectorySizeLimit:
    """Polling ceilings for one no-follow monitored directory tree.

    Byte enforcement is observational rather than a filesystem quota: a writer can exceed
    ``max_bytes`` between samples. Entry and depth ceilings keep each sample itself bounded and
    turn pathologically broad or deep trees into an explicit directory-limit outcome.
    """

    path: Path
    max_bytes: int
    allow_missing: bool = False
    max_entries: int = 1_000_000
    max_depth: int = 256

    def __post_init__(self) -> None:
        if not isinstance(self.path, Path):
            raise BoundedProcessRequestError("monitored directory path must be a pathlib.Path")
        if not self.path.is_absolute() or (os.name == "posix" and self.path.anchor != os.path.sep):
            raise BoundedProcessRequestError("monitored directory path must be absolute")
        if ".." in self.path.parts:
            raise BoundedProcessRequestError("monitored directory path must be normalized")
        _require_nonnegative_integer("directory byte limit", self.max_bytes)
        if not isinstance(self.allow_missing, bool):
            raise BoundedProcessRequestError("allow_missing must be a boolean")
        _require_nonnegative_integer("directory entry limit", self.max_entries)
        _require_nonnegative_integer("directory depth limit", self.max_depth)


@dataclass(frozen=True, slots=True)
class BoundedProcessLimits:
    """Observable ceilings for one trusted process invocation.

    Timeout, stream, and directory enforcement is polling-based rather than a kernel quota, so
    writes can overshoot their configured byte limits between samples.
    """

    timeout_seconds: float
    stdout_max_bytes: int
    stderr_max_bytes: int
    stdin_max_bytes: int = 0
    directory: DirectorySizeLimit | None = None
    poll_interval_seconds: float = 0.01
    termination_grace_seconds: float = 0.1

    def __post_init__(self) -> None:
        _require_positive_finite("timeout", self.timeout_seconds)
        _require_nonnegative_integer("stdout byte limit", self.stdout_max_bytes)
        _require_nonnegative_integer("stderr byte limit", self.stderr_max_bytes)
        _require_nonnegative_integer("stdin byte limit", self.stdin_max_bytes)
        _require_positive_finite("poll interval", self.poll_interval_seconds)
        _require_nonnegative_finite("termination grace", self.termination_grace_seconds)


@dataclass(frozen=True, slots=True)
class CapturedStream:
    """A size-bounded view of one exact file-backed output stream."""

    data: bytes
    total_bytes: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class BoundedProcessResult:
    """Immutable outcome of one trusted control-plane process invocation."""

    argv: tuple[str, ...]
    cwd: Path
    process_started: bool
    terminal_reason: ProcessTerminalReason
    return_code: int | None
    duration_ms: int
    stdout: CapturedStream
    stderr: CapturedStream
    monitored_directory_bytes: int | None
    detail: str | None = None


class _DirectoryTraversalLimitExceeded(OSError):
    """Internal signal that a directory entry or depth ceiling was observed."""

    def __init__(self, detail: str, *, observed_bytes: int) -> None:
        self.detail = detail
        self.observed_bytes = observed_bytes
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class _LeaderObservation:
    """One non-blocking observation of the direct process leader."""

    exited: bool
    identity_retained: bool


def run_trusted_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    limits: BoundedProcessLimits,
    stdin: bytes | None = None,
) -> BoundedProcessResult:
    """Run a trusted host tool with exact inputs and bounded observable side effects.

    The child receives only ``env``; the parent environment is not merged. Standard output and
    error are redirected directly to separate temporary files, avoiding pipe deadlocks. The
    child's entire new POSIX process group is terminated on a timeout or monitored limit breach.
    Stray members are also force-killed after a normal leader exit before the result is returned.

    This function must never be used to run untrusted repository or generated code.
    """

    command = _validate_request(argv=argv, cwd=cwd, env=env, stdin=stdin)
    if stdin is not None and len(stdin) > limits.stdin_max_bytes:
        raise BoundedProcessRequestError("stdin exceeds its configured byte limit")
    started_ns = time.monotonic_ns()
    directory_bytes: int | None = None
    directory_identity: tuple[int, int] | None = None

    with (
        tempfile.TemporaryFile(mode="w+b") as stdin_file,
        tempfile.TemporaryFile(mode="w+b") as stdout_file,
        tempfile.TemporaryFile(mode="w+b") as stderr_file,
    ):
        if stdin is not None:
            stdin_file.write(stdin)
            stdin_file.seek(0)
        stdin_source: int | BinaryIO = subprocess.DEVNULL if stdin is None else stdin_file

        if os.name != "posix":
            return _result(
                command=command,
                cwd=cwd,
                process_started=False,
                reason=ProcessTerminalReason.START_FAILED,
                return_code=None,
                started_ns=started_ns,
                stdout_file=stdout_file,
                stderr_file=stderr_file,
                limits=limits,
                directory_bytes=None,
                detail="bounded process groups are supported only on POSIX hosts",
            )

        if limits.directory is not None:
            try:
                directory_bytes, directory_identity = _measure_directory(
                    limits.directory,
                    expected_identity=directory_identity,
                    stop_after=limits.directory.max_bytes,
                )
            except _DirectoryTraversalLimitExceeded as error:
                return _result(
                    command=command,
                    cwd=cwd,
                    process_started=False,
                    reason=ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED,
                    return_code=None,
                    started_ns=started_ns,
                    stdout_file=stdout_file,
                    stderr_file=stderr_file,
                    limits=limits,
                    directory_bytes=error.observed_bytes,
                    detail=error.detail,
                )
            except Exception as error:
                return _result(
                    command=command,
                    cwd=cwd,
                    process_started=False,
                    reason=ProcessTerminalReason.DIRECTORY_MONITOR_ERROR,
                    return_code=None,
                    started_ns=started_ns,
                    stdout_file=stdout_file,
                    stderr_file=stderr_file,
                    limits=limits,
                    directory_bytes=None,
                    detail=_monitor_error_detail(error),
                )
            if directory_bytes > limits.directory.max_bytes:
                return _result(
                    command=command,
                    cwd=cwd,
                    process_started=False,
                    reason=ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED,
                    return_code=None,
                    started_ns=started_ns,
                    stdout_file=stdout_file,
                    stderr_file=stderr_file,
                    limits=limits,
                    directory_bytes=directory_bytes,
                    detail="monitored directory exceeded its byte limit before process start",
                )

        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=dict(env),
                stdin=stdin_source,
                stdout=stdout_file,
                stderr=stderr_file,
                shell=False,
                close_fds=True,
                start_new_session=True,
            )
        except OSError as error:
            return _result(
                command=command,
                cwd=cwd,
                process_started=False,
                reason=ProcessTerminalReason.START_FAILED,
                return_code=None,
                started_ns=started_ns,
                stdout_file=stdout_file,
                stderr_file=stderr_file,
                limits=limits,
                directory_bytes=directory_bytes,
                detail=_error_detail(error),
            )

        deadline_ns = started_ns + int(limits.timeout_seconds * 1_000_000_000)
        reason = ProcessTerminalReason.EXITED
        detail: str | None = None
        exited_leader_identity_retained = False

        while True:
            try:
                stdout_bytes = _stream_size(stdout_file)
                stderr_bytes = _stream_size(stderr_file)
            except Exception as error:
                reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
                detail = _process_monitor_error_detail(error)
                break
            if stdout_bytes > limits.stdout_max_bytes:
                reason = ProcessTerminalReason.STDOUT_LIMIT_EXCEEDED
                detail = "stdout exceeded its byte limit"
                break
            if stderr_bytes > limits.stderr_max_bytes:
                reason = ProcessTerminalReason.STDERR_LIMIT_EXCEEDED
                detail = "stderr exceeded its byte limit"
                break

            if limits.directory is not None:
                try:
                    directory_bytes, directory_identity = _measure_directory(
                        limits.directory,
                        expected_identity=directory_identity,
                        stop_after=limits.directory.max_bytes,
                    )
                except _DirectoryTraversalLimitExceeded as error:
                    directory_bytes = error.observed_bytes
                    reason = ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
                    detail = error.detail
                    break
                except Exception as error:
                    reason = ProcessTerminalReason.DIRECTORY_MONITOR_ERROR
                    detail = _monitor_error_detail(error)
                    break
                if directory_bytes > limits.directory.max_bytes:
                    reason = ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
                    detail = "monitored directory exceeded its byte limit"
                    break

            try:
                leader_observation = _observe_process_leader(process)
            except Exception as error:
                reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
                detail = _process_monitor_error_detail(error)
                break
            if leader_observation.exited:
                exited_leader_identity_retained = leader_observation.identity_retained
                break

            try:
                now_ns = time.monotonic_ns()
            except Exception as error:
                reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
                detail = _process_monitor_error_detail(error)
                break
            if now_ns >= deadline_ns:
                reason = ProcessTerminalReason.TIMED_OUT
                detail = "monotonic process deadline exceeded"
                break
            remaining_seconds = (deadline_ns - now_ns) / 1_000_000_000
            try:
                time.sleep(min(limits.poll_interval_seconds, remaining_seconds))
            except Exception as error:
                reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
                detail = _process_monitor_error_detail(error)
                break

        if reason is ProcessTerminalReason.EXITED:
            try:
                shutdown_detail = _kill_remaining_process_group_after_leader_exit(
                    process,
                    leader_identity_retained=exited_leader_identity_retained,
                )
            except Exception as error:
                shutdown_detail = _process_shutdown_error_detail(error)
                with suppress(Exception):
                    os.killpg(process.pid, signal.SIGKILL)
            if shutdown_detail is not None:
                reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
                detail = shutdown_detail if detail is None else f"{detail}; {shutdown_detail}"
        else:
            try:
                shutdown_detail = _terminate_process_group(
                    process, limits.termination_grace_seconds
                )
            except Exception as error:
                shutdown_detail = _process_shutdown_error_detail(error)
                with suppress(Exception):
                    os.killpg(process.pid, signal.SIGKILL)
                with suppress(Exception):
                    process.kill()
            if shutdown_detail is not None:
                detail = shutdown_detail if detail is None else f"{detail}; {shutdown_detail}"
        return_code: int | None
        try:
            return_code = process.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                return_code = process.poll()
            except Exception as error:
                return_code = None
                reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
                monitor_detail = _process_monitor_error_detail(error)
                detail = monitor_detail if detail is None else f"{detail}; {monitor_detail}"
            if reason is ProcessTerminalReason.EXITED:
                reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
            shutdown_detail = "process leader did not terminate within one second of SIGKILL"
            detail = shutdown_detail if detail is None else f"{detail}; {shutdown_detail}"
        except Exception as error:
            return_code = None
            reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
            monitor_detail = _process_monitor_error_detail(error)
            detail = monitor_detail if detail is None else f"{detail}; {monitor_detail}"
            with suppress(Exception):
                os.killpg(process.pid, signal.SIGKILL)
            with suppress(Exception):
                process.kill()
            with suppress(Exception):
                return_code = process.wait(timeout=1.0)

        try:
            stdout_bytes = _stream_size(stdout_file)
            stderr_bytes = _stream_size(stderr_file)
        except Exception as error:
            reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
            monitor_detail = _process_monitor_error_detail(error)
            detail = monitor_detail if detail is None else f"{detail}; {monitor_detail}"
        else:
            if reason is ProcessTerminalReason.EXITED and stdout_bytes > limits.stdout_max_bytes:
                reason = ProcessTerminalReason.STDOUT_LIMIT_EXCEEDED
                detail = "stdout exceeded its byte limit before exit was observed"
            elif reason is ProcessTerminalReason.EXITED and stderr_bytes > limits.stderr_max_bytes:
                reason = ProcessTerminalReason.STDERR_LIMIT_EXCEEDED
                detail = "stderr exceeded its byte limit before exit was observed"

        # Capture sizes again after termination because bytes may have arrived between the final
        # monitor sample and process-group shutdown.
        if limits.directory is not None:
            try:
                directory_bytes, directory_identity = _measure_directory(
                    limits.directory,
                    expected_identity=directory_identity,
                    stop_after=limits.directory.max_bytes,
                )
            except _DirectoryTraversalLimitExceeded as error:
                directory_bytes = error.observed_bytes
                if reason is ProcessTerminalReason.EXITED:
                    reason = ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
                    detail = error.detail
            except Exception as error:
                if reason is ProcessTerminalReason.EXITED:
                    reason = ProcessTerminalReason.DIRECTORY_MONITOR_ERROR
                    detail = _monitor_error_detail(error)
            else:
                if (
                    reason is ProcessTerminalReason.EXITED
                    and directory_bytes > limits.directory.max_bytes
                ):
                    reason = ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED
                    detail = "monitored directory exceeded its byte limit before exit was observed"

        return _result(
            command=command,
            cwd=cwd,
            process_started=True,
            reason=reason,
            return_code=return_code,
            started_ns=started_ns,
            stdout_file=stdout_file,
            stderr_file=stderr_file,
            limits=limits,
            directory_bytes=directory_bytes,
            detail=detail,
        )


def _observe_process_leader(process: subprocess.Popen[bytes]) -> _LeaderObservation:
    """Observe leader exit without reaping it where POSIX exposes ``waitid(WNOWAIT)``."""

    if hasattr(os, "waitid"):
        try:
            status = os.waitid(
                os.P_PID,
                process.pid,
                os.WEXITED | os.WNOHANG | os.WNOWAIT,
            )
        except ChildProcessError:
            # Test doubles and externally reaped children cannot use the waitid path. Popen.poll()
            # retains its established fallback semantics for those cases.
            pass
        except OSError as error:
            if error.errno not in {errno.EINVAL, errno.ENOSYS}:
                raise
        else:
            return _LeaderObservation(
                exited=status is not None,
                identity_retained=status is not None,
            )

    return_code = process.poll()
    return _LeaderObservation(
        exited=return_code is not None,
        identity_retained=False,
    )


def _kill_remaining_process_group_after_leader_exit(
    process: subprocess.Popen[bytes],
    *,
    leader_identity_retained: bool,
) -> str | None:
    """Force-kill strays in the exact process group created for ``process``.

    ``waitid(WNOWAIT)`` keeps the leader identity allocated until the group signal on hosts that
    provide it. Other POSIX hosts require ``Popen.poll()``, which reaps the leader. A group that
    still has descendants retains its process-group ID, so the signal remains scoped to that group.
    If the group is already empty, there is no portable group handle that closes the theoretical
    PID/PGID-reuse race between ``poll()`` and ``killpg()``; using one immediate signal and no grace
    interval minimizes that window. Descendants that deliberately leave the new session are outside
    this trusted-tool primitive's process-group boundary.
    """

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return None
    except PermissionError as error:
        identity_state = (
            "retained leader identity" if leader_identity_retained else "leader-reaping fallback"
        )
        return (
            f"post-exit process-group SIGKILL failed with {identity_state}: {_error_detail(error)}"
        )
    return None


def _validate_request(
    *, argv: Sequence[str], cwd: Path, env: Mapping[str, str], stdin: bytes | None
) -> tuple[str, ...]:
    if isinstance(argv, (str, bytes)):
        raise BoundedProcessRequestError("argv must be a sequence of argument strings")
    command = tuple(argv)
    if not command or not command[0]:
        raise BoundedProcessRequestError("argv must contain a non-empty executable")
    if any(not isinstance(argument, str) for argument in command):
        raise BoundedProcessRequestError("every argv item must be a string")
    if any("\0" in argument for argument in command):
        raise BoundedProcessRequestError("argv must not contain NUL bytes")
    if not isinstance(cwd, Path):
        raise BoundedProcessRequestError("cwd must be an explicit pathlib.Path")
    if not cwd.is_absolute() or (os.name == "posix" and cwd.anchor != os.path.sep):
        raise BoundedProcessRequestError("cwd must be an absolute path")
    if "\0" in os.fspath(cwd):
        raise BoundedProcessRequestError("cwd must not contain NUL bytes")
    if any(not isinstance(key, str) or not isinstance(value, str) for key, value in env.items()):
        raise BoundedProcessRequestError("environment keys and values must be strings")
    if any(not key or "=" in key or "\0" in key or "\0" in value for key, value in env.items()):
        raise BoundedProcessRequestError("environment contains an invalid key or NUL byte")
    if stdin is not None and not isinstance(stdin, bytes):
        raise BoundedProcessRequestError("stdin must be exact bytes or None")
    return command


def _terminate_process_group(
    process: subprocess.Popen[bytes], termination_grace_seconds: float
) -> str | None:
    """Terminate the session without reaping its leader before the final group signal."""

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return None
    except PermissionError as error:
        with suppress(ProcessLookupError):
            process.kill()
        return f"process-group SIGTERM failed: {_error_detail(error)}"

    if termination_grace_seconds:
        time.sleep(termination_grace_seconds)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return None
    except PermissionError as error:
        # Darwin may report EPERM after SIGTERM has already removed all live group members.
        # Fall back to the leader and retain the inability to confirm a final group-wide signal.
        with suppress(ProcessLookupError):
            process.kill()
        return f"process-group SIGKILL could not be confirmed: {_error_detail(error)}"
    return None


def _measure_directory(
    limit: DirectorySizeLimit,
    *,
    expected_identity: tuple[int, int] | None,
    stop_after: int | None,
) -> tuple[int, tuple[int, int] | None]:
    try:
        total_bytes, identity = _directory_size_no_follow(
            limit.path,
            stop_after=stop_after,
            max_entries=limit.max_entries,
            max_depth=limit.max_depth,
        )
    except FileNotFoundError:
        if limit.allow_missing and expected_identity is None:
            return 0, None
        raise
    if expected_identity is not None and identity != expected_identity:
        raise OSError("monitored directory identity changed")
    return total_bytes, identity


def _directory_size_no_follow(
    path: Path,
    *,
    stop_after: int | None,
    max_entries: int,
    max_depth: int,
) -> tuple[int, tuple[int, int]]:
    """Return logical bytes below ``path`` without following any symlink component."""

    flags = _directory_open_flags()
    root_fd = _open_directory_path_no_follow(path, flags=flags)
    try:
        root_metadata = os.fstat(root_fd)
    except Exception:
        os.close(root_fd)
        raise
    root_identity = (root_metadata.st_dev, root_metadata.st_ino)
    root_device = root_metadata.st_dev
    total_bytes = 0
    entry_count = 0
    try:
        root_entries = os.scandir(root_fd)
    except Exception:
        os.close(root_fd)
        raise
    frames = [(root_fd, root_entries, 0)]
    try:
        while frames:
            directory_fd, entries, depth = frames[-1]
            try:
                entry = next(entries)
            except StopIteration:
                entries.close()
                os.close(directory_fd)
                frames.pop()
                continue

            entry_count += 1
            if entry_count > max_entries:
                raise _DirectoryTraversalLimitExceeded(
                    "monitored directory exceeded its entry limit",
                    observed_bytes=total_bytes,
                )
            entry_depth = depth + 1
            if entry_depth > max_depth:
                raise _DirectoryTraversalLimitExceeded(
                    "monitored directory exceeded its depth limit",
                    observed_bytes=total_bytes,
                )

            try:
                metadata = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if metadata.st_dev != root_device:
                raise OSError("monitored directory crossed a filesystem boundary")
            if stat.S_ISDIR(metadata.st_mode):
                try:
                    child_fd = os.open(entry.name, flags, dir_fd=directory_fd)
                except FileNotFoundError:
                    continue
                opened = os.fstat(child_fd)
                if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
                    os.close(child_fd)
                    raise OSError("monitored directory entry identity changed")
                try:
                    child_entries = os.scandir(child_fd)
                except Exception:
                    os.close(child_fd)
                    raise
                frames.append((child_fd, child_entries, entry_depth))
            else:
                # Symlinks contribute only their link metadata size; their targets are never read.
                total_bytes += metadata.st_size

            if stop_after is not None and total_bytes > stop_after:
                return total_bytes, root_identity
        return total_bytes, root_identity
    finally:
        for directory_fd, entries, _depth in reversed(frames):
            entries.close()
            with suppress(OSError):
                os.close(directory_fd)


def _directory_open_flags() -> int:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_flag = getattr(os, "O_DIRECTORY", None)
    close_on_exec = getattr(os, "O_CLOEXEC", 0)
    if (
        not isinstance(no_follow, int)
        or not isinstance(directory_flag, int)
        or not isinstance(close_on_exec, int)
    ):
        raise OSError("no-follow directory monitoring is unavailable on this platform")
    return os.O_RDONLY | no_follow | directory_flag | close_on_exec


def _open_directory_path_no_follow(path: Path, *, flags: int) -> int:
    if not path.is_absolute() or path.anchor != os.path.sep or ".." in path.parts:
        raise OSError("monitored directory path is not absolute and normalized")
    current_fd = os.open(os.path.sep, flags)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except Exception:
        os.close(current_fd)
        raise


def _result(
    *,
    command: tuple[str, ...],
    cwd: Path,
    process_started: bool,
    reason: ProcessTerminalReason,
    return_code: int | None,
    started_ns: int,
    stdout_file: BinaryIO,
    stderr_file: BinaryIO,
    limits: BoundedProcessLimits,
    directory_bytes: int | None,
    detail: str | None,
) -> BoundedProcessResult:
    result_errors: list[str] = []
    try:
        duration_ms = max(0, (time.monotonic_ns() - started_ns) // 1_000_000)
    except Exception as error:
        duration_ms = 0
        result_errors.append(f"duration monitor failed: {_process_monitor_error_detail(error)}")
    stdout, stdout_error = _capture_with_evidence_error(stdout_file, limits.stdout_max_bytes)
    stderr, stderr_error = _capture_with_evidence_error(stderr_file, limits.stderr_max_bytes)
    if stdout_error is not None:
        result_errors.append(f"stdout evidence capture failed: {stdout_error}")
    if stderr_error is not None:
        result_errors.append(f"stderr evidence capture failed: {stderr_error}")
    if result_errors:
        result_detail = "; ".join(result_errors)
        detail = result_detail if detail is None else f"{detail}; {result_detail}"
        if process_started:
            reason = ProcessTerminalReason.PROCESS_MONITOR_ERROR
    return BoundedProcessResult(
        argv=command,
        cwd=cwd,
        process_started=process_started,
        terminal_reason=reason,
        return_code=return_code,
        duration_ms=duration_ms,
        stdout=stdout,
        stderr=stderr,
        monitored_directory_bytes=directory_bytes,
        detail=detail,
    )


def _capture(stream: BinaryIO, byte_limit: int) -> CapturedStream:
    total_bytes = _stream_size(stream)
    stream.seek(0)
    return CapturedStream(
        data=stream.read(byte_limit),
        total_bytes=total_bytes,
        truncated=total_bytes > byte_limit,
    )


def _stream_size(stream: BinaryIO) -> int:
    return os.fstat(stream.fileno()).st_size


def _capture_with_evidence_error(
    stream: BinaryIO,
    byte_limit: int,
) -> tuple[CapturedStream, str | None]:
    try:
        return _capture(stream, byte_limit), None
    except Exception as error:
        return (
            CapturedStream(data=b"", total_bytes=0, truncated=False),
            _process_monitor_error_detail(error),
        )


def _error_detail(error: OSError) -> str:
    return f"{type(error).__name__}: {error}"


def _monitor_error_detail(error: Exception) -> str:
    if isinstance(error, OSError):
        return _error_detail(error)
    return f"{type(error).__name__}: unexpected directory monitor failure"


def _process_monitor_error_detail(error: Exception) -> str:
    if isinstance(error, OSError) and error.errno is not None:
        return f"{type(error).__name__}: errno {error.errno} during process monitoring"
    return f"{type(error).__name__}: unexpected process monitor failure"


def _process_shutdown_error_detail(error: Exception) -> str:
    if isinstance(error, OSError) and error.errno is not None:
        return f"{type(error).__name__}: errno {error.errno} during process-group shutdown"
    return f"{type(error).__name__}: unexpected process-group shutdown failure"


def _require_nonnegative_integer(label: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BoundedProcessRequestError(f"{label} must be a non-negative integer")


def _require_positive_finite(label: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BoundedProcessRequestError(f"{label} must be a positive finite number")
    if not math.isfinite(value) or value <= 0:
        raise BoundedProcessRequestError(f"{label} must be a positive finite number")


def _require_nonnegative_finite(label: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BoundedProcessRequestError(f"{label} must be a non-negative finite number")
    if not math.isfinite(value) or value < 0:
        raise BoundedProcessRequestError(f"{label} must be a non-negative finite number")
