"""Safe loading and immutable identity for hand-authored task manifests."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ValidationError
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode
from yaml.tokens import AliasToken, AnchorToken

from patchproof.serialization import (
    CANONICAL_JSON_VERSION,
    canonical_json_bytes,
    sha256_digest,
)
from patchproof.tasks.models import TaskManifest

ManifestFormat = Literal["json", "yaml"]
MAX_MANIFEST_BYTES = 1_048_576


class ManifestLoadError(ValueError):
    """Raised when manifest bytes are unsafe, malformed, or schema-invalid."""


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that refuses ambiguous duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader,
    node: MappingNode,
    deep: bool = False,
) -> dict[str, object]:
    loader.flatten_mapping(node)
    mapping: dict[str, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "manifest mapping keys must be strings",
                key_node.start_mark,
            )
        if key in mapping:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"duplicate mapping key: {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


@dataclass(frozen=True, slots=True)
class LoadedTaskManifest:
    """A validated manifest plus exact source and semantic identities."""

    manifest: TaskManifest
    manifest_hash: str
    source_hash: str
    source_size_bytes: int
    source_format: ManifestFormat
    source_label: str
    original_bytes: bytes
    canonical_bytes: bytes
    canonicalization_version: str = CANONICAL_JSON_VERSION


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ManifestLoadError(f"duplicate mapping key: {key!r}")
        result[key] = value
    return result


def _format_validation_error(error: ValidationError) -> str:
    details: list[str] = []
    errors = error.errors(include_input=False, include_url=False)
    for item in errors[:10]:
        location = ".".join(str(part) for part in item["loc"]) or "<root>"
        details.append(f"{location}: {item['msg']}")
    if len(errors) > 10:
        details.append(f"… and {len(errors) - 10} more validation errors")
    return "; ".join(details)


def _parse_payload(text: str, source_format: ManifestFormat) -> object:
    if source_format == "json":
        try:
            return json.loads(text, object_pairs_hook=_unique_json_object)
        except (ValueError, RecursionError) as error:
            raise ManifestLoadError(f"invalid JSON: {error}") from error

    try:
        tokens = yaml.scan(text, Loader=_UniqueKeySafeLoader)
        if any(isinstance(token, (AliasToken, AnchorToken)) for token in tokens):
            raise ManifestLoadError("YAML anchors and aliases are not supported")
        return yaml.load(text, Loader=_UniqueKeySafeLoader)
    except ManifestLoadError:
        raise
    except (yaml.YAMLError, RecursionError) as error:
        raise ManifestLoadError(f"invalid YAML: {error}") from error


def _json_compatible_payload(value: object) -> object:
    """Convert safe YAML values to the JSON data model used by strict schemas."""

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [_json_compatible_payload(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_compatible_payload(item) for key, item in value.items()}
    raise ManifestLoadError(f"unsupported YAML value type: {type(value).__name__}")


def parse_task_manifest(
    source_bytes: bytes,
    *,
    source_format: ManifestFormat,
    source_label: str = "<memory>",
) -> LoadedTaskManifest:
    """Validate exact manifest bytes and derive source and semantic digests."""

    if source_format not in {"json", "yaml"}:
        raise ManifestLoadError(f"{source_label}: unsupported manifest format: {source_format}")
    size = len(source_bytes)
    if size == 0:
        raise ManifestLoadError(f"{source_label}: manifest is empty")
    if size > MAX_MANIFEST_BYTES:
        raise ManifestLoadError(
            f"{source_label}: manifest is {size} bytes; limit is {MAX_MANIFEST_BYTES} bytes"
        )
    try:
        text = source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ManifestLoadError(f"{source_label}: manifest must be UTF-8") from error

    try:
        payload = _parse_payload(text, source_format)
    except ManifestLoadError as error:
        raise ManifestLoadError(f"{source_label}: {error}") from error
    if not isinstance(payload, dict):
        raise ManifestLoadError(f"{source_label}: manifest root must be a mapping")

    try:
        validation_bytes = json.dumps(
            _json_compatible_payload(payload),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (ManifestLoadError, RecursionError, TypeError, ValueError) as error:
        raise ManifestLoadError(
            f"{source_label}: manifest contains a value outside the JSON data model: {error}"
        ) from error

    try:
        manifest = TaskManifest.model_validate_json(validation_bytes)
    except ValidationError as error:
        detail = _format_validation_error(error)
        raise ManifestLoadError(f"{source_label}: manifest validation failed: {detail}") from error

    canonical_bytes = canonical_json_bytes(manifest)
    return LoadedTaskManifest(
        manifest=manifest,
        manifest_hash=sha256_digest(canonical_bytes),
        source_hash=sha256_digest(source_bytes),
        source_size_bytes=size,
        source_format=source_format,
        source_label=source_label,
        original_bytes=source_bytes,
        canonical_bytes=canonical_bytes,
    )


def _format_for_path(path: Path) -> ManifestFormat:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return "json"
    if suffix in {".yaml", ".yml"}:
        return "yaml"
    raise ManifestLoadError(f"{path}: expected a .json, .yaml, or .yml manifest")


def load_task_manifest(path: Path) -> LoadedTaskManifest:
    """Read a regular, non-symlink manifest file and validate its contents."""

    source_format = _format_for_path(path)
    source_bytes = _read_bounded_regular_file(path)
    return parse_task_manifest(
        source_bytes,
        source_format=source_format,
        source_label=str(path),
    )


def _read_bounded_regular_file(path: Path) -> bytes:
    """Read through one verified descriptor without following a final symlink."""

    try:
        before_open = path.lstat()
    except OSError as error:
        raise ManifestLoadError(f"{path}: cannot inspect manifest: {error}") from error
    if stat.S_ISLNK(before_open.st_mode):
        raise ManifestLoadError(f"{path}: manifest must not be a symlink")
    if not stat.S_ISREG(before_open.st_mode):
        raise ManifestLoadError(f"{path}: manifest must be a regular file")
    if before_open.st_size > MAX_MANIFEST_BYTES:
        raise ManifestLoadError(
            f"{path}: manifest is {before_open.st_size} bytes; limit is {MAX_MANIFEST_BYTES} bytes"
        )

    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise ManifestLoadError(f"{path}: cannot safely open manifest: {error}") from error

    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise ManifestLoadError(f"{path}: manifest must be a regular file")
        if (opened.st_dev, opened.st_ino) != (before_open.st_dev, before_open.st_ino):
            raise ManifestLoadError(f"{path}: manifest changed while it was being opened")

        chunks: list[bytes] = []
        byte_count = 0
        while byte_count <= MAX_MANIFEST_BYTES:
            chunk = os.read(descriptor, min(64 * 1024, MAX_MANIFEST_BYTES + 1 - byte_count))
            if not chunk:
                break
            chunks.append(chunk)
            byte_count += len(chunk)
        if byte_count > MAX_MANIFEST_BYTES:
            raise ManifestLoadError(f"{path}: manifest exceeds the {MAX_MANIFEST_BYTES}-byte limit")

        after_read = os.fstat(descriptor)
        current = path.lstat()
        stable_fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(opened, field) != getattr(after_read, field) for field in stable_fields):
            raise ManifestLoadError(f"{path}: manifest changed while it was being read")
        if stat.S_ISLNK(current.st_mode) or (current.st_dev, current.st_ino) != (
            opened.st_dev,
            opened.st_ino,
        ):
            raise ManifestLoadError(f"{path}: manifest path changed while it was being read")
        return b"".join(chunks)
    except OSError as error:
        raise ManifestLoadError(f"{path}: cannot read manifest: {error}") from error
    finally:
        os.close(descriptor)
