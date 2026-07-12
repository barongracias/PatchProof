# Research Context

## Purpose and evidence policy

This is a structured research and product map for PatchProof, not a completed literature review. It records why adjacent work matters, the current implications for system design, and the claims that still need source verification. It intentionally contains no numerical findings and does not infer conclusions from paper or product names alone.

Before external publication or using a claim to justify an irreversible design choice:

1. locate the primary paper, dataset card, benchmark specification, official documentation, or repository;
2. verify the exact title, authorship, version, publication date, task construction, metric, and limitations;
3. record an access date and stable citation in a dedicated bibliography or technical report; and
4. distinguish what the source demonstrates from PatchProof's interpretation.

`TODO: verify source` marks evidence that is plausible or commonly discussed but has not yet been checked for this repository. Do not remove the marker merely because a claim sounds familiar. No PatchProof benchmark result exists at the current scaffold stage.

## SWE-bench and SWE-bench Verified

### Why it matters

SWE-bench frames software engineering evaluation around real repository issues, repository revisions, and patches evaluated through tests. It motivates the task abstraction that PatchProof intends to adopt: issue plus repository plus base commit plus an evaluation procedure. SWE-bench Verified is relevant because human review of task quality highlights that benchmark labels and test specifications themselves need validation.

### Implications for PatchProof

- Adopt a SWE-bench-style manifest without coupling internal schemas permanently to one dataset version.
- Preserve the repository URL, base commit, issue text, setup metadata, and evaluation provenance separately.
- Treat benchmark-provided tests as one source of evidence rather than an infallible gold oracle.
- Distinguish task validity, environment reproducibility, candidate-patch correctness, and verifier correctness.
- Use carefully selected tasks whose licences, setup requirements, runtimes, and expected behaviours are manually inspected.
- Prevent gold patches, hidden tests, and evaluation metadata from leaking into patch production or issue-conditioned test generation.

### Evidence still requiring verification

- TODO: verify source — the current official definitions, versions, licences, and construction procedures for SWE-bench and SWE-bench Verified.
- TODO: verify source — exactly what human verification establishes and what residual task-quality limitations remain.
- TODO: verify source — official evaluation harness behaviour, patch-application assumptions, test selection, and known contamination guidance.
- TODO: verify source — dataset redistribution terms for issue text, patches, repository snapshots, and derived manifests.

## SWE-bench Live

### Why it matters

Continuously refreshed or time-bounded tasks could reduce exposure to benchmark memorisation and better reflect current repositories. A “live” benchmark also raises questions about reproducibility when repositories, dependencies, and issue state change over time.

### Implications for PatchProof

- Record immutable base commits and capture all task metadata needed to replay an evaluation.
- Separate task acquisition time from experiment execution time.
- Prefer time-aware splits and document model or agent release dates where possible.
- Expect setup drift and retain environment images or hashes, dependency-resolution artefacts, and failure classifications.
- Design task ingestion so static curated manifests and later live-task feeds share an interface.

### Evidence still requiring verification

- TODO: verify source — the exact scope, release status, collection method, freshness policy, and evaluation protocol associated with SWE-bench Live.
- TODO: verify source — claims about contamination reduction and whether task freshness is measured relative to model training, public issue dates, or benchmark release.
- TODO: verify source — licence and redistribution constraints for live tasks.

## SWE-smith

### Why it matters

Scalable construction of software-engineering tasks may broaden repository and failure coverage beyond hand-curated issue sets. Synthetic or transformed tasks could also provide controlled faults, known transformations, and larger samples for verifier development. Their realism and oracle quality need independent assessment.

### Implications for PatchProof

- Keep the task schema able to express both naturally occurring issues and constructed tasks, with provenance making the distinction explicit.
- Do not mix constructed and real-issue tasks in a single aggregate result without stratification.
- Use controlled faults to test detection mechanics, but validate conclusions on real repository issues.
- Record task-generation method, transformation identity, source revision, oracle construction, and filtering criteria.

### Evidence still requiring verification

- TODO: verify source — the exact SWE-smith system or benchmark name, task-generation methods, published artefacts, and licence.
- TODO: verify source — evidence about task realism, difficulty distribution, oracle validity, and transfer to natural issues.
- TODO: verify source — whether generated tasks can be reproduced from released inputs and tooling.

## Weak test-oracle problems

### Why it matters

A test can execute the relevant code and still fail to distinguish correct from incorrect behaviour. Assertions may be absent, overly broad, coupled to implementation details, or unable to observe regressions. This affects repository tests, benchmark tests, and verifier-generated tests alike.

### Implications for PatchProof

- Treat test validity and discriminative strength as measurable properties, not assumptions.
- Record whether a targeted test fails on the base commit and passes on the candidate patch, but recognise that this direction alone does not prove a valid oracle.
- Inspect assertions, failure reasons, isolation, and dependence on incidental state.
- Use mutation testing and negative controls as supporting signals for oracle strength.
- Keep generated-test findings separate from original-test results and label their provenance.
- Provide an invalid or inconclusive test state so weak tests do not inflate verification confidence.

### Evidence still requiring verification

- TODO: verify source — primary literature defining common oracle weaknesses and suitable empirical measures for repository-level tests.
- TODO: verify source — evidence that mutation score is a useful proxy in this setting and the conditions under which it is misleading.
- TODO: verify source — benchmark-specific audits of tests that pass plausible but incorrect patches.

## Issue-conditioned test generation

### Why it matters

The issue often contains behaviours absent from the original suite. Generating tests conditioned on the issue, repository context, and candidate diff could expose incomplete fixes. The same conditioning can also induce confirmation bias, encode an incorrect issue interpretation, or overfit to the candidate implementation.

### Implications for PatchProof

- Extract explicit behavioural claims before constructing tests, retaining ambiguity and source spans.
- Generate tests against a controlled context that excludes benchmark gold data.
- Validate syntax, collection, determinism, isolation, and failure reason.
- Execute candidate tests on both base commit and candidate patch where meaningful.
- Consider counterfactual or known-incorrect patches when measuring whether a test discriminates the intended behaviour.
- Separate test generation from test acceptance; deterministic validation policy should gate evidence.
- Retain prompts or prompt hashes, model identity, sampled output, repairs, seeds where available, and execution artefacts.

### Evidence still requiring verification

- TODO: verify source — primary studies of issue-conditioned or repository-conditioned test generation for coding-agent evaluation.
- TODO: verify source — methods for filtering invalid, flaky, tautological, implementation-coupled, or candidate-overfit generated tests.
- TODO: verify source — evidence comparing generation from issue only, issue plus repository context, and issue plus candidate patch.
- TODO: verify source — contamination risks when benchmark tests or gold patches appear in model context or training data.

## Mutation testing

### Why it matters

Mutation testing evaluates whether tests detect small program changes. For PatchProof it may help estimate the strength of original or generated tests near changed behaviour, and it may produce controlled incorrect variants for verifier experiments. Equivalent or irrelevant mutants, high cost, and framework limitations complicate interpretation.

### Implications for PatchProof

- Start with bounded, changed-line or relevant-module mutation rather than whole-repository mutation.
- Record operator, mutated location, execution outcome, timeout, and test selection for every mutant.
- Treat surviving mutants as diagnostic evidence, not automatic proof that a candidate patch is wrong.
- Detect and disclose mutants that do not execute or appear behaviourally equivalent where possible.
- Evaluate whether mutation adds detection signal beyond targeted tests and changed-line coverage through an ablation.
- Select a Python mutation tool only after compatibility, machine-readable output, runtime control, and maintenance status are verified.

### Evidence still requiring verification

- TODO: verify source — current Python mutation-testing tools, supported Python versions, pytest compatibility, licensing, and structured-output support.
- TODO: verify source — empirical relationships among mutation score, real-fault detection, and generated-test validity.
- TODO: verify source — practical strategies for equivalent-mutant handling and mutation sampling in repository-scale experiments.

## Repository-context benchmarks

### Why it matters

Solving and verifying repository issues requires finding relevant evidence across files, symbols, tests, callers, configuration, and history. Context quality can affect localisation, reasoning, test generation, token use, and latency. A final correctness score alone cannot show whether context acquisition was effective.

### Implications for PatchProof

- Make context construction a replaceable module with a retained manifest of selected chunks and reasons.
- Evaluate retrieval against task-relevant files and symbols where labels can be obtained without leaking them to the agent.
- Measure time to first relevant file and symbol, irrelevant reads, context-token efficiency, and downstream verification value.
- Compare simple baselines such as diff neighbourhood, lexical search, symbol references, and test adjacency before complex learned retrieval.
- Avoid assuming that a gold patch's changed files are the complete relevant context.

### Evidence still requiring verification

- TODO: verify source — current repository-context and code-retrieval benchmark definitions, labels, and evaluation metrics.
- TODO: verify source — evidence connecting retrieval metrics with patch correctness or test-generation quality.
- TODO: verify source — validity of using gold-patch locations as relevance labels and alternatives based on human annotation.

## Coding-agent trajectory analysis

### Why it matters

The trajectory reveals how an agent gathers context, invokes tools, edits, validates, recovers, and stops. It can expose process failures hidden by the final diff and enable harness-level improvements. Provider-specific event formats and incomplete logging make comparisons difficult.

### Implications for PatchProof

- Define a model-agnostic event envelope while retaining lossless raw provider events.
- Capture timestamps, event order, tool inputs and outputs or artefact references, exit status, file changes, token use, and termination reason.
- Derive process metrics without requiring access to private chain-of-thought.
- Keep trajectory-derived findings separate from executable patch findings.
- Version normalisation logic and expose missing or estimated fields.
- Evaluate whether trajectory features improve incorrect-patch detection or reviewer usefulness through ablation.

### Evidence still requiring verification

- TODO: verify source — published trajectory schemas and observability conventions used by current coding-agent harnesses.
- TODO: verify source — which process signals predict correctness after controlling for task difficulty and budget.
- TODO: verify source — privacy and research-ethics guidance for retaining prompts, tool outputs, repository contents, and model reasoning artefacts.

## Long-horizon coding-agent reliability

### Why it matters

Repository tasks involve many dependent steps. Small errors in localisation, environment setup, tool interpretation, or validation can compound. A single successful run does not characterise reliability when model outputs, tool timing, and dependency behaviour vary.

### Implications for PatchProof

- Represent retries, failed branches, recovery, and termination explicitly.
- Use repeated runs for stochastic agents and separate task variance from within-task run variance.
- Measure premature termination, budget exhaustion, failed recovery, and final-validation completeness.
- Preserve intermediate patch states where practical to study when regressions were introduced or corrected.
- Test timeout and crash handling as core harness behaviour.

### Evidence still requiring verification

- TODO: verify source — empirical work on error compounding and reliability over long coding-agent trajectories.
- TODO: verify source — suitable repeated-run counts and statistical models for task-by-run hierarchical variation.
- TODO: verify source — definitions that distinguish recovery, oscillation, context thrashing, and rational exploration.

## Coding-agent observability

### Why it matters

Without structured telemetry, teams cannot reproduce failures, attribute cost, compare harnesses, or audit whether an agent used evidence appropriately. Logs designed only for human debugging often omit identities, timing, and causal relationships required for experiments.

### Implications for PatchProof

- Use stable run and event identifiers, explicit parent relationships, monotonic sequence numbers, timestamps, and schema versions.
- Separate structured metadata from potentially large stdout, stderr, diff, and trace artefacts.
- Track latency, tokens, API cost where available, compute duration, retries, cache use, and missing telemetry.
- Redact secrets while preserving enough context for diagnosis.
- Make raw event retention and normalised projections independently accessible.
- Consider interoperability with established telemetry formats only after semantic fit and privacy implications are verified.

### Evidence still requiring verification

- TODO: verify source — current observability standards and semantic conventions applicable to LLM or agent tool calls.
- TODO: verify source — available instrumentation in the selected primary coding-agent integration.
- TODO: verify source — retention, redaction, and access-control expectations for real-user agent traces.

## Coding-agent security

### Why it matters

Repositories, patches, tests, dependencies, and generated tests can execute arbitrary code. Agent tools may expose the filesystem, network, credentials, or external services. Evaluation infrastructure can therefore become a path for data exfiltration, persistence, resource exhaustion, or supply-chain attacks.

### Implications for PatchProof

- Assume repository code and candidate patches are untrusted.
- Run without secrets, restrict network access by default, limit CPU, memory, processes, storage, and time, and retain security-relevant events.
- Pin and inspect execution images; do not expose a privileged Docker socket to evaluated code.
- Treat package installation and generated tests as code execution, not passive setup.
- Keep the local MVP threat model explicit: Docker improves isolation but is not a complete boundary for hostile code.
- Design a future backend interface that could use stronger isolation without changing verification semantics.

### Evidence still requiring verification

- TODO: verify source — current container-hardening guidance relevant to local Docker execution.
- TODO: verify source — documented attacks against coding-agent or benchmark harnesses and their mitigations.
- TODO: verify source — suitability, cost, and operational constraints of stronger sandbox technologies for a later phase.

Security requirements are specified in [`11_SECURITY_AND_SANDBOXING.md`](11_SECURITY_AND_SANDBOXING.md).

## Human-agent collaboration

### Why it matters

The practical value of verification depends on whether reviewers understand, trust, and act on its findings. A system can improve an offline metric while increasing review time or false-alarm fatigue. Humans also contribute issue interpretation, test-oracle judgment, and labels for ambiguous patches.

### Implications for PatchProof

- Design reports around evidence inspection and explicit limitations, not a single opaque score.
- Measure reviewer decision changes, time saved, intervention rate, false alarms per candidate patch, and acceptance of findings.
- Let reviewers mark findings valid, invalid, duplicate, or useful and retain that feedback with provenance.
- Study automation bias and whether risk framing changes decisions independently of evidence.
- Use an external pilot only after the local workflow is reliable and security limitations are clear.

### Evidence still requiring verification

- TODO: verify source — human-subject studies of coding-agent review, trust calibration, automation bias, and evidence presentation.
- TODO: verify source — validated protocols for measuring review time and decision quality without learning or ordering effects.
- TODO: verify source — privacy, consent, and organisational requirements for collecting real-user feedback and traces.

## Agent evaluation roles and commercial needs

### Why it matters

Agent developers, evaluation teams, platform owners, security teams, and repository maintainers ask different questions. One may need harness comparisons; another needs a merge-time evidence bundle; another needs auditability or cost controls. Commercial adoption requires reliable integration and clear failure semantics, not only a research metric.

### Implications for PatchProof

- Keep the verification core agent-agnostic while supporting one primary adapter well in the first version.
- Expose machine-readable findings and reports so a later GitHub Action or CI integration is thin.
- Support reproducible batch experiments and a single-candidate developer workflow from the same domain model.
- Track cost and latency alongside quality; expensive verification must demonstrate incremental value.
- Preserve policy boundaries: evidence collection, risk aggregation, and organisation-specific merge policy should not be fused.
- Avoid claiming enterprise readiness, secure hostile-code execution, or general language support in the initial release.

### Evidence still requiring verification

- TODO: verify source — interviews or documented requirements from coding-agent evaluation teams and maintainers.
- TODO: verify source — which report formats and CI checks fit real review workflows.
- TODO: verify source — acceptable latency, cost, and false-alarm trade-offs for different user roles.
- TODO: verify source — current commercial offerings and how their evaluation or verification claims are substantiated.

## Research questions implied by the map

The initial experiment should answer a small number of falsifiable questions rather than attempt to cover the whole landscape:

1. How much incorrect-candidate-patch detection comes from deterministic execution and integrity checks alone?
2. Does issue-conditioned targeted testing add valid detection signal after generated tests are filtered?
3. Does bounded mutation testing add signal beyond targeted tests, coverage, and diff features at acceptable cost?
4. Do normalised trajectory features improve detection or diagnosis beyond candidate-patch evidence?
5. Is a transparent rule-based risk policy sufficiently calibrated for the initial task corpus, or is the corpus too small for that claim?
6. Which findings change human review decisions or reduce review time without unacceptable false alarms?

These questions require baselines, ablations, paired task-level analysis, repeated agent runs where relevant, and explicit uncertainty. Detailed metrics and threats to validity belong in [`07_EVALUATION_STRATEGY.md`](07_EVALUATION_STRATEGY.md). Dataset selection, tooling, and policy choices that remain undecided belong in [`12_OPEN_QUESTIONS.md`](12_OPEN_QUESTIONS.md).
