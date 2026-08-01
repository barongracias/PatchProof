# Product Scope

## Scope statement

PatchProof's first strong version is a local-first, Python- and pytest-focused verification and evaluation harness for coding-agent candidate patches. Given a task, repository URL, immutable base commit, candidate patch, and optional agent run with trajectory, it should reproduce the repository in constrained local Docker execution, collect deterministic evidence, run bounded issue-conditioned verification, and produce a static evidence-backed verification report with a transparent risk assessment.

The current phase is **Phase 1: repository and deterministic execution foundation**. Immutable task
inputs and local artefact primitives are implemented alongside curated public-HTTPS Git acquisition,
isolated exact patch application, deterministic tracked-entry export into fresh `.git`-free trees,
constrained local-Docker lifecycle orchestration, bounded pytest JUnit parsing, and a typed retained
baseline/candidate evidence path. A bounded local store now persists and reloads canonical run
construction records and one orderly completed or failed transition for a known run ID. Safe local
patch ingestion derives a versioned candidate identity and canonical candidate record from exact
bytes, and an injected application service composes fresh durable starts with acquisition and
original tests. Orderly acquisition failures now retain a run-bound acquisition-failure
wrapper/root. Local artefact handles explicitly select writable or read-only mode; a writable
session holds one fail-fast root-exclusive POSIX lease, while read-only sessions require existing
layout and remain lock-free. A read-only `patchproof run inspect` command
projects durable state into the seven presentation stages while explicitly leaving child-result
semantics, policy outcome, and report unavailable. It does not
provide checkpoints, process-crash recovery, shared-writer coordination, discovery indexes,
migrations, retention, or a complete transitive artefact inventory. Phase 1 is still in progress:
production HTTPS acquisition has only
fake-runner coverage, actual-Git integration uses a test-only local provider, no approved pinned local
image has been available for the opt-in live-Docker tests, and the repeatability/adversarial exit gate
and public end-to-end execution CLI remain open. Reviewed production composition, trusted
source/tool collection, outer deadlines/cancellation, successful-acquisition
retention/recovery, host-path-free durable evidence for secondary cleanup failures, and an
authorised runtime retry/reaper owner also remain open. Documents may describe later planned
capabilities; current
behaviour must be established from code and measured tests. No benchmark performance, reliability,
latency, or cost result may be claimed until it is measured and traceable to experiment artefacts.

## Target user

The primary target user is a coding-agent evaluation engineer or technically capable developer who needs to assess candidate patches on real Python repositories. This user is comfortable with Git, Docker, pytest, command-line tooling, and structured experiment configuration. They value reproducibility, inspectable evidence, and comparative evaluation more than a polished graphical interface.

Adjacent users include coding-agent researchers, harness developers, repository maintainers, and engineering teams piloting agent-generated changes. The MVP does not attempt to serve non-technical users or provide a hosted multi-tenant service.

## Primary workflow

The intended local workflow is:

1. **Describe the task.** Supply a versioned task manifest containing the issue, repository URL, base commit, setup and test commands, and provenance.
2. **Identify the candidate.** Supply a candidate patch and, when available, an agent run and trajectory. Compute stable identities rather than relying on filenames.
3. **Validate inputs.** Check schema versions, Git applicability, configuration, required tools, and absence of prohibited gold evaluation data.
4. **Materialise the repository.** Checkout the exact base commit in a task-specific temporary workspace and create or select the recorded execution image.
5. **Establish the baseline.** Run declared setup and original-test commands at the base commit, recording all outcomes and environment failures.
6. **Apply and inspect the candidate patch.** Verify clean application, record the resulting diff, and run deterministic edit-integrity checks.
7. **Execute candidate verification.** Run original tests and bounded targeted, regression, changed-line coverage, and mutation checks selected for the experiment configuration.
8. **Analyse optional process evidence.** Normalise the trajectory and derive process findings without making trajectory availability a prerequisite for patch-level verification.
9. **Aggregate evidence.** Apply a versioned, transparent risk policy that can abstain and that preserves conflicts and missing evidence.
10. **Review the report.** Inspect a static Markdown or HTML verification report and linked raw artefacts before making a human decision.

The workflow must not silently treat setup failure, invalid generated tests, or missing trajectory data as evidence that the candidate patch is correct or incorrect.

### Progressive-disclosure presentation

The implemented run-inspection projection and future execution CLI/static report present the
workflow as seven human-facing stages:
**Inputs**, **Prepare**, **Baseline**, **Candidate**, **Verification**,
**Assessment**, and **Report**. These are a navigation aid over the underlying
records, not new lifecycle states. Each stage displays one of `waiting`,
`running`, `complete`, `attention`, `stopped`, or `not_run`; `complete` means the
stage finished, never that the patch is correct.

Information is revealed in four levels:

1. one short status line per stage;
2. an outcome summary with policy outcome, evidence coverage, at most three key
   reasons, counts for additional adverse, missing, or conflicting evidence, the
   logical report path, and one next action;
3. concise evidence sections with links to relevant findings; and
4. appendices or raw artefacts containing commands, logs, hashes, traces, and full
   provenance.

The current known-run projection cannot establish child-result adverse, missing, or conflicting
counts and therefore exposes all three as `unknown`; intentionally `not_run` later stages are not
miscounted as missing evidence. It separately counts explicit run capability warnings. A future
complete execution/report summary must expose the
presence and count of material adverse, missing, or conflicting evidence rather than hiding it for
brevity. Detailed logs, configuration, hashes, and trace events are opt-in rather than default CLI
output.
Markdown will be the first report surface. Any later static HTML must be an offline,
renderer-only view of the same canonical report, requires no JavaScript, uses
semantic navigation, and never relies on colour alone. A bespoke dynamic frontend
remains deferred.

## Secondary workflows

### Controlled agent comparison

Run one primary coding-agent integration repeatedly across a curated task subset while varying a declared model, prompt, context policy, tool configuration, budget, or stopping rule. Compare at the task level and preserve run-level stochasticity, latency, tokens, API cost where available, compute cost, and failures.

### Candidate-patch corpus analysis

Ingest correct, plausible-incorrect, incomplete, regressive, and integrity-violating candidate patches with documented provenance. Use them to measure verifier behaviour and investigate the failure taxonomy without presenting synthetic or manually altered patches as naturally produced agent outputs.

### Verification-module development

Develop and evaluate a single module—such as test integrity, generated-test validation, mutation testing, or trajectory analysis—against retained tasks and artefacts. Require an ablation before adding the module to the default risk policy.

### Reproducible demonstration

Package a small, legally redistributable task and candidate patch with pinned inputs and expected artefact structure so a contributor can reproduce the report locally.

### Future pull-request check

Invoke the same core verifier from a GitHub Action and attach a static report to a pull request. This is a later adapter over proven local behaviour, not a separate MVP implementation.

## MVP boundary

The MVP is complete only as a narrow end-to-end experiment, not as a collection of speculative components.

### Included

- Python 3.12 project implementation.
- Target repositories implemented in Python and tested primarily with pytest.
- Local Docker execution through an explicit sandbox interface.
- A command-line interface, beginning with environment diagnostics and later adding manifest validation, verification, experiment, and report commands.
- Versioned SWE-bench-style task manifests with immutable repository and base-commit identity.
- Approximately 20–50 carefully selected tasks, subject to setup reliability and redistribution constraints.
- One primary patch-producing coding-agent integration.
- A model-agnostic adapter boundary and lossless raw trajectory retention.
- Deterministic baseline and candidate execution.
- Original-test results, patch-application checks, diff metadata, test-integrity checks, exit-code and artefact capture, and failure classification.
- Bounded repository-context construction and explicit behavioural-claim representation.
- A small set of targeted verification techniques: generated or selected tests with validation, regression checks, changed-line coverage where feasible, and scoped mutation testing if tool evaluation supports it.
- A transparent, versioned, initially rule-based risk policy with abstention.
- Static Markdown or HTML reports and machine-readable result artefacts.
- Reproducible batch experiment configuration, task-level paired analysis, repeated runs where stochasticity matters, and bootstrap uncertainty.
- Documentation of security limitations, invalid evaluations, exclusions, latency, token use, API cost where available, and compute-cost methodology.

### Explicit MVP constraints

- Pytest is the only first-class test runner; repositories may invoke supporting tools through declared commands, but PatchProof will not model every framework.
- Local Docker is the only first-class execution backend.
- The task corpus is curated for experimental validity, not benchmark breadth.
- One agent adapter must work reliably before a second provider is considered.
- Deterministic checks must be measurable independently from model-assisted modules.
- Verification findings and the risk assessment remain advisory; there is no automatic merge or patch repair.

## Strong portfolio version

After a valid MVP experiment, a strong public portfolio version should add polish and evidence rather than breadth for its own sake:

- a reproducible demo with a clean first-run path and retained example artefacts;
- a curated, documented task and candidate-patch corpus with licences and provenance;
- robust CLI help, diagnostics, resumable batch execution, and actionable error categories;
- a static report that clearly links behavioural claims, checks, findings, risk contributions, and raw evidence;
- one well-instrumented agent integration with normalised trajectory metrics;
- baselines and ablations demonstrating the incremental value and cost of each verification module;
- calibration analysis and uncertainty reporting appropriate to the available sample size;
- a technical report describing methodology, limitations, exclusions, negative results, and threats to validity;
- CI for PatchProof itself, contributor documentation, typed interfaces, security guidance, and fixture-based integration tests;
- a thin GitHub Action proof of concept only after local behaviour is stable; and
- a small external pilot or structured reviewer study, subject to privacy, consent, and security constraints.

The portfolio version should still be Python- and pytest-focused unless evidence shows that language expansion is a better use of time than improving validity.

## Explicitly deferred features

The following may be valuable later but are outside the first strong version:

- first-class support for JavaScript, TypeScript, Java, Go, Rust, or arbitrary test frameworks;
- managed cloud execution, including Cloud Run Jobs or equivalent backends;
- stronger remote isolation services or microVM execution;
- a learned patch-risk model;
- multiple patch-producing agent providers;
- multiple verifier agents or agent debate;
- automatic candidate-patch repair or generation;
- long-running continuous verification of every repository commit;
- a production GitHub App with organisation administration and billing;
- a managed database, object-store service, or hosted experiment dashboard;
- semantic code indexes that require persistent infrastructure;
- automated installation of arbitrary repository dependencies outside controlled images; and
- broad real-time observability integrations.

Deferred does not mean rejected. Moving an item into active scope requires evidence, a capacity trade-off, an update to this file and the implementation plan, and an adopted entry in [`13_DECISION_LOG.md`](13_DECISION_LOG.md).

## Non-goals

PatchProof will not become, within this project scope:

- a generic chatbot;
- a generic code-review interface focused mainly on style;
- a broad autonomous software engineer;
- an IDE or replacement for repository hosting;
- a formal verifier that proves semantic correctness;
- a merge authority that removes human accountability;
- a benchmark leaderboard without reproducible artefacts and uncertainty;
- a mechanism for training on or exposing hidden benchmark tests;
- a large multi-agent system whose complexity is not justified by ablation;
- a React frontend before the core experiment works;
- Kubernetes infrastructure;
- a universal secure sandbox; or
- an excuse to execute untrusted code with secrets or unrestricted host access.

## Product versus research boundary

PatchProof has a shared core and two distinct surfaces:

| Concern | Product surface | Research surface |
| --- | --- | --- |
| Unit of work | Verify one candidate patch and present evidence | Compare configurations across declared tasks and repeated runs |
| Primary outcome | Actionable verification report and risk assessment | Measured detection, calibration, validity, latency, cost, and trajectory metrics |
| User interaction | CLI, static report, later CI adapter | Versioned experiment config, batch runner, retained datasets, analysis scripts |
| Stability expectation | Clear commands, safe defaults, diagnostics, backward-aware artefacts | Explicit experimental factors, ablations, seeds, exclusions, and uncertainty |
| Decision role | Inform a human reviewer | Test hypotheses about agents and verification modules |

Both surfaces must use the same task, execution, finding, report, and provenance models. Product convenience must not erase metadata needed for research, and research flexibility must not make the single-patch workflow inscrutable.

The risk assessment is a policy layer, not ground truth. Research labels used to evaluate it must be independently defined and versioned. A product-facing category may summarise evidence, but the verification report must expose the underlying findings and limitations.

## Success criteria

These are acceptance criteria and planned measurements, not achieved results.

### Valid-experiment criteria

- A contributor can reproduce a declared task from its repository URL and base commit in the recorded local Docker image.
- Baseline, candidate, and verifier-generated executions are distinguishable and preserve commands, exit codes, durations, stdout and stderr artefacts, and environment identity.
- The same candidate patch and configuration produce stable identities and do not overwrite prior evidence.
- Environment failures, invalid tests, timeouts, flaky outcomes, and abstentions are classified separately from patch failures.
- At least one simple deterministic baseline and each added verification module can be evaluated independently.
- Candidate-patch correctness labels, task selection, and exclusions have documented provenance.
- Comparisons are task-paired where applicable, repeated where stochastic, and reported with uncertainty rather than only point estimates.
- Gold patches and hidden evaluation tests are isolated from patch production and issue-conditioned generation.

### Engineering criteria

- The documented installation, formatting, linting, type-checking, unit-test, and diagnostic commands work from a clean checkout.
- Core components are small, typed, replaceable, and covered by tests for success and important failure paths.
- Untrusted execution has declared resource, timeout, network, filesystem, secret, and artefact-retention controls, with MVP limitations stated plainly.
- Every verification finding links to its source execution or artefact, and every risk assessment identifies its policy version and evidence inputs.
- Architecture and schema changes update the relevant context documents and decision log.

### Evidence and user-value criteria

- The technical report discloses task composition, invalid runs, exclusions, uncertainty, costs, and threats to validity.
- No public claim exceeds what retained experiment artefacts support.
- A reviewer can determine why a candidate patch received each material finding without reading hidden model reasoning.
- A reviewer can scan the seven-stage overview and outcome summary before choosing
  to open evidence details, while every material adverse, missing, or conflicting
  item remains reachable.
- Markdown and any later static HTML preserve the same outcome, stage status,
  reason ordering, evidence links, and report identity, and remain usable offline
  with accessible non-colour status cues.
- A small pilot, if conducted, measures reviewer intervention, decision change, review time, false alarms, and finding acceptance rather than relying only on testimonials.

Numerical go/no-go thresholds should be set in the experiment plan before results are inspected. The small initial corpus constrains conclusions about generalisation and learned models.

## Two-month scope constraints

Assume roughly four to six focused development weekends within two calendar months. Time should be allocated to a vertical experiment rather than parallel feature tracks.

### Must fit

1. Repository scaffold, schemas, CLI diagnostics, and deterministic local Docker execution.
2. One agent adapter with raw and normalised trajectory capture.
3. A small candidate-patch corpus that expands toward approximately 20–50 curated tasks only as setup reliability permits.
4. Deterministic verification plus one carefully validated issue-conditioned test path; scoped mutation testing is conditional on tool feasibility.
5. A transparent risk policy, static report, baseline comparison, ablations, and reproducible analysis.
6. Documentation, demo, and—only if the core is stable—a small external feedback exercise or thin GitHub Action proof of concept.

### Schedule guardrails

- Choose existing libraries only for a concrete need; do not build a framework before an end-to-end path exists.
- Prefer local files and/or SQLite over managed persistence.
- Prefer Markdown reports initially; static HTML may be added when it materially improves evidence navigation.
- Cap task diversity until failures can be classified and replayed.
- Time-box environment repair for unsuitable repositories and record selection bias.
- Do not add a second model or agent provider merely to claim generality.
- Do not train a risk model on a corpus too small to support credible held-out calibration.
- Drop the GitHub Action or pilot before compromising experiment validity, provenance, or sandbox controls.

## Scope-change protocol

A proposed expansion must answer:

1. Which target-user problem does it solve?
2. What existing deliverable will be delayed or removed?
3. What evidence suggests the change will improve validity, user value, or maintainability?
4. How will its incremental value be measured or ablated?
5. Does it change the threat model, schemas, compatibility, or data-redistribution obligations?

Record unresolved evidence in [`12_OPEN_QUESTIONS.md`](12_OPEN_QUESTIONS.md). Record an adopted consequential change in [`13_DECISION_LOG.md`](13_DECISION_LOG.md), update the architecture and implementation plan, and preserve reproducibility for prior experiment configurations.
