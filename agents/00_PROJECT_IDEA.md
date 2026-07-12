# Project Idea

## Project thesis

PatchProof is an agent-agnostic verification and evaluation layer for coding-agent patches. It independently examines whether a candidate patch addresses the issue associated with a task without unacceptable regressions, test manipulation, or unsupported edits. Its output is not a declaration based on model confidence: it is an evidence-backed verification report, accompanied by a risk assessment whose uncertainty and provenance are explicit.

The central thesis is that patch production and patch verification should be separate concerns. A coding agent is optimised to produce a plausible change under limited context and budget. PatchProof is optimised to challenge that change through reproducible execution, issue-conditioned evidence, deterministic integrity checks, and, only where useful, model-assisted reasoning.

## Problem statement

A candidate patch can look reasonable and pass a repository's existing tests while still being incorrect. Existing tests may omit the issue's boundary cases, encode a weak oracle, or fail to detect regressions. An agent may also stop after partial validation, edit more code than necessary, weaken tests, or overfit to tests it can see. Reviewers often receive the final diff and a summary but not a structured account of what the agent observed, tried, validated, and ignored.

Given an issue, repository, base commit, candidate patch, and optionally the producing agent's trajectory, PatchProof should eventually be able to:

1. materialise the exact repository revision in an isolated execution environment;
2. establish baseline behaviour before applying the candidate patch;
3. apply and identify the candidate patch reproducibly;
4. translate the issue into explicit, reviewable behavioural claims;
5. construct only the repository context needed to investigate those claims;
6. run original, targeted, regression, mutation, coverage, and edit-integrity checks as applicable;
7. analyse the producing agent's trajectory without making it a prerequisite for patch-level checks;
8. aggregate evidence under a documented risk policy; and
9. emit a verification report that lets a human inspect the evidence and its limitations.

This is an intended end state, not a claim about the initial scaffold or current capability.

## Target users

### Primary users

- Teams evaluating coding agents on real repository tasks and needing more information than binary solve rate.
- Developers and maintainers reviewing agent-produced candidate patches before merge.
- Researchers studying coding-agent reliability, tool use, trajectory quality, and evaluation validity.
- Agent-platform engineers comparing prompts, models, harnesses, tools, or stopping policies under controlled conditions.

### Secondary users

- Open-source maintainers who want a reproducible evidence bundle for a contributed patch.
- Engineering leaders assessing where agent assistance is reliable enough to adopt.
- Benchmark maintainers investigating weak tests, leakage, or evaluation artefacts.

The first version is designed for technically capable local users comfortable with Python, Git, Docker, pytest, and command-line workflows. A polished hosted product is outside the initial scope.

## Value proposition

PatchProof turns “the agent says it fixed the issue” into a set of inspectable questions:

- Was the baseline reproduced at the recorded base commit?
- Did the candidate patch preserve or improve the repository's original tests?
- Which behavioural claims were inferred from the issue, and what evidence supports each one?
- Do targeted tests distinguish the base commit from the candidate patch in the expected direction?
- Did the candidate patch introduce regressions, manipulate tests, or make unrelated edits?
- How strong and valid are the generated or selected test oracles?
- What did the producing agent actually inspect and execute before stopping?
- Which conclusions are deterministic, which depend on a model, and where did the verifier abstain?

The immediate value is a structured verification report for human judgment. The research value is a provenance-rich dataset connecting task, patch, trajectory, executable evidence, cost, latency, and outcome.

## Core differentiator

PatchProof is independent, evidence-first, and process-aware:

- **Independent:** the verifier is not the patch-producing agent and should not trust the producer's self-report.
- **Issue-conditioned:** it evaluates the behavioural requirements of the issue rather than only generic style or static review heuristics.
- **Executable:** claims should be tested through repository execution whenever a valid oracle can be constructed.
- **Process-aware:** when a trajectory is available, PatchProof can distinguish a lucky final patch from a well-validated agent run, while keeping patch correctness separate from process quality.
- **Integrity-aware:** it treats test weakening, test deletion, excessive edit scope, and environment manipulation as first-class evidence.
- **Calibrated:** it aims to express risk and uncertainty rather than overstate proof.
- **Reproducible:** every conclusion should be traceable to immutable inputs, configuration, commands, environment identity, and retained artefacts.

PatchProof is not differentiated merely by adding another LLM reviewer. Deterministic checks, executable tests, controlled experiments, and evidence provenance are the foundation; model reasoning is a replaceable component.

## What PatchProof is

PatchProof is intended to be:

- a local-first command-line verification harness;
- a normalised interface over tasks, candidate patches, agent runs, and trajectories;
- a runner for baseline and candidate executions in constrained environments;
- a framework for deterministic and model-assisted verification modules;
- an experiment harness for paired, repeated comparisons on carefully selected tasks;
- a report generator that separates observations, inferences, failures, and unknowns;
- a source of auditable features for a documented patch-risk policy;
- an eventual integration point for a GitHub Action after the local experiment is reliable.

The MVP is deliberately narrow: Python repositories, pytest-based test suites, local Docker execution, static Markdown or HTML output, SWE-bench-style task manifests, roughly 20–50 curated tasks, and one primary coding-agent integration.

## What PatchProof is not

PatchProof is not:

- a generic chatbot or conversational code assistant;
- a broad autonomous software engineer;
- primarily a patch-generation or automatic patch-repair agent;
- a replacement for human review or a formal proof system;
- a generic code-review UI that comments on style without issue-conditioned evidence;
- a reason to trust a candidate patch merely because all available checks passed;
- a large multi-agent system; additional agents require ablation evidence that they improve validity or efficiency;
- a learned risk model before reliable features, labels, and calibration data exist;
- a multi-language, multi-framework platform in its first strong version;
- a React application, Kubernetes deployment, or cloud control plane before the core local experiment works;
- a claim that Docker alone safely contains fully hostile code.

## Conceptual contract

PatchProof consumes:

- a **task**, including its **issue** and repository metadata;
- the immutable **base commit**;
- a **candidate patch**;
- a declared environment and verification configuration; and
- optionally an **agent run** and its ordered **trajectory**.

It produces:

- execution and test artefacts;
- zero or more evidence-linked **verification findings**;
- a **verification report** that records methods, results, limitations, and provenance; and
- a **risk assessment** that is policy-derived and distinguishable from the underlying findings.

PatchProof must be able to say “inconclusive” or abstain when the repository cannot be reproduced, generated tests are invalid, evidence conflicts, or required provenance is missing. Environment failure must not be silently counted as candidate-patch failure.

## Expected public artefacts

The project aims to produce the following public artefacts, subject to licensing and dataset-redistribution constraints:

1. **Open-source repository** — typed, tested code; context documents; task and experiment schemas; example configurations; and contributor guidance.
2. **Benchmark results** — reproducible, versioned measurements on a disclosed task subset, including uncertainty, exclusions, invalid runs, latency, token use, API cost where available, and compute cost. No benchmark results exist at the scaffold stage.
3. **Technical report** — methodology, related-work verification, failure taxonomy, experimental design, results, threats to validity, and lessons from real use.
4. **CLI** — local commands for environment diagnostics, task validation, verification, experiment execution, and report inspection as those capabilities are implemented.
5. **GitHub Action** — a later thin integration over the verified core, not a separate implementation of verification logic.
6. **Reproducible demo** — a small, legally redistributable example showing the base commit, candidate patch, checks, findings, retained artefacts, and report end to end.

These are planned outputs rather than current deliverables or performance claims. The product boundary and delivery stages are defined in [`03_PRODUCT_SCOPE.md`](03_PRODUCT_SCOPE.md); implementation sequencing belongs in [`09_IMPLEMENTATION_PLAN.md`](09_IMPLEMENTATION_PLAN.md).
