"""Tests for bounded pytest JUnit XML parsing."""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from typing import NoReturn

import pytest

from patchproof.verification.pytest_junit import (
    PytestJUnitError,
    PytestJUnitLimits,
    parse_pytest_junit,
)


def test_parses_complete_pytest_junit_without_terminal_output() -> None:
    document = b"""<?xml version="1.0" encoding="utf-8"?>
<testsuites tests="4" failures="1" errors="1" skipped="1">
  <testsuite name="pytest" tests="4" failures="1" errors="1" skipped="1">
    <testcase classname="tests.test_sample" name="test_pass" />
    <testcase classname="tests.test_sample" name="test_fail"><failure>no</failure></testcase>
    <testcase classname="tests.test_sample" name="test_error"><error>boom</error></testcase>
    <testcase classname="tests.test_sample" name="test_skip"><skipped /></testcase>
    <system-out>untrusted output is not parsed as a result</system-out>
  </testsuite>
</testsuites>
"""

    summary = parse_pytest_junit(document)

    assert summary.suite_count == 1
    assert summary.testcase_count == 4
    assert summary.counts.model_dump() == {
        "collected": 4,
        "passed": 1,
        "failed": 1,
        "errored": 1,
        "skipped": 1,
        "deselected": 0,
    }
    assert summary.warnings == (
        "pytest JUnit XML does not encode deselected items; deselected is recorded as zero",
    )


def test_sums_multiple_suites_when_root_has_no_optional_aggregate() -> None:
    document = b"""<testsuites>
<testsuite name="one" tests="1" failures="0" errors="0" skipped="0">
  <testcase classname="one" name="test_one" />
</testsuite>
<testsuite name="two" tests="1" failures="0" errors="0" skipped="1">
  <testcase classname="two" name="test_two"><skipped /></testcase>
</testsuite>
</testsuites>"""

    summary = parse_pytest_junit(document)

    assert summary.suite_count == 2
    assert summary.counts.collected == 2
    assert summary.counts.passed == 1
    assert summary.counts.skipped == 1


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (b"", "empty"),
        (b"\xff", "UTF-8"),
        (b"<not-junit />", "root"),
        (b"<testsuites />", "no testsuite"),
        (
            b'<testsuite tests="2" failures="0" errors="0" skipped="0">'
            b'<testcase name="only" /></testsuite>',
            "aggregate counts",
        ),
        (
            b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
            b'<testcase name="bad"><failure /><error /></testcase></testsuite>',
            "multiple terminal",
        ),
        (
            b'<!DOCTYPE testsuite [<!ENTITY x "expanded">]>'
            b'<testsuite tests="0" failures="0" errors="0" skipped="0" />',
            "DTD or entity",
        ),
        (
            b'<testsuite tests="0" failures="0" errors="0" skipped="0"><testsuite /></testsuite>',
            "unsupported child",
        ),
        (
            b'<testsuite tests="0" failures="0" errors="0" skipped="0">'
            b"<properties><testcase /></properties></testsuite>",
            "properties contains an unsupported",
        ),
        (
            b'<testsuite tests="1" failures="1" errors="0" skipped="0">'
            b'<testcase name="bad"><failure><testcase /></failure></testcase></testsuite>',
            "failure contains an unsupported",
        ),
    ],
)
def test_rejects_untrusted_or_inconsistent_xml(document: bytes, message: str) -> None:
    with pytest.raises(PytestJUnitError, match=message):
        parse_pytest_junit(document)


def test_enforces_byte_element_testcase_and_depth_limits() -> None:
    valid = (
        b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
        b'<testcase name="one" /></testsuite>'
    )
    with pytest.raises(PytestJUnitError, match="byte"):
        parse_pytest_junit(valid, limits=PytestJUnitLimits(max_bytes=len(valid) - 1))
    with pytest.raises(PytestJUnitError, match="element"):
        parse_pytest_junit(valid, limits=PytestJUnitLimits(max_elements=1))
    two_cases = (
        b'<testsuite tests="2" failures="0" errors="0" skipped="0">'
        b'<testcase name="one" /><testcase name="two" /></testsuite>'
    )
    with pytest.raises(PytestJUnitError, match="testcase"):
        parse_pytest_junit(two_cases, limits=PytestJUnitLimits(max_testcases=1))
    with pytest.raises(PytestJUnitError, match="depth"):
        parse_pytest_junit(valid, limits=PytestJUnitLimits(max_depth=1))


@pytest.mark.parametrize(
    ("document", "limits", "message"),
    [
        (
            b'<testsuite tests="0" failures="0" errors="0" skipped="0" />',
            PytestJUnitLimits(max_bytes=1),
            "byte",
        ),
        (
            b'<!DOCTYPE testsuite><testsuite tests="0" failures="0" errors="0" skipped="0" />',
            PytestJUnitLimits(),
            "DTD",
        ),
        (
            b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
            b'<testcase name="one" /></testsuite>',
            PytestJUnitLimits(max_elements=1),
            "element",
        ),
        (
            b'<testsuite tests="1" failures="0" errors="0" skipped="0">'
            b'<testcase name="one" /></testsuite>',
            PytestJUnitLimits(max_depth=1),
            "depth",
        ),
        (
            b"<testsuites>"
            b'<testsuite tests="0" failures="0" errors="0" skipped="0" />'
            b'<testsuite tests="0" failures="0" errors="0" skipped="0" />'
            b"</testsuites>",
            PytestJUnitLimits(max_suites=1),
            "suite",
        ),
        (
            b'<testsuite tests="2" failures="0" errors="0" skipped="0">'
            b'<testcase name="one" /><testcase name="two" /></testsuite>',
            PytestJUnitLimits(max_testcases=1),
            "testcase",
        ),
        (
            b'<testsuite xmlns="urn:not-supported" '
            b'tests="0" failures="0" errors="0" skipped="0" />',
            PytestJUnitLimits(),
            "namespace",
        ),
        (
            b'<testsuite xml:lang="en" tests="0" failures="0" errors="0" skipped="0" />',
            PytestJUnitLimits(),
            "namespace",
        ),
        (
            b'<testsuite tests="0" failures="0" errors="0" skipped="0"><unknown /></testsuite>',
            PytestJUnitLimits(),
            "unsupported element",
        ),
    ],
)
def test_structural_preflight_rejects_before_full_tree_parse(
    document: bytes,
    limits: PytestJUnitLimits,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_full_tree_parse(_text: str) -> NoReturn:
        raise AssertionError("full-tree parse must not run after structural rejection")

    monkeypatch.setattr(ElementTree, "fromstring", unexpected_full_tree_parse)

    with pytest.raises(PytestJUnitError, match=message):
        parse_pytest_junit(document, limits=limits)


@pytest.mark.parametrize(
    "document",
    [
        b'<testsuite tests="0" failures="0" errors="0" skipped="0">',
        (b'<testsuite tests="1" failures="0" errors="0" skipped="0"><testcase></testsuite>'),
        b"<testsuite>&undeclared;</testsuite>",
    ],
)
def test_incremental_preflight_reports_malformed_xml_consistently(document: bytes) -> None:
    with pytest.raises(PytestJUnitError, match="JUnit XML is not well formed"):
        parse_pytest_junit(document)


def test_rejects_pathological_decimal_counts_as_typed_junit_error() -> None:
    document = b'<testsuite tests="' + (b"9" * 5_000) + b'" failures="0" errors="0" skipped="0" />'

    with pytest.raises(PytestJUnitError, match="digit limit"):
        parse_pytest_junit(document)


@pytest.mark.parametrize("field", ["max_bytes", "max_elements", "max_depth"])
def test_limits_require_positive_integers(field: str) -> None:
    values = {field: 0}
    with pytest.raises(ValueError, match="positive integer"):
        PytestJUnitLimits(**values)
