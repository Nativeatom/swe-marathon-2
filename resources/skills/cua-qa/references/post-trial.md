# After a trial

Match the task version, submitted build, trial ID, parameters and rubric.
If the rubric changed, check the original rendered instructions in
`trajectory.json` and the saved rubric digest before interpreting the grade.
Read the grade, tests, generators, labeled cases, available source for both
apps and [Oddish findings](../../../ODDISH.md#trial-evidence) from the start.
Keep execution status, reward and QA classification separate.

## Review the evidence

1. Did the Explorer reach the required action? Check the timeline in
   `evidence.json` for setup failures, missed steps and retries.
2. What reached the Judge? Compare the captured frames with `shots_judged`
   in the original `reward-details.json`. Inspect the images themselves.
   Did the view reach the last row? Did the screen finish redrawing?
   Distinguish a missed action from a captured frame or output omitted
   from the Judge's input.
3. Apply the exact criterion to what the Judge received. Compare the
   earned level with the recorded reason and score. If the evidence is
   insufficient, say which observation is missing.

A reload-only check can pass correctly even if closing and reopening the app
loses the edit. If the brief requires persistence across visits and no other
test covers it, report a coverage gap. A grading error requires evidence that
the recorded decision contradicts the rule for that trial.

## Exercise every runnable submission

Launch the unchanged build and the matching reference in isolation. Give
both the same declared inputs and equivalent fresh state. Include passes,
failures and disputed trials. If a build or reference is unavailable, report
the blocker and what you could still inspect. Trace review alone leaves
interactive QA incomplete.

Use the running reference to check your assumptions. Try the most relevant
probes for the task, including a required behavior the tests might miss.

- Reproduce earlier findings, then change one assumption. Does the claim
  survive another valid input or a different route to the same result?
- Test a boundary or a valid alternative the grader might reject. If both
  apps reject an input, check the brief before calling that a clone defect.
- Follow an operation beyond the last assertion. For example, export two
  different meshes to the same path and reopen the file. Does the second
  export still contain the first mesh?

Record what each app did. Run the actual check on the new case where possible.
If you only tested the apps, leave the verifier's response unverified. Explain
whether an existing defect decided the original reward or only affects a new
case. Cite the prior finding ID and version when you confirm, narrow or
challenge it. Preserve the original reward. Oddish owns its hosted verdict.

Report how many submissions you exercised out of the total, which were
blocked and which workflows remain open. For a Judge change, a separate
[rejudge](../../../../cua/README.md#rejudge-saved-evidence) can reuse saved
evidence. Compare the selected frames again. Changes to the input, build,
workflow or Explorer require fresh interaction.
