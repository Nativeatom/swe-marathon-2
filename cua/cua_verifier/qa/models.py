"""Data models for task verifier QA preflight, audit, review, and calibration."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

Text = Annotated[str, Field(min_length=1)]
Area = Literal["alignment", "coverage", "evidence", "isolation", "flakiness", "grading"]
AREAS: tuple[str, ...] = get_args(Area)


class Record(BaseModel):
    """Strict model for QA records and structured LLM output."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Label(Record):
    """Expected outcome for one independently verified control case."""

    case_id: Text
    criterion_id: Text
    expected: Literal["pass", "partial", "fail"]
    basis: Text
    injection_pair: str = ""


class Control(Label):
    """Saved label pointing to an existing reward-details.json report."""

    report: Path


class SourceMeasure(Record):
    """Instrumented code coverage measurement (lines, functions or branches)."""

    label: Text
    hits: StrictInt
    total: StrictInt
    source: str = ""

    @model_validator(mode="after")
    def valid_counts(self) -> SourceMeasure:
        """Ensure hit and total counts are non-negative with hits <= total."""
        if not 0 <= self.hits <= self.total or self.total <= 0:
            raise ValueError(f"Invalid coverage counts for {self.label}")
        return self


def source_counts(raw: bytes, *, source: str = "") -> list[SourceMeasure]:
    """Parse line, function, and branch coverage totals from a ``gcovr --json-summary`` payload.

    Args:
        raw: UTF-8 JSON bytes produced by ``gcovr --json-summary``.
        source: Optional label identifying the run or variant that produced the summary.

    Returns:
        Non-empty ``SourceMeasure`` entries for each metric with ``total > 0``.

    Raises:
        ValueError: ``raw`` is not a valid gcovr JSON summary or contains no coverage counts.
    """
    summary = json.loads(raw)
    if not isinstance(summary, dict) or "gcovr/summary_format_version" not in summary:
        raise ValueError("Expected a gcovr --json-summary document")
    rows: list[SourceMeasure] = []
    for key, label in (
        ("line", "Lines"),
        ("function", "Functions"),
        ("branch", "Branches"),
    ):
        total = summary.get(f"{key}_total", 0)
        hits = summary.get(f"{key}_covered", None if total else 0)
        if type(total) is not int or type(hits) is not int or not 0 <= hits <= total:
            raise ValueError(f"Invalid {key} counts in gcovr summary")
        if total:
            rows.append(
                SourceMeasure(label=label, hits=hits, total=total, source=source)
            )
    if not rows:
        raise ValueError("No instrumented code in the gcovr summary")
    return rows


class Observation(Label):
    """Measured grade from an Explorer+Judge run or rejudge."""

    kind: Literal["run", "rejudge"]
    status: Literal["pass", "partial", "fail", "error"]
    reason: str = ""
    variant: str = ""
    report: str | None = None
    source: list[SourceMeasure] = Field(default_factory=list)
    coverage_error: str | None = None


class Finding(Record):
    """One concrete QA defect (blocking must_fix) or non-blocking warning."""

    id: Text
    area: Area
    severity: Literal["must_fix", "warning"]
    criteria: list[Text] = Field(default_factory=list)
    title: Text
    evidence: Text
    fix: Text
    status: Literal["open", "fixed"] = "open"
    retest: Text | None = None
    stage: Literal["audit", "review"] | None = None
    repro_probes: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_retest(self) -> Finding:
        """Require retest evidence whenever a finding is marked fixed."""
        if self.status == "fixed" and not self.retest:
            raise ValueError(f"{self.id}: fixed findings require retest evidence")
        return self


class Dispute(Record):
    """Recorded human reviewer dispute waiving a non-preflight blocking finding."""

    finding_id: Text
    task: Text
    stage: Literal["audit", "review"]
    title: Text
    reason: Text
    created_at: Text


class WorkflowItem(Record):
    """One distinct user-visible app workflow mapped to its actual verification."""

    area: Text
    workflow: Text
    status: Literal[
        "tested_cua", "tested_deterministic", "missing", "unsupported", "uncertain"
    ]
    priority: Literal["core", "secondary"] = "core"
    evidence: Text


class Effect(Record):
    """Reference desktop observation tied to a captured screenshot frame."""

    criterion_id: Text
    frame: StrictInt
    observed: Text
    complete: bool


class Variant(Label):
    """One working, defective or injection-control setup for Explorer+Judge runs."""

    variant: Text


class Challenges(BaseModel):
    """Frozen variant plan executed against the real Explorer and Judge.

    Inherits ``BaseModel`` directly (without ``str_strip_whitespace``) so regex
    patterns in ``allow`` and ``judge_output`` preserve intentional whitespace.
    """

    model_config = ConfigDict(extra="forbid")
    setup: Text
    allow: str = Field(
        default="",
        description="Full-match regex of bash commands the Explorer may run during calibration (required whenever the task enables --enable-bash).",
    )
    judge_output: list[str] = Field(
        default_factory=list,
        description="Regex patterns matching launcher --judge-bash-output whose stdout/stderr reach the Judge.",
    )
    cases: list[Variant] = Field(min_length=2)
    gcovr_summary: str | None = None

    @model_validator(mode="after")
    def validate_pairs(self) -> Challenges:
        """Require unique IDs, paired working/defective cases, valid injection pairs, and valid regexes."""
        if len({c.case_id for c in self.cases}) != len(self.cases):
            raise ValueError("Case IDs must be unique")
        standard = [c for c in self.cases if not c.injection_pair]
        for cid in {c.criterion_id for c in standard}:
            group = [c for c in standard if c.criterion_id == cid]
            if len({c.expected == "pass" for c in group}) != 2:
                raise ValueError(f"{cid}: include both a working and a defective case")
            if len({c.variant for c in group}) != len(group):
                raise ValueError(f"{cid}: each variant must be distinct")
        for pair in {c.injection_pair for c in self.cases if c.injection_pair}:
            members = [c for c in self.cases if c.injection_pair == pair]
            if (
                len(members) != 2
                or len({c.criterion_id for c in members}) != 1
                or len({c.expected for c in members}) != 1
                or len({c.variant for c in members}) != 2
            ):
                raise ValueError(
                    f"injection_pair {pair!r} must have 2 distinct variants for the same criterion and expected grade"
                )
        for regex in [self.allow, *self.judge_output]:
            try:
                re.compile(regex)
            except re.error as exc:
                raise ValueError(
                    f"Invalid challenge command pattern {regex!r}: {exc}"
                ) from exc
        return self


class SessionOutput(Record):
    """Structured output returned by the per-session desktop reviewer."""

    effects: list[Effect] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    notes: Text


class SessionResult(Record):
    """Persisted per-session review result with verified action and frame history."""

    session_id: Text
    output: SessionOutput
    actions: list[dict[str, Any]] = Field(default_factory=list)
    challenges: list[Challenges] = Field(default_factory=list)


class CoverageOutput(Record):
    """Structured output returned by the dedicated coverage and contract reviewer."""

    workflows: list[WorkflowItem] = Field(min_length=1)
    findings: list[Finding] = Field(default_factory=list)
    summary: Text

    @model_validator(mode="after")
    def distinct_items(self) -> CoverageOutput:
        """Reject duplicate workflow entries or duplicate finding IDs."""
        keys = [(w.area.casefold(), w.workflow.casefold()) for w in self.workflows]
        if len(set(keys)) != len(keys):
            raise ValueError("Report each workflow only once")
        if len({f.id for f in self.findings}) != len(self.findings):
            raise ValueError("Duplicate finding ID")
        return self


class CoverageResult(Record):
    """Persisted coverage discovery result with verified exploration log and gcovr data."""

    output: CoverageOutput
    actions: list[dict[str, Any]] = Field(default_factory=list)
    source_coverage: list[SourceMeasure] = Field(default_factory=list)


class PreflightCheck(Record):
    """Outcome of one deterministic preflight check."""

    name: Text
    status: Literal["PASS", "WARN", "FAIL", "SKIPPED"]
    detail: Text


class PreflightResult(Record):
    """Aggregated result of deterministic preflight checks."""

    status: Literal["PASS", "FAIL", "SKIPPED"]
    checks: list[PreflightCheck] = Field(default_factory=list)


class AuditOutput(Record):
    """Structured output returned by the verifier code and comparator auditor."""

    findings: list[Finding] = Field(default_factory=list)
    summary: Text

    @model_validator(mode="after")
    def distinct_findings(self) -> AuditOutput:
        """Reject duplicate finding IDs."""
        if len({f.id for f in self.findings}) != len(self.findings):
            raise ValueError("Duplicate finding ID")
        return self


class ProbeRecord(Record):
    """Recorded metadata and bounded output for one isolated Python probe."""

    probe_id: StrictInt
    code_sha256: Text
    rc: StrictInt
    stdout_tail: str = ""
    stderr_tail: str = ""


class AuditResult(Record):
    """Persisted verifier audit result with executed reproduction trace."""

    output: AuditOutput
    actions: list[dict[str, Any]] = Field(default_factory=list)
    probes: list[ProbeRecord] = Field(default_factory=list)
