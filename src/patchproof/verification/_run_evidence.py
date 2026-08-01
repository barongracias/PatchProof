"""Strict traversal of evidence indexed by a durable verification run.

The lifecycle store owns atomic state transitions.  This private mixin owns the
separate concern of proving that an original-test root reaches one coherent,
identity-bound evidence graph.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from patchproof.artifacts import ArtifactReference, LocalArtifactStore
from patchproof.sandbox.docker import LOCAL_DOCKER_CAPABILITY_LIMITATIONS
from patchproof.sandbox.git import (
    RepositoryAcquisitionAttempt,
    RepositoryAcquisitionMetadata,
)
from patchproof.sandbox.models import (
    BaseWorkspace,
    CandidateWorkspace,
    ExecutionCleanupReason,
    ExecutionPurpose,
    ExecutionResult,
    ParserConfiguration,
    ResultOrigin,
    TestFramework,
    TestResult,
    TestSuiteRole,
    VerificationRun,
    VerificationRunOwner,
)
from patchproof.sandbox.workspace_export import (
    MAX_WORKSPACE_CONTENT_MANIFEST_BYTES,
    ExecutionWorkspaceExportMetadata,
    WorkspaceContentManifest,
    WorkspaceEntryKind,
)
from patchproof.sandbox.workspaces import WorkspaceRole
from patchproof.serialization import canonical_model_digest
from patchproof.verification._run_store_errors import VerificationRunStoreError
from patchproof.verification.execution_records import (
    CONTAINER_CLEANUP_UNVERIFIED_WARNING,
    derive_execution_environment_digest,
    derive_execution_input_hash,
    derive_test_definition_hash,
)
from patchproof.verification.failures import RepositoryAcquisitionFailureRecord
from patchproof.verification.original_tests import (
    ORIGINAL_TEST_ENVIRONMENT,
    ExecutionWorkspaceDisposition,
    OriginalTestAttemptEntry,
    OriginalTestAttemptRecord,
    OriginalTestBatchRecord,
    PairedOriginalTestEvidence,
    WorkspaceMaterializationRecord,
)
from patchproof.verification.pytest_command import (
    PytestCommandError,
    instrument_pytest_command,
)
from patchproof.verification.run_records import VerificationRunCreation

_MAX_JSON_RECORD_BYTES = 16 * 1024 * 1024
_WORKSPACE_REMOVAL_SAFE_CLEANUP_REASONS = frozenset(
    {
        ExecutionCleanupReason.NOT_REQUIRED,
        ExecutionCleanupReason.CONFIRMED_ABSENT,
    }
)
_SAFE_EXECUTION_WORKSPACE_DISPOSITIONS = frozenset(
    {
        ExecutionWorkspaceDisposition.REMOVED,
        ExecutionWorkspaceDisposition.REMOVAL_FAILED,
    }
)
_UNSAFE_EXECUTION_WORKSPACE_DISPOSITIONS = frozenset(
    {
        ExecutionWorkspaceDisposition.QUARANTINED,
        ExecutionWorkspaceDisposition.QUARANTINE_FAILED,
    }
)


class _StoredRun(Protocol):
    @property
    def creation(self) -> VerificationRunCreation: ...


@dataclass(frozen=True, slots=True)
class _ValidatedWorkspaceExport:
    metadata: ExecutionWorkspaceExportMetadata
    content_manifest: WorkspaceContentManifest


@dataclass(frozen=True, slots=True)
class ValidatedAttemptGraph:
    attempt: OriginalTestAttemptRecord
    acquisition_attempt: RepositoryAcquisitionAttempt
    acquisition_metadata: RepositoryAcquisitionMetadata
    materialization: WorkspaceMaterializationRecord
    exports: tuple[_ValidatedWorkspaceExport, ...]
    execution_ids: tuple[str, ...]
    test_result_ids: tuple[str, ...]
    latest_evidence_at: datetime


@dataclass(frozen=True, slots=True)
class ValidatedRepositoryAcquisitionFailure:
    """Strictly loaded failed-acquisition root and its referenced attempt."""

    failure: RepositoryAcquisitionFailureRecord
    attempt: RepositoryAcquisitionAttempt
    latest_evidence_at: datetime


class VerificationEvidenceGraphMixin:
    """Private evidence-validation operations used by the lifecycle facade."""

    _artifacts: LocalArtifactStore

    def _read_model[ModelT: BaseModel](
        self,
        reference: ArtifactReference,
        model_type: type[ModelT],
        *,
        label: str,
        max_bytes: int = _MAX_JSON_RECORD_BYTES,
    ) -> ModelT:
        """Implemented by the lifecycle store's canonical record reader."""

        raise NotImplementedError

    def _validate_completed_evidence(
        self,
        stored: _StoredRun,
        evidence: PairedOriginalTestEvidence,
    ) -> tuple[
        OriginalTestBatchRecord,
        tuple[str, ...],
        tuple[str, ...],
        datetime,
    ]:
        if not isinstance(evidence, PairedOriginalTestEvidence):
            raise TypeError("evidence must be PairedOriginalTestEvidence")
        batch, execution_ids, test_result_ids, latest_evidence_at = self._load_batch_graph(
            stored,
            evidence.batch_record,
            require_succeeded_attempt=True,
        )
        persisted_attempt = self._read_model(
            evidence.attempt_record,
            OriginalTestAttemptRecord,
            label="successful original-test attempt",
        )
        persisted_materialization = self._read_model(
            evidence.materialization_record,
            WorkspaceMaterializationRecord,
            label="successful workspace materialization",
        )
        if (
            batch != evidence.batch
            or persisted_attempt != evidence.attempt
            or batch.attempt_record != evidence.attempt_record
            or batch.acquisition_attempt_record != evidence.acquisition_attempt_record
            or batch.acquisition_metadata_record != evidence.acquisition_metadata_record
            or batch.materialization_record != evidence.materialization_record
            or batch.canonical_diff != evidence.canonical_diff
            or persisted_materialization != evidence.materialization
        ):
            raise VerificationRunStoreError(
                "successful original-test evidence differs from persisted records"
            )
        if len(evidence.workspace_exports) != len(batch.workspace_export_metadata_records):
            raise VerificationRunStoreError("successful evidence has incomplete workspace exports")
        for position, recorded_export in enumerate(evidence.workspace_exports):
            if (
                recorded_export.metadata_record != batch.workspace_export_metadata_records[position]
                or recorded_export.content_manifest != batch.workspace_content_manifests[position]
            ):
                raise VerificationRunStoreError(
                    "successful workspace-export ordering differs from its batch"
                )
            persisted_metadata = self._read_model(
                recorded_export.metadata_record,
                ExecutionWorkspaceExportMetadata,
                label="successful workspace-export metadata",
            )
            if persisted_metadata != recorded_export.metadata:
                raise VerificationRunStoreError(
                    "successful in-memory export differs from persisted metadata"
                )
        expected_execution_records = (
            *batch.baseline_execution_records,
            *batch.candidate_execution_records,
        )
        expected_test_records = (
            *batch.baseline_test_records,
            *batch.candidate_test_records,
        )
        if len(evidence.test_executions) != len(expected_execution_records):
            raise VerificationRunStoreError("successful evidence has incomplete test executions")
        for position, recorded in enumerate(evidence.test_executions):
            if (
                recorded.execution_record != expected_execution_records[position]
                or recorded.test_record != expected_test_records[position]
            ):
                raise VerificationRunStoreError(
                    "successful evidence record ordering differs from its batch"
                )
            persisted_execution = self._read_model(
                recorded.execution_record,
                ExecutionResult,
                label="successful execution record",
            )
            persisted_test = self._read_model(
                recorded.test_record,
                TestResult,
                label="successful test record",
            )
            if (
                persisted_execution != recorded.execution_result
                or persisted_test != recorded.test_result
            ):
                raise VerificationRunStoreError(
                    "successful in-memory evidence differs from persisted child records"
                )
        return batch, execution_ids, test_result_ids, latest_evidence_at

    def _load_repository_acquisition_failure(
        self,
        stored: _StoredRun,
        reference: ArtifactReference,
    ) -> ValidatedRepositoryAcquisitionFailure:
        running = stored.creation.verification_run
        run_key = _identity_key(running.verification_run_id)
        self._validate_reference_metadata(
            reference,
            producer="patchproof.verification-invocation@1",
            logical_name=f"verification-runs/{run_key}/repository/acquisition-failure.json",
            label="repository acquisition failure record",
        )
        failure = self._read_model(
            reference,
            RepositoryAcquisitionFailureRecord,
            label="repository acquisition failure record",
        )
        self._validate_reference_metadata(
            failure.acquisition_attempt_record,
            producer="patchproof.verification-invocation@1",
            logical_name=f"verification-runs/{run_key}/repository/acquisition-attempt.json",
            label="failed repository acquisition attempt",
        )
        attempt = self._read_model(
            failure.acquisition_attempt_record,
            RepositoryAcquisitionAttempt,
            label="failed repository acquisition attempt",
        )
        if (
            failure.verification_run_id != running.verification_run_id
            or failure.task_id != running.task_id
            or failure.task_manifest_hash != running.task_manifest_hash
            or failure.candidate_id != running.candidate_id
            or failure.base_commit != running.base_commit
            or failure.patch_hash != running.patch_hash
        ):
            raise VerificationRunStoreError(
                "repository acquisition failure does not bind to the run"
            )
        if (
            attempt.terminal_state != "failed"
            or attempt.repository_spec_hash is None
            or attempt.repository_spec_hash != failure.repository_spec_hash
        ):
            raise VerificationRunStoreError(
                "repository acquisition failure does not bind its failed attempt"
            )
        if not (running.started_at <= attempt.started_at <= attempt.ended_at <= failure.created_at):
            raise VerificationRunStoreError(
                "repository acquisition failure timestamps are out of order"
            )
        return ValidatedRepositoryAcquisitionFailure(
            failure=failure,
            attempt=attempt,
            latest_evidence_at=failure.created_at,
        )

    def _load_batch_graph(
        self,
        stored: _StoredRun,
        reference: ArtifactReference,
        *,
        require_succeeded_attempt: bool,
    ) -> tuple[
        OriginalTestBatchRecord,
        tuple[str, ...],
        tuple[str, ...],
        datetime,
    ]:
        run_key = _identity_key(stored.creation.verification_run.verification_run_id)
        self._validate_reference_metadata(
            reference,
            producer="patchproof.original-tests@1",
            logical_name=f"verification-runs/{run_key}/original-tests/batch.json",
            label="original-test batch record",
        )
        batch = self._read_model(
            reference,
            OriginalTestBatchRecord,
            label="original-test batch record",
        )
        self._validate_evidence_binding(stored.creation.verification_run, batch)
        graph = self._load_attempt_graph(
            stored,
            batch.attempt_record,
            require_succeeded=require_succeeded_attempt,
        )
        attempt = graph.attempt
        if attempt.state != "succeeded":
            raise VerificationRunStoreError(
                "complete batch does not reference a successful attempt"
            )
        execution_references = (
            *batch.baseline_execution_records,
            *batch.candidate_execution_records,
        )
        test_references = (
            *batch.baseline_test_records,
            *batch.candidate_test_records,
        )
        if (
            batch.declared_command_count != attempt.declared_command_count
            or batch.acquisition_attempt_record != attempt.acquisition_attempt_record
            or batch.acquisition_metadata_record != attempt.acquisition_metadata_record
            or batch.materialization_record != attempt.materialization_record
            or batch.canonical_diff != attempt.canonical_diff
            or batch.submitted_patch != graph.materialization.submitted_patch
            or batch.canonical_diff != graph.materialization.canonical_diff
            or batch.workspace_export_metadata_records
            != tuple(entry.workspace_export_metadata_record for entry in attempt.entries)
            or batch.workspace_content_manifests
            != tuple(entry.workspace_content_manifest for entry in attempt.entries)
            or tuple(entry.execution_record for entry in attempt.entries) != execution_references
            or tuple(entry.test_record for entry in attempt.entries) != test_references
        ):
            raise VerificationRunStoreError(
                "batch references do not exactly match its successful attempt graph"
            )
        return (
            batch,
            graph.execution_ids,
            graph.test_result_ids,
            max(batch.created_at, graph.latest_evidence_at),
        )

    def _load_attempt_graph(
        self,
        stored: _StoredRun,
        reference: ArtifactReference,
        *,
        require_succeeded: bool,
    ) -> ValidatedAttemptGraph:
        running = stored.creation.verification_run
        run_key = _identity_key(running.verification_run_id)
        self._validate_reference_metadata(
            reference,
            producer="patchproof.original-tests@1",
            logical_name=f"verification-runs/{run_key}/original-tests/attempt.json",
            label="original-test attempt record",
        )
        attempt = self._read_model(
            reference,
            OriginalTestAttemptRecord,
            label="original-test attempt record",
        )
        self._validate_evidence_binding(running, attempt)
        if require_succeeded and attempt.state != "succeeded":
            raise VerificationRunStoreError("completed run requires a successful attempt index")

        self._validate_reference_metadata(
            attempt.acquisition_attempt_record,
            producer="patchproof.original-tests@1",
            logical_name=(f"verification-runs/{run_key}/repository/acquisition-attempt.json"),
            label="repository acquisition attempt",
        )
        self._validate_reference_metadata(
            attempt.acquisition_metadata_record,
            producer="patchproof.original-tests@1",
            logical_name=(f"verification-runs/{run_key}/repository/acquisition-metadata.json"),
            label="repository acquisition metadata",
        )
        self._validate_reference_metadata(
            attempt.materialization_record,
            producer="patchproof.original-tests@1",
            logical_name=(f"verification-runs/{run_key}/candidate/workspace-materialization.json"),
            label="workspace materialization record",
        )
        acquisition_attempt = self._read_model(
            attempt.acquisition_attempt_record,
            RepositoryAcquisitionAttempt,
            label="repository acquisition attempt",
        )
        acquisition_metadata = self._read_model(
            attempt.acquisition_metadata_record,
            RepositoryAcquisitionMetadata,
            label="repository acquisition metadata",
        )
        materialization = self._read_model(
            attempt.materialization_record,
            WorkspaceMaterializationRecord,
            label="workspace materialization record",
        )
        self._validate_acquisition_and_materialization(
            stored,
            acquisition_attempt=acquisition_attempt,
            acquisition_metadata=acquisition_metadata,
            materialization=materialization,
            canonical_diff=attempt.canonical_diff,
        )

        exports: list[_ValidatedWorkspaceExport] = []
        execution_ids: list[str] = []
        test_result_ids: list[str] = []
        evidence_times = [
            attempt.updated_at,
            acquisition_attempt.ended_at,
            acquisition_metadata.acquired_at,
            materialization.created_at,
        ]
        role_digests: dict[WorkspaceRole, str] = {}
        role_index_digests: dict[WorkspaceRole, str] = {}
        export_policy: BaseModel | None = None
        for entry in attempt.entries:
            workspace_export = self._load_workspace_export(
                stored,
                materialization=materialization,
                entry=entry,
            )
            exports.append(workspace_export)
            evidence_times.append(workspace_export.metadata.created_at)
            if export_policy is None:
                export_policy = workspace_export.metadata.policy
            elif export_policy != workspace_export.metadata.policy:
                raise VerificationRunStoreError(
                    "workspace exports use different effective policies"
                )
            previous_digest = role_digests.setdefault(
                entry.role,
                workspace_export.metadata.workspace_digest,
            )
            if previous_digest != workspace_export.metadata.workspace_digest:
                raise VerificationRunStoreError(
                    "fresh exports for one role have different workspace digests"
                )
            previous_index_digest = role_index_digests.setdefault(
                entry.role,
                workspace_export.metadata.source_index_digest,
            )
            if previous_index_digest != workspace_export.metadata.source_index_digest:
                raise VerificationRunStoreError(
                    "fresh exports for one role have different source-index digests"
                )
            if entry.execution_record is None or entry.test_record is None:
                continue
            execution_reference = entry.execution_record
            test_reference = entry.test_record
            execution = self._read_model(
                execution_reference,
                ExecutionResult,
                label="execution result record",
            )
            test = self._read_model(
                test_reference,
                TestResult,
                label="test result record",
            )
            self._validate_execution_record_metadata(
                execution_reference,
                verification_run_id=running.verification_run_id,
                execution=execution,
            )
            self._validate_test_record_metadata(
                test_reference,
                verification_run_id=running.verification_run_id,
                execution=execution,
                test=test,
            )
            self._validate_execution_pair(
                stored,
                entry=entry,
                workspace_export=workspace_export,
                execution=execution,
                test=test,
            )
            execution_ids.append(execution.execution_id)
            test_result_ids.append(test.test_result_id)
            evidence_times.extend(
                value
                for value in (
                    execution.created_at,
                    execution.ended_at,
                    test.created_at,
                    test.ended_at,
                )
                if value is not None
            )
        if len(execution_ids) != len(set(execution_ids)):
            raise VerificationRunStoreError("evidence reuses an execution ID")
        if len(test_result_ids) != len(set(test_result_ids)):
            raise VerificationRunStoreError("evidence reuses a test-result ID")
        if set(execution_ids).intersection(test_result_ids):
            raise VerificationRunStoreError(
                "execution and test-result ID namespaces must be disjoint"
            )
        return ValidatedAttemptGraph(
            attempt=attempt,
            acquisition_attempt=acquisition_attempt,
            acquisition_metadata=acquisition_metadata,
            materialization=materialization,
            exports=tuple(exports),
            execution_ids=tuple(execution_ids),
            test_result_ids=tuple(test_result_ids),
            latest_evidence_at=max(evidence_times),
        )

    def _validate_execution_pair(
        self,
        stored: _StoredRun,
        *,
        entry: OriginalTestAttemptEntry,
        workspace_export: _ValidatedWorkspaceExport,
        execution: ExecutionResult,
        test: TestResult,
    ) -> None:
        running = stored.creation.verification_run
        configuration = stored.creation.harness_configuration
        if not isinstance(execution.owner, VerificationRunOwner) or not isinstance(
            test.owner,
            VerificationRunOwner,
        ):
            raise VerificationRunStoreError("original-test evidence has a non-run owner")
        expected_purpose = (
            ExecutionPurpose.BASELINE_TEST
            if entry.role is WorkspaceRole.BASE
            else ExecutionPurpose.CANDIDATE_TEST
        )
        expected_sandbox = configuration.sandbox.model_copy(
            update={
                "capability_warnings": tuple(
                    dict.fromkeys(
                        (
                            *configuration.sandbox.capability_warnings,
                            *(
                                limitation.value
                                for limitation in LOCAL_DOCKER_CAPABILITY_LIMITATIONS
                            ),
                        )
                    )
                )
            }
        )
        workspace_removal_safe = execution.cleanup_reason in _WORKSPACE_REMOVAL_SAFE_CLEANUP_REASONS
        expected_workspace_dispositions = (
            _SAFE_EXECUTION_WORKSPACE_DISPOSITIONS
            if workspace_removal_safe
            else _UNSAFE_EXECUTION_WORKSPACE_DISPOSITIONS
        )
        if entry.execution_workspace_disposition not in expected_workspace_dispositions:
            raise VerificationRunStoreError(
                "execution workspace disposition does not match container cleanup evidence"
            )
        expected_cleanup_warning_count = 0 if workspace_removal_safe else 1
        if (
            execution.parsing_warnings.count(CONTAINER_CLEANUP_UNVERIFIED_WARNING)
            != expected_cleanup_warning_count
        ):
            raise VerificationRunStoreError(
                "execution recorder warning does not match container cleanup evidence"
            )
        if (
            execution.owner.verification_run_id != running.verification_run_id
            or test.owner.verification_run_id != running.verification_run_id
            or test.execution_id != execution.execution_id
            or entry.purpose is not expected_purpose
            or execution.purpose is not entry.purpose
            or test.task_id != running.task_id
            or test.task_manifest_hash != running.task_manifest_hash
            or execution.repository_state.task_id != running.task_id
            or execution.repository_state.task_manifest_hash != running.task_manifest_hash
            or execution.repository_state.base_commit != running.base_commit
            or execution.environment_image.digest != running.environment_image_digest
            or execution.sandbox != expected_sandbox
            or execution.sandbox.policy_version != running.sandbox_policy_version
            or execution.run_as_uid != configuration.run_as_uid
            or execution.run_as_gid != configuration.run_as_gid
            or execution.writable_tmpfs_bytes != configuration.writable_tmpfs_bytes
            or execution.writable_shm_bytes != configuration.writable_shm_bytes
            or test.workspace.base_commit != running.base_commit
            or test.workspace.workspace_digest != workspace_export.metadata.workspace_digest
            or execution.repository_state.workspace_digest
            != workspace_export.metadata.workspace_digest
            or execution.created_at != test.created_at
        ):
            raise VerificationRunStoreError("execution/test evidence does not bind to the run")
        if entry.role is WorkspaceRole.CANDIDATE:
            if not isinstance(test.workspace, CandidateWorkspace):
                raise VerificationRunStoreError(
                    "candidate attempt entry does not contain a candidate workspace"
                )
            if (
                test.workspace.candidate_id != running.candidate_id
                or test.workspace.patch_hash != running.patch_hash
                or execution.repository_state.patch_hash != running.patch_hash
            ):
                raise VerificationRunStoreError(
                    "candidate execution/test evidence does not bind to the run"
                )
        elif (
            not isinstance(test.workspace, BaseWorkspace)
            or execution.repository_state.patch_hash is not None
        ):
            raise VerificationRunStoreError(
                "base attempt entry contains candidate execution identity"
            )

        junit_configuration = configuration.junit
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
        try:
            expected_command = instrument_pytest_command(test.test_command).argv
        except PytestCommandError as error:
            raise VerificationRunStoreError(
                "test record contains a command the original-test runner cannot instrument"
            ) from error
        expected_environment_digest = derive_execution_environment_digest(ORIGINAL_TEST_ENVIRONMENT)
        expected_execution_input_hash = derive_execution_input_hash(
            purpose=execution.purpose,
            command=execution.command,
            logical_cwd=execution.logical_cwd,
            environment=ORIGINAL_TEST_ENVIRONMENT,
            repository_state=execution.repository_state,
            environment_image=execution.environment_image,
            sandbox=execution.sandbox,
            run_as_uid=configuration.run_as_uid,
            run_as_gid=configuration.run_as_gid,
            writable_tmpfs_bytes=configuration.writable_tmpfs_bytes,
            writable_shm_bytes=configuration.writable_shm_bytes,
            executor_name=execution.executor_name,
            executor_version=execution.executor_version,
        )
        expected_test_definition_hash = derive_test_definition_hash(
            command=test.test_command,
            logical_cwd=test.logical_cwd,
            workspace=test.workspace,
            suite_role=test.suite_role,
            framework=test.framework,
            parser_name=test.parser_name,
            parser_version=test.parser_version,
            parser_configuration_hash=test.parser_configuration_hash,
        )
        if (
            test.suite_role is not TestSuiteRole.ORIGINAL
            or test.framework is not TestFramework.PYTEST
            or test.parser_name != junit_configuration.parser_name
            or test.parser_version != junit_configuration.parser_version
            or test.parser_configuration != parser_configuration
            or test.parser_configuration_hash != canonical_model_digest(parser_configuration)
            or execution.command != expected_command
            or execution.owner != test.owner
            or execution.logical_cwd != test.logical_cwd
            or execution.stdout != test.raw_stdout
            or execution.stderr != test.raw_stderr
            or execution.terminal_state != test.execution_terminal_state
            or execution.timing_scope != test.timing_scope
            or execution.exit_code != test.exit_code
            or execution.started_at != test.started_at
            or execution.ended_at != test.ended_at
            or execution.execution_duration_ms != test.execution_duration_ms
            or execution.result_origin != test.result_origin
            or execution.result_origin is not ResultOrigin.OBSERVED
            or execution.parsing_warnings != test.parsing_warnings
            or test.restricted_hidden_result is not None
            or execution.environment_keys != ("PYTHONHASHSEED", "TZ")
            or execution.environment_digest != expected_environment_digest
            or execution.execution_input_hash != expected_execution_input_hash
            or test.test_definition_hash != expected_test_definition_hash
            or execution.executor_name != "local-docker"
            or execution.executor_version != "1"
        ):
            raise VerificationRunStoreError(
                "execution and test records do not describe the same original-test observation"
            )

        self._validate_execution_blob(
            execution.stdout,
            verification_run_id=running.verification_run_id,
            execution_id=execution.execution_id,
            filename="stdout.bin",
            media_type="application/octet-stream",
            max_bytes=configuration.sandbox.limits.stdout_max_bytes,
            label="execution stdout",
        )
        self._validate_execution_blob(
            execution.stderr,
            verification_run_id=running.verification_run_id,
            execution_id=execution.execution_id,
            filename="stderr.bin",
            media_type="application/octet-stream",
            max_bytes=configuration.sandbox.limits.stderr_max_bytes,
            label="execution stderr",
        )
        expected_artifacts: tuple[ArtifactReference, ...] = ()
        if test.junit_xml is not None:
            self._validate_execution_blob(
                test.junit_xml,
                verification_run_id=running.verification_run_id,
                execution_id=execution.execution_id,
                filename="pytest-junit.xml",
                media_type="application/xml",
                max_bytes=junit_configuration.max_bytes,
                label="pytest JUnit XML",
            )
            expected_artifacts = (test.junit_xml,)
        if execution.produced_artifacts != expected_artifacts:
            raise VerificationRunStoreError(
                "execution produced-artifact references do not match the test record"
            )

    def _validate_acquisition_and_materialization(
        self,
        stored: _StoredRun,
        *,
        acquisition_attempt: RepositoryAcquisitionAttempt,
        acquisition_metadata: RepositoryAcquisitionMetadata,
        materialization: WorkspaceMaterializationRecord,
        canonical_diff: ArtifactReference,
    ) -> None:
        running = stored.creation.verification_run
        configuration = stored.creation.harness_configuration
        run_key = _identity_key(running.verification_run_id)
        self._validate_reference_metadata(
            canonical_diff,
            producer="patchproof.original-tests@1",
            logical_name=f"verification-runs/{run_key}/candidate/canonical.diff",
            label="canonical candidate diff",
        )
        if canonical_diff.media_type != "text/x-diff":
            raise VerificationRunStoreError("canonical candidate diff has an unexpected media type")
        if canonical_diff != materialization.canonical_diff:
            raise VerificationRunStoreError(
                "attempt canonical diff differs from materialization evidence"
            )
        submitted_patch = _revalidate_reference(
            materialization.submitted_patch,
            label="submitted candidate patch",
        )
        # The start graph retains the task-manifest digest, not the canonical task
        # or RepositorySpec record.  Its repository-spec hash can therefore be
        # required and preserved here, but cannot yet be recomputed independently.
        if (
            acquisition_attempt.terminal_state != "succeeded"
            or acquisition_attempt.terminal_stage != "complete"
            or acquisition_attempt.repository_spec_hash is None
            or acquisition_attempt.success_metadata_hash
            != canonical_model_digest(acquisition_metadata)
            or acquisition_attempt.policy_hash != canonical_model_digest(acquisition_attempt.policy)
            or acquisition_attempt.policy.policy_version
            != acquisition_metadata.acquisition_policy_version
            or acquisition_attempt.git_version != acquisition_metadata.git_version
            or acquisition_metadata.requested_commit != running.base_commit
            or acquisition_metadata.resolved_commit != running.base_commit
            or materialization.task_id != running.task_id
            or materialization.task_manifest_hash != running.task_manifest_hash
            or materialization.candidate_id != running.candidate_id
            or materialization.base_commit != running.base_commit
            or materialization.patch_hash != running.patch_hash
            or materialization.repository_url != acquisition_metadata.resolved_url
            or submitted_patch.digest != running.patch_hash
            or submitted_patch.byte_count != materialization.patch_byte_count
        ):
            raise VerificationRunStoreError(
                "acquisition or materialization evidence does not bind to the run"
            )
        host = _canonical_hostname(acquisition_metadata.resolved_url)
        if (
            host is None
            or host not in acquisition_attempt.policy.trusted_hosts
            or acquisition_metadata.object_count > acquisition_attempt.policy.max_object_count
            or acquisition_metadata.repository_size_bytes
            > acquisition_attempt.policy.max_repository_bytes
            or acquisition_metadata.object_database_size_bytes
            > acquisition_attempt.policy.max_repository_bytes
        ):
            raise VerificationRunStoreError(
                "acquisition metadata exceeds or disagrees with its recorded policy"
            )
        if not (
            acquisition_attempt.started_at
            <= acquisition_metadata.acquired_at
            <= acquisition_attempt.ended_at
            <= materialization.created_at
        ):
            raise VerificationRunStoreError(
                "acquisition and materialization timestamps are out of order"
            )
        self._read_bounded_artifact(
            submitted_patch,
            max_bytes=configuration.max_patch_bytes,
            label="submitted candidate patch",
        )
        self._read_bounded_artifact(
            canonical_diff,
            max_bytes=_MAX_JSON_RECORD_BYTES,
            label="canonical candidate diff",
        )

    def _load_workspace_export(
        self,
        stored: _StoredRun,
        *,
        materialization: WorkspaceMaterializationRecord,
        entry: OriginalTestAttemptEntry,
    ) -> _ValidatedWorkspaceExport:
        running = stored.creation.verification_run
        run_key = _identity_key(running.verification_run_id)
        prefix = (
            f"verification-runs/{run_key}/workspace-exports/{entry.sequence:04d}-{entry.role.value}"
        )
        self._validate_reference_metadata(
            entry.workspace_export_metadata_record,
            producer="patchproof.original-tests@1",
            logical_name=f"{prefix}/export-metadata.json",
            label="workspace-export metadata",
        )
        self._validate_reference_metadata(
            entry.workspace_content_manifest,
            producer="patchproof.original-tests@1",
            logical_name=f"{prefix}/content-manifest.json",
            label="workspace content manifest",
        )
        metadata = self._read_model(
            entry.workspace_export_metadata_record,
            ExecutionWorkspaceExportMetadata,
            label="workspace-export metadata",
        )
        expected_candidate_id = (
            running.candidate_id if entry.role is WorkspaceRole.CANDIDATE else None
        )
        expected_patch_hash = running.patch_hash if entry.role is WorkspaceRole.CANDIDATE else None
        expected_tree = (
            materialization.candidate_tree_id
            if entry.role is WorkspaceRole.CANDIDATE
            else materialization.base_tree_id
        )
        if (
            entry.workspace_content_manifest.digest != metadata.workspace_digest
            or entry.workspace_content_manifest.byte_count != metadata.content_manifest_byte_count
            or metadata.source_role is not entry.role
            or metadata.task_id != running.task_id
            or metadata.task_manifest_hash != running.task_manifest_hash
            or metadata.candidate_id != expected_candidate_id
            or metadata.base_commit != running.base_commit
            or metadata.patch_hash != expected_patch_hash
            or metadata.source_tree_id != expected_tree
        ):
            raise VerificationRunStoreError(
                "workspace export does not bind to its attempt position and run"
            )
        if metadata.content_manifest_byte_count > metadata.policy.max_manifest_bytes:
            raise VerificationRunStoreError(
                "workspace content manifest exceeds its recorded manifest-byte policy"
            )
        content_manifest = self._read_model(
            entry.workspace_content_manifest,
            WorkspaceContentManifest,
            label="workspace content manifest",
            max_bytes=min(
                metadata.policy.max_manifest_bytes,
                MAX_WORKSPACE_CONTENT_MANIFEST_BYTES,
            ),
        )

        directories = {
            "/".join(parts[:depth])
            for item in content_manifest.entries
            for parts in (item.path.split("/"),)
            for depth in range(1, len(parts))
        }
        aggregates = (
            (metadata.file_count, len(content_manifest.entries)),
            (metadata.directory_count, len(directories)),
            (
                metadata.executable_file_count,
                sum(item.git_mode == "100755" for item in content_manifest.entries),
            ),
            (
                metadata.symlink_count,
                sum(item.kind is WorkspaceEntryKind.SYMLINK for item in content_manifest.entries),
            ),
            (
                metadata.total_content_bytes,
                sum(item.byte_count for item in content_manifest.entries),
            ),
            (
                metadata.maximum_depth,
                max(
                    (item.path.count("/") + 1 for item in content_manifest.entries),
                    default=0,
                ),
            ),
        )
        if any(observed != expected for observed, expected in aggregates):
            raise VerificationRunStoreError(
                "workspace export aggregates do not match its content manifest"
            )
        policy = metadata.policy
        if (
            metadata.file_count > policy.max_files
            or metadata.file_count + metadata.directory_count > policy.max_entries
            or metadata.total_content_bytes > policy.max_total_content_bytes
            or metadata.maximum_depth > policy.max_depth
        ):
            raise VerificationRunStoreError("workspace export exceeds its recorded policy")
        for item in content_manifest.entries:
            item_limit = (
                policy.max_symlink_target_bytes
                if item.kind is WorkspaceEntryKind.SYMLINK
                else policy.max_file_bytes
            )
            encoded_path = item.path.encode("utf-8")
            if (
                item.byte_count > item_limit
                or len(encoded_path) > policy.max_path_bytes
                or any(
                    len(component.encode("utf-8")) > policy.max_component_bytes
                    for component in item.path.split("/")
                )
            ):
                raise VerificationRunStoreError(
                    "workspace content manifest entry exceeds its recorded policy"
                )
        return _ValidatedWorkspaceExport(
            metadata=metadata,
            content_manifest=content_manifest,
        )

    def _validate_execution_record_metadata(
        self,
        reference: ArtifactReference,
        *,
        verification_run_id: str,
        execution: ExecutionResult,
    ) -> None:
        run_key = _identity_key(verification_run_id)
        execution_key = _identity_key(execution.execution_id)
        self._validate_reference_metadata(
            reference,
            producer="patchproof.execution-recorder@1",
            logical_name=(
                f"verification-runs/{run_key}/executions/{execution_key}/execution-result.json"
            ),
            label="execution result record",
        )

    def _validate_test_record_metadata(
        self,
        reference: ArtifactReference,
        *,
        verification_run_id: str,
        execution: ExecutionResult,
        test: TestResult,
    ) -> None:
        run_key = _identity_key(verification_run_id)
        execution_key = _identity_key(execution.execution_id)
        self._validate_reference_metadata(
            reference,
            producer="patchproof.execution-recorder@1",
            logical_name=(
                f"verification-runs/{run_key}/executions/{execution_key}/test-result.json"
            ),
            label="test result record",
        )
        if test.execution_id != execution.execution_id:
            raise VerificationRunStoreError(
                "test record metadata is indexed under a different execution"
            )

    @staticmethod
    def _validate_reference_metadata(
        reference: ArtifactReference,
        *,
        producer: str,
        logical_name: str,
        label: str,
    ) -> None:
        canonical = _revalidate_reference(reference, label=label)
        if canonical.producer != producer or canonical.logical_name != logical_name:
            raise VerificationRunStoreError(f"{label} has unexpected producer metadata")

    def _validate_execution_blob(
        self,
        reference: ArtifactReference,
        *,
        verification_run_id: str,
        execution_id: str,
        filename: str,
        media_type: str,
        max_bytes: int,
        label: str,
    ) -> None:
        run_key = _identity_key(verification_run_id)
        execution_key = _identity_key(execution_id)
        self._validate_reference_metadata(
            reference,
            producer="patchproof.execution-recorder@1",
            logical_name=(f"verification-runs/{run_key}/executions/{execution_key}/{filename}"),
            label=label,
        )
        if reference.media_type != media_type:
            raise VerificationRunStoreError(f"{label} has an unexpected media type")
        self._read_bounded_artifact(
            reference,
            max_bytes=max_bytes,
            label=label,
        )

    def _read_bounded_artifact(
        self,
        reference: ArtifactReference,
        *,
        max_bytes: int,
        label: str,
    ) -> bytes:
        reference = _revalidate_reference(reference, label=label)
        if reference.byte_count > max_bytes:
            raise VerificationRunStoreError(f"{label} exceeds its {max_bytes}-byte integrity limit")
        try:
            return self._artifacts.read(
                reference,
                max_bytes=reference.byte_count,
            )
        except Exception as error:
            raise VerificationRunStoreError(f"{label} failed integrity validation") from error

    @staticmethod
    def _validate_evidence_binding(
        running: VerificationRun,
        record: OriginalTestBatchRecord | OriginalTestAttemptRecord,
    ) -> None:
        if (
            record.verification_run_id != running.verification_run_id
            or record.task_id != running.task_id
            or record.task_manifest_hash != running.task_manifest_hash
            or record.candidate_id != running.candidate_id
            or record.base_commit != running.base_commit
            or record.patch_hash != running.patch_hash
        ):
            raise VerificationRunStoreError("original-test index does not bind to the run")
        if isinstance(record, OriginalTestBatchRecord) and (
            record.environment_image_digest != running.environment_image_digest
            or record.sandbox_policy_version != running.sandbox_policy_version
        ):
            raise VerificationRunStoreError(
                "original-test batch environment does not bind to the run"
            )


def _revalidate_reference(
    reference: ArtifactReference,
    *,
    label: str,
) -> ArtifactReference:
    try:
        canonical = ArtifactReference.model_validate(
            reference.model_dump(mode="python", warnings=False)
        )
    except (AttributeError, ValidationError) as error:
        raise VerificationRunStoreError(f"{label} has an invalid artefact reference") from error
    if canonical != reference:
        raise VerificationRunStoreError(f"{label} artefact reference is not canonical")
    return canonical


def _identity_key(value: str) -> str:
    try:
        encoded = value.encode("utf-8")
    except (AttributeError, UnicodeEncodeError) as error:
        raise VerificationRunStoreError("evidence identity is not valid UTF-8 text") from error
    return hashlib.sha256(encoded).hexdigest()


def _canonical_hostname(repository_url: str) -> str | None:
    host = urlsplit(repository_url).hostname
    if host is None or host.endswith("."):
        return None
    try:
        return host.encode("idna").decode("ascii").casefold()
    except UnicodeError:
        return None


__all__ = [
    "ValidatedAttemptGraph",
    "ValidatedRepositoryAcquisitionFailure",
    "VerificationEvidenceGraphMixin",
]
