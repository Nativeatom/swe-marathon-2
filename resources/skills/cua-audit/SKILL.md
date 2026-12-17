---
name: cua-audit
description: Use when writing, editing, or reviewing CUA TOML rubrics (`tests/cua/sessions/*.toml` and `context.md`) against a task's `instruction.md` before uploading a task version. Lints the rubric files first, then checks every criterion and missing UI coverage using the shared audit rules.
---

# Audit a CUA rubric against `instruction.md`

Check that what `instruction.md` asks the candidate to build matches what the CUA
verifier grades in `sessions/*.toml` and any shared `context.md`. This runs in
your current agent session using the same rules as `cua-verify audit`.

For full task review (container isolation, grader attacks, score arithmetic), run
[local-qa](../local-qa/SKILL.md) as well. Do not rewrite `instruction.md` or
change owner decisions during the review; report findings first and confirm edits
with the author.

## Steps

### 1. Lint the rubric files

Run the static rubric check before reading the sessions:

```bash
uv run --project cua cua-verify lint \
  --rubric <path/to/sessions-or-rubric.toml> \
  --context-file <path/to/context.md>
```

Omit `--context-file` if the task does not use one. Pass
`--params <path/to/params.json>` if the task uses a static parameter file; omit
`--params` when parameters are generated at runtime. Fix any TOML syntax, schema,
duplicate-ID, or malformed `{P:...}` placeholder errors before continuing.

### 2. Read the rules and task files

Read [audit.md](../../../cua/cua_verifier/prompts/audit.md). It owns the check
codes (`T1-01`, `T1-04`, `T1-05`, `T1-09`, `T1-10`, `T1-11`, `T2-02`), tier
definitions (`high` and `low`), and what not to flag; do not invent a second set
here.

Then read the task's `instruction.md` and any shared `context.md` with line
numbers.

### 3. Check each criterion against `instruction.md`

Read each `.toml` file in `sessions/` (or the single rubric file) with line
numbers and check every `[[criterion]]` against `instruction.md` and `context.md`:

- Quote the exact relevant line from `instruction.md` (or
  `"(not mentioned in instruction.md)"`) and the exact line from the rubric
  before deciding whether a defect exists.
- Report only real `T1-01`, `T1-04`, `T1-05`, `T1-09`, `T1-10`, or `T1-11`
  defects. Skip style nits, and do not flag concrete test inputs for a
  requirement the instruction asks for.
- Leave uncovered requirements for the next step so you check them across all
  sessions together.

### 4. Check `instruction.md` for uncovered UI requirements

Compare `instruction.md` against the full list of criteria across all sessions.
Report `T2-02` (`problem_type = "incompleteness"`, `tier = "low"`) only for
clear UI or interactive requirements explicitly asked for in `instruction.md`
that no session checks.

### 5. Report findings

Group findings by `high` then `low`, matching the fields in
[`AuditFinding`](../../../cua/cua_verifier/audit.py):

- Location: task-relative `file`, `line_start`, `line_end`, and `criterion_id`
- Classification: `tier`, `problem_type`, `dimension`, and `check_code`
- Evidence: verbatim `instruction_quote` and `rubric_quote`
- Fix: one-sentence `title`, concrete `detail`, and `recommendation` (without
  adding hints on how a candidate should solve the task)

To run the same check from the command line or CI with a model API key:

```bash
uv run --project cua cua-verify audit \
  --instruction <path/to/instruction.md> \
  --rubric <path/to/sessions-or-rubric.toml> \
  --context-file <path/to/context.md> \
  --model <provider:model>
```
