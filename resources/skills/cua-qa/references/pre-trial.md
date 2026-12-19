# Before a trial

## Establish what the user can do

Read the brief and solver-visible contracts first. Identify the required
outcomes, constraints and exclusions. Flag conflicting directions.
For reference parity, start by completing a workflow in the reference app
before reading the grader.
Follow the same item through to the result a user needs. Could every check
pass while that workflow fails? For example, a watch page can show controls
and the file can decode separately while the player points to the wrong file.
Use menus, examples and available source to find paths you missed. Say what
you inferred if the app cannot run. Private code cannot add requirements.

For a draft, propose an input, action and observable result for each required
workflow. Check parseable outputs with code. Use CUA where interaction or
appearance matters. A design review can stop here.

## Trace the credit

[Lint central rubrics](../../../../cua/README.md#lint-a-rubric) with their
shared context. For a task-specific grader, use its own checks. Read the
runner, generated inputs and deterministic assertions alongside the sessions.

For a full review, account for every required outcome, session and criterion.
Include required workflows that have no rubric entry. For broad reference
parity, compare the feature areas you found with the suite and name any
areas you could not explore. Group equivalent checks by ID. Mark the review
partial if any part of the requested scope remains unreviewed.

- **Alignment (T1).** Trace each graded behavior to the brief or a source
  it authorizes. For reference parity, what could the solver do in the
  supplied app to discover the expected result? Flag requirements visible
  only in private material. Try a valid alternative the check might reject.
  Would the user see the same effect by a different route? For each grade
  boundary, identify an observation that distinguishes the adjacent levels.
- **Coverage (T2).** Trace each required interaction to an assertion about
  its effect. Check required combinations of objects and actions, persistence
  and errors. An API test can verify saved data while leaving the required
  form untested. For visual requirements, inspect the rendered element where
  the user sees it. Check for other assertions before reporting a gap.
- **Decisions (T3).** For each criterion, name a plausible incorrect result
  and the evidence that would expose it. Can the Explorer obtain that evidence
  under the shared instructions, tool permissions and time budget? Check
  retries in isolation. For a change of state, show the starting value,
  action and settled result on the same object. An early screenshot may
  reject a working implementation.

Check whether collecting evidence changes the next action. Copying editor
text between Cut and Paste replaces the clipboard. Opening an inspector can
move focus. If in doubt, repeat the sequence without the intermediate probe.

For paired apps, test isolation outside the scored run. Make a unique edit
in the reference alone. Check the submission's view, clipboard or output
for that edit. Verify which app produced each piece of evidence. Reset and
check that the edit is gone before comparing identical inputs. Flag
unexpected sharing for Audit C.

Trace a partial success through skips, retries, weights and the final reward.
What does CUA measure beyond the scripted checks? Calculate the score for
correct output with a broken interaction, then the reverse. Does either
result earn credit twice or erase independent work? Can a single disputed
grade cross a reward threshold? Flag scoring issues for Audit B's T7 review.

## Try to earn credit without completing the work

Use a real submission or change one behavior in a private copy. Establish
the expected result independently. Keep labels out of the grading inputs.

1. Start with the most credit at risk. Pick a working case and a plausible
   defect that still reaches the action. Try a convincing success message
   with no state change. Check whether a later assertion catches it.
   Check existing mutations for unrelated changes. A crash before Save tells
   you nothing about whether the check detects a lost edit.
2. Verify that the input exposes the defect. If inputs vary, try a contrasting
   seed or boundary, especially where the requested value might already be
   the default. A mutation that leaves the expected result unchanged tells
   you nothing about the grader.
3. When feasible, run both builds from fresh state on the same input and
   seed. Observe the effect directly, then run the actual check. Check that
   a fresh attempt cannot pass on an earlier attempt's file or cached state.

For full QA, challenge each distinct way the grader awards credit. For a
quick offline review, report which probes you ran and what remains untested.
In **Findings**, compare the expected effect with what earned credit.
Distinguish a missing check, a check you could not run and a run that
produced insufficient evidence. Keep a small reproduction with a confirmed fix.
