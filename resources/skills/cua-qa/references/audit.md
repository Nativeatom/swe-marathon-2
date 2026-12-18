# Audit a CUA rubric

Use the [shared audit rules](../../../../cua/cua_verifier/prompts/audit.md) in
the current coding session. For a single question, trace the relevant input,
assertion and dependencies. Check what could disprove the finding. For a full
review, cover every criterion.

## Check the inputs

Read the whole brief and [workflow inventory](discover.md) before the tests.
Follow the runner to the rubric, context and any generators. Check which
sessions actually run and how retries, skips and missing evidence affect credit.

For central CUA tasks, [lint the rubric](../../../../cua/README.md#linting-and-pre-trial-rubric-audit).
Omit `--context-file` if unused. Pass `--params` for fixed parameters, or
leave runtime placeholders unresolved. Mark checks blocked by unreadable
inputs. For task-local graders, use the native rubric and scoring code.

## Review the decisions

Record alignment and scenario checks per criterion, then coverage and scoring
across all sessions. Give each a reason. Trace one partial implementation
through the weights and prerequisites. Use the shared rules for exceptions.

Add actual test locations and remaining gaps to the workflow inventory.
An STL parser can establish file validity. A separate GUI export might still
write nothing. Check whether the parser reads that export. Carry consequential
uncertainties into [Challenge](challenge.md).

For a model-backed audit, pass the complete sessions directory. The optional
`--coverage-file` sends inventory notes or test source only to the final
pass. Keep solutions and private labels out. Save the report with
`--out "$review/audit.json"` in a fresh review folder.

## Report findings

Give the checklist code, criterion ID, task-relative location, supporting
quotes, impact and smallest fix. Use the [classification in code](../../../../cua/cua_verifier/audit.py)
for severity. Name blocked checks. Merge findings once with [local QA](../../local-qa/SKILL.md).

If Oddish already has a finding, cite its ID, task version, trial and artifact
path. Add only new evidence. Local `check_code` corresponds to hosted
`taxonomy_check_id`. High and low correspond to must-fix and should-fix.
Oddish owns the IDs and final verdict. This review uploads nothing.
