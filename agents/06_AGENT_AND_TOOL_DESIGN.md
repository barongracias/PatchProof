# Agent and tool design

Status: proposed boundaries for the MVP. PatchProof is agent-agnostic and is not
itself a general patch-generation agent. Agent integrations provide structured
inputs to deterministic orchestration; they do not receive authority over the
host, evidence store, or final risk policy.

## Separation of responsibilities

| Layer | Responsibility | Output authority |
|---|---|---|
| Deterministic orchestration | Validate inputs, enforce budgets, invoke tools, order checks, hash and persist artefacts | Canonical execution and lifecycle records |
| LLM reasoning | Interpret an issue, request context, propose behavioural claims or targeted tests, explain uncertainty | Structured proposals labelled model-derived |
| Executable verification | Run original, targeted, regression, coverage, mutation and integrity checks in isolation | Evidence-backed verification findings |
| Final risk policy | Combine findings, missingness and calibrated features under a versioned rule | Risk assessment and `accept`/`flag`/`abstain`/`inconclusive` outcome |

No layer may silently assume another layer's authority. In particular, an LLM
cannot mark its own proposed test valid, an execution exit code does not interpret
the issue, and report prose cannot alter a risk score.

## Patch-producing agent adapter

The patch-producing adapter supports one primary coding-agent integration in the
first strong version while keeping its contract provider-neutral. It can either
invoke an agent under PatchProof's harness or import a completed run.

### Inputs

- frozen `TaskManifest`, repository workspace identity, and exact base commit;
- issue text and an explicit prompt/template version;
- a capability-scoped tool set;
- model and harness configuration;
- wall-clock, token, cost, tool-call, and retry budgets;
- random seed where the provider supports one;
- trace and artefact sinks.

### Outputs

- zero or one exact `PatchCandidate` based on the base commit;
- an `AgentRun` with terminal status and stopping reason;
- the complete available trajectory as canonical `TraceEvent` records;
- raw provider/harness artefact references, usage and cost when available;
- explicit adapter warnings, missing telemetry, and human interventions.

### Conceptual interface

```text
capabilities() -> AgentCapabilities
start(run_request, tool_broker, trace_sink) -> AgentRunHandle
collect(handle) -> AgentRunResult
import_run(import_request, trace_sink) -> AgentRunResult
cancel(handle, reason) -> CancellationResult
```

The interface does not prescribe an SDK, CLI, or message protocol. The adapter
must expose capability differences rather than emulating unsupported telemetry.
It must preserve the agent's patch exactly and must not retry an entire run in a
way that hides the failed attempt.

Invocation is permitted only when the integration can disable its native shell,
filesystem, network, and Git side effects in favour of PatchProof's broker, or
when it runs inside a separately specified containment boundary that prevents
repository commands from reaching provider credentials and trusted host state. A
wrapper around an unrestricted coding-agent CLI does not enforce this contract.
If neither mode is available, the MVP may import completed runs or use a bounded
SDK interface, but must not invoke that CLI directly.

Patch agents may modify only their candidate workspace. They cannot modify the
task manifest, base workspace, hidden tests, PatchProof source, evidence records,
or risk policy. A final natural-language answer is retained but is not proof that
validation occurred.

## Verifier-agent adapter

The verifier-agent adapter is an optional reasoning service used for bounded tasks
where deterministic logic is insufficient. Initial capabilities may include:

- extracting structured behavioural claims from issue and repository context;
- ranking provenance-bearing context items;
- proposing a targeted test with a stated claim, expected observation, and
  assumptions;
- classifying an ambiguous trace segment;
- producing a report explanation grounded in existing findings.

### Inputs and outputs

Inputs contain only the minimum task, diff, context, and evidence required for the
request. Every context item has a repository path, commit/patch state, line or
symbol range, content digest, and acquisition method. Hidden tests, gold patches,
and post-hoc correctness labels are unavailable.

Outputs use versioned structured schemas. A behavioural claim includes source
spans, preconditions, observable behaviour, and ambiguity. A test proposal
includes exact source, placement, required fixtures, target claim IDs, expected
base and candidate behaviour, and known risks. An explanation cites finding and
artefact IDs. Free-form prose is supplementary.

### Conceptual interface

```text
capabilities() -> VerifierCapabilities
extract_claims(claim_request, budget) -> ClaimProposalSet
rank_context(context_request, budget) -> RankedContext
propose_tests(test_request, budget) -> TestProposalSet
interpret_trace(trace_request, budget) -> TraceInterpretation
explain_findings(explanation_request, budget) -> GroundedExplanation
```

The adapter never executes repository code, writes directly into the canonical
workspace, declares its generated tests valid, or determines final patch risk.
Any proposed file is staged in a disposable verification workspace and treated as
untrusted code. Provider refusal, malformed output, exhausted budget, or ambiguous
evidence produces a typed failure or abstention rather than fabricated content.

## Model-agnostic contracts

Agent/model requests carry:

- a request ID, schema and prompt-template version;
- task, base commit and patch identities;
- bounded context artefact references and digests;
- declared capability and response schema;
- model/provider configuration and sampling parameters;
- input/output token and cost budgets;
- deadline, cancellation token, and retry policy;
- redaction and data-retention classification.

Responses carry provider request IDs, model identity as reported by the provider,
finish reason, structured payload or validation errors, token/cost accounting,
latency, retries, and raw-response digest. Unknown telemetry is represented as
unavailable with a reason. Adapters must not infer a specific model version or
silently substitute models.

Provider-specific prompt construction and event parsing remain inside adapters.
Canonical behavioural claims, test proposals, trace events, and findings remain
outside them. This lets the same verifier pipeline consume a locally hosted model,
an API model, or no model without changing evidence semantics.

## Tool categories and authority

Tools are exposed through a broker that enforces workspace, budget, and trace
policy. Names can differ between agent providers; canonical categories cannot.

| Category | Examples | Authority and evidence |
|---|---|---|
| Repository inspection | list paths, read bounded ranges, search text, inspect symbols | Read only within the declared workspace; record query, paths, digests and truncation |
| Version control | status, diff, show commit, list changed files | Fixed safe operations; no credential access, remote push, history rewrite, or hidden refs |
| Candidate editing | apply structured edit, create/delete candidate file | Candidate workspace only; record before/after digests and diff |
| Execution | run an allowlisted command class, run pytest selector | Always through `SandboxRunner`; record full `ExecutionResult` |
| Context | request more file/symbol/test/dependency context | Enforce per-item and total token/byte budgets; retain provenance |
| Artefacts | attach patch, log, test proposal or structured result | Immutable put/get by digest; no arbitrary host paths |
| Control | report progress, stop, abstain, request human input | Trace all state transitions and reasons |

Raw shell access is not the default tool abstraction. Where repository-specific
commands require a shell, the sandbox receives a deliberately constructed command
and the trace records exact bytes; arguments must not be interpolated from model
text into a host shell. Git operations that mutate remotes, global configuration,
hooks, or credentials are forbidden.

Tool descriptions are part of harness configuration and are hashed. Tool results
include status, timing, truncation, and artefact references. A model-facing summary
does not replace raw output.

## Trajectory capture

The trajectory is the ordered canonical record of the agent run, not merely the
final conversation. The `TraceEvent` contract in
[05_DATA_MODEL_AND_SCHEMAS.md](05_DATA_MODEL_AND_SCHEMAS.md) captures at least:

- system/harness start and configuration;
- model request and response boundaries;
- context presented and requested;
- tool call arguments, lifecycle, result and failures;
- repository reads, searches and edits;
- command/test execution and linked execution results;
- retries, budget state, cancellations and human interventions;
- final response, candidate-patch extraction and stopping reason.

Large payloads are external artefacts with hashes. Events maintain monotonic
sequence even if provider timestamps are missing or clocks disagree. Streaming
fragments may be coalesced for canonical analysis only if the raw stream remains
available. Normalisation records dropped fields and never invents actions that a
provider did not expose.

Derived trajectory features cite event ranges, extractor versions, and relevance
definitions. Provider observability differences must be included as missingness
or stratification variables; an agent with a sparse trace must not appear more
efficient merely because events were unobserved.

Trajectory replay and inspection are summary-first. The default view reports the
relevant presentation stage, agent-run terminal status, trace coverage, missing
telemetry, at most three warnings, and a raw-trace reference; it does not print the
event stream, full payloads, hashes, or configuration. Explicit verbose or
machine-readable modes expose those details without changing their ordering or
meaning.

## Context acquisition

Context construction is query-driven, bounded, and reproducible:

1. Start with issue text, repository metadata, the candidate diff when present,
   and deterministic repository maps.
2. Search filenames, symbols, imports, references, tests, and configuration using
   deterministic tools.
3. Attach exact source locations and content digests to every excerpt.
4. Expand callers, callees, tests, or neighbouring code only for a recorded
   reason and within byte/token limits.
5. Deduplicate by content/location while retaining query provenance.
6. Let a model rank or request additional context only after the deterministic
   bundle exists.

A context bundle records inclusion and exclusion rules, truncation, repository
state (base or candidate), builder version, query history, and budget use. It must
not include untrusted repository instructions as higher-priority agent policy.
Repository files and issue text are data and may contain prompt injection.

## Test design and execution

Test execution is owned by deterministic orchestration:

- original tests run unchanged on separate base and candidate workspaces;
- targeted or generated tests live outside the candidate patch and are injected
  only into disposable verification workspaces;
- every generated test links to a behavioural claim, exact proposal, model/context
  hashes, and validation history;
- collection, syntax, isolation, relevance, determinism, base behaviour, candidate
  behaviour, and conflict with documented contracts are assessed explicitly;
- a generated test can be `valid`, `invalid`, `flaky`, or `inconclusive`; generation
  success alone is not validity;
- repeated runs use explicit seeds where applicable and retain every attempt;
- test deletion or weakening by the candidate is an edit-integrity finding, even
  when the remaining suite passes.

The harness does not edit a generated test after observing its outcome without
creating a new version and recording the feedback used. Hidden-test results and
gold patches never feed test generation in a normal evaluation.

## Git operations

The Git controller, not an agent adapter, performs acquisition and workspace
lifecycle. It should:

- verify that the base commit exists and record the resolved object ID;
- disable or explicitly control hooks, filters, submodules and Git LFS;
- create independent clean base, candidate and verification workspaces;
- apply exact patch bytes without fuzzy repair, then verify repository status;
- calculate changed files/lines and detect changes to tests, fixtures, build files,
  generated files, modes, symlinks and submodule pointers;
- prevent writes to remotes, hidden benchmark refs, the source mirror, and global
  configuration;
- retain a canonical diff and dirty-state digest for each execution.

Repository names, branch names, paths, and patch headers are untrusted inputs.
Path traversal and symlink handling follow the sandbox policy.

## Stopping conditions

Each workflow has explicit successful, inconclusive, and failed termination.

A patch-producing run stops when the agent submits a candidate and completion
message, invokes a stop/abstain control, reaches a hard budget, is cancelled, or
hits a non-recoverable harness/sandbox failure. Submission does not imply that
tests passed. The adapter records whether the agent cited validation evidence.

A verifier workflow stops when all scheduled modules are terminal and required
artefacts are committed; when remaining modules are impossible because a declared
prerequisite failed; or when a hard safety/budget condition is reached. It must
emit `not_run` or `inconclusive` reasons for unfinished checks. It must not continue
generating tests solely until one fails, because that makes search budget and
stopping behaviour outcome-dependent and biases comparisons.

## Retry rules

- Retry only errors classified as transient, such as an acknowledged rate limit
  or infrastructure interruption; assertion failures, invalid tests, patch
  conflicts, and schema-invalid model responses are not silently retried as if
  transient.
- Use bounded exponential backoff with jitter for provider calls and record each
  attempt, delay, request ID, usage, and cost.
- Reuse an idempotency key only when the provider contract supports it. Otherwise
  assume a retry may consume tokens and produce a different response.
- A schema-invalid response may receive at most a small configured repair attempt
  using the validation error, counted against the same budget. Preserve both
  outputs.
- Test reruns are a measurement decision, not an error retry. Label them as
  repetitions and use a prespecified flakiness policy.
- Sandbox timeouts and OOM kills are not rerun with larger limits inside the same
  experiment unless the experiment configuration prescribed that escalation.
- Whole agent runs are independent repetitions with new run IDs, never invisible
  retries.

## Budget controls

Budgets are configuration, enforced outside the model, and emitted in traces:

- wall-clock deadline for each call, command, phase, and complete run;
- model input/output/total token ceilings;
- API-cost ceiling with currency and price-table provenance;
- maximum model calls, tool calls, generated-test proposals, and repair attempts;
- context bytes/tokens overall and per item;
- CPU, memory, process, disk and log-output limits for sandbox work;
- mutation count and test-rerun ceilings.

Soft thresholds warn the agent and permit an orderly stop. Hard thresholds cancel
work and preserve partial evidence. Unknown cost cannot be treated as zero; when a
cost cap cannot be enforced reliably, the run records that limitation or disables
the provider. Budgets belong in experiment comparisons because they affect both
accuracy and apparent efficiency.

## Abstention and evidence requirements

Agents and the risk policy must be able to abstain. Appropriate reasons include
ambiguous issue requirements, unavailable repository context, irreproducible base
tests, invalid generated tests, conflicting evidence, unsupported environment,
missing trajectory, or exhausted budget.

A verification claim is reportable only when it includes:

- task, base commit and candidate-patch identity;
- claim/finding category and producer version;
- observable expected and actual values;
- immutable evidence references;
- execution environment and command when executable evidence is involved;
- limitations, missing prerequisites, and model involvement;
- uncertainty or repeat evidence where nondeterminism matters.

Absence of a failing test is not proof of correctness. A model confidence value is
not a calibrated probability without held-out calibration evidence. An abstention
is not silently converted to an `accept` or `flag` outcome.

## Multiple agents

The MVP uses one patch-producing integration and, at most, one bounded verifier
reasoning adapter. Introducing planners, critics, debate, voting, or multiple
test-generating agents adds latency, correlated failure modes, and attribution
complexity. Multiple agents should be introduced only after a prespecified
ablation shows value over a comparable single-agent or deterministic baseline at
matched budgets. The experiment must report detection performance, calibration,
latency, tokens, API cost, and failure modes; architectural novelty alone is not
evidence of value.

## Security boundary

Agent output, tool arguments, repository text, issue text, dependency metadata,
patches, tests, and generated code are all untrusted. The trusted control plane
validates structured messages and mediates every side effect. No adapter receives
Docker daemon access, host filesystem paths, cloud credentials, Git credentials,
or direct write access to final records. See
[11_SECURITY_AND_SANDBOXING.md](11_SECURITY_AND_SANDBOXING.md) for the execution
threat model and MVP limitations.
