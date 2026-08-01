"""Task manifests, repository specifications, and patch identities."""

from patchproof.tasks.candidates import (
    MAX_PATCH_BYTES,
    CandidateIngestionError,
    IngestedPatchCandidate,
    ingest_patch_candidate,
)
from patchproof.tasks.loader import (
    LoadedTaskManifest,
    ManifestLoadError,
    load_task_manifest,
    parse_task_manifest,
)
from patchproof.tasks.models import (
    CURRENT_SCHEMA_VERSION,
    IssueComment,
    IssueSpec,
    PatchCandidate,
    RepositorySpec,
    SourceProvenance,
    TaskManifest,
    TestCommand,
)

__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "MAX_PATCH_BYTES",
    "CandidateIngestionError",
    "IngestedPatchCandidate",
    "IssueComment",
    "IssueSpec",
    "LoadedTaskManifest",
    "ManifestLoadError",
    "PatchCandidate",
    "RepositorySpec",
    "SourceProvenance",
    "TaskManifest",
    "TestCommand",
    "ingest_patch_candidate",
    "load_task_manifest",
    "parse_task_manifest",
]
