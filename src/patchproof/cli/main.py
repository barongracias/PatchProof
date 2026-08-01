"""Typer application for PatchProof."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from patchproof.cli.doctor import collect_doctor_checks
from patchproof.cli.runs import run_app, safe_cli_error
from patchproof.tasks.loader import ManifestLoadError, load_task_manifest

app = typer.Typer(
    name="patchproof",
    help="Independently verify and evaluate coding-agent patches.",
    no_args_is_help=True,
)
task_app = typer.Typer(
    help="Validate and inspect immutable task inputs.",
    no_args_is_help=True,
)
app.add_typer(task_app, name="task")
app.add_typer(run_app, name="run")


@app.callback()
def main() -> None:
    """Independently verify and evaluate coding-agent patches."""


@app.command()
def doctor(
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
        typer.Option("--json", help="Emit machine-readable diagnostic results."),
    ] = False,
) -> None:
    """Check local configuration and required development tools."""

    checks = collect_doctor_checks(env_file)
    if json_output:
        typer.echo(
            json.dumps(
                {
                    "ok": all(check.passed for check in checks),
                    "checks": [
                        {"name": check.name, "passed": check.passed, "detail": check.detail}
                        for check in checks
                    ],
                },
                sort_keys=True,
            )
        )
    else:
        for check in checks:
            marker = "PASS" if check.passed else "FAIL"
            typer.echo(f"[{marker}] {check.name}: {check.detail}")

    if not all(check.passed for check in checks):
        raise typer.Exit(code=1)


@task_app.command("validate")
def validate_task(
    manifest_path: Annotated[
        Path,
        typer.Argument(
            help="Task manifest in YAML or JSON format.",
        ),
    ],
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable validation metadata."),
    ] = False,
) -> None:
    """Validate a task manifest and report its immutable identities."""

    try:
        loaded = load_task_manifest(manifest_path)
    except ManifestLoadError as error:
        detail = safe_cli_error(error)
        if json_output:
            typer.echo(json.dumps({"ok": False, "error": detail}, sort_keys=True))
        else:
            typer.echo(f"INVALID: {detail}", err=True)
        raise typer.Exit(code=2) from error

    summary = {
        "base_commit": loaded.manifest.repository.base_commit,
        "canonicalization_version": loaded.canonicalization_version,
        "manifest_hash": loaded.manifest_hash,
        "ok": True,
        "repository_url": loaded.manifest.repository.repository_url,
        "revision": loaded.manifest.revision,
        "source_hash": loaded.source_hash,
        "task_id": loaded.manifest.task_id,
        "test_command_count": len(loaded.manifest.original_test_commands),
    }
    if json_output:
        typer.echo(json.dumps(summary, sort_keys=True))
        return

    typer.echo(f"VALID task {loaded.manifest.task_id} revision {loaded.manifest.revision}")
    typer.echo(f"manifest hash: {loaded.manifest_hash}")
    typer.echo(f"source hash: {loaded.source_hash}")
    typer.echo(f"base commit: {loaded.manifest.repository.base_commit}")
    typer.echo(f"test commands: {len(loaded.manifest.original_test_commands)}")


if __name__ == "__main__":
    app()
