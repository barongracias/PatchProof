"""Typer application for PatchProof."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from patchproof.cli.doctor import collect_doctor_checks

app = typer.Typer(
    name="patchproof",
    help="Independently verify and evaluate coding-agent patches.",
    no_args_is_help=True,
)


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


if __name__ == "__main__":
    app()
