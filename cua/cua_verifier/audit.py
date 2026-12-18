"""Review CUA rubric alignment, scenario design, coverage and scoring before trials.

Local findings use Oddish checklist codes and include CUA-specific evidence.
The hosted audit owns its result envelope, identifiers and final decisions.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator
from pydantic_ai import Agent, ModelRetry
from pydantic_ai.capabilities import Caching, RetryOnModelErrors
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import Model

from cua_verifier.schema import (
    SessionSpec,
    TokenUsage,
    _resolve_toml_files,
    lint_rubric,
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
    "T2-05",
    "T2-07",
    "T3-02",
    "T3-08",
    "T3-19",
    "T7-02",
]


class AuditFinding(BaseModel):
    """One local pre-trial finding with a checklist code and source evidence."""

    model_config = ConfigDict(extra="forbid")

    # Evidence fields precede classification so the model quotes before judging.
    criterion_id: str | None = Field(
        default=None,
        description="Affected criterion id from the rubric, or null for whole-file/coverage findings.",
    )
    check_code: CheckCode = Field(
        description="Pre-trial checklist code for the defect.",
    )
    instruction_quote: str = Field(
        pattern=r"\S",
        description="Verbatim quote from instruction.md, or '(not mentioned in instruction.md)'.",
    )
    rubric_quote: str = Field(
        pattern=r"\S",
        description="Verbatim quote from the rubric/context, or '(no matching criterion)'.",
    )

    # Shared pre-trial concepts, with local severity labels.
    source: Literal["pre_trial"] = "pre_trial"
    problem_type: Literal["mismatch", "incompleteness"]
    dimension: Literal["verifier"] = "verifier"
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


class AuditCheck(BaseModel):
    """Record the disposition of a requested review even if it found no defect."""

    model_config = ConfigDict(extra="forbid")

    criterion_id: str | None = Field(
        description="Session criterion ID, or null for a whole-rubric check."
    )
    aspect: Literal["alignment", "scenario", "coverage", "scoring"]
    status: Literal["reviewed", "finding", "blocked", "not_applicable"]
    reason: str = Field(
        pattern=r"\S",
        description="Concrete observation, counterexample, missing input or reason this check does not apply.",
    )


class _PassFindingsOutput(BaseModel):
    """Structured output returned by one LLM audit pass."""

    model_config = ConfigDict(extra="forbid")

    checks: list[AuditCheck]
    findings: list[AuditFinding]


class AuditReport(BaseModel):
    """Aggregated pre-trial CUA audit report."""

    instruction_file: str
    rubric_path: str
    context_file: str | None = None
    coverage_file: str | None = None
    model: str
    model_resolved: str | None = None
    sessions_audited: int = 0
    criteria_audited: int = 0
    provenance: dict[str, str] = Field(default_factory=dict)
    summary: str
    checks: list[AuditCheck] = Field(default_factory=list)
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
    def blocked_count(self) -> int:
        """Count checks for which the auditor lacked necessary inputs."""
        return sum(c.status == "blocked" for c in self.checks)

    @computed_field
    @property
    def passed(self) -> bool:
        """Return whether the audit completed without high-tier defects."""
        return self.high_count == 0 and self.blocked_count == 0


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


def _validate_pass(
    output: _PassFindingsOutput,
    session: SessionSpec | None,
    instruction: str,
    rubric_sources: list[str],
) -> _PassFindingsOutput:
    """Ask the model to repair missing checks, inconsistent findings or invented quotes.

    Args:
        output: Parsed response from a single audit call.
        session: Session under review, or None for the whole rubric.
        instruction: Original candidate brief, without added line numbers.
        rubric_sources: Raw context and TOML documents visible in this call.

    Returns:
        The unchanged response when every requested check is accounted for.

    Raises:
        ModelRetry: The response cannot support a complete audit report.
    """
    expected = (
        {
            (c.id, aspect)
            for c in session.criteria
            for aspect in ("alignment", "scenario")
        }
        if session
        else {(None, "coverage"), (None, "scoring")}
    )
    keys = [(c.criterion_id, c.aspect) for c in output.checks]
    if len(keys) != len(expected) or set(keys) != expected:
        raise ModelRetry(
            f"Return each requested check exactly once. Expected {sorted(expected)}."
        )
    for check in output.checks:
        if check.status == "not_applicable" and check.aspect != "coverage":
            raise ModelRetry(
                "Only coverage can be not_applicable, for a brief with no UI requirements."
            )

    aspects = {"T1": "alignment", "T3": "scenario", "T2": "coverage", "T7": "scoring"}
    flagged = {
        (c.criterion_id, c.aspect) for c in output.checks if c.status == "finding"
    }
    reported = {(f.criterion_id, aspects[f.check_code[:2]]) for f in output.findings}
    if flagged != reported:
        raise ModelRetry(
            "Match every finding to a check marked finding with the same ID and aspect, and vice versa."
        )
    for finding in output.findings:
        coverage = finding.check_code.startswith("T2")
        problem = "incompleteness" if coverage else "mismatch"
        low = coverage or finding.check_code in {"T1-10", "T3-19"}
        tier = "low" if low else "high"
        if (finding.problem_type, finding.tier) != (problem, tier):
            raise ModelRetry(
                f"{finding.check_code} requires problem_type={problem} and tier={tier}."
            )
        absent = finding.instruction_quote == "(not mentioned in instruction.md)"
        missing = finding.rubric_quote == "(no matching criterion)"
        if (absent and not finding.check_code.startswith("T1")) or (
            not absent and finding.instruction_quote not in instruction
        ):
            raise ModelRetry(
                "Quote the exact instruction text. Only T1 permits an undisclosed requirement."
            )
        if (missing and not coverage) or (
            not missing
            and not any(finding.rubric_quote in text for text in rubric_sources)
        ):
            raise ModelRetry(
                "Quote the exact rubric or context text. Only T2 permits a missing criterion."
            )
    return output


async def audit_rubric(
    instruction_path: Path,
    rubric_path: Path,
    *,
    model: str | Model,
    context_path: Path | None = None,
    coverage_path: Path | None = None,
    params: dict[str, Any] | None = None,
    task_root: Path | None = None,
    system_prompt_path: Path = DEFAULT_AUDIT_PROMPT,
    model_retries: int = 4,
) -> AuditReport:
    """Lint and review session design, then check coverage and scoring together.

    Args:
        instruction_path: Candidate brief.
        rubric_path: Single TOML file or directory of sessions.
        model: Pydantic AI model or provider name for the audit.
        context_path: Optional shared Explorer context.
        coverage_path: Optional workflow inventory or test source for the final call.
        params: Trial parameters for lint validation. Omit to preserve placeholders.
        task_root: Base for reported paths, defaulting to the brief's directory.
        system_prompt_path: Markdown audit rules to send to the model.
        model_retries: Maximum attempts for transient provider errors.

    Returns:
        Checks, findings and usage for all model calls. No app is launched.

    Raises:
        OSError: A supplied source cannot be read.
        ValueError: The rubric fails lint.
        RuntimeError: The model fails or cannot produce a valid report.
    """
    if not instruction_path.is_file():
        raise FileNotFoundError(f"Instruction file not found: {instruction_path}")
    if context_path is not None and not context_path.is_file():
        raise FileNotFoundError(f"Context file not found: {context_path}")

    coverage_text = coverage_path.read_text(encoding="utf-8") if coverage_path else None
    if coverage_text is not None and not coverage_text.strip():
        raise ValueError("Coverage file is empty")

    resolved_root = task_root or instruction_path.resolve().parent
    instr_rel = _display_path(instruction_path, resolved_root)
    rubric_rel = _display_path(rubric_path, resolved_root)
    context_rel = (
        _display_path(context_path, resolved_root) if context_path is not None else None
    )

    rubric, lint_errors = lint_rubric(
        rubric_path, context_path=context_path, params=params
    )
    if lint_errors or rubric is None:
        raise ValueError("; ".join(lint_errors))

    toml_files = _resolve_toml_files(rubric_path)
    toml_rels = [_display_path(p, resolved_root) for p in toml_files]
    toml_texts = [p.read_text(encoding="utf-8") for p in toml_files]
    context_text = context_path.read_text(encoding="utf-8") if context_path else ""

    instr_text = instruction_path.read_text(encoding="utf-8")
    file_line_counts: dict[str, int] = {instr_rel: max(1, len(instr_text.splitlines()))}
    if context_rel is not None:
        file_line_counts[context_rel] = max(1, len(context_text.splitlines()))
    for rel, txt in zip(toml_rels, toml_texts, strict=True):
        file_line_counts[rel] = max(1, len(txt.splitlines()))

    shared = {instr_rel: _number_lines(instr_text)}
    if context_rel:
        shared[context_rel] = _number_lines(context_text)
    tomls = dict(zip(toml_rels, toml_texts, strict=True))
    coverage_rel = (
        _display_path(coverage_path, resolved_root) if coverage_path else None
    )

    system_prompt = system_prompt_path.read_text(encoding="utf-8")
    sources = {
        "audit_prompt": system_prompt,
        "audit_schema": json.dumps(
            _PassFindingsOutput.model_json_schema(), sort_keys=True
        ),
        "instruction": instr_text,
        "rubric": rubric.model_dump_json(),
    }
    if coverage_text:
        sources["coverage"] = coverage_text
    model_label = model if isinstance(model, str) else type(model).__name__

    checks: list[AuditCheck] = []
    findings: list[AuditFinding] = []
    total_usage = TokenUsage()
    resolved_name = model_label

    async def _run_pass(files: dict[str, str], session: SessionSpec | None) -> None:
        """Append validated checks, findings and token usage from one model call.

        Args:
            files: Task-relative TOML paths mapped to full source text.
            session: One session, or None for the final review of all files.
        """
        nonlocal total_usage, resolved_name
        data: dict[str, Any] = {
            "brief_and_context": shared,
            "sessions": {path: _number_lines(raw) for path, raw in files.items()},
        }
        if session:
            data["criterion_ids"] = [c.id for c in session.criteria]
        elif coverage_rel and coverage_text:
            data["coverage_material"] = {coverage_rel: _number_lines(coverage_text)}

        agent = Agent(
            model=model,
            system_prompt=system_prompt,
            output_type=_PassFindingsOutput,
            capabilities=[
                RetryOnModelErrors(
                    max_attempts=model_retries, initial_delay=2.0, max_delay=60.0
                ),
                Caching(),
            ],
        )

        @agent.output_validator
        def validate(output: _PassFindingsOutput) -> _PassFindingsOutput:
            """Validate the parsed output against only the sources in this request."""
            return _validate_pass(
                output, session, instr_text, [context_text, *files.values()]
            )

        stage = "Session review" if session else "Whole-rubric review"
        res = await agent.run(stage + "\n" + json.dumps(data, ensure_ascii=False))
        total_usage = _add_usage(total_usage, res.usage)
        resolved_name = _resolved_model(list(res.all_messages()), resolved_name)
        checks.extend(res.output.checks)
        fallback = next(iter(files)) if session else instr_rel
        findings.extend(
            _clamp_finding(f, file_line_counts, fallback) for f in res.output.findings
        )

    for session, rel in zip(rubric.sessions, toml_rels, strict=True):
        await _run_pass({rel: tomls[rel]}, session)
    await _run_pass(tomls, None)

    high_n = sum(1 for f in findings if f.tier == "high")
    low_n = sum(1 for f in findings if f.tier == "low")
    blocked = sum(c.status == "blocked" for c in checks)
    summary = (
        f"Reviewed {len(rubric.sessions)} sessions with {len(rubric.criteria)} criteria. "
        f"High findings {high_n}, low findings {low_n}, blocked checks {blocked}."
    )
    return AuditReport(
        instruction_file=instr_rel,
        rubric_path=rubric_rel,
        context_file=context_rel,
        coverage_file=coverage_rel,
        checks=checks,
        model=model_label,
        model_resolved=resolved_name,
        sessions_audited=len(rubric.sessions),
        criteria_audited=len(rubric.criteria),
        provenance={
            f"{name}_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
            for name, text in sources.items()
        },
        summary=summary,
        findings=findings,
        usage=total_usage,
    )
