"""Small local-Docker execution core for disposable PatchProof workspaces.

Only the trusted Docker CLI runs on the host. Repository and test commands are passed as an
argument vector to a digest-pinned trusted image and execute only inside the container.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Protocol, TypeGuard

from patchproof.sandbox.filesystem import (
    TrustedExecutableError,
    TrustedExecutableIdentity,
    inspect_trusted_executable,
    require_unchanged_trusted_executable,
)
from patchproof.sandbox.image_reference import (
    ImageReferenceError,
)
from patchproof.sandbox.image_reference import (
    validate_digest_pinned_image_reference as _validate_digest_pinned_image_reference,
)
from patchproof.sandbox.models import NetworkPolicy, SandboxLimits
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    BoundedProcessResult,
    CapturedStream,
    DirectorySizeLimit,
    ProcessTerminalReason,
    run_trusted_process,
)

_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_CONTAINER_ID = re.compile(r"^[0-9a-f]{64}$")
_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CONTROL_OUTPUT_LIMIT = 64 * 1024
_CONTROL_TIMEOUT_SECONDS = 10.0
_MAX_SHM_BYTES = 64 * 1024 * 1024
_MAX_DETAIL_CHARACTERS = 500
_CONTAINER_WORKSPACE = "/workspace"
_CONTAINER_NAME = re.compile(r"^patchproof-[0-9a-f]{32}$")
_OWNERSHIP_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_OWNERSHIP_LABEL = "dev.patchproof.execution"
_IMAGE_INSPECT_FORMAT = '{"id":{{json .Id}},"os":{{json .Os}},"volumes":{{json .Config.Volumes}}}'
_OWNERSHIP_INSPECT_FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
    '"labels":{{json .Config.Labels}}}'
)
_BASE_CONTAINER_ENVIRONMENT = (
    ("HOME", "/tmp"),
    ("LANG", "C.UTF-8"),
    ("LC_ALL", "C.UTF-8"),
    ("PATH", "/usr/local/bin:/usr/bin:/bin"),
    ("PYTHONDONTWRITEBYTECODE", "1"),
    ("PYTHONUNBUFFERED", "1"),
    ("TMPDIR", "/tmp"),
)
_RESERVED_CONTAINER_ENVIRONMENT = frozenset(name for name, _ in _BASE_CONTAINER_ENVIRONMENT)
_ALLOWED_EXTRA_ENVIRONMENT = frozenset({"PYTHONHASHSEED", "TZ"})
_CONTAINER_INSPECT_FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
    '"labels":{{json .Config.Labels}},'
    '"user":{{json .Config.User}},"workdir":{{json .Config.WorkingDir}},'
    '"entrypoint":{{json .Config.Entrypoint}},"cmd":{{json .Config.Cmd}},'
    '"env":{{json .Config.Env}},"healthcheck":{{json .Config.Healthcheck}},'
    '"readonly":{{json .HostConfig.ReadonlyRootfs}},'
    '"network":{{json .HostConfig.NetworkMode}},"cap_add":{{json .HostConfig.CapAdd}},'
    '"cap_drop":{{json .HostConfig.CapDrop}},'
    '"security_opt":{{json .HostConfig.SecurityOpt}},'
    '"privileged":{{json .HostConfig.Privileged}},'
    '"pids":{{json .HostConfig.PidsLimit}},"memory":{{json .HostConfig.Memory}},'
    '"memory_swap":{{json .HostConfig.MemorySwap}},'
    '"memory_swappiness":{{json .HostConfig.MemorySwappiness}},'
    '"oom_kill_disable":{{json .HostConfig.OomKillDisable}},'
    '"nano_cpus":{{json .HostConfig.NanoCpus}},'
    '"ulimits":{{json .HostConfig.Ulimits}},"tmpfs":{{json .HostConfig.Tmpfs}},'
    '"shm_size":{{json .HostConfig.ShmSize}},"mounts":{{json .HostConfig.Mounts}},'
    '"binds":{{json .HostConfig.Binds}},"volumes_from":{{json .HostConfig.VolumesFrom}},'
    '"links":{{json .HostConfig.Links}},"devices":{{json .HostConfig.Devices}},'
    '"device_requests":{{json .HostConfig.DeviceRequests}},'
    '"restart":{{json .HostConfig.RestartPolicy}},'
    '"log_config":{{json .HostConfig.LogConfig}},"pid_mode":{{json .HostConfig.PidMode}},'
    '"ipc_mode":{{json .HostConfig.IpcMode}},'
    '"cgroupns_mode":{{json .HostConfig.CgroupnsMode}},'
    '"auto_remove":{{json .HostConfig.AutoRemove}},'
    '"publish_all":{{json .HostConfig.PublishAllPorts}},'
    '"port_bindings":{{json .HostConfig.PortBindings}},"init":{{json .HostConfig.Init}}}'
)
_CONTAINER_STATE_FORMAT = "{{json .State}}"
_ZERO_DOCKER_TIMESTAMP = "0001-01-01T00:00:00Z"
_DOCKER_TIMESTAMP = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?Z$"
)
_TERMINAL_CONTAINER_STATUSES = frozenset({"exited", "dead"})
_KNOWN_CONTAINER_STATUSES = frozenset(
    {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
)


class DockerRequestError(ValueError):
    """Raised when a Docker execution request cannot satisfy the sandbox contract."""


def derive_writable_shm_bytes(tmpfs_bytes: int) -> int:
    """Derive Docker's bounded writable ``/dev/shm`` allocation."""

    if isinstance(tmpfs_bytes, bool) or not isinstance(tmpfs_bytes, int) or tmpfs_bytes <= 0:
        raise DockerRequestError("tmpfs size must be a positive integer")
    return min(tmpfs_bytes, _MAX_SHM_BYTES)


class DockerTerminalReason(StrEnum):
    """Primary terminal classification for one container invocation."""

    IMAGE_UNAVAILABLE = "image_unavailable"
    CREATE_FAILED = "create_failed"
    EXITED = "exited"
    TIMED_OUT = "timed_out"
    OOM_KILLED = "oom_killed"
    OUTPUT_LIMIT_EXCEEDED = "output_limit_exceeded"
    WORKSPACE_LIMIT_EXCEEDED = "workspace_limit_exceeded"
    WORKSPACE_MONITOR_ERROR = "workspace_monitor_error"
    CLIENT_ERROR = "client_error"


class DockerCleanupReason(StrEnum):
    """Typed result of exact owned-container cleanup."""

    NOT_REQUIRED = "not_required"
    CONFIRMED_ABSENT = "confirmed_absent"
    OWNERSHIP_UNVERIFIED = "ownership_unverified"
    REMOVE_FAILED = "remove_failed"
    ABSENCE_CHECK_FAILED = "absence_check_failed"
    STILL_PRESENT = "still_present"
    CLIENT_EXCEPTION = "client_exception"


class DockerCapabilityLimitation(StrEnum):
    """Stable limitations that callers must retain with local-Docker evidence."""

    OUTPUT_LIMIT_HOST_OBSERVED = "output_limit_host_observed_overshoot_possible"
    WRITABLE_STORAGE_POLLING = "writable_storage_polling_overshoot_possible"
    DAEMON_RESOURCE_FEATURES_NOT_PREFLIGHTED = "docker_resource_features_not_preflighted"
    HOSTILE_CODE_BOUNDARY_INCOMPLETE = "docker_hostile_code_boundary_incomplete"


LOCAL_DOCKER_CAPABILITY_LIMITATIONS: tuple[DockerCapabilityLimitation, ...] = (
    DockerCapabilityLimitation.OUTPUT_LIMIT_HOST_OBSERVED,
    DockerCapabilityLimitation.WRITABLE_STORAGE_POLLING,
    DockerCapabilityLimitation.DAEMON_RESOURCE_FEATURES_NOT_PREFLIGHTED,
    DockerCapabilityLimitation.HOSTILE_CODE_BOUNDARY_INCOMPLETE,
)


class DockerClient(Protocol):
    """Narrow host-Docker adapter used by the execution core."""

    def invoke(
        self,
        arguments: tuple[str, ...],
        *,
        limits: BoundedProcessLimits,
    ) -> BoundedProcessResult:
        """Invoke the trusted Docker client with bounded host-side observation."""


@dataclass(frozen=True, slots=True)
class LocalDockerClient:
    """Docker CLI adapter backed by the trusted bounded-process primitive."""

    executable: Path
    control_cwd: Path
    environment: tuple[tuple[str, str], ...]
    _executable_identity: TrustedExecutableIdentity = field(init=False, repr=False)
    _control_cwd_identity: tuple[int, int] = field(init=False, repr=False)
    _socket_identity: tuple[int, int] = field(init=False, repr=False)
    _config_identity: tuple[int, int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.executable.is_absolute():
            raise DockerRequestError("Docker executable path must be absolute")
        if not self.control_cwd.is_absolute():
            raise DockerRequestError("Docker control working directory must be absolute")
        environment = dict(self.environment)
        if len(environment) != len(self.environment):
            raise DockerRequestError("Docker client environment names must be unique")
        _validate_environment(environment)
        socket_path, config_path = _validate_local_docker_environment(environment)
        try:
            executable_identity = inspect_trusted_executable(self.executable)
        except TrustedExecutableError as error:
            raise DockerRequestError(
                "Docker executable does not satisfy the trusted-file policy"
            ) from error
        object.__setattr__(self, "_executable_identity", executable_identity)
        object.__setattr__(
            self,
            "_control_cwd_identity",
            _validate_owner_directory(self.control_cwd, label="Docker control directory"),
        )
        object.__setattr__(self, "_socket_identity", _validate_unix_socket(socket_path))
        object.__setattr__(
            self,
            "_config_identity",
            _validate_empty_docker_config(config_path),
        )

    def invoke(
        self,
        arguments: tuple[str, ...],
        *,
        limits: BoundedProcessLimits,
    ) -> BoundedProcessResult:
        """Run one Docker CLI command without inheriting the host environment."""

        environment = dict(self.environment)
        socket_path, config_path = _validate_local_docker_environment(environment)
        self._require_unchanged_client_state(socket_path, config_path)
        try:
            return run_trusted_process(
                (os.fspath(self.executable), *arguments),
                cwd=self.control_cwd,
                env=environment,
                limits=limits,
            )
        finally:
            self._require_unchanged_client_state(socket_path, config_path)

    def _require_unchanged_client_state(self, socket_path: Path, config_path: Path) -> None:
        """Revalidate every trusted host-side Docker control input."""

        self._require_unchanged_executable()
        _require_unchanged_identity(
            "Docker control directory",
            self._control_cwd_identity,
            _validate_owner_directory(self.control_cwd, label="Docker control directory"),
        )
        _require_unchanged_identity(
            "Docker Unix socket",
            self._socket_identity,
            _validate_unix_socket(socket_path),
        )
        _require_unchanged_identity(
            "Docker config directory",
            self._config_identity,
            _validate_empty_docker_config(config_path),
        )

    def _require_unchanged_executable(self) -> None:
        try:
            require_unchanged_trusted_executable(
                self.executable,
                self._executable_identity,
            )
        except TrustedExecutableError as error:
            raise DockerRequestError(
                "Docker executable identity or contents changed after client construction"
            ) from error


@dataclass(frozen=True, slots=True)
class DockerExecutionRequest:
    """Validated inputs needed to create one constrained local container."""

    image: str
    argv: tuple[str, ...]
    workspace: Path
    logical_cwd: str
    uid: int
    gid: int
    limits: SandboxLimits
    tmpfs_bytes: int
    environment: tuple[tuple[str, str], ...] = ()

    @property
    def shm_bytes(self) -> int:
        """Return the explicit writable ``/dev/shm`` allocation."""

        return derive_writable_shm_bytes(self.tmpfs_bytes)

    def __post_init__(self) -> None:
        validate_digest_pinned_image_reference(self.image)
        if len(self.argv) < 2 or not self.argv[0]:
            raise DockerRequestError(
                "container argv requires an executable and at least one argument "
                "to override image CMD"
            )
        if any(not isinstance(argument, str) or "\0" in argument for argument in self.argv):
            raise DockerRequestError("container argv must contain NUL-free strings")
        if not isinstance(self.workspace, Path) or not self.workspace.is_absolute():
            raise DockerRequestError("workspace must be an absolute pathlib.Path")
        workspace_text = os.fspath(self.workspace)
        if "," in workspace_text or _contains_control_character(workspace_text):
            raise DockerRequestError("workspace path cannot be represented safely as a bind mount")
        if isinstance(self.uid, bool) or not isinstance(self.uid, int) or self.uid <= 0:
            raise DockerRequestError("container UID must be a positive numeric ID")
        if isinstance(self.gid, bool) or not isinstance(self.gid, int) or self.gid <= 0:
            raise DockerRequestError("container GID must be a positive numeric ID")
        if not isinstance(self.tmpfs_bytes, int) or isinstance(self.tmpfs_bytes, bool):
            raise DockerRequestError("tmpfs size must be a positive integer")
        if self.tmpfs_bytes <= 0:
            raise DockerRequestError("tmpfs size must be a positive integer")
        if self.tmpfs_bytes > self.limits.memory_bytes:
            raise DockerRequestError("tmpfs size cannot exceed the memory limit")
        if self.limits.swap_bytes != 0:
            raise DockerRequestError("Docker execution requires a zero additional-swap policy")
        if self.limits.network_policy is not NetworkPolicy.NONE:
            raise DockerRequestError("Docker execution requires network policy 'none'")

        environment = dict(self.environment)
        if len(environment) != len(self.environment):
            raise DockerRequestError("container environment names must be unique")
        if _RESERVED_CONTAINER_ENVIRONMENT.intersection(environment):
            raise DockerRequestError("container environment cannot override sandbox-owned names")
        unsupported_names = set(environment).difference(_ALLOWED_EXTRA_ENVIRONMENT)
        if unsupported_names:
            joined_names = ", ".join(sorted(unsupported_names))
            raise DockerRequestError(
                f"container environment name is not allowlisted: {joined_names}"
            )
        _validate_environment(environment)


@dataclass(frozen=True, slots=True)
class DockerCleanupOutcome:
    """Cleanup evidence kept separate from the primary execution classification."""

    reason: DockerCleanupReason
    attempted: bool
    confirmed_absent: bool | None
    container_id: str | None = None
    detail: str | None = None

    def __post_init__(self) -> None:
        _validate_persistable_detail(self.detail, label="Docker cleanup detail")
        if self.container_id is not None and _CONTAINER_ID.fullmatch(self.container_id) is None:
            raise ValueError("cleanup container ID is invalid")
        if self.reason is DockerCleanupReason.NOT_REQUIRED:
            if self.attempted or self.confirmed_absent is False or self.container_id is not None:
                raise ValueError("cleanup marked not required contains contradictory evidence")
        elif self.reason is DockerCleanupReason.CONFIRMED_ABSENT:
            if not self.attempted or self.confirmed_absent is not True:
                raise ValueError("confirmed cleanup requires an attempted absence check")
        elif not self.attempted or self.confirmed_absent is True:
            raise ValueError("unverified cleanup contains contradictory absence evidence")


@dataclass(frozen=True, slots=True)
class DockerExecutionOutcome:
    """Immutable raw result of a local Docker lifecycle.

    Directory and output ceilings are host-observed polling controls, not instantaneous kernel
    quotas. Their stable limitations are explicit so a higher-level policy cannot silently treat
    them as hard containment guarantees.
    """

    terminal_reason: DockerTerminalReason
    image_id: str | None
    container_name: str | None
    container_id: str | None
    command_started: bool | None
    exit_code: int | None
    oom_killed: bool | None
    stdout: CapturedStream
    stderr: CapturedStream
    attach_terminal_reason: ProcessTerminalReason | None
    cleanup: DockerCleanupOutcome
    capability_limitations: tuple[DockerCapabilityLimitation, ...]
    detail: str | None = None

    def __post_init__(self) -> None:
        _validate_persistable_detail(self.detail, label="Docker execution detail")
        if self.image_id is not None and _IMAGE_ID.fullmatch(self.image_id) is None:
            raise ValueError("Docker outcome image ID is invalid")
        if (
            self.container_name is not None
            and _CONTAINER_NAME.fullmatch(self.container_name) is None
        ):
            raise ValueError("Docker outcome container name is invalid")
        if self.container_id is not None and _CONTAINER_ID.fullmatch(self.container_id) is None:
            raise ValueError("Docker outcome container ID is invalid")
        if self.container_id is not None and self.container_name is None:
            raise ValueError("Docker outcome container ID requires a container name")
        if self.container_name is not None and self.image_id is None:
            raise ValueError("Docker outcome container creation requires an inspected image")
        if (
            self.container_name is None
            and self.cleanup.reason is not DockerCleanupReason.NOT_REQUIRED
        ):
            raise ValueError("pre-create Docker outcomes cannot require container cleanup")
        if (
            self.container_name is not None
            and self.cleanup.reason is DockerCleanupReason.NOT_REQUIRED
        ):
            raise ValueError("post-create Docker outcomes require cleanup evidence")
        if (
            self.container_id is not None
            and self.cleanup.container_id is not None
            and self.container_id != self.cleanup.container_id
        ):
            raise ValueError("Docker execution and cleanup container IDs disagree")
        if self.command_started is True:
            if self.container_id is None or self.attach_terminal_reason is None:
                raise ValueError("started Docker commands require container and attach evidence")
        elif self.command_started is None:
            if self.terminal_reason is not DockerTerminalReason.CLIENT_ERROR:
                raise ValueError("unknown Docker command start requires a client error")
            if self.container_id is None:
                raise ValueError("unknown Docker command start requires an owned container")
            if self.exit_code is not None or self.oom_killed is not None:
                raise ValueError("unknown Docker command start cannot report container state")
        elif self.terminal_reason in {
            DockerTerminalReason.EXITED,
            DockerTerminalReason.TIMED_OUT,
            DockerTerminalReason.OOM_KILLED,
            DockerTerminalReason.OUTPUT_LIMIT_EXCEEDED,
            DockerTerminalReason.WORKSPACE_LIMIT_EXCEEDED,
        }:
            raise ValueError("command terminal classification requires start evidence")
        if self.terminal_reason is DockerTerminalReason.EXITED and self.exit_code is None:
            raise ValueError("exited Docker commands require an exit code")
        if self.terminal_reason is DockerTerminalReason.OOM_KILLED and self.oom_killed is not True:
            raise ValueError("OOM-killed Docker outcome requires OOM evidence")
        if (
            type(self.capability_limitations) is not tuple
            or any(
                type(item) is not DockerCapabilityLimitation for item in self.capability_limitations
            )
            or self.capability_limitations != LOCAL_DOCKER_CAPABILITY_LIMITATIONS
        ):
            raise ValueError(
                "Docker capability limitations must contain the complete ordered "
                "local-Docker limitation set as typed enum values"
            )

    @property
    def cleanup_attempted(self) -> bool:
        """Compatibility view of the structured cleanup evidence."""

        return self.cleanup.attempted

    @property
    def cleanup_succeeded(self) -> bool | None:
        """Return true only when daemon-backed absence was confirmed."""

        return self.cleanup.confirmed_absent


def revalidate_local_docker_execution_outcome(
    outcome: DockerExecutionOutcome,
) -> DockerExecutionOutcome:
    """Strictly reconstruct one local-Docker outcome at an injected boundary.

    Frozen dataclasses can still be produced through validation-bypassing helpers
    such as ``object.__setattr__``.  Reconstruct every nested value before callers
    use cleanup evidence to decide whether a bind-mounted workspace may be
    removed.
    """

    if type(outcome) is not DockerExecutionOutcome:
        raise TypeError("Docker execution outcome must use the exact supported type")
    if type(outcome.terminal_reason) is not DockerTerminalReason:
        raise ValueError("Docker terminal reason must use the typed enum")
    if outcome.image_id is not None and not isinstance(outcome.image_id, str):
        raise ValueError("Docker outcome image ID must be text or None")
    if outcome.container_name is not None and not isinstance(outcome.container_name, str):
        raise ValueError("Docker outcome container name must be text or None")
    if outcome.container_id is not None and not isinstance(outcome.container_id, str):
        raise ValueError("Docker outcome container ID must be text or None")
    if outcome.command_started is not None and type(outcome.command_started) is not bool:
        raise ValueError("Docker command-start evidence must be a boolean or None")
    if outcome.exit_code is not None and (
        isinstance(outcome.exit_code, bool)
        or not isinstance(outcome.exit_code, int)
        or outcome.exit_code < 0
    ):
        raise ValueError("Docker exit code must be a non-negative integer or None")
    if outcome.oom_killed is not None and type(outcome.oom_killed) is not bool:
        raise ValueError("Docker OOM evidence must be a boolean or None")
    if outcome.attach_terminal_reason is not None and (
        type(outcome.attach_terminal_reason) is not ProcessTerminalReason
    ):
        raise ValueError("Docker attach terminal reason must use the typed enum or None")
    if outcome.detail is not None and not isinstance(outcome.detail, str):
        raise ValueError("Docker execution detail must be text or None")

    stdout = _revalidate_captured_stream(outcome.stdout, label="Docker stdout")
    stderr = _revalidate_captured_stream(outcome.stderr, label="Docker stderr")

    cleanup = outcome.cleanup
    if type(cleanup) is not DockerCleanupOutcome:
        raise ValueError("Docker cleanup evidence must use the exact supported type")
    if type(cleanup.reason) is not DockerCleanupReason:
        raise ValueError("Docker cleanup reason must use the typed enum")
    if type(cleanup.attempted) is not bool:
        raise ValueError("Docker cleanup attempted evidence must be a boolean")
    if cleanup.confirmed_absent is not None and type(cleanup.confirmed_absent) is not bool:
        raise ValueError("Docker cleanup absence evidence must be a boolean or None")
    if cleanup.container_id is not None and not isinstance(cleanup.container_id, str):
        raise ValueError("Docker cleanup container ID must be text or None")
    if cleanup.detail is not None and not isinstance(cleanup.detail, str):
        raise ValueError("Docker cleanup detail must be text or None")
    canonical_cleanup = DockerCleanupOutcome(
        reason=cleanup.reason,
        attempted=cleanup.attempted,
        confirmed_absent=cleanup.confirmed_absent,
        container_id=cleanup.container_id,
        detail=cleanup.detail,
    )

    limitations = outcome.capability_limitations
    if (
        type(limitations) is not tuple
        or any(type(item) is not DockerCapabilityLimitation for item in limitations)
        or limitations != LOCAL_DOCKER_CAPABILITY_LIMITATIONS
    ):
        raise ValueError(
            "Docker capability limitations must contain the complete ordered "
            "local-Docker limitation set as typed enum values"
        )

    return DockerExecutionOutcome(
        terminal_reason=outcome.terminal_reason,
        image_id=outcome.image_id,
        container_name=outcome.container_name,
        container_id=outcome.container_id,
        command_started=outcome.command_started,
        exit_code=outcome.exit_code,
        oom_killed=outcome.oom_killed,
        stdout=stdout,
        stderr=stderr,
        attach_terminal_reason=outcome.attach_terminal_reason,
        cleanup=canonical_cleanup,
        capability_limitations=limitations,
        detail=outcome.detail,
    )


def _revalidate_captured_stream(stream: CapturedStream, *, label: str) -> CapturedStream:
    if type(stream) is not CapturedStream:
        raise ValueError(f"{label} must use the exact captured-stream type")
    if not isinstance(stream.data, bytes):
        raise ValueError(f"{label} data must be exact bytes")
    if (
        isinstance(stream.total_bytes, bool)
        or not isinstance(stream.total_bytes, int)
        or stream.total_bytes < len(stream.data)
    ):
        raise ValueError(f"{label} total bytes are invalid")
    if type(stream.truncated) is not bool:
        raise ValueError(f"{label} truncation evidence must be a boolean")
    if stream.truncated != (stream.total_bytes > len(stream.data)):
        raise ValueError(f"{label} truncation does not match retained and total bytes")
    return CapturedStream(
        data=stream.data,
        total_bytes=stream.total_bytes,
        truncated=stream.truncated,
    )


@dataclass(frozen=True, slots=True)
class _ContainerState:
    exit_code: int
    oom_killed: bool
    running: bool
    status: str
    error: str
    started_at: str
    finished_at: str

    @property
    def command_started(self) -> bool:
        return self.started_at != _ZERO_DOCKER_TIMESTAMP


@dataclass(frozen=True, slots=True)
class _ConfigurationCheck:
    owned: bool
    error: str | None


def execute_in_local_docker(
    client: DockerClient,
    request: DockerExecutionRequest,
) -> DockerExecutionOutcome:
    """Execute one argv and return exact owned-container cleanup/absence evidence."""

    _validate_supported_host(request)
    container_workdir = _validate_workspace(request.workspace, request.logical_cwd)
    control_limits = _control_limits()

    image_result, image_exception = _invoke_client(
        client,
        ("image", "inspect", "--format", _IMAGE_INSPECT_FORMAT, "--", request.image),
        limits=control_limits,
        stage="local image inspection",
    )
    if image_result is None:
        return _prestart_outcome(
            reason=DockerTerminalReason.CLIENT_ERROR,
            detail=image_exception or "local image inspection raised a client exception",
        )
    image_id = _parse_image_metadata(image_result)
    if image_id is None:
        return _prestart_outcome(
            reason=DockerTerminalReason.IMAGE_UNAVAILABLE,
            detail=_client_failure_detail("local image inspection", image_result),
        )

    container_name = _new_container_name()
    ownership_token = _new_ownership_token()
    reported_container_id: str | None = None
    owned_container_id: str | None = None
    attach_result: BoundedProcessResult | None = None
    start_may_have_been_invoked = False
    terminal_reason = DockerTerminalReason.CREATE_FAILED
    state: _ContainerState | None = None
    detail: str | None = None

    try:
        create_result, create_exception = _invoke_client(
            client,
            _create_arguments(
                request,
                container_name=container_name,
                container_workdir=container_workdir,
                ownership_token=ownership_token,
            ),
            limits=control_limits,
            stage="container creation",
        )
        if create_result is None:
            detail = create_exception
        else:
            reported_container_id = _single_line_matching(create_result, _CONTAINER_ID)
        if create_result is not None and reported_container_id is None:
            detail = _client_failure_detail("container creation", create_result)
        if reported_container_id is not None:
            configuration_result, configuration_exception = _invoke_client(
                client,
                (
                    "inspect",
                    "--type",
                    "container",
                    "--format",
                    _CONTAINER_INSPECT_FORMAT,
                    "--",
                    reported_container_id,
                ),
                limits=control_limits,
                stage="effective container configuration inspection",
            )
            if configuration_result is None:
                terminal_reason = DockerTerminalReason.CLIENT_ERROR
                detail = configuration_exception
            else:
                configuration = _configuration_check(
                    configuration_result,
                    request=request,
                    container_workdir=container_workdir,
                    container_id=reported_container_id,
                    container_name=container_name,
                    image_id=image_id,
                    ownership_token=ownership_token,
                )
                if configuration.error is not None:
                    terminal_reason = DockerTerminalReason.CLIENT_ERROR
                    detail = configuration.error
                elif not configuration.owned:
                    terminal_reason = DockerTerminalReason.CLIENT_ERROR
                    detail = "effective container ownership could not be verified"
                else:
                    owned_container_id = reported_container_id
                    start_may_have_been_invoked = True
                    attach_result, attach_exception = _invoke_client(
                        client,
                        ("start", "--attach", "--", owned_container_id),
                        limits=_attach_limits(request),
                        stage="container attach",
                    )
                    if attach_result is None:
                        terminal_reason = DockerTerminalReason.CLIENT_ERROR
                        detail = attach_exception
                    else:
                        if attach_result.terminal_reason is not ProcessTerminalReason.EXITED:
                            kill_result, kill_exception = _invoke_client(
                                client,
                                ("kill", "--signal", "KILL", "--", owned_container_id),
                                limits=control_limits,
                                stage="container kill",
                            )
                            if kill_result is None:
                                detail = kill_exception
                            elif not _client_succeeded(kill_result):
                                detail = _client_failure_detail("container kill", kill_result)

                        state_result, state_exception = _invoke_client(
                            client,
                            (
                                "inspect",
                                "--type",
                                "container",
                                "--format",
                                _CONTAINER_STATE_FORMAT,
                                "--",
                                owned_container_id,
                            ),
                            limits=control_limits,
                            stage="container state inspection",
                        )
                        if state_result is None:
                            classification_detail = state_exception
                        else:
                            state = _parse_container_state(state_result)
                            terminal_reason, classification_detail = _classify(
                                attach_result,
                                state,
                            )
                        if state_result is None:
                            terminal_reason = DockerTerminalReason.CLIENT_ERROR
                        if classification_detail is not None:
                            detail = _join_details(detail, classification_detail)
    except Exception as error:
        terminal_reason = DockerTerminalReason.CLIENT_ERROR
        detail = _exception_detail("Docker lifecycle adapter", error)
    finally:
        cleanup = _cleanup_container(
            client,
            container_name=container_name,
            expected_container_id=reported_container_id,
            image_id=image_id,
            ownership_token=ownership_token,
            limits=control_limits,
        )

    return DockerExecutionOutcome(
        terminal_reason=terminal_reason,
        image_id=image_id,
        container_name=container_name,
        container_id=(
            cleanup.container_id if cleanup.container_id is not None else owned_container_id
        ),
        command_started=(
            state.command_started
            if state is not None
            else None
            if start_may_have_been_invoked
            else False
        ),
        exit_code=None if state is None else state.exit_code,
        oom_killed=None if state is None else state.oom_killed,
        stdout=_empty_stream() if attach_result is None else attach_result.stdout,
        stderr=_empty_stream() if attach_result is None else attach_result.stderr,
        attach_terminal_reason=None if attach_result is None else attach_result.terminal_reason,
        cleanup=cleanup,
        capability_limitations=LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
        detail=detail,
    )


def _create_arguments(
    request: DockerExecutionRequest,
    *,
    container_name: str,
    container_workdir: str,
    ownership_token: str,
) -> tuple[str, ...]:
    memory = str(request.limits.memory_bytes)
    environment = (*_BASE_CONTAINER_ENVIRONMENT, *sorted(request.environment))
    arguments = [
        "create",
        f"--name={container_name}",
        f"--label={_OWNERSHIP_LABEL}={ownership_token}",
        "--pull=never",
        f"--user={request.uid}:{request.gid}",
        "--read-only",
        "--network=none",
        "--pid=private",
        "--ipc=private",
        "--cgroupns=private",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        f"--pids-limit={request.limits.process_limit}",
        f"--memory={memory}",
        f"--memory-swap={memory}",
        "--memory-swappiness=0",
        f"--cpus={_format_cpus(request.limits.cpu_millicores)}",
        f"--ulimit=nofile={request.limits.open_file_limit}:{request.limits.open_file_limit}",
        f"--tmpfs=/tmp:rw,nosuid,nodev,noexec,size={request.tmpfs_bytes},mode=1777",
        f"--shm-size={request.shm_bytes}",
        (
            f"--mount=type=bind,source={request.workspace},target={_CONTAINER_WORKSPACE},"
            "bind-propagation=rprivate"
        ),
        f"--workdir={container_workdir}",
        "--init",
        "--no-healthcheck",
        "--restart=no",
        "--stop-timeout=1",
        "--log-driver=none",
    ]
    for name, value in environment:
        arguments.append(f"--env={name}={value}")
    arguments.extend((f"--entrypoint={request.argv[0]}", "--", request.image, *request.argv[1:]))
    return tuple(arguments)


def _validate_supported_host(request: DockerExecutionRequest) -> None:
    if os.name != "posix" or sys.platform not in {"darwin", "linux"}:
        raise DockerRequestError("local Docker execution is supported only on Linux and macOS")
    effective_uid = os.geteuid()
    effective_gid = os.getegid()
    if effective_uid == 0:
        raise DockerRequestError("local Docker execution refuses a root control-plane process")
    if request.uid != effective_uid or request.gid != effective_gid:
        raise DockerRequestError(
            "container UID/GID must equal the non-root control-plane UID/GID for the bind workspace"
        )


def _validate_workspace(workspace: Path, logical_cwd: str) -> str:
    try:
        metadata = workspace.lstat()
    except OSError as error:
        raise DockerRequestError(f"workspace is unavailable: {error}") from error
    if not stat.S_ISDIR(metadata.st_mode) or workspace.is_symlink():
        raise DockerRequestError("workspace must be a real directory, not a link or special file")
    try:
        resolved_workspace = workspace.resolve(strict=True)
    except OSError as error:
        raise DockerRequestError(f"workspace cannot be resolved safely: {error}") from error
    if resolved_workspace != workspace:
        raise DockerRequestError("workspace path must not traverse symlinks")
    if metadata.st_uid != os.geteuid():
        raise DockerRequestError("workspace must be owned by the current effective user")
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise DockerRequestError("workspace must not grant permissions to group or other users")
    if stat.S_IMODE(metadata.st_mode) & 0o700 != 0o700:
        raise DockerRequestError("workspace owner requires read, write, and execute permissions")
    if os.path.lexists(workspace / ".git"):
        raise DockerRequestError("disposable workspace root must not contain .git metadata")
    return _validate_logical_cwd(workspace, logical_cwd)


def _validate_logical_cwd(workspace: Path, logical_cwd: str) -> str:
    if (
        not logical_cwd
        or logical_cwd.startswith("/")
        or "\\" in logical_cwd
        or _contains_control_character(logical_cwd)
    ):
        raise DockerRequestError("logical cwd must be a non-empty relative POSIX path")
    path = PurePosixPath(logical_cwd)
    if ".." in path.parts or str(path) != logical_cwd:
        raise DockerRequestError(
            "logical cwd must be canonical and cannot contain parent traversal"
        )

    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_flag = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory_flag is None:
        raise DockerRequestError("host cannot validate logical cwd without following symlinks")
    flags = os.O_RDONLY | no_follow | directory_flag | getattr(os, "O_CLOEXEC", 0)
    descriptors: list[int] = []
    try:
        current_fd = os.open(workspace, flags)
        descriptors.append(current_fd)
        if logical_cwd != ".":
            for part in path.parts:
                current_fd = os.open(part, flags, dir_fd=current_fd)
                descriptors.append(current_fd)
    except OSError as error:
        raise DockerRequestError(
            f"logical cwd is unavailable or traverses a link: {error}"
        ) from error
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)

    if logical_cwd == ".":
        return _CONTAINER_WORKSPACE
    return f"{_CONTAINER_WORKSPACE}/{logical_cwd}"


def _control_limits() -> BoundedProcessLimits:
    return BoundedProcessLimits(
        timeout_seconds=_CONTROL_TIMEOUT_SECONDS,
        stdout_max_bytes=_CONTROL_OUTPUT_LIMIT,
        stderr_max_bytes=_CONTROL_OUTPUT_LIMIT,
    )


def _attach_limits(request: DockerExecutionRequest) -> BoundedProcessLimits:
    return BoundedProcessLimits(
        timeout_seconds=request.limits.timeout_ms / 1_000,
        stdout_max_bytes=request.limits.stdout_max_bytes,
        stderr_max_bytes=request.limits.stderr_max_bytes,
        directory=DirectorySizeLimit(
            path=request.workspace,
            max_bytes=request.limits.writable_storage_bytes,
        ),
    )


def _configuration_check(
    result: BoundedProcessResult,
    *,
    request: DockerExecutionRequest,
    container_workdir: str,
    container_id: str,
    container_name: str,
    image_id: str,
    ownership_token: str,
) -> _ConfigurationCheck:
    if not _client_succeeded(result):
        return _ConfigurationCheck(
            owned=False,
            error=_client_failure_detail(
                "effective container configuration inspection",
                result,
            ),
        )
    try:
        payload: object = json.loads(result.stdout.data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _ConfigurationCheck(
            owned=False,
            error="effective container configuration was not valid JSON",
        )
    if not isinstance(payload, dict):
        return _ConfigurationCheck(
            owned=False,
            error="effective container configuration was not a JSON object",
        )

    ownership_error = _container_ownership_error(
        payload,
        container_id=container_id,
        container_name=container_name,
        image_id=image_id,
        ownership_token=ownership_token,
    )
    if ownership_error is not None:
        return _ConfigurationCheck(owned=False, error=ownership_error)

    expected_values: tuple[tuple[str, object], ...] = (
        ("user", f"{request.uid}:{request.gid}"),
        ("workdir", container_workdir),
        ("entrypoint", [request.argv[0]]),
        ("cmd", list(request.argv[1:])),
        ("readonly", True),
        ("network", "none"),
        ("cap_drop", ["ALL"]),
        ("privileged", False),
        ("pids", request.limits.process_limit),
        ("memory", request.limits.memory_bytes),
        ("memory_swap", request.limits.memory_bytes),
        ("memory_swappiness", 0),
        ("oom_kill_disable", False),
        ("nano_cpus", request.limits.cpu_millicores * 1_000_000),
        ("shm_size", request.shm_bytes),
        ("pid_mode", "private"),
        ("ipc_mode", "private"),
        ("cgroupns_mode", "private"),
        ("auto_remove", False),
        ("publish_all", False),
        ("init", True),
    )
    for key, expected in expected_values:
        if payload.get(key) != expected:
            return _ConfigurationCheck(
                owned=True,
                error=f"effective container configuration mismatch for {key}",
            )

    cap_add = payload.get("cap_add")
    if cap_add is not None and cap_add is not False and cap_add != []:
        return _ConfigurationCheck(
            owned=True,
            error="effective container configuration unexpectedly adds capabilities",
        )
    security_options = payload.get("security_opt")
    if security_options not in (["no-new-privileges"], ["no-new-privileges:true"]):
        return _ConfigurationCheck(
            owned=True,
            error="effective container configuration lacks no-new-privileges",
        )
    for key in (
        "binds",
        "volumes_from",
        "links",
        "devices",
        "device_requests",
        "port_bindings",
    ):
        value = payload.get(key)
        if value is not None and value != [] and value != {}:
            return _ConfigurationCheck(
                owned=True,
                error=f"effective container configuration unexpectedly sets {key}",
            )

    restart = payload.get("restart")
    if not isinstance(restart, dict) or restart.get("Name") != "no":
        return _ConfigurationCheck(
            owned=True,
            error="effective container restart policy is not disabled",
        )
    log_config = payload.get("log_config")
    if not isinstance(log_config, dict) or log_config.get("Type") != "none":
        return _ConfigurationCheck(
            owned=True,
            error="effective container logging is not disabled",
        )

    ulimits = payload.get("ulimits")
    expected_ulimit = {
        "Name": "nofile",
        "Soft": request.limits.open_file_limit,
        "Hard": request.limits.open_file_limit,
    }
    if ulimits != [expected_ulimit]:
        return _ConfigurationCheck(
            owned=True,
            error="effective container open-file limit does not match the request",
        )

    tmpfs = payload.get("tmpfs")
    if not isinstance(tmpfs, dict) or set(tmpfs) != {"/tmp"}:
        return _ConfigurationCheck(
            owned=True,
            error="effective container tmpfs mounts do not match the request",
        )
    tmpfs_options = tmpfs.get("/tmp")
    if not isinstance(tmpfs_options, str):
        return _ConfigurationCheck(
            owned=True,
            error="effective container tmpfs options are unavailable",
        )
    expected_tmpfs_options = {
        "rw",
        "nosuid",
        "nodev",
        "noexec",
        f"size={request.tmpfs_bytes}",
        "mode=1777",
    }
    if set(tmpfs_options.split(",")) != expected_tmpfs_options:
        return _ConfigurationCheck(
            owned=True,
            error="effective container tmpfs options do not match the request",
        )

    mounts = payload.get("mounts")
    if not isinstance(mounts, list) or len(mounts) != 1 or not isinstance(mounts[0], dict):
        return _ConfigurationCheck(
            owned=True,
            error="effective container must have exactly one bind mount",
        )
    mount = mounts[0]
    mount_values = {
        "Type": "bind",
        "Source": os.fspath(request.workspace),
        "Target": _CONTAINER_WORKSPACE,
        "ReadOnly": False,
    }
    if any(mount.get(key) != value for key, value in mount_values.items()):
        return _ConfigurationCheck(
            owned=True,
            error="effective workspace bind mount does not match the request",
        )
    bind_options = mount.get("BindOptions")
    if not isinstance(bind_options, dict) or bind_options.get("Propagation") != "rprivate":
        return _ConfigurationCheck(
            owned=True,
            error="effective workspace bind propagation is not private",
        )

    environment = payload.get("env")
    if not isinstance(environment, list) or any(not isinstance(item, str) for item in environment):
        return _ConfigurationCheck(
            owned=True,
            error="effective container environment is unavailable",
        )
    parsed_environment: dict[str, str] = {}
    for item in environment:
        name, separator, value = item.partition("=")
        if not separator or _ENVIRONMENT_NAME.fullmatch(name) is None:
            return _ConfigurationCheck(
                owned=True,
                error="effective container environment contains an invalid entry",
            )
        if name in parsed_environment:
            return _ConfigurationCheck(
                owned=True,
                error="effective container environment contains duplicate names",
            )
        parsed_environment[name] = value
    expected_environment = dict((*_BASE_CONTAINER_ENVIRONMENT, *request.environment))
    if parsed_environment != expected_environment:
        return _ConfigurationCheck(
            owned=True,
            error="effective container environment does not exactly match the approved values",
        )
    healthcheck = payload.get("healthcheck")
    if not isinstance(healthcheck, dict) or healthcheck.get("Test") != ["NONE"]:
        return _ConfigurationCheck(
            owned=True,
            error="effective container healthcheck is not disabled",
        )
    return _ConfigurationCheck(owned=True, error=None)


def _parse_container_state(result: BoundedProcessResult) -> _ContainerState | None:
    if not _client_succeeded(result) or result.stdout.truncated:
        return None
    try:
        payload: object = json.loads(result.stdout.data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    exit_code: object = payload.get("ExitCode")
    oom_killed: object = payload.get("OOMKilled")
    running: object = payload.get("Running")
    status: object = payload.get("Status")
    error: object = payload.get("Error")
    started_at: object = payload.get("StartedAt")
    finished_at: object = payload.get("FinishedAt")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int) or exit_code < 0:
        return None
    if not isinstance(oom_killed, bool) or not isinstance(running, bool):
        return None
    if not isinstance(status, str) or status not in _KNOWN_CONTAINER_STATUSES:
        return None
    if not isinstance(error, str) or _contains_control_character(error):
        return None
    if not _valid_docker_timestamp(started_at) or not _valid_docker_timestamp(finished_at):
        return None
    return _ContainerState(
        exit_code=exit_code,
        oom_killed=oom_killed,
        running=running,
        status=status,
        error=error,
        started_at=started_at,
        finished_at=finished_at,
    )


def _classify(
    attach_result: BoundedProcessResult,
    state: _ContainerState | None,
) -> tuple[DockerTerminalReason, str | None]:
    if state is None:
        return DockerTerminalReason.CLIENT_ERROR, "container state inspection failed"
    if not state.command_started:
        return DockerTerminalReason.CLIENT_ERROR, "container command was not proven to have started"
    if state.running:
        return DockerTerminalReason.CLIENT_ERROR, "container remained running after attach returned"
    if state.status not in _TERMINAL_CONTAINER_STATUSES:
        return DockerTerminalReason.CLIENT_ERROR, "container did not reach a terminal state"
    if state.finished_at == _ZERO_DOCKER_TIMESTAMP:
        return DockerTerminalReason.CLIENT_ERROR, "container finish time was not recorded"
    if state.error:
        return DockerTerminalReason.CLIENT_ERROR, "container state recorded a runtime error"

    process_reason = attach_result.terminal_reason
    if process_reason is ProcessTerminalReason.TIMED_OUT:
        return DockerTerminalReason.TIMED_OUT, None
    if process_reason in {
        ProcessTerminalReason.STDOUT_LIMIT_EXCEEDED,
        ProcessTerminalReason.STDERR_LIMIT_EXCEEDED,
    }:
        return DockerTerminalReason.OUTPUT_LIMIT_EXCEEDED, None
    if process_reason is ProcessTerminalReason.DIRECTORY_LIMIT_EXCEEDED:
        return DockerTerminalReason.WORKSPACE_LIMIT_EXCEEDED, None
    if process_reason is ProcessTerminalReason.DIRECTORY_MONITOR_ERROR:
        return DockerTerminalReason.WORKSPACE_MONITOR_ERROR, None
    if process_reason is not ProcessTerminalReason.EXITED:
        return DockerTerminalReason.CLIENT_ERROR, _client_failure_detail(
            "container attach", attach_result
        )
    if attach_result.return_code != state.exit_code:
        return DockerTerminalReason.CLIENT_ERROR, "container attach and state exit codes disagree"
    if state.oom_killed:
        return DockerTerminalReason.OOM_KILLED, None
    return DockerTerminalReason.EXITED, None


def _cleanup_container(
    client: DockerClient,
    *,
    container_name: str,
    expected_container_id: str | None,
    image_id: str,
    ownership_token: str,
    limits: BoundedProcessLimits,
) -> DockerCleanupOutcome:
    """Remove only the exact container carrying this invocation's private ownership label."""

    try:
        candidate_id, discovery = _find_cleanup_candidate(
            client,
            container_name=container_name,
            expected_container_id=expected_container_id,
            limits=limits,
        )
        if discovery is not None:
            return discovery
        if candidate_id is None:
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.CONFIRMED_ABSENT,
                attempted=True,
                confirmed_absent=True,
            )

        ownership_result, ownership_exception = _invoke_client(
            client,
            (
                "inspect",
                "--type",
                "container",
                "--format",
                _OWNERSHIP_INSPECT_FORMAT,
                "--",
                candidate_id,
            ),
            limits=limits,
            stage="cleanup ownership inspection",
        )
        if ownership_result is None:
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.CLIENT_EXCEPTION,
                attempted=True,
                confirmed_absent=None,
                container_id=candidate_id,
                detail=ownership_exception,
            )
        payload = _json_object(ownership_result)
        if payload is None:
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.OWNERSHIP_UNVERIFIED,
                attempted=True,
                confirmed_absent=None,
                container_id=candidate_id,
                detail="cleanup ownership could not be verified",
            )
        ownership_error = _container_ownership_error(
            payload,
            container_id=candidate_id,
            container_name=container_name,
            image_id=image_id,
            ownership_token=ownership_token,
        )
        if ownership_error is not None:
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.OWNERSHIP_UNVERIFIED,
                attempted=True,
                confirmed_absent=None,
                container_id=candidate_id,
                detail=ownership_error,
            )

        removal_result, removal_exception = _invoke_client(
            client,
            ("rm", "--force", "--volumes", "--", candidate_id),
            limits=limits,
            stage="forced container cleanup",
        )
        absence_ids, absence_error = _list_container_ids(
            client,
            filter_value=f"id={candidate_id}",
            limits=limits,
            stage="container absence verification",
        )
        if absence_ids is None:
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.ABSENCE_CHECK_FAILED,
                attempted=True,
                confirmed_absent=None,
                container_id=candidate_id,
                detail=absence_error,
            )
        if not absence_ids:
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.CONFIRMED_ABSENT,
                attempted=True,
                confirmed_absent=True,
                container_id=candidate_id,
                detail=(
                    "container absence confirmed after cleanup client discrepancy"
                    if removal_result is None or not _client_succeeded(removal_result)
                    else None
                ),
            )
        if removal_result is None:
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.CLIENT_EXCEPTION,
                attempted=True,
                confirmed_absent=False,
                container_id=candidate_id,
                detail=removal_exception,
            )
        if not _client_succeeded(removal_result):
            return DockerCleanupOutcome(
                reason=DockerCleanupReason.REMOVE_FAILED,
                attempted=True,
                confirmed_absent=False,
                container_id=candidate_id,
                detail=_client_failure_detail("forced container cleanup", removal_result),
            )
        return DockerCleanupOutcome(
            reason=DockerCleanupReason.STILL_PRESENT,
            attempted=True,
            confirmed_absent=False,
            container_id=candidate_id,
            detail="container remained present after forced cleanup",
        )
    except Exception as error:
        return DockerCleanupOutcome(
            reason=DockerCleanupReason.CLIENT_EXCEPTION,
            attempted=True,
            confirmed_absent=None,
            detail=_exception_detail("container cleanup", error),
        )


def _find_cleanup_candidate(
    client: DockerClient,
    *,
    container_name: str,
    expected_container_id: str | None,
    limits: BoundedProcessLimits,
) -> tuple[str | None, DockerCleanupOutcome | None]:
    ids, error = _list_container_ids(
        client,
        filter_value=f"name=^/{container_name}$",
        limits=limits,
        stage="container name lookup",
    )
    if ids is None:
        return None, DockerCleanupOutcome(
            reason=DockerCleanupReason.ABSENCE_CHECK_FAILED,
            attempted=True,
            confirmed_absent=None,
            detail=error,
        )
    if len(ids) > 1:
        return None, DockerCleanupOutcome(
            reason=DockerCleanupReason.OWNERSHIP_UNVERIFIED,
            attempted=True,
            confirmed_absent=None,
            detail="container name lookup was ambiguous",
        )
    if ids:
        return ids[0], None
    if expected_container_id is not None:
        return None, DockerCleanupOutcome(
            reason=DockerCleanupReason.OWNERSHIP_UNVERIFIED,
            attempted=True,
            confirmed_absent=None,
            detail=("private container name was absent while creation returned an identifier"),
        )
    return None, None


def _list_container_ids(
    client: DockerClient,
    *,
    filter_value: str,
    limits: BoundedProcessLimits,
    stage: str,
) -> tuple[tuple[str, ...] | None, str | None]:
    result, exception_detail = _invoke_client(
        client,
        (
            "container",
            "ls",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            filter_value,
        ),
        limits=limits,
        stage=stage,
    )
    if result is None:
        return None, exception_detail
    if not _client_succeeded(result):
        return None, _client_failure_detail(stage, result)
    try:
        text = result.stdout.data.decode("ascii")
    except UnicodeDecodeError:
        return None, f"{stage} returned non-ASCII container identifiers"
    values = tuple(line for line in text.splitlines() if line)
    if len(set(values)) != len(values) or any(
        _CONTAINER_ID.fullmatch(item) is None for item in values
    ):
        return None, f"{stage} returned invalid container identifiers"
    return values, None


def _container_ownership_error(
    payload: Mapping[str, object],
    *,
    container_id: str,
    container_name: str,
    image_id: str,
    ownership_token: str,
) -> str | None:
    expected_values = {
        "id": container_id,
        "name": f"/{container_name}",
        "image": image_id,
    }
    for key, expected in expected_values.items():
        if payload.get(key) != expected:
            return f"effective container ownership mismatch for {key}"
    labels = payload.get("labels")
    if not isinstance(labels, dict) or labels.get(_OWNERSHIP_LABEL) != ownership_token:
        return "effective container ownership label mismatch"
    return None


def _json_object(result: BoundedProcessResult) -> dict[str, object] | None:
    if not _client_succeeded(result):
        return None
    try:
        payload: object = json.loads(result.stdout.data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or any(not isinstance(key, str) for key in payload):
        return None
    return payload


def _invoke_client(
    client: DockerClient,
    arguments: tuple[str, ...],
    *,
    limits: BoundedProcessLimits,
    stage: str,
) -> tuple[BoundedProcessResult | None, str | None]:
    try:
        return client.invoke(arguments, limits=limits), None
    except Exception as error:
        return None, _exception_detail(stage, error)


def _exception_detail(stage: str, error: Exception) -> str:
    return f"{stage} raised {type(error).__name__}"


def _join_details(existing: str | None, addition: str) -> str:
    return addition if existing is None else f"{existing}; {addition}"


def _valid_docker_timestamp(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _DOCKER_TIMESTAMP.fullmatch(value) is not None


def _client_succeeded(result: BoundedProcessResult) -> bool:
    return (
        result.terminal_reason is ProcessTerminalReason.EXITED
        and result.return_code == 0
        and not result.stdout.truncated
        and not result.stderr.truncated
    )


def _single_line_matching(
    result: BoundedProcessResult,
    pattern: re.Pattern[str],
) -> str | None:
    if not _client_succeeded(result):
        return None
    try:
        value = result.stdout.data.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    if "\n" in value or pattern.fullmatch(value) is None:
        return None
    return value


def _parse_image_metadata(result: BoundedProcessResult) -> str | None:
    if not _client_succeeded(result) or result.stdout.truncated:
        return None
    try:
        payload: object = json.loads(result.stdout.data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    image_id: object = payload.get("id")
    image_os: object = payload.get("os")
    volumes: object = payload.get("volumes")
    if not isinstance(image_id, str) or _IMAGE_ID.fullmatch(image_id) is None:
        return None
    if image_os != "linux":
        return None
    if volumes is not None and volumes != {}:
        return None
    return image_id


def _prestart_outcome(
    *,
    reason: DockerTerminalReason,
    detail: str,
) -> DockerExecutionOutcome:
    return DockerExecutionOutcome(
        terminal_reason=reason,
        image_id=None,
        container_name=None,
        container_id=None,
        command_started=False,
        exit_code=None,
        oom_killed=None,
        stdout=_empty_stream(),
        stderr=_empty_stream(),
        attach_terminal_reason=None,
        cleanup=DockerCleanupOutcome(
            reason=DockerCleanupReason.NOT_REQUIRED,
            attempted=False,
            confirmed_absent=None,
        ),
        capability_limitations=LOCAL_DOCKER_CAPABILITY_LIMITATIONS,
        detail=detail,
    )


def _client_failure_detail(stage: str, result: BoundedProcessResult) -> str:
    stderr_summary = ""
    if result.stderr.total_bytes:
        stderr_summary = f", stderr_bytes={result.stderr.total_bytes}"
        if result.stderr.truncated:
            stderr_summary += ", stderr_truncated=true"
    return (
        f"{stage} failed ({result.terminal_reason.value}, "
        f"return_code={result.return_code}{stderr_summary})"
    )


def _empty_stream() -> CapturedStream:
    return CapturedStream(data=b"", total_bytes=0, truncated=False)


def _format_cpus(millicores: int) -> str:
    whole, fractional = divmod(millicores, 1_000)
    if fractional == 0:
        return str(whole)
    return f"{whole}.{fractional:03d}".rstrip("0")


def _new_container_name() -> str:
    name = f"patchproof-{uuid.uuid4().hex}"
    if _CONTAINER_NAME.fullmatch(name) is None:
        raise RuntimeError("generated Docker container name was not safe")
    return name


def _new_ownership_token() -> str:
    token = uuid.uuid4().hex
    if _OWNERSHIP_TOKEN.fullmatch(token) is None:
        raise RuntimeError("generated Docker ownership token was not safe")
    return token


def validate_digest_pinned_image_reference(image: str) -> str:
    """Validate through the shared schema/runtime image-reference policy."""

    try:
        return _validate_digest_pinned_image_reference(image)
    except ImageReferenceError as error:
        raise DockerRequestError(str(error)) from error


def _validate_environment(environment: Mapping[str, str]) -> None:
    for name, value in environment.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise DockerRequestError("environment names and values must be strings")
        if _ENVIRONMENT_NAME.fullmatch(name) is None:
            raise DockerRequestError(f"invalid environment name: {name!r}")
        if _contains_control_character(value):
            raise DockerRequestError(f"environment value for {name!r} contains a control character")


def _validate_local_docker_environment(
    environment: Mapping[str, str],
) -> tuple[Path, Path]:
    required_names = {"DOCKER_HOST", "DOCKER_CONFIG"}
    if set(environment) != required_names:
        raise DockerRequestError(
            "Docker client environment must contain only explicit DOCKER_HOST and DOCKER_CONFIG"
        )

    endpoint = environment["DOCKER_HOST"]
    if not endpoint.startswith("unix:///") or _contains_control_character(endpoint):
        raise DockerRequestError("Docker endpoint must be an explicit absolute local Unix socket")
    socket_path = Path(endpoint.removeprefix("unix://"))

    config_path = Path(environment["DOCKER_CONFIG"])
    if not config_path.is_absolute():
        raise DockerRequestError("DOCKER_CONFIG must be an explicit absolute path")
    if ".." in config_path.parts or _contains_control_character(os.fspath(config_path)):
        raise DockerRequestError("DOCKER_CONFIG must be an explicit normalized path")
    return socket_path, config_path


def _validate_unix_socket(socket_path: Path) -> tuple[int, int]:
    if not socket_path.is_absolute() or ".." in socket_path.parts:
        raise DockerRequestError("Docker endpoint must be an explicit absolute local Unix socket")
    try:
        socket_metadata = socket_path.lstat()
    except OSError as error:
        raise DockerRequestError(
            f"Docker Unix socket is unavailable: {type(error).__name__}"
        ) from error
    if socket_path.is_symlink() or not stat.S_ISSOCK(socket_metadata.st_mode):
        raise DockerRequestError("Docker endpoint must be a real Unix socket")
    try:
        if socket_path.resolve(strict=True) != socket_path:
            raise DockerRequestError("Docker socket path must not traverse symlinks")
    except OSError as error:
        raise DockerRequestError(
            f"Docker Unix socket cannot be resolved: {type(error).__name__}"
        ) from error
    return socket_metadata.st_dev, socket_metadata.st_ino


def _validate_empty_docker_config(config_path: Path) -> tuple[int, int]:
    identity = _validate_owner_directory(config_path, label="Docker config directory")
    try:
        if any(config_path.iterdir()):
            raise DockerRequestError("Docker config directory must be empty")
    except OSError as error:
        raise DockerRequestError(
            f"Docker config directory cannot be inspected: {type(error).__name__}"
        ) from error
    return identity


def _validate_owner_directory(path: Path, *, label: str) -> tuple[int, int]:
    if not path.is_absolute() or ".." in path.parts:
        raise DockerRequestError(f"{label} must be an explicit absolute normalized path")
    try:
        metadata = path.lstat()
    except OSError as error:
        raise DockerRequestError(f"{label} is unavailable: {type(error).__name__}") from error
    if path.is_symlink() or not stat.S_ISDIR(metadata.st_mode):
        raise DockerRequestError(f"{label} must be a real directory")
    try:
        if path.resolve(strict=True) != path:
            raise DockerRequestError(f"{label} path must not traverse symlinks")
    except OSError as error:
        raise DockerRequestError(f"{label} cannot be resolved: {type(error).__name__}") from error
    mode = stat.S_IMODE(metadata.st_mode)
    if metadata.st_uid != os.geteuid() or mode & 0o077 or mode & 0o700 != 0o700:
        raise DockerRequestError(f"{label} must be owner-controlled with mode 0700")
    return metadata.st_dev, metadata.st_ino


def _require_unchanged_identity(
    label: str,
    expected: tuple[int, int],
    actual: tuple[int, int],
) -> None:
    if actual != expected:
        raise DockerRequestError(f"{label} identity changed after client construction")


def _contains_control_character(value: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def _validate_persistable_detail(value: str | None, *, label: str) -> None:
    if value is None:
        return
    if (
        not value
        or value != value.strip()
        or len(value) > _MAX_DETAIL_CHARACTERS
        or any(ord(character) < 32 or ord(character) > 126 for character in value)
        or "/" in value
        or "\\" in value
    ):
        raise ValueError(f"{label} must be bounded ASCII text without host-path separators")
