"""Core schemas for TOML CUA rubrics, evidence timelines, verdicts, and reports."""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

SCORE_MAP: dict[str, float] = {"pass": 1.0, "partial": 0.5, "fail": 0.0}
_PARAM_RE = re.compile(r"\{P:([a-zA-Z0-9_]+)\}")
_BROKEN_PARAM_RE = re.compile(r"\{P:(?:[^a-zA-Z0-9_}][^}\n]*|\s*\}|$)")
_ALLOWED_TOML_TOP_KEYS = {"cua", "criterion"}
_ALLOWED_CUA_KEYS = {"description", "max_turns"}
_ALLOWED_CRITERION_KEYS = {
    "id",
    "name",
    "description",
    "type",
    "levels",
    "weight",
    "negate",
}


def _substitute_params(text: str, params: dict[str, Any]) -> str:
    if not text or "{P:" not in text:
        return text

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in params:
            raise ValueError(f"Rubric placeholder {match.group(0)} missing from params")
        return str(params[key])

    return _PARAM_RE.sub(_replace, text)


def status_from_score(score: float) -> Literal["pass", "partial", "fail"]:
    if score >= 1.0 - 1e-9:
        return "pass"
    if score <= 1e-9:
        return "fail"
    return "partial"


class Criterion(BaseModel):
    """One atomic, verifiable criterion evaluated against collected session evidence.

    - `type="binary"` (default): pass (1.0) or fail (0.0).
    - `type="rubric"`: 2–10 ordered level descriptions (worst -> best), normalized to [0, 1].
    - `negate=True`: inverts normalized score (`1 - score`) for undesirable behaviors.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    type: Literal["binary", "rubric"] = "binary"
    levels: list[str] = Field(default_factory=list)
    weight: float = Field(default=1.0, gt=0)
    negate: bool = False

    @model_validator(mode="after")
    def _validate_type_and_levels(self) -> Criterion:
        if self.type == "binary":
            if self.levels:
                raise ValueError(
                    f"Criterion {self.id!r}: 'levels' is only valid when type='rubric'"
                )
        else:
            if not (2 <= len(self.levels) <= 10) or any(
                not lv.strip() for lv in self.levels
            ):
                raise ValueError(
                    f"Criterion {self.id!r}: type='rubric' requires 2 to 10 non-empty 'levels'"
                )
        return self


class SessionSpec(BaseModel):
    """One TOML rubric file = one isolated browser/desktop Explorer session."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    description: str = ""
    max_turns: int = Field(default=30, ge=1)
    criteria: list[Criterion] = Field(min_length=1)


class Rubric(BaseModel):
    """Collection of one or more TOML sessions loaded from a file or directory."""

    model_config = ConfigDict(extra="forbid")

    sessions: list[SessionSpec] = Field(min_length=1)

    @property
    def criteria(self) -> list[Criterion]:
        return [c for session in self.sessions for c in session.criteria]

    @property
    def sha256(self) -> str:
        """Return the 12-character digest of the resolved rubric used in run provenance."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:12]

    @property
    def negated_ids(self) -> frozenset[str]:
        return frozenset(c.id for c in self.criteria if c.negate)

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> Rubric:
        session_ids = [s.id for s in self.sessions]
        if len(session_ids) != len(set(session_ids)):
            raise ValueError("Rubric session ids must be unique")
        criterion_ids = [c.id for c in self.criteria]
        if len(criterion_ids) != len(set(criterion_ids)):
            raise ValueError("Rubric criteria must have unique ids across all sessions")
        return self


def _load_session_toml(
    path: Path, params: dict[str, Any], context: str = ""
) -> SessionSpec:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    unknown_top = set(raw.keys()) - _ALLOWED_TOML_TOP_KEYS
    if unknown_top:
        raise ValueError(
            f"{path.name}: unknown top-level TOML keys: {sorted(unknown_top)}"
        )

    cua_cfg = raw.get("cua", {})
    if not isinstance(cua_cfg, dict):
        raise TypeError(f"{path.name}: [cua] must be a TOML table")
    unknown_cua = set(cua_cfg.keys()) - _ALLOWED_CUA_KEYS
    if unknown_cua:
        raise ValueError(f"{path.name}: unknown keys in [cua]: {sorted(unknown_cua)}")

    raw_criteria = raw.get("criterion")
    if not isinstance(raw_criteria, list) or not raw_criteria:
        raise ValueError(f"{path.name}: must define at least one [[criterion]] entry")

    session_id = path.stem
    criteria: list[Criterion] = []
    for idx, entry in enumerate(raw_criteria, 1):
        if not isinstance(entry, dict):
            raise TypeError(f"{path.name}: [[criterion]] #{idx} must be a TOML table")
        unknown_c = set(entry.keys()) - _ALLOWED_CRITERION_KEYS
        if unknown_c:
            raise ValueError(
                f"{path.name}: unknown keys in [[criterion]] #{idx}: {sorted(unknown_c)}"
            )
        cid = str(entry.get("id") or entry.get("name") or f"{session_id}_{idx}")
        raw_levels = entry.get("levels", [])
        if not isinstance(raw_levels, list):
            raise TypeError(
                f"{path.name}: criterion {cid!r} 'levels' must be a list of strings"
            )
        raw_desc = entry.get("description")
        if not isinstance(raw_desc, str) or not raw_desc.strip():
            raise ValueError(
                f"{path.name}: criterion {cid!r} missing required 'description'"
            )
        criteria.append(
            Criterion(
                id=cid,
                description=_substitute_params(raw_desc, params),
                type=entry.get("type", "binary"),
                levels=[_substitute_params(str(lv), params) for lv in raw_levels],
                weight=float(entry.get("weight", 1.0)),
                negate=bool(entry.get("negate", False)),
            )
        )

    default_turns = len(criteria) * 20 + 4
    max_turns = int(cua_cfg.get("max_turns", default_turns))
    description = _substitute_params(str(cua_cfg.get("description", "")), params)
    if context.strip():
        shared = _substitute_params(context.strip(), params)
        description = f"{shared}\n\n{description.strip()}".strip()
    return SessionSpec(
        id=session_id,
        description=description,
        max_turns=max_turns,
        criteria=criteria,
    )


def load_rubric(
    path: Path, params: dict[str, Any] | None = None, *, context: str = ""
) -> Rubric:
    """Load a TOML rubric from a single `.toml` file or a directory of `.toml` files.

    `context` is shared text put before every session's `[cua] description` (how to start the
    app, what is on screen, rules common to all sessions); `{P:name}` placeholders apply to it too.
    """
    p = params or {}
    if path.is_dir():
        toml_files = sorted(path.glob("*.toml"))
        if not toml_files:
            raise ValueError(f"No .toml rubric files found in {path}")
        return Rubric(sessions=[_load_session_toml(f, p, context) for f in toml_files])
    if path.suffix != ".toml":
        raise ValueError(
            f"Expected a .toml rubric file or directory of .toml files, got {path}"
        )
    return Rubric(sessions=[_load_session_toml(path, p, context)])


def _resolve_toml_files(path: Path) -> list[Path]:
    if path.is_dir():
        files = sorted(path.glob("*.toml"))
        if not files:
            raise ValueError(f"No .toml rubric files found in {path}")
        return files
    if path.suffix != ".toml":
        raise ValueError(
            f"Expected a .toml rubric file or directory of .toml files, got {path}"
        )
    if not path.is_file():
        raise FileNotFoundError(f"Rubric file not found: {path}")
    return [path]


def lint_rubric(
    path: Path,
    *,
    context_path: Path | None = None,
    params: dict[str, Any] | None = None,
) -> tuple[Rubric | None, list[str]]:
    """Statically validate TOML rubric files, schema, and `{P:...}` placeholders.

    When `params` is omitted, valid `{P:name}` tokens are preserved so tasks that
    generate parameters at runtime still lint cleanly.
    """
    errors: list[str] = []
    if context_path is not None and not context_path.is_file():
        return None, [f"Context file not found: {context_path}"]
    context_text = context_path.read_text(encoding="utf-8") if context_path else ""

    try:
        toml_files = _resolve_toml_files(path)
    except (FileNotFoundError, ValueError) as exc:
        return None, [str(exc)]

    texts: list[tuple[Path, str]] = [
        (p, p.read_text(encoding="utf-8")) for p in toml_files
    ]
    if context_path is not None:
        texts.append((context_path, context_text))

    for file_path, text in texts:
        for lineno, line in enumerate(text.splitlines(), 1):
            if _BROKEN_PARAM_RE.search(line):
                errors.append(
                    f"{file_path.name}:{lineno}: malformed placeholder syntax: {line.strip()}"
                )

    if params is not None:
        effective_params = dict(params)
    else:
        names = {name for _, text in texts for name in _PARAM_RE.findall(text)}
        effective_params = {name: f"{{P:{name}}}" for name in names}

    try:
        rubric = load_rubric(path, params=effective_params, context=context_text)
    except (ValueError, TypeError, tomllib.TOMLDecodeError) as exc:
        errors.append(str(exc))
        return None, errors

    return (None, errors) if errors else (rubric, [])


class StepRecord(BaseModel):
    """One claim-free harness step for temporally interleaved multimodal judging."""

    step: int
    tool: str
    summary: str
    screenshot_path: str | None = None
    events: list[str] = Field(default_factory=list)
    criterion_id: str | None = None
    # Captured stdout/stderr of a bash step the task marked as judge-visible (BashPolicy).
    output: str | None = None


class TokenUsage(BaseModel):
    """Normalized LLM token usage recorded from Pydantic AI runs."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


class SessionEvidence(BaseModel):
    """Artifacts collected by a Stage-1 explorer for one session."""

    session_id: str
    criterion_ids: list[str]
    report: str = ""
    timeline: list[StepRecord] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    named_shots: dict[str, list[str]] = Field(default_factory=dict)
    action_log: str = ""
    steps: int = 0
    latency_s: float = 0.0
    hit_turn_limit: bool = False
    model_resolved: str | None = None
    usage: TokenUsage | None = None
    trajectory_path: str | None = None
    artifacts_dir: str | None = None


class CriterionVerdict(BaseModel):
    """Outcome of grading one criterion."""

    criterion_id: str
    status: Literal["pass", "partial", "fail", "error"]
    score: float | None = None
    level: int | None = None
    failure_source: Literal[
        "none", "app_defect", "insufficient_evidence", "infra_error"
    ] = "none"
    weight: float = 1.0
    observed_before: str = ""
    observed_after: str = ""
    persistence_checked: bool = False
    reason: str
    shots_judged: list[str] = Field(default_factory=list)
    steps: int = 0
    latency_s: float = 0.0
    usage: TokenUsage | None = None
    samples: list[float] = Field(default_factory=list)
    agreement: float | None = None
    artifacts_dir: str | None = None
    evidence_reruns: int = 0
    defect_reruns: int = Field(
        default=0,
        description="Re-tests of this criterion after a verdict that showed an app defect.",
    )
    first_failure: str | None = Field(
        default=None,
        description="The reason of the app-defect verdict that a re-test overturned.",
    )
    excluded: bool = False

    @model_validator(mode="after")
    def _fill_score(self) -> CriterionVerdict:
        if self.score is None and self.status != "error":
            self.score = SCORE_MAP[self.status]
        return self


class CuaReport(BaseModel):
    """Aggregated verifier report written to reward-details.json."""

    backend: str
    explorer_model: str
    explorer_model_resolved: str | None = None
    judge_model: str | None = None
    judge_model_resolved: str | None = None
    provenance: dict[str, str] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    verdicts: list[CriterionVerdict]
    sessions: list[SessionEvidence] = Field(default_factory=list)
    unmeasured_error: str | None = None

    @computed_field
    @property
    def has_infra_error(self) -> bool:
        return self.unmeasured_error is not None or any(
            v.status == "error" for v in self.verdicts
        )

    @computed_field
    @property
    def reward(self) -> float:
        measured = [v for v in self.verdicts if not v.excluded]
        if not measured or self.has_infra_error:
            return 0.0
        total_weight = sum(v.weight for v in measured)
        if total_weight <= 0:
            return 0.0
        return (
            sum(
                v.weight * (v.score if v.score is not None else SCORE_MAP[v.status])
                for v in measured
            )
            / total_weight
        )

    @computed_field
    @property
    def all_passed(self) -> bool:
        measured = [v for v in self.verdicts if not v.excluded]
        return bool(measured) and all(v.status == "pass" for v in measured)

    def exclude_unmeasured(
        self, max_weight: float, fail_closed: frozenset[str] = frozenset()
    ) -> None:
        """Leave criteria the explorer never measured out of the reward.

        A criterion whose final verdict is `insufficient_evidence` says nothing about the
        app, so it is marked `excluded` and dropped from both sides of the weighted mean.
        When more than `max_weight` of the rubric weight is unmeasured (or nothing was
        measured), the run has not measured the app: `unmeasured_error` is set and the
        report counts as an infrastructure error.

        Criteria in `fail_closed` (the rubric's negated ones) are never excluded: an
        unverified undesirable behaviour keeps its score of 0.
        """
        if any(v.status == "error" for v in self.verdicts):
            return
        total = sum(v.weight for v in self.verdicts)
        unmeasured = [
            v
            for v in self.verdicts
            if v.failure_source == "insufficient_evidence"
            and v.criterion_id not in fail_closed
        ]
        for v in unmeasured:
            v.excluded = True
        weight = sum(v.weight for v in unmeasured)
        if unmeasured and (weight >= total or weight > max_weight * total + 1e-9):
            ids = ", ".join(v.criterion_id for v in unmeasured)
            self.unmeasured_error = (
                f"{weight:g} of {total:g} rubric weight is unmeasured "
                f"(limit {max_weight:g}): {ids}"
            )
