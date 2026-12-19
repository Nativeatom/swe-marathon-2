"""Check saved CUA verdicts against private labels."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, computed_field, model_validator

from cua_verifier.schema import (
    Criterion,
    CriterionVerdict,
    CuaReport,
    lint_rubric,
    load_rubric,
)

Verdict = Literal["pass", "partial", "fail"]
Nonblank = Annotated[str, Field(pattern=r"\S")]
CaseId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")]


class ControlCase(BaseModel, extra="forbid"):
    """One build or saved submission. Labels stay outside the application and model inputs."""

    id: CaseId
    kind: Literal["reference", "mutant", "stub", "injection", "agent_submission"]
    expected: dict[Nonblank, Verdict] = Field(min_length=1)
    description: Nonblank | None = None
    rubric_sha256: Annotated[str, Field(pattern="^[a-f0-9]{12}$")] | None = None

    @model_validator(mode="after")
    def check_labels(self) -> ControlCase:
        """Reject mislabeled references and mutants before checking any results."""
        all_pass = all(v == "pass" for v in self.expected.values())
        if self.kind == "reference" and not all_pass:
            raise ValueError(f"{self.id}: a reference must expect pass")
        if self.kind == "mutant" and all_pass:
            raise ValueError(f"{self.id}: a mutant needs a non-pass expectation")
        return self


class ControlManifest(BaseModel, extra="forbid"):
    """Versioned expectations for one task. A seed, if set, applies to every case."""

    version: Literal[1]
    task: Nonblank
    seed: int | None = Field(default=None, strict=True)
    cases: list[ControlCase] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_cases(self) -> ControlManifest:
        """Keep case directories distinct on case-insensitive filesystems too."""
        if len({case.id.casefold() for case in self.cases}) != len(self.cases):
            raise ValueError("Duplicate control case ID")
        return self


class Comparison(BaseModel):
    """One expected verdict and the evidence saved by the verifier."""

    criterion_id: str
    expected: Verdict
    actual: CriterionVerdict | None

    @computed_field
    @property
    def outcome(self) -> Literal["match", "mismatch", "unavailable"]:
        """Keep missing or insufficient evidence separate from a grade mismatch."""
        if (
            self.actual is None
            or self.actual.excluded
            or self.actual.failure_source == "insufficient_evidence"
        ):
            return "unavailable"
        return "match" if self.actual.status == self.expected else "mismatch"


class CaseResult(BaseModel):
    """Case provenance and comparisons, or an execution or input error."""

    case_id: str
    kind: str
    details: str
    error: str | None = None
    explorer_model: str | None = None
    judge_model: str | None = None
    provenance: dict[str, str] = Field(default_factory=dict)
    seed: int | str | None = None
    comparisons: list[Comparison] = Field(default_factory=list)


class ValidationReport(BaseModel):
    """QA results for selected controls only. This never changes a task reward."""

    version: Literal[1] = 1
    task: str
    cases: list[CaseResult]

    @computed_field
    @property
    def counts(self) -> dict[str, int]:
        """Count labeled criteria by outcome separately from invalid runs."""
        return dict(
            Counter(row.outcome for case in self.cases for row in case.comparisons)
        )

    @computed_field
    @property
    def exit_code(self) -> int:
        """Return 2 for incomplete results, 1 for discrepancies and 0 for a clean run."""
        counts = self.counts
        if not counts or "unavailable" in counts or any(c.error for c in self.cases):
            return 2
        return 1 if "mismatch" in counts else 0

    @computed_field
    @property
    def passed(self) -> bool:
        """True only if every selected check completed and matched."""
        return self.exit_code == 0


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys instead of silently dropping an expectation."""
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate key in JSON input")
    return data


def _expand_labels(
    case: ControlCase, criteria: dict[str, Criterion]
) -> dict[str, Verdict]:
    """Resolve one control against the supplied rubric.

    Args:
        case: Private expectations with optional wildcard default.
        criteria: Linted definitions by ID, empty only for archived runs.

    Returns:
        Explicit labels in rubric order for wildcards, otherwise the given subset.

    Raises:
        ValueError: Unknown criteria, impossible grades or unpinned historical labels.
    """
    labels = dict(case.expected)
    if not criteria:
        if "*" in labels or not case.rubric_sha256:
            raise ValueError(
                "Provide --rubric or explicit labels and a pinned rubric_sha256"
            )
        return labels
    default = labels.pop("*", None)
    unknown = labels.keys() - criteria.keys()
    if unknown:
        raise ValueError(f"{case.id}: unknown criteria {sorted(unknown)}")
    if default:
        labels = {cid: labels.get(cid, default) for cid in criteria}
    if case.kind == "mutant" and all(v == "pass" for v in labels.values()):
        raise ValueError(f"{case.id}: mutant has no effective negative label")
    for cid, status in labels.items():
        if status == "partial" and len(criteria[cid].levels) < 3:
            raise ValueError(f"{cid} cannot receive partial credit")
    return labels


def _check_report(
    case: ControlCase,
    labels: dict[str, Verdict],
    path: Path,
    seed: int | None,
    rubric: Path | None,
    context: str,
) -> CaseResult:
    """Check an existing run against a resolved rubric or a pinned historical hash.

    Args:
        case: Private case metadata and expectations.
        labels: Criterion expectations after wildcard expansion.
        path: Path to the runner's reward-details.json.
        seed: Required run seed, if specified.
        rubric: TOML file or directory. Omit only with a pinned historical hash.
        context: Raw session context used to compute the runtime rubric digest.

    Returns:
        Comparisons and provenance. Raises ValueError or OSError on unusable reports.
    """
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    report = CuaReport.model_validate(data)
    verdicts = {v.criterion_id: v for v in report.verdicts}
    if len(verdicts) != len(report.verdicts):
        raise ValueError("Duplicate criterion verdicts")
    if (
        data.get("has_infra_error")
        or report.has_infra_error
        or any(v.failure_source == "infra_error" for v in report.verdicts)
    ):
        raise ValueError(
            report.unmeasured_error or "Verifier reported an infrastructure error"
        )
    if seed is not None and report.params.get("seed") != seed:
        raise ValueError(f"Expected seed {seed}, got {report.params.get('seed')}")
    digest = report.provenance.get("rubric_sha256")
    if case.rubric_sha256 and digest != case.rubric_sha256:
        raise ValueError(f"Expected rubric {case.rubric_sha256}, got {digest}")
    if rubric:
        resolved = load_rubric(rubric, params=report.params, context=context)
        expected_hash = resolved.sha256
        if digest != expected_hash:
            raise ValueError(
                f"Expected rubric {expected_hash}, got {digest}. Check version, params and context."
            )
        unknown = verdicts.keys() - {c.id for c in resolved.criteria}
        if unknown:
            raise ValueError(f"Unexpected verdict IDs: {sorted(unknown)}")
    return CaseResult(
        case_id=case.id,
        kind=case.kind,
        details=str(path),
        explorer_model=report.explorer_model_resolved or report.explorer_model,
        judge_model=report.judge_model_resolved or report.judge_model,
        provenance=report.provenance,
        seed=report.params.get("seed"),
        comparisons=[
            Comparison(
                criterion_id=cid,
                expected=status,
                actual=verdicts.get(cid),
            )
            for cid, status in labels.items()
        ],
    )


def validate_controls(
    manifest: Path,
    runs_dir: Path,
    *,
    rubric: Path | None = None,
    context_file: Path | None = None,
    case_ids: list[str] | None = None,
) -> ValidationReport:
    """Compare private expectations with reports from the normal task runner.

    Args:
        manifest: Versioned JSON labels. The manifest never specifies commands.
        runs_dir: Root containing CASE/reward-details.json.
        rubric: Actual session TOML file or directory, required unless every selected case pins a digest.
        context_file: The verifier's shared session context.
        case_ids: Restrict reporting to these cases. Default is all.

    Returns:
        A report containing all selected cases, including any individual failures.

    Raises:
        ValueError: Invalid manifest, labels or options.
        OSError: Cannot read a shared input.
    """
    suite = ControlManifest.model_validate(
        json.loads(manifest.read_bytes(), object_pairs_hook=_unique)
    )
    known = {case.id for case in suite.cases}
    selected = set(case_ids or known)
    if selected - known:
        raise ValueError(f"Unknown cases: {sorted(selected - known)}")
    if context_file and not rubric:
        raise ValueError("--context-file requires --rubric")
    context = context_file.read_text(encoding="utf-8") if context_file else ""
    criteria = {}
    if rubric:
        parsed, errors = lint_rubric(rubric, context_path=context_file)
        if not parsed or errors:
            raise ValueError("; ".join(errors))
        criteria = {c.id: c for c in parsed.criteria}
    results = []
    for case in suite.cases:
        if case.id not in selected:
            continue
        labels = _expand_labels(case, criteria)
        path = runs_dir / case.id / "reward-details.json"
        try:
            results.append(
                _check_report(case, labels, path, suite.seed, rubric, context)
            )
        except (OSError, ValueError, TypeError) as exc:
            results.append(
                CaseResult(
                    case_id=case.id, kind=case.kind, details=str(path), error=str(exc)
                )
            )
    return ValidationReport(task=suite.task, cases=results)
