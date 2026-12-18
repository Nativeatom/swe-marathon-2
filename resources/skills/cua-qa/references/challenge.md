# Challenge one grading decision

Start with the public requirement and the credit at stake. Read the whole brief
for exceptions. Trace the input generator, relevant deterministic checks,
session, selected evidence and score. Pick one plausible mistake the author's
controls would miss. Use whichever question fits.

| Risk | Probe |
| --- | --- |
| Missing workflow | Remove one required effect. Which assertion changes? |
| Superficial success | Keep the success message but discard the edit. Check after reopening. |
| Subtle defect | Change one meaningful value past a tolerance or outside a preview. Compare what the grader receives. |
| Unfair rejection | Preserve the result through another route the brief permits. Which rule rejects it? |
| Blocked workflow | Break a prerequisite. Identify downstream checks that never ran and unrelated credit lost. |

## Try the smallest experiment

1. Predict the correct result independently of the verifier. Pair a working
   case with one change on the same input and seed. Use a private scratch
   copy. Keep the benchmark and saved runs intact.
2. Confirm the behavior on both sides, even for existing mutants. Open
   the app for visual claims or parse the output for data
   claims. For randomized inputs, try a seed where the effect should be
   clear and another where it could disappear. Repeat an unchanged run
   if normal variation could explain the difference.
3. Exercise the actual check or evidence helper. If a prerequisite blocked
   the target, report where it stopped. Otherwise verify both inputs were
   read successfully. Compare the exact evidence
   available after truncation, selection and retries. Inspect other checks
   that could catch the same defect.
4. Name what you exercised. A synthetic report tests how the scorer reads
   a verdict. A helper test shows what one check detects. A reference run
   shows what the app does. Only a reviewed grading run establishes a
   false pass or false failure. Drop a finding if another check protects
   the same credit. For partial credit, state which boundary changes.

## Leave a regression case

Give the author the input or seed, one change, expected result, observed
evidence and smallest rerun. Reuse an existing fixture or control where
possible. Keep reproducible probes in the private review folder. With an
authorized fix, rerun both sides. If the fix restricts how a result looks
or how the user reaches it, try a second valid approach too.
State what remains unverified. Hand confirmed expectations
to [validation](../../../../cua/QA.md#use-a-tasks-controls).
