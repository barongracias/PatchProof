"""Unit tests for immutable task-input validation."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Protocol

import pytest
from pydantic import ValidationError

from patchproof.artifacts import ArtifactReference
from patchproof.tasks import (
    IssueSpec,
    PatchCandidate,
    RepositorySpec,
    SourceProvenance,
    TaskManifest,
    TestCommand,
)

SHA1_COMMIT = "a" * 40
SHA256_COMMIT = "b" * 64
DIGEST = f"sha256:{'c' * 64}"
OTHER_DIGEST = f"sha256:{'d' * 64}"
NOW = datetime(2026, 7, 20, 12, tzinfo=UTC)


class ModelFactory(Protocol):
    """Construct a model while allowing one validation override."""

    def __call__(self, **changes: object) -> object: ...


def repository_spec(**changes: object) -> RepositorySpec:
    values: dict[str, object] = {
        "schema_version": "1",
        "repository_url": "https://github.com/example/project.git",
        "base_commit": SHA1_COMMIT,
        "vcs_type": "git",
        "checkout_subdirectory": ".",
        "python_version": "3.12.4",
        "environment_image": f"ghcr.io/patchproof/python:3.12@{DIGEST}",
    }
    values.update(changes)
    return RepositorySpec.model_validate(values)


def source_provenance(**changes: object) -> SourceProvenance:
    values: dict[str, object] = {
        "source_name": "fixture-dataset",
        "source_record_id": "record-1",
        "imported_at": NOW,
        "importer_version": "fixture-importer@1",
    }
    values.update(changes)
    return SourceProvenance.model_validate(values)


def task_manifest(**changes: object) -> TaskManifest:
    values: dict[str, object] = {
        "schema_version": "1",
        "task_id": "fixture/project-1",
        "title": "Correct the boundary behaviour",
        "issue": IssueSpec(
            description="Return an empty result at the lower boundary.",
            source_type="github_issue",
            source_id="example/project#1",
        ),
        "repository": repository_spec(),
        "original_test_commands": (TestCommand(argv=("pytest", "-q"), working_directory="."),),
        "source_provenance": source_provenance(),
    }
    values.update(changes)
    return TaskManifest.model_validate(values)


def patch_candidate(**changes: object) -> PatchCandidate:
    values: dict[str, object] = {
        "schema_version": "1",
        "candidate_id": "candidate-1",
        "task_id": "fixture/project-1",
        "task_manifest_hash": OTHER_DIGEST,
        "base_commit": SHA1_COMMIT,
        "patch_artefact": ArtifactReference(
            digest=DIGEST,
            byte_count=128,
            media_type="text/x-diff",
            producer="agent-run-1",
            logical_name="blobs/candidate-1.diff",
        ),
        "patch_format": "unified_diff",
        "patch_hash": DIGEST,
        "producer_type": "agent",
        "recorded_at": NOW,
        "source_provenance": source_provenance(),
        "agent_run_id": "agent-run-1",
    }
    values.update(changes)
    return PatchCandidate.model_validate(values)


def test_valid_models_preserve_immutable_values() -> None:
    manifest = task_manifest(
        repository=repository_spec(base_commit=SHA256_COMMIT),
        tags=("boundary", "regression"),
    )
    candidate = patch_candidate(base_commit=SHA256_COMMIT)

    assert manifest.repository.base_commit == SHA256_COMMIT
    assert manifest.original_test_commands[0].argv == ("pytest", "-q")
    assert candidate.patch_hash == candidate.patch_artefact.digest

    with pytest.raises(ValidationError, match="frozen"):
        manifest.title = "Changed"


@pytest.mark.parametrize("model_factory", [repository_spec, task_manifest, patch_candidate])
def test_schema_version_is_enforced(model_factory: ModelFactory) -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        model_factory(schema_version="2")


def test_unknown_fields_are_rejected_at_nested_boundaries() -> None:
    with pytest.raises(ValidationError, match="unexpected"):
        RepositorySpec.model_validate(
            {
                **repository_spec().model_dump(),
                "unexpected": "ignored input",
            }
        )

    with pytest.raises(ValidationError, match="unexpected"):
        IssueSpec.model_validate(
            {
                "description": "An issue",
                "source_type": "github_issue",
                "source_id": "example/project#1",
                "unexpected": True,
            }
        )


@pytest.mark.parametrize(
    "repository_url",
    [
        "http://github.com/example/project.git",
        "ssh://git@github.com/example/project.git",
        "git@github.com:example/project.git",
        "https://user:secret@github.com/example/project.git",
        "https://github.com/example/project name.git",
        "https://github.com/example/project\u00a0name.git",
        "https://github.com/example/project.git\x00suffix",
        "https://github.com/example/project.git\x01suffix",
        "https://github.com/example/project.git?token=secret",
        "https://github.com/example/project.git#main",
        "https://github.com/",
        "https://localhost/example/project.git",
        "https://127.0.0.1/example/project.git",
        "https://[::1]/example/project.git",
    ],
)
def test_repository_url_must_be_https_and_credential_free(repository_url: str) -> None:
    with pytest.raises(ValidationError, match="repository_url"):
        repository_spec(repository_url=repository_url)


@pytest.mark.parametrize(
    "base_commit",
    ["a" * 39, "a" * 41, "A" * 40, "g" * 40, "main", "a" * 63, "a" * 65],
)
def test_base_commit_must_be_a_full_lowercase_object_id(base_commit: str) -> None:
    with pytest.raises(ValidationError, match="base_commit"):
        repository_spec(base_commit=base_commit)


@pytest.mark.parametrize(
    "environment_image",
    [
        "python:3.12",
        "python:3.12@sha256:abc",
        f"python:3.12@sha512:{'a' * 64}",
        f"python:3.12@sha256:{'A' * 64}",
        f"docker://python:3.12@{DIGEST}",
        f"python:3.12@extra@{DIGEST}",
        f"--runtime-option@{DIGEST}",
        f"Registry.example/project@{DIGEST}",
        f"registry.example:99999/project@{DIGEST}",
    ],
)
def test_environment_image_requires_one_sha256_digest(environment_image: str) -> None:
    with pytest.raises(ValidationError, match="environment_image"):
        repository_spec(environment_image=environment_image)


@pytest.mark.parametrize(
    "working_directory",
    ["", "/tmp/repository", "../outside", "tests/../src", "tests//unit", "tests\\unit", "C:/src"],
)
def test_command_working_directory_is_a_safe_logical_path(working_directory: str) -> None:
    with pytest.raises(ValidationError, match="working_directory"):
        TestCommand(argv=("pytest",), working_directory=working_directory)


def test_test_command_requires_an_argument_vector() -> None:
    with pytest.raises(ValidationError, match="tuple"):
        TestCommand.model_validate({"argv": "pytest -q", "working_directory": "."})

    with pytest.raises(ValidationError, match="at least one argument"):
        TestCommand(argv=(), working_directory=".")

    with pytest.raises(ValidationError, match="NUL"):
        TestCommand(argv=("pytest", "bad\x00argument"), working_directory=".")

    with pytest.raises(ValidationError, match="control characters"):
        TestCommand(argv=("pytest", "bad\nargument"), working_directory=".")


@pytest.mark.parametrize(
    "argument",
    [
        "--token=do-not-persist",
        "--api-key",
        "PASSWORD=do-not-persist",
        "Authorization: Bearer do-not-persist",
        "https://user:password@example.invalid/path",
        "--index-url=https://user:password@example.invalid/simple",
        "REPO_URL=https://user:password@example.invalid/project.git",
        "https://example.invalid/download?access_token=do-not-persist",
        "--header=Authorization: Bearer do-not-persist",
        "-HAuthorization: Bearer do-not-persist",
        "--header=X-Api-Key: do-not-persist",
        "--config=API_TOKEN=do-not-persist",
        "--config=--token=do-not-persist",
    ],
)
def test_test_commands_reject_recognizable_inline_secrets(argument: str) -> None:
    with pytest.raises(ValidationError, match="must not embed credentials"):
        TestCommand(argv=("pytest", argument), working_directory=".")


@pytest.mark.parametrize(
    "argument",
    [
        "--index-url=https://pypi.org/simple",
        "--header=Accept: application/json",
        "--config=TIMEOUT=10",
        "https://example.invalid/users/@me",
        "tests/test_authorization.py",
    ],
)
def test_test_commands_allow_non_secret_option_values(argument: str) -> None:
    command = TestCommand(argv=("pytest", argument), working_directory=".")

    assert command.argv == ("pytest", argument)


def test_manifest_requires_at_least_one_original_test_command() -> None:
    with pytest.raises(ValidationError, match="at least one test command"):
        task_manifest(original_test_commands=())


@pytest.mark.parametrize(
    "task_id",
    ["../escape", "dataset//task", "/absolute", "dataset/task\nspoof", " dataset/task"],
)
def test_task_id_is_safe_for_display_and_future_logical_names(task_id: str) -> None:
    with pytest.raises(ValidationError, match="task_id"):
        task_manifest(task_id=task_id)


@pytest.mark.parametrize(
    "timestamp",
    [
        datetime(2026, 7, 20, 12),
        datetime(2026, 7, 20, 13, tzinfo=timezone(timedelta(hours=1))),
    ],
)
def test_timestamps_must_be_utc_aware(timestamp: datetime) -> None:
    with pytest.raises(ValidationError, match="imported_at"):
        source_provenance(imported_at=timestamp)

    with pytest.raises(ValidationError, match="recorded_at"):
        patch_candidate(recorded_at=timestamp)


@pytest.mark.parametrize(
    "digest",
    ["c" * 64, "sha256:abc", f"sha256:{'C' * 64}", f"sha512:{'c' * 64}"],
)
def test_content_digests_use_canonical_sha256_form(digest: str) -> None:
    with pytest.raises(ValidationError, match="task_manifest_hash"):
        patch_candidate(task_manifest_hash=digest)


def test_patch_hash_must_identify_the_referenced_exact_bytes() -> None:
    with pytest.raises(ValidationError, match="patch_hash must equal"):
        patch_candidate(patch_hash=OTHER_DIGEST)


def test_strict_models_do_not_coerce_scalar_types() -> None:
    with pytest.raises(ValidationError, match="byte_count"):
        ArtifactReference.model_validate(
            {
                "digest": DIGEST,
                "byte_count": "128",
                "media_type": "text/x-diff",
                "producer": "agent-run-1",
                "logical_name": "blobs/candidate.diff",
            }
        )

    with pytest.raises(ValidationError, match="revision"):
        task_manifest(revision="1")
