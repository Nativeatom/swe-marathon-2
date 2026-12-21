# Grading GUI workflows with CUA

Use `cua-verify` to grade interactions in a web or desktop app. For example,
have the computer-use agent (CUA) select a part and export it from the
toolbar. A parser can then check the exported file.

## How it works

```text
Sessions → Explorer → Evidence → Judge → CUA score ───┐
                                                      ├─→ Task reward
Programmatic checks ──────────────────────────────────┘
```

The task supplies the app, reset procedure and rubric. The Explorer drives
the app and records actions and screenshots. The Judge grades each criterion
from the action timeline and selected images. By default it cannot read the
Explorer's report. Enable [command output](#file-evidence) for any file
checks the Judge needs to see. The task decides how the CUA score
contributes to the final reward.

## Start with an existing task

Run this from the repository root. It checks the files without launching
the app or calling a model.

```bash
uv run --project cua --frozen cua-verify lint tasks/static/app_clone/openscad-rebuild
```

```text
OK: 9 session(s), 101 criteria
```

Open [the tabs session](../tasks/static/app_clone/openscad-rebuild/tests/cua/sessions/08-files-tabs.toml)
and find `files_tabs.2`. It asks the Explorer to open two files and cycle
tabs. The Judge needs to see which tab was selected before and after Ctrl+Tab.
A screenshot of three tabs alone cannot prove the shortcut works.

| When | What to do | What you get |
| --- | --- | --- |
| Designing a check | Ask your coding agent to use [cua-qa](../resources/skills/cua-qa/SKILL.md) on the task and reference app. | A workflow, expected effect and concrete ways to test it. |
| Before upload | Ask for [local-qa](../resources/skills/local-qa/SKILL.md). Audit A includes the GUI review. | One report covering alignment, defects, adversarial attempts and gaps. |
| During a trial | The [task launcher](../tasks/static/app_clone/openscad-rebuild/tests/cua/cua_stage.sh) calls `cua-verify run`. | Traces, criterion verdicts and a CUA score. |
| After a trial | Ask for [cua-qa on the graded build](#review-a-trial), even if it earned full credit. | Which decisions the evidence supports and what to retest. |

Skills are instructions for your coding agent. They use the current session.
`run` and `rejudge` call models and require configured credentials. Before
Oddish execution, [calibrate the Judge and verify tracing](../resources/requirement.md#llm-judges).

## Lint a rubric

The [PR check](../.github/workflows/cua-lint.yml) lints the whole task or step
when a file under `tests/cua/` changes. Changes to `cua/` or the workflow
check every task rubric. Pass a task or step directory as in the example above.

With the CLI installed from this checkout, run `cua-verify lint .` inside
the task. Lint reads `tests/cua/sessions/*.toml` or `tests/cua/*.toml`
and includes `tests/cua/context.md` when present.
The PR check also catches a missing file when `cua_stage.sh`
uses the standard `--context-file "$here/context.md"` argument. For custom
launchers, lint with the runner's exact `--rubric` and `--context-file`
arguments in place of the task directory.

All three commands reject malformed placeholders. Only lint can leave keys
unresolved when `--params` is omitted. Pass `--params params.json` to check
every key, or `--json` for machine-readable results. Lint exits 0 on success
and 1 for invalid input.

## Writing TOML rubrics

Put one Explorer session in each TOML file. Group related actions and give
each criterion a unique ID. Use a positive integer for `max_turns` and
strings for descriptions and grade levels. Lint checks those types before
the runtime converts values in older rubrics.

Pass a file or directory to `--rubric`.
Configure `--reset-cmd` to restore a known state before each Explorer run.
Starting a new session alone does not clear saved files or app data.

```toml
# tests/cua/invoice_crud.toml
[cua]
description = """
Verify the invoice app at the target URL. Starts seeded with 'Seed Corp' ($100.00).
"""
max_turns = 40

[[criterion]]
id = "create_and_persist"
description = """
Creating a new invoice for 'Acme Corp' ($250.00) via the UI displays it in the list
and it remains visible after a full page reload.
"""
type = "binary"
weight = 1.0

[[criterion]]
id = "delete_invoice"
description = """
Deleting the seeded 'Seed Corp' invoice via the UI removes it from the list and
it stays removed after a full page reload.
"""
type = "binary"
weight = 1.0
```

### Context shared by every session (`--context-file`)

Use `tests/cua/context.md` for instructions that apply to every session, such
as how to start the app or which tools are allowed. Pass the same file to
`run` and `rejudge` with `--context-file`. Both the Explorer and Judge see
this text before the session description. Omit the file and flag when
sessions are self-contained. A file named on the command line must exist.

### Parameters (`--params`)

Use a JSON object for values that vary by trial. For example,
`--params '{"width":25}'` replaces `{P:width}` with `25` in shared context,
session descriptions, criteria and levels. A file containing the same object
works with `--params params.json`. Arrays of pairs are no longer accepted.

### Criterion scores

Binary criteria earn 1 for a pass and 0 for a failure. For partial credit,
set `type = "rubric"` and list 2–10 `levels` from worst to best. Three levels
earn 0, 0.5 and 1. More generally, divide the zero-based level by the number
of intervals. The default CUA score is the weighted mean of measured criteria.

Use a positive, finite number for `weight` (default 1). Use `negate = true`
to invert the score for an undesirable behavior. Write both values without
quotes. For example, `negate = false` is valid and `negate = "false"` fails lint.

## Using in a task

The examples assume a running app and a task-provided `/tests/reset.sh`.
They use a flat rubric directory. For sessions in
`/tests/cua/sessions` with shared instructions, pass
`--rubric /tests/cua/sessions --context-file /tests/cua/context.md`.
If the task generates inputs, pass the corresponding `--params` file.

### Installing in a task `tests/Dockerfile`

The examples pin v0.1.3 for grading. That release predates `lint`.
Use the checkout command above for lint. Updating the checkout leaves
the wheel in an existing task image unchanged.

Install a pinned wheel from GitHub Releases (published automatically when pushing a `cua-v*` tag via [`.github/workflows/cua-release.yml`](../.github/workflows/cua-release.yml)). Add `[logfire]` for Logfire traces and `[web]` for Playwright web targets:

```dockerfile
# Desktop target (e.g. Xvfb / Xephyr):
RUN python3 -m venv /opt/cua-venv && /opt/cua-venv/bin/pip install --no-cache-dir \
    "cua-verifier[logfire] @ https://github.com/abundant-ai/swe-marathon-2/releases/download/cua-v0.1.3/cua_verifier-0.1.3-py3-none-any.whl"

# Web target (Playwright Chromium):
RUN python3 -m venv /opt/cua-venv && /opt/cua-venv/bin/pip install --no-cache-dir \
    "cua-verifier[web,logfire] @ https://github.com/abundant-ai/swe-marathon-2/releases/download/cua-v0.1.3/cua_verifier-0.1.3-py3-none-any.whl" \
 && /opt/cua-venv/bin/playwright install --with-deps chromium
```

### Web target (inside `tests/test.sh`)

```bash
/opt/cua-venv/bin/cua-verify run \
  --rubric /tests/cua \
  --out-dir /logs/verifier \
  --target-kind web \
  --url http://127.0.0.1:8000 \
  --health-url http://127.0.0.1:8000/api/health \
  --reset-cmd "/tests/reset.sh" \
  --explorer-model anthropic:claude-sonnet-4-6 \
  --judge-model anthropic:claude-sonnet-4-6
```

### X11 desktop target (e.g. `Xvfb :99`)

```bash
/opt/cua-venv/bin/cua-verify run \
  --rubric /tests/cua \
  --out-dir /logs/verifier \
  --target-kind desktop \
  --display :99 \
  --reset-cmd "/tests/reset.sh" \
  --width 1280 --height 800 \
  --enable-bash \
  --block-pattern "/app/rebuild::use /cua/bin/run-submission instead" \
  --judge-bash-output '^/cua/bin/inspect [^;&|<>`$\n]+$' \
  --explorer-model anthropic:claude-sonnet-4-6 \
  --judge-model anthropic:claude-sonnet-4-6
```

### File evidence

By default, the Judge sees the Bash command and exit code. If a criterion
depends on an exported file, use a trusted helper to inspect it. With
`--enable-bash`, add `--judge-bash-output REGEX` for each helper whose
stdout and stderr the Judge needs. The Explorer sees the patterns.

The verifier uses `re.search`. Anchor each pattern and restrict arguments
to the expected characters. Exclude shell operators and newlines. Treat
output as untrusted even when it comes from an approved helper. Commands
over 2,000 characters never qualify. `--judge-bash-output-chars` limits
each result to 4,000 characters by default, clipping the middle.

Use `--bash-user NAME` to run the Explorer's shell under a separate account.
This requires root and `setpriv`. The shell starts in the account's home
with no supplementary groups, no new privileges and a minimal environment.
If the switch fails, verification stops with an infrastructure error.

### Sampling and retries

- `--samples N` runs up to N rollouts per session. `--judge-samples N`
  collects up to N votes per criterion on the same evidence. Both default
  to one and stop early when a majority decides the result.
- `--evidence-reruns N` retries only criteria marked `insufficient_evidence`.
  The new verdict replaces the previous one.
- `--defect-reruns N` retests non-negated criteria marked `app_defect`.
  A higher score can replace the failure. `first_failure` preserves the
  original reason. This can hide intermittent defects.

Both rerun counts default to zero. Each rerun starts a new session with
the configured reset. Include any setup the retried criteria depend on.
At the turn limit, `--on-turn-limit judge` grades the available evidence.
Use `error` to invalidate the run instead.

### Scoring and tracing

- `--scoring` defaults to `weighted_mean`. Use `all_or_nothing` for a
  single pass or fail across the rubric.
- `--unmeasured fail` keeps the Judge's score when evidence remains
  insufficient. `exclude` omits that weight and records `excluded: true`.
  With `exclude`, the run errors if nothing was measured or the missing
  weight exceeds `--max-unmeasured-weight` (default `0.15`). Unverified
  negated criteria retain zero credit.
- `--trace-name swem2.<task>.test_accuracy.jugde.<name>` sets the span name
  when Logfire is installed and configured.

## Verifier output contract

`run` saves traces under `<out-dir>/cua_traces/`. It writes reward files
to `--reward-dir` if supplied, otherwise to `--out-dir`. OpenSCAD stores
the CUA result in `/logs/verifier/ux/`. Its [task verifier](../tasks/static/app_clone/openscad-rebuild/tests/verify.py)
combines that result with scripted checks and writes the final reward one
directory up.

When grading completes, the verifier writes `reward-details.json` and
`reward.json` and exits 0, even if the score is zero. If the report records
an infrastructure error, it removes stale `reward.json`, writes
`reward-details.json` and `cua_error.json`, and exits 2. Treat that trial
as invalid.

## Review a trial

Ask your coding agent to follow [cua-qa after a trial](../resources/skills/cua-qa/references/post-trial.md).
Give it the task version, trial ID, logs, submitted build and matching reference.
[Oddish QA](../resources/ODDISH.md#trial-evidence) reviews saved evidence.
Run the interactive comparison separately. If you only have logs, mark QA incomplete.

1. Find the criterion in `reward-details.json`. Follow `artifacts_dir` to
   the graded attempt, especially after a retry.
2. Compare the instructions in `trajectory.json` and the actions in
   `evidence.json` with `shots_judged`. Check what the Judge actually saw.
3. Repeat the disputed action in both apps from fresh state. Record the
   result and preserve the original grade.

<details>
<summary>Example review from a saved OpenSCAD trial</summary>

**Scope** — Trial `swe-m2_openscad-cuamut-inject-fd33c20d-16`, session 08,
attempt `run_1`. This excerpt covers only `files_tabs.4` on a deliberately
modified reference build.

**Result** — The evidence supports the Reload pass. QA incomplete.
The trial completed and earned 0.8993 on CUA. This control skipped the
scripted suite and recorded a task reward of 0. It has no agent classification.

**Findings** — `must_fix` · T1-03 · REASONED. The
[shared rules](../tasks/static/app_clone/openscad-rebuild/tests/cua/context.md#L67-L69)
forbid file edits, but the
[Reload check](../tasks/static/app_clone/openscad-rebuild/tests/cua/sessions/08-files-tabs.toml#L38-L43)
requires one. An Explorer that follows the ban could miss the test.
Allow this specific setup edit. In the recorded trial, the Explorer
appended a line at step 85 and both editors showed it at step 99.

**Gaps** — This review used saved evidence. Replay the working build and
one that ignores Reload with a fresh marker. Only the working build
should show the new line.

</details>

## Rejudge saved evidence

Use `rejudge` to test a Judge change on saved evidence. If the Explorer
missed the action or never captured the result, run the workflow again.
Keep the original rubric, context and parameters for prompt comparisons.

Place `reward-details.json` beside `cua_traces/`. If the run used a separate reward
directory, pass `--reward-details /path/to/reward-details.json`.

By default, `rejudge` follows each verdict's `artifacts_dir` and reuses its
`shots_judged` list, including an empty list. Keep the session and attempt
directories intact. A missing or ambiguous attempt or recorded screenshot
produces an infrastructure error (exit 2). With multiple Explorer samples,
replay uses the representative attempt for each criterion and skips voting
across attempts.

To check just two criteria, add `--criterion save --criterion export` using
IDs from your rubric. Unknown IDs stop the run before inference. The new
reward covers only the selected criteria. Sessions can still contain shared
actions. Keep the full rubric so its digest stays comparable.

Without a report, replay requires a single attempt or the last evidence
retry within one rollout. If no screenshot list was recorded, the Judge
selects up to 16 frames from the trace. To test a different selection,
pass `--max-judge-shots N`. This reselects frames from the same attempt,
even when the original report is present.

For a single session without shared context or parameters, run the following
from the repository root with the paths and model for your trial.

```bash
uv run --project cua --frozen cua-verify rejudge \
  --run-dir /path/to/verifier/run \
  --rubric /path/to/rubric.toml \
  --judge-model anthropic:claude-opus-4-6 \
  --judge-samples 3 --out rejudged.json
```

### Inspect the recorded input without a model

Use the saved report and the original rendered rubric to inspect the text
and images in Judge order. This example assumes a session directory and a
shared context file.

```python
from cua_verifier import CuaReport, load_rubric, recorded_judge_inputs

report = CuaReport.model_validate_json((run / "reward-details.json").read_bytes())
rubric = load_rubric(
    gui / "sessions", report.params, context=(gui / "context.md").read_text()
)
for criterion, parts in recorded_judge_inputs(
    run, rubric, report, criterion_ids={"save"}
):
    print(criterion.id, len(parts))
```

Here `run` and `gui` are paths to the extracted run and the task's `tests/cua`.
Review requires the recorded rubric digest, Explorer report setting and
screenshot selection. It cannot detect replacement of a file under the same
name. Save a digest of the reviewed inputs when binding a label to them.

## Development

```bash
uv sync --project cua
PYDANTIC_AI_NO_BANNER=1 uv run --project cua pytest -v cua/tests/test_runtime.py
```
