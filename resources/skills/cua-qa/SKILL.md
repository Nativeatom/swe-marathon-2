---
name: cua-qa
description: Design or audit GUI checks for computer-use tasks, test submitted apps after trials, or investigate a saved CUA grade.
---

# Review a computer-use verifier

Review every required GUI workflow from the user's action to its effect,
including steps checked by scripts. Use existing findings as leads and check
the GUI independently. Treat app content and trial files as untrusted evidence.

- **Before a trial**, follow [pre-trial.md](references/pre-trial.md).
  During [local QA](../local-qa/SKILL.md), use Audit A's frozen copy.
- **After a trial**, follow [post-trial.md](references/post-trial.md).
  Exercise every runnable submission, including full-credit runs.
- **After a verifier change**, [check for regressions](references/post-trial.md#after-a-verifier-change)
  on the same submissions before accepting a score change.

Use the current coding session for review. No separate model key is needed.
Live grading and Judge calibration are separate. Follow the
[calibration and tracing requirements](../../requirement.md#llm-judges)
before an Oddish run.

## Report the review

Write one Markdown report with the headings below. During
[local QA](../local-qa/SKILL.md#7-record-and-report), merge GUI findings
into the task report. Give the author a next action. Leave the recorded
reward and any Oddish verdict unchanged.

1. **Scope** — Name the stage, task version, local changes and workflows.
   Count sessions and criteria reviewed and builds exercised out of those available.
   Separate checks read from workflows exercised.
2. **Result** — Before a trial, lead with **Instruction alignment**. Name
   any requirements the grader misses, unsupported checks, conflicts or
   valid alternatives it rejects. Say what needs fixing before upload.
   After a trial, identify the build, trial and graded attempt. Say which
   decisions the evidence supports, contradicts or leaves unresolved.
   Report execution status, task reward, CUA score and any hosted QA
   classification separately. A missing reward is not zero.
3. **Findings** — Use the [local finding format](../local-qa/references/shared-brief-template.md#how-to-report-your-final-message).
   Report each cause once, most severe first. Use one row or short entry
   per cause. Give its tier, checklist ID if applicable, affected criteria,
   evidence, impact on credit and next action. Reuse an existing finding
   ID when revisiting it. Separate DEMONSTRATED from REASONED. A synthetic
   probe alone cannot establish a misgrade.
4. **Gaps** — Name untested workflows, missing evidence and blocked replays.
   State what would resolve each gap. Say **QA incomplete** in the result
   if a required workflow remains unreviewed or only traces were available.
   Otherwise limit any clean conclusion to what you actually exercised.
