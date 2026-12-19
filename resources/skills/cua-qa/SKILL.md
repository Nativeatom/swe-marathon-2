---
name: cua-qa
description: Design or audit computer-use (CUA) checks, test submissions interactively after trials, or investigate a saved grade.
---

# Review a CUA verifier

Use the pre-trial audit for task design and local QA. For post-trial QA,
exercise every runnable submission, including full-credit runs. Work on one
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

Use the full task and trial context from the start. Read the grade, Judge
reasoning, trace and [Oddish findings](../../ODDISH.md#trial-evidence) alongside
the rubric, tests, labeled cases, generators and available source for both apps.

Launch the unchanged trial build in a fresh, isolated environment with its
declared inputs. If launch fails or only a trace survives, record the blocker.
You can still investigate the grade, but the interactive review is incomplete.

Use the running reference app to learn the important workflows. Test edge
cases and disputed findings in both apps with the same inputs and equivalent
starting states. If both reject an input, that alone gives no reason to
penalize the clone. Follow explicit requirements in the brief and flag any
comparison you couldn't make.

- **Earlier findings.** Try the reported steps, then vary one assumption.
  Does the claim hold on another valid input? Could a different cause
  explain the result? Look for related failures the report missed.
- **Missing coverage.** Trace required operations to assertions. Try a step
  the tests skip, such as reopening an export or using it in another workflow.
- **Brittle checks.** Try a valid alternative the grader might reject. Vary
  an input near a boundary or use a different route to the same result.
- **Unearned credit.** Look for shortcuts that satisfy the check while the
  required effect is missing. If the test checks only that an export exists,
  export two different meshes to the same path. Does the file still contain
  the first mesh?

Record the input, expected effect and what each app did. Run the actual
check on the new case where possible. If you only tested the app, leave
the verifier's response unverified.

## Review trial evidence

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
path. Explain how the evidence confirms, narrows, extends or contradicts
the finding. Local `check_code` maps to Oddish `taxonomy_check_id`. Oddish
assigns the hosted verdict.

For repeated comparisons, [validate saved runs](../../../cua/README.md#validate-saved-runs)
against trusted labels. For blind calibration, keep labels and revealing
variant names out of the Explorer and Judge inputs. Reserve F1 for a fixed
calibration set. Before upload, follow the
[judge calibration and trace requirements](../../requirement.md#llm-judges).
