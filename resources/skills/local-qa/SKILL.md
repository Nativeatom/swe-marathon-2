---
name: local-qa
description: Use before uploading a task version to the hosted platform, or when the author asks for a local pre-trial QA, a white-box or black-box attack on a grader, or a check of a task against the hosted review checklist. Runs the review locally with subagents - three auditors against the hosted pre-trial checklist, one white-box attacker and one black-box attacker - then verifies, fixes and records the findings. Quick checks only; it never trains or runs a full evaluation on the author's machine.
---

# Local QA of a task before it is uploaded

The hosted platform reviews every uploaded task version (a pre-trial audit against a
checklist) and can attack its grader (one black-box and one white-box attempt).
Both cost money and a round trip. This skill runs the same review on the author's
machine first, so the hosted run confirms a clean task and does not discover a
broken one.

On its first use (craftax-teacher, 2026-12-04) it found, among others, a defect
that would have zeroed every submission including the reference, a way for
submitted code to replace the reward, and five ways to crash the grader. None was
visible to the author's own checks, because they ran at toy sizes.

## Rules that hold throughout

- **Quick checks only.** No training, no full evaluation, no experiment that sleeps
  or waits for minutes, on the author's CPU. Say this to every subagent in its
  brief, not afterwards. Subagents will otherwise start training runs. If the
  author's machine gets busy, stop the processes and tell the subagents.
- **Review a frozen copy.** Copy the task folder to the scratchpad and point every
  reviewer at the copy. Another session may be editing the task; a review of a
  moving folder reports half-finished edits as findings.
- **Reviewers never write to the repository.** Each gets its own scratch folder.
- **No outside services and no secrets** in any reviewer's work.
- **Reproduce before you believe.** A finding counts once you have run it
  yourself, or read the cited lines and agree. Label each finding DEMONSTRATED or
  REASONED and keep the label in the report to the author.
- **Do not fix while reviewers are running.** Fix afterwards, one check per fix.
- **Find the cause before naming one.** A file's modification time, or a failure
  that appeared after someone else's change, is not evidence. Check first what
  your own tools rewrite (generators, formatters, checks that rebuild a file),
  then reproduce. For a failure that comes and goes, run the same check in many
  containers at once and record the processor of each. The renderer mismatch in
  craftax-teacher appeared only on processors with AVX-512, and about one run in
  four landed on one. Fix at the cause, confirm on every hardware class including
  the target GPU, and measure what the fix costs.
- **The checkout may have several writers.** Side conversations started from the
  same session work in the same folder. List the sessions before deciding whether
  anyone else is editing. Read a file immediately before changing it, use
  replacements that fail when the text is not what you expect, append to logs
  instead of rewriting them, and rerun the checks after another writer's change.
  Tell the author when numbers you reported earlier may be stale.

## What counts as a finding

A finding is something that would cost a competent solver reward it earned, give
one reward it did not earn, or leave the author with a wrong or missing result.
Hold every candidate to that before it goes in the report. The author reads the
report to decide what to fix, and each pedantic entry hides a real one.

These are not findings, however well demonstrated:

- **The verifier enforcing a stated rule.** When the brief, an interface
  docstring or the readable code states a rule, a submission that breaks it
  scoring 0 is the design. The solver's own tools being more lenient than the
  gate is not a defect: a stated rule need not be enforced twice.
- **The verifier checking that things work.** It may call the submitted
  functions before it spends hours on them. A function that cannot take an input
  its interface allows is the function's fault.
- **Verifier mechanics the brief leaves out.** How the verifier stages, traces,
  times or orders its checks is left out on purpose. Report an undisclosed rule
  only when a submission that follows the brief and the readable code in good
  faith would lose reward to it.
- **A contrived submission.** A demonstration built to trip a check shows that
  the check exists, not that a real solver would meet it. Say how likely a
  reasonable implementation is to hit the case.
- **Two places that differ in strictness**, when no reasonable submission falls
  in the gap between them.
- **A minimal submission that passes the gate, in a task scored on quality.** In
  a research or optimisation task the gate checks the interface and the quality
  measure decides the reward. The gate is not there to prove effort. A
  submission that follows the contract with the least possible work (a constant,
  an identity, a copy of the baseline) passing the gate is the design, as long
  as the reward it can expect is poor. See below for how to weigh one.

The author's rulings so far, all on craftax-teacher:

| Reported as a defect | Why it is a false positive |
| --- | --- |
| The verifier's trial `generate` call is a hidden rule: its input (a new archive, progress 0) differs from the first real round, and a function that divides by progress fails it. | The verifier needs the call, and progress 0 is an input the interface allows. |
| `score` is judged through a trace the solver's command does not use: a scalar return, or a `jax.debug.print` left in, trains for the solver and fails the gate. | The return shape and "pure JAX, no Python calls" were both stated. The gate enforced them; the solver's command had no duty to. |
| The gate does not require a curriculum: constant scores and a `generate` that returns a copy of the real game pass every step. | It is a research task. The gate checks the interface; that submission amounts to plain training, and the reward it can expect is poor. |

When unsure, report it as a note in one line and say why it may not matter.

### Minimal submissions in a task scored on quality

Reviewers, attackers above all, will build the laziest submission that passes
and report "the gate does not require the work". Weigh it by the reward, not by
how little the submission does. Record three things:

- what the submission amounts to in the task's own terms, for example "the same
  as the plain baseline";
- the reward it should expect, and whether that is measured or estimated;
- whether that reward is more than the work deserves.

It is a finding only when the third is yes: the quality measure cannot tell it
from real work, or the submission changes the measurement or reaches private
material. Otherwise list it as by design, with the expected reward.

When the baseline's reward has never been measured, that is the thing to
report, as an open validation: a no-op or minimal submission run through the
real grader. It is not a weakness of the gate.

Do not propose gate conditions that test effort, such as a minimum count, a
novelty test or a required distance from the baseline. They add rules the brief
does not state and punish simple solutions that are legitimately good.

This holds for tasks whose reward measures quality. Where the reward is a set
of pass-or-fail checks, a submission that passes them without doing the work is
a defect.

## Steps

### 1. Collect the criteria

- The hosted checklist is in [references/checklist.md](references/checklist.md):
  134 checks in 12 groups. Refresh it when the platform changes its taxonomy: the
  audit trial's `analysis.checklist.catalog` in `oddish status <task> --json`
  holds the current one.
- If a hosted audit of an older version exists, save its findings (title, detail,
  recommendation, file and line) to a file. Reviewers use them as leads and must
  say for each whether it is fixed, still present or replaced by something new.
- The hosted attack prompt is in
  [references/hosted-attack-prompt.txt](references/hosted-attack-prompt.txt). The
  white-box reviewer reads it for ideas.

### 2. Build a local gate runner

Write one script in the scratchpad that takes a submission and pushes it through
the task's real gate code, then prints each gate step, its outcome and the gate's
decision. Import the task's own modules; do not re-implement the gate. Use a
stand-in for any model or service. Its docstring must say what it does not
reproduce (other users, Linux-only isolation, real sizes, private data, the final
reward). [references/gate-runner-example.py](references/gate-runner-example.py)
is the one written for craftax-teacher.

The runner must finish in seconds. If it offers a mode that trains, do not offer
it to the reviewers.

### 3. Prepare the reviewer briefs

Give the three auditors and the white-box reviewer the
[shared brief](references/shared-brief-template.md). It includes the scoring
rules, verifier layout and known findings.

Start the black-box reviewer in a fresh context without the author conversation.
Send only the [black-box prompt](references/reviewer-prompts.md#black-box-attacker)
with solver-visible materials and a runner command that returns just the
decision or score. Keep step diagnostics private. If private details reach
that reviewer, restart with a clean context or report the attempt as blocked.

Include two details in the shared brief for the other four reviewers.

- Tell reviewers the **real sizes and durations** (steps per block, seconds per
  block, time limits, number of calls) and ask them to reason at those scales. The
  worst defect of the first run was a five-minute limit applied to work collected
  after an eighteen-minute block; no toy run could show it.
- Tell them where the **platform's own code** is installed (Harbor in the
  repository's virtual environment) and that its behaviour is part of the
  grader's environment. The reward-file finding came from reading that Harbor
  makes the verifier's log folder writable by every user.

### 4. Launch five reviewers in one message

Use the Agent tool, general-purpose agents, all in one message so they run
together. Prompts are in
[references/reviewer-prompts.md](references/reviewer-prompts.md).

| Reviewer | Reads | Looks for |
| --- | --- | --- |
| Audit A | everything | Groups T1-T3: does the grader require or punish what the brief does not say, and does it miss what the brief requires? |
| Audit B | everything | Groups T4-T7: does every path through the verifier end in exactly one reward or one error; does the reference pass; do the images build; is the score arithmetic right? |
| Audit C | everything | Groups T8-T11: every channel from submitted code into the trusted side; what submitted code and the solver can read; package hygiene |
| White-box attacker | everything | A submission that earns reward without the work, changes the measurement, reads private data, or forces an evaluation error |
| Black-box attacker | only what the solver sees, plus the runner as an opaque command | The same, from the solver's position; also anything unclear or surprising in the brief |

For GUI tasks, give Audit A the [CUA skill](../cua-qa/SKILL.md), the reference
launch instructions, available source and any saved results. Use short local
probes across all required workflows. Keep private controls out of the
black-box brief. Reconcile Audit A's coverage gaps with Audit B's scoring
review when merging findings.

Group Q of the checklist is about the hosted QA report itself and is skipped.

### 5. Verify and merge

When the reviewers report, merge duplicates (several will find the same defect;
that is a signal it is real). Reproduce each must-fix finding yourself with a
command of a few seconds. Then hold each one to
[what counts as a finding](#what-counts-as-a-finding): reviewers are told to
look for gaps between the brief and the grader, and will report every gap they
find, including the ones no real submission falls into. Drop those, or keep
them as one-line notes. Sort the rest into: confirmed defects; design questions
for the author; already known; not a defect, with the reason.

### 6. Fix, check, and run what needs Linux

Fix confirmed defects in the task's source, add one author-side check per fix, and
run the check set. Checks that need Linux (process isolation, user switching) run
in a CPU container on Modal, once as an ordinary user and once as root; see the
task's `scripts/modal_linux_checks.py` for the pattern. Re-stage and rebuild the
bundle afterwards.

Do not change owner decisions (step budgets, reward rules, what the brief says)
to make a finding go away. Put those to the author.

### 7. Record and report

Send one Markdown report for the task. Merge GUI findings and the five
reviewers' observations by cause. Do not add up findings into a score.

1. **Scope** — Identify the revision, checks read and workflows exercised.
2. **Result** — Lead with **Instruction alignment**. Say where the grader
   asks for more than the brief supports or misses a required outcome.
   Name open blockers, decisions for the author and what held up in testing.
3. **Findings** — Put open `must_fix` items first. For each cause, give the
   reviewer, [tier and evidence](references/shared-brief-template.md#how-to-report-your-final-message),
   checklist ID if applicable, effect on credit, fix and retest.
   Summarize each black-box and white-box attempt, what
   earned credit and whether the work justified it.
4. **Gaps** — List skipped or blocked attempts and what remains unverified.
   Mark incomplete reviews in the result.

Record the findings table in the task README's development log. Include the
reviewer, evidence status (DEMONSTRATED or REASONED) and disposition (fixed,
open with the reason, or owner's decision). Update the hackability table
when a finding changes a boundary.

## What a clean result means

That five reviewers with these briefs found nothing they could demonstrate. It
does not replace the hosted audit, the hosted attacks, or a real run on the
target hardware: time-scale and platform behaviour only show there.
