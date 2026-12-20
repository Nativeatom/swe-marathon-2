---
name: app-clone
description: Write or review an app reconstruction brief, explore the reference app, or improve the clone's CLI, API and GUI tests.
---

# Design an application reconstruction task

Read the current brief. Follow [task design](../declarative-task-design/SKILL.md)
when defining or changing what earns credit.

## Write or review the reconstruction brief

Follow [instruction-writing](../instruction-writing/SKILL.md). State what
to rebuild, the version, interfaces in scope, exclusions and deliverables.
Check that later sections agree with the opening scope. Tell the solver
where to find the reference or specification and how they may use it.
If sources disagree, say which one governs.

State build and runtime constraints explicitly. A menu can reveal a
shortcut, but the solver needs to know if the clone must run without
the original. Leave discoverable features and implementation choices to
the solver. For a brief-only request, stop here.

## Learn how people use the app

For a new suite, start with a representative workflow per major feature.
For an existing suite, read the development log and reproduce the relevant
baseline. Keep probes in the task's ignored `experiment/`.

- Identify the build and run it from clean state. Reopen a project,
  use an export downstream or pipe one command's output into the next.
  Try a failed operation and recover.
- Follow public entry points into available source. Look for alternate
  modes, defaults, fallbacks and persistent state. On large apps, divide
  work by subsystem and test workflows that cross boundaries. Ask reviewers
  for a runnable example and evidence of a check or gap.
- Look for upstream regression tests, compatible public suites, example
  projects, tutorials and bug reports. Check versions and reproduce promising
  examples. Record provenance and check reuse terms before importing fixtures.
  Derive private variations that change the expected result.

If the app cannot run, use versioned captures to test the comparator.
Label simulations and alternate builds. Confirm new cases on the task build
before claiming coverage there. If a specification governs, use it to
resolve discrepancies.

## Check for reference leaks

Check what the solver can access during development, build and grading.
Inspect the package for private sources, history, build caches, tests and
expected outputs bundled with public examples.

If the clone must run independently, rebuild from the submitted files in a
clean environment. Try a fresh input with the reference and its outputs
unavailable to the clone. Check what actually ran and produced the result.
In the [hackability assessment](../../requirement.md#hackability-assessment),
distinguish unexpected access, observed use and any effect on the grade.

## Find what the suite misses

Flag graded behavior the solver cannot infer from the brief or a permitted
source. Private code can suggest cases but cannot add requirements.

Trace each in-scope workflow from input to earned credit. Check what the
packaged grader selects, skips, normalizes and compares. Match selected
cases to recorded results and trace generated files to their source.
Check other test families before claiming a gap. If only the generator
is available, limit findings to its output.

Count scripted GUI tests when assessing interface coverage. Check for
duplicate credit. A script can verify an exported file while CUA checks
whether the user can select and export the right object.

- Can a meaningful difference disappear? Swapping two elements' node lists
  in a mesh preserves counts and sums. Compare connectivity by element ID.
- Can observation change the next action? Reading an editor with Select All
  and Copy between Cut and Paste overwrites the clipboard under test.

Measure line coverage on the reference by subsystem and interface where practical.
Keep the build, source scope and exclusions fixed. Reset counters and check
that the process wrote its profile. Use missed branches and functions to
pick the next case. If instrumentation is unavailable, track which workflows
have an assertion about their effect. Say which subset ran.

For a review only, report the evidence, gaps and proposed tests. Stop
before changing the suite.

## Close a gap and repeat

1. Reduce a real example to the missing behavior. Vary one assumption
   such as the object selected, a boundary value or an existing file. Confirm
   that the fault you want to catch changes the observable result.
2. Add a case in the suite's format or strengthen an existing assertion.
   Compare parseable outputs directly. Drive the GUI for required interactions
   and check the resulting state. Use the `cua-qa` skill when available for
   computer-use checks.
3. Run the actual check from fresh state on the reference, a valid
   alternative and a plausible defect that still reaches the action.
   Investigate flaky results and false failures. Verify that independent
   working features keep their credit.
4. Rerun the affected suite. Compare the faults caught, coverage and cost
   with the baseline. Check each feature's share of the reward after sampling
   and weighting against the [published formula](../../requirement.md#reward-justification).
   Keep cases that expose new faults even on covered lines. Drop duplicates.

Repeat until the remaining cases duplicate existing evidence or a specific
constraint blocks further work within scope.

## Report what changed

Record a before-and-after table in the task README's development log.
For each workflow, show the defect, credit awarded, valid alternatives
that still passed and comparable coverage counts when measured. Distinguish
local probes, shipped tests and full runs. Include the reproducer, remaining
gaps and next experiment.
