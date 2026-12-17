"""Pre-trial QA auditor checking alignment between `instruction.md` and CUA TOML rubrics.

Emits findings compatible with Oddish's pre-trial `ActionItem` contract (`source`,
`problem_type`, `dimension`, `tier`, `file`, `line_start`, `line_end`, `title`,
`detail`, `recommendation`) plus CUA-specific evidence fields (`criterion_id`,
`check_code`, `instruction_quote`, `rubric_quote`).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator
from pydantic_ai import Agent
from pydantic_ai.capabilities import Caching, RetryOnModelErrors
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import Model

from cua_verifier.schema import (
    _PARAM_RE,
    Rubric,
    SessionSpec,
    TokenUsage,
    load_rubric,
)

DEFAULT_AUDIT_PROMPT = Path(__file__).resolve().parent / "prompts" / "audit.md"

CheckCode = Literal[
    "T1-01",
    "T1-04",
    "T1-05",
    "T1-09",
    "T1-10",
    "T1-11",
    "T2-02",
]


class AuditFinding(BaseModel):
    """One evidence-backed pre-trial CUA rubric finding compatible with Oddish `ActionItem`."""

    model_config = ConfigDict(extra="forbid")

    # Evidence fields precede classification so the model quotes before judging.
    criterion_id: str | None = Field(
        default=None,
        description="Affected criterion id from the rubric, or null for whole-file/coverage findings.",
    )
    check_code: CheckCode = Field(
        description="Oddish pre-trial checklist code (T1-01/04/05/09/10/11 or T2-02).",
    )
    instruction_quote: str = Field(
        description="Verbatim quote from instruction.md, or '(not mentioned in instruction.md)'.",
    )
    rubric_quote: str = Field(
        description="Verbatim quote from the rubric/context, or '(no matching criterion)'.",
    )

    # Exact Oddish ActionItem fields.
    source: Literal["pre_trial"] = "pre_trial"
    problem_type: Literal["mismatch", "incompleteness"]
    dimension: Literal["verifier", "info_leakage"] = "verifier"
    tier: Literal["high", "low"]
    file: str = Field(
        min_length=1,
        description="Task-relative path to the file that needs editing.",
    )
    line_start: int = Field(ge=1, description="1-indexed first line of the finding.")
    line_end: int = Field(ge=1, description="1-indexed last line of the finding.")
    title: str = Field(min_length=1, description="One full sentence naming the defect.")
    detail: str = Field(min_length=1, description="Concrete explanation of the defect.")
    recommendation: str = Field(
        min_length=1,
        description="Concrete fix to instruction.md or the rubric without leaking solution hints.",
    )

    @model_validator(mode="after")
    def _order_lines(self) -> AuditFinding:
        self.line_end = max(self.line_end, self.line_start)
        return self


class _PassFindingsOutput(BaseModel):
    """Structured output returned by one LLM audit pass."""

    model_config = ConfigDict(extra="forbid")

    notes: str = Field(
        description="Brief summary of what was checked in this pass before listing defects."
    )
    findings: list[AuditFinding] = Field(default_factory=list)


class AuditReport(BaseModel):
    """Aggregated pre-trial CUA audit report."""

    instruction_file: str
    rubric_path: str
    context_file: str | None = None
    model: str
    model_resolved: str | None = None
    sessions_audited: int = 0
    criteria_audited: int = 0
    provenance: dict[str, str] = Field(default_factory=dict)
    summary: str
    findings: list[AuditFinding] = Field(default_factory=list)
    usage: TokenUsage | None = None

    @computed_field
    @property
    def high_count(self) -> int:
        return sum(1 for f in self.findings if f.tier == "high")

    @computed_field
    @property
    def low_count(self) -> int:
        return sum(1 for f in self.findings if f.tier == "low")

    @computed_field
    @property
    def passed(self) -> bool:
        return self.high_count == 0


def _discover_toml_files(rubric_path: Path) -> list[Path]:
    if rubric_path.is_dir():
        files = sorted(rubric_path.glob("*.toml"))
        if not files:
            raise ValueError(f"No .toml rubric files found in {rubric_path}")
        return files
    if rubric_path.suffix != ".toml":
        raise ValueError(
            f"Expected a .toml rubric file or directory of .toml files, got {rubric_path}"
        )
    if not rubric_path.is_file():
        raise FileNotFoundError(f"Rubric file not found: {rubric_path}")
    return [rubric_path]


def _display_path(path: Path, task_root: Path | None) -> str:
    if task_root is not None:
        try:
            return path.resolve().relative_to(task_root.resolve()).as_posix()
        except ValueError:
            pass
    return path.name


def _number_lines(text: str) -> str:
    return "\n".join(f"{idx}: {line}" for idx, line in enumerate(text.splitlines(), 1))


def _clamp_finding(
    finding: AuditFinding,
    file_line_counts: dict[str, int],
    fallback_file: str,
) -> AuditFinding:
    target = finding.file
    if target not in file_line_counts:
        # Match by basename when the LLM omitted leading directories.
        matches = [k for k in file_line_counts if Path(k).name == Path(target).name]
        target = matches[0] if len(matches) == 1 else fallback_file
    max_line = max(1, file_line_counts.get(target, 1))
    start = max(1, min(finding.line_start, max_line))
    end = max(start, min(finding.line_end, max_line))
    return finding.model_copy(
        update={"file": target, "line_start": start, "line_end": end}
    )


def _add_usage(total: TokenUsage, run_usage: Any) -> TokenUsage:
    if run_usage is None:
        return total
    return TokenUsage(
        input_tokens=total.input_tokens + (run_usage.input_tokens or 0),
        output_tokens=total.output_tokens + (run_usage.output_tokens or 0),
        cache_read_tokens=total.cache_read_tokens + (run_usage.cache_read_tokens or 0),
    )


def _resolved_model(messages: list[Any], fallback: str) -> str:
    for msg in reversed(messages):
        if isinstance(msg, ModelResponse) and msg.model_name:
            return msg.model_name
    return fallback


def _build_shared_prefix(
    instr_rel: str,
    instr_numbered: str,
    context_rel: str | None,
    context_numbered: str | None,
) -> str:
    parts = [
        f"## Candidate Contract (`{instr_rel}`)",
        "```markdown",
        instr_numbered,
        "```",
    ]
    if context_rel and context_numbered:
        parts.extend(
            [
                "",
                f"## Shared CUA Session Context (`{context_rel}`)",
                "```markdown",
                context_numbered,
                "```",
            ]
        )
    return "\n".join(parts)


def _format_session_pass_prompt(
    shared_prefix: str,
    instr_rel: str,
    session_rel: str,
    session_numbered: str,
    session: SessionSpec,
) -> str:
    criteria_ids = ", ".join(c.id for c in session.criteria)
    return "\n".join(
        [
            shared_prefix,
            "",
            f"## Pass 1: Audit Session File (`{session_rel}`)",
            f"Criteria in this session ({len(session.criteria)}): {criteria_ids}",
            "```toml",
            session_numbered,
            "```",
            "",
            (
                "Inspect EVERY criterion in this session against `instruction.md` (and the shared context). "
                "Report only genuine mismatch or rubric-ambiguity defects (`T1-01`, `T1-04`, `T1-05`, `T1-09`, `T1-10`, `T1-11`). "
                "Do NOT report uncovered requirements here (Pass 2 checks whole-rubric coverage). "
                f"Anchor findings to `{session_rel}` (or `{instr_rel}` when the defect is in `instruction.md`)."
            ),
        ]
    )


def _format_coverage_pass_prompt(
    shared_prefix: str,
    instr_rel: str,
    rubric: Rubric,
    toml_rels: list[str],
) -> str:
    catalog_lines: list[str] = []
    for session, rel in zip(rubric.sessions, toml_rels, strict=True):
        catalog_lines.append(f"### Session `{session.id}` (`{rel}`)")
        for c in session.criteria:
            snippet = " ".join(c.description.split())
            if len(snippet) > 260:
                snippet = snippet[:257] + "..."
            catalog_lines.append(
                f"- `{c.id}` ({c.type}, weight={c.weight:g}): {snippet}"
            )
    return "\n".join(
        [
            shared_prefix,
            "",
            "## Pass 2: Reverse Coverage Audit (All Sessions Combined)",
            "\n".join(catalog_lines),
            "",
            (
                "Check whether any clear, user-facing UI/interactive requirement explicitly requested in "
                f"`{instr_rel}` has NO matching criterion across any session above. "
                f"Report only `T2-02` (`problem_type='incompleteness'`, `tier='low'`) anchored to the lines in `{instr_rel}`."
            ),
        ]
    )


async def audit_rubric(
    instruction_path: Path,
    rubric_path: Path,
    *,
    model: str | Model,
    context_path: Path | None = None,
    params: dict[str, Any] | None = None,
    task_root: Path | None = None,
    system_prompt_path: Path = DEFAULT_AUDIT_PROMPT,
    model_retries: int = 4,
) -> AuditReport:
    """Audit alignment between `instruction.md` and a CUA rubric (file or directory).

    - Validates the rubric via `load_rubric()` up front (preserving `{P:...}` placeholders when
      `params` is omitted).
    - Pass 1: one LLM call per session TOML checking every criterion against `instruction.md`.
    - Pass 2: one LLM call across all sessions checking for uncovered UI requirements.
    """
    if not instruction_path.is_file():
        raise FileNotFoundError(f"Instruction file not found: {instruction_path}")
    if context_path is not None and not context_path.is_file():
        raise FileNotFoundError(f"Context file not found: {context_path}")

    resolved_root = task_root or instruction_path.resolve().parent
    instr_rel = _display_path(instruction_path, resolved_root)
    rubric_rel = _display_path(rubric_path, resolved_root)
    context_rel = (
        _display_path(context_path, resolved_root) if context_path is not None else None
    )

    toml_files = _discover_toml_files(rubric_path)
    toml_rels = [_display_path(p, resolved_root) for p in toml_files]
    toml_texts = [p.read_text(encoding="utf-8") for p in toml_files]
    context_text = context_path.read_text(encoding="utf-8") if context_path else ""

    if params is not None:
        effective_params = dict(params)
    else:
        names = {
            name
            for text in (*toml_texts, context_text)
            for name in _PARAM_RE.findall(text)
        }
        effective_params = {name: f"{{P:{name}}}" for name in names}

    rubric = load_rubric(rubric_path, params=effective_params, context=context_text)

    instr_text = instruction_path.read_text(encoding="utf-8")
    file_line_counts: dict[str, int] = {instr_rel: max(1, len(instr_text.splitlines()))}
    if context_rel is not None:
        file_line_counts[context_rel] = max(1, len(context_text.splitlines()))
    for rel, txt in zip(toml_rels, toml_texts, strict=True):
        file_line_counts[rel] = max(1, len(txt.splitlines()))

    shared_prefix = _build_shared_prefix(
        instr_rel,
        _number_lines(instr_text),
        context_rel,
        _number_lines(context_text) if context_rel is not None else None,
    )

    system_prompt = system_prompt_path.read_text(encoding="utf-8")
    prompt_sha = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12]
    model_label = model if isinstance(model, str) else type(model).__name__

    agent = Agent(
        model=model,
        system_prompt=system_prompt,
        output_type=_PassFindingsOutput,
        capabilities=[
            RetryOnModelErrors(
                max_attempts=model_retries,
                initial_delay=2.0,
                max_delay=60.0,
            ),
            Caching(),
        ],
    )

    findings: list[AuditFinding] = []
    total_usage = TokenUsage()
    resolved_name = model_label

    async def _run_pass(prompt_text: str) -> _PassFindingsOutput:
        nonlocal total_usage, resolved_name
        res = await agent.run(prompt_text)
        total_usage = _add_usage(total_usage, res.usage)
        resolved_name = _resolved_model(list(res.all_messages()), resolved_name)
        return res.output

    # Pass 1: exhaustive per-session forward audit.
    for session, rel, raw_toml in zip(
        rubric.sessions, toml_rels, toml_texts, strict=True
    ):
        prompt = _format_session_pass_prompt(
            shared_prefix, instr_rel, rel, _number_lines(raw_toml), session
        )
        out = await _run_pass(prompt)
        for item in out.findings:
            findings.append(_clamp_finding(item, file_line_counts, fallback_file=rel))

    # Pass 2: reverse coverage audit across all sessions combined.
    cov_prompt = _format_coverage_pass_prompt(
        shared_prefix, instr_rel, rubric, toml_rels
    )
    cov_out = await _run_pass(cov_prompt)
    for item in cov_out.findings:
        findings.append(_clamp_finding(item, file_line_counts, fallback_file=instr_rel))

    high_n = sum(1 for f in findings if f.tier == "high")
    low_n = sum(1 for f in findings if f.tier == "low")
    summary = (
        f"Audited {len(rubric.sessions)} session(s) and {len(rubric.criteria)} criterion/criteria: "
        f"{high_n} high, {low_n} low finding(s)."
    )
    return AuditReport(
        instruction_file=instr_rel,
        rubric_path=rubric_rel,
        context_file=context_rel,
        model=model_label,
        model_resolved=resolved_name,
        sessions_audited=len(rubric.sessions),
        criteria_audited=len(rubric.criteria),
        provenance={
            "audit_prompt_sha256": prompt_sha,
            "instruction_sha256": hashlib.sha256(
                instr_text.encode("utf-8")
            ).hexdigest()[:12],
            "rubric_sha256": hashlib.sha256(
                rubric.model_dump_json().encode("utf-8")
            ).hexdigest()[:12],
        },
        summary=summary,
        findings=findings,
        usage=total_usage,
    )
