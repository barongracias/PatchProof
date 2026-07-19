# System architecture

Status: proposed architecture for the Python/pytest MVP. This document is the
source of truth for component boundaries. It describes interfaces and data flow;
it is not an implementation specification for every internal class.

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

## High-level execution sequence

1. **Ingest and freeze inputs.** Validate the task manifest, resolve the base
   commit, normalise the candidate diff, record the issue verbatim, hash all
   inputs, capture the verifier configuration, and create an invocation-specific
   `VerificationRun`. Do not expose benchmark gold patches or hidden-test outcomes
   to verification components.
2. **Prepare an immutable base.** Fetch or use an approved repository cache,
   verify the requested full commit object ID, create a clean worktree, and select
   a trusted image pinned by digest. Repository acquisition happens outside the
   runtime container under the curated HTTPS-only, no-credential Git policy in
   the security document. Repository-authored environment builds are deferred
   until a separate constrained builder is designed and tested.
3. **Establish the baseline.** In a clean base-commit workspace, run the declared
   original test commands and record exact commands, exit codes, timing, resource
   status, and logs. A broken or non-reproducible baseline is an environment or
   task condition, not automatically a candidate-patch failure.
4. **Materialise the candidate.** Create a separate workspace from the same base,
   apply the candidate patch without fuzzy or implicit conflict resolution, and
   calculate changed files and lines. Record patch-application and test-integrity
   findings before executing repository code.
5. **Run candidate checks.** Run the unmodified original test suite on the
   candidate workspace. Preserve results even when a command fails or times out.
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

## Module boundaries

The intended `src/patchproof/` packages have the following responsibilities.
Dependencies should point toward schemas and narrow interfaces, not toward a
provider implementation.

| Package | Owns | Must not own |
|---|---|---|
| `artifacts` | Immutable content-addressed blobs, validated logical references, local integrity checks | Task semantics, report claims, untrusted archive extraction by default |
| `tasks` | Manifest validation, repository coordinates, input hashing, task provenance | Checkout side effects, agent calls, risk decisions |
| `sandbox` | Checkout/worktree lifecycle, patch application, container invocation, limits, command results | Behavioural interpretation, report prose, provider APIs |
| `context` | Diff-aware repository indexing, bounded context bundles, source references | Hidden benchmark data, patch modification, final risk policy |
| `agents` | Patch-producer and verifier-agent adapters, provider normalisation, budget accounting | Direct host execution, canonical result storage, final verdicts |
| `verification` | Test selection/generation workflow, test validation, regression, mutation, coverage and edit-integrity modules | Global policy thresholds, agent-provider logic |
| `traces` | Trace ingestion, event normalisation, ordering checks and process features | Replaying arbitrary commands by default, patch correctness verdicts |
| `risk` | Feature contract, missingness handling, calibrated aggregation and decision policy | Running tests, inventing findings, hiding uncertainty |
| `reports` | Report assembly and Markdown/static-HTML rendering from stored records | Re-running checks, changing scores, unsupported claims |
| `cli` | User-facing commands, configuration resolution, progress and exit status | Domain logic beyond composition |

Cross-cutting schema definitions may live in a small shared module once the
conceptual schemas stabilise. Avoid a generic `utils` module: common code should
have a named responsibility such as hashing, clocks, artefact storage, or process
execution.

### Replaceable interfaces

Initial interfaces should be deliberately narrow:

- `TaskStore`: load and validate task manifests;
- `VerificationRunStore`: create, append to, finalise, and resume invocation
  records without confusing them with agent or experiment runs;
- `RepositoryProvider`: acquire an exact commit and create isolated workspaces;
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

For the MVP, keep an append-only run directory containing versioned JSON metadata
and content-addressed artefacts. A local SQLite index may make discovery easier,
but must be rebuildable from the artefact manifests; no managed database is
required. A logical layout is:

```text
artefacts/
  blobs/<sha256>
  tasks/<task-id>/<manifest-hash>.json
  verification-runs/<verification-run-id>/run.json
  verification-runs/<verification-run-id>/artefact-manifest.json
  reports/<report-id>/report.json
  reports/<report-id>/report.md
```

Large stdout, stderr, traces, diffs, generated tests, coverage data, and mutation
outputs are stored as blobs referenced by digest. Metadata records use repository-
relative or store-relative locations, never developer-machine absolute paths.
Raw and rendered artefacts must be distinguishable. Retention, redaction, and
safe artefact extraction are security concerns, not merely storage details.

The first `LocalArtifactStore` increment supports one active control-plane process
per store root, and callers must serialize access. Shared-writer and cross-process
coordination are unsupported until Q-008 is resolved with tested locking or an
equivalent atomic no-replace protocol. Parallel experiment execution must not use
one root until that contract exists.

## Local and future managed execution

The first implementation runs the control plane, artefact store, report renderer,
and Docker-backed execution on a developer or CI host. Model API calls, if used,
originate from the trusted control plane with an allowlisted configuration; no
credentials enter the repository container.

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
- A failed baseline prevents comparisons that require a healthy baseline, but it
  does not erase independent static findings.
- Every module declares prerequisites and emits `not_run` with a reason when they
  are absent; absence is never silently converted to a pass.
- Conflicting evidence is retained. The risk policy may abstain instead of
  selecting the most convenient result.
- A terminal verification run means the available workflow stopped and its
  artefacts were committed; a completed report does not mean the candidate patch
  is correct.

Architecture changes that move responsibilities across these boundaries require
an entry in [13_DECISION_LOG.md](13_DECISION_LOG.md) and corresponding updates to
the data contracts and security model.
