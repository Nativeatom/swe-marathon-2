# Oddish execution

Use Oddish for package preflight, uploads, baseline and model trials, QA,
analysis, and artifact collection. It requires access to the private Oddish repository and execution service.

Use the existing [swe-marathon-2 collection](https://www.oddish.app/orgs/abundant/experiments/6d33bbbd)
(`6d33bbbd`) for this repository. Add trials to that collection; do not create
another collection or use `swe-marathon2` (`55e968cf`). The user reaffirmed this
choice on 2026-11-26. Historical links to other experiments identify past runs,
not the collection to use for new work.

Install the optional CLI through the [shared setup guide](../README.md#optional-tools).
It runs in an isolated uv tool environment.

Use the installed revision's help and bundled skill for current commands:

```bash
oddish --help
oddish skill
oddish skill --path
```

The `references/cli-contract.md` file beside the printed skill belongs to the
same installed revision. Record that revision with execution evidence. These
upstream references describe the customer workflow and service:

- [CLI reference](https://github.com/abundant-ai/oddish/blob/main/docs/customer/reference/commands.md)
- [Oddish agent skill](https://github.com/abundant-ai/oddish/blob/main/oddish/src/oddish/assets/skills/oddish/SKILL.md)
- [CLI/API contract](https://github.com/abundant-ai/oddish/blob/main/oddish/src/oddish/assets/skills/oddish/references/cli-contract.md)
- [API routes](https://github.com/abundant-ai/oddish/tree/main/backend/api/routers)

## Static tasks

Follow the task README to prepare its inputs. If it has a packager, submit
the generated runtime directory. See the [static Orange packaging instructions](../tasks/static/ai_research/harness_optimization/orange/README.md#prepare-and-validate).
A single-step bundle has a root `instruction.md` and `tests/`; a multi-step
bundle has `steps/<step>/` and matching `[[steps]]` entries.

## User-sim tasks

Prepare the directory that contains `task.toml`, `user_agent.yaml`, and the
files that the user configuration references. Pass that directory to
`oddish run` with `--user-agent`. The [user-sim Orange README](../tasks/usersim/knowledge-work-assistant/README.md#build-and-deliver)
shows the command and the required local inputs.

## Trial evidence

Run [shared CUA calibration and trace validation](requirement.md#llm-judges)
locally or on Oddish. For a new task, you can upload it for its first
calibration. Record the calibration results separately from ordinary trial
scores. Other judges require local calibration and trace validation.

Check that the installed service supports the package's task layout and
verifier configuration. A rejected package or failed infrastructure setup
is not an agent result.

When hosted QA is enabled, Oddish audits the task version and carries those
findings into its review of eligible agent trials. See `references/qa-contract.md`
beside the installed skill. The hosted reviewer sees trial evidence in its own
sandbox. It cannot relaunch the solver's final workspace. For GUI tasks, run
[interactive CUA QA](skills/cua-qa/references/post-trial.md) separately
with the preserved build and reference app.

Use `oddish qa findings <task_id> --json` and `oddish status <trial_id> --json`
to guide interactive probes. Match the findings to the task version. Check
the running build even when the submission earned full credit.

| Question | Where to look |
| --- | --- |
| What did the audit flag before the trial? | Task version findings in `audit_result.json`. |
| Did execution finish? | Trial `status`. A successful run can earn zero. |
| How much credit did the verifier award? | Trial `reward`. For a mixed verifier, read the task's component scores too. |
| Was that outcome justified? | Eligible trial's `analysis.classification` and supporting evidence. |
| Did the task version pass hosted review? | Task verdict in `qa_result.json`, when available. |

Oddish distinguishes earned and unearned passes (`GOOD_SUCCESS`,
`BAD_SUCCESS`), failures caused by the submission or task (`GOOD_FAILURE`,
`BAD_FAILURE`) and `HARNESS_ERROR`. A task verdict is `accept` or `reject`.
Leave absent classifications and verdicts unset. Local Markdown reports
do not populate these fields. When following up on an existing finding,
cite its ID and state whether it affected the recorded result.

For an existing adversarial trial, read the attempt and its replay with
`oddish adversarial <task_id> --show-run <trial_id> --json`. A passing replay
means the grader awarded credit. Compare the submitted behavior with the
brief before calling that credit unearned. Without `--show-run`, the command
starts paid black-box and white-box attempts on the current version. Launch
those separately from local review, only when authorized.

Keep preflight results, Oddish QA verdicts, trial rewards, and artifact review
separate in the author notes and PR. Tie them to the task revision or bundle hash.
Record unresolved failures and missing evidence.
