---
name: cua-qa
description: Plan or review computer-use (CUA) grading. Discover reference workflows, audit coverage, challenge a verifier with realistic counterexamples, or investigate a saved grade.
---

# Design and check a CUA verifier

For a focused question, start at the relevant step. For readiness, work
through all four on one revision. Reuse current [evidence](../../../cua/QA.md#review-artifacts)
and keep it private.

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
For `cua-verify`, [compare the saved runs](../../../cua/QA.md#use-a-tasks-controls)
with `validate`. For a task-local grader, inspect its native report and trace.

Inspect discrepancies, expected failures, retry reversals and a sample of passes.

1. Did the agent reach the behavior, or did an earlier failure block it?
2. What could the grader see? Compare the trace with the selected screenshots
   (`shots_judged` when available) and command output. Archives may omit frames.
3. Do those observations support the grade and reason? Reproduce doubtful steps.

Lead with the decision and the strongest evidence. For each material issue,
cite the workflow, criterion and reproduction, then give the smallest fix and
the check to rerun. For a full review, [report coverage and remaining
gaps](../../../cua/QA.md#task-review). Keep routine passes in the artifacts.
