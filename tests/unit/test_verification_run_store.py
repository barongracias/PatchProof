"""Tests for bounded durable verification-run lifecycle anchors."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from patchproof.artifacts import ArtifactReference, LocalArtifactStore
from patchproof.sandbox.docker import LOCAL_DOCKER_CAPABILITY_LIMITATIONS
from patchproof.sandbox.git import (
    RepositoryAcquisitionAttempt,
    RepositoryAcquisitionMetadata,
    RepositoryAcquisitionPolicyEvidence,
)
from patchproof.sandbox.models import (
    BaseWorkspace,
    CandidateWorkspace,
    EnvironmentImage,
    ExecutionCleanupReason,
    ExecutionPurpose,
    ExecutionResult,
    ExecutionStartState,
    ExecutionTerminalState,
    ExecutionTimingScope,
    NetworkPolicy,
    ParseCompleteness,
    ParserConfiguration,
    RepositoryState,
    ResultOrigin,
    SandboxIdentity,
    SandboxLimits,
    ToolVersion,
    VerificationRunOwner,
    VerificationRunStatus,
)
from patchproof.sandbox.models import (
    TestCounts as ParsedTestCounts,
)
from patchproof.sandbox.models import (
    TestFramework as ParsedTestFramework,
)
from patchproof.sandbox.models import (
    TestResult as ParsedTestResult,
)
from patchproof.sandbox.models import (
    TestStatus as ParsedTestStatus,
)
from patchproof.sandbox.models import (
    TestSuiteRole as ParsedTestSuiteRole,
)
from patchproof.sandbox.workspace_export import (
    ExecutionWorkspaceExportMetadata,
    WorkspaceContentEntry,
    WorkspaceContentManifest,
    WorkspaceEntryKind,
    WorkspaceExportPolicy,
)
from patchproof.sandbox.workspaces import WorkspaceRole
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
from patchproof.verification.execution_records import (
    CONTAINER_CLEANUP_UNVERIFIED_WARNING,
    RecordedTestExecution,
    derive_execution_environment_digest,
    derive_execution_input_hash,
    derive_test_definition_hash,
)
from patchproof.verification.original_tests import (
    ORIGINAL_TEST_ENVIRONMENT,
    ExecutionWorkspaceDisposition,
    OriginalTestAttemptEntry,
    OriginalTestAttemptRecord,
    OriginalTestBatchRecord,
    OriginalTestRunFailureKind,
    PairedOriginalTestEvidence,
    RecordedWorkspaceExport,
    WorkspaceMaterializationRecord,
)
from patchproof.verification.pytest_command import instrument_pytest_command
from patchproof.verification.pytest_junit import PytestJUnitLimits
from patchproof.verification.run_records import (
    VerificationRunCreation,
    VerifierSourceIdentity,
    create_original_test_harness_configuration,
    create_running_verification_run,
)
from patchproof.verification.run_store import (
    LocalVerificationRunStore,
    RepositoryAcquisitionFailureRecord,
    VerificationRunFailureKind,
    VerificationRunStoreError,
)

NOW = datetime(2026, 7, 29, 12, 0, tzinfo=UTC)
END = NOW + timedelta(seconds=3)
COMMIT = "a" * 40
PATCH_BYTES = b"diff --git a/a.py b/a.py\n"
PATCH_DIGEST = "sha256:" + hashlib.sha256(PATCH_BYTES).hexdigest()
IMAGE_DIGEST = "sha256:" + ("b" * 64)
IMAGE_REFERENCE = f"registry.example/patchproof@{IMAGE_DIGEST}"
VERIFIER_REVISION = "c" * 40


def _sandbox() -> SandboxIdentity:
    return SandboxIdentity(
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


def _creation(
    artifact_store: LocalArtifactStore,
    *,
    run_id: str = "verification-run-1",
    experiment_run_id: str | None = "experiment-1",
) -> VerificationRunCreation:
    provenance = SourceProvenance(
        source_name="fixture",
        source_record_id="task-1",
        imported_at=NOW,
        importer_version="tests@1",
    )
    manifest = TaskManifest(
        schema_version="1",
        task_id="fixture/run-store",
        revision=1,
        title="Persist one verification run",
        issue=IssueSpec(
            description="Retain bounded lifecycle evidence.",
            source_type="fixture",
            source_id="issue-1",
        ),
        repository=RepositorySpec(
            schema_version="1",
            repository_url="https://github.com/example/project.git",
            base_commit=COMMIT,
            vcs_type="git",
            checkout_subdirectory=".",
            python_version="3.12",
            environment_image=IMAGE_REFERENCE,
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
        source_label="fixture.json",
        original_bytes=manifest_bytes,
        canonical_bytes=manifest_bytes,
    )
    patch = artifact_store.put(
        PATCH_BYTES,
        media_type="text/x-diff",
        producer="unit-fixture@1",
        logical_name="candidates/candidate-1.diff",
    )
    candidate = PatchCandidate(
        schema_version="1",
        candidate_id="candidate-1",
        task_id=manifest.task_id,
        task_manifest_hash=task.manifest_hash,
        base_commit=COMMIT,
        patch_artefact=patch,
        patch_format="unified_diff",
        patch_hash=PATCH_DIGEST,
        producer_type="agent",
        recorded_at=NOW,
        source_provenance=provenance,
        agent_run_id="agent-run-1",
    )
    configuration = create_original_test_harness_configuration(
        sandbox=_sandbox(),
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
            revision=VERIFIER_REVISION,
            dirty=False,
        ),
        tool_versions=(ToolVersion(name="python", version="3.12"),),
        clock=lambda: NOW,
        id_factory=lambda _prefix: run_id,
        experiment_run_id=experiment_run_id,
    )


def _put_json(
    store: LocalArtifactStore,
    data: bytes,
    logical_name: str,
    *,
    producer: str = "unit-fixture@1",
) -> ArtifactReference:
    return store.put(
        data,
        media_type="application/json",
        producer=producer,
        logical_name=logical_name,
    )


def _run_key(creation: VerificationRunCreation) -> str:
    return hashlib.sha256(creation.verification_run.verification_run_id.encode("utf-8")).hexdigest()


def _failed_acquisition_attempt(
    *,
    repository_spec_hash: str = "sha256:" + ("2" * 64),
    started_at: datetime = NOW,
    ended_at: datetime = NOW + timedelta(seconds=1),
) -> RepositoryAcquisitionAttempt:
    policy = RepositoryAcquisitionPolicyEvidence(
        schema_version="1",
        policy_version="git-acquisition-v1",
        trusted_hosts=("github.com",),
        max_object_count=10_000,
        max_repository_bytes=64 * 1024 * 1024,
        max_repository_entries=10_000,
        max_repository_depth=64,
        command_timeout_ms=30_000,
        output_limit_bytes=64 * 1024,
        git_executable_content_digest="sha256:" + ("3" * 64),
    )
    return RepositoryAcquisitionAttempt(
        schema_version="1",
        started_at=started_at,
        ended_at=ended_at,
        duration_ms=1_000,
        repository_spec_hash=repository_spec_hash,
        policy=policy,
        policy_hash=canonical_model_digest(policy),
        git_version=None,
        terminal_state="failed",
        terminal_stage="policy",
        failure_kind="policy_rejected",
        process_terminal_reason=None,
        cleanup_disposition="not_created",
        cleanup_failure_kind=None,
        commands=(),
        success_metadata_hash=None,
    )


def _execution_pair(
    store: LocalArtifactStore,
    creation: VerificationRunCreation,
    *,
    role: WorkspaceRole,
    sequence: int,
    workspace_digest: str,
    passed: bool = True,
) -> RecordedTestExecution:
    run = creation.verification_run
    run_key = _run_key(creation)
    execution_id = f"execution-{sequence}"
    execution_key = hashlib.sha256(execution_id.encode("utf-8")).hexdigest()
    prefix = f"verification-runs/{run_key}/executions/{execution_key}"
    stdout = store.put(
        b"ok\n",
        media_type="application/octet-stream",
        producer="patchproof.execution-recorder@1",
        logical_name=f"{prefix}/stdout.bin",
    )
    stderr = store.put(
        b"",
        media_type="application/octet-stream",
        producer="patchproof.execution-recorder@1",
        logical_name=f"{prefix}/stderr.bin",
    )
    junit = store.put(
        b'<testsuite tests="1"/>',
        media_type="application/xml",
        producer="patchproof.execution-recorder@1",
        logical_name=f"{prefix}/pytest-junit.xml",
    )
    patched = role is WorkspaceRole.CANDIDATE
    repository_state = RepositoryState(
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        base_commit=run.base_commit,
        workspace_digest=workspace_digest,
        patch_hash=run.patch_hash if patched else None,
        dirty_state_digest=workspace_digest,
    )
    owner = VerificationRunOwner(
        owner_type="verification_run",
        verification_run_id=run.verification_run_id,
    )
    purpose = ExecutionPurpose.CANDIDATE_TEST if patched else ExecutionPurpose.BASELINE_TEST
    sandbox = creation.harness_configuration.sandbox.model_copy(
        update={
            "capability_warnings": tuple(
                dict.fromkeys(
                    (
                        *creation.harness_configuration.sandbox.capability_warnings,
                        *(limitation.value for limitation in LOCAL_DOCKER_CAPABILITY_LIMITATIONS),
                    )
                )
            )
        }
    )
    declared_command = ("python", "-m", "pytest")
    execution = ExecutionResult(
        schema_version="1",
        created_at=END,
        execution_id=execution_id,
        execution_input_hash=derive_execution_input_hash(
            purpose=purpose,
            command=instrument_pytest_command(declared_command).argv,
            logical_cwd=".",
            environment=ORIGINAL_TEST_ENVIRONMENT,
            repository_state=repository_state,
            environment_image=EnvironmentImage(
                reference=IMAGE_REFERENCE,
                digest=IMAGE_DIGEST,
            ),
            sandbox=sandbox,
            run_as_uid=creation.harness_configuration.run_as_uid,
            run_as_gid=creation.harness_configuration.run_as_gid,
            writable_tmpfs_bytes=creation.harness_configuration.writable_tmpfs_bytes,
            writable_shm_bytes=creation.harness_configuration.writable_shm_bytes,
            executor_name="local-docker",
            executor_version="1",
        ),
        purpose=purpose,
        owner=owner,
        command=instrument_pytest_command(declared_command).argv,
        logical_cwd=".",
        environment_keys=("PYTHONHASHSEED", "TZ"),
        environment_digest=derive_execution_environment_digest(ORIGINAL_TEST_ENVIRONMENT),
        repository_state=repository_state,
        environment_image=EnvironmentImage(
            reference=IMAGE_REFERENCE,
            digest=IMAGE_DIGEST,
        ),
        sandbox=sandbox,
        run_as_uid=creation.harness_configuration.run_as_uid,
        run_as_gid=creation.harness_configuration.run_as_gid,
        writable_tmpfs_bytes=creation.harness_configuration.writable_tmpfs_bytes,
        writable_shm_bytes=creation.harness_configuration.writable_shm_bytes,
        terminal_state=ExecutionTerminalState.EXITED,
        command_start_state=ExecutionStartState.CONFIRMED_STARTED,
        timing_scope=ExecutionTimingScope.EXECUTOR_LIFECYCLE,
        started_at=NOW,
        ended_at=END,
        execution_duration_ms=3_000,
        exit_code=0 if passed else 1,
        stdout=stdout,
        stderr=stderr,
        stdout_truncated=False,
        stderr_truncated=False,
        stdout_total_bytes=stdout.byte_count,
        stderr_total_bytes=stderr.byte_count,
        produced_artifacts=(junit,),
        executor_name="local-docker",
        executor_version="1",
        result_origin=ResultOrigin.OBSERVED,
    )
    junit_configuration = creation.harness_configuration.junit
    parser_configuration = ParserConfiguration(
        schema_version="1",
        values=tuple(
            sorted(
                (
                    ("max_bytes", junit_configuration.max_bytes),
                    ("max_elements", junit_configuration.max_elements),
                    ("max_testcases", junit_configuration.max_testcases),
                    ("max_suites", junit_configuration.max_suites),
                    ("max_depth", junit_configuration.max_depth),
                )
            )
        ),
    )
    workspace = (
        CandidateWorkspace(
            workspace_type="candidate",
            candidate_id=run.candidate_id,
            base_commit=run.base_commit,
            patch_hash=run.patch_hash,
            workspace_digest=workspace_digest,
        )
        if patched
        else BaseWorkspace(
            workspace_type="base",
            base_commit=run.base_commit,
            workspace_digest=workspace_digest,
        )
    )
    test = ParsedTestResult(
        schema_version="1",
        created_at=END,
        test_result_id=f"test-result-{sequence}",
        test_definition_hash=derive_test_definition_hash(
            command=declared_command,
            logical_cwd=".",
            workspace=workspace,
            suite_role=ParsedTestSuiteRole.ORIGINAL,
            framework=ParsedTestFramework.PYTEST,
            parser_name="patchproof-pytest-junit",
            parser_version="1",
            parser_configuration_hash=canonical_model_digest(parser_configuration),
        ),
        execution_id=execution.execution_id,
        owner=owner,
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        workspace=workspace,
        suite_role=ParsedTestSuiteRole.ORIGINAL,
        test_command=declared_command,
        logical_cwd=".",
        framework=ParsedTestFramework.PYTEST,
        parser_name="patchproof-pytest-junit",
        parser_version="1",
        parser_configuration=parser_configuration,
        parser_configuration_hash=canonical_model_digest(parser_configuration),
        parse_completeness=ParseCompleteness.COMPLETE,
        counts=ParsedTestCounts(
            collected=1,
            passed=1 if passed else 0,
            failed=0 if passed else 1,
            errored=0,
            skipped=0,
            deselected=0,
        ),
        status=ParsedTestStatus.PASSED if passed else ParsedTestStatus.FAILED,
        execution_terminal_state=ExecutionTerminalState.EXITED,
        timing_scope=ExecutionTimingScope.EXECUTOR_LIFECYCLE,
        exit_code=0 if passed else 1,
        started_at=NOW,
        ended_at=END,
        execution_duration_ms=3_000,
        raw_stdout=stdout,
        raw_stderr=stderr,
        junit_xml=junit,
        result_origin=ResultOrigin.OBSERVED,
    )
    execution_record = _put_json(
        store,
        canonical_json_bytes(execution),
        f"{prefix}/execution-result.json",
        producer="patchproof.execution-recorder@1",
    )
    test_record = _put_json(
        store,
        canonical_json_bytes(test),
        f"{prefix}/test-result.json",
        producer="patchproof.execution-recorder@1",
    )
    return RecordedTestExecution(
        execution_result=execution,
        test_result=test,
        execution_record=execution_record,
        test_record=test_record,
    )


def _successful_evidence(
    store: LocalArtifactStore,
    creation: VerificationRunCreation,
    *,
    candidate_passed: bool = True,
) -> PairedOriginalTestEvidence:
    run = creation.verification_run
    run_key = _run_key(creation)
    patch_reference = ArtifactReference(
        digest=PATCH_DIGEST,
        byte_count=len(PATCH_BYTES),
        media_type="text/x-diff",
        producer="unit-fixture@1",
        logical_name="candidates/candidate-1.diff",
    )
    acquisition_policy = RepositoryAcquisitionPolicyEvidence(
        policy_version="git-acquisition-v1",
        trusted_hosts=("github.com",),
        max_object_count=100,
        max_repository_bytes=1024 * 1024,
        max_repository_entries=100,
        max_repository_depth=32,
        command_timeout_ms=30_000,
        output_limit_bytes=4096,
        git_executable_content_digest="sha256:" + ("1" * 64),
    )
    acquisition_metadata_model = RepositoryAcquisitionMetadata(
        acquired_at=NOW + timedelta(milliseconds=500),
        requested_url="https://github.com/example/project.git",
        resolved_url="https://github.com/example/project.git",
        requested_commit=run.base_commit,
        resolved_commit=run.base_commit,
        object_format="sha1",
        git_version="git version 2.45.0",
        acquisition_policy_version=acquisition_policy.policy_version,
        object_count=4,
        repository_size_bytes=4096,
        object_database_size_bytes=2048,
    )
    acquisition_attempt_model = RepositoryAcquisitionAttempt(
        started_at=NOW,
        ended_at=NOW + timedelta(seconds=1),
        duration_ms=1_000,
        repository_spec_hash="sha256:" + ("2" * 64),
        policy=acquisition_policy,
        policy_hash=canonical_model_digest(acquisition_policy),
        git_version=acquisition_metadata_model.git_version,
        terminal_state="succeeded",
        terminal_stage="complete",
        cleanup_disposition="retained",
        commands=(),
        success_metadata_hash=canonical_model_digest(acquisition_metadata_model),
    )
    acquisition_attempt = _put_json(
        store,
        canonical_json_bytes(acquisition_attempt_model),
        f"verification-runs/{run_key}/repository/acquisition-attempt.json",
        producer="patchproof.original-tests@1",
    )
    acquisition_metadata = _put_json(
        store,
        canonical_json_bytes(acquisition_metadata_model),
        f"verification-runs/{run_key}/repository/acquisition-metadata.json",
        producer="patchproof.original-tests@1",
    )
    canonical_diff = store.put(
        PATCH_BYTES,
        media_type="text/x-diff",
        producer="patchproof.original-tests@1",
        logical_name=f"verification-runs/{run_key}/candidate/canonical.diff",
    )
    materialization = WorkspaceMaterializationRecord(
        schema_version="1",
        created_at=NOW + timedelta(seconds=1),
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        candidate_id=run.candidate_id,
        repository_url=acquisition_metadata_model.resolved_url,
        base_commit=run.base_commit,
        base_tree_id="d" * 40,
        candidate_tree_id="e" * 40,
        patch_hash=run.patch_hash,
        patch_byte_count=len(PATCH_BYTES),
        submitted_patch=patch_reference,
        canonical_diff=canonical_diff,
        changed_files=(),
        added_lines=0,
        deleted_lines=0,
        binary_file_count=0,
    )
    materialization_record = _put_json(
        store,
        canonical_json_bytes(materialization),
        f"verification-runs/{run_key}/candidate/workspace-materialization.json",
        producer="patchproof.original-tests@1",
    )
    export_policy = WorkspaceExportPolicy()
    manifests = (
        WorkspaceContentManifest(
            entries=(
                WorkspaceContentEntry(
                    path="a.py",
                    kind=WorkspaceEntryKind.REGULAR,
                    git_mode="100644",
                    git_object_id="3" * 40,
                    byte_count=1,
                    content_digest="sha256:" + ("4" * 64),
                ),
            )
        ),
        WorkspaceContentManifest(
            entries=(
                WorkspaceContentEntry(
                    path="a.py",
                    kind=WorkspaceEntryKind.REGULAR,
                    git_mode="100644",
                    git_object_id="5" * 40,
                    byte_count=2,
                    content_digest="sha256:" + ("6" * 64),
                ),
            )
        ),
    )
    content_manifests = tuple(
        _put_json(
            store,
            canonical_json_bytes(manifest),
            (
                f"verification-runs/{run_key}/workspace-exports/"
                f"{sequence:04d}-{role.value}/content-manifest.json"
            ),
            producer="patchproof.original-tests@1",
        )
        for sequence, (role, manifest) in enumerate(
            zip((WorkspaceRole.BASE, WorkspaceRole.CANDIDATE), manifests, strict=True)
        )
    )
    export_metadata_models = (
        ExecutionWorkspaceExportMetadata(
            created_at=NOW + timedelta(seconds=1),
            source_role=WorkspaceRole.BASE,
            task_id=run.task_id,
            task_manifest_hash=run.task_manifest_hash,
            candidate_id=None,
            base_commit=run.base_commit,
            patch_hash=None,
            source_tree_id=materialization.base_tree_id,
            source_index_digest="sha256:" + ("7" * 64),
            workspace_digest=content_manifests[0].digest,
            content_manifest_byte_count=content_manifests[0].byte_count,
            file_count=1,
            directory_count=0,
            executable_file_count=0,
            symlink_count=0,
            total_content_bytes=1,
            maximum_depth=1,
            policy=export_policy,
            policy_version=export_policy.policy_version,
            policy_hash=canonical_model_digest(export_policy),
        ),
        ExecutionWorkspaceExportMetadata(
            created_at=NOW + timedelta(seconds=1),
            source_role=WorkspaceRole.CANDIDATE,
            task_id=run.task_id,
            task_manifest_hash=run.task_manifest_hash,
            candidate_id=run.candidate_id,
            base_commit=run.base_commit,
            patch_hash=run.patch_hash,
            source_tree_id=materialization.candidate_tree_id,
            source_index_digest="sha256:" + ("8" * 64),
            workspace_digest=content_manifests[1].digest,
            content_manifest_byte_count=content_manifests[1].byte_count,
            file_count=1,
            directory_count=0,
            executable_file_count=0,
            symlink_count=0,
            total_content_bytes=2,
            maximum_depth=1,
            policy=export_policy,
            policy_version=export_policy.policy_version,
            policy_hash=canonical_model_digest(export_policy),
        ),
    )
    export_metadata = tuple(
        _put_json(
            store,
            canonical_json_bytes(metadata),
            (
                f"verification-runs/{run_key}/workspace-exports/"
                f"{sequence:04d}-{role.value}/export-metadata.json"
            ),
            producer="patchproof.original-tests@1",
        )
        for sequence, (role, metadata) in enumerate(
            zip(
                (WorkspaceRole.BASE, WorkspaceRole.CANDIDATE),
                export_metadata_models,
                strict=True,
            )
        )
    )
    recorded_exports = tuple(
        RecordedWorkspaceExport(
            metadata=metadata,
            metadata_record=metadata_reference,
            content_manifest=manifest_reference,
        )
        for metadata, metadata_reference, manifest_reference in zip(
            export_metadata_models,
            export_metadata,
            content_manifests,
            strict=True,
        )
    )
    base = _execution_pair(
        store,
        creation,
        role=WorkspaceRole.BASE,
        sequence=0,
        workspace_digest=content_manifests[0].digest,
    )
    candidate = _execution_pair(
        store,
        creation,
        role=WorkspaceRole.CANDIDATE,
        sequence=1,
        workspace_digest=content_manifests[1].digest,
        passed=candidate_passed,
    )
    entries = (
        OriginalTestAttemptEntry(
            sequence=0,
            command_index=0,
            purpose=ExecutionPurpose.BASELINE_TEST,
            role=WorkspaceRole.BASE,
            workspace_export_metadata_record=export_metadata[0],
            workspace_content_manifest=content_manifests[0],
            execution_workspace_disposition=ExecutionWorkspaceDisposition.REMOVED,
            execution_record=base.execution_record,
            test_record=base.test_record,
        ),
        OriginalTestAttemptEntry(
            sequence=1,
            command_index=0,
            purpose=ExecutionPurpose.CANDIDATE_TEST,
            role=WorkspaceRole.CANDIDATE,
            workspace_export_metadata_record=export_metadata[1],
            workspace_content_manifest=content_manifests[1],
            execution_workspace_disposition=ExecutionWorkspaceDisposition.REMOVED,
            execution_record=candidate.execution_record,
            test_record=candidate.test_record,
        ),
    )
    attempt = OriginalTestAttemptRecord(
        schema_version="1",
        updated_at=END,
        verification_run_id=run.verification_run_id,
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        candidate_id=run.candidate_id,
        base_commit=run.base_commit,
        patch_hash=run.patch_hash,
        declared_command_count=1,
        acquisition_attempt_record=acquisition_attempt,
        acquisition_metadata_record=acquisition_metadata,
        materialization_record=materialization_record,
        canonical_diff=canonical_diff,
        state="succeeded",
        entries=entries,
    )
    attempt_record = _put_json(
        store,
        canonical_json_bytes(attempt),
        f"verification-runs/{run_key}/original-tests/attempt.json",
        producer="patchproof.original-tests@1",
    )
    batch = OriginalTestBatchRecord(
        schema_version="1",
        created_at=END,
        verification_run_id=run.verification_run_id,
        task_id=run.task_id,
        task_manifest_hash=run.task_manifest_hash,
        candidate_id=run.candidate_id,
        base_commit=run.base_commit,
        patch_hash=run.patch_hash,
        environment_image_digest=run.environment_image_digest,
        sandbox_policy_version=run.sandbox_policy_version,
        declared_command_count=1,
        acquisition_attempt_record=acquisition_attempt,
        acquisition_metadata_record=acquisition_metadata,
        materialization_record=materialization_record,
        attempt_record=attempt_record,
        submitted_patch=patch_reference,
        canonical_diff=canonical_diff,
        workspace_export_metadata_records=export_metadata,
        workspace_content_manifests=content_manifests,
        baseline_execution_records=(base.execution_record,),
        baseline_test_records=(base.test_record,),
        candidate_execution_records=(candidate.execution_record,),
        candidate_test_records=(candidate.test_record,),
    )
    batch_record = _put_json(
        store,
        canonical_json_bytes(batch),
        f"verification-runs/{run_key}/original-tests/batch.json",
        producer="patchproof.original-tests@1",
    )
    return PairedOriginalTestEvidence(
        batch=batch,
        batch_record=batch_record,
        attempt=attempt,
        attempt_record=attempt_record,
        acquisition_attempt_record=acquisition_attempt,
        acquisition_metadata_record=acquisition_metadata,
        materialization=materialization,
        materialization_record=materialization_record,
        canonical_diff=canonical_diff,
        workspace_exports=recorded_exports,
        test_executions=(base, candidate),
    )


def _rebuild_evidence(
    store: LocalArtifactStore,
    creation: VerificationRunCreation,
    evidence: PairedOriginalTestEvidence,
    *,
    test_executions: tuple[RecordedTestExecution, ...] | None = None,
    workspace_exports: tuple[RecordedWorkspaceExport, ...] | None = None,
    acquisition_attempt: RepositoryAcquisitionAttempt | None = None,
    acquisition_metadata: RepositoryAcquisitionMetadata | None = None,
    materialization: WorkspaceMaterializationRecord | None = None,
) -> PairedOriginalTestEvidence:
    """Repersist a coherent graph around deliberately altered child evidence."""

    run_key = _run_key(creation)
    acquisition_attempt_reference = evidence.acquisition_attempt_record
    acquisition_metadata_reference = evidence.acquisition_metadata_record
    materialization_reference = evidence.materialization_record
    effective_materialization = materialization or evidence.materialization
    if acquisition_attempt is not None:
        acquisition_attempt_reference = _put_json(
            store,
            canonical_json_bytes(acquisition_attempt),
            f"verification-runs/{run_key}/repository/acquisition-attempt.json",
            producer="patchproof.original-tests@1",
        )
    if acquisition_metadata is not None:
        acquisition_metadata_reference = _put_json(
            store,
            canonical_json_bytes(acquisition_metadata),
            f"verification-runs/{run_key}/repository/acquisition-metadata.json",
            producer="patchproof.original-tests@1",
        )
    if materialization is not None:
        materialization_reference = _put_json(
            store,
            canonical_json_bytes(materialization),
            (f"verification-runs/{run_key}/candidate/workspace-materialization.json"),
            producer="patchproof.original-tests@1",
        )
    executions = test_executions or evidence.test_executions
    exports = workspace_exports or evidence.workspace_exports
    persisted_executions: list[RecordedTestExecution] = []
    for recorded_execution in executions:
        execution_key = hashlib.sha256(
            recorded_execution.execution_result.execution_id.encode("utf-8")
        ).hexdigest()
        prefix = f"verification-runs/{run_key}/executions/{execution_key}"
        persisted_executions.append(
            RecordedTestExecution(
                execution_result=recorded_execution.execution_result,
                test_result=recorded_execution.test_result,
                execution_record=_put_json(
                    store,
                    canonical_json_bytes(recorded_execution.execution_result),
                    f"{prefix}/execution-result.json",
                    producer="patchproof.execution-recorder@1",
                ),
                test_record=_put_json(
                    store,
                    canonical_json_bytes(recorded_execution.test_result),
                    f"{prefix}/test-result.json",
                    producer="patchproof.execution-recorder@1",
                ),
            )
        )

    persisted_exports: list[RecordedWorkspaceExport] = []
    for sequence, recorded_export in enumerate(exports):
        role = evidence.attempt.entries[sequence].role
        prefix = f"verification-runs/{run_key}/workspace-exports/{sequence:04d}-{role.value}"
        persisted_exports.append(
            RecordedWorkspaceExport(
                metadata=recorded_export.metadata,
                metadata_record=_put_json(
                    store,
                    canonical_json_bytes(recorded_export.metadata),
                    f"{prefix}/export-metadata.json",
                    producer="patchproof.original-tests@1",
                ),
                content_manifest=recorded_export.content_manifest,
            )
        )

    entries = tuple(
        old.model_copy(
            update={
                "workspace_export_metadata_record": persisted_exports[position].metadata_record,
                "workspace_content_manifest": persisted_exports[position].content_manifest,
                "execution_record": persisted_executions[position].execution_record,
                "test_record": persisted_executions[position].test_record,
            }
        )
        for position, old in enumerate(evidence.attempt.entries)
    )
    attempt = OriginalTestAttemptRecord.model_validate(
        evidence.attempt.model_copy(
            update={
                "entries": entries,
                "acquisition_attempt_record": acquisition_attempt_reference,
                "acquisition_metadata_record": acquisition_metadata_reference,
                "materialization_record": materialization_reference,
                "canonical_diff": effective_materialization.canonical_diff,
            }
        ).model_dump(mode="python", warnings=False)
    )
    attempt_record = _put_json(
        store,
        canonical_json_bytes(attempt),
        f"verification-runs/{run_key}/original-tests/attempt.json",
        producer="patchproof.original-tests@1",
    )
    command_count = evidence.batch.declared_command_count
    batch = OriginalTestBatchRecord.model_validate(
        evidence.batch.model_copy(
            update={
                "attempt_record": attempt_record,
                "acquisition_attempt_record": acquisition_attempt_reference,
                "acquisition_metadata_record": acquisition_metadata_reference,
                "materialization_record": materialization_reference,
                "submitted_patch": effective_materialization.submitted_patch,
                "canonical_diff": effective_materialization.canonical_diff,
                "workspace_export_metadata_records": tuple(
                    item.metadata_record for item in persisted_exports
                ),
                "workspace_content_manifests": tuple(
                    item.content_manifest for item in persisted_exports
                ),
                "baseline_execution_records": tuple(
                    item.execution_record for item in persisted_executions[:command_count]
                ),
                "baseline_test_records": tuple(
                    item.test_record for item in persisted_executions[:command_count]
                ),
                "candidate_execution_records": tuple(
                    item.execution_record for item in persisted_executions[command_count:]
                ),
                "candidate_test_records": tuple(
                    item.test_record for item in persisted_executions[command_count:]
                ),
            }
        ).model_dump(mode="python", warnings=False)
    )
    batch_record = _put_json(
        store,
        canonical_json_bytes(batch),
        f"verification-runs/{run_key}/original-tests/batch.json",
        producer="patchproof.original-tests@1",
    )
    return PairedOriginalTestEvidence(
        batch=batch,
        batch_record=batch_record,
        attempt=attempt,
        attempt_record=attempt_record,
        acquisition_attempt_record=acquisition_attempt_reference,
        acquisition_metadata_record=acquisition_metadata_reference,
        materialization=effective_materialization,
        materialization_record=materialization_reference,
        canonical_diff=effective_materialization.canonical_diff,
        workspace_exports=tuple(persisted_exports),
        test_executions=tuple(persisted_executions),
    )


def _run_directory(root: Path, run_id: str) -> Path:
    key = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
    return root / "verification-runs" / key


def _evidence_tree_snapshot(root: Path) -> dict[str, tuple[int, int, int, bytes]]:
    """Capture durable blob and anchor identity for mutation checks."""

    snapshot: dict[str, tuple[int, int, int, bytes]] = {}
    for evidence_root in (root / "blobs", root / "verification-runs"):
        if not evidence_root.exists():
            continue
        for path in (evidence_root, *sorted(evidence_root.rglob("*"))):
            metadata = path.lstat()
            contents = path.read_bytes() if stat.S_ISREG(metadata.st_mode) else b""
            snapshot[path.relative_to(root).as_posix()] = (
                metadata.st_mode,
                metadata.st_ino,
                metadata.st_size,
                contents,
            )
    return snapshot


def test_read_only_store_loads_but_rejects_every_mutation_without_changes(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    writable_runs = LocalVerificationRunStore(artifacts)
    created = writable_runs.create_new(creation)
    evidence = _successful_evidence(artifacts, creation)
    attempt = _failed_acquisition_attempt()
    repository_spec_hash = attempt.repository_spec_hash
    assert repository_spec_hash is not None
    artifacts.close()

    read_only_artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=False)
    read_only_runs = LocalVerificationRunStore(read_only_artifacts)
    assert read_only_runs.load(creation.verification_run.verification_run_id) == created
    before = _evidence_tree_snapshot(read_only_artifacts.root)

    mutations = (
        lambda: read_only_runs.create(creation),
        lambda: read_only_runs.create_new(creation),
        lambda: read_only_runs.persist_acquisition_failure(
            creation.verification_run.verification_run_id,
            attempt=attempt,
            repository_spec_hash=repository_spec_hash,
            created_at=NOW + timedelta(seconds=2),
        ),
        lambda: read_only_runs.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=evidence,
            ended_at=END,
            execution_duration_ms=3_000,
        ),
        lambda: read_only_runs.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE,
            evidence_index=None,
            evidence_index_kind=None,
            ended_at=END,
            execution_duration_ms=3_000,
        ),
    )
    for mutate in mutations:
        with pytest.raises(VerificationRunStoreError, match="writer lease"):
            mutate()
        assert _evidence_tree_snapshot(read_only_artifacts.root) == before


def test_read_only_store_does_not_create_a_missing_run_layout(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    artifacts = LocalArtifactStore(root, writable=True)
    artifacts.close()
    runs_root = root / "verification-runs"
    assert not runs_root.exists()

    read_only_artifacts = LocalArtifactStore(root, writable=False)
    with pytest.raises(VerificationRunStoreError, match="verification-run directory"):
        LocalVerificationRunStore(read_only_artifacts)

    assert not runs_root.exists()


def test_run_store_rejects_a_closed_artifact_handle_at_construction(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    writer = LocalArtifactStore(root, writable=True)
    LocalVerificationRunStore(writer)
    writer.close()
    reader = LocalArtifactStore(root, writable=False)
    reader.close()

    for closed_store in (writer, reader):
        with pytest.raises(VerificationRunStoreError, match="open artefact-store session"):
            LocalVerificationRunStore(closed_store)


def test_run_store_rejects_load_after_its_artifact_session_closes(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create_new(creation)

    artifacts.close()

    with pytest.raises(VerificationRunStoreError, match="open artefact-store session"):
        store.load(creation.verification_run.verification_run_id)


def test_create_uses_hashed_anchor_and_reloads_after_restart(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)

    created = store.create(creation)
    reloaded = LocalVerificationRunStore(
        LocalArtifactStore(tmp_path / "artifacts", writable=False)
    ).load(creation.verification_run.verification_run_id)

    run_directory = _run_directory(artifacts.root, creation.verification_run.verification_run_id)
    assert run_directory.is_dir()
    assert (run_directory / "start.json").is_file()
    assert not (run_directory / "final.json").exists()
    assert created.creation == creation
    assert reloaded.creation == creation
    assert reloaded.current_run.status is VerificationRunStatus.RUNNING


def test_same_create_is_idempotent_but_conflicting_run_id_is_rejected(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)

    first = store.create(creation)
    second = store.create(creation)
    conflicting = _creation(
        artifacts,
        run_id=creation.verification_run.verification_run_id,
        experiment_run_id="different-experiment",
    )

    assert second.start_record_hash == first.start_record_hash
    with pytest.raises(VerificationRunStoreError, match="different construction"):
        store.create(conflicting)


def test_create_new_rejects_every_existing_start_without_changing_create(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)

    created = store.create_new(creation)
    assert store.create(creation) == created
    with pytest.raises(VerificationRunStoreError, match="already has a durable start"):
        store.create_new(creation)


def test_lifecycle_failure_taxonomy_is_a_strict_superset_of_original_tests() -> None:
    original_values = {item.value for item in OriginalTestRunFailureKind}
    lifecycle_values = {item.value for item in VerificationRunFailureKind}

    assert original_values < lifecycle_values
    assert lifecycle_values - original_values == {
        "repository_acquisition_failed",
        "patch_application_failed",
        "workspace_materialization_failed",
        "unexpected_invocation_failure",
    }


def test_failed_acquisition_root_is_run_bound_durable_and_idempotent(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    store.create_new(creation)
    attempt = _failed_acquisition_attempt()
    repository_spec_hash = attempt.repository_spec_hash
    assert repository_spec_hash is not None

    failure_reference = store.persist_acquisition_failure(
        creation.verification_run.verification_run_id,
        attempt=attempt,
        repository_spec_hash=repository_spec_hash,
        created_at=NOW + timedelta(seconds=2),
    )
    repeated_reference = store.persist_acquisition_failure(
        creation.verification_run.verification_run_id,
        attempt=attempt,
        repository_spec_hash=repository_spec_hash,
        created_at=NOW + timedelta(seconds=2),
    )
    failure = RepositoryAcquisitionFailureRecord.model_validate_json(
        artifacts.read(failure_reference, max_bytes=failure_reference.byte_count),
        strict=True,
    )
    finalized = store.finalize_failed(
        creation.verification_run.verification_run_id,
        failure_kind=VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED,
        evidence_index=failure_reference,
        evidence_index_kind="repository_acquisition_failure",
        ended_at=END,
        execution_duration_ms=3_000,
    )

    expected_prefix = f"verification-runs/{_run_key(creation)}/repository"
    assert repeated_reference == failure_reference
    assert failure_reference.producer == "patchproof.verification-invocation@1"
    assert failure_reference.logical_name == f"{expected_prefix}/acquisition-failure.json"
    assert failure.acquisition_attempt_record.producer == ("patchproof.verification-invocation@1")
    assert failure.acquisition_attempt_record.logical_name == (
        f"{expected_prefix}/acquisition-attempt.json"
    )
    assert failure.repository_spec_hash == repository_spec_hash
    assert finalized.current_run.failure_reason == "repository_acquisition_failed"
    assert finalized.current_run.execution_ids == ()
    assert finalized.current_run.test_result_ids == ()
    assert finalized.artifact_manifest is not None
    assert finalized.artifact_manifest.evidence_coverage == ("repository_acquisition_failure")
    assert finalized.artifact_manifest.evidence_root is not None
    assert finalized.artifact_manifest.evidence_root.record == failure_reference
    assert (
        LocalVerificationRunStore(LocalArtifactStore(tmp_path / "artifacts", writable=False)).load(
            creation.verification_run.verification_run_id
        )
        == finalized
    )


def test_acquisition_failure_persistence_rejects_spec_and_time_mismatches(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    store.create_new(creation)
    attempt = _failed_acquisition_attempt()

    with pytest.raises(VerificationRunStoreError, match="repository specification"):
        store.persist_acquisition_failure(
            creation.verification_run.verification_run_id,
            attempt=attempt,
            repository_spec_hash="sha256:" + ("4" * 64),
            created_at=NOW + timedelta(seconds=2),
        )
    with pytest.raises(ValueError, match="cannot precede"):
        store.persist_acquisition_failure(
            creation.verification_run.verification_run_id,
            attempt=attempt,
            repository_spec_hash=attempt.repository_spec_hash or "",
            created_at=NOW + timedelta(milliseconds=500),
        )
    early_attempt = _failed_acquisition_attempt(
        started_at=NOW - timedelta(seconds=2),
        ended_at=NOW - timedelta(seconds=1),
    )
    with pytest.raises(VerificationRunStoreError, match="precedes the verification run"):
        store.persist_acquisition_failure(
            creation.verification_run.verification_run_id,
            attempt=early_attempt,
            repository_spec_hash=early_attempt.repository_spec_hash or "",
            created_at=NOW,
        )


@pytest.mark.parametrize(
    ("update", "error_match"),
    [
        ({"task_id": "different/task"}, "does not bind to the run"),
        (
            {"repository_spec_hash": "sha256:" + ("4" * 64)},
            "does not bind its failed attempt",
        ),
        ({"created_at": NOW}, "timestamps are out of order"),
    ],
)
def test_acquisition_failure_root_rejects_forged_binding_fields(
    tmp_path: Path,
    update: dict[str, object],
    error_match: str,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    store.create_new(creation)
    attempt = _failed_acquisition_attempt()
    failure_reference = store.persist_acquisition_failure(
        creation.verification_run.verification_run_id,
        attempt=attempt,
        repository_spec_hash=attempt.repository_spec_hash or "",
        created_at=NOW + timedelta(seconds=2),
    )
    failure = RepositoryAcquisitionFailureRecord.model_validate_json(
        artifacts.read(failure_reference, max_bytes=failure_reference.byte_count),
        strict=True,
    )
    forged = RepositoryAcquisitionFailureRecord.model_validate(
        failure.model_copy(update=update).model_dump(mode="python", warnings=False)
    )
    forged_reference = _put_json(
        artifacts,
        canonical_json_bytes(forged),
        f"verification-runs/{_run_key(creation)}/repository/acquisition-failure.json",
        producer="patchproof.verification-invocation@1",
    )

    with pytest.raises(VerificationRunStoreError, match=error_match):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED,
            evidence_index=forged_reference,
            evidence_index_kind="repository_acquisition_failure",
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_acquisition_failure_root_requires_exact_producer_and_outer_kind(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    store.create_new(creation)
    attempt = _failed_acquisition_attempt()
    failure_reference = store.persist_acquisition_failure(
        creation.verification_run.verification_run_id,
        attempt=attempt,
        repository_spec_hash=attempt.repository_spec_hash or "",
        created_at=NOW + timedelta(seconds=2),
    )
    failure_bytes = artifacts.read(
        failure_reference,
        max_bytes=failure_reference.byte_count,
    )
    wrong_producer = _put_json(
        artifacts,
        failure_bytes,
        failure_reference.logical_name,
        producer="unit-fixture@1",
    )

    with pytest.raises(VerificationRunStoreError, match="unexpected producer"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=VerificationRunFailureKind.REPOSITORY_ACQUISITION_FAILED,
            evidence_index=wrong_producer,
            evidence_index_kind="repository_acquisition_failure",
            ended_at=END,
            execution_duration_ms=3_000,
        )
    with pytest.raises(VerificationRunStoreError, match="requires repository acquisition"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=VerificationRunFailureKind.UNEXPECTED_INVOCATION_FAILURE,
            evidence_index=failure_reference,
            evidence_index_kind="repository_acquisition_failure",
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_failed_finalization_without_index_is_durable_and_idempotent(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    store.create(creation)

    finalized = store.finalize_failed(
        creation.verification_run.verification_run_id,
        failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
        evidence_index=None,
        evidence_index_kind=None,
        ended_at=END,
        execution_duration_ms=3_000,
    )
    repeated = store.finalize_failed(
        creation.verification_run.verification_run_id,
        failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
        evidence_index=None,
        evidence_index_kind=None,
        ended_at=END,
        execution_duration_ms=3_000,
    )

    assert finalized.current_run.status is VerificationRunStatus.FAILED
    assert finalized.current_run.failure_reason == "executor_failed"
    assert finalized.artifact_manifest is not None
    assert finalized.artifact_manifest.evidence_coverage == "no_durable_original_test_index"
    assert repeated.finalization == finalized.finalization
    assert (
        LocalVerificationRunStore(LocalArtifactStore(tmp_path / "artifacts", writable=False)).load(
            creation.verification_run.verification_run_id
        )
        == finalized
    )


def test_completed_finalization_derives_child_ids_from_persisted_batch(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store.create(creation)

    finalized = store.finalize_completed(
        creation.verification_run.verification_run_id,
        evidence=evidence,
        ended_at=END,
        execution_duration_ms=3_000,
    )
    repeated = store.finalize_completed(
        creation.verification_run.verification_run_id,
        evidence=evidence,
        ended_at=END,
        execution_duration_ms=3_000,
    )

    assert finalized.current_run.status is VerificationRunStatus.COMPLETED
    assert finalized.current_run.execution_ids == ("execution-0", "execution-1")
    assert finalized.current_run.test_result_ids == ("test-result-0", "test-result-1")
    assert finalized.current_run.final_report_id is None
    assert finalized.artifact_manifest is not None
    assert finalized.artifact_manifest.evidence_coverage == "complete_original_test_batch"
    assert repeated.finalization == finalized.finalization


def test_failing_candidate_tests_still_finalize_the_workflow_as_completed(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation, candidate_passed=False)
    store.create(creation)

    finalized = store.finalize_completed(
        creation.verification_run.verification_run_id,
        evidence=evidence,
        ended_at=END,
        execution_duration_ms=3_000,
    )

    assert evidence.test_executions[-1].test_result.status is ParsedTestStatus.FAILED
    assert finalized.current_run.status is VerificationRunStatus.COMPLETED
    assert finalized.current_run.failure_reason is None


def test_failed_finalization_accepts_a_partial_attempt_root(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store.create(creation)
    payload = evidence.attempt.model_dump(mode="python", warnings=False)
    payload.update(
        state="failed",
        failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED.value,
        failure_sequence=1,
        entries=evidence.attempt.entries[:1],
    )
    failed_attempt = OriginalTestAttemptRecord.model_validate(payload)
    failed_attempt_record = _put_json(
        artifacts,
        canonical_json_bytes(failed_attempt),
        (f"verification-runs/{_run_key(creation)}/original-tests/attempt.json"),
        producer="patchproof.original-tests@1",
    )

    finalized = store.finalize_failed(
        creation.verification_run.verification_run_id,
        failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
        evidence_index=failed_attempt_record,
        evidence_index_kind="original_test_attempt",
        ended_at=END,
        execution_duration_ms=3_000,
    )

    assert finalized.current_run.status is VerificationRunStatus.FAILED
    assert finalized.current_run.execution_ids == ("execution-0",)
    assert finalized.artifact_manifest is not None
    assert finalized.artifact_manifest.evidence_coverage == "partial_original_test_attempt"


def test_failed_cleanup_can_retain_a_complete_batch_root(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store.create(creation)

    finalized = store.finalize_failed(
        creation.verification_run.verification_run_id,
        failure_kind=OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED,
        evidence_index=evidence.batch_record,
        evidence_index_kind="original_test_batch",
        ended_at=END,
        execution_duration_ms=3_000,
    )

    assert finalized.current_run.status is VerificationRunStatus.FAILED
    assert finalized.current_run.execution_ids == ("execution-0", "execution-1")
    assert finalized.artifact_manifest is not None
    assert finalized.artifact_manifest.evidence_coverage == "complete_original_test_batch"
    assert (
        finalized.artifact_manifest.failure_kind
        is VerificationRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED
    )


@pytest.mark.parametrize("terminal_status", ["completed", "failed"])
def test_terminal_idempotency_rejects_different_timing(
    tmp_path: Path,
    terminal_status: str,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    store = LocalVerificationRunStore(artifacts)
    creation = _creation(artifacts)
    store.create(creation)
    if terminal_status == "completed":
        evidence = _successful_evidence(artifacts, creation)
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=evidence,
            ended_at=END,
            execution_duration_ms=3_000,
        )
        with pytest.raises(
            VerificationRunStoreError,
            match="already finalized differently",
        ):
            store.finalize_completed(
                creation.verification_run.verification_run_id,
                evidence=evidence,
                ended_at=END + timedelta(seconds=1),
                execution_duration_ms=4_000,
            )
    else:
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
            evidence_index=None,
            evidence_index_kind=None,
            ended_at=END,
            execution_duration_ms=3_000,
        )
        with pytest.raises(
            VerificationRunStoreError,
            match="already finalized differently",
        ):
            store.finalize_failed(
                creation.verification_run.verification_run_id,
                failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
                evidence_index=None,
                evidence_index_kind=None,
                ended_at=END + timedelta(seconds=1),
                execution_duration_ms=4_000,
            )


def test_noncanonical_start_anchor_is_rejected(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    anchor = (
        _run_directory(artifacts.root, creation.verification_run.verification_run_id) / "start.json"
    )
    payload = json.loads(anchor.read_text(encoding="utf-8"))
    anchor.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    with pytest.raises(VerificationRunStoreError, match="not canonical JSON"):
        store.load(creation.verification_run.verification_run_id)


def test_tampered_construction_blob_is_rejected(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    created = store.create(creation)
    digest = created.start.verification_input_record.digest.removeprefix("sha256:")
    blob = artifacts.root / "blobs" / digest
    blob.write_bytes(b"x" * created.start.verification_input_record.byte_count)

    with pytest.raises(VerificationRunStoreError, match="integrity validation"):
        store.load(creation.verification_run.verification_run_id)


def test_completed_finalization_rejects_a_tampered_execution_record(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    reference = evidence.test_executions[0].execution_record
    blob = artifacts.root / "blobs" / reference.digest.removeprefix("sha256:")
    blob.write_bytes(b"x" * reference.byte_count)

    with pytest.raises(VerificationRunStoreError, match="integrity validation"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=evidence,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_revalidates_artifact_references(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    invalid_reference = evidence.batch_record.model_copy(update={"byte_count": "invalid"})
    forged = PairedOriginalTestEvidence(
        batch=evidence.batch,
        batch_record=invalid_reference,
        attempt=evidence.attempt,
        attempt_record=evidence.attempt_record,
        acquisition_attempt_record=evidence.acquisition_attempt_record,
        acquisition_metadata_record=evidence.acquisition_metadata_record,
        materialization=evidence.materialization,
        materialization_record=evidence.materialization_record,
        canonical_diff=evidence.canonical_diff,
        workspace_exports=evidence.workspace_exports,
        test_executions=evidence.test_executions,
    )

    with pytest.raises(VerificationRunStoreError, match="invalid artefact reference"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_failed_final_anchor_publication_leaves_running_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    original_publish = store._publish_anchor

    def reject_final(path: Path, data: bytes) -> None:
        if path.name == "final.json":
            raise VerificationRunStoreError("injected final publication failure")
        original_publish(path, data)

    monkeypatch.setattr(store, "_publish_anchor", reject_final)
    with pytest.raises(VerificationRunStoreError, match="injected"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
            evidence_index=None,
            evidence_index_kind=None,
            ended_at=END,
            execution_duration_ms=3_000,
        )

    reloaded = LocalVerificationRunStore(
        LocalArtifactStore(tmp_path / "artifacts", writable=False)
    ).load(creation.verification_run.verification_run_id)
    assert reloaded.current_run.status is VerificationRunStatus.RUNNING
    assert reloaded.finalization is None


def test_failed_start_anchor_publication_can_be_retried_without_false_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    original_publish = store._publish_anchor

    def reject_start(_path: Path, _data: bytes) -> None:
        raise VerificationRunStoreError("injected start publication failure")

    monkeypatch.setattr(store, "_publish_anchor", reject_start)
    with pytest.raises(VerificationRunStoreError, match="injected"):
        store.create(creation)
    with pytest.raises(VerificationRunStoreError, match="durable start"):
        store.load(creation.verification_run.verification_run_id)

    monkeypatch.setattr(store, "_publish_anchor", original_publish)
    assert store.create(creation).current_run.status is VerificationRunStatus.RUNNING


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission checks required")
def test_unsafe_anchor_permissions_are_rejected(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    anchor = (
        _run_directory(artifacts.root, creation.verification_run.verification_run_id) / "start.json"
    )
    anchor.chmod(0o644)

    with pytest.raises(VerificationRunStoreError, match="permissions"):
        store.load(creation.verification_run.verification_run_id)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink checks required")
def test_symlink_anchor_is_rejected(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    anchor = (
        _run_directory(artifacts.root, creation.verification_run.verification_run_id) / "start.json"
    )
    target = tmp_path / "replacement.json"
    target.write_bytes(anchor.read_bytes())
    target.chmod(0o600)
    anchor.unlink()
    anchor.symlink_to(target)

    with pytest.raises(VerificationRunStoreError, match="regular file"):
        store.load(creation.verification_run.verification_run_id)


@pytest.mark.skipif(os.name != "posix", reason="POSIX hard-link checks required")
def test_hard_linked_anchor_is_rejected(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    anchor = (
        _run_directory(artifacts.root, creation.verification_run.verification_run_id) / "start.json"
    )
    os.link(anchor, tmp_path / "second-link.json")

    with pytest.raises(VerificationRunStoreError, match="hard-link count"):
        store.load(creation.verification_run.verification_run_id)


def test_completed_run_cannot_be_refinalized_as_failed(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store.create(creation)
    store.finalize_completed(
        creation.verification_run.verification_run_id,
        evidence=evidence,
        ended_at=END,
        execution_duration_ms=3_000,
    )

    with pytest.raises(VerificationRunStoreError, match="already finalized differently"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
            evidence_index=None,
            evidence_index_kind=None,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_run_id_with_control_characters_is_rejected_at_store_boundary(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts, run_id="unsafe\nrun")
    store = LocalVerificationRunStore(artifacts)

    with pytest.raises(ValueError, match="control-free"):
        store.create(creation)


def test_completed_finalization_reconciles_in_memory_evidence_members(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store.create(creation)
    replaced = PairedOriginalTestEvidence(
        batch=evidence.batch,
        batch_record=evidence.batch_record,
        attempt=evidence.attempt,
        attempt_record=evidence.attempt_record,
        acquisition_attempt_record=evidence.acquisition_attempt_record,
        acquisition_metadata_record=evidence.acquisition_metadata_record,
        materialization=evidence.materialization,
        materialization_record=evidence.materialization_record,
        canonical_diff=evidence.canonical_diff,
        workspace_exports=(),
        test_executions=evidence.test_executions,
    )

    with pytest.raises(
        VerificationRunStoreError,
        match="incomplete workspace exports",
    ):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=replaced,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_rejects_base_candidate_execution_swap(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=tuple(reversed(evidence.test_executions)),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="does not bind"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_rejects_same_version_with_different_sandbox_limits(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    altered_limits = original.execution_result.sandbox.limits.model_copy(
        update={
            "timeout_ms": original.execution_result.sandbox.limits.timeout_ms + 1,
        }
    )
    altered_sandbox = original.execution_result.sandbox.model_copy(
        update={"limits": altered_limits}
    )
    altered_execution = original.execution_result.model_copy(update={"sandbox": altered_sandbox})
    altered_recorded = RecordedTestExecution(
        execution_result=altered_execution,
        test_result=original.test_result,
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(altered_recorded, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="does not bind"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


@pytest.mark.parametrize(
    "forged_hash",
    ["execution_input_hash", "environment_digest", "test_definition_hash"],
)
def test_completed_finalization_recomputes_execution_identity_hashes(
    tmp_path: Path,
    forged_hash: str,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    execution = original.execution_result
    test = original.test_result
    if forged_hash == "test_definition_hash":
        test = test.model_copy(update={forged_hash: "sha256:" + ("f" * 64)})
    else:
        execution = execution.model_copy(update={forged_hash: "sha256:" + ("f" * 64)})
    forged_recorded = RecordedTestExecution(
        execution_result=execution,
        test_result=test,
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(forged_recorded, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="same original-test observation"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_rejects_cross_namespace_child_id_collision(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    colliding = RecordedTestExecution(
        execution_result=original.execution_result,
        test_result=original.test_result.model_copy(
            update={"test_result_id": original.execution_result.execution_id}
        ),
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(colliding, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="namespaces must be disjoint"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_rejects_same_version_with_different_export_limits(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    candidate_export = evidence.workspace_exports[1]
    altered_policy = WorkspaceExportPolicy.model_validate(
        candidate_export.metadata.policy.model_copy(
            update={"max_files": candidate_export.metadata.policy.max_files - 1}
        ).model_dump(mode="python", warnings=False)
    )
    altered_metadata = ExecutionWorkspaceExportMetadata.model_validate(
        candidate_export.metadata.model_copy(
            update={
                "policy": altered_policy,
                "policy_hash": canonical_model_digest(altered_policy),
            }
        ).model_dump(mode="python", warnings=False)
    )
    altered_export = RecordedWorkspaceExport(
        metadata=altered_metadata,
        metadata_record=candidate_export.metadata_record,
        content_manifest=candidate_export.content_manifest,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        workspace_exports=(evidence.workspace_exports[0], altered_export),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="different effective policies"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_workspace_manifest_policy_cap_is_checked_before_blob_parse(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    base_export = evidence.workspace_exports[0]
    policy = WorkspaceExportPolicy.model_validate(
        base_export.metadata.policy.model_copy(
            update={"max_manifest_bytes": base_export.content_manifest.byte_count - 1}
        ).model_dump(mode="python", warnings=False)
    )
    metadata = ExecutionWorkspaceExportMetadata.model_validate(
        base_export.metadata.model_copy(
            update={
                "policy": policy,
                "policy_version": policy.policy_version,
                "policy_hash": canonical_model_digest(policy),
            }
        ).model_dump(mode="python", warnings=False)
    )
    altered_export = RecordedWorkspaceExport(
        metadata=metadata,
        metadata_record=base_export.metadata_record,
        content_manifest=base_export.content_manifest,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        workspace_exports=(altered_export, evidence.workspace_exports[1]),
    )
    manifest_blob = (
        artifacts.root / "blobs" / base_export.content_manifest.digest.removeprefix("sha256:")
    )
    manifest_blob.unlink()
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="manifest-byte policy"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_unsafe_workspace_manifest_validation_is_wrapped_at_store_boundary(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    unsafe_payload = {
        "canonicalization_version": "workspace-content-v1",
        "entries": [
            {
                "byte_count": 1,
                "content_digest": "sha256:" + ("4" * 64),
                "git_mode": "100644",
                "git_object_id": "3" * 40,
                "kind": "regular",
                "path": "../escape.py",
            }
        ],
        "schema_version": "1",
    }
    unsafe_bytes = json.dumps(
        unsafe_payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    unsafe_reference = _put_json(
        artifacts,
        unsafe_bytes,
        (
            f"verification-runs/{_run_key(creation)}/workspace-exports/"
            "0000-base/content-manifest.json"
        ),
        producer="patchproof.original-tests@1",
    )
    base_export = evidence.workspace_exports[0]
    unsafe_metadata = ExecutionWorkspaceExportMetadata.model_validate(
        base_export.metadata.model_copy(
            update={
                "workspace_digest": unsafe_reference.digest,
                "content_manifest_byte_count": unsafe_reference.byte_count,
            }
        ).model_dump(mode="python", warnings=False)
    )
    unsafe_export = RecordedWorkspaceExport(
        metadata=unsafe_metadata,
        metadata_record=base_export.metadata_record,
        content_manifest=unsafe_reference,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        workspace_exports=(unsafe_export, evidence.workspace_exports[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="not valid strict JSON"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_parser_configuration_hash_is_recomputed_before_graph_acceptance(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    forged_parser_hash = "sha256:" + ("f" * 64)
    forged_test = original.test_result.model_copy(
        update={
            "parser_configuration_hash": forged_parser_hash,
            "test_definition_hash": derive_test_definition_hash(
                command=original.test_result.test_command,
                logical_cwd=original.test_result.logical_cwd,
                workspace=original.test_result.workspace,
                suite_role=original.test_result.suite_role,
                framework=original.test_result.framework,
                parser_name=original.test_result.parser_name,
                parser_version=original.test_result.parser_version,
                parser_configuration_hash=forged_parser_hash,
            ),
        }
    )
    forged_recorded = RecordedTestExecution(
        execution_result=original.execution_result,
        test_result=forged_test,
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(forged_recorded, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="not valid strict JSON"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


@pytest.mark.parametrize("alteration", ["commit", "policy"])
def test_completed_finalization_revalidates_acquisition_identity_and_policy(
    tmp_path: Path,
    alteration: str,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    metadata_reference = evidence.acquisition_metadata_record
    attempt_reference = evidence.acquisition_attempt_record
    metadata = RepositoryAcquisitionMetadata.model_validate_json(
        artifacts.read(
            metadata_reference,
            max_bytes=metadata_reference.byte_count,
        ),
        strict=True,
    )
    attempt = RepositoryAcquisitionAttempt.model_validate_json(
        artifacts.read(
            attempt_reference,
            max_bytes=attempt_reference.byte_count,
        ),
        strict=True,
    )
    if alteration == "commit":
        metadata = RepositoryAcquisitionMetadata.model_validate(
            metadata.model_copy(
                update={
                    "requested_commit": "f" * 40,
                    "resolved_commit": "f" * 40,
                }
            ).model_dump(mode="python", warnings=False)
        )
        attempt = RepositoryAcquisitionAttempt.model_validate(
            attempt.model_copy(
                update={"success_metadata_hash": canonical_model_digest(metadata)}
            ).model_dump(mode="python", warnings=False)
        )
        message = "does not bind"
    else:
        policy = RepositoryAcquisitionPolicyEvidence.model_validate(
            attempt.policy.model_copy(update={"max_object_count": 3}).model_dump(
                mode="python", warnings=False
            )
        )
        attempt = RepositoryAcquisitionAttempt.model_validate(
            attempt.model_copy(
                update={
                    "policy": policy,
                    "policy_hash": canonical_model_digest(policy),
                }
            ).model_dump(mode="python", warnings=False)
        )
        message = "recorded policy"
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        acquisition_attempt=attempt,
        acquisition_metadata=metadata,
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match=message):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_revalidates_materialization_binding(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    altered_materialization = WorkspaceMaterializationRecord.model_validate(
        evidence.materialization.model_copy(update={"task_id": "other-task"}).model_dump(
            mode="python", warnings=False
        )
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        materialization=altered_materialization,
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="does not bind"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_recomputes_workspace_export_aggregates(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    base_export = evidence.workspace_exports[0]
    altered_metadata = ExecutionWorkspaceExportMetadata.model_validate(
        base_export.metadata.model_copy(update={"file_count": 2}).model_dump(
            mode="python", warnings=False
        )
    )
    altered_export = RecordedWorkspaceExport(
        metadata=altered_metadata,
        metadata_record=base_export.metadata_record,
        content_manifest=base_export.content_manifest,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        workspace_exports=(altered_export, evidence.workspace_exports[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="aggregates"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


@pytest.mark.parametrize("alteration", ["command", "timing"])
def test_completed_finalization_reconciles_execution_command_and_timing(
    tmp_path: Path,
    alteration: str,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    if alteration == "command":
        execution = original.execution_result.model_copy(
            update={"command": original.test_result.test_command}
        )
        test = original.test_result
    else:
        execution = original.execution_result
        test = original.test_result.model_copy(update={"ended_at": END + timedelta(milliseconds=1)})
    altered = RecordedTestExecution(
        execution_result=execution,
        test_result=test,
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(altered, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="same original-test observation"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END + timedelta(milliseconds=1),
            execution_duration_ms=3_001,
        )


@pytest.mark.parametrize(
    ("execution_updates", "message"),
    [
        ({"produced_artifacts": ()}, "produced-artifact"),
        ({"parsing_warnings": ("forged warning",)}, "same original-test observation"),
    ],
)
def test_completed_finalization_reconciles_junit_and_parser_warnings(
    tmp_path: Path,
    execution_updates: dict[str, object],
    message: str,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    altered_recorded = RecordedTestExecution(
        execution_result=original.execution_result.model_copy(update=execution_updates),
        test_result=original.test_result,
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(altered_recorded, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match=message):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_rejects_removed_workspace_after_unverified_cleanup(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    warnings = (CONTAINER_CLEANUP_UNVERIFIED_WARNING,)
    altered_recorded = RecordedTestExecution(
        execution_result=original.execution_result.model_copy(
            update={
                "cleanup_reason": ExecutionCleanupReason.REMOVE_FAILED,
                "cleanup_attempted": True,
                "cleanup_confirmed_absent": False,
                "parsing_warnings": warnings,
            }
        ),
        test_result=original.test_result.model_copy(update={"parsing_warnings": warnings}),
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(altered_recorded, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="workspace disposition"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_failed_finalization_requires_unverified_cleanup_recorder_warning(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    altered_recorded = RecordedTestExecution(
        execution_result=original.execution_result.model_copy(
            update={
                "cleanup_reason": ExecutionCleanupReason.REMOVE_FAILED,
                "cleanup_attempted": True,
                "cleanup_confirmed_absent": False,
            }
        ),
        test_result=original.test_result,
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(altered_recorded, evidence.test_executions[1]),
    )
    failed_entry = forged.attempt.entries[0].model_copy(
        update={
            "execution_workspace_disposition": ExecutionWorkspaceDisposition.QUARANTINED,
        }
    )
    failed_attempt = OriginalTestAttemptRecord.model_validate(
        forged.attempt.model_copy(
            update={
                "state": "failed",
                "failure_kind": (OriginalTestRunFailureKind.CONTAINER_CLEANUP_UNVERIFIED.value),
                "failure_sequence": 0,
                "entries": (failed_entry,),
            }
        ).model_dump(mode="python", warnings=False)
    )
    failed_attempt_reference = _put_json(
        artifacts,
        canonical_json_bytes(failed_attempt),
        f"verification-runs/{_run_key(creation)}/original-tests/attempt.json",
        producer="patchproof.original-tests@1",
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="recorder warning"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.CONTAINER_CLEANUP_UNVERIFIED,
            evidence_index=failed_attempt_reference,
            evidence_index_kind="original_test_attempt",
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_rejects_spurious_unverified_cleanup_warning(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    original = evidence.test_executions[0]
    warnings = (CONTAINER_CLEANUP_UNVERIFIED_WARNING,)
    altered_recorded = RecordedTestExecution(
        execution_result=original.execution_result.model_copy(
            update={"parsing_warnings": warnings}
        ),
        test_result=original.test_result.model_copy(update={"parsing_warnings": warnings}),
        execution_record=original.execution_record,
        test_record=original.test_record,
    )
    forged = _rebuild_evidence(
        artifacts,
        creation,
        evidence,
        test_executions=(altered_recorded, evidence.test_executions[1]),
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="recorder warning"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_completed_finalization_rejects_missing_transitive_manifest(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    reference = evidence.workspace_exports[0].content_manifest
    (artifacts.root / "blobs" / reference.digest.removeprefix("sha256:")).unlink()

    with pytest.raises(VerificationRunStoreError, match="integrity validation"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=evidence,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_failure_root_kind_must_match_outer_failure(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="complete batch failure root"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
            evidence_index=evidence.batch_record,
            evidence_index_kind="original_test_batch",
            ended_at=END,
            execution_duration_ms=3_000,
        )
    with pytest.raises(VerificationRunStoreError, match="successful attempt root"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
            evidence_index=evidence.attempt_record,
            evidence_index_kind="original_test_attempt",
            ended_at=END,
            execution_duration_ms=3_000,
        )
    failed_attempt = OriginalTestAttemptRecord.model_validate(
        evidence.attempt.model_copy(
            update={
                "state": "failed",
                "failure_kind": OriginalTestRunFailureKind.EXECUTOR_FAILED.value,
                "failure_sequence": 1,
                "entries": evidence.attempt.entries[:1],
            }
        ).model_dump(mode="python", warnings=False)
    )
    failed_attempt_reference = _put_json(
        artifacts,
        canonical_json_bytes(failed_attempt),
        (f"verification-runs/{_run_key(creation)}/original-tests/attempt.json"),
        producer="patchproof.original-tests@1",
    )
    with pytest.raises(VerificationRunStoreError, match="does not match"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.EXECUTION_WORKSPACE_EXPORT_FAILED,
            evidence_index=failed_attempt_reference,
            evidence_index_kind="original_test_attempt",
            ended_at=END,
            execution_duration_ms=3_000,
        )


@pytest.mark.parametrize(
    ("ended_at", "duration"),
    [
        (END.replace(tzinfo=None), 3_000),
        (END, True),
        (END, -1),
    ],
)
def test_terminal_timing_is_strictly_validated_before_finalization(
    tmp_path: Path,
    ended_at: datetime,
    duration: int,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises((TypeError, ValueError)):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.EXECUTOR_FAILED,
            evidence_index=None,
            evidence_index_kind=None,
            ended_at=ended_at,
            execution_duration_ms=duration,
        )


def test_terminal_time_cannot_precede_reachable_child_evidence(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(ValueError, match="must not precede completed evidence"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=evidence,
            ended_at=END - timedelta(milliseconds=1),
            execution_duration_ms=2_999,
        )


@pytest.mark.skipif(os.name != "posix", reason="POSIX FIFO checks required")
def test_fifo_anchor_is_rejected_without_blocking(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    anchor = (
        _run_directory(artifacts.root, creation.verification_run.verification_run_id) / "start.json"
    )
    anchor.unlink()
    os.mkfifo(anchor, mode=0o600)

    with pytest.raises(VerificationRunStoreError, match="regular file"):
        store.load(creation.verification_run.verification_run_id)


def test_duplicate_json_key_and_oversized_anchor_are_rejected(tmp_path: Path) -> None:
    for run_id, payload, message in (
        ("duplicate-anchor", b'{"schema_version":"1","schema_version":"1"}', "strict JSON"),
        ("oversized-anchor", b"x" * (256 * 1024 + 1), "exceeds"),
    ):
        artifacts = LocalArtifactStore(tmp_path / run_id, writable=True)
        creation = _creation(artifacts, run_id=run_id)
        store = LocalVerificationRunStore(artifacts)
        store.create(creation)
        anchor = _run_directory(artifacts.root, run_id) / "start.json"
        anchor.write_bytes(payload)
        anchor.chmod(0o600)

        with pytest.raises(VerificationRunStoreError, match=message):
            store.load(run_id)


def test_existing_anchor_cannot_be_replaced_with_other_content(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    anchor = (
        _run_directory(artifacts.root, creation.verification_run.verification_run_id) / "start.json"
    )

    with pytest.raises(VerificationRunStoreError, match="other content"):
        store._publish_anchor(anchor, b"{}")
    assert store.load(creation.verification_run.verification_run_id).creation == creation


def test_oversized_index_record_is_rejected_before_read(tmp_path: Path) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    oversized_reference = evidence.batch_record.model_copy(
        update={"byte_count": 16 * 1024 * 1024 + 1}
    )
    forged = PairedOriginalTestEvidence(
        batch=evidence.batch,
        batch_record=oversized_reference,
        attempt=evidence.attempt,
        attempt_record=evidence.attempt_record,
        acquisition_attempt_record=evidence.acquisition_attempt_record,
        acquisition_metadata_record=evidence.acquisition_metadata_record,
        materialization=evidence.materialization,
        materialization_record=evidence.materialization_record,
        canonical_diff=evidence.canonical_diff,
        workspace_exports=evidence.workspace_exports,
        test_executions=evidence.test_executions,
    )
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)

    with pytest.raises(VerificationRunStoreError, match="byte limit"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=forged,
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_index_reference_producer_and_declared_kind_are_validated(
    tmp_path: Path,
) -> None:
    artifacts = LocalArtifactStore(tmp_path / "artifacts", writable=True)
    creation = _creation(artifacts)
    evidence = _successful_evidence(artifacts, creation)
    store = LocalVerificationRunStore(artifacts)
    store.create(creation)
    wrong_producer = evidence.batch_record.model_copy(update={"producer": "forged-producer@1"})

    with pytest.raises(VerificationRunStoreError, match="producer metadata"):
        store.finalize_completed(
            creation.verification_run.verification_run_id,
            evidence=PairedOriginalTestEvidence(
                batch=evidence.batch,
                batch_record=wrong_producer,
                attempt=evidence.attempt,
                attempt_record=evidence.attempt_record,
                acquisition_attempt_record=evidence.acquisition_attempt_record,
                acquisition_metadata_record=evidence.acquisition_metadata_record,
                materialization=evidence.materialization,
                materialization_record=evidence.materialization_record,
                canonical_diff=evidence.canonical_diff,
                workspace_exports=evidence.workspace_exports,
                test_executions=evidence.test_executions,
            ),
            ended_at=END,
            execution_duration_ms=3_000,
        )
    with pytest.raises(VerificationRunStoreError, match="producer metadata"):
        store.finalize_failed(
            creation.verification_run.verification_run_id,
            failure_kind=OriginalTestRunFailureKind.CONTROL_WORKSPACE_CLEANUP_FAILED,
            evidence_index=evidence.attempt_record,
            evidence_index_kind="original_test_batch",
            ended_at=END,
            execution_duration_ms=3_000,
        )


def test_invalid_unicode_surrogate_run_id_is_rejected(tmp_path: Path) -> None:
    store = LocalVerificationRunStore(LocalArtifactStore(tmp_path / "artifacts", writable=True))

    with pytest.raises(ValueError, match="valid UTF-8"):
        store.load("\ud800")
