---
name: cua-audit
description: Use when writing, editing, or reviewing CUA TOML rubrics (`tests/cua/sessions/*.toml` and `context.md`) against a task's `instruction.md` before uploading a task version. Runs `cua-verify lint` first, then audits every session and whole-rubric UI coverage against the shared audit rules without requiring a separate provider API key.
---

# Auditing CUA rubrics against `instruction.md`

Use this skill to catch mismatches between what `instruction.md` asks a candidate to build and what the CUA verifier grades in `sessions/*.toml` (and any shared `context.md`). It runs inside your current coding-agent session using the same rules as `cua-verify audit`.

For full task QA (container boundaries, grader attacks, score arithmetic), also run [local-qa](../local-qa/SKILL.md).

## Steps

### 1. Lint the rubric files first

Run the static rubric check before reading the sessions:

```bash
uv run --project cua cua-verify lint \
  --rubric <path/to/sessions-or-rubric.toml> \
  --context-file <path/to/context.md>
```

Omit `--context-file` if the task does not use one. Pass `--params <path/to/params.json>` if the task uses a static parameter file; omit `--params` when parameters are generated at runtime. Fix any TOML syntax, schema, duplicate-ID, or malformed `{P:...}` placeholder errors before continuing.

### 2. Read the shared rules and source files

Read [cua/cua_verifier/prompts/audit.md](../../../cua/cua_verifier/prompts/audit.md). It is the single source of truth for the check codes (`T1-01`, `T1-04`, `T1-05`, `T1-09`, `T1-10`, `T1-11`, `T2-02`), tier definitions (`high` vs `low`), and anti-false-positive rules.

Then read the task's `instruction.md` and any shared `context.md` with line numbers.

### 3. Pass 1: check every session TOML against `instruction.md`

Read each `.toml` file in `sessions/` (or the single rubric file) with line numbers and inspect every `[[criterion]]` against `instruction.md` and `context.md`:

- Quote the exact relevant line from `instruction.md` (or `"(not mentioned in instruction.md)"`) and the exact line from the rubric before deciding whether a defect exists.
- Flag only genuine `T1-01`, `T1-04`, `T1-05`, `T1-09`, `T1-10`, or `T1-11` defects. Skip style nits and do not flag concrete test inputs of a disclosed requirement.
- Do not report missing UI coverage in Pass 1; check coverage across all sessions in Pass 2.

### 4. Pass 2: check reverse UI coverage across all sessions

Scan `instruction.md` against the full list of criteria across every session. Report `T2-02` (`problem_type = "incompleteness"`, `tier = "low"`) only for clear, user-facing UI or interactive requirements explicitly requested in `instruction.md` that no session covers.

### 5. Report findings

Group findings by `high` then `low` using the Oddish pre-trial `ActionItem` fields: `file` (task-relative path), `line_start`, `line_end`, `tier`, `problem_type`, `dimension`, `check_code`, `criterion_id`, verbatim `instruction_quote` and `rubric_quote`, `title`, `detail`, and `recommendation`. Keep recommendations concrete without adding solver hints to `instruction.md`.

When a provider API key is available and you want a scripted or CI run, use `cua-verify audit` directly:

```bash
uv run --project cua cua-verify audit \
  --instruction <path/to/instruction.md> \
  --rubric <path/to/sessions-or-rubric.toml> \
  --context-file <path/to/context.md> \
  --model <provider:model>
```
