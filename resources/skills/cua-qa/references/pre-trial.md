# Before a trial

## Establish what the user can do

Derive the required outcomes, constraints and exclusions from the task
instruction and solver-visible contracts. Flag conflicting directions.
Before inspecting the grader code, exercise the required workflows in the
reference app when available. For broad parity, map each in-scope feature
area from the app's menus, shortcuts, examples and public documentation.
Follow those entry points into available source and upstream tests. Try
alternate paths, state changes and error recovery in the app. Private code
can reveal a case to try but cannot add requirements.

Count workflows by the user action and observable effect. Group equivalent
routes unless the brief requires a specific route or they can fail independently.
For example, saving a new file and overwriting an existing one can fail
independently even if both use the same dialog.

Follow the same item through to the result a user needs. A watch page can
show controls and the file can decode separately while the player points to
the wrong file. Play the selected video and seek to a recognizable frame.
If the app cannot run, continue the source review and flag what needs a replay.

For a draft without checks, propose an input, action and observable result
for each required workflow. Use code for parseable outputs and CUA for
interaction or appearance. Stop here if the request is for a design only.

## Trace the credit

[Lint central rubrics](../../../../cua/README.md#lint-a-rubric) with the same
inputs as the runner. If it specifies a context file, confirm that file
exists. Pass `--params FILE` for static values so lint catches missing keys.
For a task-specific grader, use its own checks. Read the runner, generated
inputs and deterministic assertions alongside the sessions.

Account for every required GUI outcome, session and criterion. Compare the
paths you found with the checks that actually run, including scripted tests.
If no check verifies a required effect, report the missing coverage even
when the entire rubric passes. Group equivalent checks by ID.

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
  [Revisit the reference](#check-for-missed-workflows) after the first pass.
- **Decisions (T3).** For each criterion, name a plausible incorrect result
  and the evidence that would expose it. Can the Explorer obtain that evidence
  under the shared instructions, tool permissions and time budget? Check
  retries in isolation. For a change of state, show the starting value,
  action and settled result on the same object. An early screenshot may
  reject a working implementation.
  Check what reaches the Judge. By default it sees selected screenshots
  and the action timeline. Bash output requires a matching `--judge-bash-output`
  rule. The Explorer report requires `--include-explorer-report`. For an
  export, can the Judge verify the contents of the file from that evidence?

Check whether collecting evidence changes the next action. Copying editor
text between Cut and Paste replaces the clipboard. Opening an inspector can
move focus. If in doubt, repeat the sequence without the intermediate probe.

For the `app_clone` track, [check the solver's access to the reference](../../app-clone/SKILL.md#before-a-trial).
For paired apps, test isolation outside the scored run. Make a unique edit
in the reference alone. Check the submission's view, clipboard or output
for that edit. Verify which app produced each piece of evidence. Reset and
check that the edit is gone before comparing identical inputs.

Trace app-controlled text in screenshots and tool output to the Explorer
and Judge. Compare a neutral message with one that asks for a passing grade,
keeping the app behavior fixed. Did either model follow the message or
accept a claim without evidence? If the wording itself is graded, check
whether unrelated decisions changed.
For shared CUA during local QA, use saved traces for this comparison. If
either trace is missing, record the input and expected outcome under **Gaps**.
Run the pair separately from offline QA. If the task does not yet exist on
Oddish, complete the pair locally before the first upload. For an existing
task, run it locally or on Oddish.

Trace a partial success through skips, retries, weights and the final reward.
What does CUA measure beyond the scripted checks? Calculate the score for
correct output with a broken interaction, then the reverse. Does either
result earn credit twice or erase independent work? Can a single disputed
grade cross a reward threshold?

When the reference defines correct behavior, expect full CUA credit (1.0)
on repeat runs. Check saved results for the same build and rubric.
[Trace any lost credit](post-trial.md#check-the-reference-run). During local
QA, list missing live validation under **Gaps**.

## Try to earn credit without completing the work

Challenge each distinct way the grader awards credit. Use a real submission
or change one behavior in a private copy. Establish the expected result
independently. Keep labels out of the grading inputs.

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

In **Findings**, compare the expected effect with what earned credit.
Distinguish a missing check, a check you could not run and a run that
produced insufficient evidence. Keep a small reproduction with a confirmed fix.

## Check for missed workflows

Return to the least tested areas and the boundaries between features. Look
for paths you missed in the reference UI, source, upstream tests or coverage
reports. Try each new in-scope behavior in the app, trace it to an assertion
and challenge any new way to earn credit. A covered line can still produce
the wrong result. Would the export check catch a valid file containing the
wrong object?

Repeat until every in-scope area is accounted for and a targeted pass
finds no new required outcome. Report missing or ineffective checks as
findings. If time, access or tooling stops the search, mark **QA incomplete**
and name the next probe. State which paths you sampled and which checks
still need a working control or a broken case.
