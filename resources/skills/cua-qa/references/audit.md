# Audit a CUA rubric against `instruction.md`

Check that what `instruction.md` asks the candidate to build matches what the CUA
verifier grades in `sessions/*.toml` and any shared `context.md`. This runs in
your current agent session using the same rules as `cua-verify audit`.

This covers the CUA portion of [local QA](../../local-qa/SKILL.md). Leave container
isolation, grader attacks and reward arithmetic to that review. Preserve the
brief and the author's decisions. Flag unresolved requirements for the author.

For a task-local grader, use its own rubric, runner and scoring code. Skip the
TOML commands and apply the same review questions to its native criteria.

For a focused review, read the full brief for scope, then trace the relevant
input, assertion and dependencies. Include the checks that could disprove
your finding. Give one reproducible example and state what remains untested.
Reserve the complete check records below for a full audit.

## Full audit

### 1. Establish scope and lint the rubric

Reuse the [workflow inventory](discover.md) for this snapshot or sketch the
relevant rows before reading the tests. In a quick offline review, use the
available files and mark any missing runtime evidence unverified.

Run the static rubric check before reading the sessions:

```bash
uv run --frozen --project cua cua-verify lint \
  --rubric <path/to/sessions-or-rubric.toml> \
  --context-file <path/to/context.md>
```

Omit `--context-file` if the task does not use one. Pass
`--params <path/to/params.json>` if the task uses a static parameter file; omit
`--params` when parameters are generated at runtime. Report any lint errors.
Mark checks that depend on an unreadable rubric as blocked.

### 2. Read the rules and task files

Read [audit.md](../../../../cua/cua_verifier/prompts/audit.md) for the checks,
tiers, exceptions and reporting rules. Read the full numbered `instruction.md`,
shared `context.md` if present, and each session TOML, including levels and weights.
Check which sessions the runner actually executes and how it handles retries,
skips and missing evidence. Trace generated rubrics back to their source.

### 3. Review each session

Record an `alignment` and a `scenario` check for each criterion. For the latter,
describe a plausible bug and the observation that would distinguish it from
correct behavior. Keep these as proposals until tested.

### 4. Review coverage and scoring

Record one `coverage` and one `scoring` check across all sessions. Leave both
criterion IDs null. For each important workflow from the brief, note the
expected result, where it is checked and what could still go wrong. For broad
reference tasks, name the workflow families sampled and the ones left out.

For example, a command-line test can prove that STL output is valid. If GUI
export is also required, check whether the GUI test verifies the newly written
file. Opening the dialog alone would miss an export that silently did nothing.
Credit existing deterministic assertions. If you only saw CUA, say so.

Take the consequential uncertainties into [Challenge](challenge.md).
Keep proposed counterexamples separate from observed misgrades.

Update the inventory with the test locations and gaps. Resolve any conflict
between the inventory and the brief against the brief. Use source coverage
to investigate gaps, never to award credit.

Trace one partial implementation through the weights and prerequisites.
Check whether a single failure erases unrelated credit or a shallow success
earns credit repeatedly.

### 5. Report checks and findings

Include a reason for each `reviewed`, `finding`, `blocked` or `not_applicable`
decision using the [AuditCheck fields](../../../../cua/cua_verifier/audit.py).
Call out blocked checks. A review with blocked checks is incomplete.

Group findings by `high` then `low`, matching the fields in
[`AuditFinding`](../../../../cua/cua_verifier/audit.py):

- Locate the finding with task-relative `file`, `line_start`, `line_end` and `criterion_id`.
- Classify it by `tier`, `problem_type`, `dimension` and `check_code`.
- Supply verbatim `instruction_quote` and `rubric_quote` as evidence.
- Give a short `title`, concrete `detail` and a `recommendation` that preserves
  the candidate's freedom to choose a solution.

For a model-backed audit, use the command below with a fresh [review
folder](../../../../cua/QA.md#review-artifacts). Omit `--coverage-file` if
you have no inventory or test notes. Only the final call sees that file.
Keep private control labels and solutions out of it.

```bash
uv run --frozen --project cua cua-verify audit \
  --instruction <path/to/instruction.md> \
  --rubric <path/to/sessions-or-rubric.toml> \
  --context-file <path/to/context.md> \
  --coverage-file "$review/workflows.md" --out "$review/audit.json" \
  --model <provider:model>
```
