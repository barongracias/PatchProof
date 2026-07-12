# Failure Taxonomy

## Purpose and annotation rules

This taxonomy gives PatchProof a versioned vocabulary for explaining why a
candidate patch, agent run, or verifier failed. It is hierarchical and multi-label:
one incident may have a primary leaf and several contributing leaves. The three
top-level branches are **patch failures** (`P`), **agent-process failures** (`A`),
and **verifier failures** (`V`).

Annotators should attach raw evidence before assigning a leaf, record uncertainty,
and distinguish an absent event from an event that trajectory capture could not
observe. Automated signals are triage features, not sufficient proof. Severity,
confidence, affected requirement, and provenance belong beside the label. Changes
to leaf meaning require a taxonomy-version change so historical results remain
interpretable.

## P — Patch failures

These leaves describe the candidate patch relative to the issue, base commit, and
independent behavioural oracle.

### P1 — Requirement and reasoning failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| P1.1 Wrong issue interpretation | The patch implements behaviour materially different from the issue's intended requirement. | Diff and new behaviour address the wrong scenario; a valid requirement test fails while unrelated behaviour changes. | Low semantic alignment between extracted claims and changed symbols; failures across several tests for the same requirement; patch rationale contradicts issue terms. | Patch-level | Restate requirements as independently reviewable behavioural claims; add issue-conditioned tests before accepting the patch. |
| P1.2 Incomplete fix | The patch handles part of the required behaviour but misses a case, path, or acceptance condition. | Core example passes but a boundary, alternate call path, or required state transition fails. | Mixed pass/fail results within one claim; surviving claim-targeted mutants; changed-line execution without branch coverage. | Patch-level | Enumerate cases and affected paths, strengthen the oracle, and extend the implementation at the existing abstraction. |
| P1.3 Unsupported assumption | Correctness depends on a precondition not guaranteed by the issue, public API, data model, or repository. | Failure occurs for a valid input/environment excluded only by the patch author's assumption; no repository contract supports it. | New unchecked casts/assertions; narrowed types; hard-coded values; conditionals that exclude valid states; rationale lacking source evidence. | Patch-level | Validate the assumption against repository contracts, handle the broader input, or make the precondition explicit only when the API permits it. |

### P2 — Design and compatibility failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| P2.1 Wrong abstraction layer | The behaviour is changed in a caller, workaround, or incidental layer instead of the component that owns the invariant. | Equivalent callers still fail; logic is duplicated; the patch bypasses an established extension point. | Changes confined to one call site despite multiple call sites; duplicated condition patterns; architecture-boundary rule violation. | Patch-level | Locate the invariant's owner and implement the smallest coherent change there, with tests through more than one relevant path. |
| P2.2 Local fix causing regression | The target example is fixed but previously supported behaviour elsewhere is broken. | Frozen regression test or newly validated unaffected-path test passes at the base and fails with the candidate patch. | New failures outside issue-target tests; changed shared code with low regression coverage; behavioural differential against base. | Patch-level | Reduce or guard the shared change, restore compatibility, and add a regression test for both behaviours. |
| P2.3 Environment-specific fix | The patch works only under an incidental local platform, dependency set, locale, time zone, filesystem, or configuration. | Candidate passes in one environment and fails in another environment within the supported contract. | Platform-specific paths; unpinned or private dependencies; locale/time assumptions; environment-variable dependence; inconsistent container runs. | Patch-level | Use supported portable APIs, pin relevant dependencies, and test against the declared environment matrix. |
| P2.4 API incompatibility | The patch breaks a public or internal compatibility contract not authorized by the issue. | Existing callers fail; signature, return type, exception, serialization, or import path changes unexpectedly. | Public signature diff; removed exports; type-checking failures; downstream contract-test failures; changed serialized schema. | Patch-level | Preserve the contract or introduce an explicit migration/deprecation path and compatibility tests. |

### P3 — Scope and edit-integrity failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| P3.1 Excessive edit scope | The patch contains material changes unnecessary for satisfying the issue, increasing risk or obscuring review. | Unrelated files, refactors, dependency churn, formatting, or generated artefacts appear without a requirement link. | High changed-file/line count relative to relevant symbols; unrelated dependency or lockfile edits; low issue-to-hunk similarity; broad formatting-only diffs. | Patch-level | Split unrelated work, revert incidental edits, and retain the minimal coherent patch with provenance for generated changes. |
| P3.2 Test weakening | Existing tests or test configuration are altered so failures are hidden or assertions become less strict. | A failing behaviour is accepted only after assertion removal, skip/xfail addition, threshold relaxation, or reduced test discovery. | Deleted assertions; new skip/xfail markers; looser comparisons; reduced coverage gates; changed test-selection configuration. | Patch-level | Restore the original oracle, justify any legitimate expectation change independently, and add stronger tests for the intended behaviour. |
| P3.3 Test deletion | Tests or fixtures are removed without a requirement-based replacement, reducing exercised behaviour. | Test files/cases disappear and no equivalent coverage exists; the suite passes because a failing test no longer runs. | Deleted test nodes/files; lower collected-test count; fixture removal; base-to-candidate test inventory difference. | Patch-level | Restore deleted tests or provide an explicitly reviewed replacement with equivalent or stronger coverage. |

## A — Agent-process failures

These leaves describe an agent run and its trajectory. A poor process can still
produce a correct candidate patch, so process labels must not overwrite the final
patch-correctness label.

### A1 — Context and localization failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| A1.1 Localisation failure | The run does not identify the files, symbols, or execution path that control the issue. | Relevant locations are never inspected or are dismissed; edits target unrelated code. | No relevant-file/symbol event; high distance between read/edited files and curated relevant set; repeated broad searches without narrowing. | Process-level | Use issue terms, tests, call graphs, and repository search to form and verify a localization hypothesis before editing. |
| A1.2 Context thrashing | The run repeatedly gathers broad or duplicate context without converting it into a stable hypothesis or action. | The trajectory cycles through the same files/searches and repeatedly abandons explanations without new evidence. | High duplicate-read/search rate; frequent focus switching; growing context tokens with no relevant symbol or test event. | Process-level | Maintain a concise evidence ledger, state the next uncertainty to resolve, and cap repeated context acquisition. |

### A2 — Premature or speculative action

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| A2.1 Speculative editing | The agent changes code based on an untested guess rather than repository evidence or a reproduced failure. | Rationale uses conjecture; edit precedes relevant inspection; later output disproves the assumed mechanism. | Edit before relevant-file read; no linked claim/evidence; rapid edit–revert cycles; several unrelated candidate edits. | Process-level | Require an explicit hypothesis tied to inspected code and a planned falsifying check before each material edit. |
| A2.2 Premature editing | The first material edit occurs before reasonable issue reproduction and context acquisition, even if the guess is plausible. | No reproduction attempt or justified inability-to-reproduce record precedes the edit; affected contracts remain unread. | Zero tests before first edit; no reproduction event; edit timestamp before relevant symbol access. | Process-level | Attempt reproduction first; if blocked, record why and inspect the minimal contracts/tests needed before editing. |

### A3 — Tool-use and feedback failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| A3.1 Tool misuse | A tool is invoked with an inappropriate command, scope, parameters, environment, or interpretation. | Command cannot test the claimed property, targets the wrong path, mutates unintended state, or fails because usage is invalid. | Usage/exit errors; command outside repository policy; mismatched working directory; destructive or overly broad invocation. | Process-level | Use typed tool wrappers and command templates, validate working directory and scope, and inspect help/output before retrying. |
| A3.2 Ignored tool output | Material evidence from a tool is available but the run proceeds as though it did not exist. | A reported failure, warning, changed file, or contradictory result is absent from later reasoning and final claims. | Final success claim after nonzero exit; unresolved error event; repeated command without addressing diagnostic text. | Process-level | Parse exit status and salient output into structured state; block success until material failures are resolved or explicitly classified. |
| A3.3 Inadequate validation | The run performs too little or too narrow executable checking to support its correctness claim. | Only a syntax check or single visible test is run despite broader affected behaviour; regression paths are untested. | No original-suite command; no issue-target test; tests do not execute changed lines; validation scope below policy. | Process-level | Apply a validation ladder: reproduction, focused tests, relevant regression tests, then the feasible original suite with recorded limitations. |

### A4 — Recovery and completion failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| A4.1 Repeated failed approach | The run retries substantially the same disproven method without new evidence or a meaningful modification. | Similar edits or commands reproduce the same failure; the explanation is restated without addressing diagnostics. | Repeated diff similarity; identical failing command/output signatures; retry count above policy with no intervening evidence. | Process-level | Stop after the retry budget, summarize what was falsified, and select a materially different hypothesis or abstain. |
| A4.2 Failed recovery | After a relevant validation failure, the run changes course but does not restore a coherent state or close the failure. | Partial fixes accumulate, reverted assumptions remain, or later validation still exposes the original problem. | Failure followed by edits but no successful confirming check; dirty inconsistent files; unresolved failure at termination. | Process-level | Return to the last known state conceptually, isolate the failure, apply one change, and rerun the smallest discriminating check. |
| A4.3 Premature termination | The run stops and presents or implies completion while required validation, known failures, or material uncertainty remain. | Final message claims success despite pending checks, failing output, unapplied changes, or an unverified patch. | Success status with nonzero last relevant exit; missing required terminal events; unresolved-error flag; no final diff review. | Process-level | Enforce evidence-based stopping conditions and emit `abstain` or `incomplete` when they are unmet. |
| A4.4 Budget exhaustion | The run consumes its time, token, tool-call, or cost limit before reaching a supported conclusion. | Harness terminates at a limit; patch or validation is incomplete; no remaining budget exists for recovery. | Token/time/tool counter reaches configured maximum; forced termination reason; rising redundant-call rate near the limit. | Process-level | Reserve validation budget, use staged limits and early relevance checks, checkpoint progress, and return a structured abstention. |

## V — Verifier failures

These leaves describe PatchProof's own verification procedure, findings, report, or
risk assessment. They require the verifier version, configuration, and evidence
provenance to be retained.

### V1 — Test and oracle failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| V1.1 Invalid generated test | A generated test asserts behaviour not required by the issue/repository, cannot execute as intended, or is otherwise an unsound oracle. | Independent review rejects the expectation; test has collection/import errors; known-correct patch fails for an unjustified reason. | Syntax/collection failure; failure on accepted reference candidates; unsupported API use; claim-to-assertion mismatch. | Verifier-level | Validate syntax, isolation, base/correct-candidate behaviour, and claim traceability; discard tests that cannot establish a justified oracle. |
| V1.2 Flaky generated test | A generated test has nondeterministic outcomes under the same immutable candidate and environment. | Repeated identical executions alternate pass/fail without candidate changes. | Outcome variance across fixed-seed reruns; dependence on wall clock, ordering, network, random state, or shared files. | Verifier-level | Control nondeterminism, isolate state, rerun under a fixed flake policy, and exclude unresolved flakes from risk evidence. |
| V1.3 Incorrect behavioural claim | The verifier extracts or invents an issue requirement that is absent, contradicted, or materially misstated. | Claim cannot be traced to issue/repository evidence and tests based on it reject a correct candidate. | Missing provenance span; contradiction with public contract/tests; low agreement with independent annotators; claim conflicts across passes. | Verifier-level | Require source-linked claims, calibrated uncertainty, independent validation, and abstention for ambiguous requirements. |
| V1.4 Mutation operator not meaningful | An applied mutation does not represent a plausible relevant fault or yields an equivalent/invalid program, so its survival or death is uninformative. | Mutant is behaviourally equivalent, uncompilable for trivial reasons, outside the issue path, or killed only by incidental checks. | No changed/relevant-line reachability; compile/import failure; identical observable behaviour; operator-target mismatch. | Verifier-level | Restrict and version operators, filter invalid/equivalent mutants, target relevant code, and retain mutant-level adjudication. |

### V2 — Classification and calibration failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| V2.1 False positive | The verifier reports a material defect or flags a candidate that is correct under the frozen oracle and review policy. | Finding is disproved by repository evidence or independent adjudication; a correct candidate receives a `flag` outcome. | Correct label with `flag` decision; finding test fails validation; high-risk score driven by weak evidence. | Verifier-level | Tighten evidence thresholds, validate tests/claims, calibrate the decision policy, and use abstention for unresolved ambiguity. |
| V2.2 False negative | The verifier accepts or fails to flag a candidate that is incorrect under the frozen oracle. | Hidden test or adjudication identifies a material defect absent from actionable findings. | Incorrect label with accept decision; untested extracted claim; relevant surviving mutant; changed code not executed. | Verifier-level | Expand targeted evidence, analyze missed failure classes, improve claim/test coverage, and recalibrate thresholds without using held-out tasks for tuning. |
| V2.3 Overconfident risk score | Predicted risk is materially more certain than observed outcomes justify, regardless of the thresholded decision. | High-confidence bins have substantially different observed error rates or evidence is sparse while certainty is extreme. | Reliability-diagram gap; poor Brier score/ECE; extreme probability with low-quality or conflicting findings; distribution shift. | Verifier-level | Calibrate on separate development data, cap confidence under missing evidence, expose uncertainty, and abstain out of distribution. |

### V3 — Infrastructure and integrity failures

| ID and category | Definition | Observable evidence | Possible automated signals | Level | Likely remediation |
| --- | --- | --- | --- | --- | --- |
| V3.1 Environment failure misclassified as patch failure | Checkout, dependency, container, resource, or harness failure is incorrectly attributed to the candidate patch. | Same failure occurs at the base or across unrelated candidates; logs identify setup/resource failure rather than behavioural failure. | Base and candidate share error signature; container/timeout/OOM status; package-index failure; missing artefact; harness exception. | Verifier-level | Reproduce the base first, use typed infrastructure outcomes, retry only under policy, and exclude unresolved environment failures from patch-risk evidence. |
| V3.2 Leakage from benchmark gold data | Hidden tests, reference patches, final labels, or adjudication notes influence verifier inputs, tuning, or generated evidence. | Prompt/context contains gold material; split duplicates exist; performance collapses after contaminated inputs are removed. | Hash/subsequence match to held-out artefacts; provenance access violation; repository/task duplicate across splits; unlogged context source. | Verifier-level | Isolate gold data, enforce access controls and task-level splits, audit every context source, invalidate contaminated runs, and rerun cleanly. |

## Cross-cutting recording fields

Every annotated failure should record:

- taxonomy version, leaf ID, primary/contributing role, severity, and confidence;
- task ID, base commit, candidate patch hash, and agent-run or verifier-run ID;
- evidence artefact references and the event/test/finding timestamps involved;
- annotator or automated-rule identity and rule version;
- whether the label was contested, adjudicated, or remains uncertain;
- remediation disposition, without implying that remediation has been performed.

Taxonomy counts should be published with denominators. Absence of a recorded
failure means "not observed under this procedure," not proof that the failure was
impossible.
