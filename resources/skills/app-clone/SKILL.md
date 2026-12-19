---
name: app-clone
description: Write or review an application reconstruction brief, explore the reference, or build and improve tests for CLI, API and GUI workflows.
---

# Design an application reconstruction task

Read the current brief if one exists and follow
[task design](../declarative-task-design/SKILL.md). Keep private source and
cases on the author side.

## Write or review the reconstruction brief

Follow [instruction-writing](../instruction-writing/SKILL.md). State what
to rebuild, the version, interfaces in scope, exclusions and deliverables.
Check that later sections agree with the opening scope. Tell the solver
where to find the reference or specification and how they may use it.
If sources disagree, say which one governs.

Before omitting a detail, check how the solver could discover it. A menu
can reveal a shortcut. It cannot tell the solver whether the clone has to
run without the original. State build and runtime constraints explicitly.
Let the solver explore the features and choose an implementation. Omit
hints added solely because a previous attempt failed. For a brief-only
request, stop here.

## Learn how people use the app

For a new suite, start with a representative workflow per major feature and
adapt upstream tests that exercise public behavior. For an existing suite,
read the development log and reproduce the relevant baseline. Resume at the
gap the author asked about. Keep probes in the task's ignored `experiment/`.

- Identify the build and run it from clean state. Finish work that spans
  features. Reopen a project, use an export downstream or pipe one command's
  output into the next. Try a failed operation and recover.
- Where available, follow public entry points into the reference source.
  Look for alternate modes, defaults, fallbacks and state that survives the
  operation. On large apps, split exploration by subsystem among available
  reviewers. Ask each for a runnable example, its observable effect and
  evidence of a check or gap. Exercise the workflows that cross those boundaries.
- Look for upstream regression tests, compatible public suites, example
  projects, tutorials and bug reports. Check versions and reproduce promising
  examples. Record provenance and check reuse terms before importing fixtures.
  Derive private variations that change the expected result.

If the app cannot run, use any versioned captures to exercise the comparator.
Label simulations and alternate builds. Confirm new cases on the task build
before claiming coverage there. Where a specification governs, derive
expectations from it and flag unresolved discrepancies.

## Check for reference leaks

Read the rules for development, build and grading separately. Inspect the
packaged environment as the solver. Look for private sources, history, build
caches, tests or expected outputs bundled with public examples. Running an
approved reference during development is legitimate.

If the clone must run independently, rebuild from the submitted files in a
clean environment. Try a fresh input with the reference and its outputs
unavailable to the clone. Check what actually ran and produced the result.
In the [hackability assessment](../../requirement.md#hackability-assessment),
distinguish unexpected access, observed use and any effect on the grade.

## Find what the suite misses

Flag graded behavior the solver cannot infer from the brief or a permitted
source. Private code can suggest cases but cannot add requirements.

Trace important workflows from input to earned credit. Check what the packaged
grader selects, skips, normalizes and compares. Reconcile selected cases
with recorded results so a missing test cannot silently raise the score.
Trace generated files to their source. Check other test families before
claiming a gap. If only the generator is available, report the gap there
and leave the contents of private bundles unverified.

Assign credit to user outcomes first. Count scripted GUI checks when you
work out how much of the score depends on the interface. Give CUA credit
for what it adds. For example, a script can verify an exported file while
CUA checks whether the user can select the right object and export it.

- Can a meaningful difference disappear? Swapping two elements' node lists
  in a mesh preserves counts and sums. Compare connectivity by element ID.
- Can observation change the next action? Reading an editor with Select All
  and Copy between Cut and Paste overwrites the clipboard under test.

Measure the suite on the **reference** where practical. Break down line coverage
by subsystem and interface. Use missed branches and functions to select the
next experiment. Keep build, source scope and exclusions fixed. Start with
clean counters and check that the process wrote its profile. If instrumentation
is unavailable, track which scenarios have an assertion about their effect.
State which subset ran and keep missing measurements separate from zero.

## Close a gap and repeat

1. Pick a consequential omission. Reduce a real example. Vary one assumption
   such as the object selected, a boundary value or an existing file. Confirm
   that the fault you want to catch changes the observable result.
2. Add a case in the suite's format or strengthen an existing assertion.
   Compare parseable outputs directly. Drive the GUI for required interactions
   and check the resulting state. Use the `cua-qa` skill when available for
   computer-use checks.
3. Repeat the reference from fresh state. Test a plausible defect that still
   reaches the action and a valid alternative. Run the actual check on both.
   Investigate flaky results and false failures. Verify that independent
   working features keep their credit.
4. Rerun the affected suite. Compare the faults caught, coverage and cost
   with the baseline. Check each feature's share of the reward after sampling
   and weighting against the [published formula](../../requirement.md#reward-justification).
   Keep cases that expose new faults even on covered lines. Drop duplicates.

Continue while important gaps can be closed within scope. Stop when further
cases repeat existing evidence or a specific constraint prevents progress.

## Report what changed

For suite work, give the author a short before-and-after table. Use one row
per workflow. Name the defect, what earned credit under each check and which
valid alternatives still passed. Include comparable coverage counts when
measured. Label local probes, shipped tests and full verifier runs separately.

Record the comparison, reproducer, remaining gaps and next useful experiment
in the task README's development log. Use [local QA](../local-qa/SKILL.md)
for independent review before upload.
