"""Policy-constrained acquisition of curated public Git repositories.

Repository acquisition is trusted control-plane work, but its remote and object
database are still untrusted inputs. This module never checks out a worktree or
executes repository-provided code.
"""

from __future__ import annotations

import os
import re
import secrets
import stat
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Protocol, Self
from urllib.parse import SplitResult, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from patchproof.sandbox.filesystem import (
    TrustedExecutableError,
    TrustedExecutableIdentity,
    inspect_trusted_executable,
    require_unchanged_trusted_executable,
)
from patchproof.sandbox.process import (
    BoundedProcessLimits,
    DirectorySizeLimit,
    ProcessTerminalReason,
    run_trusted_process,
)
from patchproof.serialization import canonical_model_digest, sha256_digest
from patchproof.tasks import RepositorySpec

_GIT_OBJECT_ID_PATTERN = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DNS_LABEL_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")
_TREE_MODE_PATTERN = re.compile(r"[0-7]{6}\Z")
_COUNT_OBJECT_KEYS = frozenset(
    {"count", "size", "in-pack", "packs", "size-pack", "prune-packable", "garbage", "size-garbage"}
)
_REQUIRED_COUNT_OBJECT_KEYS = frozenset({"count", "size", "in-pack", "size-pack"})
_KIB = 1024


class GitAcquisitionError(RuntimeError):
    """Raised when acquisition cannot establish a policy-compliant repository."""

    def __init__(
        self,
        stage: str,
        reason: str,
        *,
        returncode: int | None = None,
        process_reason: ProcessTerminalReason | None = None,
    ) -> None:
        self.stage = stage
        self.reason = reason
        self.returncode = returncode
        self.process_reason = process_reason
        status = "" if returncode is None else f" (exit status {returncode})"
        super().__init__(f"Git acquisition failed during {stage}{status}: {reason}")


class GitPolicyError(GitAcquisitionError):
    """Raised before network access when an input violates acquisition policy."""


@dataclass(frozen=True, slots=True)
class GitCommandResult:
    """Bounded text result returned by a non-shell command runner."""

    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    terminal_reason: ProcessTerminalReason = ProcessTerminalReason.EXITED
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    monitored_directory_bytes: int | None = None
    decoding_error: bool = False
    process_started: bool = True
    duration_ms: int = 0
    stdout_captured_bytes: int | None = None
    stderr_captured_bytes: int | None = None
    stdout_total_bytes: int | None = None
    stderr_total_bytes: int | None = None
    stdout_digest: str | None = None
    stderr_digest: str | None = None


class GitCommandRunner(Protocol):
    """Minimal process seam required by the Git control plane.

    Implementations must invoke ``argv`` directly with ``shell=False``, use the
    supplied environment as the complete child environment, enforce the timeout,
    and bound both output streams to ``output_limit_bytes``.
    """

    def run(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        environment: Mapping[str, str],
        timeout_ms: int,
        output_limit_bytes: int,
        directory_limit: DirectorySizeLimit | None,
    ) -> GitCommandResult: ...


class BoundedGitCommandRunner:
    """Adapt the shared trusted-process primitive to the Git runner contract."""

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
        result = run_trusted_process(
            argv,
            cwd=cwd,
            env=environment,
            limits=BoundedProcessLimits(
                timeout_seconds=timeout_ms / 1000,
                stdout_max_bytes=output_limit_bytes,
                stderr_max_bytes=output_limit_bytes,
                directory=directory_limit,
            ),
        )
        decoding_error = False
        try:
            stdout = result.stdout.data.decode("utf-8")
            stderr = result.stderr.data.decode("utf-8")
        except UnicodeDecodeError:
            decoding_error = True
            stdout = result.stdout.data.decode("utf-8", errors="replace")
            stderr = result.stderr.data.decode("utf-8", errors="replace")
        return GitCommandResult(
            returncode=result.return_code,
            stdout=stdout,
            stderr=stderr,
            terminal_reason=result.terminal_reason,
            stdout_truncated=result.stdout.truncated,
            stderr_truncated=result.stderr.truncated,
            monitored_directory_bytes=result.monitored_directory_bytes,
            decoding_error=decoding_error,
            process_started=result.process_started,
            duration_ms=result.duration_ms,
            stdout_captured_bytes=len(result.stdout.data),
            stderr_captured_bytes=len(result.stderr.data),
            stdout_total_bytes=result.stdout.total_bytes,
            stderr_total_bytes=result.stderr.total_bytes,
            stdout_digest=sha256_digest(result.stdout.data),
            stderr_digest=sha256_digest(result.stderr.data),
        )


@dataclass(frozen=True, slots=True)
class GitAcquisitionPolicy:
    """Reviewed limits and local executable choices for repository acquisition."""

    trusted_hosts: frozenset[str]
    max_object_count: int
    max_repository_bytes: int
    git_executable: Path = Path("/usr/bin/git")
    command_timeout_ms: int = 600_000
    output_limit_bytes: int = 10 * 1024 * 1024
    max_repository_entries: int = 1_000_000
    max_repository_depth: int = 256
    policy_version: str = "git-acquisition-v1"

    def __post_init__(self) -> None:
        if not isinstance(self.trusted_hosts, frozenset) or not self.trusted_hosts:
            raise ValueError("trusted_hosts must be a non-empty frozenset")
        for host in self.trusted_hosts:
            if not isinstance(host, str) or host != host.casefold() or not _is_dns_host(host):
                raise ValueError(
                    "trusted hosts must be lowercase DNS names without ports or wildcards"
                )
        if (
            isinstance(self.max_object_count, bool)
            or not isinstance(self.max_object_count, int)
            or self.max_object_count <= 0
        ):
            raise ValueError("max_object_count must be positive")
        if (
            isinstance(self.max_repository_bytes, bool)
            or not isinstance(self.max_repository_bytes, int)
            or self.max_repository_bytes <= 0
        ):
            raise ValueError("max_repository_bytes must be positive")
        if (
            isinstance(self.command_timeout_ms, bool)
            or not isinstance(self.command_timeout_ms, int)
            or self.command_timeout_ms <= 0
        ):
            raise ValueError("command_timeout_ms must be positive")
        if (
            isinstance(self.output_limit_bytes, bool)
            or not isinstance(self.output_limit_bytes, int)
            or self.output_limit_bytes <= 0
        ):
            raise ValueError("output_limit_bytes must be positive")
        if (
            isinstance(self.max_repository_entries, bool)
            or not isinstance(self.max_repository_entries, int)
            or self.max_repository_entries <= 0
        ):
            raise ValueError("max_repository_entries must be positive")
        if (
            isinstance(self.max_repository_depth, bool)
            or not isinstance(self.max_repository_depth, int)
            or self.max_repository_depth <= 0
        ):
            raise ValueError("max_repository_depth must be positive")
        if (
            not isinstance(self.git_executable, Path)
            or not self.git_executable.is_absolute()
            or self.git_executable.anchor != os.path.sep
            or ".." in self.git_executable.parts
        ):
            raise ValueError("git_executable must be an absolute normalized trusted path")
        if (
            not isinstance(self.policy_version, str)
            or not self.policy_version.strip()
            or self.policy_version != self.policy_version.strip()
        ):
            raise ValueError("policy_version must not be blank")
        if any(ord(character) < 32 or ord(character) == 127 for character in self.policy_version):
            raise ValueError("policy_version must not contain control characters")


class RepositoryAcquisitionPolicyEvidence(BaseModel):
    """Host-path-free effective policy retained with every acquisition attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    policy_version: str
    trusted_hosts: tuple[str, ...]
    max_object_count: int = Field(gt=0)
    max_repository_bytes: int = Field(gt=0)
    max_repository_entries: int = Field(gt=0)
    max_repository_depth: int = Field(gt=0)
    command_timeout_ms: int = Field(gt=0)
    output_limit_bytes: int = Field(gt=0)
    git_executable_content_digest: str

    @field_validator("policy_version")
    @classmethod
    def validate_policy_version(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("policy version must be non-empty and trimmed")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("policy version must not contain control characters")
        return value

    @field_validator("git_executable_content_digest")
    @classmethod
    def validate_digest(cls, value: str) -> str:
        if re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
            raise ValueError("must be a lowercase SHA-256 digest")
        return value

    @field_validator("trusted_hosts")
    @classmethod
    def validate_trusted_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or value != tuple(sorted(set(value))):
            raise ValueError("trusted hosts must be a non-empty sorted unique tuple")
        if any(host != host.casefold() or not _is_dns_host(host) for host in value):
            raise ValueError("trusted hosts must contain canonical lowercase DNS names")
        return value


class AcquisitionStreamEvidence(BaseModel):
    """Digest and size facts for one bounded command stream, without its raw contents."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    captured_byte_count: int = Field(ge=0)
    total_byte_count: int = Field(ge=0)
    truncated: bool
    captured_digest: str

    @field_validator("captured_digest")
    @classmethod
    def validate_digest(cls, value: str) -> str:
        if re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
            raise ValueError("must be a lowercase SHA-256 digest")
        return value

    @model_validator(mode="after")
    def validate_sizes(self) -> Self:
        if self.captured_byte_count > self.total_byte_count:
            raise ValueError("captured bytes cannot exceed total bytes")
        if self.truncated != (self.captured_byte_count < self.total_byte_count):
            raise ValueError("truncation must agree with captured and total byte counts")
        return self


class AcquisitionCommandEvidence(BaseModel):
    """Host-independent evidence for one trusted Git command stage."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    stage: str
    process_started: bool
    process_terminal_reason: ProcessTerminalReason
    return_code: int | None
    duration_ms: int = Field(ge=0)
    stdout: AcquisitionStreamEvidence
    stderr: AcquisitionStreamEvidence
    monitored_directory_bytes: int | None = Field(default=None, ge=0)

    @field_validator("stage")
    @classmethod
    def validate_stage(cls, value: str) -> str:
        if re.fullmatch(r"[a-z][a-z0-9-]*", value) is None:
            raise ValueError("stage must be a stable lowercase identifier")
        return value


class RepositoryAcquisitionAttempt(BaseModel):
    """Persistable terminal acquisition evidence containing no host paths or raw output."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    started_at: datetime
    ended_at: datetime
    duration_ms: int = Field(ge=0)
    repository_spec_hash: str | None = None
    policy: RepositoryAcquisitionPolicyEvidence
    policy_hash: str
    git_version: str | None = None
    terminal_state: Literal["succeeded", "failed"]
    terminal_stage: str
    failure_kind: (
        Literal["policy_rejected", "command_failed", "validation_failed", "internal_error"] | None
    ) = None
    process_terminal_reason: ProcessTerminalReason | None = None
    cleanup_disposition: Literal[
        "retained",
        "not_created",
        "removed",
        "quarantined",
        "identity_mismatch",
        "cleanup_failed",
    ]
    cleanup_failure_kind: (
        Literal[
            "unsafe_parent",
            "identity_mismatch",
            "quarantine_failed",
            "removal_failed",
        ]
        | None
    ) = None
    commands: tuple[AcquisitionCommandEvidence, ...]
    success_metadata_hash: str | None = None

    @field_validator("started_at", "ended_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("timestamps must be timezone-aware UTC")
        return value

    @field_validator("repository_spec_hash", "policy_hash", "success_metadata_hash")
    @classmethod
    def validate_optional_digest(cls, value: str | None) -> str | None:
        if value is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
            raise ValueError("must be a lowercase SHA-256 digest")
        return value

    @field_validator("git_version")
    @classmethod
    def validate_git_version(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value or value != value.strip():
            raise ValueError("Git version must be non-empty and trimmed")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("Git version must not contain control characters")
        return value

    @field_validator("terminal_stage")
    @classmethod
    def validate_terminal_stage(cls, value: str) -> str:
        if re.fullmatch(r"[a-z][a-z0-9-]*", value) is None:
            raise ValueError("terminal stage must be a stable lowercase identifier")
        return value

    @model_validator(mode="after")
    def validate_terminal_consistency(self) -> Self:
        if self.ended_at < self.started_at:
            raise ValueError("attempt end must not precede its start")
        if self.policy_hash != canonical_model_digest(self.policy):
            raise ValueError("acquisition policy hash does not match its exact policy")
        if self.terminal_state == "succeeded":
            if self.failure_kind is not None or self.process_terminal_reason is not None:
                raise ValueError("successful attempts cannot contain failure state")
            if self.cleanup_disposition != "retained" or self.success_metadata_hash is None:
                raise ValueError("successful attempts must retain referenced acquisition metadata")
            if self.terminal_stage != "complete":
                raise ValueError("successful attempts require terminal stage 'complete'")
        else:
            if self.failure_kind is None or self.success_metadata_hash is not None:
                raise ValueError("failed attempts require a failure kind and no success metadata")
            if self.cleanup_disposition == "retained":
                raise ValueError("failed attempts cannot retain a usable destination")
        if (self.cleanup_failure_kind is None) != (
            self.cleanup_disposition not in {"quarantined", "identity_mismatch", "cleanup_failed"}
        ):
            raise ValueError("cleanup failure kind must agree with cleanup disposition")
        return self


class RepositoryAcquisitionMetadata(BaseModel):
    """Persistable acquisition evidence with no host-local path."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1"] = "1"
    acquired_at: datetime
    requested_url: str
    resolved_url: str
    requested_commit: str
    resolved_commit: str
    object_format: Literal["sha1", "sha256"]
    git_version: str
    acquisition_policy_version: str
    object_count: int = Field(ge=0)
    repository_size_bytes: int = Field(ge=0)
    object_database_size_bytes: int = Field(ge=0)
    redirect_count: Literal[0] = 0
    tag_refs_present: Literal[False] = False
    submodules_enabled: Literal[False] = False
    terminal_state: Literal["succeeded"] = "succeeded"

    @field_validator(
        "requested_url",
        "resolved_url",
        "requested_commit",
        "resolved_commit",
        "git_version",
        "acquisition_policy_version",
    )
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("must be a non-empty trimmed value")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("must not contain control characters")
        return value

    @field_validator("requested_url", "resolved_url")
    @classmethod
    def validate_repository_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.hostname is None:
            raise ValueError("repository URL must use HTTPS and include a hostname")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("repository URL must not contain credentials")
        try:
            port = parsed.port
        except ValueError as error:
            raise ValueError("repository URL contains an invalid port") from error
        if port not in {None, 443} or parsed.query or parsed.fragment:
            raise ValueError("repository URL must use default HTTPS without query or fragment")
        return value

    @field_validator("acquired_at")
    @classmethod
    def validate_acquired_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("must be timezone-aware UTC")
        return value

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.requested_url != self.resolved_url:
            raise ValueError(
                "redirect-free acquisition requires identical requested and resolved URLs"
            )
        if self.requested_commit != self.resolved_commit:
            raise ValueError("resolved commit must exactly match the requested full object ID")
        if _GIT_OBJECT_ID_PATTERN.fullmatch(self.resolved_commit) is None:
            raise ValueError("commit must be a full lowercase Git object ID")
        expected_format = "sha1" if len(self.resolved_commit) == 40 else "sha256"
        if self.object_format != expected_format:
            raise ValueError("object format does not match the resolved commit")
        return self


@dataclass(frozen=True, slots=True)
class RepositoryHandle:
    """Ephemeral local handle; never include this object in persisted metadata."""

    object_store: Path
    repository_url: str
    resolved_commit: str

    @property
    def bare_path(self) -> Path:
        """Expose the object store to trusted workspace orchestration."""

        return self.object_store


@dataclass(frozen=True, slots=True)
class AcquiredRepository:
    """Successful acquisition metadata paired with its local object-store handle."""

    metadata: RepositoryAcquisitionMetadata
    handle: RepositoryHandle


@dataclass(frozen=True, slots=True)
class RepositoryAcquisitionOutcome:
    """One terminal attempt paired with either a repository or a typed failure."""

    attempt: RepositoryAcquisitionAttempt
    acquired_repository: AcquiredRepository | None = None
    error: GitAcquisitionError | None = None

    def __post_init__(self) -> None:
        succeeded = self.attempt.terminal_state == "succeeded"
        if succeeded != (self.acquired_repository is not None):
            raise ValueError("attempt state must agree with acquired repository presence")
        if succeeded == (self.error is not None):
            raise ValueError("exactly one acquired repository or acquisition error is required")


@dataclass(slots=True)
class _AcquisitionProgress:
    commands: list[AcquisitionCommandEvidence]
    git_version: str | None = None


@dataclass(frozen=True, slots=True)
class _CleanupResult:
    disposition: Literal[
        "not_created", "removed", "quarantined", "identity_mismatch", "cleanup_failed"
    ]
    failure_kind: (
        Literal["unsafe_parent", "identity_mismatch", "quarantine_failed", "removal_failed"] | None
    ) = None


@dataclass(frozen=True, slots=True)
class _DestinationReservation:
    """Open descriptor and inode ownership for one acquisition-created directory."""

    path: Path
    parent_fd: int
    directory_fd: int
    parent_identity: tuple[int, int]
    directory_identity: tuple[int, int]


class _DestinationReservationError(GitPolicyError):
    """Destination-policy failure carrying cleanup evidence for a created path."""

    def __init__(self, reason: str, *, cleanup: _CleanupResult) -> None:
        self.cleanup = cleanup
        super().__init__("destination-policy", reason)


class GitRepositoryAcquirer:
    """Acquire and validate a bare repository without running repository code."""

    def __init__(
        self,
        *,
        runner: GitCommandRunner,
        policy: GitAcquisitionPolicy,
        clock: Callable[[], datetime],
        monotonic_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self._runner = runner
        self._policy = policy
        self._clock = clock
        self._monotonic_ns = monotonic_ns
        self._environment = _clean_git_environment()
        try:
            self._git_executable_identity = inspect_trusted_executable(self._policy.git_executable)
        except TrustedExecutableError as error:
            raise GitPolicyError(
                "executable-policy", "Git executable does not satisfy the trusted-file policy"
            ) from error

    def acquire(self, repository: RepositorySpec, *, destination: Path) -> AcquiredRepository:
        """Clone one exact commit or raise; use ``acquire_with_evidence`` to retain failures."""

        outcome = self.acquire_with_evidence(repository, destination=destination)
        if outcome.acquired_repository is not None:
            return outcome.acquired_repository
        if outcome.error is None:  # pragma: no cover - guarded by outcome invariants
            raise RuntimeError("failed acquisition outcome contains no error")
        raise outcome.error

    def acquire_with_evidence(
        self,
        repository: RepositorySpec,
        *,
        destination: Path,
    ) -> RepositoryAcquisitionOutcome:
        """Return host-path-free evidence for every success or failure terminal path."""

        started_at = self._clock()
        started_ns = self._monotonic_ns()
        policy_evidence = _policy_evidence(
            self._policy,
            self._git_executable_identity,
        )
        policy_hash = canonical_model_digest(policy_evidence)
        repository_spec_hash = _repository_spec_hash(repository)
        progress = _AcquisitionProgress(commands=[])
        reservation: _DestinationReservation | None = None

        try:
            try:
                parsed_url = _validate_repository_policy(repository, self._policy)
                reservation = _reserve_destination(
                    destination,
                    max_entries=self._policy.max_repository_entries,
                    max_depth=self._policy.max_repository_depth,
                )
                acquired = self._acquire_after_preflight(
                    repository,
                    reservation=reservation,
                    parsed_url=parsed_url,
                    progress=progress,
                )
            except Exception as caught:
                error = _normalise_acquisition_error(caught)
                if isinstance(caught, _DestinationReservationError):
                    cleanup = caught.cleanup
                elif reservation is not None:
                    cleanup = _cleanup_partial_destination(
                        reservation,
                        max_entries=self._policy.max_repository_entries,
                        max_depth=self._policy.max_repository_depth,
                    )
                else:
                    cleanup = _CleanupResult("not_created")
                if cleanup.disposition in {
                    "quarantined",
                    "identity_mismatch",
                    "cleanup_failed",
                }:
                    error.add_note(
                        "partial repository cleanup did not complete; the destination is unusable"
                    )
                ended_at = self._clock()
                attempt = RepositoryAcquisitionAttempt(
                    started_at=started_at,
                    ended_at=ended_at,
                    duration_ms=_elapsed_ms(started_ns, self._monotonic_ns()),
                    repository_spec_hash=repository_spec_hash,
                    policy=policy_evidence,
                    policy_hash=policy_hash,
                    git_version=progress.git_version,
                    terminal_state="failed",
                    terminal_stage=error.stage,
                    failure_kind=_failure_kind(error, caught),
                    process_terminal_reason=error.process_reason,
                    cleanup_disposition=cleanup.disposition,
                    cleanup_failure_kind=cleanup.failure_kind,
                    commands=tuple(progress.commands),
                )
                return RepositoryAcquisitionOutcome(attempt=attempt, error=error)

            ended_at = self._clock()
            attempt = RepositoryAcquisitionAttempt(
                started_at=started_at,
                ended_at=ended_at,
                duration_ms=_elapsed_ms(started_ns, self._monotonic_ns()),
                repository_spec_hash=repository_spec_hash,
                policy=policy_evidence,
                policy_hash=policy_hash,
                git_version=progress.git_version,
                terminal_state="succeeded",
                terminal_stage="complete",
                cleanup_disposition="retained",
                commands=tuple(progress.commands),
                success_metadata_hash=canonical_model_digest(acquired.metadata),
            )
            return RepositoryAcquisitionOutcome(attempt=attempt, acquired_repository=acquired)
        finally:
            if reservation is not None:
                _close_reservation(reservation)

    def _acquire_after_preflight(
        self,
        repository: RepositorySpec,
        *,
        reservation: _DestinationReservation,
        parsed_url: SplitResult,
        progress: _AcquisitionProgress,
    ) -> AcquiredRepository:
        """Run acquisition after request and destination policy checks have succeeded."""

        destination = reservation.path

        git_version = _one_output_line(
            self._run(
                "git-version",
                (str(self._policy.git_executable), "--version"),
                cwd=destination.parent,
                progress=progress,
            ).stdout,
            stage="git-version",
        )
        progress.git_version = git_version

        clone_command = self._git_command(
            "clone",
            "--bare",
            "--origin=origin",
            "--no-tags",
            "--reject-shallow",
            "--no-recurse-submodules",
            "--config",
            "remote.origin.tagOpt=--no-tags",
            "--",
            repository.repository_url,
            str(destination),
        )
        clone_result = self._run(
            "clone",
            clone_command,
            cwd=destination.parent,
            directory_limit=DirectorySizeLimit(
                path=destination,
                max_bytes=self._policy.max_repository_bytes,
                allow_missing=False,
                max_entries=self._policy.max_repository_entries,
                max_depth=self._policy.max_repository_depth,
            ),
            progress=progress,
        )
        repository_size_bytes = clone_result.monitored_directory_bytes
        if repository_size_bytes is None:
            raise GitAcquisitionError("clone", "repository byte monitoring produced no measurement")
        if repository_size_bytes > self._policy.max_repository_bytes:
            raise GitAcquisitionError("clone", "repository bytes exceed policy limit")
        _validate_destination_after_clone(reservation)

        remote_result = self._run(
            "remote-url",
            self._repository_command(destination, "remote", "get-url", "--all", "origin"),
            cwd=destination,
            progress=progress,
        )
        resolved_url = _one_output_line(remote_result.stdout, stage="remote-url")
        _validate_resolved_url(resolved_url, repository.repository_url, parsed_url, self._policy)

        shallow_result = self._run(
            "shallow-policy",
            self._repository_command(destination, "rev-parse", "--is-shallow-repository"),
            cwd=destination,
            progress=progress,
        )
        if _one_output_line(shallow_result.stdout, stage="shallow-policy") != "false":
            raise GitAcquisitionError("shallow-policy", "shallow repositories are forbidden")

        object_format_result = self._run(
            "object-format",
            self._repository_command(destination, "rev-parse", "--show-object-format=storage"),
            cwd=destination,
            progress=progress,
        )
        object_format = _one_output_line(object_format_result.stdout, stage="object-format")
        normalized_object_format: Literal["sha1", "sha256"]
        if object_format == "sha1":
            normalized_object_format = "sha1"
        elif object_format == "sha256":
            normalized_object_format = "sha256"
        else:
            raise GitAcquisitionError(
                "object-format", "repository uses an unsupported object format"
            )

        commit_expression = f"{repository.base_commit}^{{commit}}"
        resolved_result = self._run(
            "resolve-commit",
            self._repository_command(
                destination,
                "rev-parse",
                "--verify",
                "--end-of-options",
                commit_expression,
            ),
            cwd=destination,
            progress=progress,
        )
        resolved_commit = _one_output_line(resolved_result.stdout, stage="resolve-commit")
        if _GIT_OBJECT_ID_PATTERN.fullmatch(resolved_commit) is None:
            raise GitAcquisitionError("resolve-commit", "Git returned a non-canonical object ID")
        if resolved_commit != repository.base_commit:
            raise GitAcquisitionError(
                "resolve-commit", "resolved commit does not exactly match the requested object ID"
            )
        expected_commit_length = 40 if normalized_object_format == "sha1" else 64
        if len(resolved_commit) != expected_commit_length:
            raise GitAcquisitionError(
                "resolve-commit", "resolved commit length does not match repository object format"
            )

        self._run(
            "connectivity",
            self._repository_command(
                destination,
                "fsck",
                "--connectivity-only",
                "--no-dangling",
                resolved_commit,
            ),
            cwd=destination,
            progress=progress,
        )

        object_result = self._run(
            "object-accounting",
            self._repository_command(destination, "count-objects", "-v"),
            cwd=destination,
            progress=progress,
        )
        object_count, object_database_size_bytes = _parse_object_accounting(object_result.stdout)
        if object_count > self._policy.max_object_count:
            raise GitAcquisitionError(
                "object-accounting",
                f"object count {object_count} exceeds policy limit {self._policy.max_object_count}",
            )
        if object_database_size_bytes > self._policy.max_repository_bytes:
            raise GitAcquisitionError(
                "object-accounting",
                "repository object bytes exceed policy limit",
            )

        tag_result = self._run(
            "tag-policy",
            self._repository_command(
                destination, "for-each-ref", "--format=%(refname)", "refs/tags"
            ),
            cwd=destination,
            progress=progress,
        )
        if tag_result.stdout.strip():
            raise GitAcquisitionError(
                "tag-policy", "clone contains tag references despite --no-tags"
            )

        tree_result = self._run(
            "submodule-policy",
            self._repository_command(
                destination,
                "ls-tree",
                "-r",
                "--full-tree",
                "--format=%(objectmode)",
                resolved_commit,
            ),
            cwd=destination,
            progress=progress,
        )
        _reject_gitlinks(tree_result.stdout)

        metadata = RepositoryAcquisitionMetadata(
            acquired_at=self._clock(),
            requested_url=repository.repository_url,
            resolved_url=resolved_url,
            requested_commit=repository.base_commit,
            resolved_commit=resolved_commit,
            object_format=normalized_object_format,
            git_version=git_version,
            acquisition_policy_version=self._policy.policy_version,
            object_count=object_count,
            repository_size_bytes=repository_size_bytes,
            object_database_size_bytes=object_database_size_bytes,
        )
        _validate_destination_identity(reservation)
        return AcquiredRepository(
            metadata=metadata,
            handle=RepositoryHandle(
                object_store=destination,
                repository_url=metadata.resolved_url,
                resolved_commit=metadata.resolved_commit,
            ),
        )

    def _git_command(self, *arguments: str) -> tuple[str, ...]:
        return (
            str(self._policy.git_executable),
            "-c",
            "credential.helper=",
            "-c",
            "credential.interactive=never",
            "-c",
            f"core.attributesFile={os.devnull}",
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "filter.lfs.clean=",
            "-c",
            "filter.lfs.smudge=",
            "-c",
            "filter.lfs.process=",
            "-c",
            "filter.lfs.required=false",
            "-c",
            "protocol.allow=never",
            "-c",
            "protocol.https.allow=always",
            "-c",
            "http.followRedirects=false",
            "-c",
            "http.proxy=",
            "-c",
            "submodule.recurse=false",
            "-c",
            "fetch.recurseSubmodules=false",
            "-c",
            "init.templateDir=",
            *arguments,
        )

    def _repository_command(self, destination: Path, *arguments: str) -> tuple[str, ...]:
        return self._git_command("-C", str(destination), *arguments)

    def _run(
        self,
        stage: str,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        progress: _AcquisitionProgress,
        directory_limit: DirectorySizeLimit | None = None,
    ) -> GitCommandResult:
        try:
            require_unchanged_trusted_executable(
                self._policy.git_executable,
                self._git_executable_identity,
            )
        except TrustedExecutableError as error:
            raise GitAcquisitionError(
                stage, "trusted Git executable identity changed before invocation"
            ) from error
        try:
            result = self._runner.run(
                argv,
                cwd=cwd,
                environment=self._environment,
                timeout_ms=self._policy.command_timeout_ms,
                output_limit_bytes=self._policy.output_limit_bytes,
                directory_limit=directory_limit,
            )
        except Exception as error:
            progress.commands.append(_failed_runner_evidence(stage))
            try:
                require_unchanged_trusted_executable(
                    self._policy.git_executable,
                    self._git_executable_identity,
                )
            except TrustedExecutableError as identity_error:
                raise GitAcquisitionError(
                    stage,
                    "trusted Git executable identity changed during failed invocation",
                ) from identity_error
            raise GitAcquisitionError(
                stage,
                "trusted Git runner failed before returning a result",
                process_reason=ProcessTerminalReason.START_FAILED,
            ) from error
        try:
            require_unchanged_trusted_executable(
                self._policy.git_executable,
                self._git_executable_identity,
            )
        except TrustedExecutableError as error:
            try:
                progress.commands.append(_command_evidence(stage, result))
            except ValueError as evidence_error:
                raise GitAcquisitionError(
                    stage,
                    "trusted Git executable changed and command evidence was inconsistent",
                    returncode=result.returncode,
                ) from evidence_error
            raise GitAcquisitionError(
                stage,
                "trusted Git executable identity changed during invocation",
                returncode=result.returncode,
            ) from error
        try:
            progress.commands.append(_command_evidence(stage, result))
        except ValueError as error:
            raise GitAcquisitionError(
                stage,
                "trusted Git runner returned inconsistent bounded-stream metadata",
                returncode=result.returncode,
                process_reason=result.terminal_reason,
            ) from error
        if result.terminal_reason is not ProcessTerminalReason.EXITED:
            raise GitAcquisitionError(
                stage,
                f"command ended with {result.terminal_reason.value}",
                returncode=result.returncode,
                process_reason=result.terminal_reason,
            )
        if result.stdout_truncated or result.stderr_truncated:
            raise GitAcquisitionError(
                stage,
                "command output exceeded its bound",
                returncode=result.returncode,
                process_reason=result.terminal_reason,
            )
        if result.decoding_error:
            raise GitAcquisitionError(
                stage,
                "command output is not valid UTF-8",
                returncode=result.returncode,
                process_reason=result.terminal_reason,
            )
        if result.returncode != 0:
            raise GitAcquisitionError(
                stage,
                "command failed",
                returncode=result.returncode,
                process_reason=result.terminal_reason,
            )
        return result


def _policy_evidence(
    policy: GitAcquisitionPolicy,
    executable: TrustedExecutableIdentity,
) -> RepositoryAcquisitionPolicyEvidence:
    return RepositoryAcquisitionPolicyEvidence(
        policy_version=policy.policy_version,
        trusted_hosts=tuple(sorted(policy.trusted_hosts)),
        max_object_count=policy.max_object_count,
        max_repository_bytes=policy.max_repository_bytes,
        max_repository_entries=policy.max_repository_entries,
        max_repository_depth=policy.max_repository_depth,
        command_timeout_ms=policy.command_timeout_ms,
        output_limit_bytes=policy.output_limit_bytes,
        git_executable_content_digest=executable.content_digest,
    )


def _repository_spec_hash(repository: RepositorySpec) -> str | None:
    if not isinstance(repository, RepositorySpec):
        return None
    try:
        return canonical_model_digest(repository)
    except (TypeError, ValueError):
        return None


def _elapsed_ms(started_ns: int, ended_ns: int) -> int:
    return max(0, (ended_ns - started_ns) // 1_000_000)


def _normalise_acquisition_error(error: Exception) -> GitAcquisitionError:
    if isinstance(error, GitAcquisitionError):
        return error
    normalised = GitAcquisitionError("internal", "unexpected trusted acquisition failure")
    normalised.__cause__ = error
    return normalised


def _failure_kind(
    error: GitAcquisitionError,
    original: Exception,
) -> Literal["policy_rejected", "command_failed", "validation_failed", "internal_error"]:
    if isinstance(error, GitPolicyError):
        return "policy_rejected"
    if not isinstance(original, GitAcquisitionError):
        return "internal_error"
    if error.process_reason is not None:
        return "command_failed"
    return "validation_failed"


def _command_evidence(stage: str, result: GitCommandResult) -> AcquisitionCommandEvidence:
    return AcquisitionCommandEvidence(
        stage=stage,
        process_started=result.process_started,
        process_terminal_reason=result.terminal_reason,
        return_code=result.returncode,
        duration_ms=result.duration_ms,
        stdout=_stream_evidence(
            result.stdout,
            captured_byte_count=result.stdout_captured_bytes,
            total_byte_count=result.stdout_total_bytes,
            truncated=result.stdout_truncated,
            digest=result.stdout_digest,
        ),
        stderr=_stream_evidence(
            result.stderr,
            captured_byte_count=result.stderr_captured_bytes,
            total_byte_count=result.stderr_total_bytes,
            truncated=result.stderr_truncated,
            digest=result.stderr_digest,
        ),
        monitored_directory_bytes=result.monitored_directory_bytes,
    )


def _stream_evidence(
    value: str,
    *,
    captured_byte_count: int | None,
    total_byte_count: int | None,
    truncated: bool,
    digest: str | None,
) -> AcquisitionStreamEvidence:
    encoded = value.encode("utf-8")
    captured_bytes = len(encoded) if captured_byte_count is None else captured_byte_count
    total_bytes = captured_bytes + int(truncated) if total_byte_count is None else total_byte_count
    return AcquisitionStreamEvidence(
        captured_byte_count=captured_bytes,
        total_byte_count=total_bytes,
        truncated=truncated,
        captured_digest=digest or sha256_digest(encoded),
    )


def _failed_runner_evidence(stage: str) -> AcquisitionCommandEvidence:
    empty = AcquisitionStreamEvidence(
        captured_byte_count=0,
        total_byte_count=0,
        truncated=False,
        captured_digest=sha256_digest(b""),
    )
    return AcquisitionCommandEvidence(
        stage=stage,
        process_started=False,
        process_terminal_reason=ProcessTerminalReason.START_FAILED,
        return_code=None,
        duration_ms=0,
        stdout=empty,
        stderr=empty,
    )


def _cleanup_partial_destination(
    reservation: _DestinationReservation,
    *,
    max_entries: int,
    max_depth: int,
) -> _CleanupResult:
    """Quarantine and remove only the exact directory created by this acquisition."""

    try:
        parent_metadata = os.fstat(reservation.parent_fd)
    except Exception:
        return _CleanupResult("cleanup_failed", "unsafe_parent")
    if _metadata_identity(parent_metadata) != reservation.parent_identity:
        return _CleanupResult("cleanup_failed", "unsafe_parent")

    try:
        current = os.stat(
            reservation.path.name,
            dir_fd=reservation.parent_fd,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return _CleanupResult("identity_mismatch", "identity_mismatch")
    except Exception:
        return _CleanupResult("cleanup_failed", "quarantine_failed")
    if _metadata_identity(current) != reservation.directory_identity:
        return _CleanupResult("identity_mismatch", "identity_mismatch")

    try:
        quarantine_name = f".patchproof-quarantine-{secrets.token_hex(16)}"
        os.rename(
            reservation.path.name,
            quarantine_name,
            src_dir_fd=reservation.parent_fd,
            dst_dir_fd=reservation.parent_fd,
        )
        quarantined = os.stat(
            quarantine_name,
            dir_fd=reservation.parent_fd,
            follow_symlinks=False,
        )
    except Exception:
        return _CleanupResult("cleanup_failed", "quarantine_failed")
    if _metadata_identity(quarantined) != reservation.directory_identity:
        return _CleanupResult("identity_mismatch", "identity_mismatch")

    try:
        _remove_entry_no_follow(
            reservation.parent_fd,
            quarantine_name,
            expected_identity=reservation.directory_identity,
            max_entries=max_entries,
            max_depth=max_depth,
        )
    except Exception:
        return _CleanupResult("quarantined", "removal_failed")
    return _CleanupResult("removed")


def _close_reservation(reservation: _DestinationReservation) -> None:
    with suppress(OSError):
        os.close(reservation.directory_fd)
    with suppress(OSError):
        os.close(reservation.parent_fd)


def _open_owner_only_directory(path: Path) -> int:
    if (
        os.name != "posix"
        or not path.is_absolute()
        or path.anchor != os.path.sep
        or ".." in path.parts
    ):
        raise OSError("safe directory traversal is unavailable")
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_flag = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory_flag is None:
        raise OSError("safe directory traversal is unavailable")
    flags = os.O_RDONLY | no_follow | directory_flag | getattr(os, "O_CLOEXEC", 0)
    current_fd = os.open(os.path.sep, flags)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        metadata = os.fstat(current_fd)
        if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
            raise OSError("directory has an unexpected owner")
        if stat.S_IMODE(metadata.st_mode) != 0o700:
            raise OSError("directory is not owner-only")
        return current_fd
    except Exception:
        os.close(current_fd)
        raise


def _remove_entry_no_follow(
    parent_fd: int,
    name: str,
    *,
    expected_identity: tuple[int, int],
    max_entries: int,
    max_depth: int,
) -> None:
    """Remove an inode-bound tree iteratively without crossing links or filesystems."""

    flags = _directory_open_flags()
    root_fd = os.open(name, flags, dir_fd=parent_fd)
    try:
        root_metadata = os.fstat(root_fd)
    except Exception:
        os.close(root_fd)
        raise
    if _metadata_identity(root_metadata) != expected_identity:
        os.close(root_fd)
        raise OSError("cleanup root identity changed")
    root_device = root_metadata.st_dev
    try:
        root_entries = os.scandir(root_fd)
    except Exception:
        os.close(root_fd)
        raise

    entry_count = 0
    frames = [(parent_fd, name, root_fd, root_entries, 0)]
    try:
        while frames:
            containing_fd, entry_name, directory_fd, entries, depth = frames[-1]
            try:
                entry = next(entries)
            except StopIteration:
                current = os.stat(entry_name, dir_fd=containing_fd, follow_symlinks=False)
                opened = os.fstat(directory_fd)
                if _metadata_identity(current) != _metadata_identity(opened):
                    raise OSError("cleanup directory identity changed") from None
                entries.close()
                os.close(directory_fd)
                frames.pop()
                os.rmdir(entry_name, dir_fd=containing_fd)
                continue

            entry_count += 1
            if entry_count > max_entries:
                raise OSError("cleanup tree exceeded its entry limit")
            entry_depth = depth + 1
            if entry_depth > max_depth:
                raise OSError("cleanup tree exceeded its depth limit")

            try:
                metadata = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if metadata.st_dev != root_device:
                raise OSError("cleanup tree crossed a filesystem boundary")
            if stat.S_ISDIR(metadata.st_mode):
                try:
                    child_fd = os.open(entry.name, flags, dir_fd=directory_fd)
                except FileNotFoundError:
                    continue
                opened = os.fstat(child_fd)
                if _metadata_identity(opened) != _metadata_identity(metadata):
                    os.close(child_fd)
                    raise OSError("cleanup entry identity changed")
                try:
                    child_entries = os.scandir(child_fd)
                except Exception:
                    os.close(child_fd)
                    raise
                frames.append((directory_fd, entry.name, child_fd, child_entries, entry_depth))
                continue

            current = os.stat(entry.name, dir_fd=directory_fd, follow_symlinks=False)
            if _metadata_identity(current) != _metadata_identity(metadata):
                raise OSError("cleanup entry identity changed")
            os.unlink(entry.name, dir_fd=directory_fd)
    finally:
        for _containing_fd, _entry_name, directory_fd, entries, _depth in reversed(frames):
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
        raise OSError("safe directory traversal is unavailable")
    return os.O_RDONLY | no_follow | directory_flag | close_on_exec


def _metadata_identity(metadata: os.stat_result) -> tuple[int, int]:
    return metadata.st_dev, metadata.st_ino


def _clean_git_environment() -> Mapping[str, str]:
    environment = {
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_ASKPASS": "/usr/bin/false",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_PROTOCOL_FROM_USER": "0",
        "GIT_SSH_COMMAND": "/usr/bin/false",
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
        "HOME": "/nonexistent/patchproof",
        "LANG": "C",
        "LC_ALL": "C",
        "SSH_ASKPASS": "/usr/bin/false",
        "XDG_CONFIG_HOME": "/nonexistent/patchproof",
    }
    return MappingProxyType(environment)


def _validate_repository_policy(
    repository: RepositorySpec, policy: GitAcquisitionPolicy
) -> SplitResult:
    if not isinstance(repository, RepositorySpec):
        raise GitPolicyError("input-policy", "repository must be a validated RepositorySpec")
    if repository.vcs_type != "git":
        raise GitPolicyError("input-policy", "only Git repositories are supported")
    if _GIT_OBJECT_ID_PATTERN.fullmatch(repository.base_commit) is None:
        raise GitPolicyError("input-policy", "base commit must be a full lowercase object ID")
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in repository.repository_url
    ):
        raise GitPolicyError(
            "input-policy",
            "repository URL must not contain whitespace or control characters",
        )

    parsed = urlsplit(repository.repository_url)
    if parsed.scheme != "https" or parsed.hostname is None:
        raise GitPolicyError("input-policy", "repository URL must be HTTPS with a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise GitPolicyError("input-policy", "repository URL must not contain credentials")
    try:
        port = parsed.port
    except ValueError as error:
        raise GitPolicyError("input-policy", "repository URL contains an invalid port") from error
    if port not in {None, 443}:
        raise GitPolicyError("input-policy", "repository URL must use the default HTTPS port")
    if parsed.query or parsed.fragment:
        raise GitPolicyError("input-policy", "repository URL must not contain a query or fragment")

    host = _canonical_hostname(parsed.hostname)
    if host not in policy.trusted_hosts:
        raise GitPolicyError("input-policy", f"repository host {host!r} is not trusted")
    return parsed


def _canonical_hostname(host: str) -> str:
    if host.endswith("."):
        raise GitPolicyError("input-policy", "repository hostname must not end with a dot")
    try:
        canonical = host.encode("idna").decode("ascii").casefold()
    except UnicodeError as error:
        raise GitPolicyError("input-policy", "repository hostname is not valid IDNA") from error
    if not _is_dns_host(canonical):
        raise GitPolicyError("input-policy", "repository hostname is not a canonical DNS name")
    return canonical


def _is_dns_host(host: str) -> bool:
    if len(host) > 253:
        return False
    labels = host.split(".")
    return all(
        0 < len(label) <= 63 and _DNS_LABEL_PATTERN.fullmatch(label) is not None for label in labels
    )


def _validate_resolved_url(
    resolved_url: str,
    requested_url: str,
    requested_parts: SplitResult,
    policy: GitAcquisitionPolicy,
) -> None:
    if resolved_url != requested_url:
        raise GitAcquisitionError("remote-url", "resolved remote differs from the requested URL")
    resolved_parts = urlsplit(resolved_url)
    if resolved_parts.hostname is None:
        raise GitAcquisitionError("remote-url", "resolved remote has no hostname")
    resolved_host = _canonical_hostname(resolved_parts.hostname)
    requested_host = _canonical_hostname(requested_parts.hostname or "")
    if resolved_host != requested_host or resolved_host not in policy.trusted_hosts:
        raise GitAcquisitionError(
            "remote-url", "resolved remote host does not match trusted origin"
        )


def _reserve_destination(
    destination: Path,
    *,
    max_entries: int,
    max_depth: int,
) -> _DestinationReservation:
    """Create and descriptor-pin the exact empty directory that Git may populate."""

    if (
        not destination.is_absolute()
        or destination.anchor != os.path.sep
        or ".." in destination.parts
    ):
        raise GitPolicyError(
            "destination-policy", "destination must be an absolute normalized path"
        )
    try:
        parent_fd = _open_owner_only_directory(destination.parent)
    except OSError as error:
        raise GitPolicyError("destination-policy", "destination parent is unavailable") from error

    directory_fd: int | None = None
    created_identity: tuple[int, int] | None = None
    reservation: _DestinationReservation | None = None
    completed = False
    try:
        try:
            os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise GitPolicyError("destination-policy", "destination must not already exist")

        try:
            os.mkdir(destination.name, mode=0o700, dir_fd=parent_fd)
        except FileExistsError as error:
            raise GitPolicyError(
                "destination-policy", "destination must not already exist"
            ) from error
        try:
            created = os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as error:
            raise _DestinationReservationError(
                "could not identify the created destination",
                cleanup=_CleanupResult("cleanup_failed", "quarantine_failed"),
            ) from error
        created_identity = _metadata_identity(created)
        directory_fd = os.open(destination.name, _directory_open_flags(), dir_fd=parent_fd)
        metadata = os.fstat(directory_fd)
        if _metadata_identity(metadata) != created_identity:
            raise GitPolicyError("destination-policy", "reserved destination identity changed")
        parent_metadata = os.fstat(parent_fd)
        reservation = _DestinationReservation(
            path=destination,
            parent_fd=parent_fd,
            directory_fd=directory_fd,
            parent_identity=_metadata_identity(parent_metadata),
            directory_identity=created_identity,
        )
        if not stat.S_ISDIR(metadata.st_mode):
            raise GitPolicyError("destination-policy", "Git destination is not a real directory")
        if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
            raise GitPolicyError("destination-policy", "Git destination has an unexpected owner")
        os.fchmod(directory_fd, 0o700)
        metadata = os.fstat(directory_fd)
        _validate_owned_destination_metadata(metadata, stage="destination-policy")
        current = os.stat(destination.name, dir_fd=parent_fd, follow_symlinks=False)
        if _metadata_identity(current) != _metadata_identity(metadata):
            raise GitPolicyError("destination-policy", "reserved destination identity changed")
        completed = True
        return reservation
    except _DestinationReservationError:
        raise
    except GitPolicyError as error:
        if created_identity is None:
            raise
        cleanup = (
            _cleanup_partial_destination(
                reservation,
                max_entries=max_entries,
                max_depth=max_depth,
            )
            if reservation is not None
            else _cleanup_empty_created_destination(
                parent_fd,
                destination.name,
                expected_identity=created_identity,
            )
        )
        raise _DestinationReservationError(error.reason, cleanup=cleanup) from error
    except OSError as error:
        if created_identity is None:
            raise GitPolicyError("destination-policy", "could not reserve destination") from error
        cleanup = (
            _cleanup_partial_destination(
                reservation,
                max_entries=max_entries,
                max_depth=max_depth,
            )
            if reservation is not None
            else _cleanup_empty_created_destination(
                parent_fd,
                destination.name,
                expected_identity=created_identity,
            )
        )
        raise _DestinationReservationError(
            "could not reserve destination", cleanup=cleanup
        ) from error
    finally:
        if not completed:
            if directory_fd is not None:
                with suppress(OSError):
                    os.close(directory_fd)
            with suppress(OSError):
                os.close(parent_fd)


def _cleanup_empty_created_destination(
    parent_fd: int,
    name: str,
    *,
    expected_identity: tuple[int, int],
) -> _CleanupResult:
    """Remove an acquisition-created empty directory only while its inode still matches."""

    try:
        current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return _CleanupResult("identity_mismatch", "identity_mismatch")
    except Exception:
        return _CleanupResult("cleanup_failed", "quarantine_failed")
    if _metadata_identity(current) != expected_identity:
        return _CleanupResult("identity_mismatch", "identity_mismatch")
    try:
        os.rmdir(name, dir_fd=parent_fd)
    except Exception:
        return _CleanupResult("cleanup_failed", "removal_failed")
    return _CleanupResult("removed")


def _validate_destination_after_clone(reservation: _DestinationReservation) -> None:
    _validate_destination_identity(reservation)
    try:
        os.fchmod(reservation.directory_fd, 0o700)
        metadata = os.fstat(reservation.directory_fd)
    except OSError as error:
        raise GitAcquisitionError("clone", "cannot restrict destination permissions") from error
    _validate_owned_destination_metadata(metadata, stage="clone")
    _validate_destination_identity(reservation)


def _validate_destination_identity(reservation: _DestinationReservation) -> None:
    try:
        parent_metadata = os.fstat(reservation.parent_fd)
        opened_metadata = os.fstat(reservation.directory_fd)
        current_metadata = os.stat(
            reservation.path.name,
            dir_fd=reservation.parent_fd,
            follow_symlinks=False,
        )
    except OSError as error:
        raise GitAcquisitionError("clone", "reserved destination is unavailable") from error
    if _metadata_identity(parent_metadata) != reservation.parent_identity:
        raise GitAcquisitionError("clone", "reserved destination parent identity changed")
    if (
        _metadata_identity(opened_metadata) != reservation.directory_identity
        or _metadata_identity(current_metadata) != reservation.directory_identity
    ):
        raise GitAcquisitionError("clone", "reserved destination identity changed")
    _validate_owned_destination_metadata(opened_metadata, stage="clone")


def _validate_owned_destination_metadata(metadata: os.stat_result, *, stage: str) -> None:
    error_type = GitPolicyError if stage == "destination-policy" else GitAcquisitionError
    if not stat.S_ISDIR(metadata.st_mode):
        raise error_type(stage, "Git destination is not a real directory")
    if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
        raise error_type(stage, "Git destination has an unexpected owner")
    if stat.S_IMODE(metadata.st_mode) != 0o700:
        raise error_type(stage, "Git destination is not owner-only")


def _one_output_line(stdout: str, *, stage: str) -> str:
    lines = stdout.splitlines()
    if len(lines) != 1 or not lines[0] or lines[0] != lines[0].strip():
        raise GitAcquisitionError(stage, "Git returned an invalid single-line response")
    if any(ord(character) < 32 or ord(character) == 127 for character in lines[0]):
        raise GitAcquisitionError(stage, "Git response contains control characters")
    return lines[0]


def _parse_object_accounting(stdout: str) -> tuple[int, int]:
    values: dict[str, int] = {}
    for line in stdout.splitlines():
        key, separator, raw_value = line.partition(": ")
        if not separator:
            raise GitAcquisitionError("object-accounting", "malformed count-objects output")
        if key == "alternate":
            raise GitAcquisitionError("object-accounting", "alternate object stores are forbidden")
        if key not in _COUNT_OBJECT_KEYS:
            continue
        if key in values or not raw_value.isascii() or not raw_value.isdecimal():
            raise GitAcquisitionError("object-accounting", "invalid count-objects value")
        try:
            values[key] = int(raw_value)
        except ValueError as error:
            raise GitAcquisitionError(
                "object-accounting", "invalid count-objects integer"
            ) from error

    if not _REQUIRED_COUNT_OBJECT_KEYS.issubset(values):
        raise GitAcquisitionError("object-accounting", "incomplete count-objects output")
    if values.get("garbage", 0) != 0 or values.get("size-garbage", 0) != 0:
        raise GitAcquisitionError("object-accounting", "repository contains garbage objects")
    if values.get("prune-packable", 0) != 0:
        raise GitAcquisitionError("object-accounting", "repository contains prune-packable objects")

    object_count = values["count"] + values["in-pack"]
    repository_size_bytes = (values["size"] + values["size-pack"]) * _KIB
    return object_count, repository_size_bytes


def _reject_gitlinks(stdout: str) -> None:
    for mode in stdout.splitlines():
        if _TREE_MODE_PATTERN.fullmatch(mode) is None:
            raise GitAcquisitionError("submodule-policy", "Git returned an invalid tree mode")
        if mode == "160000":
            raise GitAcquisitionError("submodule-policy", "base tree contains a forbidden gitlink")


__all__ = [
    "AcquiredRepository",
    "AcquisitionCommandEvidence",
    "AcquisitionStreamEvidence",
    "BoundedGitCommandRunner",
    "GitAcquisitionError",
    "GitAcquisitionPolicy",
    "GitCommandResult",
    "GitCommandRunner",
    "GitPolicyError",
    "GitRepositoryAcquirer",
    "RepositoryAcquisitionAttempt",
    "RepositoryAcquisitionMetadata",
    "RepositoryAcquisitionOutcome",
    "RepositoryAcquisitionPolicyEvidence",
    "RepositoryHandle",
]
