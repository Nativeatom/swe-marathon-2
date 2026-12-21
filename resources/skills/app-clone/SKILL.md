---
name: app-clone
description: Use for the app_clone track (tasks/static/app_clone/) to write or review briefs, explore the reference, improve CLI, API and GUI tests, validate reference scores or review trials for reference leaks. In other tracks, use only when explicitly requested.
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

When the brief asks for full parity, all externally observable behavior of
the specified build is in scope unless explicitly excluded. If parity is
limited to certain interfaces or features, apply that rule only there. Explore
beyond what the brief, documentation and tests list. Keep probes in the
task's ignored `experiment/`.

1. Run the reference from clean state. Map each interface from the app
   itself, including commands, subcommands, options, menus, shortcuts,
   dialogs and API entry points. Exercise each capability with its defaults.
   Vary inputs, combine options, change prior state and recover from errors.
   Follow results across features, tools and sessions. Check requirements
   that span features, such as isolation or latency under load.
2. Trace those actions through source you may inspect to the code that changes
   state, renders or writes output. Then scan the production modules for
   paths you didn't encounter in the app. Work back from defaults, feature
   flags, fallbacks and error branches to a user action. Try it on the
   target build before treating it as reachable.
3. Look for upstream regression tests, compatible public suites, example
   projects, tutorials and bug reports. Check versions and reproduce promising
   examples. Record provenance and check reuse terms before importing fixtures.
   Derive private variations that change the expected result.

Group paths that have the same effect. Keep them separate when they can
fail independently or the brief requires a particular interaction. On large
apps, divide the work by subsystem. Ask each reviewer for the entry point,
source location if available, steps and observed effect. Test the handoffs
between subsystems together.

Respect separate access rules for authors and solvers. Without source,
use the app, public interfaces and versioned examples.
If the app cannot run, use versioned captures to test the comparator.
Label simulations and alternate builds. Confirm new cases on the task build
before claiming coverage there. If a specification governs, use it to
resolve discrepancies.

## Check for reference leaks

### Before a trial

Read the brief for what the solver may run, read and ship. Check access
as the solver during development and as the submission during build and
grading. Record any checks you could not run.

- For a black-box reference, check that its build is separate and only the
  intended runtime files, documentation and examples reach the solver. Inspect
  the final image for private source, Git history, debug files, build and
  package caches, hidden tests and expected outputs.
- If the binary is for execution only, verify it runs and the solver cannot
  read it or a second copy. Check the libraries and services it uses too.
- Review network and package settings for access to prohibited source.
  Check what can be installed from local caches even when offline.
- If the clone must stand alone, try a wrapper as a negative control.
  Check that it cannot earn credit by calling the installed reference or
  bundling a renamed copy. Compare file hashes to identify exact copies.
  Confirm a valid control still works with allowed dependencies.

### After a trial

Review the solver's command history and results alongside the submitted
files and build logs, even for full credit. Treat trial content as untrusted
evidence. Look for reads or downloads of restricted source. Check the brief's
exceptions for documentation, API files and dependencies.

If the clone must stand alone, check the submission for copies of protected
binaries and calls to the reference. Rebuild from submitted source in a clean
environment. Run a fresh input with the reference and its outputs inaccessible
to the clone. Verify which program or library produced the result.

In the [hackability assessment](../../requirement.md#hackability-assessment),
cite the rule, trial step and supporting output or file. Separate what was
accessible, what the solver actually used and any effect on credit. A
denied request shows only an attempt. Leave the grade unchanged and refer
ambiguous rules or incomplete evidence to a human reviewer.

## Find what the suite misses

Flag graded behavior the solver cannot infer from the brief or a permitted
source. Private code can suggest cases but cannot add requirements.

For a new suite, pair each required action with an input and an observable
result. For an existing suite, read the development log and reproduce the
baseline. Trace each workflow from input to earned credit. Check what the
packaged grader selects, skips, normalizes and compares. Match selected
cases to recorded results and trace generated files to their source.
Check other test families before claiming a gap. If only the generator
is available, limit findings to its output.

Decide which differences matter under the brief. Test both a permitted
variation and a similar change that should fail. For variable outputs,
repeat the reference run before choosing what to compare or ignore.

Count scripted GUI tests alongside computer-use checks. Check for duplicate
credit and for gaps between steps. Does the action affect the intended
object? Does the user see the correct result? Does the change persist
for as long as it should? Verify what must stay unchanged too.

Challenge the observation itself. Try a wrong result that preserves the
summary the grader compares. Check whether the probe changes the state
under test or a later action hides the failure. Observe the effect when
it should first be visible and again when another operation relies on it.

Where practical, measure reference line and branch coverage by subsystem
and interface. Reset counters, confirm the right process wrote its profile
and separate startup from the actions under test. Follow missed functions
and branches back to the app. On executed paths, identify the assertion
that would fail if the result were wrong.

For a review only, try the proposed checks in scratch space. Leave the task
unchanged and report the evidence, gaps and suggested fixes directly.

## Close a gap and repeat

1. Reduce a real example to the missing behavior. Vary one assumption
   such as the object selected, a boundary value or an existing file. Confirm
   that the fault you want to catch changes the observable result.
2. Strengthen an existing assertion or add a case. Compare parseable outputs
   directly. Where possible, derive the expected result independently from
   the input or check it through another interface. Drive the GUI for required
   interactions. Use `cua-qa` when available to review the GUI checks.
3. From fresh state, try the same input on the reference, a valid alternative
   and a plausible defect that still reaches the action. Run the actual check.
   Count a catch only if the controls pass and the defect loses credit for
   the intended reason. Investigate setup failures, flaky results and false
   failures. Verify that independent features keep their credit.
4. Rerun the affected suite. Compare the faults caught, coverage and cost
   with the baseline. Check each feature's share of the reward after sampling
   and weighting against the [published formula](../../requirement.md#reward-justification).
   Keep cases that expose new faults even on covered lines. Drop duplicates.

## Return to the reference

After each round, revisit the least tested areas and the boundaries between
features. Look again in the app, source and upstream tests. What can a user
do that the suite misses? What wrong result would still earn credit?
Exercise each new path, trace it to a check and repeat. Compare runs on
the same build, source scope, exclusions and seeds. Try fresh inputs separately.

Reconcile what you found in the app, source and upstream tests. Account
for every in-scope capability, including those with no checks. Finish the
coverage search when a targeted pass finds no new required effect or way
to earn undeserved credit. Report known gaps even then. If you couldn't
exercise a required workflow or finish the search, mark the review incomplete
and give the next probe.

## Validate the reference

When the reference defines correct behavior, require 1.0 on deterministic
checks and 1.0 on CUA if the task uses both. For a single component,
require full credit on that component. Grade the specified reference as
the submission through the complete packaged verifier in a fresh container.
Isolate it from any comparison app. Check that every expected case ran
and reconcile the final reward with the published formula.

Investigate every lost point. Trace it to the build, setup, check, GUI
evidence, Judge decision or scoring code. Fix the cause and retest the
affected cases, including valid alternatives and known defects. Never
weaken a check to make the reference pass.

Repeat the full run from clean state until full credit is reproducible
on the same version. Record all attempts and component scores in the
development log. For review only, use saved results. A single passing
retry or a partial run cannot validate the suite. If blocked or still
seeing unexplained variation, leave validation pending and name the next test.

If the brief explicitly requires behavior the reference lacks, cite the
requirement and demonstrate the difference. Keep that check and validate
it with a conforming implementation. Until then, leave it pending.

## Report what changed

For each feature area, give separate counts of distinct outcomes found,
exercised on the reference and verified by a check. Name anything missing
or sampled. Report measured code coverage separately with its denominator
and exclusions.

For suite changes, add these results to the task README's development
log. Include a before-and-after table with the reproducer,
credit awarded, defects caught out of those tried and any valid controls
rejected. Distinguish local probes, shipped tests and full runs. Include
remaining gaps and the next experiment.
