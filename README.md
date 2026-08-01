# PatchProof

PatchProof is an agent-agnostic verification and evaluation layer for coding-agent patches. It is
designed to reproduce a repository at a known base commit, apply a candidate patch, gather executable
evidence beyond the visible test suite, analyse an optional trajectory, and produce a
verification report with a calibrated patch-risk assessment.

> **Status:** Phase 1 deterministic-foundation work is in progress. Versioned task and execution
> records, safe manifest loading, canonical hashing, content-addressed local blobs, curated HTTPS Git
> acquisition, isolated exact patch application, tracked-content execution export, constrained
> local-Docker orchestration, bounded pytest JUnit parsing, and a typed baseline/candidate evidence
> path are implemented. Canonical run construction records can also be durably created, reloaded,
> and committed once to an orderly completed or failed state through a local known-run store. Exact
> local patch ingestion creates deterministic candidate identities and canonical records without
> automatically persisting the supplied source-path argument. Caller-supplied `importer_version` is
> trusted persisted metadata and must remain free of paths and secrets. An injected invocation
> service now connects durable start, acquisition, original tests, and
> orderly finalisation. A run-bound acquisition-failure wrapper roots failed attempts, while
> `patchproof run inspect` renders a conservative seven-stage lifecycle summary. Local artefact
> handles have explicit writable/read-only modes: a writable session holds one fail-fast exclusive
> POSIX root lease for its lifetime, while read-only inspection never creates layout or takes that
> lease. Effectful operations retain that authority through completion, so concurrent close cannot
> release it mid-publication. The production acquisition path is covered with a fake Git runner;
> real-Git workspace integration uses a test-only local provider, and Docker lifecycle tests use an
> adversarial fake client. The opt-in live-Docker tests have not run because no approved
> digest-pinned fixture image is locally available, so Phase 1 and its repeatability/adversarial gate
> remain open. The production execution composition and public `verify` command are not exposed:
> reviewed policy/settings, trusted source/tool collection, outer deadlines and
> cancellation, stale-running repair, runtime retention/recovery, host-path-free durable
> secondary-cleanup failure
> evidence, and an authorised runtime retry/reaper owner remain incomplete. Agent integrations,
> broader verification modules, risk scoring, reporting, and
> benchmark evaluation are not implemented. **No benchmark results exist yet.** This repository
> makes no performance or correctness claims.

## Intended workflow

1. **Inputs.** Validate the task, candidate patch, and optional agent-run provenance.
2. **Prepare.** Acquire the exact base, materialise isolated states, and freeze execution inputs.
3. **Baseline.** Run declared tests against fresh base exports and retain bounded evidence.
4. **Candidate.** Apply the exact patch and run the same tests against fresh candidate exports.
5. **Verification.** Add configured deterministic and, later, model-assisted checks.
6. **Assessment.** Aggregate available findings under a versioned policy that may abstain.
7. **Report.** Render a concise static summary with opt-in links to detailed evidence.

The current internal vertical slice can safely ingest exact local patch bytes, acquire and
materialise a pinned base, apply the exact candidate patch, export a fresh `.git`-free tracked tree
for each declared pytest command, and record
baseline/candidate Docker and JUnit evidence. It can persist the canonical start bundle before
execution and one orderly terminal record afterward. Its injected invocation service validates
commands before acquisition, roots failed acquisition attempts, preserves typed patch/workspace/
runner failures, and validates the identity-bearing evidence graph when a batch, partial-attempt, or
acquisition-failure root is present. It does not yet resume after a process crash, repair
stale running records, support shared writers, or provide a complete transitive artefact
inventory. There is not yet a public end-to-end execution CLI for that path, and no live Docker
execution has been measured in the current repository state. The implementation does not decide
whether a patch is correct.

Local ingestion establishes the filesystem identity and bounded exact bytes of the submitted file;
it does not parse unified-diff syntax or prove applicability. Exact materialisation performs that
later validation without repairing the patch.

## Scope and non-goals

The first version targets Python repositories, pytest, local Docker, a CLI, static Markdown or HTML
reports, roughly 20–50 carefully selected SWE-bench-style tasks, and one primary coding-agent
integration. It prioritises deterministic verification and measurable experiments.

PatchProof is not a generic chatbot, broad autonomous software engineer, generic code-review UI,
automatic patch-repair system, large multi-agent framework, or learned risk model. A web frontend,
Kubernetes, multi-language support, and cloud execution are deferred.

## Architecture at a glance

The pipeline separates task ingestion, repository lifecycle, sandbox execution, context and claim
construction, verification modules, trace analysis, risk policy, reporting, and experiment
orchestration. The task, repository-lifecycle, tracked-export, Docker, and original-pytest evidence
slice now exists; the later verification and product layers remain planned. Deterministic components
own execution and evidence; model adapters may propose claims or tests but cannot declare executable
outcomes. See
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
local daemon. Docker is the execution boundary for repository code, but it is not a complete hostile-
code boundary; use trusted fixtures until the documented Phase 1 adversarial gate is closed.

```bash
uv sync --extra dev
uv run patchproof doctor
uv run patchproof task validate path/to/task.yaml
uv run patchproof run inspect VERIFICATION_RUN_ID
```

`run inspect` is intentionally summary-first: store loading structurally validates the reachable
evidence graph, but the projection does not expose or interpret child-result semantics. It shows the
seven stages, clearly marks later verification/assessment/report work as `not_run`, and leaves
child-result adverse, missing, and conflicting counts unknown rather than inventing a verdict.
Capability limitations are counted only from explicit run warnings. Add `--json` for one typed
summary object. Failures use a stable one-line error envelope with exactly `ok` (`false`),
`error_code`, and `error`; the error-code literals `run_not_found`, `invalid_request`, and
`inspection_failed` map to exit statuses `1`, `2`, and `3` respectively.

Configuration uses `PATCHPROOF_`-prefixed environment variables. PatchProof never auto-loads a
working-directory `.env`, because the current directory may be an untrusted task checkout. To use a
reviewed local file, copy `.env.example` to `.env` and pass it explicitly:

```bash
uv run patchproof doctor --env-file .env
```

Never commit credentials. The default artefact directory is the owner-only per-user path
`~/.patchproof/artifacts`; explicit alternatives must also pass ownership, permission, type, and
symlink checks. Local writers fail fast when another writer owns the same root; `run inspect` uses a
non-waiting read-only handle and fails closed if publication is transient or integrity is uncertain.
This coordination is not recovery or protection from a malicious same-UID process. Writable roots
require reliable native directory-`flock` semantics on a local
filesystem. This slice is measured on macOS; local Linux remains intended but unmeasured, and
network/user-space filesystems are unsupported. The runtime directory must be a real owner-only
`0700` directory.
The Docker client uses only an explicitly configured local Unix socket and an explicit empty
owner-only configuration
directory; it does not inherit host Docker, proxy, or credential configuration and never pulls an
image. Configure
`PATCHPROOF_DOCKER_EXECUTABLE`, `PATCHPROOF_DOCKER_SOCKET`, and `PATCHPROOF_GIT_EXECUTABLE` with
absolute, direct paths when platform defaults are absent or resolve through symlinks.
Persistent artefact and disposable runtime roots must be disjoint; neither may contain the other.

Execution images must already exist locally under a named `sha256` digest reference. The opt-in
daemon tests also require explicit `PP_LIVE_DOCKER_IMAGE`, `PP_LIVE_DOCKER_EXECUTABLE`, and
`PP_LIVE_DOCKER_SOCKET` values; without them they skip and do not constitute live-Docker evidence.
The writable-storage limit scopes the exported workspace tree; `/tmp` and `/dev/shm`
are separately recorded memory-backed allocations. If owned-container absence
cannot be confirmed, PatchProof retains the execution tree as an unusable
owner-only quarantine instead of unlinking a possible live bind mount.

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

- Close Phase 1 with a locally available pinned fixture image, measured live-Docker adversarial and
  repeatability runs, production-HTTPS integration evidence, and the remaining public orchestration
  and security gates, including crash/recovery policy for durable runs.
- Add one patch-producing agent adapter with a normalised, loss-aware trajectory format.
- Curate a provenance-complete candidate patch corpus.
- Add edit-integrity, regression, strengthened-test, mutation, and trace verification modules.
- Evaluate baselines and ablations with task-paired uncertainty estimates.
- Pilot the CLI and static report workflow before a GitHub Action.

The phased plan is in [`agents/09_IMPLEMENTATION_PLAN.md`](agents/09_IMPLEMENTATION_PLAN.md). Coding
agents and contributors should begin with [`AGENTS.md`](AGENTS.md).
