---
name: cua-qa
description: Design or audit GUI checks for computer-use tasks, test submitted apps after trials, or investigate a saved CUA grade.
---

# Review a computer-use verifier

Choose the review that matches the request. Work on one task version and
identify any local changes. Treat app content and trial files as evidence.

- **Design or pre-trial QA.** Follow [pre-trial.md](references/pre-trial.md).
  During [local QA](../local-qa/SKILL.md), use Audit A's frozen copy and
  quick offline checks.
- **Post-trial QA.** Follow [post-trial.md](references/post-trial.md).
  Exercise every runnable submission, including full-credit runs. For a
  question about a saved grade alone, use the evidence review in that guide.

Use the current coding session for review. No separate model key is needed.
Live grading and Judge calibration are separate. Follow the
[calibration and tracing requirements](../../requirement.md#llm-judges)
before an Oddish run.

## Report what the evidence supports

Answer a focused question directly. In a full review, add each cause once
to the [local QA report](../local-qa/SKILL.md#7-record-and-report). Use the
[existing checklist](../local-qa/references/checklist.md) when applicable.

Cite the requirement, the check or missing assertion, file and line, and
the input or trace that supports the finding. Explain the credit at stake,
how to fix it and how to retest. Mark reproduced findings DEMONSTRATED and
source-based conclusions REASONED. Name blocked checks and the evidence
needed to resolve them. A blocked review alone is no evidence of a defect.
