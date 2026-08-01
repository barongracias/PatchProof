# Open Questions

## How to use this file

This file records consequential choices that are not yet supported by enough
evidence. Defaults are working assumptions that allow reversible progress; they are
not accepted architecture decisions. When a choice is resolved, add an ADR to
[13_DECISION_LOG.md](13_DECISION_LOG.md), link it here, and mark the question
`Resolved` without deleting the original uncertainty.

Decision deadlines are phase gates from
[09_IMPLEMENTATION_PLAN.md](09_IMPLEMENTATION_PLAN.md). If evidence is unavailable
at a gate, use the stated conservative default and record that outcome rather than
quietly expanding scope.

## Q-001 — Which initial SWE-bench-style task subset should be used?

**Status:** Open  
**Why it matters:** Task selection determines feasibility, failure-mode coverage,
external validity, leakage risk, runtime, and redistribution obligations. A
convenient subset can overrepresent small, deterministic, well-tested fixes.  
**Current default assumption:** Build a small pipeline-validation slice first, then
freeze a roughly 20–50-task Python/pytest analysis set. Prefer reproducible base
commits, clear issues, bounded setup, valid independent oracles, diverse
repositories and failure types, and licenses compatible with the chosen access
model. Do not choose tasks based on observed PatchProof performance.  
**Evidence needed:** Per-task base reproduction results; setup/runtime/resource
cost; issue and oracle audit; repository/task similarity and leakage checks; patch-
failure diversity; license and dataset terms; expected model pretraining exposure.  
**Decision deadline:** Select the pipeline-validation slice before Phase 1 exits;
freeze the analysis subset and exclusions before Phase 3 exits.

## Q-002 — Should the primary coding-agent integration use an SDK or CLI?

**Status:** Open  
**Why it matters:** The boundary affects trace completeness, cancellation, budget
control, authentication, portability, provider coupling, and how closely PatchProof
captures a real user workflow.  
**Current default assumption:** Keep the core adapter independent of the transport.
Invoke a subprocess CLI only if it can disable native side effects and use
PatchProof's broker, or if a separately reviewed containment boundary isolates
repository commands from provider credentials and trusted host state. Otherwise
prefer a bounded SDK or import completed runs; a wrapper around an unrestricted
CLI is not sufficient.  
**Evidence needed:** A time-boxed spike measuring event completeness, raw-event
access, streaming/cancellation, patch extraction, retry semantics, cost/token
metadata, secret handling, version pinning, and testability with offline fixtures;
it must also demonstrate side-effect mediation, credential separation, and
containment or explicitly select import-only operation.  
**Decision deadline:** Before implementing the production adapter in Phase 2.

## Q-003 — What is the exact trace-normalization format?

**Status:** Open  
**Why it matters:** Trajectory analysis, replay, cross-agent comparison, schema
migration, and auditability all depend on a stable event envelope that does not
erase provider-specific evidence.  
**Current default assumption:** Use an append-only, versioned JSONL stream with a
small normalized envelope: run ID, monotonic sequence number, event ID/type,
wall-clock timestamp, optional monotonic offset, actor, tool category, parent/span
links, status, redacted input/output summary, artefact references, usage, and raw-
payload reference. Preserve unknown raw event types rather than dropping them.  
**Evidence needed:** Map complete recorded trajectories from the primary adapter;
identify ordering gaps, streaming fragments, large/binary output, retries, parallel
calls, redaction needs, clock behavior, and migration cases; prototype derivation of
the required trajectory metrics.  
**Decision deadline:** Freeze version 1 before Phase 2 exits and before collecting
the analysis corpus.

## Q-004 — Which Python mutation-testing library should be used?

**Status:** Open  
**Why it matters:** Library choice controls supported syntax, selection granularity,
operator meaning, pytest integration, runtime, output structure, and the ability to
distinguish invalid, equivalent, timed-out, killed, and surviving mutants.  
**Current default assumption:** Do not add a mutation dependency during the
foundation phase. In Phase 4, spike a small shortlist of maintained Python tools on
representative pinned repositories; wrap the chosen engine behind a replaceable
interface and enable only relevant, versioned operators.  
**Evidence needed:** Compatibility with Python 3.12 and target repositories;
targeted-file/line support; machine-readable results; operator documentation;
pytest behavior; runtime and timeout control; handling of invalid/equivalent
mutants; maintenance and license status.  
**Decision deadline:** Before mutation testing enters the Phase 4 verifier; it is
not required for the first deterministic vertical slice.

## Q-005 — What makes a generated verification test valid?

**Status:** Open  
**Why it matters:** An invalid or flaky generated test can turn model speculation
into a false rejection. Using hidden or gold data to validate it can also leak the
benchmark answer into the verifier.  
**Current default assumption:** Require source-linked behavioural claims, static
and collection checks, execution in isolation, no production-code mutation,
expected base behavior where the claim implies a reproducible defect, and repeated
fixed-environment stability. The deployed verifier must not use hidden tests or a
gold patch. Offline evaluation may independently adjudicate validity after the
verifier decision, without feeding that information back into the run. Unresolved
tests are excluded from risk evidence and recorded as invalid or indeterminate.  
**Evidence needed:** Annotator agreement on a development sample; false-oracle and
flake rates; behavior on base and independently accepted development candidates;
examples where the base cannot reproduce the issue; isolation and contamination
tests; sensitivity of detection and false rejection to each validation gate.  
**Decision deadline:** Policy version 1 before generated tests can affect a Phase 4
risk assessment; freeze it before held-out Phase 5 runs.

## Q-006 — How should verification evidence become a risk assessment?

**Status:** Open  
**Why it matters:** Aggregation determines `accept`/`flag`/`abstain`/`inconclusive`
behavior,
calibration, interpretability, missing-evidence handling, and whether correlated
findings are counted more than once.  
**Current default assumption:** Start with a documented rule/evidence-tier policy:
confirmed executable contradictions dominate; invalid/infrastructure evidence
cannot increase patch risk; correlated findings are grouped; missing required
evidence can trigger abstention; and any numerical risk is calibrated separately
from severity. Retain findings even when the policy outcome is unchanged.  
**Evidence needed:** Development-set feature distributions and labels; dependency
between finding types; decision-curve trade-offs; calibration and coverage at
candidate thresholds; reviewer interpretation; failure analysis for conflicting
and missing evidence.  
**Decision deadline:** Choose policy version 1 before Phase 4 exits; freeze its
thresholds and abstention rules before held-out Phase 5 evaluation.

## Q-007 — Does the first release need a learned risk model?

**Status:** Open  
**Why it matters:** A learned model could improve combination or calibration, but a
small correlated corpus invites overfitting, unstable estimates, leakage, and an
opaque portfolio claim.  
**Current default assumption:** No. Ship and evaluate deterministic features plus a
transparent fixed policy. Treat simple post-hoc calibration as distinct from a
learned correctness model and fit it only on a separate development split.  
**Evidence needed:** Enough independent tasks and naturally diverse candidate
patches; a fixed non-learned baseline; nested leakage-safe validation; calibration
and decision-value improvement with uncertainty; stable performance under
repository/task shift; interpretability and maintenance analysis.  
**Decision deadline:** Reconsider only after Phase 5 results; it is not a blocker for
the first release.

## Q-008 — What should be the canonical storage format?

**Status:** Open  
**Partial decision:** [ADR-015](13_DECISION_LOG.md#adr-015--canonical-task-input-identity-version-1)
freezes the first task-input canonicalization and hashing algorithm.
[ADR-022](13_DECISION_LOG.md#adr-022--bounded-local-verification-run-lifecycle-store)
fixes a bounded known-run layout and one orderly terminal commit.
[ADR-023](13_DECISION_LOG.md#adr-023--injected-invocation-before-public-execution-composition)
adds the failed-acquisition root and its additive version-1 reader rule.
[ADR-024](13_DECISION_LOG.md#adr-024--explicit-local-artefact-root-writer-sessions)
fixes the local single-writer/read-only session contract without changing persisted schemas.
Checkpointing, process-crash recovery, stale-running repair, retention operations, migrations,
shared-writer concurrency, discovery, complete transitive inventories, and the need
for a SQLite index remain unresolved.

The current Phase 1 slice references the pre-existing submitted-patch artefact and
writes canonical execution/test/batch records plus diff, bounded stdout/stderr
prefixes, JUnit when reserved capture succeeds, and workspace-export evidence
through the local content-addressed store. Export metadata embeds the complete
logical export policy and validates its hash/version. The materialisation record
does not yet embed a materializer/apply-policy version or hash, the complete
workspace-runtime policy, or its trusted Git executable digest, so that policy
provenance remains incomplete. The slice also writes an incremental attempt index
and returns the latest durable reference on typed mid-batch failure. Those records
are host-path-free and content-identified. ADR-022 fixes their bounded known-run
anchor layout and orderly atomic publication protocol; checkpoint/recovery,
retention/migration, broader inventory, and optional-index layouts remain open.

ADR-023 adds a third evidence-root kind, `repository_acquisition_failure`, and a fourth evidence-
coverage value when the no-root state is counted. Its `repository-acquisition-failure-v1` wrapper
binds the failed attempt and cleanup disposition to run/task/candidate/base/patch and repository-spec
identities. `create_new` rejects replay of an existing start. Those ADR-023 changes do not
themselves supply a writer lock, root the canonical task/candidate input records, or define
successful repository-store retention.

ADR-024 separately requires every local artefact-store handle to declare writable or read-only mode.
A writable session holds one fail-fast POSIX non-blocking exclusive lock on the validated root
directory descriptor until close; read-only sessions require existing layout, create nothing, and
remain lock-free. Mutations assert the live authority before effects. This enforces the supported
one-writer model but adds no record, PID/age heuristic, stale-lock deletion, recovery, shared-writer
protocol, or same-UID security guarantee.
Operation borrows retain authority through each complete effectful boundary and serialize close.
Writable use requires reliable native directory-`flock` semantics on a local filesystem. The
current measurement is macOS-only; local Linux remains intended but unmeasured, and network or
user-space filesystem locking is unsupported.

ADR-021 adds canonical runner-owned configuration and verification-input preimages
plus a factory that derives both hashes and rejects raw-run use at the
`OriginalTestRunner` boundary. ADR-022 adds a separate local store that writes those
records before execution, reloads them by a known run ID, validates the
identity-bearing original-test evidence graph when a durable root is supplied,
and publishes exactly one orderly completed or failed final anchor. ADR-023 extends that validation
to the run-bound failed-acquisition graph and supplies conservative known-run inspection. ADR-024
serializes cooperating local writers and leaves inspection concurrent. The
configuration still does not attest to
policies hidden behind injected acquisition, workspace, cleanup, or Docker-control
services when their records omit those facts. The store has no checkpoint,
crash-resume, stale-run repair, shared-writer, migration, retention, discovery, or
complete transitive-inventory protocol, and its start bundle identifies rather
than independently roots the canonical task and candidate records. Q-008
therefore remains open.

**Accepted boundary:** ADR-006 fixes local versioned files as canonical and permits
only a rebuildable SQLite index; ADR-022 fixes the bounded start/final file schemas,
layout, and atomic-write protocol; ADR-023 additively widens the version-1 root manifest with the
failed-acquisition wrapper and specifies fail-closed older-reader behaviour; ADR-024 fixes explicit
writable/read-only handles and the root-exclusive writer lease. This question now
covers extension schemas and
layouts for checkpoint/recovery, retention/migration, complete inventories, and
whether the optional index is needed.
**Why it matters:** Storage affects reproducibility, append safety, schema
migration, large artefacts, inspection, concurrent writes, queries, and whether
published result bundles remain usable without a service.  
**Current default assumption:** Canonical versioned JSON for bounded records,
append-only JSONL for event streams, and content-addressed files for patches, logs,
reports, and large payloads. Use atomic local writes and manifest hashes. A local
SQLite database may be a rebuildable query index, not the sole provenance source;
no managed database is needed for the MVP. Permit one fail-fast writable session per artefact root
and concurrent lock-free read-only sessions. Shared-writer scheduling is unsupported; recovery must
not infer safety from a PID, age, or deleted lock path.

**Evidence needed:** Representative trace/log sizes; crash and resume behavior;
concurrent-run requirements; query patterns; migration prototype; hash and atomic-
write tests; performance of rebuilding an optional index from canonical artefacts.  
**Decision deadline:** Freeze the canonical Phase 1 layout before collecting
non-fixture agent runs; decide whether an SQLite index is needed after Phase 3
querying experience.

## Q-009 — When, if ever, should execution move from local Docker to Cloud Run Jobs?

**Status:** Open  
**Why it matters:** Managed jobs could add parallel capacity and operational
consistency, but also introduce cloud cost, permissions, networking, secret,
storage, observability, and reproducibility complexity without automatically
providing a complete hostile-code boundary.  
**Current default assumption:** Local Docker only through the MVP and evaluation
foundation. Preserve a narrow runner interface and environment identity so a later
backend is possible, but add no cloud infrastructure now.  
**Evidence needed:** Measured local queue time, runtime distribution, concurrency,
resource failures, collaboration needs, artefact-transfer volume, cost model,
Cloud Run isolation/limit fit, egress/network requirements, and threat-model review.  
**Decision deadline:** Revisit after Phase 5 resource measurements or earlier only
if local execution blocks the frozen experiment; managed execution is not required
for Phase 6.

## Q-010 — Which human-facing report renderer comes first?

**Status:** Resolved by
[ADR-020](13_DECISION_LOG.md#adr-020--progressive-disclosure-cli-and-static-report-presentation):
versioned report data is authoritative and Markdown is the first renderer. The
remaining follow-up is when, if ever, representative evidence justifies static
HTML.

**Why it matters:** Markdown is simple, diffable, and portable; static HTML can make
evidence navigation, long logs, calibration graphics, and trace timelines easier.
Multiple renderers can drift unless they share one report model.  
**Decision:** Keep versioned machine-readable report data as the source, implement
Markdown first, and add static HTML as a pure renderer only when the CLI/report
content is stable and user evidence shows a navigation need. Static HTML remains
offline and usable without JavaScript; no bespoke dynamic frontend is planned.

**Evidence needed:** Fixtures for every policy outcome and partial failure;
summary-to-raw-evidence reachability; Markdown/HTML parity for outcome, stages,
reason ordering, links, and report identity; scanability without raw logs;
accessible semantic navigation and non-colour status cues; offline portability;
pilot feedback and maintenance cost.  
**Follow-up deadline:** Implement Markdown before Phase 4 exits; decide whether
static HTML is justified before the Phase 6 public demo.

## Q-011 — When should a GitHub Action be introduced?

**Status:** Open  
**Why it matters:** CI integration is valuable for real workflow feedback but can
execute untrusted pull-request code near tokens and secrets, consume substantial
time, and turn an uncalibrated score into a de facto merge gate.  
**Current default assumption:** Build the stable local CLI first. Consider a manual
or explicitly triggered, advisory, least-privilege action after Phase 5; do not make
it a required status check in the initial pilot. Candidate code receives no
repository or model secrets.  
**Evidence needed:** CLI stability; verifier latency and cost distribution; action
permission/event threat analysis, especially forked pull requests; artefact and
cache design; cancellation/concurrency behavior; reviewer demand and false-alarm
rate.  
**Decision deadline:** Go/no-go before Phase 6 pilot packaging; blocking-gate status
requires later operating evidence and a separate ADR.

## Q-012 — Which license should PatchProof use?

**Status:** Open  
**Why it matters:** The project license affects adoption, contributions, patent
terms, compatibility with dependencies and bundled assets, and the ability to
publish a reproducible demonstration.  
**Current default assumption:** Design for a permissive open-source release, with
Apache-2.0 as a working candidate because explicit patent terms may be valuable.
Do not add a license or claim rights over third-party datasets until ownership and
compatibility are reviewed.  
**Evidence needed:** Project-owner preference; employer/institution obligations;
dependency and copied-asset licenses; contributor policy; patent-term preference;
legal review where appropriate.  
**Decision deadline:** Before accepting external contributions or making the first
public release, whichever occurs first.

## Q-013 — What benchmark data may be redistributed?

**Status:** Open  
**Why it matters:** Repository code, issue text, candidate patches, generated tests,
trajectories, and hidden oracles may have different licenses, privacy concerns, or
benchmark terms. An open repository does not imply permission to repackage all
inputs and outputs.  
**Current default assumption:** Publish PatchProof-authored schemas, scripts,
aggregate results, and metadata only when permitted. Prefer manifests that fetch
source material from its authorized origin and verify hashes. Do not redistribute
repository snapshots, hidden tests, third-party patches, or raw trajectories until
the rights and sensitive-data review is complete.  
**Evidence needed:** Repository and benchmark licenses/terms; issue-content and
patch provenance; generated-test ownership; model/provider data terms; secret,
personal-data, and proprietary-content scan; feasibility of fetch-by-reference and
redacted artefact bundles.  
**Decision deadline:** Per-source approval before Phase 3 corpus publication; a
complete distribution matrix is required before Phase 6 public artefacts.

## Q-014 — What should be the primary evaluation endpoint and operating threshold?

**Status:** Open  
**Why it matters:** Selecting metrics or thresholds after seeing held-out outcomes
creates optimistic estimates. A verifier can trade incorrect-patch recall against
false rejection and abstention in materially different ways.  
**Current default assumption:** Treat incorrect-patch detection at a predeclared,
abstention-capable operating point as the primary decision evaluation, with
precision, recall, false-rejection rate, coverage, calibration, latency, and cost
reported together. Do not collapse this to one unsupported composite score.  
**Evidence needed:** Intended maintainer loss trade-offs; class prevalence in the
frozen corpus; development-set precision/recall/coverage curves; calibration sample
adequacy; pilot tolerance for false alarms and abstentions.  
**Decision deadline:** Declare the primary endpoint before Phase 5 analysis begins;
freeze the threshold using development data before any held-out verifier run.

## Q-015 — How should independent correctness adjudication work?

**Status:** Open  
**Why it matters:** Verifier metrics are only as defensible as labels. Hidden tests
can be incomplete, requirements ambiguous, and infrastructure failures mistaken for
patch defects.  
**Current default assumption:** Use a frozen oracle plus structured manual review
for conflicts, with `correct`, `incorrect`, and `indeterminate` outcomes. Keep
adjudicators blind to the PatchProof risk score where practical, require evidence
links and rationale, and preserve initial disagreement and resolution.  
**Evidence needed:** Annotation guide trial; inter-annotator disagreement on a
development sample; common oracle ambiguities; time per adjudication; escalation
process; policy for flaky/pre-existing failures and prohibited test edits.  
**Decision deadline:** Policy version 1 before Phase 3 labels are frozen and before
any task enters the held-out evaluation set.

## Q-016 — What artefact retention and deletion policy should apply?

**Status:** Open  
**Why it matters:** Raw logs, trajectories, patches, generated tests, and repository
excerpts may contain secrets, personal data, proprietary code, or licence-restricted
material, while reproducible experiments need durable evidence and storage has a
real cost.  
**Current default assumption:** Treat the 30-day raw and 90-day sanitised retention
periods in the security document as a proposal, not an implemented promise. Keep
local artefacts owner-only, publish nothing without an allowlist review, and make
manual deletion include blobs, caches, and indexes until an accepted automated
policy exists. The Phase 1 original-test slice now retains exact bounded stdout and
stderr prefixes with total-byte and truncation metadata, exact JUnit bytes only when
the reserved bounded capture succeeds, and exact canonical-diff and export-manifest
bytes. No automatic retention or verified deletion operation has been implemented.

**Evidence needed:** Expected artefact volume; repository and provider terms;
privacy/consent requirements; secret and personal-data scans; reproduction needs;
backup/index behavior; deletion verification; and pilot-user expectations.  
**Decision deadline:** Before collecting non-fixture agent trajectories in Phase 2;
review again before any external pilot or public reproducibility bundle.

## Q-017 — Which pinned local image and daemon evidence close the Phase 1 Docker gate?

**Status:** Open

**Why it matters:** The Docker runner verifies a detailed effective configuration,
but fake-client tests cannot show that a real daemon and fixture image accept those
settings or enforce the expected runtime behavior. Image configuration, daemon
version, operating system, and supported resource features can all change the
result. Pulling an arbitrary image merely to make the test run would weaken supply-
chain provenance and the no-network execution policy.

**Current default assumption:** Select one small, redistributable Python/pytest
fixture image with a reviewed build provenance, immutable named `sha256` digest, no
unexpected configured environment or volumes, and all test dependencies already
present. Load it through an explicit trusted operator step rather than from the test
suite. Run the opt-in adversarial and clean-state repeatability tests through direct
non-symlinked Docker executable/socket paths, retain image/daemon identities and raw
outcomes, and keep any unsupported mandatory control as a capability failure rather
than a warning. No image pull is automatic.

**Current evidence:** The Docker lifecycle and configuration checks have adversarial
fake-client coverage. Two live-daemon tests exist for restriction/cleanup behavior
and timeout cleanup, but both currently skip because no approved pinned image is
locally available. No live-Docker success is claimed.

**Evidence needed:** Reviewed image recipe, license and digest; local image-inspect
record; Docker client/daemon and platform identity; successful non-root, root-read-
only, network-denied, environment-isolated, writable-workspace/tmpfs, resource, log,
timeout, and exact orphan-cleanup observations; repeated clean-state execution; and
classified evidence for any unsupported daemon feature.

**Decision deadline:** Before Phase 1 exits or any repository execution is presented
as a measured end-to-end capability.

## Q-018 — What controls unblock the public Phase 1 execution command?

**Status:** Open

**Why it matters:** The injected invocation service can connect already constructed policies and
components, but a public `patchproof verify` command would become the authority for networking,
host tools, Docker, storage coordination, cancellation, and runtime cleanup. A thin CLI cannot make
missing policy or recovery semantics safe merely by selecting defaults.

**Current default assumption:** ADR-024's exclusive local writer session satisfies the storage
exclusion prerequisite, but do not expose the execution command until a small versioned production
profile supplies a canonical trusted-host allowlist and all acquisition/workspace/export/Docker/
JUnit bounds; verifier-source and tool identities are observed by trusted collectors; outer
run/phase deadlines and signal cancellation have truthful terminal semantics; successful acquired
stores have an explicit lease, retention,
quarantine, and recovery owner; secondary cleanup failures have host-path-free durable evidence; and
retained workspace/control handles remain runtime-only under an authorised reaper/retry owner. Keep
`patchproof run inspect` read-only and
keep `VerificationInvocation` injectable meanwhile. A developer-preview command, if introduced before
the measured gate closes, must be explicit, non-root, risk-acknowledged, and must not be presented
as hostile-code containment or a correctness verdict.

**Current evidence:** Safe candidate ingestion, fresh-run rejection, pre-network command preflight,
typed orderly finalization, failed-acquisition rooting, fail-after-publication reload, and
conservative inspection have unit/adversarial coverage. Explicit writable/read-only store modes,
fail-fast cross-process writer exclusion, post-close/process-exit reacquisition, close-on-exec,
forked-process use rejection, mutation-authority checks, and concurrent read-only inspection have
automated coverage. Deterministic threaded tests also prove that close cannot release writer
authority during blob or start-anchor publication. There is no outer invocation deadline,
signal cancellation finalizer, successful-acquisition cleanup lease, host-path-free durable
secondary-cleanup failure record, authorised runtime cleanup owner, trusted source/tool collector,
production HTTPS measurement, or approved live-Docker result.

**Evidence needed:** Fault injection at every remaining composition boundary and signal point;
deadline tests that prove no live container/workspace deletion; acquisition-retention,
interrupted-acquisition quarantine, host-path-free secondary-cleanup failure-evidence persistence,
runtime-owner retry, and startup-recovery tests;
reviewed default-policy identity; source/tool observation tests; and the
production HTTPS/live-Docker repeatability evidence required by Q-017.

**Decision deadline:** Before adding `patchproof verify` or describing Phase 1 as complete.

## Resolution template

When closing a question, append:

```text
Resolution: <short decision>
Resolved on: YYYY-MM-DD
ADR: ADR-NNN in agents/13_DECISION_LOG.md
Evidence: <artefact or experiment references>
Residual uncertainty: <what remains unknown>
```
