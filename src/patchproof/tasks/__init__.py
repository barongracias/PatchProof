"""Task manifests, repository specifications, and patch identities."""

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
    "IssueComment",
    "IssueSpec",
    "LoadedTaskManifest",
    "ManifestLoadError",
    "PatchCandidate",
    "RepositorySpec",
    "SourceProvenance",
    "TaskManifest",
    "TestCommand",
    "load_task_manifest",
    "parse_task_manifest",
]
