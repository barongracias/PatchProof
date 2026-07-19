"""Content-addressed artefact persistence."""

from patchproof.artifacts.models import ArtifactReference
from patchproof.artifacts.store import ArtefactStoreError, LocalArtifactStore

__all__ = ["ArtefactStoreError", "ArtifactReference", "LocalArtifactStore"]
