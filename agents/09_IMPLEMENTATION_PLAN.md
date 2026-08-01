# Implementation Plan

## Planning principles

PatchProof is currently in **Phase 1: repository and deterministic execution foundation**.
This plan advances a single reproducible Python/pytest experiment before adding
product breadth. Each phase has an evidence-based exit criterion; completing files
or demos alone does not complete a phase. The intended cadence is roughly six
phases across four to six focused weekends, with Phase 4 allowed to overlap Phase 3
once the first frozen tasks exist.

The sequencing rules are:

1. establish immutable inputs and deterministic execution before model reasoning;
2. retain raw artefacts and provenance before deriving metrics;
3. validate a small vertical slice before expanding the task corpus;
4. freeze evaluation inputs and analysis policy before held-out results;
5. add integrations or orchestration only in response to measured need;
6. record consequential scope or architecture changes in
   [13_DECISION_LOG.md](13_DECISION_LOG.md) and unresolved choices in
   [12_OPEN_QUESTIONS.md](12_OPEN_QUESTIONS.md).

## Phase 1 — Repository and deterministic execution foundation

**Indicative cadence:** Weekend 1.

**Implementation status (2026-08-01): In progress.** The current increment implements
strict version-1 task and execution records, duplicate-safe YAML/JSON loading,
canonical task hashing, content-addressed owner-only local blob storage, and a
`patchproof task validate` command. It now also implements bounded trusted-tool
process execution; curated public-HTTPS Git acquisition; distinct run-local base and
candidate control repositories; exact non-repairing patch application; deterministic
tracked-entry export into fresh `.git`-free execution trees; a verified local-Docker
configuration and lifecycle; strict bounded pytest JUnit parsing; typed baseline/
candidate execution and retained bounded stdout/stderr prefixes, conditionally
captured JUnit, diff, and export evidence; incremental partial-failure indexes that
link acquisition, materialisation, exports, and completed executions; and doctor
checks for the explicit runtime, Git executable, Docker executable, Unix socket,
and isolated Docker configuration.

The latest foundation slice also removes caller-supplied run hashes from the
production construction path. A strict original-test configuration with no
dedicated host-path or credential fields captures every caller-selectable setting
accepted by that runner; fixed environment and instrumentation behavior is bound
transitively by its runner/source versions. A canonical factory derives
its hash and the wider verification-input hash from validated task/candidate,
caller-asserted clean source, image, policy, and tool-version identities. The
runner strictly revalidates and rederives the bundle against its actual inputs.
A bounded local run store now persists and reloads those exact preimages before
execution and publishes one orderly completed or failed transition after validating
the identity-bearing evidence graph when a durable root is present.

The preceding bounded slice adds exact patch ingestion through a stable descriptor that requests
`O_NOFOLLOW` where available and performs pre/post identity checks, versioned deterministic
candidate identity, and canonical candidate evidence with content-derived logical names. The
source-path argument is not automatically persisted, but caller-supplied `importer_version` is
trusted persisted metadata and must remain free of paths and secrets. This ingestion validates
bounded file/byte identity, while diff syntax and applicability remain later materialisation checks. A thin
injected `VerificationInvocation` now creates only fresh run IDs, preflights the supported command
set before acquisition, composes acquisition with `OriginalTestRunner`, and attempts one terminal
publication for each explicitly classified orderly component outcome. Failed acquisition attempts
and their cleanup disposition are persisted under
a run-bound acquisition-failure wrapper instead of being lost or misclassified as input binding.
Patch rejection, control-workspace materialisation, and unexpected application-boundary failures
also have lifecycle-wide failure kinds. `patchproof run inspect` exposes a typed conservative
seven-stage text/JSON projection; it labels unavailable child semantics, risk policy, and report
state rather than inventing them.

The latest bounded slice gives the local artefact root explicit writable and read-only sessions. A
writable session holds one fail-fast POSIX non-blocking exclusive lock on the validated
root-directory descriptor for its complete lifetime, and every producer boundary asserts that
authority before effects. Read-only sessions require existing layout, create nothing, and remain
lock-free for concurrent inspection. Normal close or process crash/exit releases the kernel lease
after inherited descriptors close; close-on-exec and forked-process use rejection are enforced. This
slice also retains writer authority through complete store, ingestion, run-store, original-test, and
invocation operations, so concurrent close cannot release it mid-effect. Writable use requires
reliable native directory-`flock` semantics on a local filesystem. This slice is measured on macOS;
local Linux remains intended but unmeasured, and network/user-space filesystems are unsupported.
The slice implements the supported one-writer contract without adding a persisted schema, recovery,
shared-writer scheduling, or a same-UID security boundary.

Trusted source/tool collectors, provenance fields absent from injected services, process-crash
recovery, stale-running repair,
shared-writer coordination, migration, retention, discovery indexing, and a
complete transitive artefact inventory remain explicit Q-008 work.

Production acquisition policy and failure handling are covered through a fake Git
runner. Actual-Git integration tests use a separate test-only local repository
provider that production manifests cannot select, and prove control-workspace
isolation, patch handling, traversal rejection, cleanup safety, and acquired-store
stability. Docker lifecycle and configuration verification have adversarial
fake-client coverage, while two real-daemon tests are opt-in and currently skip: no
approved digest-pinned fixture image is locally available and no image is pulled
automatically. A clean-state repeatability run across production HTTPS acquisition,
real Docker execution, and persisted paired evidence has therefore not been
measured. The public end-to-end execution CLI, outer phase/run deadlines
and cancellation finalization, successful-acquisition retention/recovery ownership, host-path-free
durable secondary-cleanup failure evidence, an authorised runtime retry/reaper owner, remaining live
adversarial coverage, and the Phase 1 exit gate remain open; Phase 1 is not complete.

The implemented controls have explicit residual limitations. Output and writable-
tree ceilings are polling-based and can overshoot; Docker is not a complete hostile-
code boundary; daemon resource-feature support is not preflighted; a control-plane
crash has no independent orphan-container reaper; and the acquired object store is
still writable by the host user even though workspace Git commands treat it as
read-only. Pytest JUnit is structured pytest-reported evidence, not an independent
oracle: repository-controlled tests, hooks, and plugins can influence it. Failed
bounded cleanup or unverified container absence can leave an unusable
quarantined/runtime tree for manual handling. The writable-storage field limits the
bind workspace tree; `/tmp` and `/dev/shm` are separate recorded memory-backed
allocations.
Recorded test timing covers the full Docker executor lifecycle rather than an
independently measured container-process interval.

### Objectives

- Turn the scaffold into a small, typed harness for immutable task inputs.
- Acquire a curated repository and apply a candidate patch as inert data in
  trusted disposable workspace handling, then execute repository code only inside
  constrained local Docker.
- Make every execution inspectable and repeatable without invoking a model.

### Deliverables

- Versioned conceptual schemas implemented for `TaskManifest`, `RepositorySpec`,
  `PatchCandidate`, `OriginalTestHarnessConfiguration`,
  `VerificationInputIdentity`, `VerificationRun`, `ExecutionResult`, and
  `TestResult`.
- Bounded local persistence for known-run construction records and one orderly
  `running -> completed|failed` transition, separate from execution orchestration.
- Manifest loader with validation, canonical serialization, hashing, and helpful
  errors.
- Git checkout/worktree service enforcing the curated HTTPS-only acquisition
  policy: no local/SSH/custom-helper origins, prompts, credentials, hooks, filters,
  LFS, or submodules; full commit resolution; time/object/disk bounds; exact patch
  application; and recorded resulting tree state.
- Local Docker runner using trusted prebuilt images pinned by digest and enforcing
  the complete MVP profile in [`11_SECURITY_AND_SANDBOXING.md`](11_SECURITY_AND_SANDBOXING.md):
  non-root user, capability drop, `no-new-privileges`, read-only root, no runtime
  network, no daemon socket or sensitive mounts, minimal environment, CPU/memory/
  swap/PID/nofile/disk/log limits, layered timeouts with process-group cleanup, and
  no-follow size/type/path-validated artefact extraction.
- Baseline and candidate test-command execution with explicit infrastructure,
  timeout, and test-failure outcomes.
- Artefact-directory layout, run metadata, structured logs, and fixture repositories
  covering successful and failed patch application and test execution.
- Adversarial integration fixtures for URL/protocol rejection, traversal and
  symlinks, secret/environment leakage, network denial, fork/process and log
  exhaustion, timeout/OOM cleanup, Docker-socket absence, and unsafe artefact
  extraction.
- Unit and integration tests plus an updated `patchproof doctor` that checks the
  actual prerequisites of this phase.

### Dependencies

- Accepted schemas, verification-run lifecycle, security policy, and local Docker
  availability.
- A deliberately tiny set of redistributable fixture repositories; benchmark task
  selection is not required yet. Local fixtures enter through a test-only provider
  that external manifests cannot select; production acquisition remains
  HTTPS-only.

### Risks

- Treating Docker as a complete hostile-code boundary.
- Dependency installation or network access making runs non-reproducible.
- Conflating repository test failures with checkout, harness, or resource failures.
- Building a general workflow framework before one vertical slice works.

### Exit criteria

- The same frozen fixture task and candidate patch can be run twice from a clean
  state with matching input hashes, environment identity, commands, and classified
  outcomes.
- The base and candidate are tested in distinct, auditable states; exact bounded
  stdout/stderr prefixes with total-byte/truncation metadata, exact bounded JUnit
  when capture succeeds, and structured metadata are retained.
- Patch-application, timeout, baseline-failure, candidate-failure, and success paths
  have automated tests.
- Every mandatory Phase 1 sandbox control is either enforced and covered by an
  adversarial integration test or causes an explicit unsupported/capability-failure
  outcome; a warning alone cannot satisfy a mandatory control.
- Security limitations are visible in the CLI and documentation.

### Explicitly deferred

- Repository-authored Dockerfiles/dependency builds, authenticated/private Git
  acquisition, real coding-agent calls, generated tests, mutation testing,
  aggregate risk scores, managed cloud execution, and GitHub integration.

## Phase 2 — Agent adapter and trace capture

**Indicative cadence:** Weekend 2.

### Objectives

- Integrate one primary patch-producing agent without coupling core records to its
  provider format.
- Capture a complete agent run and normalize its trajectory without attempting
  sophisticated trajectory scoring.
- Enforce budgets and evidence-based terminal states at the harness boundary.

### Deliverables

- Minimal model-agnostic patch-agent adapter and one provider/CLI implementation
  selected through the decision in `12_OPEN_QUESTIONS.md`.
- `AgentRun` and append-only `TraceEvent` persistence with timestamps, sequence
  numbers, tool inputs/outputs or artefact references, usage metadata, and provider
  payload retention where permitted.
- Tool categories for repository reads/searches, Git operations, edits, test and
  shell execution, model calls, and terminal status.
- Time, token, tool-call, retry, and cost budgets with structured `complete`,
  `incomplete`, `failed`, and `abstained` outcomes.
- Trace normalizer with unknown-event preservation and schema-version migration
  tests.
- Summary-first replay/inspection command that can inspect an agent run without
  rerunning it: default output shows terminal status, trace coverage, missing
  telemetry, at most three warnings, and a raw-trace reference; full events
  require an explicit verbose or machine-readable mode.

### Dependencies

- Phase 1 task identity, sandbox execution, artefact layout, and hashing.
- A decision on the primary integration boundary and permission to use any required
  external model service; offline fixtures remain mandatory for tests.

### Risks

- Provider-specific concepts leaking into the core schema.
- Missing streamed or failed events creating a falsely complete trajectory.
- Secrets or sensitive prompts entering logs.
- An unrestricted agent CLI bypassing the tool broker or exposing provider
  credentials to repository commands.
- Retry logic hiding failed attempts or inflating cost unpredictably.

### Exit criteria

- One fixture task produces a candidate patch and an auditable normalized
  trajectory through the adapter, while automated tests use recorded/offline data.
- Provider-specific raw events can be traced to normalized events without losing
  order, failure, usage, or terminal-state information.
- A run stopped by each budget class retains a usable partial trace and does not
  claim completion.
- The selected invocation mode passes a conformance test showing that native side
  effects are brokered or separately contained and repository commands cannot read
  provider credentials; otherwise the integration remains import-only.

### Explicitly deferred

- Multiple patch-agent providers, verifier-agent swarms, automatic repair,
  trajectory-quality models, and claims of agent performance.

## Phase 3 — Candidate patch corpus

**Indicative cadence:** Weekend 3, with curation continuing in parallel with early
Phase 4 work.

### Objectives

- Build the frozen, licensed, provenance-rich corpus needed for a valid experiment.
- Represent correct, plausible incorrect, regression-inducing, and edit-integrity
  cases without exposing gold artefacts to the verifier.
- Establish independent labels and split policy before evaluation.

### Deliverables

- A curated Python/pytest task subset, expected to target roughly 20–50 tasks for
  the strong version; the exact subset remains an open decision.
- Versioned SWE-bench-style manifests pinning repository URL, base commit, issue,
  setup/test commands, environment, and oracle references.
- Candidate patches from the primary agent's complete runs and, where licensing and
  provenance permit, known-correct, human, or controlled-transformation sources.
- Frozen hidden correctness/regression oracle in a location unavailable to patch
  producers and verifier context construction.
- Multi-label failure annotations using
  [08_FAILURE_TAXONOMY.md](08_FAILURE_TAXONOMY.md), plus adjudication guidance and
  `correct`/`incorrect`/`indeterminate` final labels.
- Task/repository-aware development and held-out split manifests, duplication
  checks, and dataset cards covering licenses and redistribution constraints.

### Dependencies

- Phase 1 reproducible execution and Phase 2 run provenance.
- Decisions on task subset, redistribution, labels, oracle access, and repeated-run
  counts.

### Risks

- Selection bias toward easy-to-containerize or well-tested tasks.
- Benchmark gold leakage, model pretraining exposure, and related issues crossing
  splits.
- Incorrect or incomplete hidden oracles and insufficient incorrect-patch diversity.
- License terms preventing redistribution of repositories, patches, or tests.

### Exit criteria

- Every included task reproduces at its base commit under the declared policy and
  has an immutable manifest, environment identity, oracle version, and provenance.
- Every candidate applies to the pinned base and has a patch hash, source, label or
  explicit pending-adjudication state, and retained execution evidence.
- Development/held-out boundaries and gold-data access controls are tested.
- The analysis set is frozen at the task count selected through the open-question
  process; excluded tasks and reasons are retained.

### Explicitly deferred

- Broad language/framework coverage, uncurated benchmark-scale ingestion, learned
  labels, public redistribution before legal review, and claims of representativeness
  beyond the selected corpus.

## Phase 4 — Verification engine

**Indicative cadence:** Weekends 3–4.

### Objectives

- Produce evidence-backed verification findings using deterministic checks first.
- Add the smallest issue-conditioned model component that improves coverage while
  keeping executable evidence authoritative.
- Generate a transparent, abstention-capable risk assessment and static report.

### Deliverables

- Versioned verification-module interface and finding schema with claim, severity,
  confidence, evidence artefacts, provenance, and applicability.
- Deterministic modules for patch/edit integrity, original/baseline tests, changed-
  file scope, focused regression execution, changed-line coverage, and environment
  classification.
- Behavioural-claim extraction with source spans and uncertainty, plus a verifier-
  agent adapter isolated from orchestration and policy.
- Issue-conditioned test selection/generation, validation, isolation, flake handling,
  and explicit invalid-test outcomes.
- Targeted mutation testing behind an optional module, with operator/version,
  equivalent-mutant, timeout, and applicability records.
- Fixed, inspectable risk aggregation policy that preserves conflicting/missing
  evidence and can abstain.
- Static Markdown report first, using the seven-stage progressive-disclosure
  contract and fixtures for all policy outcomes plus partial failure; optional
  HTML remains a pure offline renderer chosen through the open-question process.

### Dependencies

- Reproducible runner from Phase 1 and at least a development slice from Phase 3.
- Decisions on generated-test validation, mutation library, risk aggregation, and
  report format.

### Risks

- Generated tests asserting invented requirements.
- Mutation score rewarding invalid or irrelevant mutants.
- A single model judgment being laundered into an overprecise risk score.
- Excessive latency from running every module regardless of applicability.

### Exit criteria

- A development task produces a report whose every material conclusion links to a
  command result, diff fact, claim source, or validated test artefact.
- Report fixtures prove summary-to-raw-evidence reachability and preserve outcome,
  stage statuses, reason ordering, evidence links, and report identity across
  Markdown and any enabled static-HTML renderer.
- Known infrastructure failures and invalid/flaky tests cannot become patch-failure
  findings under automated tests.
- Deterministic-only mode works without credentials; model-dependent modules expose
  prompts or hashes, usage, cost where available, seed/configuration, and abstention.
- A known-correct and several known-incorrect development candidates exercise
  `accept`, `flag`, `abstain`, and `inconclusive` paths without using held-out
  oracle data.

### Explicitly deferred

- Learned risk models, multi-agent verifier teams, automatic patch repair, broad
  mutation operators, and web dashboards.

## Phase 5 — Evaluation and ablations

**Indicative cadence:** Weekend 5.

### Objectives

- Execute the frozen evaluation programme in
  [07_EVALUATION_STRATEGY.md](07_EVALUATION_STRATEGY.md).
- Quantify verifier quality, uncertainty, latency, token/API usage, compute, and
  failure modes without tuning on held-out outcomes.
- Determine which model-dependent and trajectory components justify their cost.

### Deliverables

- Versioned experiment configurations, run manifest, resumable orchestrator, and
  immutable result bundles.
- Original-tests-only, deterministic-check, self-assessment, budget-matched review,
  and issue-conditioned-test baselines where feasible.
- Predeclared ablations for strengthened tests, mutation, context, edit integrity,
  trajectory evidence, and any retry or multi-agent proposal.
- Task-level paired analysis, paired bootstrap confidence intervals, repeated-run
  analysis, calibration plots, cost/latency breakdown, and per-task error analysis.
- Reproducible benchmark-result tables generated from retained records, with all
  indeterminate, failed, and excluded runs accounted for.
- Threats-to-validity and benchmark-leakage audit.

### Dependencies

- Frozen corpus and held-out split from Phase 3; stable verifier policy and report
  schema from Phase 4.
- Recorded price assumptions if API cost is estimated and sufficient budget for
  predeclared repeated runs.

### Risks

- Sample size yielding wide uncertainty, especially for calibration and rare
  failure classes.
- Rerun selection, threshold tuning, or task exclusion after observing results.
- Treating multiple patches/runs from one task as independent samples.
- Missing provider cost/token fields or nondeterministic infrastructure.

### Exit criteria

- A clean command can rebuild every published aggregate from a frozen run manifest
  and raw/derived artefacts.
- Primary paired estimates report confidence intervals and task-level denominators;
  task variance and within-task stochastic variance are not conflated.
- All planned runs are present or have an explicit, classified terminal state; no
  unsupported performance or cost claim remains in the report.
- Ablation evidence determines whether optional model, trajectory, retry, or multi-
  agent components remain in the strong version.

### Explicitly deferred

- Training a learned risk model on an underpowered corpus, leaderboard optimization,
  broad causal claims, and generalization claims outside Python/pytest tasks.

## Phase 6 — Product workflow and external pilot

**Indicative cadence:** Weekend 6 and a separately scheduled, consented pilot.

### Objectives

- Make the evaluated verifier usable by maintainers without changing its evidence
  or reproducibility guarantees.
- Collect real workflow feedback and product metrics on a deliberately narrow pilot.
- Package a credible open-source demonstration and technical report.

### Deliverables

- Stable CLI workflow from task/candidate inputs to artefact bundle and static
  report, including one-line stage progress, a concise outcome summary, actionable
  errors, opt-in detail, and machine-readable exit policy.
- Reproducible demo using redistributable fixtures rather than hidden benchmark
  oracle material.
- Optional GitHub Action in manual or non-blocking advisory mode, only after its
  timing and secret/isolation model are decided.
- Pilot protocol covering consent, repository handling, pre/post reviewer decisions,
  active review time, finding adjudication, false alarms, and qualitative feedback.
- Open-source repository documentation, benchmark results with provenance,
  technical report, CLI, and—if the decision gate is met—GitHub Action.
- Backlog and architecture update based on measured pilot evidence.

### Dependencies

- Phase 5 frozen results and a chosen decision threshold/abstention policy.
- Licensing, privacy, retention, GitHub Action, and dataset-distribution decisions.
- At least one willing external maintainer/team and a way to avoid exposing secrets
  to untrusted execution.

### Risks

- Advisory findings being mistaken for authoritative security/correctness approval.
- Pilot repositories or traces containing proprietary code, personal data, or
  credentials.
- Product polish obscuring experimental limitations or changing the evaluated
  configuration.
- Review-time or acceptance metrics being interpreted as correctness improvements.

### Exit criteria

- A new user can run the documented local demo and obtain a report with traceable
  evidence and no hidden manual step.
- A new user can navigate the seven stages without reading raw logs, while
  material adverse, missing, and conflicting evidence remains visible in the
  summary and reachable through accessible offline links.
- Published benchmark claims link to reproducible configurations and clearly state
  uncertainty, task population, exclusions, and threats to validity.
- Pilot feedback and product metrics, if collected, have explicit denominators and
  are separated from benchmark correctness metrics.
- Any GitHub integration is advisory by default and does not expose secrets to
  candidate code.

### Explicitly deferred

- Blocking merge gates without validated operating characteristics, React or other
  bespoke frontends, automatic repair, enterprise multi-tenancy, managed databases,
  and production cloud orchestration.

## Initial backlog

Priority indicates necessity for the stated experiment and portfolio goals, not
implementation order within a phase. Each item should become a small issue with an
owner, acceptance criteria, and links to the decision or schema it affects.

### P0 — Required for a valid experiment

- [ ] Validate and canonically hash task, repository, candidate-patch, agent-run,
  verification-run, execution, test, trace-event, finding, report, risk, and
  experiment records with immutable task-revision identity.
- [ ] Enforce curated HTTPS Git acquisition, pin the full repository base commit
  and trusted prebuilt environment image, verify clean checkout, and apply exact
  patch bytes without executing repository code.
- [ ] Implement the complete constrained local Docker control profile and typed
  infrastructure outcomes required by the security document, with adversarial
  integration tests for every mandatory boundary.
- [ ] Reproduce the base before attributing candidate failures; retain commands,
  exit codes, stdout/stderr, duration, and artefact hashes.
- [ ] Build a deterministic original-test and candidate-test vertical slice with
  fixture repositories and automated integration tests.
- [ ] Implement one patch-agent adapter with complete raw and normalized trace
  capture, explicit terminal status, budgets, retries, usage, and cost metadata.
- [ ] Curate and freeze the selected task/candidate corpus, hidden oracle,
  adjudication policy, failure labels, provenance, licenses, and task-level splits.
- [ ] Prevent verifier access to hidden tests, gold patches, and held-out labels;
  test the boundary and audit context provenance.
- [ ] Implement deterministic edit-integrity, patch-scope, baseline/regression,
  changed-line coverage, and environment-classification findings.
- [ ] Implement source-linked behavioural claims and a generated/selected-test
  validation policy with invalid, flaky, and abstained outcomes.
- [ ] Define an inspectable risk policy and report where every conclusion links to
  retained evidence; do not train a risk model.
- [ ] Provide versioned, resumable experiment orchestration with seeds, immutable
  configurations, all terminal outcomes, and no best-run selection.
- [ ] Implement the baseline, paired task-level analysis, repeated-run uncertainty,
  bootstrap intervals, calibration, cost/latency, and leakage checks required by
  the evaluation strategy.
- [ ] Make documented install, format, lint, type-check, unit-test, integration-test,
  demo, and result-rebuild commands work from a clean environment.

### P1 — Required for a strong portfolio project

- [ ] Add targeted mutation testing with versioned operators and equivalent/invalid
  mutant handling after deterministic verification is stable.
- [ ] Compute normalized trajectory metrics and failure-taxonomy annotations with
  links back to raw events.
- [ ] Run predeclared feature, context, trajectory, retry, and model-component
  ablations and retain components only when evidence justifies them.
- [ ] Generate polished static HTML as a view over the same machine-readable report,
  if Markdown alone fails the report-format decision criteria.
- [ ] Provide a reproducible public demo and dataset cards that respect licenses and
  do not reveal held-out evaluation material.
- [ ] Publish a technical report with per-task results, measured uncertainty,
  failure analysis, resource use, limitations, and no unsupported claims.
- [ ] Add an advisory GitHub Action after isolation, timing, permissions, and secret
  handling have passed their decision gate.
- [ ] Conduct a small consented external pilot and report reviewer impact, review
  time, interventions, false alarms, and accepted findings separately from accuracy.
- [ ] Add CI for the supported Python version, documentation links, schema fixtures,
  deterministic tests, and a safe subset of integration tests.

### P2 — Useful extensions

- [ ] Add a second patch-agent adapter to test interface portability.
- [ ] Compare alternative mutation engines or context-retrieval strategies.
- [ ] Add richer trace visualization and report-to-raw-event navigation.
- [ ] Add Cloud Run Jobs or another managed batch backend only after local resource,
  isolation, queueing, or collaboration measurements justify it.
- [ ] Add optional SQLite indexing for querying local artefact metadata while files
  remain the provenance source of truth.
- [ ] Expand task diversity within Python and pytest, including newer/private tasks
  where consent and redistribution rules allow aggregate reporting.
- [ ] Explore learned calibration or risk aggregation only after enough independent,
  representative labels exist and a fixed-rule baseline is established.
- [ ] Explore stronger isolation such as microVMs or dedicated ephemeral runners.
- [ ] Add another report renderer or CI provider integration without changing core
  verification records.

### Not currently planned

- Multi-language or broad test-framework support in the MVP.
- A generic chatbot, generic code-review UI, or broad autonomous software engineer.
- Automatic patch generation or repair as part of the first verifier MVP.
- A large multi-agent architecture without a predeclared ablation demonstrating
  benefit over a simpler procedure.
- React or another bespoke frontend before the core experiment and static report
  work.
- Kubernetes, enterprise multi-tenancy, or a managed database.
- A learned risk model before reliable features, enough independent labels, and a
  leakage-safe evaluation design exist.
- Unsupervised execution of arbitrary hostile code under the claim that Docker is a
  complete security boundary.

## Plan maintenance

At each phase boundary, record actual evidence against exit criteria, move rather
than erase deferred work, update dependencies and threats, and add an ADR for any
consequential change. Do not mark benchmark or pilot deliverables complete merely
because the code path ran once; completion requires retained, reproducible evidence.
