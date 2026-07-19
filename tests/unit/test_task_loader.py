"""Unit tests for safe manifest loading and canonical task identity."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from patchproof.serialization import CANONICAL_JSON_VERSION, sha256_digest
from patchproof.tasks.loader import (
    MAX_MANIFEST_BYTES,
    ManifestLoadError,
    load_task_manifest,
    parse_task_manifest,
)

COMMIT = "a" * 40
IMAGE_DIGEST = "b" * 64


def valid_payload() -> dict[str, object]:
    return {
        "schema_version": "1",
        "task_id": "fixture/example-1",
        "revision": 1,
        "title": "Preserve the boundary value",
        "issue": {
            "description": "The lower boundary should return an empty result.",
            "source_type": "fixture",
            "source_id": "issue-1",
        },
        "repository": {
            "schema_version": "1",
            "repository_url": "https://github.com/example/project.git",
            "base_commit": COMMIT,
            "vcs_type": "git",
            "checkout_subdirectory": ".",
            "python_version": "3.12",
            "environment_image": (f"ghcr.io/patchproof/python:3.12@sha256:{IMAGE_DIGEST}"),
        },
        "original_test_commands": [
            {"argv": ["python", "-m", "pytest", "-q"], "working_directory": "."}
        ],
        "source_provenance": {
            "source_name": "patchproof-fixtures",
            "source_record_id": "example-1",
            "imported_at": "2026-07-20T12:00:00Z",
            "importer_version": "fixture-importer@1",
            "usage_note": "Synthetic fixture for tests.",
        },
    }


def valid_json_bytes() -> bytes:
    return json.dumps(valid_payload(), indent=2).encode()


def test_equivalent_yaml_and_json_have_one_semantic_identity() -> None:
    yaml_bytes = f"""\
title: Preserve the boundary value
schema_version: "1"
task_id: fixture/example-1
revision: 1
issue:
  source_id: issue-1
  source_type: fixture
  description: The lower boundary should return an empty result.
repository:
  environment_image: ghcr.io/patchproof/python:3.12@sha256:{IMAGE_DIGEST}
  python_version: "3.12"
  checkout_subdirectory: .
  vcs_type: git
  base_commit: {COMMIT}
  repository_url: https://github.com/example/project.git
  schema_version: "1"
original_test_commands:
  - working_directory: .
    argv: [python, -m, pytest, -q]
source_provenance:
  usage_note: Synthetic fixture for tests.
  importer_version: fixture-importer@1
  imported_at: "2026-07-20T12:00:00Z"
  source_record_id: example-1
  source_name: patchproof-fixtures
""".encode()

    from_yaml = parse_task_manifest(yaml_bytes, source_format="yaml")
    from_json = parse_task_manifest(valid_json_bytes(), source_format="json")

    assert from_yaml.manifest == from_json.manifest
    assert from_yaml.manifest_hash == from_json.manifest_hash
    assert from_yaml.canonical_bytes == from_json.canonical_bytes
    assert from_yaml.source_hash != from_json.source_hash
    assert from_yaml.original_bytes == yaml_bytes
    assert from_yaml.canonicalization_version == CANONICAL_JSON_VERSION


def test_source_and_canonical_digests_cover_exact_bytes() -> None:
    source = valid_json_bytes()
    loaded = parse_task_manifest(source, source_format="json", source_label="fixture.json")

    assert loaded.source_hash == sha256_digest(source)
    assert loaded.manifest_hash == sha256_digest(loaded.canonical_bytes)
    assert loaded.source_size_bytes == len(source)
    assert loaded.source_label == "fixture.json"


@pytest.mark.parametrize("source_format", ["json", "yaml"])
def test_duplicate_keys_are_rejected(source_format: str) -> None:
    if source_format == "json":
        source = b'{"schema_version":"1","schema_version":"1"}'
    else:
        source = b'schema_version: "1"\nschema_version: "1"\n'

    with pytest.raises(ManifestLoadError, match="duplicate mapping key"):
        parse_task_manifest(source, source_format=source_format)  # type: ignore[arg-type]


def test_yaml_anchors_and_aliases_are_rejected() -> None:
    source = b'schema_version: &version "1"\nrepository_version: *version\n'

    with pytest.raises(ManifestLoadError, match="anchors and aliases"):
        parse_task_manifest(source, source_format="yaml")


def test_yaml_specific_timestamp_values_are_rejected() -> None:
    source = b"imported_at: 2026-07-20T12:00:00Z\n"

    with pytest.raises(ManifestLoadError, match="outside the JSON data model"):
        parse_task_manifest(source, source_format="yaml")


def test_validation_errors_include_the_field_location() -> None:
    payload = valid_payload()
    repository = payload["repository"]
    assert isinstance(repository, dict)
    repository["repository_url"] = "git@github.com:example/project.git"

    with pytest.raises(
        ManifestLoadError,
        match=r"repository\.repository_url: Value error, must use HTTPS",
    ):
        parse_task_manifest(json.dumps(payload).encode(), source_format="json")


def test_manifest_size_and_encoding_are_bounded() -> None:
    with pytest.raises(ManifestLoadError, match="manifest is empty"):
        parse_task_manifest(b"", source_format="json")

    with pytest.raises(ManifestLoadError, match="limit"):
        parse_task_manifest(b"x" * (MAX_MANIFEST_BYTES + 1), source_format="yaml")

    with pytest.raises(ManifestLoadError, match="must be UTF-8"):
        parse_task_manifest(b"\xff", source_format="yaml")


def test_deeply_nested_input_returns_a_controlled_error() -> None:
    source = b'{"nested":' + (b"[" * 2_000) + b"0" + (b"]" * 2_000) + b"}"

    with pytest.raises(ManifestLoadError, match="outside the JSON data model"):
        parse_task_manifest(source, source_format="json")


def test_file_loader_rejects_symlinks_and_unknown_extensions(tmp_path: Path) -> None:
    target = tmp_path / "task.yaml"
    target.write_bytes(valid_json_bytes())
    link = tmp_path / "task-link.yaml"
    link.symlink_to(target)

    with pytest.raises(ManifestLoadError, match="must not be a symlink"):
        load_task_manifest(link)

    unknown = tmp_path / "task.txt"
    unknown.write_bytes(valid_json_bytes())
    with pytest.raises(ManifestLoadError, match=r"expected a \.json, \.yaml, or \.yml"):
        load_task_manifest(unknown)


def test_file_loader_bounds_the_read_before_allocating_file_contents(tmp_path: Path) -> None:
    oversized = tmp_path / "oversized.json"
    with oversized.open("wb") as stream:
        stream.truncate(MAX_MANIFEST_BYTES + 1)

    with pytest.raises(ManifestLoadError, match="limit"):
        load_task_manifest(oversized)


@pytest.mark.skipif(
    not hasattr(os, "O_NONBLOCK") or not hasattr(os, "mkfifo"),
    reason="requires POSIX non-blocking FIFO support",
)
def test_file_type_swap_cannot_block_manifest_open(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "task.json"
    manifest.write_bytes(valid_json_bytes())
    original_open = os.open

    def swap_to_fifo(path: Path, flags: int) -> int:
        manifest.unlink()
        os.mkfifo(manifest)
        return original_open(path, flags)

    monkeypatch.setattr("patchproof.tasks.loader.os.open", swap_to_fifo)

    with pytest.raises(ManifestLoadError, match="regular file"):
        load_task_manifest(manifest)


def test_unknown_runtime_manifest_format_is_rejected() -> None:
    with pytest.raises(ManifestLoadError, match="unsupported manifest format"):
        parse_task_manifest(valid_json_bytes(), source_format="toml")  # type: ignore[arg-type]
