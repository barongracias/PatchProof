# Background and Motivation

## Why independent verification is needed

Coding agents can produce changes that are syntactically clean, locally plausible, and accompanied by persuasive explanations. Those signals are useful, but none establishes that the candidate patch satisfies the issue. PatchProof begins from a stricter premise: patch-producing behaviour and patch-verifying behaviour have different objectives and should be evaluated independently.

This document explains the motivation. It does not assert measured PatchProof results or summarise the full research literature; the living research map is in [`02_RESEARCH_CONTEXT.md`](02_RESEARCH_CONTEXT.md), and evaluation design is in [`07_EVALUATION_STRATEGY.md`](07_EVALUATION_STRATEGY.md).

## Existing tests are an incomplete oracle

Repository test suites reflect the behaviours their maintainers anticipated and chose to encode. An issue commonly identifies a behaviour that those tests did not cover; otherwise the defect might already have been exposed. Consequently, “all original tests pass after applying the candidate patch” is necessary evidence for many tasks but not sufficient evidence of issue correctness.

An original test suite may be incomplete because it:

- omits the failing input, boundary condition, platform, or interaction described by the issue;
- asserts that execution completes but not that the result is semantically correct;
- checks a nearby abstraction while missing the public behaviour;
- lacks negative or regression cases;
- depends on optional services or environment state and is therefore skipped;
- contains flaky tests that blur causal interpretation;
- was weakened, deleted, or bypassed by the candidate patch; or
- cannot observe a compatibility or performance regression introduced elsewhere.

PatchProof should therefore record original-test outcomes but also ask what those tests actually discriminate. Issue-conditioned tests, changed-line coverage, mutation testing, integrity checks, and explicit behavioural claims are complementary ways to strengthen the oracle. They remain fallible: a generated test can encode the wrong interpretation, and a surviving mutation may be irrelevant. Evidence validity must be assessed rather than assumed.

## Passing tests does not prove issue correctness

A candidate patch can pass all visible tests for several reasons other than being fully correct:

- it fixes the demonstrated example but not the general behaviour;
- it special-cases visible values;
- it changes an internal path while the real public path remains broken;
- it suppresses an exception or warning without resolving the underlying state;
- it accepts invalid input to satisfy one case and breaks the documented contract;
- it introduces a regression outside the exercised test set;
- it alters tests, fixtures, configuration, dependency pins, or environment detection so that checks no longer run; or
- it relies on local state not present in a clean environment.

“Proof” in the project name denotes an aspiration toward stronger, inspectable evidence, not formal verification. A verification report must distinguish observed facts from inferences and must retain limitations. Even a low-risk assessment cannot prove absence of unseen faults.

## Binary solve rate hides process failures

A binary task label compresses several distinct outcomes. It can obscure:

- whether the repository was reproducible at the base commit;
- whether a failure was caused by the environment, the harness, or the candidate patch;
- whether the agent found the relevant file and symbol efficiently or arrived there by chance;
- whether it reproduced the issue before editing;
- whether it ran meaningful tests after the final edit;
- whether it recovered after a failed approach;
- whether it exhausted a budget or terminated prematurely;
- whether the final patch passed through test weakening or excessive edits; and
- whether a verifier's generated test was valid and discriminative.

Patch correctness and agent-process quality must remain separate axes. A correct candidate patch can come from a poor trajectory; an exemplary trajectory can still end with an incorrect patch. PatchProof should preserve both so that agent developers can improve harnesses and reviewers can assess the final change without conflating the two.

Likewise, infrastructure failures and invalid evaluations require explicit states rather than forced pass/fail labels. A reproducible evaluation programme should disclose exclusions, abstentions, and missing telemetry.

## Repository context, tool use, and validation change outcomes

Repository-level software work is not only a code-generation problem. The agent must form and revise a hypothesis using distributed evidence: issue text, public APIs, implementation, tests, configuration, dependencies, version history, and tool output. Outcomes can depend on:

- which files and symbols are retrieved and in what order;
- whether tests, documentation, callers, and type information are included;
- whether the issue is reproduced before edits;
- whether tool output is read and acted upon;
- whether Git state and the exact base commit are controlled;
- whether tests are selected narrowly enough for rapid feedback and broadly enough for regression detection;
- how retries and failures affect subsequent reasoning;
- which stopping condition ends the agent run; and
- whether token, latency, command, and cost budgets encourage premature conclusions.

This motivates complete, normalised trajectory capture. A trajectory should record ordered tool calls, results, edits, executions, and termination information with timestamps and provenance. It should not be reduced to a prose summary created after the fact. Sensitive reasoning content is not required for useful observability; structured actions and external evidence are the priority.

Repository-context construction matters to the verifier as well. Loading an entire repository is expensive and noisy, while retrieving only the changed file can miss callers, tests, contracts, and regression surfaces. PatchProof should make context selection inspectable and evaluate it as a component rather than burying it inside a monolithic prompt.

## Reproducible real-task evaluation for coding-agent teams

Coding-agent teams need to compare models, prompts, tools, context policies, stopping rules, and harness versions. Aggregate solve rate alone cannot determine why one configuration changed or whether an apparent improvement is robust. Real repository tasks introduce substantial variation in dependency setup, test duration, issue ambiguity, patch size, and evaluation strength.

PatchProof should support controlled comparisons by preserving:

- immutable task, repository, base-commit, and candidate-patch identities;
- agent name, model name, harness configuration, prompt or prompt hash, and budget;
- environment image identity, commands, dependency state, and random seeds;
- start and end timestamps, durations, token use, API cost where available, and compute cost methodology;
- raw stdout, stderr, test reports, diffs, coverage, mutations, and verifier artefacts;
- repeated agent runs where stochasticity matters; and
- task-level paired analysis with uncertainty, invalid-run handling, and disclosed exclusions.

This creates a bridge between benchmark evaluation and reliability engineering. The goal is not only to rank configurations but to find failure modes that can be fixed and to determine whether a verifier adds signal beyond simpler baselines.

## Maintainers need evidence, not unsupported confidence

A reviewer deciding whether to merge a candidate patch needs concrete evidence and a clear account of uncertainty. An LLM's confidence statement is not calibrated evidence, and a long narrative can hide the absence of execution.

A useful verification report should let a reviewer answer:

- what was checked, in which environment, at which base commit;
- which issue requirements were extracted and how ambiguous they remain;
- which commands ran and with what exit codes;
- whether each test existed at the base commit, came from the candidate patch, or was generated by the verifier;
- whether a targeted test fails on the base commit and passes on the candidate patch for the intended reason;
- whether original tests, broader regression tests, integrity checks, coverage, and mutations support or weaken the case;
- which evidence comes from the candidate patch versus the trajectory;
- whether any check was skipped, invalid, flaky, timed out, or blocked by the environment; and
- why the risk policy reached its assessment and what would change it.

The report should help a human make a decision; it should not impersonate a merge authority. Findings need stable identifiers and artefact links so that reviewers can inspect failures rather than trust a summarising model.

## Project-owner background and resulting technical priorities

The project owner brings strong Python and SQL experience, scientific experimentation practice, model-evaluation experience, and familiarity with paired-bootstrap uncertainty analysis. Work on reinforcement learning and agent workflows includes diagnosing reward hacking, response collapse, and overtraining. These strengths directly influence PatchProof's priorities:

- treat the evaluation harness as a scientific instrument whose configuration and failures must be observable;
- design task-level paired comparisons rather than relying only on unpaired aggregate scores;
- quantify uncertainty and separate task variation from repeated-run stochasticity;
- assume metrics can be gamed and inspect whether the verifier rewards shallow proxies;
- preserve raw data so analyses can be audited and recomputed;
- look for collapse modes, leakage, overfitting to visible tests, and feedback loops;
- prefer interpretable risk features and calibration checks before a learned risk model; and
- use Python-first, typed, testable components and structured data that remain easy to analyse with SQL or dataframe tooling.

The owner has less prior experience building coding-agent harnesses and production developer tooling. PatchProof is intentionally designed to close those gaps. This leads to additional priorities:

- implement one narrow end-to-end harness before adding providers or orchestration layers;
- make Git, Docker, subprocess, timeout, and artefact semantics explicit rather than treating them as incidental plumbing;
- test failure paths and clean-environment reproduction early;
- expose operational diagnostics through the CLI;
- gather feedback from real developer workflows after the core experiment is trustworthy; and
- document security limitations rather than overclaiming isolation.

This background should shape implementation choices only where it improves experimental validity or engineering reliability. It is not evidence that the planned system works.

## Design consequences

The motivation yields several durable principles:

1. **Independent evidence before confidence.** Do not accept the producer's explanation as verification.
2. **Deterministic checks before complex orchestration.** Establish the value of baseline execution, integrity checks, targeted tests, regression checks, and provenance before adding multiple agents.
3. **Patch and process remain distinct.** A risk assessment may incorporate both, but reports must expose their separate contributions.
4. **A valid oracle is a first-class concern.** Generated tests require validation, and weak tests must not be counted as strong evidence.
5. **Failure states are data.** Environment failures, invalid tests, timeouts, retries, and abstentions must be retained.
6. **Reproducibility is a feature.** Immutable identities, exact configuration, environment hashes, commands, seeds, and raw artefacts are required for credible results.
7. **Evaluation must evaluate itself.** Baselines, ablations, calibration, paired analysis, leakage controls, and threats to validity are part of the product thesis.
8. **Human judgment remains central.** PatchProof should make review faster and better informed without claiming formal certainty or automatic merge authority.

The binding product boundary is in [`03_PRODUCT_SCOPE.md`](03_PRODUCT_SCOPE.md), and consequential changes must be recorded in [`13_DECISION_LOG.md`](13_DECISION_LOG.md).
