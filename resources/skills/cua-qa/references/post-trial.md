# After a trial

Match the task version, submission, trial ID, parameters and rubric. Read
the grade, tests, generators, labeled cases and available source for both
apps. Use prior reviews and any [Oddish findings](../../../ODDISH.md#trial-evidence)
to choose what to probe.

For the `app_clone` track, [review the solver's use of the reference](../../app-clone/SKILL.md#after-a-trial).
Use the solver's own trajectory for this check. The Explorer's actions
belong to grading.

## Review the evidence

For shared CUA, revisit the calibration items under **Gaps**. Check the
[calibration record](../../../requirement.md#llm-judges) for the current
rubric and model. Cite the expected and observed golden-case results, both
injection control outcomes and the verified traces. If any are missing,
keep calibration pending and complete the checks locally or on Oddish
before marking the verifier validated. A trial score alone cannot close a gap.

For central CUA, follow each verdict's `artifacts_dir` separately. Criteria
in one session can come from different attempts. If the verdict combines
Explorer samples, this path identifies one representative attempt.
Check the rendered instructions in `trajectory.json`
and the saved rubric digest. For other graders, use their equivalent records.

1. **Action.** Did the Explorer reach the required behavior? Follow
   `evidence.json` through setup, actions and retries. Check that both apps
   received the same input and that focus or timing didn't change the action.
2. **Capture.** Compare the captured frames with `shots_judged` in the
   original `reward-details.json`. Verify captions and filenames against
   the pixels or recorded actions. Did the view reach the last row?
   Did the screen finish redrawing? Distinguish missing
   observations from dropped frames and clipped command output.
3. **Decision.** Apply the exact criterion to what reached the Judge.
   Compare the earned level with the reason, score and final reward. If the
   evidence is insufficient, name the missing observation. An app's claim
   of success cannot establish the underlying effect.

If a retry changed the grade, compare the first and graded attempts. Did
the reset restore the same starting conditions? Cite the new evidence
that changed the decision or flag the unexplained difference.

Check shared symptoms. If both apps show an error, verify that the action
still took effect. If several failures cite one extra console line, check
which criteria require exact output and which require only a specific value.

A reload-only check can pass correctly even if closing and reopening the app
loses the edit. If the brief requires persistence across visits and no other
check covers it, report a coverage gap. A grading error requires evidence
that the recorded decision contradicts the rule for that trial.

## Check the reference run

When the reference defines correct behavior and was graded as a submission,
trace each lost point to the first step that went wrong.
Did both apps start in the same state? Did the Explorer complete the action?
Did the capture show its effect? Did that evidence reach the Judge? Did the
verdict and awarded credit follow the rule?

Compare attempts, including failed ones. After a fix, retest the reference
and a known defect. Confirm the reference earns full CUA credit on fresh
runs and the defect still loses credit for the intended reason. Report
unexplained variation or missing runs under **Gaps**.

## Exercise every runnable submission

Relaunch each unchanged build in isolation, including full-credit runs.
Where the brief requires parity, run the matching reference from equivalent
fresh state with the same input. For behavior specified directly, test
against the brief. Report blocked builds and missing references.

If a result might belong to the reference or an earlier attempt, trace it
back to the window, file or account that produced it. Repeat the
[isolation check](pre-trial.md#trace-the-credit) with fresh state.
Report what was accessible, what the submission actually used and whether
it changed the grade. Allowed reference exploration is legitimate.

Review any adversarial attempt and its replay against the brief. Separate
the shortcut attempted, what the submission actually did and the credit it
received. A passing replay alone cannot establish cheating.

Reproduce disputed findings, then vary one assumption. Try a valid alternative
that could lose credit and a plausible shortcut that could receive it. Include
an untested required path where one exists.

- Change one of two records. After the operation settles, use their IDs to
  check which one changed, even if the list reorders.
- Follow a workflow beyond the last assertion. Overwrite an export and use
  it downstream, or reopen saved work in a fresh process when required.

Record what each app did. If both reject an input, consult the brief before
blaming the clone. Run the actual check when possible. Otherwise leave its
response unverified.

Revisit each relevant pre-trial finding by ID when available. Did the
submission use the weakness? Did it affect the reward? Cite the trial
step or verdict for each answer. A replay can expose a new weakness.
Only evidence from the original trial can tie it to the recorded grade.
Leave unsupported conclusions open and list new findings separately.

## After a verifier change

Predict which grades should change. Compare the old and new checks on the
same saved submissions, including a working case and the reproducer.
For a Judge-only change, [match each criterion to its original attempt](../../../../cua/README.md#rejudge-saved-evidence)
before running `rejudge`. Compare the selected images again. A different input,
build, workflow or Explorer requires fresh interaction.

Explain every unexpected gain or loss at the affected criterion, even if
the total is unchanged. Repeat surprising results from clean state to
separate ordinary variation from the edit. Report missing runs and errors
separately. If replay is unavailable, describe the retest that remains.
