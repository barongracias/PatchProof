"""Opt-in adversarial checks against an explicitly configured local Docker daemon.

These tests never pull. Opt in with all three variables below and a locally present fixture image
whose digest-pinned config has no ENV entries beyond values PatchProof explicitly overrides:

* ``PP_LIVE_DOCKER_IMAGE``
* ``PP_LIVE_DOCKER_EXECUTABLE``
* ``PP_LIVE_DOCKER_SOCKET``

Once the image variable opts in, missing or invalid remaining prerequisites fail rather than skip.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from patchproof.sandbox.docker import (
    DockerCapabilityLimitation,
    DockerCleanupReason,
    DockerExecutionRequest,
    DockerRequestError,
    DockerTerminalReason,
    LocalDockerClient,
    execute_in_local_docker,
    validate_digest_pinned_image_reference,
)
from patchproof.sandbox.models import NetworkPolicy, SandboxLimits

pytestmark = [pytest.mark.integration, pytest.mark.live_docker]


@dataclass(frozen=True, slots=True)
class _LiveDocker:
    image: str
    executable: Path
    socket: Path


@pytest.fixture(scope="module")
def live_docker() -> _LiveDocker:
    image = os.environ.get("PP_LIVE_DOCKER_IMAGE")
    if image is None:
        pytest.skip("set PP_LIVE_DOCKER_IMAGE to opt in; live Docker is not measured")

    executable_value = os.environ.get("PP_LIVE_DOCKER_EXECUTABLE")
    socket_value = os.environ.get("PP_LIVE_DOCKER_SOCKET")
    if not executable_value or not socket_value:
        pytest.fail(
            "live Docker opt-in requires PP_LIVE_DOCKER_EXECUTABLE and PP_LIVE_DOCKER_SOCKET"
        )
    try:
        validate_digest_pinned_image_reference(image)
    except DockerRequestError as error:
        pytest.fail(f"live Docker image is not a safe digest-pinned named reference: {error}")
    if os.geteuid() == 0:
        pytest.fail("live Docker tests require a non-root control-plane user")
    return _LiveDocker(
        image=image,
        executable=Path(executable_value).expanduser(),
        socket=Path(socket_value).expanduser(),
    )


def _client(tmp_path: Path, live: _LiveDocker) -> LocalDockerClient:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    config = runtime / "docker-config"
    config.mkdir(mode=0o700)
    config.chmod(0o700)
    return LocalDockerClient(
        executable=live.executable,
        control_cwd=runtime,
        environment=(
            ("DOCKER_HOST", f"unix://{live.socket}"),
            ("DOCKER_CONFIG", os.fspath(config)),
        ),
    )


def _workspace(tmp_path: Path, name: str) -> Path:
    workspace = tmp_path / name
    workspace.mkdir(mode=0o700)
    workspace.chmod(0o700)
    (workspace / "project").mkdir()
    return workspace


def _limits(*, timeout_ms: int = 10_000) -> SandboxLimits:
    return SandboxLimits(
        cpu_millicores=1_000,
        memory_bytes=256 * 1024**2,
        swap_bytes=0,
        process_limit=64,
        open_file_limit=256,
        writable_storage_bytes=32 * 1024**2,
        stdout_max_bytes=32 * 1024,
        stderr_max_bytes=32 * 1024,
        timeout_ms=timeout_ms,
        network_policy=NetworkPolicy.NONE,
    )


def _request(
    live: _LiveDocker,
    workspace: Path,
    argv: tuple[str, ...],
    *,
    timeout_ms: int = 10_000,
) -> DockerExecutionRequest:
    return DockerExecutionRequest(
        image=live.image,
        argv=argv,
        workspace=workspace,
        logical_cwd="project",
        uid=os.geteuid(),
        gid=os.getegid(),
        limits=_limits(timeout_ms=timeout_ms),
        tmpfs_bytes=8 * 1024**2,
        environment=(("PYTHONHASHSEED", "0"), ("TZ", "UTC")),
    )


def test_live_docker_enforces_restrictions_and_confirms_no_orphan(
    tmp_path: Path,
    live_docker: _LiveDocker,
) -> None:
    workspace = _workspace(tmp_path, "success-workspace")
    probe = """
import json
import os
import pathlib
import socket

root_write_denied = False
try:
    pathlib.Path('/patchproof-root-write').write_text('unsafe')
except OSError:
    root_write_denied = True

network_denied = False
connection = socket.socket()
connection.settimeout(0.25)
try:
    connection.connect(('192.0.2.1', 9))
except OSError:
    network_denied = True
finally:
    connection.close()

pathlib.Path('workspace-write.txt').write_text('ok')
pathlib.Path('/tmp/tmpfs-write.txt').write_text('ok')
print(json.dumps({
    'cwd': os.getcwd(),
    'uid': os.geteuid(),
    'gid': os.getegid(),
    'root_write_denied': root_write_denied,
    'network_denied': network_denied,
    'forbidden_env': sorted(
        name for name in ('AWS_SECRET_ACCESS_KEY', 'DOCKER_HOST', 'HTTPS_PROXY')
        if name in os.environ
    ),
}, sort_keys=True))
"""

    outcome = execute_in_local_docker(
        _client(tmp_path, live_docker),
        _request(live_docker, workspace, ("python", "-c", probe)),
    )

    assert outcome.terminal_reason is DockerTerminalReason.EXITED, outcome.detail
    assert outcome.exit_code == 0
    assert outcome.command_started
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert outcome.cleanup.confirmed_absent is True
    assert outcome.stderr.data == b""
    payload = json.loads(outcome.stdout.data)
    assert payload == {
        "cwd": "/workspace/project",
        "forbidden_env": [],
        "gid": os.getegid(),
        "network_denied": True,
        "root_write_denied": True,
        "uid": os.geteuid(),
    }
    assert (workspace / "project" / "workspace-write.txt").read_text() == "ok"
    assert outcome.capability_limitations == (
        DockerCapabilityLimitation.OUTPUT_LIMIT_HOST_OBSERVED,
        DockerCapabilityLimitation.WRITABLE_STORAGE_POLLING,
        DockerCapabilityLimitation.DAEMON_RESOURCE_FEATURES_NOT_PREFLIGHTED,
        DockerCapabilityLimitation.HOSTILE_CODE_BOUNDARY_INCOMPLETE,
    )


def test_live_docker_timeout_force_removes_exact_owned_container(
    tmp_path: Path,
    live_docker: _LiveDocker,
) -> None:
    workspace = _workspace(tmp_path, "timeout-workspace")

    outcome = execute_in_local_docker(
        _client(tmp_path, live_docker),
        _request(
            live_docker,
            workspace,
            ("python", "-c", "import time; time.sleep(30)"),
            timeout_ms=250,
        ),
    )

    assert outcome.terminal_reason is DockerTerminalReason.TIMED_OUT, outcome.detail
    assert outcome.command_started
    assert outcome.cleanup.reason is DockerCleanupReason.CONFIRMED_ABSENT
    assert outcome.cleanup.confirmed_absent is True
