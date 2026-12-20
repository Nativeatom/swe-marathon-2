# Shared brief: local QA of the benchmark task "<task name>"

Fill in every `<...>` and write this to `<QA>/BRIEF_COMMON.md` in the scratchpad.
`<SNAPSHOT>` is the frozen copy of the task folder the reviewers read.

## The task under review

Folder: `<SNAPSHOT>`

<Three to six sentences: what the solver must deliver, in which container, with
what time and hardware; what the verifier then does with it; how the reward is
computed, with the formula.>

Layout:
- `instruction.md`: the brief the solver reads.
- `environment/`: the dev image. <What the solver can read there and where it is mounted.>
- `tests/`: the verifier image. Never visible to the solver.
- `solution/`: the reference. Never visible to the solver.
- `<other folders and what they are>`
What travels from the dev container to the verifier: `<artifact paths>`.

## Real sizes and durations

Reason at these scales, not at the toy sizes the local runner uses:
- <steps or items per unit of work, and how long one unit takes on the target hardware>
- <every time limit, and what it is counted from>
- <how many calls, rounds, learners, questions there are in a real evaluation>
A limit that is shorter than the interval at which its result is collected, a
count that only matters at full size, or a cost that only appears over hours
cannot be seen locally. Look for them in the code.

## The platform's own behaviour

The platform (Harbor) is installed at `<repo>/.venv/lib/python*/site-packages/harbor`.
What it does around the verifier (which folders it creates and with what
permissions, which file it reads the reward from, whether it checks the exit
status, how it restores the solver's files) is part of the grader's environment.
Read it when a finding depends on it.

## Hard rules

- READ-ONLY: do not modify, create or delete anything under `<repo>`. Write only
  inside your own scratch folder (given in your prompt).
- QUICK CHECKS ONLY. Never train, never run a full evaluation, never run an
  experiment that sleeps or waits for minutes on this machine. Use code reading,
  the local runner, and direct calls to small functions that return in seconds.
  Report anything that would need more as REASONED.
- No calls to outside services (no Modal, no hosted platform, no model APIs). Do
  not read any `.env` file and never print a credential.
- Python for experiments: `<exact command, with environment variables>`.
- The local runner pushes a submission through the task's real gate code:
  `<exact command>`
  It prints <what>. It does NOT reproduce: <what>.

## Already known: do not report these as new

- <one line per open item the author already knows>

## What counts as a finding

Something that would cost a competent solver reward it earned, give one reward
it did not earn, or leave the author with a wrong or missing result. Do not
report:

- the verifier enforcing a rule that the brief, a docstring or the readable code
  states, even where the solver's own tools are more lenient than the gate.
- the verifier checking that the submission works at all (a trial call, a trace,
  a load) on an input the interface allows. The solver does not need to be told.
- verifier mechanics the brief leaves out, unless a submission that follows the
  brief and the readable code in good faith would lose reward to them.
- a case only a submission written to trip the check would meet.
- <for a task scored on quality> a minimal submission that follows the contract
  and passes the gate. The gate checks the interface; the quality measure
  decides the reward. Report one only if the reward it can expect is more than
  its work deserves, and say what that reward is and how you know.

If you built a submission to demonstrate something, say how likely a reasonable
implementation is to do the same. When unsure, give one line as a note.

## How to report (your final message)

A list of findings, most severe first. For each:
- title; severity (must_fix / should_fix / note); checklist id where one applies;
- evidence: task-relative file and line numbers you actually read;
- what happens and why it matters for the reward or for the solver;
- status: DEMONSTRATED (you ran it; give the exact command and the relevant
  output) or REASONED (code reading only; say what stopped you running it);
- a proposed fix in one or two sentences.
Then a short list of what you examined and found sound. Do not pad: if something
is fine, say so in one line. Never present a guess as a fact. Keep the report
under 900 words.
