# Discover workflows before writing tests

Start with the task path and the author's scope. This step needs no rubric,
model API key or completed solution.

1. Read the current brief. List the jobs a user needs to finish, including
   interactions between features, saved state and required error recovery.
   For an open-ended rebuild, group related jobs into workflow families.
2. If the brief points to a reference, follow a candidate-accessible route.
   Use the documented version, inputs and starting state. Record the action
   and what changes on screen, on disk or in the next session. Where a run
   is unavailable, mark the observation unverified and give a reproducible probe.
3. When author-side reference source is available, trace relevant menus,
   commands or event handlers to their effects. Compare the resulting feature
   list with the workflows. Look for paths the first walkthrough missed.
   Check discoveries against public behavior. Internal implementation choices
   and unreachable code cannot add requirements.
4. Prefer an exact assertion for a machine-readable result. Use CUA for the
   interaction or visual effect that still matters. Give each important risk
   a plausible counterexample. Reuse existing examples once the list is drawn.

## What the author gets

Use existing author notes or a short `workflows.md` when a map helps. Name the task, step,
brief revision, reference version, inputs and limits. Use stable workflow names
so later findings can point back to the same rows. A draft can leave the last
column open. During audit, replace proposals with actual test locations,
criterion IDs or a specific gap. Keep proposed observations distinct from
things you saw.

| Workflow and public basis | Action and expected result | Evidence and risk | Existing check or gap |
| --- | --- | --- | --- |
| GUI export, brief lines 8–10 (example) | Export a new model to a fresh path, then open the file. It contains the new model. | Proposed probe. A success dialog could hide a stale file. | CLI checks file contents. GUI path still unverified. |

State which workflow families were sampled or omitted. Show the author any
decision that changes what counts as correct. Avoid a row per button or a
percentage of the whole application when the denominator is unknown.

## Where source coverage helps

Use the task's own instrumentation on an author-only reference build when
available. Separate batch tests, scripted GUI tests and CUA. Check the build,
inputs, completed runs and counter flushes before comparing snapshots. For
gcovr JSON traces from one build, run from the repository root with a fresh
output path in the [review folder](../../../../cua/QA.md#review-artifacts).

```bash
uv run --frozen python cua/tools/reference_coverage.py \
  "$cov/trace_batch.json" "$cov/trace_gui.json" "$cov/trace_cua.json" \
  > "$review/coverage.json"
```

Inspect untouched files behind important workflows. For paths that ran, find
the assertion that would detect a wrong result. Add relevant observations to
the inventory. An unmeasured stage stays unknown. If no instrumentation exists,
continue with source inspection and behavioral probes. Line coverage has no
pass threshold.
