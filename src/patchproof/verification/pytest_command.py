"""Exact pytest command recognition and deterministic JUnit instrumentation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

JUNIT_LOGICAL_PATH = ".patchproof-results/pytest-junit.xml"
JUNIT_CONTAINER_PATH = f"/workspace/{JUNIT_LOGICAL_PATH}"
_TRUSTED_IMAGE_TOOL_DIRECTORIES = frozenset({"/bin", "/opt/venv/bin", "/usr/bin", "/usr/local/bin"})


class PytestCommandError(ValueError):
    """Raised when a manifest command cannot be instrumented without ambiguity."""


@dataclass(frozen=True, slots=True)
class InstrumentedPytestCommand:
    """An exact argv plus the fixed logical JUnit output selected by PatchProof."""

    argv: tuple[str, ...]
    junit_logical_path: str = JUNIT_LOGICAL_PATH
    junit_container_path: str = JUNIT_CONTAINER_PATH


def instrument_pytest_command(argv: tuple[str, ...]) -> InstrumentedPytestCommand:
    """Add one fixed JUnit destination to a directly invoked pytest command.

    Shells, wrappers, and pre-existing JUnit destinations are rejected.  Supporting
    them requires a separately typed adapter; guessing where an arbitrary command
    wrote results would weaken provenance.
    """

    if not argv or not argv[0] or any(not isinstance(item, str) or "\0" in item for item in argv):
        raise PytestCommandError("pytest command must be a non-empty NUL-free argument vector")
    if _executable_name(argv[0]) == "pytest":
        option_start = 1
    elif (
        _executable_name(argv[0]) in {"python", "python3", "python3.12"}
        and len(argv) >= 3
        and argv[1:3] == ("-m", "pytest")
    ):
        option_start = 3
    else:
        raise PytestCommandError(
            "Phase 1 can instrument only direct pytest or python -m pytest commands"
        )

    arguments = argv[option_start:]
    if any(_is_junit_option(argument) for argument in arguments):
        raise PytestCommandError("manifest pytest command must not select its own JUnit path")
    try:
        separator_index = argv.index("--", option_start)
    except ValueError:
        separator_index = len(argv)
    instrumented = (
        *argv[:separator_index],
        f"--junitxml={JUNIT_CONTAINER_PATH}",
        *argv[separator_index:],
    )
    return InstrumentedPytestCommand(argv=instrumented)


def _executable_name(value: str) -> str:
    if "\\" in value or value.endswith("/"):
        return ""
    path = PurePosixPath(value)
    if "/" not in value and len(path.parts) == 1:
        return path.name
    if (
        not path.is_absolute()
        or path.as_posix() != value
        or path.parent.as_posix() not in _TRUSTED_IMAGE_TOOL_DIRECTORIES
    ):
        return ""
    return path.name


def _is_junit_option(argument: str) -> bool:
    return argument in {"--junitxml", "--junit-xml"} or argument.startswith(
        ("--junitxml=", "--junit-xml=")
    )


__all__ = [
    "JUNIT_CONTAINER_PATH",
    "JUNIT_LOGICAL_PATH",
    "InstrumentedPytestCommand",
    "PytestCommandError",
    "instrument_pytest_command",
]
