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

### Multi-level rubric criteria & modifiers

- `type = "binary"` (default): `passed` → `1.0`, else `0.0`.
- `type = "rubric"` with 2–10 ordered `levels = ["worst...", "...", "best..."]` → normalized `level / (len(levels) - 1)`.
- `negate = true`: inverts normalized score (`1 - score`) for undesirable behaviors.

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

## Lint a rubric

The [PR check](../.github/workflows/cua-lint.yml) lints the whole task or step
when a file under `tests/cua/` changes. Changes to `cua/` or the workflow
check every task rubric. To reproduce a check locally from the repository root,
pass the task or step directory.

```bash
uv run --project cua --frozen cua-verify lint tasks/static/app_clone/gmsh-rebuild
```

With `cua-verify` installed, run `cua-verify lint .` inside the task. Lint reads
`tests/cua/sessions/*.toml` or `tests/cua/*.toml` and includes `tests/cua/context.md`
when present. The PR check also catches a missing file when `cua_stage.sh`
uses the standard `--context-file "$here/context.md"` argument. For custom
launchers, lint with the runner's exact `--rubric` and `--context-file`
arguments in place of the task directory.

All three commands reject malformed placeholders. Only lint can leave keys
unresolved when `--params` is omitted. Pass `--params params.json` to check
every key, or `--json` for machine-readable results. Lint exits 0 on success
and 1 for invalid input.

Lint never opens the app or assesses coverage. Use the [CUA QA skill](../resources/skills/cua-qa/SKILL.md)
to review a workflow or investigate a trial. For a whole task, start with
[local QA](../resources/skills/local-qa/SKILL.md). Neither review requires a separate model key.

## Rejudge saved evidence

Rejudging calls the configured Judge model again and can incur charges. It
doesn't run the Explorer. Use the original rubric, parameters and context.
Extract any trace archive first. Check `shots_judged` because missing frames
can change the selection.

```bash
uv run --project cua cua-verify rejudge \
  --run-dir /path/to/verifier/run \
  --rubric /path/to/rubric.toml \
  --judge-model anthropic:claude-opus-4-6 \
  --judge-samples 3 --out rejudged.json
```

## Development

```bash
uv sync --project cua
PYDANTIC_AI_NO_BANNER=1 uv run --project cua pytest -v cua/tests/test_runtime.py
```
