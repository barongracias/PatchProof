# Data model and conceptual schemas

Status: authoritative MVP contracts. Strict Phase 1 records now cover
`TaskManifest`, `RepositorySpec`, `PatchCandidate`, `VerificationRun`, Git
acquisition attempts and success metadata, base/candidate workspace identity,
tracked-content export metadata and manifests, `ExecutionResult`, `TestResult`,
the runner-owned `OriginalTestHarnessConfiguration`,
`VerificationInputIdentity`, the paired original-test batch index, and bounded
verification-run start/manifest/finalisation records. The
conceptual contracts remain broader
than the implemented execution slice and still guide additive schema work; they
do not prescribe a database schema or large class hierarchy.

Task manifest schema version `"1"` and canonicalization version
`"canonical-json-v1"` are the first persisted input contracts. See ADR-015 in
[13_DECISION_LOG.md](13_DECISION_LOG.md).

## Shared conventions

The canonical terminology is:

- a **task** binds an issue to a repository and base commit;
- a **candidate patch** is a specific diff proposed for that task;
- an **agent run** is one invocation of a patch-producing agent;
- a **trajectory** is the ordered set of trace events from an agent run;
- a **verification run** is one PatchProof invocation against one task revision
  and candidate patch;
- a **verification finding** is one evidence-backed result from a verification
  module;
- a **verification report** assembles findings and execution evidence;
- a **risk assessment** applies a versioned policy to that evidence.

All persisted records include `schema_version` and `created_at` unless their
parent record supplies immutable creation metadata. Use UTC RFC 3339 timestamps
and integer durations in milliseconds. Store money as a decimal string plus ISO
4217 currency code, never as a binary float. Token counts distinguish input,
cached input, output, and other provider-specific categories when available.

Content digests use lowercase SHA-256 over exact bytes and have the form
`sha256:<hex>`. Semantic record hashes use canonical JSON: UTF-8, sorted object
keys, no insignificant whitespace, normalised timestamps, and no mutable storage
locations. The canonicalisation algorithm itself is versioned. Git object IDs
remain in their native form and are not described as SHA-256 unless verified as
such.

References to a task always include both the stable `task_id` and immutable
`manifest_hash` (plus the human-facing revision where useful). `task_id` alone is
not sufficient provenance because a corrected issue, command, or oracle policy may
retain the same stable task identity while changing its meaning.

Human-facing IDs should be stable within their scope. Content-derived IDs are
preferred for immutable inputs; run IDs may be UUIDv7 or another sortable opaque
identifier because the same inputs can be executed repeatedly. Never infer
identity from a filename.

Use YAML for hand-authored task and experiment configuration and JSON for
canonical persisted records. Use JSON Lines for high-volume ordered trace events.
Large or binary values live in the artefact store; records contain a logical
artefact reference, digest, byte count, media type, and producer. A local SQLite
index may denormalise records, but versioned files remain portable and the index
must be rebuildable.

Every derived field needs provenance sufficient to answer:

1. which immutable inputs and configuration produced it;
2. which component and version produced it;
3. when and in which environment it was produced;
4. which raw artefacts support it;
5. whether it was deterministic, model-derived, imported, or human-supplied.

Secrets, repository credentials, raw model API keys, and host absolute paths must
never be serialised. Benchmark gold patches and hidden-test data require separate
access controls and must not appear in verifier inputs.

## `TaskManifest`

**Purpose.** Defines one reproducible evaluation task: the issue to address, the
exact repository state, and the commands by which the base and candidate can be
examined.

**Required fields**

- `schema_version`, `task_id`, and a human-readable `title`;
- `issue`: verbatim description plus its source type and source identifier;
- `repository`: an embedded or referenced `RepositorySpec`;
- `original_test_commands`: ordered argument vectors and working directories;
- `source_provenance`: dataset/source name, source record ID, import timestamp,
  importer version, and upstream licence or usage note where known.

**Optional fields**

- issue comments or attachments, each with source and timestamp;
- environment and dependency-install hints;
- relevant test selectors supplied by a curator;
- task tags, difficulty stratum, and selection-stratum metadata;
- restricted `hidden_evaluation_ref`, stored outside verifier-visible manifests;
- expected base-test exceptions with a documented curator rationale;
- redistribution constraints and free-form curator notes.

**Identity and hashing.** `task_id` is the stable dataset-qualified identity, for
example `source/project-123`; `manifest_hash` covers the canonical verifier-visible
manifest. Revisions retain `task_id` but change `manifest_hash` and an explicit
`revision`. Hidden material is hashed and managed separately so its existence does
not leak content.

**Provenance.** Preserve the issue text exactly alongside any normalised rendering.
Record the repository URL, base commit, importer commit, dataset revision, and all
curator transformations. A task-selection list is experiment provenance, not a
property silently added to a task.

**Serialisation and versioning.** Hand-authored YAML is accepted; ingestion emits
canonical JSON. Schema changes use a versioned migration that preserves the
original bytes. Meaning-changing corrections create a new task revision.

Command vectors are persisted verbatim and must be curated as non-secret input.
The schema rejects control characters, credential-bearing URLs, and recognizable
token/password/authorization/credential options or assignments, but lexical
screening cannot identify every opaque secret and does not replace review.

## `RepositorySpec`

**Purpose.** Specifies how to acquire an exact repository state and select an
approved execution environment without mixing repository identity with a mutable
local checkout. Task-specific original test commands belong only to
`TaskManifest`.

**Required fields**

- `schema_version`, a curated HTTPS `repository_url`, and immutable full
  `base_commit` object ID;
- `vcs_type` (Git for the MVP);
- `checkout_subdirectory` or an explicit repository-root marker;
- `python_version`;
- `environment_image`: trusted prebuilt image reference pinned by immutable digest
  for the first vertical slice.

**Optional fields**

- clone mirror/cache hints that do not affect semantics;
- dependency files and install command vectors;
- package-manager and lockfile metadata;
- a repository-authored Dockerfile or environment recipe reference for provenance
  only; executing it is unsupported until a separate constrained-builder policy is
  accepted and implemented;
- expected test framework/version, platform constraints, and environment values
  from a non-secret allowlist;
- submodule and Git LFS policy (disabled unless explicitly supported);
- network-dependent test selectors and declared service fixtures.

**Identity and hashing.** `repository_id` is a normalised forge/owner/name label,
not an authority for checkout. The pair of canonical repository URL and verified
base commit identifies source state. `environment_spec_hash` covers the prebuilt
image digest and relevant runtime settings; it covers build recipes and dependency
inputs only after a constrained builder is supported.

**Provenance.** Record requested and resolved HTTPS URLs, full resolved commit,
acquisition timestamp, Git version, acquisition-policy version, submodule/filter
decisions, environment image digest, and any future build logs. Redirects or
mirrors must not obscure the canonical origin. The MVP rejects local paths,
`file://`, SSH, custom remote helpers, interactive prompts, and uncurated origins.

**Serialisation and versioning.** Usually embedded in `TaskManifest` YAML and
canonicalised to JSON. Changes to original test commands occur only in a new task
revision. Changes to install metadata or environment identity also change the
containing manifest hash because they can change outcomes.

The implemented image field uses a deliberately narrow, bounded ASCII grammar
for a named OCI-style reference ending in exactly one lowercase
`@sha256:<64 hex>` digest. URL syntax, option-like/absolute values, uppercase
repository names, IPv6 registry literals, invalid ports, and floating-only tags
are rejected consistently by manifest, persisted-record, and Docker request
validation.

## Repository acquisition evidence

**Purpose.** Records the terminal outcome of trusted-control-plane acquisition
without serialising a local object-store path, Git command output, proxy state, or
credentials.

The implemented `RepositoryAcquisitionAttempt` includes UTC start/end timestamps,
monotonic duration, repository-spec and policy hashes, host-path-free effective
policy including the trusted Git executable's content digest, Git version when
observed, terminal state and stage, stable failure kind, process terminal reason,
cleanup disposition, and ordered command-stage evidence. The direct executable is
owner/root-controlled and its inode, metadata, and bytes are revalidated around
each invocation; its host path is not persisted. Each command-stage record carries
whether the process started, return code, resource-aware terminal reason, duration,
monitored directory bytes, and bounded stdout/stderr byte counts, truncation state,
and digest. Raw Git output is not embedded in this metadata or currently retained
as a content-addressed artefact; only its bounded digest and size evidence
survives. Retaining those raw streams without leaking host paths or credentials
remains an orchestration/provenance gap.

On success, `RepositoryAcquisitionMetadata` records requested and resolved URL and
commit, object format, Git and policy versions, object and byte counts, and the
fixed no-redirect/no-tags/no-submodules decisions. A runtime-only
`RepositoryHandle` carries the absolute object-store path and must never cross a
persistence boundary. On failure, cleanup disposition distinguishes not-created,
removed, quarantined, identity-mismatch, and cleanup-failed states. A retained or
quarantined path is not exposed as a usable repository.

Production manifests can reach only curated HTTPS acquisition. Tests can inject
a PatchProof-owned local `RepositoryHandle` to exercise real Git; that runtime
fixture has no manifest representation and is not evidence of production local-
path support. Current production HTTPS behaviour is exercised through a fake
command runner, while the local fixture provides the actual-Git integration
coverage.

## `PatchCandidate`

**Purpose.** Represents exact candidate patch bytes and their relationship to a
task and base commit, independent of whether an agent produced them.

**Required fields**

- `schema_version`, `candidate_id`, `task_id`, `task_manifest_hash`, and
  `base_commit`;
- `patch_artefact`: immutable reference, SHA-256 digest, media type, and byte
  count;
- `patch_format` (for example unified diff) and `patch_hash`;
- `producer_type` (`agent`, `human`, `imported`, or `synthetic`);
- `recorded_at` and source provenance.

**Optional fields**

- `agent_run_id`, external submission ID, author label, or parent candidate ID;
- declared patch message;
- derived changed-file and changed-line summary;
- signature or upstream digest.

**Identity and hashing.** Normalise transport line endings only when producing a
separate canonical form; always retain and hash exact submitted bytes. A candidate
identity derives from `task_id`, `task_manifest_hash`, base commit, exact
`patch_hash`, and patch-format version. Two agents producing identical bytes may
share patch content while retaining distinct agent-run provenance.

**Provenance.** Preserve the original submission, transformations used to form a
diff, producer/harness identity, and link to the source agent run when present.
Never silently repair a malformed or conflicting patch.

**Serialisation and versioning.** Metadata is JSON; diff bytes are a separate
artefact. A newly normalised or repaired diff is a new candidate, not an in-place
update.

**Implemented local ingestion.** `ingest_patch_candidate` reads one explicit patch through a
bounded regular-file descriptor, requests `O_NOFOLLOW` where available, and rejects type swaps,
identity changes, concurrent mutation, and payloads above the 16 MiB verifier ceiling. It never
decodes or normalises the bytes. The version-1 candidate ID hashes a canonical preimage containing
task ID, task-manifest hash, base commit, exact patch hash, and `unified_diff` format and is encoded
as `candidate-v1-<lowercase SHA-256 hex>`. The ingester does not automatically persist the supplied
source-path argument, and both exact patch bytes and canonical candidate metadata are
content-addressed. However, caller-supplied `importer_version` is trusted persisted provenance and
must remain free of paths and secrets. The identity is deterministic, while the candidate-record
digest can change when its recorded timestamp or importer version changes.
Ingestion establishes file and byte identity only: it does not parse diff syntax or prove exact
applicability. The candidate record is not yet independently rooted by the run start bundle.

## Workspace materialisation and export records

**Purpose.** Separates trusted Git control state from the content tree that may be
mounted for untrusted execution.

`BaseWorkspaceMetadata` binds a runtime workspace ID to task ID, manifest hash,
repository URL, exact base commit, and tree ID. `CandidateWorkspaceMetadata` adds
candidate and patch identity, patch byte count, base/candidate tree IDs,
canonical-diff digest and byte count, and deterministic per-path/aggregate change
statistics. Absolute control-workspace paths remain only on runtime handles. The
candidate control repository is distinct from the base control repository;
canonical diff bytes are stored separately as immutable evidence.

`WorkspaceContentManifest` is a canonical, UTF-8-byte-ordered list of the exact
stage-zero tracked entries exported for execution. Each entry contains a logical
relative path, regular/symlink kind, Git mode and object ID, exported byte count,
and SHA-256 digest of the exported bytes or symlink target. Directories are
implicit in the paths. The manifest digest is the logical `workspace_digest`.

`ExecutionWorkspaceExportMetadata` binds that digest to source role, task and
manifest identity, exact base commit and source tree/index identity, optional
candidate/patch identity, the full logical export policy plus its validated
hash/version, exporter version, UTC creation time, manifest byte count, and
file/directory/executable/symlink/byte/depth aggregates. It contains no host path.
Workspace-export policy version 2 includes the exact serialized-manifest byte
ceiling, bounded by the verifier-wide 64 MiB safety maximum, so consumers can
reject oversized manifest bytes before JSON parsing or persistence.
The execution path and descriptor/inode tokens are runtime-only and remain under
the execution workspace manager's explicit cleanup ownership.

Only modes `100644`, `100755`, and `120000` are representable. Non-stage-zero
entries, gitlinks, special files, untracked paths, unsafe or portable-colliding
names, unexpected hard links, assume-unchanged/skip-worktree or other unsupported
index state, and symlinks that do not resolve within tracked content are export
failures. Export failure categories are infrastructure or security evidence; they
do not assert that the patch failed a test.

## `AgentRun`

**Purpose.** Records one bounded invocation of a patch-producing agent and points
to its complete available trajectory and resulting candidate patch.

**Required fields**

- `schema_version`, opaque `agent_run_id`, `task_id`, `task_manifest_hash`, and
  `base_commit`;
- `agent_name`, adapter name/version, `model_name`, and model/provider revision
  when exposed;
- complete `harness_configuration` or immutable configuration hash;
- prompt artefact or `prompt_hash`, including system/instruction/template
  versions without leaking secrets;
- `started_at`, `ended_at`, `execution_duration_ms`, terminal status, and stopping
  reason;
- token usage with availability flags, API cost where available, and currency;
- budget configuration, random seeds, environment image/digest, and tool schema
  version;
- trajectory artefact reference and trace-normalisation version.

**Optional fields**

- resulting `candidate_id` and final response artefact;
- provider request IDs, retry attempts, cache status, and per-call usage/cost;
- host-independent workspace reference;
- context-window measurements, rate-limit events, and human interventions;
- imported vendor trace and adapter warnings.

**Identity and hashing.** `agent_run_id` identifies an invocation, not a unique
configuration. `run_input_hash` covers task revision, base commit, prompt,
harness/model configuration, tool contract, environment, and seed. Repeated runs
share `run_input_hash` but have distinct IDs.

**Provenance.** Retain raw provider/harness outputs where permitted, normalised
events, adapter versions, clock source, usage-source quality, and any redactions.
Unknown cost or token usage is `null` with a reason, never zero.

**Serialisation and versioning.** Run metadata is JSON and the trajectory is JSONL.
Adapter/schema upgrades do not overwrite old normalisations; record parent
artefact and normaliser version for any reprocessing.

## `VerificationRun`

**Purpose.** Records one PatchProof invocation for a single task revision and
candidate patch. It is the lifecycle parent for verification executions, tests,
findings, risk assessment, and report, and is distinct from both a patch-producing
`AgentRun` and a multi-task `ExperimentRun`.

**Required fields**

- `schema_version`, opaque `verification_run_id`, `task_id`,
  `task_manifest_hash`, `candidate_id`, base commit, and patch hash;
- verifier source revision and clean/dirty state, harness-configuration hash,
  module schedule, and risk-policy version;
- verification-input hash; new factory-created records also require the supported
  harness-configuration and verification-input identity versions;
- environment image digest, sandbox-policy version, tool versions, and random
  seeds used by model-dependent modules;
- `started_at`, terminal timestamp when known, duration when terminal, run status,
  and stopping or failure reason;
- references to child execution, test, finding, risk-assessment, report, and
  artefact-manifest records. The implemented bounded store writes the available
  execution/test/manifest IDs in one terminal snapshot; incremental append is a
  future contract.

**Optional fields**

- source `agent_run_id` and trajectory-analysis configuration;
- parent `experiment_run_id`, model usage and cost, human intervention, and
  capability warnings;
- future resume/checkpoint lineage and attempt records;
- final `risk_assessment_id` and `report_id` when those stages complete.

**Identity and hashing.** `verification_run_id` identifies an invocation and is
never content-derived. The canonical construction factory accepts neither content
hash. It hashes a versioned `OriginalTestHarnessConfiguration`, then hashes a
versioned `VerificationInputIdentity` covering the immutable task revision,
candidate, caller-asserted clean verifier source, configuration hash,
module/risk-policy state, environment, sandbox policy, caller-asserted tools, and
seeds. Repeated invocations share the input hash but retain distinct IDs. New
factory records carry both supported identity versions. Legacy-shaped version-1
records without either version field remain loadable for compatibility, but their
hashes are untrusted and they cannot enter the runner construction boundary.
Unknown or partially present identity versions are rejected.

**Provenance target.** Preserve the effective redacted configuration, source
revision, host capability summary, every child terminal state, any future resume
history, and artefact manifest. An incomplete run must remain distinguishable from
an absent run.

**Implemented serialisation and versioning.** Canonical JSON plus immutable
content-addressed records, one start anchor, and at most one orderly final anchor.
Finalisation validates indexed records and publishes atomically. An append-only
state-transition ledger, checkpoints, and resume history are deferred.

## `OriginalTestHarnessConfiguration` and `VerificationInputIdentity`

**Purpose.** These strict, immutable records make the implemented original-test
construction boundary independently hashable without dedicated host-path, socket,
environment, or credential fields. Bounded free-form labels and warnings still
require trusted-producer sanitisation. The factory returns both canonical preimages with its running
`VerificationRun`; `OriginalTestRunner` requires that bundle and an exactly equal
runner configuration.

**Caller-selectable runner configuration fields.**

- schema, identity, canonicalization, and original-test runner versions;
- complete requested `SandboxIdentity`;
- non-root UID/GID, writable tmpfs bytes, and the explicit shared-memory
  allocation validated against the shared Docker derivation;
- candidate-patch read limit; and
- pytest JUnit parser name/version plus byte, element, testcase, suite, and depth
  limits.

The configuration rejects runtime network access, non-zero additional swap,
tmpfs larger than memory, a mismatched shared-memory allocation, and unsorted,
duplicate, or incomplete required capability warnings. All runner-owned settings
that a caller can select through the construction boundary are present in canonical
JSON even when a runtime helper supplied their values. Fixed environment,
command-instrumentation, and result-path semantics are not independently
enumerated; they are bound transitively by the runner version and verifier source
identity.

**Verification-input fields.** Task ID/revision/manifest hash; candidate ID, base,
patch hash and format; caller-asserted clean verifier revision and provenance
quality; harness hash; fixed
`original-tests` schedule and evidence-only policy; environment-image digest;
sandbox-policy version; canonical caller-asserted tool versions and provenance
quality; deterministic empty seed set; and source agent-run ID when present. Tool
versions are sorted by unique name before hashing. A source identity declared
dirty is rejected; actual Git cleanliness is not yet measured at this boundary.

**Boundary and deferrals.** These records do not yet attest to acquisition,
workspace-runtime/export, cleanup, Docker-control, or trusted-executable settings
hidden behind injected services. Verifier-source cleanliness and tool versions
are also asserted inputs until trusted collectors exist. Existing component evidence retains those facts
where supported. The bounded local run store now persists both preimages before
execution and validates their cross-record bindings against the identity-bearing
original-test graph during one orderly finalisation. Checkpoints, crash
resume/recovery, stale-running repair, shared-writer scheduling, migration, retention,
discovery indexing, and a complete transitive artefact inventory remain part of
Q-008; no current code should claim full harness repeatability from the
runner-owned hash alone.

**Human-facing projection.** `RunSummaryProjection` derives `Inputs`, `Prepare`, `Baseline`,
`Candidate`, `Verification`, `Assessment`, and `Report` from public durable lifecycle/root records;
`patchproof run inspect` renders that shared model as concise text or one JSON object. Run-store
loading structurally validates reachable child graphs first, but the projection does not expose or
interpret their result semantics, so adverse, missing, and conflicting counts remain unknown and an
executed stage does not claim its tests passed. Explicit run capability warnings have a separate
count. Unimplemented policy/report fields remain null rather than being labelled `inconclusive`, and
intentionally `not_run` stages are not converted into missing-evidence counts.
Presentation status is limited to `waiting`, `running`,
`complete`, `attention`, `stopped`, or `not_run`. It is not stored as a replacement
for the authoritative lifecycle states, and `complete` must never be interpreted
as patch correctness.

## `TraceEvent`

**Purpose.** Provides one provider-neutral event in an agent-run trajectory while
retaining enough raw provenance to audit normalisation.

**Required fields**

- `schema_version`, `agent_run_id`, monotonic `sequence_number`, and `event_id`;
- `timestamp` when available plus `observed_at` and clock-quality indicator;
- `event_type` and lifecycle phase;
- actor (`agent`, `tool`, `harness`, `human`, or `system`);
- structured summary or redacted payload reference;
- raw-source artefact reference or source-event digest;
- normaliser name/version.

**Optional fields**

- tool name, call ID, argument digest/artefact and result digest/artefact;
- model request/response IDs, prompt/completion hashes, token usage and cost;
- command, logical working directory, start/end timestamps, duration, exit code,
  timeout and linked `ExecutionResult`;
- files/symbols read or changed, test selectors, error category, retry-parent ID;
- causal parent IDs and provider-native sequence/timestamp.

**Identity and hashing.** Within a run, `(agent_run_id, sequence_number)` is the
ordering key. `event_id` also includes a digest of the canonical normalised event.
Order ties and missing provider timestamps must be represented, not guessed.

**Provenance.** Maintain a link to the raw source event, list dropped/redacted
fields, and record normalisation warnings. Derived classifications such as
`relevant_file_read` carry classifier/version and evidence.

**Serialisation and versioning.** Canonical JSONL, one event per line. Event types
are an extensible versioned vocabulary; unknown provider events map to `unknown`
with raw provenance rather than being discarded.

## `ExecutionResult`

**Purpose.** Captures one sandboxed process invocation, including failed,
cancelled, and timed-out invocations.

**Required fields**

- `schema_version`, `execution_id`, execution purpose, and a discriminated owner
  (`verification_run_id` or `agent_run_id`); reports never act as lifecycle
  parents;
- command as an argument vector, logical working directory, allowlisted
  non-secret environment-key names and values or canonical digest;
- repository state (`task_id`, `task_manifest_hash`, base commit, optional patch
  hash, and explicitly scoped pre-execution tracked-export digest) and environment
  image reference/digest;
- sandbox-policy name/version and declared CPU, memory, process, network, output,
  and timeout limits;
- effective numeric UID/GID, workspace-tree-only writable-storage scope, separate
  writable `/tmp` and `/dev/shm` sizes, inspected local image ID when available,
  and owned container ID when one was created;
- `started_at`, `ended_at`, `execution_duration_ms`, terminal status, and exit code
  when a process started, plus an explicit timing scope;
- stdout and stderr artefact locations, digests, retained and total observed byte
  counts, and truncation flags;
- produced artefact references, including retained JUnit XML when present;
- cleanup reason, whether cleanup was attempted, and tri-state confirmation that
  the owned container is absent;
- executor name/version and result provenance.

**Optional fields**

- signal, timeout/cancellation reason, OOM/resource-limit evidence;
- peak memory, CPU time, process count, disk and network counters where available;
- image build result and retry-parent ID;
- produced artefact manifest and parsing warnings.

**Identity and hashing.** `execution_id` is invocation-specific. An
`execution_input_hash` covers command, logical workspace digest, image digest,
explicitly allowlisted non-secret environment values, limits, UID/GID, writable
tmpfs and shared-memory sizes, and executor version. `writable_storage_bytes`
applies only to the complete bind-mounted workspace tree, including initial
exported content; memory-backed writable allocations are separate and remain
subject to the memory ceiling. Secret values are omitted entirely—never serialised
or hashed—and their absence may be recorded by key category only. Retries receive
new IDs.

**Provenance.** Preserve exact argument boundaries, image digest, limits, exit
semantics, clocks, stdout/stderr digests, executor version, and host capability
warnings. The declared test command and instrumented execution command are
distinct fields in their respective identities. A host path is translated to a
logical workspace path before storage. The local-Docker result carries stable
warnings for host-observed output/storage overshoot, non-preflighted daemon
resource features, and the incomplete hostile-code boundary. The current recorder
persists selected and inspected image identities, the owned container ID, cleanup
reason/tri-state, bounded non-secret cleanup detail, and total observed stream bytes.
Its timestamps are labelled `executor_lifecycle`: they surround
image inspection, create/start/attach/state inspection and cleanup rather than
claiming an independently measured container-process interval.
Raw Docker start evidence is tri-state. When start/attach may have been invoked
but container-state inspection fails or is malformed, the recorder preserves the
full lifecycle timing, omits an unproven exit code, and emits `sandbox_error`
rather than rewriting the outcome as `not_started`. Abnormal termination reasons
retain the executor's bounded, sanitised primary diagnostic.

**Serialisation and versioning.** JSON metadata plus external exact captured stream
prefixes. Parsers may append derived records but never mutate observed exit status
or stream evidence.

## `TestResult`

**Purpose.** Adds test-semantic information to an `ExecutionResult` while keeping
captured process evidence available.

**Required fields**

- `schema_version`, `test_result_id`, `execution_id`, the execution's discriminated
  agent-run or verification-run owner, `task_id`, `task_manifest_hash`, and
  candidate or base workspace identity;
- suite role (`original`, `targeted`, `strengthened`, `hidden`, `regression`, or
  generated-test validation), test command, and logical working directory;
- framework, parser/version, canonical non-secret parser configuration, and its hash;
- collected, passed, failed, errored, skipped, and deselected counts, with an
  explicit parse-completeness flag;
- overall status, exit code, start/end timestamps, duration, and timing scope;
- exact captured stdout/stderr-prefix references and result provenance; the linked
  `ExecutionResult` records total observed bytes and truncation.

**Optional fields**

- per-test node ID, outcome, duration, failure-category and traceback reference;
- rerun history and flakiness classification;
- coverage artefact and changed-line coverage;
- generated-test ID, behavioural-claim IDs, mutation IDs, and validity checks;
- environment-failure classification, immutable JUnit XML reference, and
  restricted hidden-result reference.

**Identity and hashing.** `test_result_id` identifies an execution and parser
version. A test-definition hash covers workspace, suite role, command, logical
working directory, parser identity, and bounded parser-configuration hash. Do not
deduplicate away repetitions used to measure flakiness.

**Provenance.** Link every parsed outcome to the retained bounded stdout/stderr
prefixes, the exact JUnit artefact when capture succeeds, and the execution record.
The implemented pytest parser never infers counts or a pass from terminal prose.
It accepts bounded, strict UTF-8 XML without namespaces, DTDs, or entity
declarations; incrementally bounds elements, suites, cases, tags, namespaces, and
depth before full-tree parsing; and requires suite attributes to match represented
testcase outcomes. Missing, replaced, changing, oversized, malformed, or
inconsistent JUnit produces `not_parsed`/inconclusive evidence rather than guessed
semantics. Pytest JUnit does not encode deselected items, so deselected is recorded
as zero with an explicit warning. Repository-controlled hooks and configuration
can influence what pytest writes, and same-UID repository code can write the
reserved inode, so the inode check proves path continuity rather than authorship.
Parsed JUnit remains framework-reported evidence rather than an independent
correctness oracle. A complete all-skipped report is inconclusive rather than
passed. Generated or strengthened tests also link to exact source bytes, creator,
context, validation runs, and claim. Hidden-
test results must expose only policy-approved aggregates to verifier components.

**Serialisation and versioning.** JSON summary, optional JSONL per-test records,
and external JUnit/coverage artefacts. Re-parsing creates a new derived version
linked to the same raw execution.

The current command instrumenter supports direct `pytest`, or `-m pytest` through
`python`, `python3`, or `python3.12`, as argument vectors. Shells, wrappers, and
manifest-selected JUnit destinations are rejected rather than guessed. It adds
one fixed `/workspace/.patchproof-results/pytest-junit.xml` destination. The
workspace manager precreates that file and captures it only when the directory
and file retain their device/inode/mode identity and the file's size and
timestamps remain consistent across a bounded read.

## `OriginalTestBatchRecord`

**Purpose.** Provides a host-path-free index for the implemented paired original-
test slice without claiming a patch verdict.

The record binds verification run, task revision, candidate, exact base and patch,
environment-image digest, and sandbox-policy version. It references the successful
acquisition attempt and metadata, host-path-free materialisation record, final
incremental attempt record, submitted patch artefact, canonical diff, two export metadata records and
content manifests per declared command, and one baseline plus one candidate
`ExecutionResult`/`TestResult` record per command.
All baseline commands run before all candidate commands, and every invocation
uses a fresh export. Cardinality validation prevents a partially indexed batch
from appearing complete. `OriginalTestAttemptRecord` is written before execution,
updated after every command, and finalised as succeeded or failed. Each entry
indexes an export and, when recording completed, its execution/test records. Typed
mid-batch failures carry the latest durable attempt-record reference, including a
partial export when execution did not start. The record is failed when fallback
persistence succeeds; if that write also fails it can remain the preceding running
record. A final batch-persistence failure likewise prefers a complete failed
attempt record but can fall back to the preceding successful record. The bounded
lifecycle store can attach that known record to one orderly failed transition, but
it does not provide checkpoint discovery or a crash-recovery protocol. Batch
presence alone does not mean the tests passed or that the verification run is
terminal.

`OriginalTestRunError`, `VerificationInvocationOutcome`, and invocation terminal errors can carry a
retained `ExecutionWorkspace` lease or `RetainedControlWorkspaces` release authority, plus a typed
secondary cleanup kind. These objects are runtime-only and may contain host paths or service
references; no durable schema accepts them. Run finalization does not persist the secondary kind or
either handle. A public composition still needs host-path-free durable secondary-cleanup failure
evidence and an authorised runtime retry/reaper owner.

## Local artefact-store session authority

`LocalArtifactStore` access mode and its root writer lease are runtime-only contracts, not
persisted schemas. Writable mode holds one fail-fast POSIX exclusive lock on the validated
root-directory descriptor and every effectful boundary retains that authority through completion;
concurrent close waits for in-flight operations. Read-only mode requires an existing layout, creates
nothing, and remains lock-free. Normal close or process crash/exit
releases the kernel lock after the last inherited descriptor closes; close-on-exec and fork-use
rejection reduce accidental descriptor retention. No record hash, anchor layout, or version-1
schema changes. The lease does not encode PID/age metadata, repair a running record, authorize
resource deletion, support shared writers, or authenticate same-UID peers. Writable use requires
reliable native directory-`flock` semantics on a local filesystem. This slice is measured on macOS;
local Linux remains intended but unmeasured, and network/user-space filesystems are unsupported.

## Durable verification-run store records

**Purpose.** `VerificationRunStartRecord`, `VerificationRunArtifactManifest`, and
`VerificationRunFinalizationRecord` provide a bounded local lifecycle boundary
without coupling persistence to `OriginalTestRunner`.

`start.json` is the discovery anchor for the exact canonical
`OriginalTestHarnessConfiguration`, `VerificationInputIdentity`, and running
`VerificationRun` records. `create_new` rejects any pre-existing durable start under the selected
invocation ID; this prevents replay but is not itself a writer lock. The surrounding writable
artefact-store session supplies root-exclusive coordination. `final.json`, when present,
binds that start-anchor
hash to one root manifest and one terminal run record. The manifest repeats the
run/task/candidate/base/patch identity, lists the three construction references, and uses root kinds
`original_test_batch`, `original_test_attempt`, or `repository_acquisition_failure`. Its
corresponding coverage values are `complete_original_test_batch`,
`partial_original_test_attempt`, `repository_acquisition_failure`, and
`no_durable_original_test_index`; it carries the exact execution/test IDs exposed by the terminal
run.

ADR-023 intentionally widens `verification-run-artifact-roots-v1` with the acquisition-failure
root and lifecycle-wide failure strings rather than rewriting existing records. New readers remain
compatible with existing version-1 manifests; an older strict reader fails closed when it encounters
the new literal. This additive rule does not authorize silent coercion or migration of stored data.
The new `VerificationRunFailureKind` literals are `repository_acquisition_failed`,
`patch_application_failed`, `workspace_materialization_failed`, and
`unexpected_invocation_failure`; legacy original-test literals retain their persisted spellings.

Reload uses bounded duplicate-key-safe canonical JSON, content digest and byte
count checks, strict model revalidation, and cross-record binding. For indexed
original-test evidence it validates the identity-bearing graph: acquisition
attempt/metadata, materialisation, export metadata/content manifests,
attempt/batch indexes, and paired execution/test records. The root manifest is
not a complete flat inventory of all transitively referenced raw bytes.
For acquisition failure, a `RepositoryAcquisitionFailureRecord` with `schema_version` equal to `1`,
`record_version` equal to `repository-acquisition-failure-v1`, and `canonicalization_version` equal
to `canonical-json-v1` binds one strictly failed
`RepositoryAcquisitionAttempt` to the verification-run, task, candidate, base, patch, and
repository-spec identities. Reload also validates the invocation producer/logical names, timestamp
order, cleanup disposition carried by the attempt, and absence of success metadata.
The start bundle records task and candidate identities/hashes rather than rooting
canonical task-manifest and candidate records of its own, so it is not yet a
self-contained reproducibility bundle.
Integrity hashing does not authenticate the producer or defend against a
malicious process with the same host UID.

One final anchor represents one orderly `running -> completed|failed` transition.
`completed` means the bounded workflow finished, including when candidate tests
failed; it is not a correctness verdict. A failed transition records a typed
lifecycle/infrastructure failure and may reference a complete batch, a partial attempt, a failed
repository acquisition, or no durable original-test index. `VerificationRunFailureKind` covers both
pre-run acquisition/patch/materialisation failures and the existing original-test infrastructure
failures; legacy original-test enum values normalise without changing persisted strings.

**Deferred semantics.** One writable session is enforced per artefact root while concurrent
read-only sessions remain supported. The store loads only a known run ID and does not implement
checkpoints, process-crash resume/recovery, stale-running repair, shared-writer scheduling,
migrations, retention/garbage collection, discovery indexing, production composition, or a
complete transitive artefact inventory. A crash before final-anchor
publication, after start publication has returned, leaves the durable start record
in `running`.

## `VerificationFinding`

**Purpose.** Represents one auditable observation from a verification module;
findings are inputs to, not substitutes for, the risk policy.

**Required fields**

- `schema_version`, `finding_id`, `task_id`, `task_manifest_hash`, and a
  discriminated `subject`:
  - patch-level: `candidate_id` and patch hash are required;
  - process-level: `agent_run_id` is required and candidate identity is optional;
  - verifier-level: `verification_run_id` and producing verifier/module identity
    are required;
  - environment-level: `verification_run_id` and relevant execution/environment
    identity are required;
- module name/version and check configuration hash;
- finding category, level (`patch`, `process`, `verifier`, or `environment`),
  status (`pass`, `fail`, `warning`, `not_run`, or `inconclusive`), and severity;
- concise claim, structured observed/expected values, and evidence references;
- evidence origin (`deterministic`, `model_derived`, `imported`, or `human`);
- produced timestamp and complete result provenance.

**Optional fields**

- behavioural-claim IDs, file/line/symbol locations, test/mutation/execution IDs;
- calibrated confidence with method/version, uncertainty or disagreement;
- remediation guidance, related-finding IDs, and prerequisite/not-run reason;
- trajectory event range and model request reference.

**Identity and hashing.** A deterministic finding ID derives from the discriminated
subject, task revision, module/check version, finding category, and evidence
digests. Repeated observations may share a logical key while retaining separate
execution evidence. This permits process findings for an agent run that produced
no candidate patch.

**Provenance.** Findings must cite immutable evidence and producer configuration.
Model-derived findings include prompt/model/context hashes and may not imply that
an executable check occurred. Explanations cannot change status or evidence.

**Serialisation and versioning.** Canonical JSON. Taxonomy and module-version
changes create new findings; they do not rewrite historical classifications.

## `VerificationReport`

**Purpose.** Provides the canonical, machine-readable assembly of evidence for
one candidate patch; Markdown or HTML is a rendering of this record.

**Required fields**

- `schema_version`, `report_id`, `verification_run_id`, `task_id`,
  `task_manifest_hash`, `candidate_id`, base commit, and patch hash;
- verifier configuration and source-code revision;
- environment image/hash, sandbox-policy version, test commands, and tool versions;
- referenced baseline/candidate `ExecutionResult` and `TestResult` records;
- ordered finding IDs, evidence-coverage summary, and `risk_assessment_id`;
- run status, limitations, generated timestamp, and artefact manifest digest;
- report provenance and a renderer-independent structured summary containing the
  policy outcome, evidence coverage, derived seven-stage overview, at most three
  ordered key reasons, counts for additional adverse, missing, or conflicting
  evidence, a logical report reference, and one next action.

**Optional fields**

- `agent_run_id` and trajectory analysis;
- behavioural claims, context bundle, generated-test, coverage and mutation refs;
- restricted evaluation outcomes not visible during verification;
- Markdown/HTML render references, human annotations, and superseding report ID.

**Identity and hashing.** `report_id` derives from task/candidate identity,
verifier configuration, ordered evidence digests, and risk-policy version. A
rerender does not change the canonical report ID; new evidence does.

**Provenance.** The report manifest enumerates every input and output digest,
producer version, execution environment, and missing artefact. A report must not
claim that an unrun check passed or that correctness was measured without a
ground-truth evaluation.

**Serialisation and versioning.** Canonical JSON is authoritative; Markdown and
static HTML are deterministic renderings with renderer versions. A rerender
preserves summary semantics, reason ordering, evidence links, and `report_id`.
Static HTML remains offline-capable without JavaScript and uses semantic,
non-colour-only status cues. Corrections supersede rather than overwrite published
reports.

## `RiskAssessment`

**Purpose.** Applies a declared policy to findings and evidence coverage and
expresses estimated patch risk without confusing missing evidence with safety.

**Required fields**

- `schema_version`, `risk_assessment_id`, `verification_run_id`, `task_id`,
  `task_manifest_hash`, and `candidate_id`;
- policy name/version and policy configuration hash;
- structured feature values, units, provenance, missingness indicators, and any
  transformations;
- `risk_score` on a documented scale (nullable only for abstained or inconclusive
  assessments with an explicit reason), `risk_band` (including `unknown`), and
  policy outcome (`accept`, `flag`, `abstain`, or `inconclusive`);
- decisive and countervailing finding IDs;
- evidence-coverage level, limitations, and generated timestamp.

**Optional fields**

- estimated probability of incorrectness, but only with a named calibration
  dataset/method/version;
- confidence interval or uncertainty decomposition;
- threshold set, calibration metrics, out-of-distribution indicators;
- sensitivity analysis and human override with actor/reason/timestamp.

**Identity and hashing.** The identity covers candidate, ordered input findings,
feature-extractor versions, missingness, policy and calibration artefact. Applying
a changed threshold or policy produces a new assessment.

**Provenance.** Each feature traces to findings or raw evidence. Calibration data
has dataset/task-split provenance and must be leakage-audited. An uncalibrated
score is labelled as a policy index, not a probability.

**Serialisation and versioning.** Canonical JSON. Policy, feature-contract, and
calibration versions are independent. Historical reports retain the exact
assessment used at publication.

## `ExperimentRun`

**Purpose.** Defines and records a reproducible evaluation over a frozen task set,
systems, configurations, repetitions, and analysis plan.

**Required fields**

- `schema_version`, `experiment_run_id`, experiment name/revision, and hypothesis;
- source revision, clean/dirty state, configuration artefact and hash;
- ordered task IDs plus manifest hashes and task-selection provenance;
- candidate-corpus revision or patch hashes;
- agent name/model/harness configurations where patch production is in scope;
- verifier/module/risk-policy configurations;
- environment image digests, test commands, sandbox policy, tool versions;
- repetition plan, task-level and run-level random seeds;
- start/end timestamps, status, execution duration, and host capability summary;
- child verification-run IDs, output report IDs, metric definitions/version,
  analysis code revision, and artefact-manifest digest.

**Optional fields**

- baseline-system configurations and ablation labels;
- prompt artefacts/hashes, token usage, API cost and compute cost;
- paired-comparison mapping, bootstrap resampling seed and confidence intervals;
- exclusion/failure records with prespecified reasons;
- parent experiment, resume checkpoints, operator notes, and publication ref.

**Identity and hashing.** `experiment_run_id` identifies an invocation. A stable
`experiment_spec_hash` covers hypotheses, task/candidate set, configurations,
repetitions, seeds, metric definitions, and analysis revision. Resumes retain the
run ID and append attempt records; changed specifications require a new run.

**Provenance.** Preserve task sampling, exclusions, every child agent run,
verification run, and report, environment and code revisions, prompt/harness
versions, costs, random seeds, and metric inputs. Report task-level values so
aggregate results can be recomputed and paired analyses audited.

**Serialisation and versioning.** YAML may define the experiment; the frozen spec,
runtime ledger, and final summary are JSON. Tabular exports such as Parquet may be
derived for analysis but do not replace canonical records. Schema migrations and
analysis reruns create explicitly linked outputs.

## Validation and evolution rules

- Reject unknown required semantics; preserve unknown optional fields during
  round trips when safe.
- Distinguish absent, unavailable, redacted, not applicable, not run, and zero.
- Enforce referential integrity by ID and digest when a report is finalised.
- Require `task_manifest_hash` wherever task semantics affect identity; never join
  candidates or results to a mutable task using `task_id` alone.
- Validate all paths as logical artefact references and all command fields as
  argument arrays, not interpolated shell strings.
- Keep process termination and cleanup orthogonal. `confirmed_absent` requires an
  attempted daemon-backed absence check; failed or unverifiable cleanup cannot be
  represented as success merely because the command exited.
- Never derive test counts or pass/fail status from human-oriented stdout/stderr.
  Structured evidence that cannot be bounded and validated remains explicitly
  unparsed.
- Use additive schema evolution when possible. Meaning changes require a major
  schema version and an explicit migration.
- Store original records and migration lineage. Never rewrite raw evidence to fit
  a newer schema.
- Keep restricted benchmark evaluation records out of model prompts, context
  bundles, generated-test validation, and risk-policy inputs unless an experiment
  explicitly studies that access and labels the leakage risk.
