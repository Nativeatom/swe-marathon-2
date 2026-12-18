---
name: cua-qa
description: Plan or review computer-use (CUA) grading, check coverage against a reference app, challenge a verifier or investigate a saved grade.
---

# Design and check a CUA verifier

For a focused question, use the relevant step. For readiness, review one
revision through all three steps. Keep private evidence under
`<task>/experiment/cua-qa/<snapshot>/` when you need to reproduce a result.
Identify the task step, revision and any local changes.

## 1. Review coverage

Read the brief and [check the reference](references/audit.md) before looking
at the grader. For a new task, propose the checks that would distinguish a
working app from a broken one. For an existing task, trace each important
behavior to an assertion and each grading restriction back to the brief.

## 2. Challenge the verifier

Start with the most consequential assumption the author's cases leave open.
[Try to disprove it](references/challenge.md) with a plausible broken
implementation or a valid alternative. Test the actual input and evidence
path. Check whether another test already catches it. Keep the smallest
reproducible case or explain what ruled it out. For readiness, repeat for
other risks that could change the recommendation. Name any you couldn't test.

## 3. Validate grades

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

For Judge changes, [rejudge saved evidence](../../../cua/README.md#offline-re-judging).
Compare `shots_judged` and command output before attributing a changed grade
to the Judge. Run the app again if the build, scenario, inputs or Explorer
changed. Flag any grade change you can't explain.

## Report the decision

Give one decision. Group findings by cause and lead with the strongest
evidence. For each, cite the criterion or missing requirement, file and
line. Explain the impact, smallest fix and how to verify it. Keep routine
passes in the artifacts.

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
