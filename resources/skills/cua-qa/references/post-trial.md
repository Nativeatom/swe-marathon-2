# After a trial

Match the task version, submission, trial ID, parameters and rubric. Read
the grade, tests, generators, labeled cases, available source for both apps
and [Oddish findings](../../../ODDISH.md#trial-evidence) from the start.
Keep execution status, reward and QA classification separate.

## Review the evidence

For central CUA, use the verdict's `artifacts_dir` to identify the graded
attempt. Check the rendered instructions in `trajectory.json`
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

## Exercise every runnable submission

Launch the unchanged build and matching reference in isolation. Start from
equivalent fresh state. Include full-credit runs. Report blocked builds and
missing references. Trace review alone leaves interactive QA incomplete.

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
response unverified. Preserve the original grade.

In **Findings**, revisit each relevant pre-trial finding for this version.
Use its existing ID when available. Did the trial use the weakness? Did
that use decide the reward? Cite the step or verdict for each answer and
mark unsupported conclusions as unknown. List new findings separately.
Connect a replay finding to the original grade only with trial evidence.

## After a verifier change

Predict which grades should change. Compare the old and new checks on the
same saved submissions, including a working case and the reproducer.
For a Judge-only change, [rejudge](../../../../cua/README.md#rejudge-saved-evidence)
can reuse the trace. Compare the selected images again. A different input,
build, workflow or Explorer requires fresh interaction.

Explain every unexpected gain or loss at the affected criterion, even if
the total is unchanged. Repeat surprising results from clean state to
separate ordinary variation from the edit. Report missing runs and errors
separately. If replay is unavailable, describe the retest that remains.
