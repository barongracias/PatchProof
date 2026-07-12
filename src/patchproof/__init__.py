"""PatchProof: independent verification for coding-agent patches."""

from importlib.metadata import PackageNotFoundError, version

__all__ = ["__version__"]

try:
    __version__ = version("patchproof")
except PackageNotFoundError:  # Source tree imported without installing the package.
    __version__ = "0+unknown"
