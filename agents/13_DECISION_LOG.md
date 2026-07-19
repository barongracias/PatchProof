# Architecture Decision Log

## Status and update policy

This is the binding record of accepted architecture and scope decisions. An
accepted ADR remains in force until a later ADR explicitly supersedes it. Do not
rewrite historical context to match a new design: add a new entry, link both
directions, and describe migrations and compatibility consequences. Proposed
choices that lack evidence belong in [12_OPEN_QUESTIONS.md](12_OPEN_QUESTIONS.md).

Statuses are `Proposed`, `Accepted`, `Superseded`, or `Rejected`. Dates use ISO 8601.
The initial entries record MVP constraints established on 2026-07-12; they do not
claim that the corresponding implementation or evaluation is complete.

## ADR-001 — Python-only MVP

**Decision:** Support Python repositories only in the MVP, with Python 3.12 as the
PatchProof implementation runtime.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Verification across languages would require different build systems,
test discovery, coverage, mutation operators, dependency isolation, and repository
context strategies before one rigorous experiment exists.  
**Rationale:** Narrow language scope makes the first task corpus and harness
tractable and aligns with the project owner's strongest implementation experience.
It allows effort to focus on oracle quality, provenance, isolation, and evaluation.  
**Consequences:** Core interfaces should not needlessly encode Python syntax, but
only Python adapters and tasks are implemented or evaluated. Results must not be
generalized to other languages. Multi-language abstractions are deferred.  
**Conditions for revisiting:** The Python/pytest experiment is reproducible, the
verification modules have stable interfaces, and a concrete second-language task
set demonstrates value sufficient to fund its runner, oracle, and security work.

## ADR-002 — Pytest-first verification

**Decision:** Treat pytest-based projects as the supported test workflow for the
first strong version.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Even within Python, test commands, fixture models, collection,
selection, coverage, and generated-test integration vary substantially.  
**Rationale:** Pytest provides a focused path to repository-level test execution
and issue-conditioned test integration while keeping task selection broad enough
for an initial corpus.  
**Consequences:** Manifests still record explicit commands rather than assuming
`pytest`, but PatchProof's parsing, generated tests, and initial fixtures may rely on
pytest semantics. Non-pytest projects are out of the evaluated population and
must be reported as unsupported rather than failed.  
**Conditions for revisiting:** The pytest pipeline and validity policy are stable,
and a representative non-pytest corpus shows a clear need that cannot be handled by
the existing command/result interface.

## ADR-003 — Local Docker before managed cloud execution

**Decision:** Implement reproducible execution with constrained local Docker before
introducing Cloud Run Jobs or another managed execution backend.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Candidate repositories and tests execute arbitrary code. Cloud
orchestration would add identity, networking, artefact transfer, quotas, cost, and
operational state before basic execution semantics are understood.  
**Rationale:** Local Docker is accessible for development and sufficient to
establish pinned images, resource limits, typed outcomes, and a replaceable runner
interface. It minimizes infrastructure work during the core experiment.  
**Consequences:** The MVP requires a local Docker installation and documents that
containers are not a complete hostile-code boundary. No cloud resources or
deployment code are added. Environment identity and runner interfaces must leave a
future backend possible without pretending backends are identical.  
**Conditions for revisiting:** Measured local queueing, capacity, isolation,
collaboration, or reliability limitations block the frozen experiment, and a
threat/cost analysis supports a specific managed backend.

## ADR-004 — Deterministic verification before model or multi-agent orchestration

**Decision:** Build patch application, edit-integrity, baseline, test, regression,
coverage, environment, and provenance checks before complex model-dependent
orchestration.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Many important patch risks are directly executable or mechanically
observable. Starting with model orchestration would make failures, costs, and gains
difficult to attribute.  
**Rationale:** Deterministic modules are easier to test, reproduce, and audit. They
form both a useful baseline and reliable evidence for later issue-conditioned
reasoning.  
**Consequences:** Model-based behavioural-claim extraction and test generation are
additive modules, not controllers of all execution. The verifier must operate in a
credentials-free deterministic mode. Development may feel less ambitious early,
but ablations become interpretable.  
**Conditions for revisiting:** Deterministic interfaces and baseline results exist,
and a defined model-dependent procedure demonstrates additional detection or
workflow value under measured cost, latency, validity, and false-rejection limits.

## ADR-005 — CLI before web UI

**Decision:** Make a typed command-line workflow the first product interface; use
static reports rather than a bespoke web application.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** The core user need is reproducible verification and evidence, not
interactive chat or dashboard navigation. A web stack would introduce API,
authentication, state, deployment, and frontend work before report content is
validated.  
**Rationale:** A CLI composes with local development and CI, exposes automation
boundaries, and keeps focus on harness and evaluation quality. Static Markdown or
HTML reports can communicate findings without running a service.  
**Consequences:** Commands and machine-readable outputs need stable exit behavior
and actionable errors. No React frontend, server, or generic review interface is
part of the MVP. Report data remains renderer-independent.  
**Conditions for revisiting:** The CLI and report schema are stable, pilot users
show a material workflow problem that static reports cannot solve, and the cost of
operating a service is justified by measured use.

## ADR-006 — Local artefacts before managed persistence

**Decision:** Use versioned local files as the canonical provenance store, with an
optional rebuildable SQLite index if needed, before considering a managed database.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Early experiments produce manifests, event streams, patches, logs,
reports, and binary/large artefacts. Their schemas and query patterns will change,
and result bundles must remain publishable and inspectable without a service.  
**Rationale:** Canonical JSON/JSONL and content-addressed artefacts are portable,
diffable where appropriate, and simple to archive. SQLite can improve local queries
without becoming an external operational dependency.  
**Consequences:** Writers need atomicity, hashing, schema versions, and explicit
large-artefact references. Concurrent orchestration must avoid corrupting local
state. Any SQLite index is derived and rebuildable; no managed database is added to
the MVP.  
**Conditions for revisiting:** Measured concurrency, query, retention, access-
control, or collaboration needs cannot be met safely by local artefacts and a local
index, and a migration preserves immutable experiment provenance.

## ADR-007 — One primary coding-agent integration

**Decision:** Implement and evaluate one primary patch-producing agent adapter
before adding provider breadth. Keep the core adapter model- and provider-agnostic.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** SDKs and CLIs expose different event, tool, usage, retry, and patch
formats. Multiple initial integrations would multiply normalization work and make
it harder to validate trajectory completeness.  
**Rationale:** One end-to-end adapter is enough to test harness construction,
candidate collection, trace normalization, and verification while the interface is
still changing. Provider independence is tested structurally before it is claimed
empirically.  
**Consequences:** The project cannot initially claim cross-agent performance or
full adapter portability. Provider-specific payloads remain behind the adapter and
unknown events are preserved. A second adapter is an extension, not an MVP gate.  
**Conditions for revisiting:** The first adapter produces complete, replayable runs,
the normalized schema is stable, and either a portability study or user demand
justifies the integration and evaluation cost of another provider.

## ADR-008 — No automatic patch repair in the first MVP

**Decision:** PatchProof verifies a submitted candidate patch but does not modify,
repair, or replace it in the first MVP.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Generating a repair would mix verifier and patch-producer roles, change
the candidate under evaluation, introduce new failure modes, and make independent
correctness evidence harder to interpret.  
**Rationale:** The project's differentiator is independent verification. Findings,
tests, and risk assessments are useful without expanding into a general autonomous
software engineer.  
**Consequences:** Reports may explain evidence and affected behavior but do not
apply edits or claim a corrected patch. Verification sandboxes should prevent
generated tests or tools from mutating the retained candidate. Repair-quality
metrics and loops are out of scope.  
**Conditions for revisiting:** Independent verification is validated, users show a
clear need for an opt-in repair workflow, and a separate architecture/evaluation
can preserve candidate identity and verifier independence.

## ADR-009 — Report measured uncertainty

**Decision:** Report task-level paired uncertainty, stochastic-run variation, and
calibration evidence with results; do not present point estimates as settled
performance.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** The intended corpus is modest, tasks are heterogeneous, repeated model
runs are correlated within tasks, and verifier thresholds introduce trade-offs.
Binary solve or detection rates alone hide this uncertainty.  
**Rationale:** Paired comparisons, bootstrap intervals, per-task outcomes, and
separate within-task variation support more defensible decisions and align with
the project's reliability goals.  
**Consequences:** Experiment records must preserve task/candidate/run nesting and
random seeds. Reports need denominators, interval methods, exclusions, abstentions,
and missing data. Small samples may produce wide intervals, which must be shown
rather than concealed.  
**Conditions for revisiting:** The particular estimator or interval method may
change when the sampling design changes or diagnostics invalidate it; the principle
of reporting measured uncertainty may not be removed merely for a cleaner claim.

## ADR-010 — Preserve raw artefacts and provenance

**Decision:** Retain the raw execution and trajectory artefacts permitted by the
security, privacy, license, and retention policy, and link every derived result to
immutable input identities and transformation versions.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Exit codes, normalized summaries, and final reports cannot capture all
information needed to reproduce failures, audit model reasoning, migrate schemas,
or correct a faulty parser. Raw data may also contain secrets, personal data,
proprietary code, or very large output.  
**Rationale:** Evidence-backed verification requires an audit trail from task,
base commit, patch, environment, command, prompt/configuration, and raw output to
finding, risk, and reported metric. Retention controls address the competing risk
without discarding provenance silently.  
**Consequences:** Records need hashes, schema/configuration versions, timestamps,
artefact references, and documented redaction or omission. Secret-free execution
is mandatory; sensitive or unlicensed material must not enter public bundles.
Storage, retention, and access costs are explicit experiment concerns.  
**Conditions for revisiting:** Retention duration, redaction, compression, or access
mechanisms may change after threat, legal, privacy, or scale review; derived results
must still disclose missing raw evidence and retain enough lineage to be auditable.

## ADR-011 — Multi-agent behavior requires ablation evidence

**Decision:** Do not introduce multiple verifier agents by default. Any multi-agent
design must be compared with a simpler, budget-aware single-agent or deterministic
procedure in a predeclared ablation.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Additional agents can increase apparent deliberation while also adding
latency, cost, nondeterminism, correlated errors, orchestration complexity, and
difficult-to-audit interactions. The project is not intended to be a large multi-
agent system.  
**Rationale:** Architecture complexity should follow measured incremental value.
Ablation can show whether role separation improves incorrect-patch detection, test
validity, calibration, or workflow outcomes enough to justify its resource and
reliability costs.  
**Consequences:** The default verifier separates deterministic orchestration, one
model-reasoning interface where needed, executable verification, and final risk
policy without assigning each component to a separate conversational agent. Any
prototype records budgets and all interactions and is excluded from the default
until the comparison is complete.  
**Conditions for revisiting:** A concrete hypothesis, fixed protocol, and paired
evaluation show a practically meaningful improvement with uncertainty while
reporting added token/API/compute cost, latency, failure rate, and reproducibility.

## ADR-012 — Trusted configuration and owner-only artefact roots

**Decision:** Never auto-discover control-plane configuration from the process
working directory or a task checkout. Dotenv files require an explicit user-selected
path. The default artefact root is per-user, and existing or newly created roots
must be real current-user-owned directories with owner-only access.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** PatchProof may be launched from a candidate repository, whose `.env`,
paths, and symlinks are untrusted. Configuration can influence host writes and will
later influence sandbox policy; raw artefacts can contain sensitive source and
traces.  
**Rationale:** Explicit configuration preserves the trusted control-plane boundary,
while owner/type/permission checks prevent easy redirection or disclosure before
any untrusted execution begins.  
**Consequences:** Local dotenv use is slightly less convenient and must use
`--env-file`. Reserved `PATCHPROOF_` environment-variable typos fail validation.
Unsafe or symlinked artefact paths fail preflight rather than being repaired or
followed silently.  
**Conditions for revisiting:** A trusted user-configuration discovery standard is
designed with explicit precedence, ownership, permission, and task-checkout
separation, and equivalent adversarial tests preserve this boundary.

## ADR-013 — Invocation identity and task-revision identity are explicit

**Decision:** Represent each PatchProof invocation with a distinct
`VerificationRun`. Records whose meaning depends on a task carry both `task_id` and
`task_manifest_hash`; verification findings use a discriminated subject rather
than requiring every finding to reference a candidate patch.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Reports are content-derived and appear only after evidence exists,
agent runs may produce no patch, and stable task IDs can survive meaning-changing
task corrections. These facts made lifecycle ownership and process-finding
identity ambiguous.  
**Rationale:** Invocation IDs support partial runs, retries, and single-patch CLI
use. Immutable task-revision references prevent collisions, and discriminated
subjects represent patch, process, verifier, and environment findings without fake
candidate IDs.  
**Consequences:** Phase 1 implements one additional record and referential-integrity
rules. Execution results identify an agent-run or verification-run owner; reports
never act as lifecycle parents. Historical records cannot be joined by `task_id`
alone.  
**Conditions for revisiting:** Operational evidence shows a simpler model preserves
partial-run lifecycle, all finding levels, repeated invocations, and immutable task
semantics without ambiguity, with a documented migration.

## ADR-014 — Curated Git acquisition and prebuilt environments first

**Decision:** The first vertical slice accepts curated public HTTPS repositories,
full commit object IDs, and trusted prebuilt execution images pinned by digest. It
does not execute repository-authored Dockerfiles, installers, authenticated Git,
SSH, local repositories, submodules, LFS, custom helpers, or prompts.  
**Status:** Accepted  
**Date:** 2026-07-12  
**Context:** Git acquisition runs in the trusted control plane, while build files
and dependency hooks execute arbitrary code. The original Phase 1 boundary did not
yet define safe acquisition or a separate builder.  
**Rationale:** A narrow allowlist and immutable prebuilt images permit the checkout,
patch, and runtime contracts to be tested without mixing them with credential,
protocol, build-network, or supply-chain authority.  
**Consequences:** Some otherwise useful tasks are initially unsupported. Git runs
with isolated configuration and bounded resources. Repository-authored builds need
a separately accepted builder contract and adversarial tests before entering scope.
PatchProof-owned local fixture repositories are available only through a test-only
provider that external manifests cannot address.  
**Conditions for revisiting:** The deterministic vertical slice is reproducible,
excluded-task evidence demonstrates need, and a concrete acquisition or builder
design meets the threat model without weakening provenance or isolation.

## ADR-015 — Canonical task-input identity version 1

**Decision:** Accept hand-authored task manifests as bounded UTF-8 YAML or JSON, validate them against
strict schema version `"1"`, and calculate semantic identity from `canonical-json-v1`. That algorithm
serializes the validated model—with defaults and explicit nulls—using UTF-8, sorted object keys, no
insignificant whitespace, and no non-finite numbers, then prefixes the lowercase SHA-256 digest with
`sha256:`. Preserve and separately hash the exact source bytes. Reject duplicate mapping keys, YAML
anchors/aliases, unknown fields, and values outside the JSON data model.

**Status:** Accepted

**Date:** 2026-07-20

**Context:** Task revisions need stable semantic identities across human-friendly YAML and generated
JSON without losing the exact submitted representation. Hashing raw YAML would make comments and key
order semantic, while accepting ambiguous parser behaviour or silently discarded fields would weaken
reproducibility. The hash algorithm becomes a persisted compatibility boundary as soon as candidate
patches and verification runs reference it.

**Rationale:** Validation before hashing makes equivalent supported representations converge on one
task identity, while a separate source hash and retained bytes preserve auditability. A small named
algorithm is straightforward to test and migrate without claiming conformance to a broader canonical
JSON standard.

**Consequences:** Meaning-preserving whitespace and key-order changes do not create a task revision;
schema defaults, parser rules, and canonicalization changes can. Manifests cannot use YAML anchors or
non-JSON YAML types. Any future algorithm change requires a new canonicalization version, explicit
migration lineage, and preservation of old bytes and hashes. This decision does not yet settle the
complete run-directory layout or whether a rebuildable SQLite index is useful.

**Conditions for revisiting:** Cross-language interchange, migration evidence, or a demonstrated
canonicalization defect requires a replacement algorithm. Existing identifiers remain immutable and
the replacement receives a new version rather than silently changing version 1.

## ADR template

```markdown
## ADR-NNN — Short title

**Decision:** What is being decided.  
**Status:** Proposed | Accepted | Superseded | Rejected  
**Date:** YYYY-MM-DD  
**Context:** The forces and constraints that make the decision necessary.  
**Rationale:** Why this option is preferred.  
**Consequences:** Positive and negative effects, compatibility, and deferred work.  
**Conditions for revisiting:** Evidence or changed constraints that justify a new ADR.
```
