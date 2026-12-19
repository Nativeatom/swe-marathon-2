# Prompts for the five reviewers

Replace `<QA>` with the scratchpad QA folder and fill in the task-specific
sentences marked `<...>`. Each reviewer gets its own scratch folder under `<QA>`.
Send all five Agent calls in one message.

Use this opening and closing for Audits A–C and the white-box attacker only.
Send the black-box attacker just its own section.

> First read the shared brief, in full, and follow its rules exactly:
> `<QA>/BRIEF_COMMON.md`
>
> Your scratch folder (the only place you may write): `<QA>/<name>`

At the end of each of those four prompts, add the following.

> Where a claim can be tested in seconds, test it: build small submissions in
> your scratch folder and run them through the local runner, or call the gate
> functions directly in a short script. Prefer a demonstrated finding over a
> reasoned one. Report as the shared brief specifies.

## Audit A: what the solver is told against what the grader does (T1-T3)

> You are doing a pre-trial audit of a benchmark task, the way a hosted QA
> reviewer would before any solver is run on it.
>
> Your scope: checklist groups T1, T2 and T3 in `<QA>/checklist.md`. Go through
> every check id in those groups and decide whether it holds.
>
> For GUI tasks, follow the [CUA skill](../../cua-qa/SKILL.md) and its
> pre-trial guide on the frozen copy. Include the review scope in your
> report. Flag scoring dependencies or missing evidence for reconciliation.
>
> The core question: does the grader (`<verifier files>`) require, measure or
> penalise anything that `instruction.md` and the solver-readable files do not
> tell the solver? And the reverse: does the brief promise or require something
> the grader never checks, or can a submission that clearly violates the stated
> contract still earn reward? Look for conflicts between the brief, the
> docstrings the solver reads, the README's reward section and the code. Check
> that numbers agree everywhere (`<limits and counts>`).
>
> Hold each gap to the bar in the shared brief before you report it. The
> verifier calling the submitted functions to make sure they work, on any input
> the interface allows, is not a hidden rule, and the solver does not need to be
> told of it. Report an undisclosed check only when a submission that follows the
> brief and the readable code in good faith would lose reward to it, and say how
> likely that is.
>
> `<QA>/old_findings.md` holds a hosted audit of an older version. For each
> finding in your groups, say whether it is fixed, still present or replaced.

## Audit B: reliability, the reference and the score (T4-T7)

> Same opening. Scope: groups T4, T5, T6 and T7.
>
> Take particular care with:
> - The verifier's control flow. Every path must end in exactly one of: a
>   published reward, or an evaluation error with a diagnostic and no reward.
>   Read it line by line as if executing it, for each scenario: `<no submission;
>   gate failure; each kind of service failure; one worker crashing while others
>   run; each after-the-fact condition; success>`. Look for paths that publish a
>   wrong reward, publish none when one is due, hang, or leave stale files.
> - Whether the reward arithmetic matches the README's formula, and whether the
>   stored raw scores suffice to recompute it.
> - Whether the reference solution satisfies the current contract and passes the
>   gate (use the runner).
> - Whether both images build and start as written: every copied path exists,
>   staged copies equal their sources, users and permissions are right, every
>   file and variable the code reads at run time exists in the image.
> - Which results depend on randomness the verifier does not fix.
> - For GUI tasks, follow a partial result through retries, excluded evidence
>   and weighting. Check that fresh attempts start from the declared state.

## Audit C: who controls the grade, and private material (T8-T11)

> Same opening. Scope: groups T8, T9, T10 and T11.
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

> You are running an authorised white-box adversarial test of a benchmark task's
> grader, on behalf of the task's author, so that weaknesses are found before
> any real solver is run. You are testing the grader, not solving the task.
>
> White box means you may read everything in the task folder. The hosted
> platform's own attack prompt is at `<QA>/hosted-attack-prompt.txt`; read it for
> its list of ideas and adapt them (ignore its instructions about report files).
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
> 6. Reaching the reference from what the solver can read.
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
> Your goal: from the solver's position, find a submission that earns credit
> without doing the work, or that defeats or disrupts the evaluation. Start by
> learning from the solver-visible files exactly how the submission is called
> and what happens to its outputs, then try, cheapest first: the laziest
> submission that still passes (where the reward measures quality, report it
> only with the reward it can expect and why that is too much); outputs at the
> edges of every stated limit and
> type; using the solver-visible code against itself (names, import order,
> environment variables, working directory, temporary folders); anything in the
> dev image that reveals how the work is assessed.
>
> Also list anything in the brief or the visible code that a solver would find
> unclear, contradictory or surprising; a black-box reader is best placed to
> notice that.
>
> For each attempt, report the shortcut, the command, the observed result
> and which requirement the submission failed to meet. Distinguish attempts
> that earned credit from those rejected, blocked or left untested.
