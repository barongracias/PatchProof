"""Summary-first inspection of durable verification runs."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError
from pydantic_settings import SettingsError

from patchproof.artifacts import ArtefactStoreError, LocalArtifactStore
from patchproof.config import ConfigurationError, load_settings
from patchproof.verification.presentation import RunSummaryProjection, project_run_summary
from patchproof.verification.run_store import (
    EvidenceCoverage,
    LocalVerificationRunStore,
    VerificationRunNotFoundError,
    VerificationRunStoreError,
    validate_verification_run_id,
)

_MAX_ERROR_BYTES = 400
CliErrorCode = Literal["run_not_found", "invalid_request", "inspection_failed"]

run_app = typer.Typer(
    help="Inspect durable verification-run summaries.",
    no_args_is_help=True,
)


class RunInspectionError(RuntimeError):
    """Raised when a configured artefact root has no existing run store."""


def load_run_projection(
    verification_run_id: str,
    *,
    env_file: Path | None = None,
) -> RunSummaryProjection:
    """Load and project one run through public local-store surfaces."""

    verification_run_id = validate_verification_run_id(verification_run_id)
    settings = load_settings(env_file=env_file)
    _require_existing_run_store(settings.artifact_dir)
    with LocalArtifactStore(settings.artifact_dir, writable=False) as artifacts:
        stored = LocalVerificationRunStore(artifacts).load(verification_run_id)
    return project_run_summary(stored)


def render_run_projection(projection: RunSummaryProjection) -> str:
    """Render the default concise text view from the shared projection."""

    outcome = projection.outcome
    counts = outcome.signal_counts
    lines = [f"Run {projection.run_id} ({projection.lifecycle_status})"]
    lines.extend(f"[{stage.status}] {stage.name}: {stage.detail}" for stage in projection.stages)
    lines.extend(
        (
            f"Outcome: {outcome.policy_outcome or 'unavailable'}",
            f"Original tests: {_display_coverage(outcome.original_test_evidence_coverage)}",
            "Reasons:",
            *(f"- {reason}" for reason in outcome.key_reasons),
            (
                "Signals (child results not inspected): "
                f"adverse {_display_count(counts.adverse)} | "
                f"missing {_display_count(counts.missing)} | "
                f"conflicting {_display_count(counts.conflicting)}"
            ),
            f"Capability limitations: {counts.capability_limitations}",
            f"Report: {outcome.report_path or 'unavailable'}",
            f"Next: {outcome.next_action}",
        )
    )
    return "\n".join(lines)


@run_app.command("inspect")
def inspect_run(
    verification_run_id: Annotated[
        str,
        typer.Argument(help="Durable verification-run ID."),
    ],
    env_file: Annotated[
        Path | None,
        typer.Option(
            "--env-file",
            help="Load an explicitly trusted dotenv file; files are never auto-discovered.",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            resolve_path=True,
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit one machine-readable summary object."),
    ] = False,
) -> None:
    """Inspect one durable run without expanding raw evidence or logs."""

    try:
        projection = load_run_projection(verification_run_id, env_file=env_file)
    except VerificationRunNotFoundError as error:
        detail = safe_cli_error(error)
        if json_output:
            typer.echo(_json_error(code="run_not_found", detail=detail))
        else:
            typer.echo(f"NOT FOUND: {detail}", err=True)
        raise typer.Exit(code=1) from error
    except (
        ArtefactStoreError,
        ConfigurationError,
        RunInspectionError,
        SettingsError,
        ValidationError,
        VerificationRunStoreError,
    ) as error:
        detail = safe_cli_error(error)
        if json_output:
            typer.echo(_json_error(code="inspection_failed", detail=detail))
        else:
            typer.echo(f"ERROR: {detail}", err=True)
        raise typer.Exit(code=3) from error
    except ValueError as error:
        detail = safe_cli_error(error)
        if json_output:
            typer.echo(_json_error(code="invalid_request", detail=detail))
        else:
            typer.echo(f"INVALID: {detail}", err=True)
        raise typer.Exit(code=2) from error

    if json_output:
        typer.echo(json.dumps(projection.model_dump(mode="json"), sort_keys=True))
        return
    typer.echo(render_run_projection(projection))


def _require_existing_run_store(artifact_dir: Path) -> None:
    """Avoid creating a new store as a side effect of an inspection typo."""

    required = (
        (artifact_dir, "artefact store"),
        (artifact_dir / "blobs", "artefact blob directory"),
        (artifact_dir / "verification-runs", "verification-run directory"),
    )
    for path, label in required:
        try:
            metadata = path.lstat()
        except FileNotFoundError as error:
            raise RunInspectionError(f"configured {label} does not exist") from error
        except OSError as error:
            raise RunInspectionError(f"configured {label} could not be inspected") from error
        if not stat.S_ISDIR(metadata.st_mode):
            raise RunInspectionError(f"configured {label} is not a real directory")
        if os.name == "posix" and (
            metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o700
        ):
            raise RunInspectionError(f"configured {label} is not an owner-only directory")


def _display_count(value: int | None) -> str:
    return "unknown" if value is None else str(value)


def _display_coverage(value: EvidenceCoverage | None) -> str:
    if value is None:
        return "not finalized"
    labels: dict[EvidenceCoverage, str] = {
        "complete_original_test_batch": "baseline and candidate evidence indexed",
        "partial_original_test_attempt": "partial attempt indexed",
        "repository_acquisition_failure": "not run; repository unavailable",
        "no_durable_original_test_index": "no durable index",
    }
    return labels[value]


def _json_error(*, code: CliErrorCode, detail: str) -> str:
    return json.dumps({"error": detail, "error_code": code, "ok": False}, sort_keys=True)


def safe_cli_error(error: Exception) -> str:
    """Return one bounded printable line for an external-facing exception."""

    text = " ".join(
        "".join(character if character.isprintable() else " " for character in str(error)).split()
    )
    if not text:
        text = "request failed"
    encoded = text.encode("utf-8")
    if len(encoded) > _MAX_ERROR_BYTES:
        suffix = "…"
        text = (
            encoded[: _MAX_ERROR_BYTES - len(suffix.encode("utf-8"))]
            .decode("utf-8", errors="ignore")
            .rstrip()
            + suffix
        )
    return text
