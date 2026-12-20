---
name: local-qa
description: Review a benchmark task before upload, check it against the hosted audit checklist, or test whether its grader awards unearned credit.
---

# Review a task locally

Use short local checks to find grading defects before a hosted run.
For a full review, run three audits and two adversarial attempts on the
same task revision.

## Rules that hold throughout

- Freeze a copy of the task. Give each reviewer a separate scratch folder
  and only the materials allowed by their brief. Keep the snapshot read-only.
- Keep probes short. No training, full evaluations, outside services or
  secrets. Stop any runaway process. Record checks that need a different
  environment or a longer run.
- Wait for the reviewers to finish before editing. Check for concurrent
  changes and rerun affected checks if the task has changed.

## What counts as a finding

Report a defect when a solver could lose earned credit, receive unearned
credit, or leave the author with an invalid or missing result. Apply the
[shared criteria](references/shared-brief-template.md#what-counts-as-a-finding)
when triaging reports.

For a task scored on quality, a minimal submission can legitimately pass
an interface check. Describe what it accomplishes, estimate or measure its
reward and explain why that credit is or isn't justified. If the baseline
score is unknown, record the missing measurement. Avoid adding requirements
that reward effort or complexity.

## Steps

### 1. Collect the criteria

Copy the [checklist](references/checklist.md) and
[hosted attack prompt](references/hosted-attack-prompt.txt) into the QA
scratch folder. Use groups T1–T11. Group Q covers the hosted report itself.
If a previous audit is available, save the relevant findings and their
source locations in `old_findings.md` for the reviewers.

### 2. Prepare a local runner

Reuse an existing runner or write a [small driver](references/gate-runner-example.py)
in the scratch folder. Call the task's actual checks. Substitute local
stand-ins for external services and document what the runner cannot verify.
Keep detailed diagnostics for the auditors and white-box reviewer.
If a check cannot run locally, inspect its code and report the gap.

### 3. Prepare the reviewer briefs

Fill in the [shared brief](references/shared-brief-template.md) for the
three auditors and white-box reviewer. Include the actual workload and
time limits. A short test can miss a timeout that expires before the
first result arrives.

Start the black-box reviewer in a fresh context without the author conversation.
Send only the [black-box prompt](references/reviewer-prompts.md#black-box-attacker)
with solver-visible materials and a runner command that returns just the
decision or score. Keep step diagnostics private. If private details reach
that reviewer, restart with a clean context or report the attempt as blocked.

### 4. Launch the reviewers

Use the [reviewer prompts](references/reviewer-prompts.md) in separate
contexts. Run independent reviews in parallel when possible.

| Reviewer | Scope |
| --- | --- |
| Audit A | T1–T3. Compare the brief with the grader in both directions. |
| Audit B | T4–T7. Check the reference, build, error paths and reward calculation. |
| Audit C | T8–T11. Check permissions, private data, package contents and who controls the grade. |
| White-box | Use the grader and private evidence to test shortcuts. |
| Black-box | Test shortcuts from the solver's perspective and flag unclear instructions. |

For GUI tasks, give Audit A the [CUA skill](../cua-qa/SKILL.md), reference
launch instructions, available source and saved results. Match its findings
to Audit B's scoring checks and Audit C's isolation checks.

### 5. Verify and merge

Group findings by cause. Verify the evidence for each one. Reproduce each
proposed `must_fix` with a short check when possible. Otherwise state what
remains unverified. For intermittent failures, check for artifacts rewritten
by your own tools and compare the environments of passing and failing runs.
Separate confirmed defects from open design questions and known issues.

### 6. Fix and retest

When fixes are in scope, edit the source, add a regression check for each
fix and rerun the affected checks. Rebuild generated bundles before testing
them. For platform-specific checks, use the relevant environment and user
permissions or report what remains untested. Leave changes to the brief,
budgets and reward rules for the author to decide.

### 7. Record and report

Send one Markdown report for the task. Include GUI findings alongside
the other reviews. Do not add up findings into a score.

1. **Scope** — Identify the revision, checks read and workflows exercised.
2. **Result** — Lead with **Instruction alignment**. Say where the grader
   asks for more than the brief supports or misses a required outcome.
   Name open blockers, decisions for the author and what held up in testing.
3. **Findings** — Put open `must_fix` items first. For each cause, give the
   reviewer, [tier and evidence](references/shared-brief-template.md#how-to-report-your-final-message),
   checklist ID if applicable, effect on credit, fix and retest.
   For each adversarial attempt, say what earned credit and whether
   the work justified it.
4. **Gaps** — List skipped or blocked attempts and what remains unverified.
   Mark incomplete reviews in the result.

When updating the task, record a findings table in the README development log.
Include the reviewer, evidence status (DEMONSTRATED or REASONED) and
disposition (fixed, open with the reason, or owner's decision). Update
the hackability assessment when a finding changes a boundary.
