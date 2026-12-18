---
name: cua-qa
description: Plan or review computer-use (CUA) grading. Discover reference workflows, audit coverage, challenge a verifier with realistic counterexamples, or investigate a saved grade.
---

# Design and check a CUA verifier

For a focused question, start at the relevant step. For readiness, work
through all four on one revision. A focused finding can stay inline.
For repeatable checks, keep private evidence in
`<task>/experiment/cua-qa/<snapshot>/`. Record the step, revision and local
changes. Reuse matching artifacts and start a new snapshot if inputs change.

## 1. Discover the workflows

Start from the brief before reading the grader. [Explore the reference](references/discover.md)
and note each important action and observable result. Reuse the author's
coverage notes. Flag scope decisions for the author. A draft can stop here.

## 2. Audit the checks

Use the [audit checklist](references/audit.md). Map each workflow to the
assertion or CUA observation that would catch a wrong result. Check what
the runner actually executes and which decisions change credit.

## 3. Challenge the verifier

Start with the most consequential assumption the author's cases leave open.
[Try to disprove it](references/challenge.md) with a plausible broken
implementation or a valid alternative. Test the actual input and evidence
path. Check whether another test already catches it. Keep the smallest
reproducible case or explain what ruled it out. For readiness, repeat for
other risks that could change the recommendation. Name any you couldn't test.

## 4. Validate grades

Record independently established expectations before grading. Leave uncertain
criteria unlabeled. Reuse matching runs or start fresh for each build.
Use [`cua-verify validate`](../../../cua/README.md#validate-saved-runs) for quick
comparisons. Add `--require-review` for readiness. For a task-local grader,
inspect its native report and trace.

Inspect discrepancies, expected failures, retry reversals and a sample of passes.

1. Did the agent reach the behavior, or did an earlier failure block it?
2. What could the grader see? Compare the trace with the selected screenshots
   (`shots_judged` when available) and command output. Archives may omit frames.
3. Do those observations support the grade and reason? Reproduce doubtful steps.

## Report the decision

Lead with the strongest evidence. Cite each affected workflow, criterion,
reproduction, smallest fix and rerun. Keep routine passes in the artifacts.

- **Needs revision** when an important behavior lacks a meaningful check,
  a valid approach loses credit or a confirmed grading error affects credit.
- **Unverified** when essential evidence is missing or inconclusive.
- **Ready for the reviewed scope** when important workflows have checks,
  working and broken controls support the risky decisions and no material
  issue remains. State the limits of the sample.

For readiness, name unchecked workflows and separate observed behavior from
source inspection. Report reference matches and confirmed detections out of
active defects. Count each defect once, including blocked active cases in the
denominator. List inactive and unknown cases separately. Reserve F1 for
calibration on a fixed labeled set. Record the decision in the task README.
Before upload, check the [judge and trace requirements](../../requirement.md#llm-judges).
