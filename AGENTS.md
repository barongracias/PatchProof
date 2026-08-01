# PatchProof agent guide

PatchProof is an agent-agnostic verification and evaluation layer for coding-agent patches. Given an
issue, repository, base commit, and candidate patch (optionally with a trajectory), it aims to
produce independently executable evidence, a calibrated risk assessment, and a reproducible
verification report. It verifies patches; it is not a general patch-generation agent.

## Current phase

The project is in **Phase 1: deterministic execution foundation**. Immutable task schemas, manifest
validation/hashing, local content-addressed blobs, curated HTTPS Git acquisition, isolated exact
patch application, tracked-content execution export, constrained local-Docker orchestration, bounded
pytest JUnit parsing, a typed baseline/candidate evidence path, and bounded durable verification-run
start/final records exist. Local artefact handles now declare writable or read-only mode: one
writable session holds a fail-fast root-exclusive POSIX lease, while read-only inspection remains
lock-free. Exact local patch ingestion now produces deterministic candidate
identities and canonical candidate records; an injected invocation service durably handles orderly
acquisition/original-test terminal paths, including a run-bound failed-acquisition root; and
`patchproof run inspect` provides a conservative
seven-stage summary without expanding raw evidence. Phase 1 is not complete:
the full repeatability/adversarial exit gate remains open, production HTTPS acquisition has not yet
been exercised against a real remote in integration tests, and the opt-in live-Docker tests have not
run because no approved digest-pinned fixture image is locally available. A public execution
composition/`verify` command also remains blocked on reviewed production policy, source/tool
collection, outer deadlines/cancellation, stale-running repair, runtime retention/recovery,
host-path-free durable evidence for secondary cleanup failures, and an authorised runtime
retry/reaper owner. Do not
mistake unit-tested interfaces or simulated daemon evidence for measured end-to-end capability, and
do not
claim benchmark or evaluation results that have not actually been measured.

## Read before changing code

- Scope or roadmap: [`agents/00_PROJECT_IDEA.md`](agents/00_PROJECT_IDEA.md),
  [`agents/03_PRODUCT_SCOPE.md`](agents/03_PRODUCT_SCOPE.md), and
  [`agents/09_IMPLEMENTATION_PLAN.md`](agents/09_IMPLEMENTATION_PLAN.md).
- Architecture or interfaces: [`agents/04_SYSTEM_ARCHITECTURE.md`](agents/04_SYSTEM_ARCHITECTURE.md),
  [`agents/05_DATA_MODEL_AND_SCHEMAS.md`](agents/05_DATA_MODEL_AND_SCHEMAS.md), and
  [`agents/06_AGENT_AND_TOOL_DESIGN.md`](agents/06_AGENT_AND_TOOL_DESIGN.md).
- Experiments or claims: [`agents/07_EVALUATION_STRATEGY.md`](agents/07_EVALUATION_STRATEGY.md),
  [`agents/08_FAILURE_TAXONOMY.md`](agents/08_FAILURE_TAXONOMY.md), and
  [`agents/02_RESEARCH_CONTEXT.md`](agents/02_RESEARCH_CONTEXT.md).
- Engineering or execution: [`agents/10_ENGINEERING_STANDARDS.md`](agents/10_ENGINEERING_STANDARDS.md)
  and [`agents/11_SECURITY_AND_SANDBOXING.md`](agents/11_SECURITY_AND_SANDBOXING.md).
- Unresolved or consequential choices: [`agents/12_OPEN_QUESTIONS.md`](agents/12_OPEN_QUESTIONS.md)
  and [`agents/13_DECISION_LOG.md`](agents/13_DECISION_LOG.md).

The scope and architecture documents are the source of truth. The decision log is authoritative when
a recorded decision narrows them; resolve inconsistencies by updating all affected documents.

## Commands

```bash
uv sync --extra dev
uv run patchproof doctor
uv run patchproof task validate path/to/task.yaml
uv run ruff format --check .
uv run ruff check .
uv run mypy src tests
uv run pytest --cov=patchproof --cov-report=term-missing
```

Use `uv run ruff format .` to format changed Python files.

## Repository conventions

- Use Python 3.12, the `src/` layout, typed boundaries, and small replaceable modules.
- Keep deterministic orchestration separate from model reasoning, executable verification, and risk
  policy. Preserve agent-agnostic interfaces.
- Treat **task**, **issue**, **base commit**, **candidate patch**, **agent run**, **trajectory**,
  **verification run**, **verification finding**, **risk assessment**, and **verification report** as
  distinct terms.
- Never execute an untrusted repository directly on the host; follow the sandbox threat model.
- Preserve raw artefacts and provenance. Experiments require structured configuration, immutable task
  and patch identities, environment identity, seeds, timing, cost, and result metadata.
- Add dependencies only for a concrete use and tests at the appropriate unit/integration boundary.
- Do not expand scope without recording the decision in the decision log and, while unresolved, the
  open-questions register.
- Update the architecture, schema, and relevant operational documentation in the same change whenever
  architecture or public interfaces change.
- Never report inferred, planned, or synthetic values as measured evaluation results.
