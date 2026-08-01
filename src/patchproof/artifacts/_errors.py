"""Typed failures for local artefact persistence and writer coordination."""


class ArtefactStoreError(RuntimeError):
    """Raised when local artefact storage or integrity validation fails."""


class ArtefactStoreCoordinationError(ArtefactStoreError):
    """The artefact root cannot safely establish or retain writer authority."""


class ArtefactStoreBusyError(ArtefactStoreCoordinationError):
    """Another cooperating process currently owns the artefact-root writer lease."""


class ArtefactStoreWriterLockError(ArtefactStoreCoordinationError):
    """The writer-lock path or platform cannot provide trustworthy coordination."""


class ArtefactStoreReadOnlyError(ArtefactStoreCoordinationError):
    """A mutating operation was attempted through a read-only store handle."""


__all__ = [
    "ArtefactStoreBusyError",
    "ArtefactStoreCoordinationError",
    "ArtefactStoreError",
    "ArtefactStoreReadOnlyError",
    "ArtefactStoreWriterLockError",
]
