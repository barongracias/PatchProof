# PatchProof

PatchProof is an agent-agnostic verification and evaluation layer for coding-agent patches. It is
designed to reproduce a repository at a known base commit, apply a candidate patch, gather executable
evidence beyond the visible test suite, analyse an optional trajectory, and produce a
verification report with a calibrated patch-risk assessment.

> **Status:** Phase 1 deterministic-foundation work is in progress. Versioned task-input schemas,
> safe manifest loading, canonical hashing, content-addressed local blobs, execution-record schemas,
> and environment diagnostics are implemented. Repository acquisition, patch execution, agent
> integrations, verification modules, risk scoring, and benchmark evaluation are not implemented.
> **No benchmark results exist yet.** This repository makes no performance or correctness claims.

## Intended workflow

1. Ingest a versioned task manifest containing an issue, repository, and base commit.
2. Register a candidate patch and optional agent run, then create a verification run with complete
   provenance.
3. Reproduce and test the baseline and patched repository in an isolated environment.
4. Construct issue-conditioned context and behavioural claims.
5. Run deterministic checks first, then explicitly configured model-assisted verification.
6. Aggregate findings into a calibrated risk assessment and evidence-backed report.
7. Persist raw artefacts and structured experiment metadata for reproduction and comparison.

The current implementation can validate immutable task manifests and inspect local prerequisites. It
does not yet execute repository code or decide whether a patch is correct.

## Scope and non-goals

The first version targets Python repositories, pytest, local Docker, a CLI, static Markdown or HTML
reports, roughly 20–50 carefully selected SWE-bench-style tasks, and one primary coding-agent
integration. It prioritises deterministic verification and measurable experiments.

PatchProof is not a generic chatbot, broad autonomous software engineer, generic code-review UI,
automatic patch-repair system, large multi-agent framework, or learned risk model. A web frontend,
Kubernetes, multi-language support, and cloud execution are deferred.

## Architecture at a glance

The planned pipeline separates task ingestion, repository lifecycle, sandbox execution, context and
claim construction, verification modules, trace analysis, risk policy, reporting, and experiment
orchestration. Deterministic components own execution and evidence; model adapters may propose claims
or tests but cannot declare executable outcomes. See
[`agents/04_SYSTEM_ARCHITECTURE.md`](agents/04_SYSTEM_ARCHITECTURE.md) and
[`agents/05_DATA_MODEL_AND_SCHEMAS.md`](agents/05_DATA_MODEL_AND_SCHEMAS.md).

The package layout mirrors those boundaries:

```text
src/patchproof/
├── artifacts/     # Content-addressed local evidence blobs
├── agents/        # Agent and verifier adapters
├── tasks/         # Task manifests and repository specifications
├── sandbox/       # Isolated execution contracts
├── context/       # Repository-context and claim construction
├── verification/  # Executable checks and findings
├── traces/        # Trajectory ingestion and normalisation
├── risk/          # Risk features, calibration, and policy
├── reports/       # Static report rendering
├── cli/           # Command-line entry points
└── serialization.py # Canonical record identity helpers
```

## Local installation

Prerequisites are Python 3.12, [`uv`](https://docs.astral.sh/uv/), Git, and Docker with a running
daemon. Docker will eventually execute untrusted task code; review the documented limitations before
using anything except trusted fixtures.

```bash
uv sync --extra dev
uv run patchproof doctor
uv run patchproof task validate path/to/task.yaml
```

Configuration uses `PATCHPROOF_`-prefixed environment variables. PatchProof never auto-loads a
working-directory `.env`, because the current directory may be an untrusted task checkout. To use a
reviewed local file, copy `.env.example` to `.env` and pass it explicitly:

```bash
uv run patchproof doctor --env-file .env
```

Never commit credentials. The default artefact directory is the owner-only per-user path
`~/.patchproof/artifacts`; explicit alternatives must also pass ownership, permission, type, and
symlink checks.

## Development commands

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src tests
uv run pytest --cov=patchproof --cov-report=term-missing
```

To apply formatting:

```bash
uv run ruff format .
```

## Current roadmap

- Complete Phase 1 with curated repository checkout, exact patch application, constrained Docker
  execution, and baseline/candidate evidence capture.
- Add one patch-producing agent adapter with a normalised, loss-aware trajectory format.
- Curate a provenance-complete candidate patch corpus.
- Add edit-integrity, regression, strengthened-test, mutation, and trace verification modules.
- Evaluate baselines and ablations with task-paired uncertainty estimates.
- Pilot the CLI and static report workflow before a GitHub Action.

The phased plan is in [`agents/09_IMPLEMENTATION_PLAN.md`](agents/09_IMPLEMENTATION_PLAN.md). Coding
agents and contributors should begin with [`AGENTS.md`](AGENTS.md).
