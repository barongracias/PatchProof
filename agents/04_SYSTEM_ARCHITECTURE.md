# System architecture

Status: accepted architecture for the Python/pytest MVP. This document is the
source of truth for component boundaries. A deterministic Phase 1 slice now
implements repository acquisition, exact base/candidate materialisation,
tracked-content export, constrained local-Docker execution, and pytest JUnit
evidence recording plus bounded known-run lifecycle persistence. Local artefact access now has
explicit root-exclusive writer and lock-free read-only sessions. The broader
context, verifier, risk, and report pipeline is
still proposed; this document must not be read as evidence that those components
or a complete end-to-end CLI are implemented.

## Architectural goals

PatchProof independently evaluates a **candidate patch** for a **task** at a
specific **base commit**. It should produce a reproducible **verification report**
and **risk assessment** backed by stored evidence, not an unsupported model
opinion. A task contains an issue and repository coordinates; an agent run may
also contribute a trajectory, but a candidate patch must remain verifiable when
no trajectory is available. One invocation is tracked by a **verification run**;
it is not the same as a patch-producing agent run or a multi-task experiment run.

The MVP follows these principles:

- keep orchestration, execution, evidence collection, and policy separate;
- prefer deterministic checks before model-dependent analysis;
- treat repositories, patches, dependencies, tests, and generated code as
  untrusted inputs;
- make every material result traceable to a command, configuration, tool
  version, environment image, and artefact;
- use small replaceable components connected by versioned data contracts;
- keep provider-specific agent and model details behind adapters;
- preserve an explicit inconclusive or abstain outcome when evidence is missing;
- do not repair the candidate patch in the verification pipeline.

Security controls and limitations are defined in
[11_SECURITY_AND_SANDBOXING.md](11_SECURITY_AND_SANDBOXING.md). Conceptual data
contracts are defined in
[05_DATA_MODEL_AND_SCHEMAS.md](05_DATA_MODEL_AND_SCHEMAS.md).

## Component view

```mermaid
flowchart LR
    Input[Task manifest<br/>candidate patch<br/>optional trajectory]

    subgraph Control[Deterministic control plane]
        Ingest[Task ingestion and validation]
        Orchestrator[Experiment orchestrator]
        Checkout[Repository checkout]
        Apply[Patch application and edit integrity]
        Context[Repository context builder]
        Trace[Trace normaliser]
        Risk[Risk aggregator and decision policy]
        Report[Report generator]
    end

    subgraph Reasoning[Optional model-dependent services]
        Claims[Behavioural claim extractor]
        TestDesign[Targeted test proposer]
        Explanation[Evidence summariser]
    end

    subgraph Sandbox[Isolated execution plane]
        Environment[Environment preparation]
        Baseline[Base-commit test runner]
        Candidate[Candidate-patch test runner]
        Verifiers[Regression, mutation, coverage,<br/>test-integrity and targeted checks]
    end

    subgraph Data[Local persistence]
        Metadata[Versioned metadata and index]
        Artefacts[Content-addressed logs, patches,<br/>traces, tests and reports]
    end

    Input --> Ingest --> Orchestrator
    Orchestrator --> Checkout --> Environment
    Checkout --> Baseline
    Checkout --> Apply --> Candidate
    Environment --> Baseline
    Environment --> Candidate
    Environment --> Verifiers
    Checkout --> Context
    Apply --> Context
    Context --> Claims --> TestDesign
    TestDesign --> Verifiers
    Baseline --> Verifiers
    Candidate --> Verifiers
    Input --> Trace
    Baseline --> Artefacts
    Candidate --> Artefacts
    Verifiers --> Artefacts
    Trace --> Artefacts
    Ingest --> Metadata
    Orchestrator --> Metadata
    Artefacts --> Risk
    Metadata --> Risk
    Risk --> Report
    Artefacts --> Report
    Artefacts -. evidence references .-> Explanation
    Explanation --> Report
    Report --> Artefacts

    GitHub[Future GitHub integration] -. submits task and patch .-> Ingest
    Report -. status and report link .-> GitHub
```

The arrows show logical dependencies, not permission to bypass the sandbox.
For example, proposed tests enter the isolated execution plane as untrusted code;
the model-dependent service never executes them directly.

### Implemented Phase 1 execution slice

The currently composable path is deliberately narrower than the full diagram:

```mermaid
flowchart LR
    Manifest[Validated task manifest] --> Acquire[HTTPS Git acquisition]
    Patch[Immutable patch artefact] --> Pair[Base/candidate materialiser]
    Acquire --> Bare[Acquired bare object store]
    Bare --> Pair
    Pair --> Control[Separate run-local Git control repositories]
    Control --> Export[Stage-zero tracked-content exporter]
    Export --> Tree[Fresh .git-free execution tree per command]
    Tree --> Docker[Constrained local Docker lifecycle]
    Docker --> Streams[Bounded stdout/stderr]
    Docker --> JUnit[Reserved JUnit XML]
    Streams --> Records[ExecutionResult and TestResult records]
    JUnit --> Records
    Records --> Artefacts[Content-addressed evidence and batch index]
    Artefacts --> RunStore[Known-run start and final anchors]
```

`GitRepositoryAcquirer` accepts only a curated, credential-free HTTPS origin and
an exact full commit. It creates a bare object store without a checkout and emits
host-path-free success or failure evidence. `WorkspaceMaterializer` then creates
distinct standalone base and candidate control repositories. Their primary
object databases and index state are run-local; an alternates file points at the
acquired store, which the command surface treats as read-only. The candidate is
bound to the exact task, commit, patch digest, and byte count, checked with the
non-repairing apply policy, then applied only to its own index. A failed
`git apply --check` is classified as patch rejection only after PatchProof proves
that HEAD, the clean worktree, the stage-zero index, and the index tree still equal
the exact base. A failed health check or Git command/controller/inspection failure
after a successful check is infrastructure failure; candidate-specific forbidden
or invalid resulting state remains a typed patch-validation failure.

Control repositories contain `.git` and are never mounted into Docker.
`WorkspaceExporter` revalidates the stage-zero index, exact worktree contents,
commit, and tree; rejects untracked, special, colliding, cross-device, or unsafe
paths; and copies only approved regular files and internal symlinks into a fresh
owner-only tree. It retains executable and symlink semantics and emits a
canonical content manifest plus host-path-free export metadata. The version-2
export policy persists a manifest-byte ceiling within a 64 MiB verifier safety
maximum; both exporter and consumer enforce it before manifest persistence or
parsing. Each declared
command receives a fresh base or candidate export, so commands do not share
filesystem mutations.

`OriginalTestRunner` currently supports direct `pytest` and
`python -m pytest` argument vectors. It runs all baseline commands and then all
candidate commands, reserves one fixed result path, adds deterministic JUnit
instrumentation, and records exact bounded stdout/stderr prefixes with observed
byte and truncation metadata, exact JUnit bytes when reserved capture succeeds,
parsed test aggregates, acquisition and materialisation records, export records,
the submitted patch, canonical diff, and a paired batch index in the artefact
store. It writes an incremental attempt index after each command and returns its
latest durable reference on a typed mid-batch failure, so completed and partially
exported evidence remains addressable. JUnit is parsed only when bounded,
inode-revalidated XML is structurally self-consistent; terminal prose is never
interpreted as a passing test result. Inode continuity does not prove authorship:
repository code runs as the same UID and can write the reserved file. JUnit is
therefore structured framework-reported evidence rather than an independent
oracle.

`ingest_patch_candidate` now reads one explicit local regular file through a bounded,
identity-stable descriptor, requesting `O_NOFOLLOW` where the platform provides it and always
performing pre/post path and descriptor identity checks. It retains exact bytes, derives a versioned
candidate identity, and persists both the patch and canonical candidate record without automatically
persisting the supplied source-path argument. Caller-supplied `importer_version` is trusted persisted
metadata and must remain free of paths and secrets. This boundary validates file/byte identity, not
unified-diff syntax or applicability;
exact materialisation performs those checks later. The execution path then begins from the loaded
task and candidate plus a factory-produced `VerificationRunCreation`. `VerificationInvocation` is a thin injected
application service: it creates a fresh durable start, preflights every supported pytest command
before network access, acquires the repository, calls `OriginalTestRunner`, and attempts one terminal
publication for each classified orderly component outcome. Clock failures, process interruption, and
an unprovable final publication can leave the durable start in `running`. A failed acquisition is
never passed to the runner; its bounded
attempt and cleanup disposition are wrapped in a run-bound acquisition-failure root. Patch,
materialisation, original-test, and unexpected boundary failures keep distinct lifecycle kinds.
An interruption during acquisition may instead leave a running start plus an unrooted partial
destination. Host-path-free durable cleanup-failure evidence and an authorised retry/reaper owner
are not yet composed.

`LocalArtifactStore` requires an explicit mode. A writable session validates or creates its
owner-only layout, then holds a fail-fast POSIX non-blocking exclusive `flock` on the validated root
directory descriptor for its entire lifetime. Candidate ingestion, run creation/finalisation, and
original-test evidence writes reassert that authority before effects. A read-only session requires
the layout to exist, creates nothing, takes no lock, and can inspect stable published state while a
writer is active. It fails closed on a transient anchor-publication or integrity anomaly rather than
waiting or inventing state.
Effectful store, ingestion, run-store, original-test, and invocation operations retain the session
authority through their complete boundary; close waits for in-flight operations and cannot release
the lease during publication or execution.
Normal close or process crash/exit releases the kernel lock after the last inherited descriptor
closes; close-on-exec and rejection of fork-inherited use reduce accidental retention. This is
single-writer coordination, not recovery, authentication, shared-writer scheduling, or protection
from a malicious same-UID process.

Writable use requires a reliable local filesystem with native directory-`flock` semantics. This
slice is measured on macOS; local Linux is the intended counterpart but remains unmeasured, and
network, FUSE, and other user-space filesystems are unsupported.

The factory binds a caller-asserted clean verifier source revision,
canonical runner-owned configuration, task revision, candidate, image digest,
module/risk-policy state, and caller-asserted tool versions; it derives both
hashes instead of accepting them from a caller. `OriginalTestRunner` strictly
revalidates the complete bundle, rederives its input from the supplied
task/candidate/configuration, and refuses a raw run record. Acquisition and
execution components exist, but one public
execution command does not yet construct reviewed production policies or compose every input,
lifecycle transition, finding, risk
assessment, and report. Production HTTPS
acquisition has adversarial fake-runner coverage; real-Git integration uses a
separate local fixture handle that cannot be selected by a production manifest.
The Docker lifecycle has extensive fake-client tests, but no live container run
has been measured against a locally available pinned image.

## High-level execution sequence

1. **Ingest and freeze inputs.** Hold one writable artefact-root session before persisted input or
   run-state mutation. Validate the task manifest, resolve the base
   commit, retain and hash the exact candidate bytes, record the issue verbatim, hash all
   inputs, capture the verifier configuration, derive its versioned hash and the
   wider verification-input hash, and create an invocation-specific
   `VerificationRun`. A source identity declared dirty is rejected; cleanliness
   itself remains asserted until a trusted source inspector is implemented. Do
   not expose benchmark gold patches or hidden-test
   outcomes to verification components.
2. **Prepare an immutable base.** Fetch or use an approved repository store,
   verify the requested full commit object ID, create clean isolated control
   repositories, and select
   a trusted image pinned by digest. Repository acquisition happens outside the
   runtime container under the curated HTTPS-only, no-credential Git policy in
   the security document. Repository-authored environment builds are deferred
   until a separate constrained builder is designed and tested.
3. **Establish the baseline.** In a fresh tracked-content export of the clean
   base-commit workspace, run the declared
   original test commands and record exact commands, exit codes, timing, resource
   status, and logs. A broken or non-reproducible baseline is an environment or
   task condition, not automatically a candidate-patch failure.
4. **Materialise the candidate.** Create a separate control repository from the
   same base, apply the candidate patch without fuzzy or implicit conflict
   resolution, and calculate changed files and lines. Record patch-application
   evidence and, once its verifier is implemented, test-integrity findings before
   treating test outcomes as trustworthy.
5. **Run candidate checks.** Export a fresh `.git`-free candidate tree per
   command and run the declared original test suite. Preserve results even when a
   command fails or times out. In the implemented pytest slice, semantic counts
   come only from validated JUnit XML; missing or invalid XML is inconclusive.
6. **Construct repository context.** Use deterministic search, diff analysis,
   symbol extraction, test mapping, and dependency metadata first. Produce a
   bounded, provenance-bearing context bundle rather than an undocumented prompt.
7. **Extract behavioural claims.** Translate the issue into testable claims and
   assumptions. This may use a model, but every claim retains its source span and
   uncertainty; ambiguous claims may force an abstention.
8. **Propose and validate targeted tests.** Select existing tests or propose new
   tests against the claims. Run generated tests in the same sandbox class as
   repository tests. Validate their syntax, isolation, determinism, relevance,
   and expected base-versus-candidate behaviour before treating them as evidence.
9. **Run verification modules.** Execute regression, changed-line coverage,
   mutation, edit-integrity, API-compatibility, and targeted behavioural checks as
   applicable. Modules emit findings and evidence references, not final verdicts.
10. **Ingest the trajectory when present.** Normalise the agent run into ordered
    trace events and derive process signals such as edits before reproduction,
    ignored failures, or premature termination. Missing traces reduce evidence
    coverage; they do not prove process quality or patch failure.
11. **Aggregate risk.** A versioned deterministic policy consumes explicit
    findings, missingness indicators, and any calibrated features. It returns a
    risk assessment, uncertainty information, and accept/flag/abstain/inconclusive
    policy outcome. Model prose is never itself decisive evidence.
12. **Render and persist.** Generate Markdown and, later, static HTML from the
    same report model. Store input hashes, result metadata, logs, tests, traces,
    configuration, tool versions, and the report before marking the run complete.

An experiment run repeats this sequence for a frozen task set and configuration.
Repetitions use explicit seeds and keep task variance distinct from stochastic
run variance.

### Human-facing stage projection

CLI progress and reports must derive seven presentation stages from the execution
records: **Inputs** (step 1), **Prepare** (step 2), **Baseline** (step 3),
**Candidate** (steps 4–5), **Verification** (steps 6–10), **Assessment** (step 11),
and **Report** (step 12). A stage is shown as `waiting`, `running`, `complete`,
`attention`, `stopped`, or `not_run`. This projection is for navigation and does
not replace component-specific lifecycle or failure states. In particular, stage
completion never asserts patch correctness; only the separate versioned risk
policy emits `accept`, `flag`, `abstain`, or `inconclusive`.

`patchproof run inspect` consumes the implemented conservative `RunSummaryProjection`; future
execution CLI and report renderers must consume the same semantics. Store loading first structurally
validates the complete reachable evidence graph, but the projection does not expose or interpret
child test-result semantics. Inspection marks the executed Baseline and Candidate stages as finished
without inferring pass/fail and reports adverse, missing, and conflicting signal counts as unknown.
It separately counts explicit capability warnings and never treats intentionally `not_run` later
stages as missing evidence. It never manufactures a risk-policy outcome or
report path. The default
view shows one line per stage, then the policy outcome, evidence coverage, at most
three key reasons, counts for additional adverse, missing, or conflicting
evidence, the logical report path, and one next action. Concise evidence sections
form the next level; commands, logs, hashes, full traces, and provenance stay in
linked appendices or raw artefacts. The eventual complete summary cannot suppress the presence or
count of material adverse or incomplete evidence merely to stay short; the current projection
explicitly marks unavailable child-level counts as unknown instead.

## Module boundaries

The intended `src/patchproof/` packages have the following responsibilities.
Dependencies should point toward schemas and narrow interfaces, not toward a
provider implementation.

| Package | Owns | Must not own |
|---|---|---|
| `artifacts` | Immutable content-addressed blobs, validated logical references, local integrity checks, explicit local read/write sessions | Task semantics, report claims, untrusted archive extraction by default |
| `tasks` | Manifest validation, repository coordinates, input hashing, task provenance | Checkout side effects, agent calls, risk decisions |
| `sandbox` | Acquisition, control/execution workspace lifecycle, patch application, container invocation, limits, command results | Behavioural interpretation, report prose, provider APIs |
| `context` | Diff-aware repository indexing, bounded context bundles, source references | Hidden benchmark data, patch modification, final risk policy |
| `agents` | Patch-producer and verifier-agent adapters, provider normalisation, budget accounting | Direct host execution, canonical result storage, final verdicts |
| `verification` | Test selection/generation workflow, test validation, regression, mutation, coverage and edit-integrity modules | Global policy thresholds, agent-provider logic |
| `traces` | Trace ingestion, event normalisation, ordering checks and process features | Replaying arbitrary commands by default, patch correctness verdicts |
| `risk` | Feature contract, missingness handling, calibrated aggregation and decision policy | Running tests, inventing findings, hiding uncertainty |
| `reports` | Report assembly and accessible offline Markdown/static-HTML rendering from stored records | Re-running checks, changing scores, unsupported claims |
| `cli` | Progressive stage status, run inspection, commands, configuration resolution, and exit status | Domain logic beyond composition or default raw-log dumping |

Cross-cutting schema definitions may live in a small shared module once the
conceptual schemas stabilise. Avoid a generic `utils` module: common code should
have a named responsibility such as hashing, clocks, artefact storage, or process
execution.

### Replaceable interfaces

Initial interfaces should be deliberately narrow:

- `TaskStore`: load and validate task manifests;
- `VerificationRunStore`: create, load, and finalise bounded invocation records
  without confusing them with agent or experiment runs; append/checkpoint and
  resume are future extensions;
- `RepositoryProvider`: acquire an exact commit and create isolated control
  workspaces; the implemented boundaries are `GitRepositoryAcquirer`,
  `WorkspaceMaterializer`, and `WorkspaceExporter`;
- `SandboxRunner`: execute an argument vector under a declared environment and
  resource policy, returning an `ExecutionResult`;
- `ContextBuilder`: create a bounded context bundle with source references;
- `PatchAgentAdapter`: invoke or import a patch-producing agent run;
- `VerifierAgentAdapter`: request structured claims or test proposals;
- `VerificationModule`: emit zero or more `VerificationFinding` records;
- `TraceAdapter`: convert provider events to canonical `TraceEvent` records;
- `RiskPolicy`: map findings and evidence coverage to a `RiskAssessment`;
- `ReportRenderer`: render a `VerificationReport` without changing its meaning;
- `ArtefactStore`: put and retrieve immutable blobs by digest.

These are conceptual protocols. Do not introduce a plugin framework, dependency
injection container, event bus, or distributed queue merely to represent them.

## Deterministic and model-dependent work

| Concern | Default mode | Notes |
|---|---|---|
| Manifest validation, hashing and provenance | Deterministic | Invalid or incomplete inputs fail early. |
| Checkout, patch application and diff integrity | Deterministic | Exact commits and patch bytes are preserved. |
| Test, coverage and mutation execution | Deterministic orchestration | Test programs may be flaky; repeated evidence must expose that uncertainty. |
| Repository search and structural indexing | Deterministic first | A model may rank already provenance-bearing context later. |
| Trace normalisation and basic process features | Deterministic | Semantic trace interpretation may be model-assisted and labelled as such. |
| Behavioural-claim extraction | Model-dependent initially | Structured output, source spans and abstention are required. |
| Targeted-test proposal | Model-dependent where templates or selection are insufficient | Proposed code is untrusted until independently validated. |
| Finding generation from executable checks | Deterministic | A model may explain a finding but cannot alter raw evidence. |
| Risk policy | Deterministic and versioned | A learned model is deferred until features and labels are credible. |
| Report rendering | Deterministic | Optional model summaries must be visibly attributed and evidence-linked. |

The system should still produce a useful partial report when model services are
disabled. Model failures become explicit missing evidence and may yield an
inconclusive assessment.

## Persistence and provenance

For the MVP, keep versioned JSON metadata and content-addressed artefacts. The
implemented bounded lifecycle store uses the SHA-256 of the externally known run
ID as a path-safe directory key; the unhashed run ID remains inside each validated
anchor. A local SQLite index may later make discovery easier, but must be
rebuildable from canonical records; no managed database is required. The current
layout is:

```text
artefacts/
  blobs/<sha256>
  verification-runs/<sha256-of-run-id>/start.json
  verification-runs/<sha256-of-run-id>/final.json  # only after orderly finalisation
```

Opening the local store is an explicit session boundary. Writable mode holds one non-blocking
root-directory `flock` until close and every mutation retains live authority through its full
operation. Read-only mode requires this layout to exist, never creates directories or blobs, and
remains lock-free for concurrent inspection. The lease is runtime coordination only; it adds no
persisted record or schema.

The anchors refer to canonical construction, root-manifest, and lifecycle records
in `blobs/`. The root manifest lists construction references, one optional
`original_test_batch`, `original_test_attempt`, or `repository_acquisition_failure` root, and
execution/test IDs. It is deliberately not
a flat inventory of every transitively referenced raw byte artefact.

Bounded captured stdout/stderr prefixes, traces, diffs, generated tests, coverage
data, and mutation outputs are stored as blobs referenced by digest. Metadata
records use repository-relative or store-relative locations, never
developer-machine absolute paths. Raw and rendered artefacts must be
distinguishable. Retention, redaction, and safe artefact extraction are security
concerns, not merely storage details.

Acquisition and materialisation emit host-path-free metadata, while their runtime
repository and workspace handles retain paths and are deliberately not
persistable. The implemented `OriginalTestRunner` stores canonical workspace
content manifests, export metadata with the complete logical export policy, the
canonical candidate diff, exact bounded test stdout/stderr prefixes, exact JUnit
bytes when reserved capture succeeds, `ExecutionResult` and `TestResult` JSON, and
a paired original-test batch index. The batch references the exact acquisition
attempt/success metadata, materialisation record, successful incremental attempt
record, exports, and executions. A typed failure carries the latest durable
attempt index on a mid-batch or final-batch persistence failure; it is failed when
fallback persistence succeeds and may otherwise be the preceding running or
successful index. There is no process-crash resume, stale-running repair,
cross-process discovery index, or shared-writer protocol. The exclusive local writer session only
enforces the supported one-writer model. The separate run store can bind that known
index into one orderly failed transition. Acquisition
command evidence stores stream digests and sizes rather than placing raw Git
streams in the artefact store. Cleanup status is independent of the primary process
terminal state, so an exited command cannot hide an unverified container cleanup.
When execution-tree removal is unsafe or fails, the typed in-process error retains
a runtime-only workspace lease so the caller can retry bounded removal after
independently establishing container absence; that lease and its host path never
enter persisted evidence. Control-workspace release failure similarly retains a
runtime-only `RetainedControlWorkspaces` handle containing the materializer/pair
release authority. `VerificationInvocation` exposes either handle only on runtime outcomes or
terminal exceptions; neither handle nor its host paths are persisted.

The runner-owned `OriginalTestHarnessConfiguration` is strict and immutable, with
no dedicated host-path, socket, environment, or credential fields. Its bounded
free-form labels and warnings still require trusted-producer sanitisation. It
covers the requested sandbox, UID/GID, writable tmpfs and explicit validated
shared-memory allocation, patch-read bound, runner version, and all pytest JUnit
parser limits. Fixed environment, command-instrumentation, and result-path
semantics are not separate configuration fields; the runner version and verifier
source identity bind them transitively. `VerificationInputIdentity` additionally binds the task revision,
candidate identity and format, caller-asserted clean verifier revision,
configuration hash, image, module schedule, evidence-only policy, and canonical
caller-asserted tool versions.
Both preimages carry explicit identity and canonicalization versions. They are
persisted before execution by `LocalVerificationRunStore` as content-addressed
records referenced from one canonical `start.json` anchor. The same store can
publish one `final.json` anchor after an orderly completed or failed transition.
Finalisation reloads and strictly validates the identity-bearing evidence graph rooted at a
complete original-test batch, partial attempt, or failed repository-acquisition wrapper, including
duplicated indexes, workspace exports, execution/test pairs, and their bindings to the run and
harness.
`completed` means the bounded workflow completed; it does not mean tests passed or
the patch is correct.

This narrow configuration does not claim that injected acquisition,
materialisation, export, cleanup, Docker-control, or trusted-tool services used
settings that the runner cannot inspect. Their existing evidence remains separate.
The store validates recorded policy evidence where it is reachable, but cannot
turn caller assertions or missing producer fields into observed provenance.

`LocalVerificationRunStore.create_new` rejects every existing start anchor, preventing accidental
replay of a known invocation while resume semantics remain undefined. That replay check is distinct
from the surrounding writable `LocalArtifactStore` session, which serializes cooperating
control-plane writers for the whole root on a fail-fast basis. Start and
final anchors use owner-only directories/files, no-follow bounded reads,
content-addressed child records, fsync, and atomic no-replace publication. They
prevent a torn orderly commit but are not a shared-writer, authentication, or
process-crash recovery protocol. Once start publication has returned, a later
crash before `final.json` leaves a running start record with no automatic
stale-run repair. Parallel writers cannot share one root; read-only inspection can.

## Local and future managed execution

The first implementation runs the control plane, artefact store, and
Docker-backed execution on a developer or CI host. The Docker client uses an
explicit trusted executable, explicit local Unix socket, and empty explicit
Docker configuration; it does not inherit ambient Docker configuration. Model
API calls, if used, originate from the trusted control plane with an allowlisted
configuration; no credentials enter the repository container.

Docker images must already exist locally under a named SHA-256 digest reference;
the executor uses pull denial and does not build or fetch images. The current
repository has not measured a live Docker execution because no approved pinned
fixture image was locally available. Directory and captured-output limits that
are enforced by host polling can overshoot between observations, Docker daemon
resource-feature support is not preflighted, and Docker is not a complete hostile-
code boundary. A per-invocation ownership label and exact configuration checks
protect normal cleanup, but there is no crash-recovery orphan-container reaper.
The storage field scopes the bind workspace; `/tmp` and `/dev/shm` are separately
recorded memory-backed allocations. When container absence is unverified, the
execution tree is retained under an unusable unpredictable quarantine rather than
being unlinked beneath a possible surviving bind mount.

Later, an execution request may be submitted to an ephemeral managed job such as
a tightly configured Cloud Run Job or VM-backed worker. The boundary should be a
serialised execution request plus immutable input digests and an execution result
plus artefact digests. Cloud scheduling, Kubernetes, and managed persistence are
not MVP components. Moving execution must not change task semantics or erase
environment provenance.

## Future GitHub integration

A future GitHub Action should be a thin adapter: resolve a pull request to a base
commit and patch, submit a PatchProof run, then publish a concise status and link
to the immutable report. It must not embed verification logic in workflow YAML,
silently grant forked code secrets, or make a blocking merge decision until the
policy has been calibrated and false-rejection behaviour measured. The CLI and
stored report remain the primary MVP workflow.

## Failure and partial-result semantics

- Checkout, environment, timeout, parser, and model-service failures are recorded
  separately from candidate-patch findings.
- Exact patch-check rejection is distinct from failure of Git after a successful
  check. Export failures, malformed JUnit, and unverified cleanup are likewise
  infrastructure or evidence conditions rather than test failures.
- Paired original tests persist a running attempt index before execution and
  update it after each command. A typed mid-batch failure returns the latest
  durable index instead of orphaning earlier content-addressed records. That index
  is failed when fallback persistence succeeds and may otherwise be the preceding
  running or successful index; the run store can commit the known index once
  after an orderly failure.
- A crash after completed start-anchor publication but before the final anchor
  leaves a durable `running` record. Resume, stale-run repair, checkpoint discovery, and
  cross-process recovery remain unresolved in Q-008.
- A failed baseline prevents comparisons that require a healthy baseline, but it
  does not erase independent static findings.
- Every module declares prerequisites and emits `not_run` with a reason when they
  are absent; absence is never silently converted to a pass.
- Conflicting evidence is retained. The risk policy may abstain instead of
  selecting the most convenient result.
- A terminal verification run means the available workflow stopped and its
  artefacts were committed; a completed report does not mean the candidate patch
  is correct.
- Bounded no-follow cleanup can deliberately leave an unusable quarantine or
  runtime directory when inode, ownership, device, entry-count, or depth checks
  fail. Retention is safer than following or deleting an unverified replacement.

Architecture changes that move responsibilities across these boundaries require
an entry in [13_DECISION_LOG.md](13_DECISION_LOG.md) and corresponding updates to
the data contracts and security model.
