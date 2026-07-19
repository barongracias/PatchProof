# Data model and conceptual schemas

Status: authoritative MVP contracts. A strict Phase 1 subset of `TaskManifest`,
`RepositorySpec`, `PatchCandidate`, `VerificationRun`, `ExecutionResult`, and
`TestResult` is implemented in `patchproof.tasks.models` and
`patchproof.sandbox.models`. The conceptual contracts remain broader than that
first implementation and still guide additive schema work; they do not prescribe
a database schema or large class hierarchy.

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
- verifier source revision and clean/dirty state, harness configuration hash,
  module schedule, and risk-policy version;
- environment image digest, sandbox-policy version, tool versions, and random
  seeds used by model-dependent modules;
- `started_at`, terminal timestamp when known, duration when terminal, run status,
  and stopping or failure reason;
- append-only references to child execution, test, finding, risk-assessment,
  report, and artefact-manifest records as they become available.

**Optional fields**

- source `agent_run_id` and trajectory-analysis configuration;
- parent `experiment_run_id`, resume/checkpoint lineage, attempt records, model
  usage and cost, human intervention, and capability warnings;
- final `risk_assessment_id` and `report_id` when those stages complete.

**Identity and hashing.** `verification_run_id` identifies an invocation and is
never content-derived. A separate `verification_input_hash` covers the immutable
task revision, candidate, verifier configuration, module versions, environment,
sandbox policy, and seeds. Repeated invocations share the input hash but retain
distinct IDs.

**Provenance.** Preserve the effective redacted configuration, source revision,
host capability summary, every child terminal state, resume history, and artefact
manifest. An incomplete run remains queryable and must not be mistaken for an
absent run.

**Serialisation and versioning.** Canonical JSON plus an append-only attempt or
state-transition ledger. Finalisation validates referenced records and writes
atomically; resuming never rewrites earlier attempts.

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
  hash, dirty-state digest) and environment image reference/digest;
- sandbox-policy name/version and declared CPU, memory, process, network, output,
  and timeout limits;
- `started_at`, `ended_at`, `execution_duration_ms`, terminal status, and exit code
  when a process started;
- stdout and stderr artefact locations, digests, byte counts, truncation flags;
- executor name/version and result provenance.

**Optional fields**

- signal, timeout/cancellation reason, OOM/resource-limit evidence;
- peak memory, CPU time, process count, disk and network counters where available;
- container ID for local debugging, image build result, and retry-parent ID;
- produced artefact manifest and parsing warnings.

**Identity and hashing.** `execution_id` is invocation-specific. An
`execution_input_hash` covers command, logical workspace digest, image digest,
explicitly allowlisted non-secret environment values, limits, and executor
version. Secret values are omitted entirely—never serialised or hashed—and their
absence may be recorded by key category only. Retries receive new IDs.

**Provenance.** Preserve exact argument boundaries, image digest, limits, exit
semantics, clocks, stdout/stderr digests, executor version, and host capability
warnings. A host path is translated to a logical workspace path before storage.

**Serialisation and versioning.** JSON metadata plus external streams. Parsers may
append derived records but never mutate raw exit status or logs.

## `TestResult`

**Purpose.** Adds test-semantic information to an `ExecutionResult` while keeping
raw process evidence available.

**Required fields**

- `schema_version`, `test_result_id`, `execution_id`, the execution's discriminated
  agent-run or verification-run owner, `task_id`, `task_manifest_hash`, and
  candidate or base workspace identity;
- suite role (`original`, `targeted`, `strengthened`, `hidden`, `regression`, or
  generated-test validation) and test command;
- framework and parser/version;
- collected, passed, failed, errored, skipped, and deselected counts, with an
  explicit parse-completeness flag;
- overall status, exit code, start/end timestamps, and duration;
- raw output references and result provenance.

**Optional fields**

- per-test node ID, outcome, duration, failure-category and traceback reference;
- rerun history and flakiness classification;
- coverage artefact and changed-line coverage;
- generated-test ID, behavioural-claim IDs, mutation IDs, and validity checks;
- environment-failure classification and restricted hidden-result reference.

**Identity and hashing.** `test_result_id` identifies an execution and parser
version. A test-definition hash covers collected test source/selection and command.
Do not deduplicate away repetitions used to measure flakiness.

**Provenance.** Link every parsed outcome to raw logs and the execution record.
Generated or strengthened tests also link to exact source bytes, creator, context,
validation runs, and claim. Hidden-test results must expose only policy-approved
aggregates to verifier components.

**Serialisation and versioning.** JSON summary, optional JSONL per-test records,
and external JUnit/coverage artefacts. Re-parsing creates a new derived version
linked to the same raw execution.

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
- report provenance and renderer-independent structured summary.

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
static HTML are deterministic renderings with renderer versions. Corrections
supersede rather than overwrite published reports.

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
- Use additive schema evolution when possible. Meaning changes require a major
  schema version and an explicit migration.
- Store original records and migration lineage. Never rewrite raw evidence to fit
  a newer schema.
- Keep restricted benchmark evaluation records out of model prompts, context
  bundles, generated-test validation, and risk-policy inputs unless an experiment
  explicitly studies that access and labels the leakage risk.
