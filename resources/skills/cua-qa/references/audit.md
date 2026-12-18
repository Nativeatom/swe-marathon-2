# Review the task and its CUA checks

## Start from the brief

Read the brief and the public contracts it names. For a rebuild, follow the
important workflows in the reference using the documented inputs and starting
state. Check what changes on screen, on disk or after reopening. If you can't
run the app, identify what you inferred and give the smallest probe to verify it.

Use available reference source to find paths you missed. Follow a menu,
route or event handler through to its effect. Coverage traces can point to
untouched code on the same build. Confirm that a candidate can observe the
behavior before treating it as required. Ask the author about unclear scope.

For a draft, suggest a concrete input and observable result for each important
behavior. Prefer a deterministic assertion for machine-readable output and
use CUA for the interaction or visual result. A draft review can stop here.

## Check what runs

Follow the runner through setup, generators, sessions and scoring. Check
whether a valid implementation could fail before reaching the first criterion.
Trace a partial implementation through retries, skips, missing evidence and
weights. Identify any independent work that loses credit.

For central CUA tasks, [lint the rubric](../../../../cua/README.md#linting-and-pre-trial-rubric-audit).
For task-local graders, use the native rubric and scoring code.

Apply the [shared audit rules](../../../../cua/cua_verifier/prompts/audit.md)
to each criterion and the suite as a whole. Follow the evidence to the exact
assertion. For example, does the mesh parser read the file the GUI just wrote,
or a separate CLI export? Check what would disprove a finding before you
[challenge it](challenge.md).

For a model-backed audit, pass the complete sessions directory. The optional
`--coverage-file` supplies existing tests or reference notes to the final
pass only. Keep solutions and private labels out. The command reads only
the files you supply. Check the runner and reference separately.

## Report findings

Include supporting quotes and the [checklist code and severity](../../../../cua/cua_verifier/audit.py).
Read the findings even if `audit` exits 0. Missing coverage is a low-tier
finding and can still leave an important behavior untested. Name blocked
checks and merge findings once with [local QA](../../local-qa/SKILL.md).

If Oddish already has a finding, cite its ID, task version, trial and artifact
path. Add only new evidence. Local `check_code` corresponds to hosted
`taxonomy_check_id`. High and low correspond to must-fix and should-fix.
Oddish owns the IDs and final verdict. This review uploads nothing.
