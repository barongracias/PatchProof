"""Unit tests for the local Docker lifecycle using a fake CLI adapter."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from patchproof.sandbox.docker import (
    LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
    DockerCapabilityLimitation,
    DockerCleanupOutcome,
    DockerCleanupReason,
    DockerExecutionOutcome,
    DockerExecutionRequest,
    DockerRequestError,
    DockerTerminalReason,
    LocalDockerClient,
    execute_in_local_docker,
)
from patchproof.sandbox.models import NetworkPolicy, SandboxLimits
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessResult,
    CapturedStream,
    ProcessTerminalReason,
)

IMAGE_DIGEST = "sha256:" + ("a" * 64)
IMAGE = f"registry.example/patchproof-python@{IMAGE_DIGEST}"
IMAGE_ID = "sha256:" + ("b" * 64)
CONTAINER_ID = "c" * 64
CONTAINER_NAME = "patchproof-" + ("d" * 32)
OWNERSHIP_TOKEN = "e" * 32
OWNERSHIP_LABEL = "dev.patchproof.execution"


@pytest.fixture(autouse=True)
def _stable_container_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("patchproof.sandbox.docker._new_container_name", lambda: CONTAINER_NAME)
    monkeypatch.setattr(
        "patchproof.sandbox.docker._new_ownership_token",
        lambda: OWNERSHIP_TOKEN,
    )


@dataclass(frozen=True, slots=True)
class Invocation:
    arguments: tuple[str, ...]
    limits: BoundedProcessLimits


@dataclass(slots=True)
class FakeDockerClient:
    responses: list[BoundedProcessResult | Exception]
    calls: list[Invocation] = field(default_factory=list)

    def invoke(
        self,
        arguments: tuple[str, ...],
        *,
        limits: BoundedProcessLimits,
    ) -> BoundedProcessResult:
        self.calls.append(Invocation(arguments=arguments, limits=limits))
        if not self.responses:
            raise AssertionError(f"unexpected Docker invocation: {arguments}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _stream(data: bytes = b"", *, truncated: bool = False) -> CapturedStream:
    return CapturedStream(
        data=data,
        total_bytes=len(data) + (1 if truncated else 0),
        truncated=truncated,
    )


def _process_result(
    *,
    reason: ProcessTerminalReason = ProcessTerminalReason.EXITED,
    return_code: int | None = 0,
    stdout: bytes = b"",
    stderr: bytes = b"",
    stdout_truncated: bool = False,
    stderr_truncated: bool = False,
) -> BoundedProcessResult:
    return BoundedProcessResult(
        argv=("/usr/bin/docker",),
        cwd=Path("/control"),
        process_started=reason is not ProcessTerminalReason.START_FAILED,
        terminal_reason=reason,
        return_code=return_code,
        duration_ms=1,
        stdout=_stream(stdout, truncated=stdout_truncated),
        stderr=_stream(stderr, truncated=stderr_truncated),
        monitored_directory_bytes=None,
    )


def _state_result(
    *,
    exit_code: int,
    oom_killed: bool = False,
    running: bool = False,
    status: str = "exited",
    error: str = "",
    started_at: str = "2026-07-21T10:00:00.000000001Z",
    finished_at: str = "2026-07-21T10:00:01.000000001Z",
) -> BoundedProcessResult:
    state = json.dumps(
        {
            "ExitCode": exit_code,
            "OOMKilled": oom_killed,
            "Running": running,
            "Status": status,
            "Error": error,
            "StartedAt": started_at,
            "FinishedAt": finished_at,
        },
        separators=(",", ":"),
    ).encode()
    return _process_result(stdout=state)


def _image_result(*, volumes: object = None, image_os: str = "linux") -> BoundedProcessResult:
    metadata = json.dumps(
        {"id": IMAGE_ID, "os": image_os, "volumes": volumes},
        separators=(",", ":"),
    ).encode()
    return _process_result(stdout=metadata)


def _configuration_result(
    request: DockerExecutionRequest,
    *,
    overrides: dict[str, object] | None = None,
) -> BoundedProcessResult:
    environment = [
        "HOME=/tmp",
        "LANG=C.UTF-8",
        "LC_ALL=C.UTF-8",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE=1",
        "PYTHONUNBUFFERED=1",
        "TMPDIR=/tmp",
        *(f"{name}={value}" for name, value in request.environment),
    ]
    payload: dict[str, object] = {
        "id": CONTAINER_ID,
        "name": f"/{CONTAINER_NAME}",
        "image": IMAGE_ID,
        "labels": {OWNERSHIP_LABEL: OWNERSHIP_TOKEN},
        "user": f"{request.uid}:{request.gid}",
        "workdir": "/workspace/project",
        "entrypoint": [request.argv[0]],
        "cmd": list(request.argv[1:]),
        "env": environment,
        "healthcheck": {"Test": ["NONE"]},
        "readonly": True,
        "network": "none",
        "cap_add": None,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges"],
        "privileged": False,
        "pids": request.limits.process_limit,
        "memory": request.limits.memory_bytes,
        "memory_swap": request.limits.memory_bytes,
        "memory_swappiness": 0,
        "oom_kill_disable": False,
        "nano_cpus": request.limits.cpu_millicores * 1_000_000,
        "ulimits": [
            {
                "Name": "nofile",
                "Soft": request.limits.open_file_limit,
                "Hard": request.limits.open_file_limit,
            }
        ],
        "tmpfs": {"/tmp": (f"rw,nosuid,nodev,noexec,size={request.tmpfs_bytes},mode=1777")},
        "shm_size": request.shm_bytes,
        "mounts": [
            {
                "Type": "bind",
                "Source": os.fspath(request.workspace),
                "Target": "/workspace",
                "ReadOnly": False,
                "BindOptions": {"Propagation": "rprivate"},
            }
        ],
        "binds": None,
        "volumes_from": None,
        "links": None,
        "devices": None,
        "device_requests": None,
        "restart": {"Name": "no", "MaximumRetryCount": 0},
        "log_config": {"Type": "none", "Config": {}},
        "pid_mode": "private",
        "ipc_mode": "private",
        "cgroupns_mode": "private",
        "auto_remove": False,
        "publish_all": False,
        "port_bindings": {},
        "init": True,
    }
    if overrides is not None:
        payload.update(overrides)
    return _process_result(stdout=json.dumps(payload, separators=(",", ":")).encode())


def _ownership_result(
    *,
    container_id: str = CONTAINER_ID,
    container_name: str = CONTAINER_NAME,
    image_id: str = IMAGE_ID,
    ownership_token: str = OWNERSHIP_TOKEN,
) -> BoundedProcessResult:
    return _process_result(
        stdout=json.dumps(
            {
                "id": container_id,
                "name": f"/{container_name}",
                "image": image_id,
                "labels": {OWNERSHIP_LABEL: ownership_token},
            },
            separators=(",", ":"),
        ).encode()
    )


def _successful_responses(
    request: DockerExecutionRequest,
    *,
    attach: BoundedProcessResult | None = None,
    exit_code: int = 0,
    oom_killed: bool = False,
    cleanup: BoundedProcessResult | None = None,
    absence: BoundedProcessResult | None = None,
    state: BoundedProcessResult | None = None,
) -> list[BoundedProcessResult | Exception]:
    return [
        _image_result(),
        _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        _configuration_result(request),
        attach or _process_result(stdout=b"pytest output"),
        state or _state_result(exit_code=exit_code, oom_killed=oom_killed),
        _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        _ownership_result(),
        cleanup or _process_result(),
        absence or _process_result(),
    ]


def _sandbox_limits() -> SandboxLimits:
    return SandboxLimits(
        cpu_millicores=2_000,
        memory_bytes=4 * 1024**3,
        swap_bytes=0,
        process_limit=256,
        open_file_limit=1_024,
        writable_storage_bytes=10 * 1024**2,
        stdout_max_bytes=1_000,
        stderr_max_bytes=2_000,
        timeout_ms=30_000,
        network_policy=NetworkPolicy.NONE,
    )


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    workspace.chmod(0o700)
    (workspace / "project").mkdir()
    return workspace


def _request(workspace: Path, **updates: object) -> DockerExecutionRequest:
    values: dict[str, object] = {
        "image": IMAGE,
        "argv": ("python", "-m", "pytest", "-q"),
        "workspace": workspace,
        "logical_cwd": "project",
        "uid": os.geteuid(),
        "gid": os.getegid(),
        "limits": _sandbox_limits(),
        "tmpfs_bytes": 1024**2,
        "environment": (("PYTHONHASHSEED", "0"),),
    }
    values.update(updates)
    return DockerExecutionRequest(**values)  # type: ignore[arg-type]


def _option_value(arguments: tuple[str, ...], option: str) -> str:
    prefix = f"{option}="
    for argument in arguments:
        if argument.startswith(prefix):
            return argument.removeprefix(prefix)
    index = arguments.index(option)
    return arguments[index + 1]


def test_secure_create_command_and_successful_lifecycle(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    request = _request(workspace)
    client = FakeDockerClient(_successful_responses(request))

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.EXITED
    assert outcome.image_id == IMAGE_ID
    assert outcome.container_name is not None
    assert outcome.container_name.startswith("patchproof-")
    assert outcome.container_id == CONTAINER_ID
    assert outcome.exit_code == 0
    assert outcome.oom_killed is False
    assert outcome.command_started
    assert outcome.stdout == _stream(b"pytest output")
    assert outcome.stderr == _stream()
    assert outcome.attach_terminal_reason is ProcessTerminalReason.EXITED
    assert outcome.cleanup_attempted
    assert outcome.cleanup_succeeded
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert outcome.capability_limitations == (
        DockerCapabilityLimitation.OUTPUT_LIMIT_HOST_OBSERVED,
        DockerCapabilityLimitation.WRITABLE_STORAGE_POLLING,
        DockerCapabilityLimitation.DAEMON_RESOURCE_FEATURES_NOT_PREFLIGHTED,
        DockerCapabilityLimitation.HOSTILE_CODE_BOUNDARY_INCOMPLETE,
    )
    assert client.calls[0].arguments == (
        "image",
        "inspect",
        "--format",
        '{"id":{{json .Id}},"os":{{json .Os}},"volumes":{{json .Config.Volumes}}}',
        "--",
        IMAGE,
    )

    create = client.calls[1].arguments
    assert create[0] == "create"
    assert _option_value(create, "--name") == outcome.container_name
    assert _option_value(create, "--label") == f"{OWNERSHIP_LABEL}={OWNERSHIP_TOKEN}"
    assert _option_value(create, "--pull") == "never"
    assert _option_value(create, "--user") == f"{os.geteuid()}:{os.getegid()}"
    assert _option_value(create, "--network") == "none"
    assert _option_value(create, "--pid") == "private"
    assert _option_value(create, "--ipc") == "private"
    assert _option_value(create, "--cgroupns") == "private"
    assert _option_value(create, "--cap-drop") == "ALL"
    assert _option_value(create, "--security-opt") == "no-new-privileges"
    assert _option_value(create, "--pids-limit") == "256"
    assert _option_value(create, "--memory") == str(4 * 1024**3)
    assert _option_value(create, "--memory-swap") == str(4 * 1024**3)
    assert _option_value(create, "--memory-swappiness") == "0"
    assert _option_value(create, "--cpus") == "2"
    assert _option_value(create, "--ulimit") == "nofile=1024:1024"
    assert _option_value(create, "--workdir") == "/workspace/project"
    assert _option_value(create, "--entrypoint") == "python"
    assert _option_value(create, "--mount") == (
        f"type=bind,source={workspace},target=/workspace,bind-propagation=rprivate"
    )
    assert "--read-only" in create
    assert "--init" in create
    assert "--no-healthcheck" in create
    assert create[-6:] == ("--entrypoint=python", "--", IMAGE, "-m", "pytest", "-q")
    assert sum(argument.startswith("--mount=") for argument in create) == 1
    for forbidden in (
        "--privileged",
        "--device",
        "--publish",
        "--volume",
        "--volumes-from",
        "--use-api-socket",
    ):
        assert not any(
            argument == forbidden or argument.startswith(f"{forbidden}=") for argument in create
        )
    assert not any("AWS_SECRET" in argument for argument in create)

    assert client.calls[2].arguments[:4] == (
        "inspect",
        "--type",
        "container",
        "--format",
    )
    assert client.calls[2].arguments[-2:] == ("--", CONTAINER_ID)
    assert client.calls[3].arguments == ("start", "--attach", "--", CONTAINER_ID)
    attach_limits = client.calls[3].limits
    assert attach_limits.timeout_seconds == 30
    assert attach_limits.stdout_max_bytes == 1_000
    assert attach_limits.stderr_max_bytes == 2_000
    assert attach_limits.directory is not None
    assert attach_limits.directory.path == workspace
    assert attach_limits.directory.max_bytes == 10 * 1024**2
    assert client.calls[4].arguments == (
        "inspect",
        "--type",
        "container",
        "--format",
        "{{json .State}}",
        "--",
        CONTAINER_ID,
    )
    assert client.calls[5].arguments[-2:] == (
        "--filter",
        f"name=^/{CONTAINER_NAME}$",
    )
    assert client.calls[6].arguments[-2:] == ("--", CONTAINER_ID)
    assert client.calls[7].arguments == (
        "rm",
        "--force",
        "--volumes",
        "--",
        CONTAINER_ID,
    )
    assert client.calls[8].arguments[-2:] == ("--filter", f"id={CONTAINER_ID}")
    assert not client.responses


def test_missing_local_image_never_creates_or_pulls(tmp_path: Path) -> None:
    client = FakeDockerClient([_process_result(return_code=1, stderr=b"No such image")])

    outcome = execute_in_local_docker(client, _request(_workspace(tmp_path)))

    assert outcome.terminal_reason is DockerTerminalReason.IMAGE_UNAVAILABLE
    assert not outcome.command_started
    assert outcome.stderr.data == b""
    assert outcome.detail is not None
    assert "No such image" not in outcome.detail
    assert "stderr_bytes=13" in outcome.detail
    assert not outcome.cleanup_attempted
    assert len(client.calls) == 1
    assert client.calls[0].arguments[0:2] == ("image", "inspect")


def test_control_plane_error_detail_is_bounded_and_sanitized(tmp_path: Path) -> None:
    unsafe_stderr = b"\x1b[31m" + (b"x" * 1_000) + b"\nsecond line"
    client = FakeDockerClient([_process_result(return_code=1, stderr=unsafe_stderr)])

    outcome = execute_in_local_docker(client, _request(_workspace(tmp_path)))

    assert outcome.detail is not None
    assert "\x1b" not in outcome.detail
    assert "\n" not in outcome.detail
    assert "xxxxxxxx" not in outcome.detail
    assert "stderr_bytes=1017" in outcome.detail
    assert outcome.stdout.data == b""
    assert outcome.stderr.data == b""


@pytest.mark.parametrize(
    "image_result",
    [
        _image_result(volumes={"/data": {}}),
        _image_result(image_os="windows"),
    ],
)
def test_image_metadata_cannot_add_volumes_or_use_another_os(
    tmp_path: Path,
    image_result: BoundedProcessResult,
) -> None:
    client = FakeDockerClient([image_result])

    outcome = execute_in_local_docker(client, _request(_workspace(tmp_path)))

    assert outcome.terminal_reason is DockerTerminalReason.IMAGE_UNAVAILABLE
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "create_result",
    [
        _process_result(stdout=b"malformed-container-id"),
        _process_result(reason=ProcessTerminalReason.TIMED_OUT, return_code=-15),
        _process_result(return_code=1, stderr=b"create rejected"),
    ],
)
def test_create_failure_confirms_generated_name_is_absent_without_removing_unknown_container(
    tmp_path: Path,
    create_result: BoundedProcessResult,
) -> None:
    client = FakeDockerClient([_image_result(), create_result, _process_result()])

    outcome = execute_in_local_docker(client, _request(_workspace(tmp_path)))

    assert outcome.terminal_reason is DockerTerminalReason.CREATE_FAILED
    assert outcome.container_name is not None
    assert outcome.container_id is None
    assert not outcome.command_started
    assert outcome.cleanup_attempted
    assert outcome.cleanup_succeeded
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert _option_value(client.calls[1].arguments, "--name") == outcome.container_name
    assert client.calls[2].arguments[0:2] == ("container", "ls")
    assert client.calls[2].arguments[-2:] == (
        "--filter",
        f"name=^/{CONTAINER_NAME}$",
    )


@pytest.mark.parametrize(
    ("overrides", "mismatch"),
    [
        ({"network": "bridge"}, "network"),
        ({"readonly": False}, "readonly"),
        ({"cap_drop": []}, "cap_drop"),
        ({"security_opt": []}, "no-new-privileges"),
        ({"healthcheck": {"Test": ["CMD", "unsafe"]}}, "healthcheck"),
        ({"privileged": True}, "privileged"),
        ({"mounts": []}, "exactly one bind mount"),
        ({"devices": [{"PathOnHost": "/dev/null"}]}, "devices"),
        ({"volumes_from": ["other:rw"]}, "volumes_from"),
        ({"oom_kill_disable": True}, "oom_kill_disable"),
        ({"cgroupns_mode": "host"}, "cgroupns_mode"),
        ({"id": "f" * 64}, "ownership mismatch for id"),
        ({"image": "sha256:" + ("f" * 64)}, "ownership mismatch for image"),
        ({"labels": {}}, "ownership label mismatch"),
    ],
)
def test_effective_configuration_mismatch_prevents_start_and_forces_cleanup(
    tmp_path: Path,
    overrides: dict[str, object],
    mismatch: str,
) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _configuration_result(request, overrides=overrides),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _ownership_result(),
            _process_result(),
            _process_result(),
        ]
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.attach_terminal_reason is None
    assert not outcome.command_started
    assert outcome.detail is not None
    assert mismatch in outcome.detail
    assert all(call.arguments[0] != "start" for call in client.calls)
    assert any(call.arguments[0] == "rm" for call in client.calls)
    assert client.calls[-1].arguments[0:2] == ("container", "ls")


@pytest.mark.parametrize(
    "environment",
    [
        [
            "HOME=/tmp",
            "LANG=C.UTF-8",
            "LC_ALL=C.UTF-8",
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONUNBUFFERED=1",
            "TMPDIR=/tmp",
            "PYTHONHASHSEED=0",
            "AWS_SECRET_ACCESS_KEY=image-secret",
        ],
        [
            "HOME=/tmp",
            "LANG=C.UTF-8",
            "LC_ALL=C.UTF-8",
            "PATH=/usr/local/bin:/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE=1",
            "PYTHONUNBUFFERED=1",
            "TMPDIR=/tmp",
            "PYTHONHASHSEED=0",
            "PYTHONHASHSEED=1",
        ],
    ],
)
def test_image_added_or_duplicate_environment_prevents_start(
    tmp_path: Path,
    environment: list[str],
) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _configuration_result(request, overrides={"env": environment}),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _ownership_result(),
            _process_result(),
            _process_result(),
        ]
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.detail is not None
    assert "environment" in outcome.detail
    assert "image-secret" not in outcome.detail
    assert not outcome.command_started
    assert all(call.arguments[0] != "start" for call in client.calls)


def test_client_timeout_kills_and_force_removes_container(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    responses: list[BoundedProcessResult | Exception] = [
        _image_result(),
        _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        _configuration_result(request),
        _process_result(
            reason=ProcessTerminalReason.TIMED_OUT,
            return_code=-15,
            stdout=b"partial",
        ),
        _process_result(),
        _state_result(exit_code=137),
        _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        _ownership_result(),
        _process_result(),
        _process_result(),
    ]
    client = FakeDockerClient(responses)

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.TIMED_OUT
    assert outcome.stdout.data == b"partial"
    assert outcome.cleanup_succeeded
    assert client.calls[4].arguments == (
        "kill",
        "--signal",
        "KILL",
        "--",
        CONTAINER_ID,
    )
    assert client.calls[-2].arguments == (
        "rm",
        "--force",
        "--volumes",
        "--",
        CONTAINER_ID,
    )
    assert not client.responses


def test_oom_state_is_distinct_from_test_exit_failure(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    attach = _process_result(return_code=137, stderr=b"Killed")
    client = FakeDockerClient(
        _successful_responses(request, attach=attach, exit_code=137, oom_killed=True)
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.OOM_KILLED
    assert outcome.oom_killed is True
    assert outcome.exit_code == 137
    assert outcome.stderr.data == b"Killed"


def test_nonzero_test_exit_is_exited_only_when_state_proves_command_ran(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        _successful_responses(
            request,
            attach=_process_result(return_code=1, stderr=b"test failure"),
            exit_code=1,
        )
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.EXITED
    assert outcome.command_started
    assert outcome.exit_code == 1


@pytest.mark.parametrize(
    ("state", "detail"),
    [
        (
            _state_result(
                exit_code=0,
                status="created",
                started_at="0001-01-01T00:00:00Z",
                finished_at="0001-01-01T00:00:00Z",
            ),
            "not proven to have started",
        ),
        (_state_result(exit_code=0, error="runtime create failed"), "runtime error"),
        (_state_result(exit_code=0, running=True, status="running"), "remained running"),
    ],
)
def test_unproven_or_nonterminal_state_is_client_error(
    tmp_path: Path,
    state: BoundedProcessResult,
    detail: str,
) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(_successful_responses(request, state=state))

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.detail is not None
    assert detail in outcome.detail


def test_attach_and_state_exit_code_mismatch_is_client_error(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        _successful_responses(
            request,
            attach=_process_result(return_code=1),
            exit_code=2,
        )
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.detail == "container attach and state exit codes disagree"


@pytest.mark.parametrize(
    ("attach", "expected"),
    [
        (
            _process_result(
                reason=ProcessTerminalReason.STDOUT_LIMIT_EXCEEDED,
                return_code=-15,
                stdout=b"x" * 10,
                stdout_truncated=True,
            ),
            DockerTerminalReason.OUTPUT_LIMIT_EXCEEDED,
        ),
        (
            _process_result(
                reason=ProcessTerminalReason.STDERR_LIMIT_EXCEEDED,
                return_code=-15,
                stderr=b"x" * 10,
                stderr_truncated=True,
            ),
            DockerTerminalReason.OUTPUT_LIMIT_EXCEEDED,
        ),
        (
            _process_result(
                reason=ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED,
                return_code=-15,
            ),
            DockerTerminalReason.WORKSPACE_LIMIT_EXCEEDED,
        ),
    ],
)
def test_output_and_storage_limits_kill_then_cleanup(
    tmp_path: Path,
    attach: BoundedProcessResult,
    expected: DockerTerminalReason,
) -> None:
    request = _request(_workspace(tmp_path))
    responses: list[BoundedProcessResult | Exception] = [
        _image_result(),
        _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        _configuration_result(request),
        attach,
        _process_result(),
        _state_result(exit_code=137),
        _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        _ownership_result(),
        _process_result(),
        _process_result(),
    ]
    client = FakeDockerClient(responses)

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is expected
    assert client.calls[4].arguments[0] == "kill"
    assert client.calls[-2].arguments[0] == "rm"
    assert outcome.cleanup_succeeded


def test_cleanup_failure_is_reported_without_hiding_execution_result(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    cleanup = _process_result(return_code=1, stderr=b"daemon unavailable")
    client = FakeDockerClient(
        _successful_responses(
            request,
            cleanup=cleanup,
            absence=_process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        )
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.EXITED
    assert outcome.cleanup_attempted
    assert outcome.cleanup_succeeded is False
    assert outcome.cleanup.reason is DockerCleanupReason.REMOVE_FAILED
    assert outcome.cleanup.detail is not None
    assert "forced container cleanup failed" in outcome.cleanup.detail
    assert "daemon unavailable" not in outcome.cleanup.detail


def test_successful_rm_without_confirmed_absence_is_cleanup_failure(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        _successful_responses(
            request,
            absence=_process_result(stdout=f"{CONTAINER_ID}\n".encode()),
        )
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.EXITED
    assert outcome.cleanup.reason is DockerCleanupReason.STILL_PRESENT
    assert outcome.cleanup.confirmed_absent is False


def test_failed_rm_with_confirmed_absence_is_not_reported_as_an_orphan(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        _successful_responses(request, cleanup=_process_result(return_code=1))
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.EXITED
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert outcome.cleanup.confirmed_absent is True
    assert outcome.cleanup.detail == "container absence confirmed after cleanup client discrepancy"


def test_cleanup_exception_does_not_hide_primary_and_absence_can_still_be_proven(
    tmp_path: Path,
) -> None:
    request = _request(_workspace(tmp_path))
    responses = _successful_responses(request)
    responses[-2] = RuntimeError("secret /host/path")
    client = FakeDockerClient(responses)

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.EXITED
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert outcome.cleanup.confirmed_absent is True
    assert outcome.cleanup.detail is not None
    assert "/host/path" not in outcome.cleanup.detail


def test_attach_adapter_exception_is_typed_and_owned_container_is_cleaned(tmp_path: Path) -> None:
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _configuration_result(request),
            RuntimeError("secret /host/path"),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _ownership_result(),
            _process_result(),
            _process_result(),
        ]
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.command_started is None
    assert outcome.exit_code is None
    assert outcome.oom_killed is None
    assert outcome.attach_terminal_reason is None
    assert outcome.detail == "container attach raised RuntimeError"
    assert outcome.cleanup.confirmed_absent is True


@pytest.mark.parametrize(
    ("state_response", "expected_detail"),
    [
        (_process_result(stdout=b"malformed"), "container state inspection failed"),
        (RuntimeError("secret /host/path"), "container state inspection raised RuntimeError"),
    ],
)
def test_failed_state_inspection_leaves_command_start_unknown(
    tmp_path: Path,
    state_response: BoundedProcessResult | Exception,
    expected_detail: str,
) -> None:
    request = _request(_workspace(tmp_path))
    responses = _successful_responses(request)
    responses[4] = state_response
    client = FakeDockerClient(responses)

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.command_started is None
    assert outcome.exit_code is None
    assert outcome.oom_killed is None
    assert outcome.attach_terminal_reason is ProcessTerminalReason.EXITED
    assert outcome.detail == expected_detail
    assert outcome.cleanup.confirmed_absent is True


def test_cleanup_uses_owned_exact_name_when_create_returns_an_unrelated_id(
    tmp_path: Path,
) -> None:
    unrelated_id = "f" * 64
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=f"{unrelated_id}\n".encode()),
            _configuration_result(request),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _ownership_result(),
            _process_result(),
            _process_result(),
        ]
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.command_started is False
    assert outcome.container_id == CONTAINER_ID
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert client.calls[3].arguments[-2:] == (
        "--filter",
        f"name=^/{CONTAINER_NAME}$",
    )
    assert client.calls[4].arguments[-2:] == ("--", CONTAINER_ID)
    assert client.calls[5].arguments == (
        "rm",
        "--force",
        "--volumes",
        "--",
        CONTAINER_ID,
    )
    assert client.calls[6].arguments[-2:] == ("--filter", f"id={CONTAINER_ID}")
    assert all(unrelated_id not in call.arguments for call in client.calls[3:])


def test_cleanup_does_not_trust_returned_id_when_private_name_is_absent(
    tmp_path: Path,
) -> None:
    unrelated_id = "f" * 64
    request = _request(_workspace(tmp_path))
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=f"{unrelated_id}\n".encode()),
            _configuration_result(request),
            _process_result(),
        ]
    )

    outcome = execute_in_local_docker(client, request)

    assert outcome.terminal_reason is DockerTerminalReason.CLIENT_ERROR
    assert outcome.command_started is False
    assert outcome.container_id is None
    assert outcome.cleanup.reason is DockerCleanupReason.OWNERSHIP_UNVERIFIED
    assert outcome.cleanup.confirmed_absent is None
    assert outcome.cleanup.detail is not None
    assert "private container name was absent" in outcome.cleanup.detail
    assert all(call.arguments[0] not in {"rm", "kill", "start"} for call in client.calls)


def test_cleanup_does_not_choose_between_ambiguous_exact_name_results(
    tmp_path: Path,
) -> None:
    other_id = "f" * 64
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=b"malformed"),
            _process_result(stdout=f"{CONTAINER_ID}\n{other_id}\n".encode()),
        ]
    )

    outcome = execute_in_local_docker(client, _request(_workspace(tmp_path)))

    assert outcome.terminal_reason is DockerTerminalReason.CREATE_FAILED
    assert outcome.container_id is None
    assert outcome.cleanup.reason is DockerCleanupReason.OWNERSHIP_UNVERIFIED
    assert outcome.cleanup.confirmed_absent is None
    assert outcome.cleanup.detail == "container name lookup was ambiguous"
    assert all(call.arguments[0] != "rm" for call in client.calls)


def test_malformed_create_output_never_removes_same_name_without_private_label(
    tmp_path: Path,
) -> None:
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=b"malformed"),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _ownership_result(ownership_token="f" * 32),
        ]
    )

    outcome = execute_in_local_docker(client, _request(_workspace(tmp_path)))

    assert outcome.terminal_reason is DockerTerminalReason.CREATE_FAILED
    assert outcome.cleanup.reason is DockerCleanupReason.OWNERSHIP_UNVERIFIED
    assert outcome.cleanup.confirmed_absent is None
    assert all(call.arguments[0] != "rm" for call in client.calls)


def test_malformed_create_output_discovers_and_removes_exact_labeled_container(
    tmp_path: Path,
) -> None:
    client = FakeDockerClient(
        [
            _image_result(),
            _process_result(stdout=b"malformed"),
            _process_result(stdout=f"{CONTAINER_ID}\n".encode()),
            _ownership_result(),
            _process_result(),
            _process_result(),
        ]
    )

    outcome = execute_in_local_docker(client, _request(_workspace(tmp_path)))

    assert outcome.terminal_reason is DockerTerminalReason.CREATE_FAILED
    assert outcome.container_id == CONTAINER_ID
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert outcome.cleanup.confirmed_absent is True
    assert any(call.arguments[0] == "rm" for call in client.calls)


def test_workspace_permissions_git_and_symlinks_fail_before_docker(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    client = FakeDockerClient([])

    workspace.chmod(0o755)
    with pytest.raises(DockerRequestError, match="group or other"):
        execute_in_local_docker(client, _request(workspace))
    workspace.chmod(0o700)

    (workspace / ".git").mkdir()
    with pytest.raises(DockerRequestError, match=r"must not contain \.git"):
        execute_in_local_docker(client, _request(workspace))
    (workspace / ".git").rmdir()

    real = workspace / "real"
    real.mkdir()
    linked = workspace / "linked"
    linked.symlink_to(real, target_is_directory=True)
    with pytest.raises(DockerRequestError, match="traverses a link"):
        execute_in_local_docker(client, _request(workspace, logical_cwd="linked"))

    workspace_link = tmp_path / "workspace-link"
    workspace_link.symlink_to(workspace, target_is_directory=True)
    with pytest.raises(DockerRequestError, match="real directory"):
        execute_in_local_docker(client, _request(workspace_link))

    assert not client.calls


@pytest.mark.parametrize(("uid", "gid"), [(0, 1000), (1000, 0), (-1, 1000)])
def test_container_identity_must_be_non_root(tmp_path: Path, uid: int, gid: int) -> None:
    with pytest.raises(DockerRequestError, match="positive numeric ID"):
        _request(_workspace(tmp_path), uid=uid, gid=gid)


def test_workspace_storage_and_memory_backed_allocations_have_distinct_scopes(
    tmp_path: Path,
) -> None:
    limits = _sandbox_limits().model_copy(
        update={"writable_storage_bytes": 512 * 1024},
    )

    request = _request(
        _workspace(tmp_path),
        limits=limits,
        tmpfs_bytes=1024 * 1024,
    )

    assert request.limits.writable_storage_scope == "workspace_tree"
    assert request.limits.writable_storage_bytes == 512 * 1024
    assert request.tmpfs_bytes == 1024 * 1024
    assert request.shm_bytes == 1024 * 1024

    large_tmpfs = _request(request.workspace, tmpfs_bytes=128 * 1024 * 1024)
    assert large_tmpfs.shm_bytes == 64 * 1024 * 1024

    too_large = limits.model_copy(update={"memory_bytes": 512 * 1024})
    with pytest.raises(DockerRequestError, match="memory limit"):
        _request(request.workspace, limits=too_large, tmpfs_bytes=1024 * 1024)


def test_request_requires_digest_pin_and_safe_logical_cwd(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    with pytest.raises(DockerRequestError, match="pinned by sha256"):
        _request(workspace, image="registry.example/patchproof-python:latest")
    with pytest.raises(DockerRequestError, match="override image CMD"):
        _request(workspace, argv=("python",))
    with pytest.raises(DockerRequestError, match="not allowlisted"):
        _request(workspace, environment=(("API_TOKEN", "secret"),))
    with pytest.raises(DockerRequestError, match="control character"):
        _request(workspace, environment=(("TZ", "UTC\nINJECTED=1"),))

    client = FakeDockerClient([])
    with pytest.raises(DockerRequestError, match="parent traversal"):
        execute_in_local_docker(client, _request(workspace, logical_cwd="../outside"))
    assert not client.calls


@pytest.mark.parametrize(
    "image",
    [
        "--platform=linux@sha256:" + ("a" * 64),
        "-x@sha256:" + ("a" * 64),
        "https://registry.example/image@sha256:" + ("a" * 64),
        "/absolute/image@sha256:" + ("a" * 64),
        "Registry.example/image@sha256:" + ("a" * 64),
        "registry.example:99999/image@sha256:" + ("a" * 64),
        "registry.example/image@@sha256:" + ("a" * 64),
        "registry.example/image\x00@sha256:" + ("a" * 64),
        ("a" * 513) + "@sha256:" + ("a" * 64),
    ],
)
def test_image_reference_rejects_option_url_control_and_invalid_oci_forms(
    tmp_path: Path,
    image: str,
) -> None:
    with pytest.raises(DockerRequestError, match=r"image|registry port"):
        _request(_workspace(tmp_path), image=image)


@pytest.mark.parametrize(
    "image",
    [
        "python@sha256:" + ("a" * 64),
        "ghcr.io/patchproof/python:3.12@sha256:" + ("a" * 64),
        "localhost:5000/team/python@sha256:" + ("a" * 64),
    ],
)
def test_conservative_digest_image_reference_accepts_named_forms(
    tmp_path: Path,
    image: str,
) -> None:
    assert _request(_workspace(tmp_path), image=image).image == image


def test_container_identity_must_match_control_plane_identity(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    request = _request(workspace, uid=os.geteuid() + 1)

    with pytest.raises(DockerRequestError, match="must equal the non-root control-plane"):
        execute_in_local_docker(FakeDockerClient([]), request)


def test_local_client_requires_explicit_unix_endpoint_and_isolated_config(tmp_path: Path) -> None:
    config = tmp_path / "docker-config"
    config.mkdir(mode=0o700)
    config.chmod(0o700)

    with pytest.raises(DockerRequestError, match="only explicit DOCKER_HOST"):
        LocalDockerClient(
            executable=Path("/usr/bin/docker"),
            control_cwd=tmp_path,
            environment=(("DOCKER_HOST", "unix:///var/run/docker.sock"),),
        )

    with pytest.raises(DockerRequestError, match="absolute local Unix socket"):
        LocalDockerClient(
            executable=Path("/usr/bin/docker"),
            control_cwd=tmp_path,
            environment=(
                ("DOCKER_HOST", "tcp://127.0.0.1:2375"),
                ("DOCKER_CONFIG", os.fspath(config)),
            ),
        )


@pytest.mark.skipif(os.name != "posix", reason="Unix-domain socket semantics required")
def test_local_client_revalidates_paths_and_passes_an_exact_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    executable = tmp_path / "docker"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    config = tmp_path / "docker-config"
    config.mkdir(mode=0o700)
    config.chmod(0o700)
    socket_path = tmp_path / "docker.sock"
    captured_environment: dict[str, str] = {}

    def fake_run(
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        limits: BoundedProcessLimits,
        stdin: bytes | None = None,
    ) -> BoundedProcessResult:
        del argv, cwd, limits, stdin
        captured_environment.update(env)
        return _process_result(stdout=b"27.0.0\n")

    monkeypatch.setenv("DOCKER_CONTEXT", "remote-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://credential@example.invalid")
    monkeypatch.setattr("patchproof.sandbox.docker._validate_unix_socket", lambda _path: (1, 2))
    monkeypatch.setattr("patchproof.sandbox.docker.run_trusted_process", fake_run)
    client = LocalDockerClient(
        executable=executable,
        control_cwd=tmp_path,
        environment=(
            ("DOCKER_HOST", f"unix://{socket_path}"),
            ("DOCKER_CONFIG", os.fspath(config)),
        ),
    )

    client.invoke(("version",), limits=BoundedProcessLimits(1, 100, 100))

    assert captured_environment == {
        "DOCKER_HOST": f"unix://{socket_path}",
        "DOCKER_CONFIG": os.fspath(config),
    }
    (config / "config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(DockerRequestError, match="must be empty"):
        client.invoke(("version",), limits=BoundedProcessLimits(1, 100, 100))


@pytest.mark.skipif(os.name != "posix", reason="Unix-domain socket semantics required")
def test_local_client_rejects_config_written_during_one_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    executable = tmp_path / "docker"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    config = tmp_path / "docker-config"
    config.mkdir(mode=0o700)
    config.chmod(0o700)
    socket_path = tmp_path / "docker.sock"

    def fake_run(*_args: object, **_kwargs: object) -> BoundedProcessResult:
        (config / "config.json").write_text("{}", encoding="utf-8")
        return _process_result(stdout=b"27.0.0\n")

    monkeypatch.setattr("patchproof.sandbox.docker._validate_unix_socket", lambda _path: (1, 2))
    monkeypatch.setattr("patchproof.sandbox.docker.run_trusted_process", fake_run)
    client = LocalDockerClient(
        executable=executable,
        control_cwd=tmp_path,
        environment=(
            ("DOCKER_HOST", f"unix://{socket_path}"),
            ("DOCKER_CONFIG", os.fspath(config)),
        ),
    )

    with pytest.raises(DockerRequestError, match="must be empty"):
        client.invoke(("version",), limits=BoundedProcessLimits(1, 100, 100))


@pytest.mark.skipif(os.name != "posix", reason="Unix-domain socket semantics required")
def test_local_client_rejects_executable_content_change_during_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    executable = tmp_path / "docker"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    config = tmp_path / "docker-config"
    config.mkdir(mode=0o700)
    config.chmod(0o700)
    socket_path = tmp_path / "docker.sock"

    def fake_run(*_args: object, **_kwargs: object) -> BoundedProcessResult:
        executable.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        return _process_result(stdout=b"27.0.0\n")

    monkeypatch.setattr("patchproof.sandbox.docker._validate_unix_socket", lambda _path: (1, 2))
    monkeypatch.setattr("patchproof.sandbox.docker.run_trusted_process", fake_run)
    client = LocalDockerClient(
        executable=executable,
        control_cwd=tmp_path,
        environment=(
            ("DOCKER_HOST", f"unix://{socket_path}"),
            ("DOCKER_CONFIG", os.fspath(config)),
        ),
    )

    with pytest.raises(DockerRequestError, match="identity or contents changed"):
        client.invoke(("version",), limits=BoundedProcessLimits(1, 100, 100))


@pytest.mark.skipif(os.name != "posix", reason="Unix-domain socket semantics required")
def test_local_client_revalidates_after_a_runner_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    executable = tmp_path / "docker"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    config = tmp_path / "docker-config"
    config.mkdir(mode=0o700)
    config.chmod(0o700)
    socket_path = tmp_path / "docker.sock"

    def fake_run(*_args: object, **_kwargs: object) -> BoundedProcessResult:
        executable.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        raise RuntimeError("simulated runner failure")

    monkeypatch.setattr("patchproof.sandbox.docker._validate_unix_socket", lambda _path: (1, 2))
    monkeypatch.setattr("patchproof.sandbox.docker.run_trusted_process", fake_run)
    client = LocalDockerClient(
        executable=executable,
        control_cwd=tmp_path,
        environment=(
            ("DOCKER_HOST", f"unix://{socket_path}"),
            ("DOCKER_CONFIG", os.fspath(config)),
        ),
    )

    with pytest.raises(DockerRequestError, match="identity or contents changed"):
        client.invoke(("version",), limits=BoundedProcessLimits(1, 100, 100))


@pytest.mark.skipif(os.name != "posix", reason="Unix-domain socket semantics required")
def test_local_client_rejects_socket_identity_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path.chmod(0o700)
    executable = tmp_path / "docker"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    config = tmp_path / "docker-config"
    config.mkdir(mode=0o700)
    config.chmod(0o700)
    socket_path = tmp_path / "docker.sock"
    identities = iter(((1, 2), (3, 4)))
    monkeypatch.setattr(
        "patchproof.sandbox.docker._validate_unix_socket",
        lambda _path: next(identities),
    )
    client = LocalDockerClient(
        executable=executable,
        control_cwd=tmp_path,
        environment=(
            ("DOCKER_HOST", f"unix://{socket_path}"),
            ("DOCKER_CONFIG", os.fspath(config)),
        ),
    )

    with pytest.raises(DockerRequestError, match="identity changed"):
        client.invoke(("version",), limits=BoundedProcessLimits(1, 100, 100))


def test_unsupported_host_fails_before_client_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeDockerClient([])
    monkeypatch.setattr("patchproof.sandbox.docker.sys.platform", "win32")

    with pytest.raises(DockerRequestError, match="only on Linux and macOS"):
        execute_in_local_docker(client, _request(_workspace(tmp_path)))
    assert not client.calls


def test_root_control_plane_fails_before_client_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeDockerClient([])
    request = _request(_workspace(tmp_path))
    monkeypatch.setattr("patchproof.sandbox.docker.os.geteuid", lambda: 0)

    with pytest.raises(DockerRequestError, match="refuses a root control-plane"):
        execute_in_local_docker(client, request)
    assert not client.calls


def test_raw_docker_outcomes_reject_contradictory_cleanup_and_start_evidence() -> None:
    with pytest.raises(ValueError, match="confirmed cleanup"):
        DockerCleanupOutcome(
            reason=DockerCleanupReason.CONFIRMED_ABSENT,
            attempted=True,
            confirmed_absent=False,
        )

    cleanup = DockerCleanupOutcome(
        reason=DockerCleanupReason.CONFIRMED_ABSENT,
        attempted=True,
        confirmed_absent=True,
    )
    with pytest.raises(ValueError, match="start evidence"):
        DockerExecutionOutcome(
            terminal_reason=DockerTerminalReason.EXITED,
            image_id=IMAGE_ID,
            container_name=CONTAINER_NAME,
            container_id=CONTAINER_ID,
            command_started=False,
            exit_code=0,
            oom_killed=False,
            stdout=_stream(),
            stderr=_stream(),
            attach_terminal_reason=None,
            cleanup=cleanup,
            capability_limitations=LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
        )

    with pytest.raises(ValueError, match="complete ordered"):
        DockerExecutionOutcome(
            terminal_reason=DockerTerminalReason.EXITED,
            image_id=IMAGE_ID,
            container_name=CONTAINER_NAME,
            container_id=CONTAINER_ID,
            command_started=True,
            exit_code=0,
            oom_killed=False,
            stdout=_stream(),
            stderr=_stream(),
            attach_terminal_reason=ProcessTerminalReason.EXITED,
            cleanup=cleanup,
            capability_limitations=(DockerCapabilityLimitation.WRITABLE_STORAGE_POLLING,),
        )
