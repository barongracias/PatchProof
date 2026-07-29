"""Tests for exact pytest JUnit instrumentation."""

import pytest

from patchproof.verification.pytest_command import (
    JUNIT_CONTAINER_PATH,
    PytestCommandError,
    instrument_pytest_command,
)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            ("pytest", "-q"),
            ("pytest", "-q", f"--junitxml={JUNIT_CONTAINER_PATH}"),
        ),
        (
            ("/usr/local/bin/python3.12", "-m", "pytest", "tests/unit"),
            (
                "/usr/local/bin/python3.12",
                "-m",
                "pytest",
                "tests/unit",
                f"--junitxml={JUNIT_CONTAINER_PATH}",
            ),
        ),
        (
            ("python", "-m", "pytest", "-q", "--", "--literal-selector"),
            (
                "python",
                "-m",
                "pytest",
                "-q",
                f"--junitxml={JUNIT_CONTAINER_PATH}",
                "--",
                "--literal-selector",
            ),
        ),
    ],
)
def test_instruments_only_the_pytest_option_segment(
    command: tuple[str, ...], expected: tuple[str, ...]
) -> None:
    instrumented = instrument_pytest_command(command)

    assert instrumented.argv == expected
    assert instrumented.junit_logical_path == ".patchproof-results/pytest-junit.xml"


@pytest.mark.parametrize(
    "command",
    [
        ("bash", "-c", "pytest -q"),
        ("uv", "run", "pytest"),
        ("python", "script.py"),
        ("python", "-m", "unittest"),
        ("pytest", "--junitxml=chosen.xml"),
        ("pytest", "--junit-xml", "chosen.xml"),
        ("pytest", "bad\0argument"),
        ("./pytest", "-q"),
        ("tools/pytest", "-q"),
        ("/workspace/pytest", "-q"),
        ("/tmp/python3.12", "-m", "pytest"),
        ("/usr/local/bin/../workspace/python", "-m", "pytest"),
    ],
)
def test_rejects_wrappers_shells_conflicts_and_invalid_arguments(
    command: tuple[str, ...],
) -> None:
    with pytest.raises(PytestCommandError):
        instrument_pytest_command(command)
