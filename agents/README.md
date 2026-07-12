# PatchProof Agent Context

This directory is the persistent project context for coding agents and human contributors. It exists to keep implementation work aligned across sessions without forcing every contributor to load every design document. The files separate motivation, scope, architecture, engineering policy, unresolved questions, and adopted decisions so that each task can begin with the smallest sufficient context.

The root [`AGENTS.md`](../AGENTS.md) is the operational entry point. Start there, then read the files relevant to the work at hand. Do not treat this directory as a substitute for inspecting the current code, tests, configuration, and repository history.

## Reading order

For first-time orientation, read the documents in numerical order:

1. [`00_PROJECT_IDEA.md`](00_PROJECT_IDEA.md) — thesis, users, differentiator, and intended public artefacts.
2. [`01_BACKGROUND_AND_MOTIVATION.md`](01_BACKGROUND_AND_MOTIVATION.md) — why independent patch verification is needed and which project-owner experience shapes the priorities.
3. [`02_RESEARCH_CONTEXT.md`](02_RESEARCH_CONTEXT.md) — research and product landscape, with unverified claims explicitly marked.
4. [`03_PRODUCT_SCOPE.md`](03_PRODUCT_SCOPE.md) — target workflow, MVP boundary, non-goals, and success criteria.
5. [`04_SYSTEM_ARCHITECTURE.md`](04_SYSTEM_ARCHITECTURE.md) — components, execution sequence, and replaceable interfaces.
6. [`05_DATA_MODEL_AND_SCHEMAS.md`](05_DATA_MODEL_AND_SCHEMAS.md) — conceptual entities, identity, provenance, and serialisation.
7. [`06_AGENT_AND_TOOL_DESIGN.md`](06_AGENT_AND_TOOL_DESIGN.md) — agent adapters, tool boundaries, trajectory capture, and budgets.
8. [`07_EVALUATION_STRATEGY.md`](07_EVALUATION_STRATEGY.md) — metrics, baselines, ablations, uncertainty, and threats to validity.
9. [`08_FAILURE_TAXONOMY.md`](08_FAILURE_TAXONOMY.md) — patch, process, and verifier failure categories.
10. [`09_IMPLEMENTATION_PLAN.md`](09_IMPLEMENTATION_PLAN.md) — phased delivery plan and prioritised backlog.
11. [`10_ENGINEERING_STANDARDS.md`](10_ENGINEERING_STANDARDS.md) — binding development and reproducibility conventions.
12. [`11_SECURITY_AND_SANDBOXING.md`](11_SECURITY_AND_SANDBOXING.md) — threat model and execution constraints.
13. [`12_OPEN_QUESTIONS.md`](12_OPEN_QUESTIONS.md) — unresolved choices, defaults, required evidence, and deadlines.
14. [`13_DECISION_LOG.md`](13_DECISION_LOG.md) — adopted architecture decisions and their revisit conditions.

For a focused implementation task, it is normally sufficient to read the root `AGENTS.md`, the relevant design file, `10_ENGINEERING_STANDARDS.md`, `11_SECURITY_AND_SANDBOXING.md` when execution is involved, and any applicable entries in `13_DECISION_LOG.md`.

## Authority and precedence

The documents have different roles:

| Files | Role | Authority |
| --- | --- | --- |
| `00`–`02` | Descriptive context: intent, motivation, and a research map | Informative; update when understanding or verified evidence improves |
| `03` | Product and research boundary | Authoritative for scope until an adopted decision changes it |
| `04`–`09` | Working technical and evaluation specifications | Authoritative for the current phase, subject to recorded architecture decisions |
| `10`–`11` | Engineering and security policy | Binding unless a more specific adopted decision explicitly supersedes a rule |
| `12` | Open questions and provisional defaults | Non-binding; defaults enable reversible progress but are not final decisions |
| `13` | Adopted decisions | Binding; later accepted entries supersede earlier conflicting entries |

The current code and tests describe what is implemented, but they do not silently redefine intended scope or architecture. If implementation and documentation disagree, identify the discrepancy; do not assume either side is correct. Resolve consequential conflicts by updating the design and decision log together.

Within these documents, use this precedence order when statements conflict:

1. a later accepted entry in `13_DECISION_LOG.md`;
2. security constraints in `11_SECURITY_AND_SANDBOXING.md`;
3. scope in `03_PRODUCT_SCOPE.md`;
4. the relevant technical specification in `04`–`10`;
5. descriptive context in `00`–`02`.

Escalate a conflict that cannot be reconciled safely. Never use an unresolved question as though it were an adopted decision.

## Selective reading guide

| Task | Read at minimum |
| --- | --- |
| Orienting to PatchProof | `00`, `03`, and `04` |
| Changing product scope or priorities | `03`, `09`, `12`, and `13` |
| Adding or changing a component | `04`, `05`, `10`, `11`, and `13` |
| Defining task manifests or persisted artefacts | `05`, `07`, `10`, and `13` |
| Integrating an agent or normalising a trajectory | `05`, `06`, `07`, `08`, and `11` |
| Adding a verification check | `04`–`08`, `10`, and `11` |
| Designing an experiment | `02`, `05`, `07`–`10`, `12`, and `13` |
| Changing sandbox or subprocess behaviour | `04`, `05`, `10`, `11`, and `13` |
| Building reports or risk policy | `05`, `07`, `08`, `12`, and `13` |
| Research claims or external-facing prose | `01`, `02`, `03`, and the actual measured artefacts |

## Shared terminology

Use these terms consistently; detailed fields belong in `05_DATA_MODEL_AND_SCHEMAS.md`.

- **task**: the evaluation unit that identifies an issue, repository, base commit, expected behaviour, and evaluation metadata;
- **issue**: the natural-language problem statement associated with a task;
- **base commit**: the immutable repository revision against which baseline behaviour and the candidate patch are defined;
- **candidate patch**: the exact proposed repository change being independently verified;
- **agent run**: one bounded attempt by a named patch-producing agent under a recorded model, prompt, harness, environment, seed, and budget;
- **trajectory**: the ordered, timestamped events captured from an agent run, including tool calls, results, edits, tests, and termination;
- **verification run**: one invocation of PatchProof against one immutable task revision and candidate patch, including partial or failed lifecycle state;
- **verification finding**: one evidence-linked result from a verification module, with severity, confidence or certainty semantics, and provenance;
- **verification report**: the assembled account of inputs, execution, findings, limitations, and artefact references for one candidate patch;
- **risk assessment**: the policy output that estimates or categorises the risk that a candidate patch is incorrect, based on recorded evidence;
- **experiment run**: a reproducible execution of a declared configuration across one or more tasks and, where applicable, repeated agent runs.

Do not use **task**, **agent run**, and **experiment run** interchangeably. Do not describe a risk assessment as proof of correctness.

## Updating context

Keep changes narrow and reviewable:

1. Inspect the relevant implementation, tests, context documents, and recent decision entries.
2. Edit the document that owns the concept; link to it elsewhere instead of copying long passages.
3. Preserve explicit distinctions between current behaviour, planned behaviour, assumptions, and measured results.
4. Add or update a `12_OPEN_QUESTIONS.md` entry when evidence is missing or a consequential choice remains unresolved.
5. Add a compact entry to `13_DECISION_LOG.md` when scope, architecture, security posture, data compatibility, or evaluation interpretation changes materially.
6. Update `04_SYSTEM_ARCHITECTURE.md`, related schemas, tests, and operational documentation in the same change when architecture changes.
7. Record schema or artefact compatibility implications and migration needs rather than silently changing meaning.

Decision-log entries are append-oriented. Do not rewrite an accepted decision to conceal a reversal; add a superseding entry and link the two. Descriptive files may be corrected in place, but research assertions require a verified source and evaluation assertions require traceable measured artefacts.

## Evidence discipline

- Mark uncertain research statements with `TODO: verify source` until a primary or otherwise appropriate source has been checked.
- Never invent citations, benchmark results, costs, reliability figures, or user feedback.
- Label planned metrics and target criteria as plans, not results.
- Preserve raw artefacts and structured metadata needed to reproduce every reported result.
- Report environment failures, missing data, invalid tests, and abstentions explicitly rather than converting them into patch failures or successes.
- Record the commands and configuration used for material experiments.

This context is deliberately modular. Keep it useful by preferring precise ownership and links over duplicated project prose.
