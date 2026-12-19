# `cua-verifier`

Centralized Computer Use Agent (CUA) verifier runtime for SWE-Marathon v2.

## How it works

1. **Explorer** drives a running web (`Playwright`) or X11 desktop (`xdotool` + `import`/`scrot`) app, captures screenshots + named milestone shots, and records an append-only timeline (`evidence.json` + ATIF `trajectory.json`).
2. **Judge** grades each atomic rubric criterion independently from the temporally interleaved timeline and final-state-anchored screenshots (claim-free by default: Explorer text is omitted).
3. **Executor** handles resets, transient API retries, optional majority voting (`--samples`, `--judge-samples`), and writes verifier reward outputs (`/logs/verifier/reward.json` + `/logs/verifier/reward-details.json`, or `cua_error.json` on infra failure).

## Writing TOML rubrics

Each `.toml` file represents **one isolated Explorer session** (reset before each file). Pass either a single `.toml` file or a directory of `.toml` files to `--rubric`.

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

A rubric directory often needs the same preamble in each session: how to start the app, what is
on screen, rules that hold for all criteria. Put it in one text file and pass
`--context-file shared.md` (to `run` and to `rejudge`): it is placed before each session's
`[cua] description`, so both the Explorer and the judge read it, and `{P:name}` placeholders are
filled in it as well.

### Multi-level rubric criteria & modifiers

- `type = "binary"` (default): `passed` → `1.0`, else `0.0`.
- `type = "rubric"` with 2–10 ordered `levels = ["worst...", "...", "best..."]` → normalized `level / (len(levels) - 1)`.
- `negate = true`: inverts normalized score (`1 - score`) for undesirable behaviors.
- `{P:param_name}` placeholders: substituted at load time from `--params params.json`.

## Using in a task

### Installing in a task `tests/Dockerfile`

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
  --width 1280 --height 800 \
  --enable-bash \
  --block-pattern "/app/rebuild::use /cua/bin/run-submission instead" \
  --judge-bash-output '^/cua/bin/inspect [^;&|<>`$\n]+$' \
  --explorer-model anthropic:claude-sonnet-4-6 \
  --judge-model anthropic:claude-sonnet-4-6
```

### File evidence for the judge (`--judge-bash-output`)

The judge grades from screenshots and a harness timeline; a `bash` step normally reaches it as the
command and its exit code only. When a criterion depends on what an action wrote to disk (an
exported file, a saved project), mark the commands whose printed output is evidence:

- `--judge-bash-output REGEX` (repeatable, needs `--enable-bash`): a command that matches
  (`re.search`) is recorded in the timeline with its whole command line and its captured
  stdout/stderr, and the judge reads both. The Explorer is told which patterns qualify. A command
  over 2000 characters is never shown this way, since the judge could not read it in full.
- `--judge-bash-output-chars N`: per-command cap on that output (default `4000`, clipped in the
  middle so the head and tail survive).

The output is harness-captured, so it is first-hand evidence like a screenshot, not an Explorer
claim; it is still JSON-escaped and the judge treats it as untrusted data. Keep the pattern narrow:
anchor it (`^...$`) and exclude shell operators and newlines, as in the example above, so the
output can only come from the tool you name and not from an `echo` appended to it.

### Useful flags

- `--samples N` — rollout samples per session with early-stop majority voting (default `1`).
- `--judge-samples N` — judge votes per criterion on the same evidence with early-stop majority voting (default `1`).
- `--evidence-reruns N` — extra Explorer sessions for criteria the Judge marked `insufficient_evidence` (the Explorer never showed the state, so nothing is known about the app). Each rerun covers only those criteria, after a reset, and its verdicts replace the earlier ones; a shown `app_defect` is never rerun (default `0`).
- `--defect-reruns N` — extra Explorer sessions for criteria the Judge marked `app_defect`. Each re-test covers only those criteria, after a reset. A criterion keeps its failure unless a re-test shows it working; the re-test's verdict then replaces it and `first_failure` in `reward-details.json` keeps the overturned reason. A re-test that shows the defect again, or shows nothing, changes nothing. Use it when one Explorer slip (a click that did not land, a tooltip that did not appear) must not fail a criterion on a correct build; a defect that reproduces still fails. The cost is leniency toward a defect that only appears sometimes. Criteria with `negate = true` are never re-tested (default `0`).
- `--unmeasured fail|exclude` — what a criterion still `insufficient_evidence` after the reruns does to the reward: `fail` scores it as judged (default); `exclude` leaves it out of the weighted mean (`excluded: true` in `reward-details.json`). With `exclude`, more than `--max-unmeasured-weight` of the rubric weight unmeasured (default `0.15`), or nothing measured at all, is an infra error: no reward, exit `2`. Criteria with `negate = true` are never excluded: unverified, they keep their score of `0`.
- `--bash-user NAME` — run the Explorer's bash tool as this account instead of the verifier's own (needs root and `setpriv`). Commands get the account's uid and gid, no supplementary groups, no-new-privs, its home as working directory, and an environment built from scratch (`PATH`, `HOME`, `USER`, `LOGNAME`, plus `DISPLAY`, `LANG`, `LC_ALL`, `TZ` when set). Use it when the app under test can show text to the Explorer and the verifier's files must stay out of reach. If the account cannot be used, the run stops with an infra error; it never falls back to the verifier's user.
- `--scoring weighted_mean|all_or_nothing` — how criterion verdicts combine into `reward.json` (default `weighted_mean`).
- `--on-turn-limit judge|error` — grade partial evidence on Explorer turn-budget exhaustion (default) or treat it as an infra error.
- `--trace-name swem2.<task>.test_accuracy.jugde.<name>` — optional Logfire span name (no-op unless `logfire` is installed and configured).

## Verifier output contract

- **Clean verdict**: writes `reward-details.json` and `reward.json` (`{"reward": float}`) and exits `0`.
- **Infra error** (API/rate-limit/browser crash, or turn limit with `--on-turn-limit error`): deletes any stale `reward.json`, writes `reward-details.json` + `cua_error.json`, and exits `2` so the evaluation harness marks the trial invalid rather than scoring `0.0`.

## Offline re-judging

Re-grade saved trajectories from any task run with a different judge model or vote count without re-running the Explorer:

```bash
uv run --project cua cua-verify rejudge \
  --run-dir /path/to/verifier/run \
  --rubric /path/to/rubric.toml \
  --judge-model anthropic:claude-opus-4-6 \
  --judge-samples 3
```

By default, rejudge selects again from the available files. That can change
the evidence when an archive omits some of the original frames.

## Linting and pre-trial rubric audit

For a task review, start with the [CUA QA skill](../resources/skills/cua-qa/SKILL.md).

Statically check rubric TOML syntax, schema, and `{P:...}` placeholders with `cua-verify lint`:

```bash
uv run --project cua cua-verify lint \
  --rubric tasks/.../tests/cua/sessions \
  --context-file tasks/.../tests/cua/context.md
```

`cua-verify audit` reviews the verifier design before a trial. It runs lint,
then reviews each session and makes a final pass over the supplied files.
Use the full sessions directory to assess task coverage. A single-file audit
can only describe that file. Invalid replies get up to three retries.
It launches no app and assigns no reward.

- For each criterion, the reviewer checks whether a valid implementation could
  fail and whether the workflow exposes a plausible bug. For example, one
  screenshot after pressing Stop cannot show that playback advanced.
- The final review uses the full session files, including levels and weights,
  to check workflow coverage, partial credit and dependencies. Optionally pass
  `--coverage-file <path>` to include existing tests or reference notes in
  this call. Without it, coverage claims concern CUA alone.

```bash
uv run --project cua cua-verify audit \
  --instruction tasks/.../instruction.md \
  --rubric tasks/.../tests/cua/sessions \
  --context-file tasks/.../tests/cua/context.md \
  --model <provider:model>
```

Both `audit` and `validate` print JSON. Use `--out` with a new path to save a copy.
Neither command overwrites a file or writes to `reward-details.json`.

The audit report includes local `findings` with [Oddish checklist codes](../resources/skills/cua-qa/SKILL.md#report-findings) and a
`checks` list. Each check records the aspect, criterion ID (null for the final
review), reason and status. A `reviewed` check found no defect. A `finding`
links to a defect. A `blocked` check names missing information. Coverage can
be `not_applicable` if there are no interactive requirements.

A completed audit exits with `0` if there are no high findings and `1` otherwise.
Blocked checks produce a report with `passed=false` and exit `2`. Invalid inputs,
provider errors or invalid replies after retries also exit `2`. For a review in
a local coding-agent session without a separate provider key, use the
[pre-trial audit](../resources/skills/cua-qa/SKILL.md#pre-trial-audit).

When changing the reviewer, run the [opt-in cases](tests/test_audit_live.py)
with a configured provider. They compare a sound rubric with three variants
that omit a form, impose an arbitrary color or accept a stale value.

```bash
CUA_AUDIT_MODEL='<provider:model>' uv run --project cua --frozen pytest -q cua/tests/test_audit_live.py
```

## Inspect a trial

For post-trial QA, use the grade, tests, source and trace to decide what to
[try in each submission](../resources/skills/cua-qa/SKILL.md#interactive-post-trial-qa).
For a question about a saved grade,
[review the trace](../resources/skills/cua-qa/SKILL.md#review-trial-evidence)
alongside `reward-details.json`. To try trace review locally, run the
[example](examples/qa/demo.py) from the repository root. It uses real Chromium
on loopback and scripted models.

```bash
uv run --project cua playwright install chromium
example=cua/examples/qa
runs="$(mktemp -d)/runs"
uv run --project cua python "$example/demo.py" "$runs"
echo "$runs"
```

Open `cua_traces/settings/run_1/shots/` under both `working/` and `forgetful/`.
Both indicators turn green in `save-clicked.png`. Only the working one stays
green in `save-reloaded.png`. Check which screenshots reached the Judge in
each report's `shots_judged`. The first screenshot alone would miss the bug.

## Validate saved runs

Use `validate` when you want to repeat a comparison against [known
expectations](examples/qa/controls.json). Start each build from fresh state.
Keep labels, revealing variant names and mutation scripts out of the app
and files or commands accessible to either model. The comparison runs
after grading and cannot enforce that separation. Place each report and
its traces under `$runs/<case-id>/` on the reviewer's machine.

```bash
uv run --project cua cua-verify validate \
  --manifest "$review/controls.json" --runs-dir "$runs" \
  --rubric "$sessions" --context-file "$context" --out "$review/check.json"
```

- Set `version` to 1 and name the `task`. An optional integer `seed` must match
  every selected report. Repeat `--case ID` to check a subset.
- Give each case a unique `id`, a `kind` (reference, mutant, stub, injection or
  agent_submission) and `expected` verdicts. Label only verified criteria.
  A reference expects passes. A mutant needs a fail or partial. Use
  `{"*":"pass","save":"fail"}` only if every other criterion should pass.
- Supply the original rubric and shared context, if any. The command checks
  the digest after resolving saved parameters. For archived runs without
  rubric files, pin each case's 12-character `rubric_sha256` and use explicit
  criterion IDs. This only checks the pin.

Read each case's `error` before interpreting `counts`. A comparison is a
`match`, `mismatch` or `unavailable`. Inspect `actual` for a missing verdict,
exclusion or insufficient evidence. A match alone cannot establish that a
defect caused the failure.

| Exit | Meaning |
| --- | --- |
| 0 | All selected labels matched and any required review is complete. |
| 1 | A grade differed or a reviewer found an unrelated cause. |
| 2 | Invalid input, incomplete evidence or missing required review. This takes precedence over 1. |

<details>
<summary>Optional sign-off using the example above</summary>

Use the saved example runs to try a repeatable check.

```bash
check_controls() {
  uv run --project cua cua-verify validate --manifest "$example/controls.json" \
    --rubric "$example/settings.toml" --runs-dir "$runs" "$@"
}
check_controls --out "$runs/check.json"
```

Both labels match, so this exits 0. Add `--require-review` for sign-off.
It exits 2 while an expected non-pass or mismatch still has `needs_review` set.
If the screenshots confirm the behavior, save this as `$runs/review.json` using the
forgetful case's `review_key` from `check.json`.

```json
{
  "forgetful": {
    "review_key": "paste the key here",
    "criteria": {
      "save": {"outcome": "confirmed", "evidence": "Green after Save, red on reload. The working build stays green."}
    }
  }
}
```

Run `check_controls --require-review --review "$runs/review.json"` for exit 0.
Reviews bind to the labels and saved report. A stale key blocks validation.
Use `inactive`, `unreached` or `unclear` for inconclusive cases and `unrelated`
for a failure caused by another defect. Only a confirmed mismatch gets a
`mistake` of `false_pass`, `false_failure` or `grade_disagreement` (partial vs fail).
Reviews never change grades or make missing evidence count as a match.

</details>

## Development

```bash
uv sync --project cua
PYDANTIC_AI_NO_BANNER=1 uv run --project cua pytest -v cua/tests/
```
