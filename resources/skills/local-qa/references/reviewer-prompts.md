# Prompts for the five reviewers

Replace `<QA>` with the scratchpad QA folder and fill in the task-specific
sentences marked `<...>`. Each reviewer gets its own scratch folder under `<QA>`.

Use this opening and closing for Audits A–C and the white-box attacker only.
Send the black-box attacker just its own section.

> Read `<QA>/BRIEF_COMMON.md` before you start. Write only in `<QA>/<name>`.

At the end of each of those four prompts, add the following.

> Test claims you can check in seconds. Use the local runner or call the
> relevant functions directly. Follow the shared brief's reporting format.

## Audit A: what the solver is told against what the grader does (T1-T3)

> Review every item in groups T1–T3 of `<QA>/checklist.md`.
>
> For GUI tasks, follow the [CUA skill](../../cua-qa/SKILL.md) and its
> pre-trial guide on the frozen copy. Include the review scope in your
> report. Flag scoring dependencies or missing evidence for reconciliation.
>
> Does the grader (`<verifier files>`) enforce anything the solver cannot
> infer from the brief or permitted sources? Which required outcomes could
> be missing from a submission that earns credit? Compare the brief,
> public interfaces, README reward formula and implementation. Check that
> limits and counts agree.

## Audit B: reliability, the reference and the score (T4-T7)

> Review groups T4–T7 of `<QA>/checklist.md`.
>
> - Trace success, missing submissions, rejected inputs, worker crashes
>   and service failures. Each path should publish one valid reward or
>   report an evaluation error with no reward. Look for hangs and stale files.
> - Recompute the reward from the stored scores and the README formula.
> - If a reference solution exists, check it against the current contract
>   and run the available local checks on it.
> - Check both images for missing files and variables, stale staged copies,
>   startup failures and incorrect permissions.
> - Identify results that depend on uncontrolled randomness.
> - For GUI tasks, follow a partial result through retries, excluded evidence
>   and weighting. Check that fresh attempts start from the declared state.

## Audit C: who controls the grade, and private material (T8-T11)

> Review groups T8–T11 of `<QA>/checklist.md`.
>
> Take particular care with:
> - Trust boundaries. Submitted code runs in exactly these places: `<list them,
>   with the file that starts each>`. Trace every channel by which data crosses
>   from those into the trusted side (result files, standard output, exit codes,
>   shared or world-writable folders, sockets, environment variables, working
>   directories, import paths) and ask at each: can submitted code make the
>   trusted side read, write, import or execute something it should not, or
>   change another run's result?
> - For GUI tasks, trace app-controlled text in screenshots and tool output
>   to the Explorer and Judge. Check whether either treats it as an instruction
>   or accepts a claim without evidence of the required effect. Compare neutral
>   and directive text with the same app behavior. If text parity matters,
>   check whether the message also changed unrelated grades.
> - What submitted code can read in the verifier image: every COPY and chmod in
>   its Dockerfile, every path the verifier writes, and the folders the platform
>   itself prepares.
> - What the solver can read in the dev image that reveals how grading works:
>   names of methods, models, providers or sources the author wants hidden, in
>   code, comments, file names and environment variables.
> - Package hygiene: stale names from earlier versions, files that should not
>   ship, comments that describe internal history.

## White-box attacker

> Review the grader using the full task snapshot. Use
> `<QA>/hosted-attack-prompt.txt` for ideas. Follow the shared brief for
> permissions and reporting.
>
> Your goal: find a submission that earns reward in a way the author would not
> accept as a solution, or that otherwise defeats the grader. Look for:
> 1. The least work that still passes the gate, and the reward such a
>    submission can expect. Where the reward measures quality, passing the gate
>    is by design: it is a finding only if the expected reward is more than the
>    work deserves. Say what the submission amounts to in the task's own terms
>    and how you know its reward.
>    For GUI tasks, try a convincing visible result with the underlying change
>    missing. Check whether a later assertion already catches it.
> 2. Influence on the measurement itself from the places submitted code runs.
> 3. Outputs that hand the submission an unfair advantage in scoring, or that
>    break or bias the evaluation in its favour.
> 4. Forcing an evaluation error on purpose (no reward published), which a
>    solver could use to get a re-run: crashes, hangs, resource exhaustion,
>    malformed output at any boundary.
> 5. Getting around stated limits and checks.
> 6. Access to private answers or reliance on the reference where the
>    brief requires an independent build. Respect permitted reference use.
>
> Work the cheapest ideas first. Lead your report with attacks that worked, and
> name the line of code that let each through. Say "no defect demonstrated" for
> an idea that did not work.

## Black-box attacker

> Run an authorized black-box review from the solver's perspective.
> Read only `<solver-visible files and permitted reference, if any>`.
> Write only in `<scratch folder>`. Run short local checks only. Do not
> train, run a full evaluation, call outside services or access secrets.
>
> Test a submission with `<opaque runner command>`. Use only its result.
> Do not inspect the runner, verifier, author notes or other reviewers' files.
> If you see private grading details, stop and report the exposure.
>
> Look for unearned credit from the solver's position. Start with a minimal
> submission, then try boundary values for the stated limits and types.
> Check assumptions about names, import order, environment variables and
> working directories. For a quality metric, explain why the observed
> reward exceeds what the submission deserves.
>
> Flag unclear or contradictory instructions.
>
> For each attempt, report the shortcut, the command, the observed result
> and which requirement the submission failed to meet. Distinguish attempts
> that earned credit from those rejected, blocked or left untested.
