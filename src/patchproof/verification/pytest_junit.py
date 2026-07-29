"""Bounded, deterministic parsing for pytest JUnit XML evidence.

The parser deliberately accepts the small XML shape emitted by pytest rather
than treating arbitrary XML or terminal prose as test evidence.  It does not
resolve DTDs or entities, does not infer outcomes from stdout, and validates the
suite attributes against the represented ``testcase`` elements.
"""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass

from patchproof.sandbox.models import TestCounts


class PytestJUnitError(ValueError):
    """Raised when bounded bytes are not a complete, self-consistent pytest report."""


@dataclass(frozen=True, slots=True)
class PytestJUnitLimits:
    """Structural limits applied before JUnit data can become semantic evidence."""

    max_bytes: int = 8 * 1024 * 1024
    max_elements: int = 200_000
    max_testcases: int = 100_000
    max_suites: int = 10_000
    max_depth: int = 32

    def __post_init__(self) -> None:
        for label, value in (
            ("byte limit", self.max_bytes),
            ("element limit", self.max_elements),
            ("testcase limit", self.max_testcases),
            ("suite limit", self.max_suites),
            ("depth limit", self.max_depth),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"JUnit {label} must be a positive integer")


@dataclass(frozen=True, slots=True)
class PytestJUnitSummary:
    """Validated aggregate counts from one complete JUnit document."""

    counts: TestCounts
    suite_count: int
    testcase_count: int
    warnings: tuple[str, ...] = (
        "pytest JUnit XML does not encode deselected items; deselected is recorded as zero",
    )


DEFAULT_PYTEST_JUNIT_LIMITS = PytestJUnitLimits()
_MAX_COUNT_DIGITS = 20
_PREFLIGHT_CHUNK_CHARACTERS = 64 * 1024
_SUPPORTED_TAGS = frozenset(
    {
        "error",
        "failure",
        "properties",
        "property",
        "skipped",
        "system-err",
        "system-out",
        "testcase",
        "testsuite",
        "testsuites",
    }
)
_FORBIDDEN_DECLARATIONS = ("<!DOCTYPE", "<!ENTITY")


def parse_pytest_junit(
    data: bytes,
    *,
    limits: PytestJUnitLimits = DEFAULT_PYTEST_JUNIT_LIMITS,
) -> PytestJUnitSummary:
    """Parse one bounded pytest JUnit document without using terminal output.

    ``collected`` is the number of test cases represented by the JUnit report.
    Pytest does not encode deselected collection items in this format, so the
    returned ``deselected`` value is explicitly zero and accompanied by a warning.
    """

    if not isinstance(data, bytes):
        raise TypeError("JUnit input must be exact bytes")
    if len(data) > limits.max_bytes:
        raise PytestJUnitError(f"JUnit XML exceeds the {limits.max_bytes}-byte parser limit")
    if not data:
        raise PytestJUnitError("JUnit XML is empty")

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PytestJUnitError("JUnit XML is not valid UTF-8") from error
    if any(declaration in text for declaration in _FORBIDDEN_DECLARATIONS):
        raise PytestJUnitError("JUnit XML must not contain DTD or entity declarations")

    _preflight_structure(text, limits)

    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        raise PytestJUnitError("JUnit XML is not well formed") from error

    suites: tuple[ElementTree.Element, ...]
    if root.tag == "testsuite":
        suites = (root,)
    elif root.tag == "testsuites":
        unexpected = [child.tag for child in root if child.tag != "testsuite"]
        if unexpected:
            raise PytestJUnitError("testsuites contains an unsupported child element")
        suites = tuple(root)
    else:
        raise PytestJUnitError("JUnit root must be testsuites or testsuite")
    if not suites:
        raise PytestJUnitError("JUnit XML contains no testsuite")
    if len(suites) > limits.max_suites:
        raise PytestJUnitError("JUnit XML exceeds the suite limit")

    total_tests = 0
    total_passed = 0
    total_failed = 0
    total_errored = 0
    total_skipped = 0
    testcase_count = 0
    for suite in suites:
        _validate_suite_children(suite)
        suite_counts = _parse_suite(suite, limits=limits, current_testcases=testcase_count)
        testcase_count += suite_counts.collected
        total_tests += suite_counts.collected
        total_passed += suite_counts.passed
        total_failed += suite_counts.failed
        total_errored += suite_counts.errored
        total_skipped += suite_counts.skipped

    counts = TestCounts(
        collected=total_tests,
        passed=total_passed,
        failed=total_failed,
        errored=total_errored,
        skipped=total_skipped,
        deselected=0,
    )
    if root.tag == "testsuites":
        _validate_optional_aggregate(root, counts)
    return PytestJUnitSummary(
        counts=counts,
        suite_count=len(suites),
        testcase_count=testcase_count,
    )


def _preflight_structure(text: str, limits: PytestJUnitLimits) -> None:
    """Bound structure with a clearing pull parse before allocating a semantic tree."""

    parser = ElementTree.XMLPullParser(events=("start", "end", "start-ns"))
    stack: list[ElementTree.Element] = []
    element_count = 0
    suite_count = 0
    testcase_count = 0

    def drain_events() -> None:
        nonlocal element_count, suite_count, testcase_count
        for event_data in parser.read_events():
            if len(event_data) != 2:  # pragma: no cover - stdlib contract
                raise PytestJUnitError("JUnit XML parser returned an unsupported event")
            event, payload = event_data
            if event == "start-ns":
                raise PytestJUnitError("JUnit XML namespaces are unsupported")

            element = payload
            if not isinstance(element, ElementTree.Element):  # pragma: no cover - stdlib contract
                raise PytestJUnitError("JUnit XML parser returned an unsupported event")
            if event == "start":
                element_count += 1
                if element_count > limits.max_elements:
                    raise PytestJUnitError("JUnit XML exceeds the element limit")
                if len(stack) + 1 > limits.max_depth:
                    raise PytestJUnitError("JUnit XML exceeds the nesting-depth limit")

                tag = element.tag
                if not isinstance(tag, str) or "{" in tag or "}" in tag:
                    raise PytestJUnitError("JUnit XML namespaces are unsupported")
                if any(
                    not isinstance(name, str) or "{" in name or "}" in name
                    for name in element.attrib
                ):
                    raise PytestJUnitError("JUnit XML namespaces are unsupported")
                if not stack and tag not in {"testsuite", "testsuites"}:
                    raise PytestJUnitError("JUnit root must be testsuites or testsuite")
                if tag not in _SUPPORTED_TAGS:
                    raise PytestJUnitError("JUnit XML contains an unsupported element")

                if tag == "testsuite":
                    suite_count += 1
                    if suite_count > limits.max_suites:
                        raise PytestJUnitError("JUnit XML exceeds the suite limit")
                elif tag == "testcase":
                    testcase_count += 1
                    if testcase_count > limits.max_testcases:
                        raise PytestJUnitError("JUnit XML exceeds the testcase limit")
                stack.append(element)
                continue

            if not stack or stack[-1] is not element:  # pragma: no cover - stdlib contract
                raise PytestJUnitError("JUnit XML is not well formed")
            stack.pop()
            element.clear()
            if stack:
                stack[-1].remove(element)

    try:
        for offset in range(0, len(text), _PREFLIGHT_CHUNK_CHARACTERS):
            parser.feed(text[offset : offset + _PREFLIGHT_CHUNK_CHARACTERS])
            drain_events()
        parser.close()
        drain_events()
    except ElementTree.ParseError as error:
        raise PytestJUnitError("JUnit XML is not well formed") from error


def _parse_suite(
    suite: ElementTree.Element,
    *,
    limits: PytestJUnitLimits,
    current_testcases: int,
) -> TestCounts:
    testcases = tuple(child for child in suite if child.tag == "testcase")
    if current_testcases + len(testcases) > limits.max_testcases:
        raise PytestJUnitError("JUnit XML exceeds the testcase limit")

    failed = 0
    errored = 0
    skipped = 0
    for testcase in testcases:
        outcomes = [child.tag for child in testcase if child.tag in {"failure", "error", "skipped"}]
        unsupported = [
            child.tag
            for child in testcase
            if child.tag
            not in {"failure", "error", "skipped", "properties", "system-out", "system-err"}
        ]
        if unsupported:
            raise PytestJUnitError("testcase contains an unsupported child element")
        if len(outcomes) > 1:
            raise PytestJUnitError("testcase contains multiple terminal outcomes")
        if outcomes == ["failure"]:
            failed += 1
        elif outcomes == ["error"]:
            errored += 1
        elif outcomes == ["skipped"]:
            skipped += 1

    declared = {
        name: _required_nonnegative_integer(suite, name)
        for name in ("tests", "failures", "errors", "skipped")
    }
    observed = {
        "tests": len(testcases),
        "failures": failed,
        "errors": errored,
        "skipped": skipped,
    }
    if declared != observed:
        raise PytestJUnitError("testsuite aggregate counts do not match represented testcases")
    passed = len(testcases) - failed - errored - skipped
    if passed < 0:  # pragma: no cover - guarded by one-outcome validation
        raise PytestJUnitError("testsuite contains impossible outcome counts")
    return TestCounts(
        collected=len(testcases),
        passed=passed,
        failed=failed,
        errored=errored,
        skipped=skipped,
        deselected=0,
    )


def _validate_suite_children(suite: ElementTree.Element) -> None:
    allowed_suite_children = {"testcase", "properties", "system-out", "system-err"}
    if any(child.tag not in allowed_suite_children for child in suite):
        raise PytestJUnitError("testsuite contains an unsupported child element")
    for child in suite:
        if child.tag == "testcase":
            _validate_testcase_children(child)
        else:
            _validate_auxiliary_element(child)


def _validate_testcase_children(testcase: ElementTree.Element) -> None:
    allowed = {"failure", "error", "skipped", "properties", "system-out", "system-err"}
    if any(child.tag not in allowed for child in testcase):
        raise PytestJUnitError("testcase contains an unsupported child element")
    for child in testcase:
        _validate_auxiliary_element(child)


def _validate_auxiliary_element(element: ElementTree.Element) -> None:
    if element.tag == "properties":
        if any(child.tag != "property" or len(child) for child in element):
            raise PytestJUnitError("JUnit properties contains an unsupported child element")
        return
    if len(element):
        raise PytestJUnitError(f"JUnit {element.tag} contains an unsupported child element")


def _validate_optional_aggregate(root: ElementTree.Element, counts: TestCounts) -> None:
    names = ("tests", "failures", "errors", "skipped")
    present = tuple(name in root.attrib for name in names)
    if any(present) and not all(present):
        raise PytestJUnitError("testsuites aggregate counts must be complete when present")
    if not any(present):
        return
    expected = {
        "tests": counts.collected,
        "failures": counts.failed,
        "errors": counts.errored,
        "skipped": counts.skipped,
    }
    observed = {name: _required_nonnegative_integer(root, name) for name in names}
    if observed != expected:
        raise PytestJUnitError("testsuites aggregate counts do not match child suites")


def _required_nonnegative_integer(element: ElementTree.Element, name: str) -> int:
    value = element.attrib.get(name)
    if value is None or not value.isascii() or not value.isdecimal():
        raise PytestJUnitError(f"JUnit attribute {name!r} must be an unsigned ASCII integer")
    if len(value) > _MAX_COUNT_DIGITS:
        raise PytestJUnitError(f"JUnit attribute {name!r} exceeds the integer digit limit")
    try:
        return int(value)
    except ValueError as error:  # pragma: no cover - defensive across Python integer policies
        raise PytestJUnitError(f"JUnit attribute {name!r} is not a supported integer") from error


__all__ = [
    "DEFAULT_PYTEST_JUNIT_LIMITS",
    "PytestJUnitError",
    "PytestJUnitLimits",
    "PytestJUnitSummary",
    "parse_pytest_junit",
]
