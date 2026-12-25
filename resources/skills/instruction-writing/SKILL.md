---
name: instruction-writing
description: Write or revise candidate instructions as realistic professional requests with clear requirements, modular code deliverables, and no disclosed grading mechanics. Use it for every edit to an `instruction.md`, however small, and for the docstrings of functions the candidate must implement, since those are read as part of the instruction. It also holds the author's house style - a short brief that states the goal and leaves detail to readable code - and the rules for editing a brief the author words by hand.
---

# V2 candidate instructions

Read the current request, the existing instruction, and the
[v2 requirements](../../requirement.md). Preserve accepted changes. Examples
cannot add requirements, and later turns must identify which earlier requirements
remain or are replaced. Multi-turn work is encouraged; a single-turn task must
meet the same difficulty and long-horizon bar.

## Write the user's request

Start task design with `instruction.md`, before designing its environment,
verifier, reward, or oracle. Write as a user asking an engineer, researcher, or
other professional to do useful work. Explain the intent, the objective, and what
the user expects to receive. Include relevant context without inventing a
backstory.

Use descriptive sections suited to the work. Start with the goal and context,
then organize required behavior, interfaces, constraints, and deliverables. Put
inputs, defaults, consequential types, state changes, errors, resource limits,
and absolute output paths beside the requirements they clarify. Leave methods
and implementation choices open unless the request requires them. Surface
ambiguities that would change success instead of inventing a constraint.

The [knowledge-work assistant instruction](../../../tasks/static/ai_research/harness_optimization/orange/instruction.md)
is an example of a direct request organized by purpose, inputs, public behavior,
and development records. Its headings, RAG workflow, models, database, CLI, and
paths belong to that task. Choose the structure and requirements the new task
needs.

## Describe the deliverable

For tasks that ask the candidate to write code, require highly modular code as
an explicit property of the deliverable. Keep module names, frameworks, and other
implementation choices open. A useful split puts domain rules in focused
functions and parsing, storage, or network effects in adapters that call them.
Module count and file size do not establish modularity.

Use [function contracts](../funtional-programmer/SKILL.md) when writing authoring
code or code examples. Authoring conventions become candidate requirements only
when the instruction explicitly asks for them.

## Keep assessment mechanics private

Never disclose final-evaluation protocols, methods, or procedures in
`instruction.md`. This includes how checks run, private cases, judge settings,
scoring formulas, grading limits, and artifact transfer. Apply the same boundary
to candidate-visible comments, help text, examples, and resource READMEs. Keep
assessment mechanics in author-only documentation and configuration.

State required product behavior directly. The task may ask the candidate to
perform development experiments or keep progress records; those requests are
part of the work. Choose records and paths appropriate to the task without
explaining the final grader. Preserve necessary attribution and let installed
tools be discoverable instead of listing inventories.

## Let readable code and reference binaries carry the detail

Some tasks ship fixed code, headers, manuals, or an installed reference binary
the candidate can run and inspect. Those artifacts already define the flags,
menus, dialogs, file formats, function signatures, and behavior. Do not repeat
feature inventories or flag lists in `instruction.md`: a second copy bloats the
brief and drifts the moment a build flag or version changes, causing the brief
to contradict the reference. Discovering behavior from the reference binary,
docs, or readable code is part of the engineering work.

Keep the brief short and minimal (no overspecification, no underspecification).
For a reference-parity or app-clone task, state only what running the reference
or reading the code cannot reveal:

- **Goal & reference location.** What to build, where the installed reference,
  headers, resources, and offline docs live, and that the installed program wins
  when docs disagree.
- **Explicit exclusions & constraints.** Features intentionally out of scope,
  clean-room rules, and allowed vs. forbidden libraries.
- **Deliverable & runtime contract.** Exact output paths, build script contract,
  offline/unprivileged/single-thread/clean-HOME runtime rules, size caps, and
  time budget — without leaking grader timeouts, polling intervals, scripted key
  sequences, or accessibility/test-driver mechanics.

For fixed-code research tasks, this is the shape the author settled on
for the [curriculum research task](../../../tasks/static/ai_research/open_ended_rl/craftax-teacher/instruction.md):

- **Goal.** The role, the ambition, the time budget in bold, and what counts as
  good work. There: beat the known methods and value novelty over replication.
  State the goal. Never state how the outcome is measured.
- **Context.** Where the fixed code lives, the one command that runs it, and the
  budget a final run uses.
- **Functional contract.** The signatures in a code block, written exactly as
  they must appear, decorators included, with the statement that they cannot
  change. One sentence sends the reader to the code and docstrings for the rest.
- **Deliverables.** The path, the size limit, what must not be copied there, and
  that whatever is there when the time ends is the result.

Three things still belong in the brief or in an interface docstring, because no
amount of reading reveals them:

- A rule that is enforced only on the trusted side, such as "a submission that
  takes no part counts as no result". Say it once in plain words, without
  describing the check.
- What the candidate may configure and what is fixed: a step budget it may lower
  but not exceed, or the one model it may call. Name that model exactly and
  never name its provider.
- Limits on the deliverable itself.

When no readable code defines the behaviour, as with a product built from
nothing, the sections above apply in full: spell the behaviour out.

## Interface docstrings are part of the instruction

The docstring of a function the candidate must implement is read as closely as
the brief. Write it in Google style and keep it to three things:

- One line that says what the function is for.
- Two or three sentences of framing: which decision the function embodies and
  what is open about it. For a research task, name the known starting points and
  say that a better answer is the open question.
- `Args` and `Returns` that give the meaning of each value. Describe the returns
  in detail: each element separately, its shape and range, what a higher value
  means, and what a boundary value such as 0 does.

Leave out how the surrounding loop samples, schedules, times or isolates calls.
The candidate can read that in the code, and the author removes it when it
appears. Make an argument optional in the signature when the function can do
without it. [`teacher_api.py`](../../../tasks/static/ai_research/open_ended_rl/craftax-teacher/common/craftax_teacher/teacher_api.py)
shows the result.

Packaging scans match forbidden words as substrings. "preference" contains
"reference"; read the scan's list before choosing words.

## The brief is the author's to word

The author edits `instruction.md` by hand, often while other work is going on.

- Read the file from disk immediately before each edit. A copy read earlier may
  be stale, and writing it back undoes the author's changes.
- Change only the sentence a decision touches. Do not restore text the author
  removed, tidy their phrasing, or add context they did not ask for. If a
  removal leaves an enforced rule unstated, say so in the reply and let them
  decide.
- Use the author's names. Once they have named a function, a parameter or a
  quantity, a synonym reads as a different thing and has to be corrected again.
- When a rule changes, change the brief, the interface docstring, the code and
  the checks in one pass, then tell the author which sentences changed. The
  complaint to avoid is that the prompt and the verifier do not agree.
- Do not write author-side checks that look for particular sentences in the
  brief. They fail each time the author rewords it. Check what the code does.

## Review the instruction

Apply [Humanizer](../humanizer/SKILL.md), then compare exact names, quantities,
types, formats, and meaning with the request. Check that every requirement is
visible and that examples have not become accidental constraints. Save only the
final prose. Editing an instruction does not itself authorize changing its
verifier or running trials.
