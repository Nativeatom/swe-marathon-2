---
name: cua-qa
description: Design or audit computer-use (CUA) checks, test submissions interactively after trials, or investigate a saved grade.
---

# Review a CUA verifier

Use the pre-trial audit for task design and local QA. For post-trial QA,
exercise every runnable submission before comparing grades. Work on one
task version and identify local edits.

## Pre-trial audit

Read the brief and linked contracts before the grader. When the brief asks
for reference parity, try the important operations in the reference app.
Follow menus or handlers in the source to find paths you missed. Check which
effects a candidate can observe. If the app won't run, say what you inferred
from source and what still needs a live check.

For a draft, propose an input, action and observable result for each important
operation. Use deterministic checks for outputs you can parse and CUA for
interaction or appearance. A design review can stop here.

For an existing task, follow the runner from setup and generated inputs to
the assertions and score. Apply the [audit questions](../../../cua/cua_verifier/prompts/audit.md)
to each criterion and the suite. Could a valid alternative fail? Does the
parser read the file the GUI just wrote? If a prerequisite fails, which
independent work loses credit? Check partial credit, retries and skips.

Try to disprove the assumption that puts the most credit at risk. Look for
a real submission or change one thing in a private copy. For example, let
Save show success but discard the edit. Would the check catch it on reload?

- Establish the expected result independently. Compare the working and changed
  builds on the same input and seed, each from fresh state.
- Confirm the change actually took effect, even for an existing mutant. Run
  the relevant check. See whether another assertion already protects the same
  credit. Repeat if ordinary variation could explain the difference.
- If the probe reveals a gap, keep the smallest reproduction with the fix.
  A quick offline review can stop after one probe. Name the risks left open.

For central CUA, [lint the rubric](../../../cua/README.md#linting-and-pre-trial-rubric-audit).
For task-local graders, use their own checks and reports. Outside offline QA,
the optional model audit can review supplied files. Give it the full sessions
directory for coverage and read low-tier findings even on exit 0.

## Interactive post-trial QA

Review every submission, including full-credit runs. Start from the public
brief and the reference where relevant. Leave the rubric, reward, QA findings
and original trace closed until you've recorded your observations. If you've
already seen them, disclose that.

Launch the unchanged trial build in a fresh, isolated environment with its
declared inputs. If launch fails or only a trace survives, record the blocker.
You can still investigate the grade, but the interactive review is incomplete.

1. Walk through the important workflows. Verify their effects by reopening
   saved work, inspecting an export or using the result in the next operation.
2. Try to break a workflow that appears to work. Change one valid input near
   a boundary, repeat the action with different data or use another allowed
   route. For example, export two distinct meshes and check whether the
   second file still contains the first mesh.
3. Record the input, expected effect, observed result and evidence. Reproduce
   surprising behavior from fresh state. Check the same steps on the reference
   where the brief delegates behavior to it.

## Review trial evidence

Now compare your observations with the rubric, deterministic tests, actual
grade and [Oddish findings](../../ODDISH.md#trial-evidence). If an important
requirement has no clear check, try it in the app. If a check looks weak,
reproduce the original scenario and vary one thing it might miss. Where
possible, run the actual check on that case in isolation. If you only
tested the app, leave the verifier's response to the new case unverified.

1. Did the Explorer reach the behavior? Check the actions in `evidence.json`
   for a blocked step or an earlier failure.
2. What reached the Judge? Compare the trace with `shots_judged` in
   `reward-details.json` and the captured command output. Check for missing
   frames or clipped output.
3. Does the evidence support the credit awarded? Check retries and partial
   credit. Confirm a grading error against the actual criterion and trial.
   Missing evidence leaves the claim unverified.

If Save survives a reload but fails after closing the tab, a reload-only
criterion can still pass correctly. Report a coverage gap if the brief
requires persistence across visits and no other check covers it. Keep
out-of-scope observations separate. Never change the original reward.

For Judge changes, [rejudge saved evidence](../../../cua/README.md#offline-re-judging)
and check whether the selected evidence changed. Rerun the app after changes
to the build, scenario, inputs or Explorer.

## Report findings

For a batch, give the number of submissions exercised out of the total.
Name blocked trials and important workflows you couldn't test. Keep
execution status, reward and QA classification separate.

Add each cause once to the [local QA report](../local-qa/SKILL.md#7-record-and-report)
or answer the focused question directly. Cite the requirement, criterion or
missing check, file and line, and supporting evidence. Explain the credit at
stake, smallest fix and how to verify it. Keep the checklist code and tier
when available. Mark findings DEMONSTRATED or REASONED. If Oddish already
reported it, cite the finding ID, version, trial when applicable and artifact
path. Add only new evidence. Local `check_code` maps to Oddish
`taxonomy_check_id`. Oddish assigns the hosted verdict.

For repeated comparisons, [validate saved runs](../../../cua/README.md#validate-saved-runs)
against trusted labels. Check whether either model could read the labels or
variant names before treating a run as blind. Reserve F1 for a fixed
calibration set. Before upload, follow the
[judge calibration and trace requirements](../../requirement.md#llm-judges).
