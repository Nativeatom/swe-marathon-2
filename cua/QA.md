# Review a CUA verifier

Use [cua-qa](../resources/skills/cua-qa/SKILL.md) from the first draft through
trial review. Start with a task path and a question, for example “Which GUI
exports could silently write the wrong file?” The skill works in the current
coding session. The commands below handle reproducible checks.

## Review artifacts

For a single question, give the finding and its evidence inline. For repeatable
checks, set `review` to a private folder under `<task>/experiment/cua-qa/<snapshot>/`.
Identify the task, step, revision and local changes. Reuse matching evidence.

| Step | What the author reads | Evidence to retain |
| --- | --- | --- |
| [Discover](../resources/skills/cua-qa/references/discover.md) | Use existing notes or `workflows.md` for public behavior, probes and scope questions. | Reference version and source locations. Optional `coverage.json` from existing gcovr traces. |
| [Audit](../resources/skills/cua-qa/references/audit.md) | Add test locations and gaps to the same rows. Give the author the most consequential gap first. | The CLI writes checks and findings to `audit.json` with `--out`. A manual review can stay in the inventory. |
| [Challenge](../resources/skills/cua-qa/references/challenge.md) | Which plausible mistake escapes a check, or which valid solution loses credit? | A minimal reproducer or the existing check that ruled it out. |
| [Validate](#use-a-tasks-controls) | Which defects escaped, which valid builds failed, and why? | Private `controls.json`, original run references, `review.json` and the final `validation.json`. |

Freeze the inventory used for an audit. Start a new snapshot when its inputs
change. Link the evidence from the [task review](#task-review) and give the
author the next check to run. Keep the durable decision in the task README.
Avoid copying trial archives or creating a second set of results for local QA.

### Oddish review

Use the hosted finding when one exists. Cite its ID, task version, trial and
artifact path. Add only the new evidence or a reproduction. For local reviews,
use the same checklist code, task-relative file, lines, impact and suggested fix.

The local audit's `findings[].check_code` corresponds to `taxonomy_check_id`
on hosted pre-trial items (`analysis.items` in trial status). The code prefix
identifies the family. Local high and low correspond to must-fix and should-fix
severity. Leave server IDs, validation and the final verdict to Oddish.
Keep control comparisons with their runs. A control discrepancy alone cannot
classify a real submission. There is no extra handoff file or automatic upload.

## Task review

Give one recommendation for the CUA portion of the reviewed revision. A draft
audit can identify problems before any app run. A readiness decision also needs
execution evidence.

| Recommendation | When to use it |
| --- | --- |
| Needs revision | A required workflow lacks a meaningful check, a rule penalizes valid work, or a demonstrated grading error materially changes credit. Give the reproduction or cite the conflicting rules. |
| Unverified | Essential evidence is missing, stale, blocked or ambiguous. Name the smallest check that would resolve it. |
| Ready for the reviewed scope | The audit accounts for the important workflows, working and broken controls support the risky checks, and no material issue remains open. State the limits of the sample. |

Lead with known defects even if other checks remain unverified. Keep the
summary short. Neither a clean lint result nor a successful subset of controls
establishes readiness on its own. Link the audit and runs, then report the
following when measured.

- **Coverage.** Name the workflow families reviewed, which outcomes have
  deterministic or CUA assertions, and which remain unchecked. Separate a
  check found in source from one seen working in a trial.
- **Controls.** Give reference matches out of labeled checks and confirmed
  detections out of active defect targets. Count a defect once even if several
  criteria fail. Keep blocked active targets in the denominator. List inactive
  cases, unknown activation and missing evidence separately.
- **Mistakes.** Identify broken behaviors that passed and valid behaviors
  that failed. Keep partial-credit disagreements and retry reversals separate.
  A failure for an unrelated reason does not demonstrate detection.

Use the task's existing author notes for durable findings. Before an Oddish
run, also check the [local judge calibration and trace requirements](../resources/requirement.md#llm-judges).
This recommendation does not change the hosted verdict.

## Try it locally

Run from the repository root. The [example](examples/qa/demo.py) serves a
settings page on loopback. Scripted models drive a real Chromium browser and
read the indicator color from screenshots. This tests the plumbing without
provider credentials.

```bash
uv run --project cua playwright install chromium
example=cua/examples/qa
runs="$(mktemp -d)/runs"
uv run --project cua python "$example/demo.py" "$runs"
uv run --project cua cua-verify validate \
  --manifest "$example/controls.json" --rubric "$example/settings.toml" \
  --runs-dir "$runs" --out "$runs/check.json"
```

Expect exit **2**. The working build matched. The forgetful build failed as
expected, but the reviewer still needs to verify the cause. Open both builds'
`cua_traces/settings/run_1/shots/` directories. Both indicators should be green
in `save-clicked.png`. Only the working one should stay green in
`save-reloaded.png`.

If that is what the screenshots show, create `$runs/review.json` with the
`review_key` from the forgetful case in `check.json`.

```json
{
  "forgetful": {
    "review_key": "paste the key for this run here",
    "criteria": {
      "save": {
        "outcome": "confirmed",
        "evidence": "Green in save-clicked.png, red in save-reloaded.png. The working build stays green."
      }
    }
  }
}
```

Check the saved runs again. Expect two matches and exit **0**.

```bash
uv run --project cua cua-verify validate \
  --manifest "$example/controls.json" --rubric "$example/settings.toml" \
  --runs-dir "$runs" --review "$runs/review.json"
```

## Use a task's controls

Start from [controls.json](examples/qa/controls.json). Keep it in author-only
storage outside the app, candidate files and model inputs.

```bash
uv run --frozen --project cua cua-verify validate --manifest "$review/controls.json" \
  --rubric "$sessions" --context-file "$context" --runs-dir "$runs" \
  --out "$review/initial.json"
```

Omit `--context-file` if the task has no shared context.

- Set `version` to 1 and `task` to the task name. Set an integer `seed` for
  paired generated inputs. Validation checks it against each report's `params.seed`.
- Give each build a unique `id` and a `kind` of `reference`, `mutant`, `stub`,
  `injection` or `agent_submission`. Use `description` to identify the behavior.
- Set `expected` to the criteria you independently labeled. A reference expects
  passes. A mutant needs at least one `fail` or `partial`. Partial credit requires
  at least three levels. Use `{"*":"pass","save":"fail"}` only when every
  other criterion should pass. Omitted criteria have no effect without `*`.
- Pass the grading run's `--rubric` file or directory and its `--context-file`
  if present. Validation resolves placeholders with the saved parameters and
  checks the rubric digest. For an archived run without the original files,
  pin the case's 12-character `rubric_sha256` from the known version and supply
  explicit labels. This checks the pin only. Keep historical results separate.

Run controls through the task's normal harness with fresh app state per build.
Keep the labels private. Place each completed run under
`RUNS/CASE_ID/reward-details.json` and keep the traces beside the report.
Repeat `--case ID` to check a subset. A successful subset says nothing about
the cases you skipped.

Record the evidence as in the example above and repeat validation, replacing
`--out "$review/initial.json"` with `--review "$review/review.json" --out "$review/validation.json"`.
Collect fresh
traces after changing the app, input, scenario or Explorer.

## Interpret the report

The command prints JSON. `--out` also saves a new file. Check each case's
`error` before reading `counts`, which counts labeled comparisons only.

| Exit | Meaning |
| --- | --- |
| 0 | Every selected comparison matched and all expected non-passes were confirmed. |
| 1 | At least one grade differed or a failure had an unrelated cause. |
| 2 | Incomplete review, unusable evidence, execution error or invalid input. This takes precedence over 1. |

### Which mistakes count?

An unreviewed difference is a `mismatch`. Check the expected label against
the actual input, build and evidence before confirming it. If the label is
wrong, correct it and review the new comparison. With the defect as positive,
`counts` distinguishes these independently confirmed criterion results.

| Expected | Observed | Count |
| --- | --- | --- |
| Partial or fail | Pass | `false_pass` (FN) |
| Pass | Partial or fail | `false_failure` (FP) |
| Partial | Fail, or the reverse | `grade_disagreement` |

Show affected cases and criterion IDs. A single defect can affect several
criteria. Report that defect once at workflow level. Never infer a zero error
rate from missing labels, skipped attempts or unreviewed cases. Reserve F1
for calibration on a fixed, independently labeled set with both classes.

Use `confirmed` for verified expected behavior, `inactive` when the input hides the bug,
`unreached` when the workflow stops early, `unrelated` when a different defect
explains the grade, and `unclear` when you cannot tell. Cite the action, shot
or independent probe in `evidence`. A review cannot turn a different grade,
missing verdict, excluded criterion or insufficient evidence into a match.
Changing the case or report invalidates the review key. Reviewers still need
to check the underlying artifacts themselves.
