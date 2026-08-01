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

## ADR-016 — Separate Git control state from fresh tracked-content execution exports

**Decision:** Materialise the pinned base and candidate as distinct standalone,
run-local Git control repositories. Keep their primary object databases and index
state local to the run, use the acquired bare object store only as an alternate under
the trusted Git command policy, and apply the exact submitted patch through the
fixed non-repairing staged-apply policy. Never mount those control repositories into
an execution container. Instead, create a fresh owner-only execution export for
each declared test command by copying only validated stage-zero tracked regular
files and safe relative symlinks, then persist a canonical host-path-free content
manifest and export metadata.

**Status:** Accepted

**Date:** 2026-07-21

**Context:** Git control workspaces necessarily contain `.git` metadata, alternate
object-store paths, and mutable index/object state. Mounting them for repository
execution would expose trusted control data and could let one command contaminate
later evidence. Shared Git worktrees could also let candidate object/index writes
alter the retained acquisition cache or blur the exact base/candidate boundary.
Execution still needs safe executable-bit and symlink semantics without copying
untracked files, devices, FIFOs, sockets, gitlinks, or path aliases.

**Rationale:** Independent control repositories make base/candidate identity and
patch-failure versus Git-infrastructure failure inspectable. Descriptor-relative,
no-follow export validates ownership, device, inode, type, mode, path, size, count,
depth, and source stability while keeping `.git` and untracked content outside the
runtime tree. A fresh export for every command gives each observation the same
content identity and prevents one declared command's filesystem writes from
becoming another command's undeclared input.

**Consequences:** Manifest commands are independent observations; they cannot rely
on setup or generated state left by an earlier command. Base commands run before
candidate commands, but neither side shares an execution export between commands.
Patch rejection remains distinct from acquisition, Git-runtime, exporter, and
cleanup failures. A nonzero patch check becomes rejection only after the candidate
control workspace is revalidated as the exact clean base; otherwise it is
infrastructure failure. The exporter preserves `100755` execution and validated
relative symlinks but rejects special, untracked, unsafe, or changing entries,
enforces software limits, and persists its complete logical policy with a validated
hash/version. Workspace-export policy and exporter version 2 add an explicit
serialized-manifest byte ceiling bounded by a 64 MiB verifier maximum, allowing
consumers to reject oversized bytes before JSON parsing or persistence. Runtime
handles and host paths never enter persisted evidence.
The acquired store remains writable by the same host user, and descriptor/inode
checks do not protect against every malicious same-UID host process; stronger host
isolation or read-only mounting remains future work. Production manifests remain
HTTPS-only, while local repository handles exist only behind the test fixture
boundary established by ADR-014.

**Conditions for revisiting:** Representative tasks demonstrate a valid need for
stateful command sequences, the acquired-store boundary needs stronger host
immutability, or another export mechanism can preserve exact tracked-content
identity, control-metadata separation, cleanup ownership, and equivalent
adversarial evidence.

## ADR-017 — Explicit verified local-Docker control plane with no implicit pull

**Decision:** Invoke Docker only through an explicitly configured absolute trusted
client path whose exact content identity is revalidated around each invocation,
real owner-only control directory, direct local Unix socket, exact minimal
environment, and an explicit empty owner-only Docker configuration.
Accept only named images pinned by a `sha256` digest that already exist locally;
never pull automatically. Create a uniquely labelled container, inspect and verify
its effective Docker configuration before starting it, retain typed
lifecycle/resource evidence, and remove only the exactly owned container with a
daemon-backed absence check.

**Status:** Accepted

**Date:** 2026-07-21

**Context:** Inheriting the user's Docker context, configuration, credentials,
helpers, proxies, or remote endpoint would silently expand authority. CLI flags
alone are not sufficient evidence that the daemon accepted non-root execution,
network denial, a read-only root, capability and privilege restrictions, resource
controls, limited mounts, deterministic environment, and cleanup identity. Pulling
an image would also introduce network and mutable registry behavior into execution.

**Rationale:** The narrow local CLI boundary is replaceable and testable while
preventing ambient Docker state from becoming an input. Post-create inspection
turns the effective host/container configuration into a fail-closed gate before
repository code starts. Labels, container identity checks, structured state, and
exact cleanup preserve the primary execution outcome separately from whether
cleanup was confirmed.

**Consequences:** Doctor and execution require direct, non-symlinked paths to the
Docker executable and Unix socket plus a real `0700` runtime directory. Images with
mutable tags, missing digests, implicit registry ambiguity, unexpected configured
environment or volumes, or unavailable local content are rejected. Runtime network
is `none`; root is read-only; the workspace is the only bind mount; temporary writes
use bounded `/tmp` and `/dev/shm` allocations; the process runs as an explicit
non-root UID/GID with dropped capabilities and `no-new-privileges`; and the
requested CPU, memory, swap, PID, nofile, log, and other host settings are verified
before start. The writable-storage field scopes the host-polled workspace tree,
while both memory-backed writable allocations are separately recorded and charged
to the memory ceiling.

The output and writable-workspace limits are polling-based and may overshoot, Docker
is not a complete hostile-code boundary, daemon resource features are not separately
preflighted, and no independent reaper handles a control-plane crash. Fake-client
adversarial tests do not establish daemon behavior. Live tests are opt-in, never
pull, and have not yet run because an approved digest-pinned fixture image is not
locally available; the Phase 1 live-Docker exit gate remains open.

An execution tree is removed only after no container was needed or exact owned-
container absence was confirmed. Executor exceptions and unverified cleanup rename
the tree into an unpredictable owner-only quarantine and retain cleanup ownership,
without unlinking inodes a surviving bind mount may still reference.

**Conditions for revisiting:** A different backend preserves explicit authority,
verified effective configuration, immutable image identity, typed lifecycle and
cleanup evidence, and the threat model; or measured local-Docker limitations justify
a stronger isolation boundary and its operational cost.

## ADR-018 — Structured pytest JUnit evidence, not terminal-output inference

**Decision:** For the Phase 1 original-test slice, support only direct `pytest` or
`python -m pytest` argument vectors that PatchProof can deterministically instrument
with one reserved JUnit XML destination. Derive test counts and pytest semantic
status only from bounded, strictly validated JUnit XML together with the typed
execution lifecycle; never infer passing tests from terminal prose. Retain the exact
captured stdout/stderr prefixes with total-byte and truncation metadata, and retain
exact JUnit bytes when the reserved bounded capture succeeds. Record the declared
and instrumented commands separately.

**Status:** Accepted

**Date:** 2026-07-21

**Context:** Pytest terminal output is configurable, ambiguous, truncatable, and
unsuitable as a persisted semantic interface. Shell wrappers and caller-selected
JUnit paths would weaken command identity and artefact capture. XML itself is
untrusted repository output and needs byte, element, testcase, suite, and depth
bounds plus structural and count-consistency checks before it can inform records.

**Rationale:** A fixed argument-level instrumentation and inode-bound reserved
output file make capture deterministic without a shell. A small strict parser can
reject DTDs, entities, namespaces, unsupported shapes, malformed UTF-8, and
inconsistent aggregate/case counts rather than manufacturing a result. Keeping raw
bytes permits parser audits and future migrations while preserving the observed
record.

**Consequences:** Unsupported wrappers or non-pytest commands do not become test
failures; a typed preflight rejects them before materialisation. Missing, invalid, oversized, or
replaced JUnit remains explicit unparsed evidence even when terminal text sounds
successful. Pytest JUnit reports what repository-controlled pytest execution
reported: tests, `conftest.py`, plugins, and hooks can influence it, and same-UID
repository code can write the reserved inode. Inode continuity is not writer
authentication. JUnit is not an independent correctness oracle and cannot by
itself justify patch acceptance; an all-skipped report is inconclusive. The
parser configuration participates in result identity, and the initial parser
stores deselected as zero with an explicit warning that JUnit does not report it,
rather than treating zero as an observed deselection count.

**Conditions for revisiting:** A second test framework or command wrapper provides
an equally bounded, deterministic, machine-readable contract; pytest changes its
schema materially; or evaluation evidence shows the accepted subset is too narrow.
Any replacement must retain raw evidence and cannot fall back to vague terminal
output inference.

## ADR-019 — Content-bound direct trusted-tool executables

**Decision:** Git and Docker control-plane clients require absolute direct regular
executables owned by root or the effective user, reject group/world-writable and
set-ID files, hash their exact bytes, and revalidate inode, metadata, and content
before and after every invocation. Acquisition evidence persists the Git content
digest without its host path. Workspace materialisation does not claim equivalent
persisted executable or full runtime-policy provenance until Q-008 is resolved.

**Status:** Accepted

**Date:** 2026-07-28

**Context:** An absolute path and inode alone do not bind the executable bytes: an
effective-user-owned trusted tool can be modified in place without changing its
inode. Persisting host paths would also leak machine-local configuration without
providing portable content provenance.

**Rationale:** Descriptor-based validation and a content digest make accidental or
concurrent tool mutation fail closed while keeping persisted acquisition evidence
host-independent. The same narrow primitive can protect both Git and Docker
without inheriting `PATH`, shell lookup, aliases, or task-controlled configuration.

**Consequences:** Symlinked executable paths, permissive files, set-ID files, and
content changes are rejected. Rehashing adds bounded local I/O. Validation around a
command detects mutation but cannot make the path lookup and kernel `exec` atomic
against a malicious same-UID host process; stronger host isolation remains future
work. Materialisation policy/version and executable provenance remain explicitly
open in Q-008.

**Conditions for revisiting:** The executor moves to a stronger descriptor-based or
immutable deployment boundary, or a versioned materialisation policy record closes
the current provenance gap without exposing host paths.

## ADR-020 — Progressive-disclosure CLI and static report presentation

**Decision:** Present verification through seven shared stages—Inputs, Prepare,
Baseline, Candidate, Verification, Assessment, and Report—with stage status limited
to `waiting`, `running`, `complete`, `attention`, `stopped`, or `not_run`. Reveal
information in four levels: one-line stage progress; a concise outcome summary;
linked evidence sections; and appendices or raw artefacts. The summary always
includes the separate policy outcome, evidence coverage, at most three key reasons
plus counts for additional adverse, missing, or conflicting evidence, the logical
report path, and one next action.

**Status:** Accepted

**Date:** 2026-07-29

**Context:** Verification can produce enough logs, hashes, traces, findings, and
provenance to overwhelm a reviewer. ADR-005 selected a CLI and static reports
before a web UI, but it did not define how those surfaces stay concise without
hiding limitations.

**Rationale:** A renderer-independent progressive-disclosure projection lets a
reviewer understand where a run stopped and why before opening detailed evidence.
Using one projection for CLI, Markdown, and any later static HTML reduces semantic
drift while retaining complete raw provenance.

**Consequences:** Presentation stages are derived navigation aids, not lifecycle
states; `complete` never means the patch is correct. The presence and count of
material adverse, missing, or conflicting evidence remain visible at summary
level. Detailed logs, configuration, hashes, and traces are opt-in. Markdown is
first; any later static
HTML is a pure offline renderer of the same canonical report, works without
JavaScript, uses semantic navigation and non-colour status cues, and preserves
outcome, ordering, links, and report identity. A bespoke dynamic frontend remains
deferred. Q-010 is resolved for renderer order; whether evidence justifies adding
static HTML remains a later follow-up.

**Conditions for revisiting:** Representative report fixtures or pilot evidence
show that the seven-stage projection obscures material decisions, that a different
disclosure boundary improves navigation without hiding evidence, or that a
dynamic interface solves a measured problem static offline reports cannot.

## ADR-021 — Factory-derived verification identity and runner-owned configuration

**Decision:** Construct new Phase 1 verification runs only through a canonical
factory that accepts validated task/candidate records, a caller-asserted clean
verifier source identity, caller-asserted tool versions, and a strict
`OriginalTestHarnessConfiguration`. The factory accepts neither content hash. It
derives the versioned configuration hash and wider verification-input hash, while
issuing a separate opaque invocation ID. `OriginalTestRunner` accepts the
construction bundle rather than a raw persisted run, strictly revalidates every
record, rederives the complete input identity against its task/candidate and exact
configuration, and rejects mismatches.

**Status:** Accepted

**Date:** 2026-07-29

**Context:** `VerificationRun` previously accepted arbitrary
`harness_configuration_hash` and `verification_input_hash` values, while the
runner received behavior-affecting sandbox, UID/GID, tmpfs, patch, and JUnit limits
as unrelated constructor arguments. Tests exercised those interfaces but did not
establish that either hash described the execution settings.

**Rationale:** Canonical, immutable preimages make repeated semantic inputs
comparable and eliminate stale or invented hashes at the production construction
boundary. Explicit identity versions prevent future code from silently assigning
a new meaning to old hash fields. Keeping an invocation ID outside the preimage
preserves distinct attempts. Rejecting a source identity declared dirty avoids
collisions between explicitly acknowledged uncommitted trees until a
dirty-content digest exists; actual source cleanliness remains unmeasured here.

**Consequences:** The runner-owned configuration includes the complete requested
sandbox, non-root UID/GID, writable tmpfs and explicit validated shared memory, patch-read
bound, runner/parser versions, and every JUnit parser limit. It has no dedicated
host-path, socket, credential, ambient-environment, random-ID, or callable fields;
bounded free-form labels still require trusted-producer sanitisation. The
runner's fixed environment, command-instrumentation, and result-path semantics are
bound transitively by the runner version and verifier source identity rather than
enumerated as caller-selectable fields. The
verification input additionally binds task revision, candidate and patch format,
caller-asserted source revision and tool versions with explicit provenance
quality, image, fixed original-test schedule, evidence-only policy, and source
agent run when present. Direct `VerificationRun` validation remains available for
loading records, but is not a trusted creation path.

Adding the two version fields is backward-compatible for legacy-shaped version-1
records: both may be absent together, but such hashes are untrusted and cannot be
used by `OriginalTestRunner`. New construction records require both known versions;
unknown or partially present versions fail validation.

The configuration intentionally does not claim to describe settings hidden behind
injected acquisition, workspace-runtime/export, cleanup, Docker-control, or
trusted-tool services. ADR-022 now persists the preimages and defines a bounded
known-run layout with one atomic orderly finalisation. Separate opaque-service
evidence, trusted source/tool collectors, checkpoints, crash recovery,
shared-writer coordination, migration, retention, and discovery remain Q-008 work.
Phase 1 therefore remains in progress.

**Conditions for revisiting:** The store adds migration or recovery; opaque
services expose independently verifiable policy records; or dirty verifier trees
gain a canonical, secret-safe content identity.

## ADR-022 — Bounded local verification-run lifecycle store

**Decision:** Persist each new Phase 1 verification invocation through a separate
`LocalVerificationRunStore`. Before execution it publishes one canonical
`start.json` anchor for the content-addressed harness configuration,
verification-input identity, and running run record. After an orderly outcome it
may publish exactly one `final.json` anchor binding the start hash to a root
manifest and a completed or failed run record. Finalisation strictly reloads the
identity-bearing original-test graph, when one is supplied, and validates its run,
task, candidate, environment, harness, workspace-role, and execution/test
bindings. A failed lifecycle may have no durable original-test root.

**Status:** Accepted

**Date:** 2026-07-29

**Context:** ADR-021 made run construction hashes reproducible but left the
preimages only in memory. Original-test batch and attempt indexes were durable
content-addressed records, yet no known-run discovery anchor connected them to one
authoritative lifecycle transition. Treating a successful test batch as an
implicit terminal run would conflate evidence production, lifecycle persistence,
and patch correctness.

**Rationale:** Two small no-replace anchors provide a testable persistence boundary
without embedding storage into the executor or prematurely selecting an event
ledger, database, migration system, or recovery daemon. Revalidating reachable
typed evidence before terminal publication prevents a batch, swapped
baseline/candidate record, or weaker execution policy from being attached to an
unrelated run. Keeping lifecycle `completed` separate from test status preserves
the distinction between a workflow finishing and a patch being correct.

**Consequences:** Run-directory names are the SHA-256 of externally known run IDs;
the unhashed ID remains inside each anchor. Anchors are owner-only, bounded,
canonical duplicate-key-safe JSON and use no-follow reads, fsync, and atomic
no-replace publication. Child records remain in the existing content-addressed
blob store. The original root manifest classified evidence as a complete batch, partial attempt, or
no durable original-test index and exposed exact execution/test IDs; ADR-023 adds a run-bound failed-
acquisition root without changing those existing meanings.
It is an identity-bearing root graph, not a complete flat inventory of every raw
transitive artefact. Its start records identify the task and candidate by hash but
do not independently root their canonical records, so this slice is not a
self-contained reproducibility bundle.

The store is separate from `OriginalTestRunner` and supports one active
control-plane process per artefact root. `completed` means orderly workflow
completion even when tests failed; `failed` represents a lifecycle or
infrastructure failure. Integrity hashes do not authenticate evidence or protect
against a malicious same-UID host process. Once start publication has returned, a
later crash before `final.json` leaves a durable running record. Checkpoints,
crash resume/recovery, stale-running repair,
shared-writer locking, migrations, retention/garbage collection, discovery
indexes, production composition, and a complete transitive artefact inventory remain
open in Q-008. A process interruption during the no-replace hard-link publication
window can leave an extra pending link, causing later reads to fail closed until
an operator establishes safe recovery. Phase 1 remains in progress.

**Conditions for revisiting:** Measured crash/restart or concurrent-run needs
justify a transition ledger or locking protocol; migration/retention requirements
need a richer manifest; or a query workload justifies a rebuildable SQLite index.

## ADR-023 — Injected invocation before public execution composition

**Decision:** Add a thin `VerificationInvocation` application service over injected run-store,
acquisition, original-test, destination, and clock boundaries. It must create a fresh durable start,
preflight the supported command set before network access, route successful acquisition to the
runner, and attempt no more than one terminal publication for each classified orderly outcome.
Persist a failed acquisition through a run-bound `RepositoryAcquisitionFailureRecord` and
lifecycle-wide failure taxonomy. Add safe exact
patch ingestion and conservative known-run inspection now, but defer the public execution/`verify`
command until Q-018's policy, locking, deadline/cancellation, provenance, and runtime-ownership gates
are implemented.

**Status:** Accepted

**Date:** 2026-08-01

**Context:** The acquisition, workspace, Docker, original-test, and lifecycle-store components were
individually callable, but a failed acquisition stopped before the runner persisted its attempt and
could only be finalized without a root or under an inaccurate original-test failure. Candidate patch
files also had no safe public ingestion boundary. Composing all production defaults directly in the
CLI would additionally have hidden unresolved trusted-host, source/tool identity, writer concurrency,
outer deadline, cancellation, acquired-store retention, and crash-recovery choices.

**Rationale:** The injected application service makes terminal-path ordering and evidence ownership
testable without granting a CLI new host/network authority. A wrapper is needed around a failed
`RepositoryAcquisitionAttempt` because the attempt alone does not bind run/candidate/patch identity.
An explicit root kind lets reload validate producer, logical name, identity, timestamp, repository
specification, and failed terminal state. `create_new` rejects accidental replay while resume is
undefined. Keeping composition out of the service preserves narrow replaceable boundaries and makes
the remaining public-release blockers visible.

The existing `verification-run-artifact-roots-v1` manifest is additively widened with root kind and
coverage value `repository_acquisition_failure`; the other root kinds remain `original_test_batch`
and `original_test_attempt`, and the no-root coverage remains `no_durable_original_test_index`.
New readers accept existing version-1 records, while older strict readers fail closed on the new
literal. The wrapper has `record_version` `repository-acquisition-failure-v1`.

**Consequences:** Exact patch ingestion requests `O_NOFOLLOW` where available, combines it with
pre/post descriptor/path identity checks, preserves raw bytes, derives a versioned content identity,
and does not automatically persist the supplied source-path argument. Caller-supplied
`importer_version` is trusted persisted metadata and must remain free of paths and secrets. Ingestion
validates filesystem/byte identity but leaves diff syntax and applicability to exact materialisation.
Orderly acquisition, patch, workspace, runner,
and unexpected classified `Exception` paths have distinct lifecycle failure kinds. Original-test
errors carry their evidence root kind explicitly. If terminal
publication raises, invocation reloads once for the exact intended result and never calls the
opposite finalizer. `KeyboardInterrupt`, process death, or a backwards monotonic clock may leave a
truthful running start; interruption during acquisition may additionally leave an unrooted partial
destination without terminal cleanup evidence. Crash/cancellation recovery remains deferred. A
successful acquired object store remains owned externally and is not deleted by invocation.
Invocation preserves a secondary cleanup kind and any retained execution-workspace or
`RetainedControlWorkspaces` cleanup authority only as runtime context on outcomes or terminal
exceptions. Those handles can carry host paths and service capability and are not persisted;
host-path-free durable cleanup-failure evidence and authorised retry/reaper ownership remain
public-composition blockers.

`RunSummaryProjection` and `patchproof run inspect` expose exactly seven navigation stages and honest
missing/unknown state from public lifecycle/root metadata. Store loading structurally validates
reachable child graphs, but the projection does not expose or interpret child-result semantics,
manufacture a risk outcome/report, or equate workflow completion with patch correctness. Adverse,
missing, and conflicting counts remain unknown until a public typed child-result query exists;
explicit capability warnings are counted separately.
The start bundle still does not root canonical task/candidate records. One active writer remains the
supported store model, and no production HTTPS or live-Docker result follows from injected unit tests.
Phase 1 and the public execution command therefore remain open.

**Conditions for revisiting:** Q-018's production profile and runtime ownership are implemented;
crash/cancellation evidence requires a transition ledger; child-evidence inspection gains a public
typed query surface; or measured pilot use shows that the conservative projection hides material
state.

## ADR-024 — Explicit local artefact-root writer sessions

**Decision:** Require every `LocalArtifactStore` handle to declare `writable=True` or
`writable=False`. A writable session validates or creates the owner-only layout, opens the validated
root directory itself, and holds a fail-fast POSIX non-blocking exclusive `flock` on that descriptor
for its entire lifetime. Every artefact, ingestion, invocation, original-test, and run-store
mutation asserts live authority for the exact root before effects. A read-only session requires the
root and blob layout to exist, creates nothing, takes no writer lock, and may inspect concurrently.
Effectful store, ingestion, run-store, original-test, and invocation boundaries retain a reentrant
operation borrow through completion. Concurrent close waits for outstanding borrows, while close
from inside an active operation fails rather than releasing authority mid-effect.

**Status:** Accepted

**Date:** 2026-08-01

**Context:** Content-addressed blob publication and run-anchor no-replace writes prevented torn or
accidental replacement, but they did not enforce the documented one-control-plane-writer assumption
across a complete local session. Caller serialization was implicit and therefore unsuitable for
later production composition. ADR-022 left coordination open, and ADR-023 made an exclusive writer
protocol a public-composition prerequisite. Conversely, `patchproof run inspect` should neither
create store layout nor wait for an active writer merely to read a known run.

**Rationale:** Locking the already validated root-directory descriptor avoids a separate lock path,
PID file, stale-age heuristic, or deletion race. Kernel `flock` provides a small fail-fast boundary
between cooperating local processes, while explicit read-only mode preserves concurrent inspection
and makes mutation authority visible at call sites.

**Consequences:** Writer coordination is POSIX-only and fails closed when directory locking is not
available. The descriptor is close-on-exec/non-inheritable, and lease use from a forked PID is
rejected. Normal close or process crash/exit releases the kernel lock after the last inherited
descriptor closes; an inherited descriptor can therefore delay release even though it cannot
authorize forked mutation. There is no lock file to delete and no PID or age metadata from which to
infer safety.

Writable use requires native directory `flock` on a reliable local filesystem. This slice is
measured on macOS; local Linux remains intended but unmeasured. Network, FUSE, and other user-space
filesystem semantics are unsupported. Raw host `fork` while a writer is live is unsupported because
an inherited descriptor can delay release, and set-ID writer execution is rejected.

The lease is runtime authority only. It adds no persisted record, schema field, canonical hash, or
migration, and it does not authenticate evidence or protect against a malicious same-UID process.
It enforces one cooperating writer rather than supporting shared-writer scheduling. Read-only
sessions remain integrity-validating but cannot publish; transient anchor publication may therefore
fail closed rather than wait. A crash may still leave a durable
`running` record, acquired repository destination, container, or quarantined workspace; stale-run
repair, resource recovery, retention, and an authorised retry/reaper owner remain open in Q-008 and
Q-018. Phase 1 and the public execution command remain open, including the production-HTTPS and
approved live-Docker evidence gates.

**Conditions for revisiting:** A supported non-POSIX host needs an equivalent fail-fast primitive;
measured parallel orchestration requires shared-writer scheduling; or a recovery protocol needs a
richer lease/transition record without weakening read-only inspection or existing evidence identity.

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
