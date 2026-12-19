# Before a trial

## Start from the task

Read the brief and solver-visible contracts before the rubric. For a task
that requires matching an existing app, try important operations in the
reference. When author access permits, follow menus and handlers in the
reference source to find paths you missed.
If you cannot run it, identify what you inferred and what needs a live check.
Only require behavior the brief or its linked contracts establish.

For a draft, propose an input, action and observable effect for each important
operation. Use code to check parseable outputs and computer use to test
required interactions or appearance. A design review can stop here.

## Trace credit in both directions

For the central verifier, [lint the full rubric](../../../../cua/README.md#lint-a-rubric)
with its shared context. For a task-specific grader, use its own checks.
Read the runner, input generators and deterministic tests alongside the sessions.
Check that shared instructions, tool permissions and time limits let the
Explorer perform each step, including on a retry with fewer criteria.

- **Requirements (T1).** For each criterion, find the public rule behind it.
  Could a valid alternative lose credit? Identify what separates adjacent
  levels, including how the Judge handles missing evidence.
- **Coverage (T2).** For each required workflow, follow the generated input
  through the action to an assertion about its effect. An API call can
  verify the data while leaving the required form untested. Check whether
  another assertion already covers the same effect before reporting a gap.
- **Grading decisions (T3).** Find a plausible bug that gets the easy part
  right. Which observation would distinguish it from a working build?
  Check the actual inputs, resets and evidence the Judge receives. Compare
  capture timing with the time the brief allows for a redraw. A success
  message cannot prove that an edit survived a required reload.

Trace the affected credit through prerequisites, retries, skips and weights.
In local QA, pass scoring issues to Audit B for its T7 review.

## Challenge the most consequential assumption

Use a real submission or change one behavior in a private copy. Establish
the expected result independently of the grade. Check whether the defect
actually affects the chosen input. A broken size control is invisible when
the requested size already equals the default.

Keep private labels and revealing variant names out of graded inputs.
When feasible, run the working and changed builds from fresh state with
the same input and seed. Verify the changed behavior directly, then run
the real check. A crash before the target action cannot show that the
check detects the intended bug. Repeat if ordinary variation could explain
the difference. If both builds look identical, change the input before
blaming the Judge.

For quick offline QA, one focused probe is enough. Report which important
paths remain untested. Keep a small reproduction with any confirmed fix.
