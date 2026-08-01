# 10 — Engineering standards

These are binding defaults for implementation. Deviations require a concrete reason and a recorded
decision in [`13_DECISION_LOG.md`](13_DECISION_LOG.md). Security-specific execution rules live in
[`11_SECURITY_AND_SANDBOXING.md`](11_SECURITY_AND_SANDBOXING.md).

## Toolchain

| Concern | Default | Policy |
| --- | --- | --- |
| Runtime | Python 3.12 minimum | Keep source compatible with 3.12; pin the exact interpreter and image in experiment metadata. |
| Environment and lockfile | `uv` | Commit `uv.lock` once dependencies are resolved; use `uv sync --frozen` in CI and experiments. |
| Packaging | `pyproject.toml`, `src/` layout | Do not rely on the repository root being importable. |
| Runtime models | Pydantic v2 | Use at trust, persistence, configuration, and adapter boundaries. |
| Internal records | frozen dataclasses where useful | Prefer plain typed values when runtime validation adds no value. |
| CLI | Typer | Keep commands thin; business logic must remain callable without a CLI process. |
| Tests | pytest and pytest-cov | Unit tests by default; integration tests for Git, subprocess, Docker, and persistence boundaries. |
| Lint and format | Ruff | One formatter and one lint configuration in `pyproject.toml`. |
| Static typing | mypy in strict mode | Type public and internal functions; isolate unavoidable untyped integrations. |
| Logging | standard-library structured logging initially | Emit stable event names and key/value context; consider `structlog` only when needed. |

Dependencies are not aspirations. Add one only when an implemented use cannot be served clearly by
the standard library or existing dependencies. Record consequential runtime additions.

## Package structure and boundaries

- Put importable code under `src/patchproof/`; tests must exercise the installed package.
- Mirror the architecture boundaries rather than creating generic `utils` or `common` modules.
- Keep domain logic independent of Typer, Docker clients, provider SDKs, and rendering libraries.
- Define narrow protocols at integration seams. Provider-specific payloads stop at their adapter.
- Avoid import cycles and global mutable registries. Pass configuration and clocks explicitly where
  determinism or testability matters.
- Expose the smallest stable public surface; early modules may remain internal until their contract is
  exercised by more than one consumer.

## Local artefact-store sessions

- Every `LocalArtifactStore` construction declares `writable=True` or `writable=False`; do not infer
  authority from which method a caller later invokes.
- Context-manage writable handles. They hold the root-exclusive process lease for their full
  lifetime, and every producer or lifecycle mutation must borrow live writer authority through the
  complete effectful boundary. `close()` must wait and never release authority mid-operation.
- Use read-only handles only for known-existing layout. They must not create directories or blobs,
  acquire the writer lease, or block concurrent inspection.
- Treat the lease as fail-fast single-writer coordination only. Do not delete a supposed stale lock,
  infer safety from PID or age, share it across a fork, or present it as recovery or same-UID
  authentication.
- Use writable roots only on reliable local filesystems with native directory-`flock` semantics.
  Treat network and user-space locking as unsupported. Keep local Linux unmeasured until its full
  coordination suite has actually run.

## Types and data validation

All functions have parameter and return annotations. Use precise types, enums for closed vocabularies,
and `Path` for local paths. Avoid `Any`; when an external boundary forces it, validate immediately and
contain it in the adapter.

Use Pydantic for versioned manifests, persisted records, settings, and untrusted adapter inputs. Use
dataclasses for small in-memory values with no coercion or serialisation contract. A schema must not
silently discard unknown fields unless forward-compatibility policy explicitly allows it. Timestamps
are timezone-aware UTC; durations use integer milliseconds unless a schema documents otherwise.

## Testing

- Tests describe observable behaviour and failure semantics, not implementation details.
- Unit tests must be deterministic, isolated, and fast. Use temporary directories and injected fakes.
- Mark integration tests that require Git, Docker, network, or substantial fixtures; never make a unit
  test depend on the developer's machine state.
- Every bug fix includes a failing regression test when practical.
- Test success and failure paths for subprocesses, timeouts, invalid schemas, partial artefacts, and
  interrupted runs.
- Generated verification tests are data from an untrusted producer, not repository unit tests; they
  run only in the sandbox and retain provenance.
- Coverage is a diagnostic, not proof of correctness. Do not weaken assertions or exclude meaningful
  code merely to raise a percentage.

## Formatting, linting, and typing

Run before review:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src tests
uv run pytest --cov=patchproof --cov-report=term-missing
```

Keep the configured line length at 100. Prefer readable local suppression with an explanation over
disabling a rule globally. Formatting is mechanical; do not mix a repository-wide reformat with a
behavioural change.

## Logging and errors

Log structured events with task ID, patch hash, run ID, phase, attempt, elapsed time, and relevant
artefact references. Never log secrets, complete environment dumps, or unbounded untrusted output.
Keep human display separate from machine-readable records.

Use domain-specific exceptions at boundaries and retain the original cause. Distinguish invalid input,
environment/setup failure, timeout/resource failure, tool failure, patch/test failure, and internal
error. Never convert an environment failure into evidence that a candidate patch is incorrect.
Partial runs must end in an explicit state and keep the evidence safely written so far.

## Configuration and secrets

Configuration comes from explicitly named versioned files, CLI overrides, and `PATCHPROOF_`
environment variables with a documented precedence order. Never auto-discover `.env` or another
control-plane config from the process working directory or a task checkout. Reject unknown names in
the reserved `PATCHPROOF_` namespace. Validate at startup and persist a redacted effective
configuration or its canonical hash with every experiment. No important experiment setting may exist
only as an implicit default.

Keep secrets out of source, task containers, reports, logs, fixture snapshots, and recorded prompts.
`.env` is for explicit local development use only and is ignored; passing `--env-file` is a deliberate
trust decision. Experiments record credential provider identity when relevant, never the credential
value.

## Subprocesses and Docker

- Invoke subprocesses with argument arrays and `shell=False`; never interpolate untrusted text into a
  shell command.
- For task or other untrusted subprocesses, set explicit working directories, minimal environment
  variables, hard output-size limits, timeouts, and process-group cleanup. Trusted `doctor` probes may
  retain the minimal host variables needed to find local tools, but still use an explicit working
  directory, short timeout, and bounded displayed output.
- Capture exit code, timestamps, duration, bounded stdout/stderr artefacts, command identity, and the
  execution environment. Redact before presentation without destroying the access-controlled raw log.
- Pin Docker images by immutable digest for measured experiments. Record Dockerfile, build inputs, and
  resulting image digest.
- Apply the resource, network, mount, privilege, and secret controls in the security document. Docker
  is not assumed to be a complete hostile-code boundary.

## Reproducible experiments and provenance

Every measured result must be derivable from a versioned experiment configuration and immutable
identities for the task, base commit, candidate patch, code revision, environment image, harness,
model, prompt, and verifier policy. Record seeds, attempt number, timestamps, durations, token usage,
API cost when available, test commands, exit codes, and artefact hashes.

Never overwrite raw results. Write to a unique run directory, use atomic finalisation, and separate raw
artefacts from derived tables and reports. Derived data records input hashes and transformation
versions. Failed and abstained runs remain in the dataset; silently retrying or dropping them biases
evaluation.

## Documentation and data

Update architecture, data schemas, CLI help, examples, and agent guidance in the same change that
changes their behaviour. Mark proposed components as proposed. Claims in reports and READMEs must link
to measured artefacts or be labelled hypotheses.

Repository snapshots, patches, issues, agent traces, and generated tests require source, retrieval
time, licence/redistribution status, and content hash. Do not commit large or restricted datasets;
manifests should point to reproducible acquisition steps.

## Commit hygiene

Make cohesive commits with imperative messages. Keep generated artefacts, local environments, secrets,
and unrelated formatting out of commits. Explain schema migrations and changed experiment semantics in
the commit and decision log. Do not rewrite shared history, bypass checks, or alter tests to conceal a
failure.
