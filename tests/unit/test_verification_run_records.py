"""Tests for trusted verification-run construction and immutable input identity."""

from __future__ import annotations

import inspect
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import BaseModel, ValidationError

from patchproof.artifacts import ArtifactReference
from patchproof.sandbox.models import (
    NetworkPolicy,
    SandboxIdentity,
    SandboxLimits,
    ToolVersion,
    VerificationRun,
    VerificationRunStatus,
)
from patchproof.serialization import (
    canonical_json_bytes,
    canonical_model_digest,
    sha256_digest,
)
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
    OriginalTestHarnessConfiguration,
    VerificationInputIdentity,
    VerificationRunConstructionError,
    VerificationRunCreation,
    VerifierSourceIdentity,
    create_original_test_harness_configuration,
    create_running_verification_run,
    validate_verification_run_creation,
)

NOW = datetime(2026, 7, 29, 10, 30, tzinfo=UTC)
BASE_COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40
PATCH_DIGEST = "sha256:" + ("c" * 64)
OTHER_DIGEST = "sha256:" + ("d" * 64)
IMAGE_DIGEST = "sha256:" + ("e" * 64)
VERIFIER_REVISION = "f" * 40
IMAGE = f"registry.example/patchproof-python@{IMAGE_DIGEST}"


def _task_and_candidate() -> tuple[LoadedTaskManifest, PatchCandidate]:
    provenance = SourceProvenance(
        source_name="unit-fixture",
        source_record_id="record-1",
        imported_at=NOW,
        importer_version="tests@1",
    )
    manifest = TaskManifest(
        schema_version="1",
        task_id="fixture/run-records",
        revision=3,
        title="Construct an immutable verification run",
        issue=IssueSpec(
            description="Retain exact construction provenance.",
            source_type="fixture",
            source_id="fixture-1",
        ),
        repository=RepositorySpec(
            schema_version="1",
            repository_url="https://github.com/example/project.git",
            base_commit=BASE_COMMIT,
            vcs_type="git",
            checkout_subdirectory="source",
            python_version="3.12",
            environment_image=IMAGE,
        ),
        original_test_commands=(
            TestCommand(argv=("python", "-m", "pytest", "-q"), working_directory="tests"),
        ),
        source_provenance=provenance,
    )
    canonical = canonical_json_bytes(manifest)
    task = LoadedTaskManifest(
        manifest=manifest,
        manifest_hash=canonical_model_digest(manifest),
        source_hash=sha256_digest(canonical),
        source_size_bytes=len(canonical),
        source_format="json",
        source_label="fixture.json",
        original_bytes=canonical,
        canonical_bytes=canonical,
    )
    patch_reference = ArtifactReference(
        digest=PATCH_DIGEST,
        byte_count=123,
        media_type="text/x-diff",
        producer="agent-run-1",
        logical_name="candidates/candidate-1.diff",
    )
    candidate = PatchCandidate(
        schema_version="1",
        candidate_id="candidate-1",
        task_id=manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=BASE_COMMIT,
        patch_artefact=patch_reference,
        patch_format="unified_diff",
        patch_hash=PATCH_DIGEST,
        producer_type="agent",
        recorded_at=NOW,
        source_provenance=provenance,
        agent_run_id="agent-run-1",
    )
    return task, candidate


def _sandbox() -> SandboxIdentity:
    return SandboxIdentity(
        policy_name="docker-local",
        policy_version="docker-local-v1",
        limits=SandboxLimits(
            cpu_millicores=1500,
            memory_bytes=512 * 1024 * 1024,
            swap_bytes=0,
            process_limit=128,
            open_file_limit=512,
            writable_storage_bytes=256 * 1024 * 1024,
            stdout_max_bytes=2 * 1024 * 1024,
            stderr_max_bytes=3 * 1024 * 1024,
            timeout_ms=90_000,
            network_policy=NetworkPolicy.NONE,
        ),
        capability_warnings=("writable storage uses polling",),
    )


def _configuration() -> OriginalTestHarnessConfiguration:
    return create_original_test_harness_configuration(
        sandbox=_sandbox(),
        writable_tmpfs_bytes=32 * 1024 * 1024,
        run_as_uid=1000,
        run_as_gid=1001,
        max_patch_bytes=4 * 1024 * 1024,
        junit_limits=PytestJUnitLimits(
            max_bytes=1_000_001,
            max_elements=20_002,
            max_testcases=3_003,
            max_suites=404,
            max_depth=15,
        ),
    )


def _create(
    *,
    task: LoadedTaskManifest | None = None,
    candidate: PatchCandidate | None = None,
    configuration: OriginalTestHarnessConfiguration | None = None,
    source: VerifierSourceIdentity | None = None,
    tools: tuple[ToolVersion, ...] = (
        ToolVersion(name="pytest", version="8.4"),
        ToolVersion(name="python", version="3.12.13"),
    ),
    clock: Any = None,
    id_factory: Any = None,
    experiment_run_id: str | None = "experiment-1",
) -> VerificationRunCreation:
    fixture_task, fixture_candidate = _task_and_candidate()
    return create_running_verification_run(
        task=task or fixture_task,
        candidate=candidate or fixture_candidate,
        harness_configuration=configuration or _configuration(),
        verifier_source=source
        or VerifierSourceIdentity(
            schema_version="1",
            provenance="caller_asserted",
            revision=VERIFIER_REVISION,
            dirty=False,
        ),
        tool_versions=tools,
        clock=clock or (lambda: NOW),
        id_factory=id_factory or (lambda _prefix: "verification-run-1"),
        experiment_run_id=experiment_run_id,
    )


def test_harness_factory_captures_all_caller_selectable_configuration() -> None:
    configuration = _configuration()

    assert configuration.schema_version == "1"
    assert configuration.identity_version == "original-test-harness-v1"
    assert configuration.canonicalization_version == "canonical-json-v1"
    assert configuration.runner_version == "original-tests-v1"
    assert configuration.sandbox.policy_name == _sandbox().policy_name
    assert configuration.sandbox.policy_version == _sandbox().policy_version
    assert configuration.sandbox.limits == _sandbox().limits
    assert set(configuration.sandbox.capability_warnings).issuperset(_sandbox().capability_warnings)
    assert configuration.writable_tmpfs_bytes == 32 * 1024 * 1024
    assert configuration.writable_shm_bytes == 32 * 1024 * 1024
    assert configuration.run_as_uid == 1000
    assert configuration.run_as_gid == 1001
    assert configuration.max_patch_bytes == 4 * 1024 * 1024
    assert configuration.junit.schema_version == "1"
    assert configuration.junit.parser_name == "patchproof-pytest-junit"
    assert configuration.junit.parser_version == "1"
    assert configuration.junit.to_limits() == PytestJUnitLimits(
        max_bytes=1_000_001,
        max_elements=20_002,
        max_testcases=3_003,
        max_suites=404,
        max_depth=15,
    )

    capped = create_original_test_harness_configuration(
        sandbox=_sandbox(),
        writable_tmpfs_bytes=128 * 1024 * 1024,
        run_as_uid=1000,
        run_as_gid=1001,
        max_patch_bytes=1024,
        junit_limits=PytestJUnitLimits(),
    )
    assert capped.writable_shm_bytes == 64 * 1024 * 1024


def test_factory_derives_all_run_identity_and_lifecycle_fields() -> None:
    task, candidate = _task_and_candidate()
    configuration = _configuration()
    creation = _create(task=task, candidate=candidate, configuration=configuration)
    verification_input = creation.verification_input
    run = creation.verification_run

    assert creation.harness_configuration == configuration
    assert verification_input.schema_version == "1"
    assert verification_input.identity_version == "verification-input-v1"
    assert verification_input.canonicalization_version == "canonical-json-v1"
    assert verification_input.task_id == task.manifest.task_id
    assert verification_input.task_revision == task.manifest.revision
    assert verification_input.task_manifest_hash == task.manifest_hash
    assert verification_input.candidate_id == candidate.candidate_id
    assert verification_input.base_commit == candidate.base_commit
    assert verification_input.patch_hash == candidate.patch_hash
    assert verification_input.patch_format == candidate.patch_format
    assert verification_input.verifier_source.revision == VERIFIER_REVISION
    assert verification_input.verifier_source.provenance == "caller_asserted"
    assert verification_input.verifier_source.dirty is False
    assert verification_input.harness_configuration_hash == canonical_model_digest(configuration)
    assert verification_input.module_schedule == ("original-tests",)
    assert verification_input.risk_policy_version == "evidence-only-v1"
    assert verification_input.environment_image_digest == IMAGE_DIGEST
    assert verification_input.sandbox_policy_version == configuration.sandbox.policy_version
    assert verification_input.tool_versions_provenance == "caller_asserted"
    assert tuple(tool.name for tool in verification_input.tool_versions) == ("pytest", "python")
    assert verification_input.random_seeds == ()
    assert verification_input.source_agent_run_id == candidate.agent_run_id

    assert run.schema_version == "1"
    assert run.verification_run_id == "verification-run-1"
    assert run.verification_input_identity_version == "verification-input-v1"
    assert run.verification_input_hash == canonical_model_digest(verification_input)
    assert run.harness_configuration_identity_version == "original-test-harness-v1"
    assert run.harness_configuration_hash == canonical_model_digest(configuration)
    assert run.task_id == task.manifest.task_id
    assert run.task_manifest_hash == task.manifest_hash
    assert run.candidate_id == candidate.candidate_id
    assert run.base_commit == candidate.base_commit
    assert run.patch_hash == candidate.patch_hash
    assert run.verifier_source_revision == VERIFIER_REVISION
    assert run.verifier_source_dirty is False
    assert run.module_schedule == verification_input.module_schedule
    assert run.risk_policy_version == verification_input.risk_policy_version
    assert run.environment_image_digest == IMAGE_DIGEST
    assert run.sandbox_policy_version == configuration.sandbox.policy_version
    assert run.tool_versions == verification_input.tool_versions
    assert run.random_seeds == ()
    assert run.created_at == NOW
    assert run.started_at == NOW
    assert run.ended_at is None
    assert run.execution_duration_ms is None
    assert run.status is VerificationRunStatus.RUNNING
    assert run.source_agent_run_id == candidate.agent_run_id
    assert run.experiment_run_id == "experiment-1"
    assert run.capability_warnings == configuration.sandbox.capability_warnings


def test_factory_signature_does_not_accept_derived_or_bound_fields() -> None:
    signature = inspect.signature(create_running_verification_run)
    expected_parameters = {
        "task",
        "candidate",
        "harness_configuration",
        "verifier_source",
        "tool_versions",
        "clock",
        "id_factory",
        "experiment_run_id",
    }
    injected_fields = {
        "task_id",
        "task_manifest_hash",
        "candidate_id",
        "base_commit",
        "patch_hash",
        "harness_configuration_hash",
        "verification_input_hash",
        "verification_input_identity_version",
        "module_schedule",
        "risk_policy_version",
        "environment_image_digest",
        "sandbox_policy_version",
        "random_seeds",
        "source_agent_run_id",
        "started_at",
        "status",
    }

    assert set(signature.parameters) == expected_parameters
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in signature.parameters.values()
    )
    assert injected_fields.isdisjoint(signature.parameters)

    task, candidate = _task_and_candidate()
    arguments: dict[str, object] = {
        "task": task,
        "candidate": candidate,
        "harness_configuration": _configuration(),
        "verifier_source": VerifierSourceIdentity(
            schema_version="1",
            provenance="caller_asserted",
            revision=VERIFIER_REVISION,
            dirty=False,
        ),
        "tool_versions": (ToolVersion(name="pytest", version="8.4"),),
        "clock": lambda: NOW,
        "id_factory": lambda _prefix: "verification-run-1",
    }
    for field in injected_fields:
        with pytest.raises(TypeError):
            signature.bind(**arguments, **{field: "caller-controlled"})


def test_repeated_semantic_inputs_have_same_hashes_but_distinct_invocation_ids() -> None:
    first = _create(id_factory=lambda _prefix: "verification-run-1")
    second = _create(id_factory=lambda _prefix: "verification-run-2")

    assert first.verification_run.verification_run_id != second.verification_run.verification_run_id
    assert first.harness_configuration == second.harness_configuration
    assert first.verification_input == second.verification_input
    assert (
        first.verification_run.harness_configuration_hash
        == second.verification_run.harness_configuration_hash
    )
    assert (
        first.verification_run.verification_input_hash
        == second.verification_run.verification_input_hash
    )


CONFIGURATION_FIELD_CHANGES: tuple[tuple[tuple[str, ...], object], ...] = (
    (("schema_version",), "future-schema"),
    (("identity_version",), "future-harness-identity"),
    (("canonicalization_version",), "future-canonicalization"),
    (("runner_version",), "future-runner"),
    (("sandbox", "policy_name"), "another-sandbox"),
    (("sandbox", "policy_version"), "docker-local-v2"),
    (("sandbox", "limits", "cpu_millicores"), 1501),
    (("sandbox", "limits", "memory_bytes"), 512 * 1024 * 1024 + 1),
    (("sandbox", "limits", "swap_bytes"), 1),
    (("sandbox", "limits", "process_limit"), 129),
    (("sandbox", "limits", "open_file_limit"), 513),
    (("sandbox", "limits", "writable_storage_bytes"), 256 * 1024 * 1024 + 1),
    (("sandbox", "limits", "writable_storage_scope"), "another-scope"),
    (("sandbox", "limits", "stdout_max_bytes"), 2 * 1024 * 1024 + 1),
    (("sandbox", "limits", "stderr_max_bytes"), 3 * 1024 * 1024 + 1),
    (("sandbox", "limits", "timeout_ms"), 90_001),
    (("sandbox", "limits", "network_policy"), NetworkPolicy.LOCAL_FIXTURE),
    (
        ("sandbox", "capability_warnings"),
        ("writable storage uses polling", "another warning"),
    ),
    (("writable_tmpfs_bytes",), 32 * 1024 * 1024 + 1),
    (("writable_shm_bytes",), 32 * 1024 * 1024 + 1),
    (("run_as_uid",), 1002),
    (("run_as_gid",), 1003),
    (("max_patch_bytes",), 4 * 1024 * 1024 + 1),
    (("junit", "schema_version"), "future-schema"),
    (("junit", "parser_name"), "another-parser"),
    (("junit", "parser_version"), "2"),
    (("junit", "max_bytes"), 1_000_002),
    (("junit", "max_elements"), 20_003),
    (("junit", "max_testcases"), 3_004),
    (("junit", "max_suites"), 405),
    (("junit", "max_depth"), 16),
)


def _replace_configuration_field(
    configuration: OriginalTestHarnessConfiguration,
    path: tuple[str, ...],
    value: object,
) -> OriginalTestHarnessConfiguration:
    if len(path) == 1:
        return configuration.model_copy(update={path[0]: value})
    if path[0] == "junit" and len(path) == 2:
        junit = configuration.junit.model_copy(update={path[1]: value})
        return configuration.model_copy(update={"junit": junit})
    if path[:2] == ("sandbox", "limits") and len(path) == 3:
        limits = configuration.sandbox.limits.model_copy(update={path[2]: value})
        sandbox = configuration.sandbox.model_copy(update={"limits": limits})
        return configuration.model_copy(update={"sandbox": sandbox})
    if path[0] == "sandbox" and len(path) == 2:
        sandbox = configuration.sandbox.model_copy(update={path[1]: value})
        return configuration.model_copy(update={"sandbox": sandbox})
    raise AssertionError(f"unsupported configuration path: {path}")


@pytest.mark.parametrize(
    ("path", "replacement"),
    CONFIGURATION_FIELD_CHANGES,
    ids=(".".join(path) for path, _replacement in CONFIGURATION_FIELD_CHANGES),
)
def test_every_harness_configuration_field_affects_both_identity_hashes(
    path: tuple[str, ...],
    replacement: object,
) -> None:
    creation = _create()
    changed_configuration = _replace_configuration_field(
        creation.harness_configuration,
        path,
        replacement,
    )
    original_configuration_hash = canonical_model_digest(creation.harness_configuration)
    changed_configuration_hash = canonical_model_digest(changed_configuration)
    changed_input = creation.verification_input.model_copy(
        update={"harness_configuration_hash": changed_configuration_hash}
    )

    assert changed_configuration_hash != original_configuration_hash
    assert (
        canonical_model_digest(changed_input) != creation.verification_run.verification_input_hash
    )


def test_tool_order_is_canonical_but_duplicate_names_are_rejected() -> None:
    pytest_tool = ToolVersion(name="pytest", version="8.4")
    python_tool = ToolVersion(name="python", version="3.12.13")
    forward = _create(
        tools=(pytest_tool, python_tool),
        id_factory=lambda _prefix: "verification-run-forward",
    )
    reverse = _create(
        tools=(python_tool, pytest_tool),
        id_factory=lambda _prefix: "verification-run-reverse",
    )

    assert forward.verification_input.tool_versions == (pytest_tool, python_tool)
    assert reverse.verification_input.tool_versions == (pytest_tool, python_tool)
    assert (
        forward.verification_run.verification_input_hash
        == reverse.verification_run.verification_input_hash
    )

    with pytest.raises(VerificationRunConstructionError, match="unique names"):
        _create(
            tools=(
                ToolVersion(name="pytest", version="8.4"),
                ToolVersion(name="pytest", version="8.5"),
            )
        )

    with pytest.raises(VerificationRunConstructionError, match="tuple"):
        _create(tools=cast("tuple[ToolVersion, ...]", [pytest_tool]))


def test_harness_configuration_is_strict_frozen_and_forbids_missing_or_extra_fields() -> None:
    configuration = _configuration()

    with pytest.raises(ValidationError, match="frozen"):
        cast(Any, configuration).run_as_uid = 2000

    wrong_type = configuration.model_dump(mode="python")
    wrong_type["run_as_uid"] = "1000"
    with pytest.raises(ValidationError, match="run_as_uid"):
        OriginalTestHarnessConfiguration.model_validate(wrong_type)

    missing = configuration.model_dump(mode="python")
    del missing["max_patch_bytes"]
    with pytest.raises(ValidationError, match="max_patch_bytes"):
        OriginalTestHarnessConfiguration.model_validate(missing)

    extra = configuration.model_dump(mode="python")
    extra["host_workspace"] = "/private/tmp/workspace"
    with pytest.raises(ValidationError, match="host_workspace"):
        OriginalTestHarnessConfiguration.model_validate(extra)

    missing_nested = configuration.model_dump(mode="python")
    del missing_nested["junit"]["max_depth"]
    with pytest.raises(ValidationError, match="max_depth"):
        OriginalTestHarnessConfiguration.model_validate(missing_nested)

    extra_nested = configuration.model_dump(mode="python")
    extra_nested["sandbox"]["limits"]["unbounded"] = True
    with pytest.raises(ValidationError, match="unbounded"):
        OriginalTestHarnessConfiguration.model_validate(extra_nested)


@pytest.mark.parametrize(
    ("candidate_change", "message"),
    (
        ({"task_id": "fixture/another-task"}, "task ID"),
        ({"task_manifest_hash": OTHER_DIGEST}, "task manifest hash"),
        ({"base_commit": OTHER_COMMIT}, "base commit"),
    ),
)
def test_factory_rejects_candidate_binding_mismatches(
    candidate_change: dict[str, object],
    message: str,
) -> None:
    task, candidate = _task_and_candidate()
    mismatched = candidate.model_copy(update=candidate_change)

    with pytest.raises(VerificationRunConstructionError, match=message):
        _create(task=task, candidate=mismatched)


def test_factory_rejects_a_forged_loaded_task_hash() -> None:
    task, candidate = _task_and_candidate()
    forged_task = replace(task, manifest_hash=OTHER_DIGEST)

    with pytest.raises(VerificationRunConstructionError, match="semantic hash"):
        _create(task=forged_task, candidate=candidate)


def test_source_identity_requires_a_clean_verifier_revision() -> None:
    with pytest.raises(ValidationError, match="dirty"):
        VerifierSourceIdentity.model_validate(
            {
                "schema_version": "1",
                "provenance": "caller_asserted",
                "revision": VERIFIER_REVISION,
                "dirty": True,
            }
        )


@pytest.mark.parametrize(
    "timestamp",
    (
        datetime(2026, 7, 29, 10, 30),
        datetime(2026, 7, 29, 11, 30, tzinfo=timezone(timedelta(hours=1))),
    ),
)
def test_factory_rejects_non_utc_clock_values(timestamp: datetime) -> None:
    with pytest.raises(ValidationError, match="UTC"):
        _create(clock=lambda: timestamp)


@pytest.mark.parametrize("unsafe_id", ("", " verification-run-1", "verification-run-1 "))
def test_factory_rejects_blank_or_untrimmed_invocation_ids(unsafe_id: str) -> None:
    with pytest.raises(ValidationError):
        _create(id_factory=lambda _prefix: unsafe_id)


def test_verification_run_creation_detects_tampered_hashes_bindings_status_and_versions() -> None:
    creation = _create()

    changed_configuration = creation.harness_configuration.model_copy(
        update={"max_patch_bytes": creation.harness_configuration.max_patch_bytes + 1}
    )
    with pytest.raises(VerificationRunConstructionError, match="configuration hash"):
        replace(creation, harness_configuration=changed_configuration)

    changed_input = creation.verification_input.model_copy(
        update={"harness_configuration_hash": OTHER_DIGEST}
    )
    with pytest.raises(VerificationRunConstructionError, match="configuration hash"):
        replace(creation, verification_input=changed_input)

    changed_input = creation.verification_input.model_copy(
        update={"task_id": "fixture/another-task"}
    )
    with pytest.raises(VerificationRunConstructionError, match="verification input hash"):
        replace(creation, verification_input=changed_input)

    changed_run = creation.verification_run.model_copy(
        update={"verification_input_hash": OTHER_DIGEST}
    )
    with pytest.raises(VerificationRunConstructionError, match="verification input hash"):
        replace(creation, verification_run=changed_run)

    changed_run = creation.verification_run.model_copy(update={"patch_hash": OTHER_DIGEST})
    with pytest.raises(VerificationRunConstructionError, match="patch hash"):
        replace(creation, verification_run=changed_run)

    changed_run = creation.verification_run.model_copy(
        update={"status": VerificationRunStatus.COMPLETED}
    )
    with pytest.raises(VerificationRunConstructionError, match=r"strict revalidation|running run"):
        replace(creation, verification_run=changed_run)

    changed_run = creation.verification_run.model_copy(
        update={"harness_configuration_identity_version": "future-harness-identity"}
    )
    with pytest.raises(
        VerificationRunConstructionError,
        match=r"strict revalidation|harness identity version",
    ):
        replace(creation, verification_run=changed_run)

    changed_run = creation.verification_run.model_copy(
        update={"verification_input_identity_version": "future-input-identity"}
    )
    with pytest.raises(
        VerificationRunConstructionError,
        match=r"strict revalidation|input identity version",
    ):
        replace(creation, verification_run=changed_run)


def test_runner_rebinding_rejects_a_hash_consistent_forged_task_revision() -> None:
    task, candidate = _task_and_candidate()
    creation = _create(task=task, candidate=candidate)
    forged_input = creation.verification_input.model_copy(
        update={"task_revision": task.manifest.revision + 1}
    )
    forged_run = creation.verification_run.model_copy(
        update={"verification_input_hash": canonical_model_digest(forged_input)}
    )
    forged = VerificationRunCreation(
        harness_configuration=creation.harness_configuration,
        verification_input=forged_input,
        verification_run=forged_run,
    )

    with pytest.raises(VerificationRunConstructionError, match="does not match"):
        validate_verification_run_creation(
            creation=forged,
            task=task,
            candidate=candidate,
            harness_configuration=creation.harness_configuration,
        )


def test_creation_rejects_a_rehashed_validation_bypassed_dirty_source() -> None:
    creation = _create()
    dirty_source = creation.verification_input.verifier_source.model_copy(update={"dirty": True})
    forged_input = creation.verification_input.model_copy(update={"verifier_source": dirty_source})
    forged_run = creation.verification_run.model_copy(
        update={
            "verification_input_hash": canonical_model_digest(forged_input),
            "verifier_source_dirty": True,
        }
    )

    with pytest.raises(VerificationRunConstructionError, match="strict revalidation"):
        VerificationRunCreation(
            harness_configuration=creation.harness_configuration,
            verification_input=forged_input,
            verification_run=forged_run,
        )


def _configuration_data() -> dict[str, Any]:
    return _configuration().model_dump(mode="python")


def test_harness_configuration_rejects_non_isolated_network() -> None:
    values = _configuration_data()
    values["sandbox"]["limits"]["network_policy"] = NetworkPolicy.LOCAL_FIXTURE

    with pytest.raises(ValidationError, match="network policy 'none'"):
        OriginalTestHarnessConfiguration.model_validate(values)


def test_harness_configuration_rejects_additional_swap() -> None:
    values = _configuration_data()
    values["sandbox"]["limits"]["swap_bytes"] = 1

    with pytest.raises(ValidationError, match="zero additional swap"):
        OriginalTestHarnessConfiguration.model_validate(values)


def test_harness_configuration_rejects_tmpfs_larger_than_memory() -> None:
    values = _configuration_data()
    values["writable_tmpfs_bytes"] = values["sandbox"]["limits"]["memory_bytes"] + 1

    with pytest.raises(ValidationError, match="tmpfs bytes"):
        OriginalTestHarnessConfiguration.model_validate(values)


def test_harness_configuration_rejects_duplicate_capability_warnings() -> None:
    values = _configuration_data()
    values["sandbox"]["capability_warnings"] = ("same warning", "same warning")

    with pytest.raises(ValidationError, match=r"warnings.*sorted and unique"):
        OriginalTestHarnessConfiguration.model_validate(values)


def test_harness_factory_revalidates_nested_sandbox_instances() -> None:
    invalid_sandbox = _sandbox().model_copy(update={"policy_version": 123})

    with pytest.raises(ValidationError, match="policy_version"):
        create_original_test_harness_configuration(
            sandbox=invalid_sandbox,
            writable_tmpfs_bytes=1024,
            run_as_uid=1000,
            run_as_gid=1000,
            max_patch_bytes=1024,
            junit_limits=PytestJUnitLimits(),
        )


def test_canonical_json_round_trip_preserves_all_construction_records() -> None:
    creation = _create()
    model_types: tuple[tuple[BaseModel, type[BaseModel]], ...] = (
        (creation.harness_configuration, OriginalTestHarnessConfiguration),
        (creation.verification_input, VerificationInputIdentity),
        (creation.verification_run, VerificationRun),
    )

    for model, model_type in model_types:
        encoded = canonical_json_bytes(model)
        restored = model_type.model_validate_json(encoded)
        assert restored == model
        assert canonical_json_bytes(restored) == encoded


def test_fixture_harness_configuration_has_no_host_path_fields_or_values() -> None:
    encoded = canonical_json_bytes(_configuration())

    assert b'"writable_shm_bytes":' in encoded
    assert str(Path.home()).encode() not in encoded
    assert b"/private/tmp/" not in encoded
    assert b"/tmp/" not in encoded
    assert b"C:\\\\" not in encoded
    assert b'"path"' not in encoded
    assert b'"workspace"' not in encoded
    assert b'"artifact"' not in encoded
