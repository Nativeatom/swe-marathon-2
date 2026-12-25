"""Unified CUA execution loop with transient infra retries, majority sampling, and reward outputs."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import ssl
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx

from cua_verifier.explorer import CuaExplorer
from cua_verifier.judge import (
    MultimodalJudge,
    aggregate_verdicts,
    grade_items_bounded,
    majority_decided,
)
from cua_verifier.schema import (
    Criterion,
    CriterionVerdict,
    CuaReport,
    Rubric,
    SessionEvidence,
)
from cua_verifier.session import SessionDeadError
from cua_verifier.target import AppTarget

_TRANSIENT_MARKERS = (
    "RateLimitError",
    "rate_limit",
    "InternalServerError",
    "ServiceUnavailable",
    "APIConnectionError",
    "ModelRateLimitError",
    "ModelUnavailableError",
    "ModelServerError",
    "ModelConnectionError",
    "ModelEmptyResponseError",
    "overloaded",
    "Overloaded",
    "Server disconnected",
    "Connection reset",
    "SSLError",
    "TLSV1",
    "EOF occurred in violation of protocol",
    "ConnectError",
    "RemoteProtocolError",
    "ReadError",
    "WriteError",
)
_TRANSIENT_STATUS_RE = re.compile(r"(?<!:)\b(?:429|502|503|529)\b")
_RATE_LIMIT_MARKERS = ("RateLimitError", "ModelRateLimitError", "rate_limit")
_RATE_LIMIT_STATUS_RE = re.compile(r"(?<!:)\b429\b")
_NON_RETRYABLE_TYPES = (
    ValueError,
    TypeError,
    KeyError,
    FileNotFoundError,
    PermissionError,
)


class CuaInfraError(RuntimeError):
    """Raised when one or more criteria failed due to verifier/infra error (not app failure)."""


@dataclass(frozen=True)
class RetryPolicy:
    """In-verifier retry policy for transient API/infra errors (missing rewards are not retried externally)."""

    infra_retries: int = 3
    rate_limit_backoff_s: float = 60.0
    transient_backoff_s: float = 15.0

    def is_transient(self, exc: Exception) -> bool:
        """Return True when ``exc`` or a linked cause represents a retryable transient failure.

        Inspects the full ``__cause__``/``__context__`` chain first so non-retryable
        errors (such as TLS certificate verification failures wrapped inside
        ``httpx.ConnectError``) are never retried.
        """
        chain: list[BaseException] = []
        seen: set[int] = set()
        cur: BaseException | None = exc
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            chain.append(cur)
            cur = cur.__cause__ or cur.__context__
        for item in chain:
            if isinstance(item, (*_NON_RETRYABLE_TYPES, ssl.SSLCertVerificationError)):
                return False
            if "CERTIFICATE_VERIFY_FAILED" in str(item):
                return False
        for item in chain:
            if isinstance(
                item,
                (TimeoutError, SessionDeadError, ssl.SSLError, httpx.TransportError),
            ):
                return True
            text = f"{type(item).__name__}: {item}"
            if any(marker in text for marker in _TRANSIENT_MARKERS) or bool(
                _TRANSIENT_STATUS_RE.search(text)
            ):
                return True
        return False

    def delay_for(self, exc: Exception, attempt: int) -> float:
        text = f"{type(exc).__name__}: {exc}"
        is_rl = any(m in text for m in _RATE_LIMIT_MARKERS) or bool(
            _RATE_LIMIT_STATUS_RE.search(text)
        )
        base = self.rate_limit_backoff_s if is_rl else self.transient_backoff_s
        return base * attempt


@dataclass(frozen=True)
class Policy:
    """Execution controls for run_cua().

    - `samples`: number of full rollouts per session (with early stop once a majority is reached).
    - `judge_samples`: number of judge calls per criterion on each rollout (cheap judge-only voting).
    - `evidence_reruns`: extra explorer sessions for criteria judged `insufficient_evidence`
      (the explorer did not show the state; nothing is known about the app). Each rerun covers
      only those criteria and its verdicts replace the earlier ones.
    - `defect_reruns`: extra explorer sessions for criteria judged a shown `app_defect`. Each
      covers only those criteria, after a reset. A criterion keeps its failure unless a rerun
      shows it working, in which case the rerun's verdict replaces it: one slip of the explorer
      (a click that did not land, a tooltip that did not appear) cannot fail a criterion, and a
      defect that reproduces still does. Negated criteria are never re-tested.
    - `unmeasured`: what a criterion still `insufficient_evidence` after the reruns does to the
      reward: `fail` scores it as judged; `exclude` leaves it out of the weighted mean, and more
      than `max_unmeasured_weight` of the rubric weight left out is an infrastructure error.
    - `judge_concurrency`: maximum criteria judged concurrently per rollout (default 4, >= 1).
    """

    samples: int = 1
    judge_samples: int = 1
    timeout_s: float = 900.0
    on_turn_limit: Literal["error", "judge"] = "judge"
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    evidence_reruns: int = 0
    defect_reruns: int = 0
    unmeasured: Literal["fail", "exclude"] = "fail"
    max_unmeasured_weight: float = 0.15
    judge_concurrency: int = 4

    def __post_init__(self) -> None:
        if self.samples < 1:
            raise ValueError("Policy.samples must be >= 1")
        if self.judge_samples < 1:
            raise ValueError("Policy.judge_samples must be >= 1")
        if self.judge_concurrency < 1:
            raise ValueError("Policy.judge_concurrency must be >= 1")
        if self.evidence_reruns < 0:
            raise ValueError("Policy.evidence_reruns must be >= 0")
        if self.defect_reruns < 0:
            raise ValueError("Policy.defect_reruns must be >= 0")
        if not 0.0 <= self.max_unmeasured_weight <= 1.0:
            raise ValueError("Policy.max_unmeasured_weight must be between 0 and 1")


def _archive_failed_dir(target_dir: Path, attempt: int) -> None:
    if not target_dir.exists():
        return
    archive = target_dir.with_name(f"{target_dir.name}-failed{attempt}")
    if archive.exists():
        shutil.rmtree(archive, ignore_errors=True)
    target_dir.rename(archive)


async def _with_infra_retries(
    fn: Any,
    *,
    work_dir: Path,
    retry_policy: RetryPolicy,
    timeout_s: float,
) -> Any:
    total_attempts = 1 + max(0, retry_policy.infra_retries)
    for attempt in range(1, total_attempts + 1):
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            return await asyncio.wait_for(fn(work_dir), timeout=timeout_s)
        except Exception as exc:
            if attempt >= total_attempts or not retry_policy.is_transient(exc):
                raise
            _archive_failed_dir(work_dir, attempt)
            delay = retry_policy.delay_for(exc, attempt)
            if delay > 0:
                await asyncio.sleep(delay)
    raise AssertionError("unreachable")


def _error_verdict(
    criterion: Criterion, exc: Exception, started: float, art_dir: Path
) -> CriterionVerdict:
    return CriterionVerdict(
        criterion_id=criterion.id,
        status="error",
        failure_source="infra_error",
        weight=criterion.weight,
        reason=f"{type(exc).__name__}: {exc}",
        latency_s=round(time.monotonic() - started, 2),
        artifacts_dir=str(art_dir),
    )


async def _grade_criteria(
    criteria: list[Criterion],
    evidence: SessionEvidence,
    judge: MultimodalJudge,
    *,
    rubric_description: str,
    session_dir: Path,
    policy: Policy,
) -> tuple[list[CriterionVerdict], str | None]:
    """Grade all criteria in one rollout with bounded concurrency, preserving rubric order.

    Per-criterion exceptions are converted into ``status="error"`` verdicts so
    a single failure does not discard sibling verdicts.
    """

    async def _grade_one(criterion: Criterion) -> tuple[CriterionVerdict, str | None]:
        c_started = time.monotonic()
        try:
            return await judge.grade_criterion(
                criterion,
                evidence,
                rubric_description=rubric_description,
                samples=policy.judge_samples,
            )
        except Exception as exc:  # noqa: BLE001
            return _error_verdict(criterion, exc, c_started, session_dir), None

    return await grade_items_bounded(
        criteria, _grade_one, concurrency=policy.judge_concurrency
    )


async def _run_explorer_session_once(
    target: AppTarget,
    explorer: CuaExplorer,
    judge: MultimodalJudge,
    session_id: str,
    criteria: list[Criterion],
    max_turns: int,
    rubric_description: str,
    session_dir: Path,
    policy: Policy,
) -> tuple[SessionEvidence | None, list[CriterionVerdict], str | None]:
    started = time.monotonic()

    async def _explore(work_dir: Path) -> SessionEvidence:
        await target.reset()
        return await explorer.explore_session(
            target,
            session_id,
            criteria,
            max_turns=max_turns,
            artifacts_dir=work_dir,
            rubric_description=rubric_description,
        )

    try:
        evidence: SessionEvidence = await _with_infra_retries(
            _explore,
            work_dir=session_dir,
            retry_policy=policy.retry,
            timeout_s=policy.timeout_s,
        )
    except Exception as exc:  # noqa: BLE001
        return (
            None,
            [_error_verdict(c, exc, started, session_dir) for c in criteria],
            None,
        )

    if evidence.hit_turn_limit and policy.on_turn_limit == "error":
        exc = RuntimeError(
            f"Explorer hit max_turns={max_turns} on session {session_id!r} without completing"
        )
        return (
            evidence,
            [_error_verdict(c, exc, started, session_dir) for c in criteria],
            None,
        )

    verdicts, judge_resolved = await _grade_criteria(
        criteria,
        evidence,
        judge,
        rubric_description=rubric_description,
        session_dir=session_dir,
        policy=policy,
    )
    return evidence, verdicts, judge_resolved


async def _run_explorer_session(
    target: AppTarget,
    explorer: CuaExplorer,
    judge: MultimodalJudge,
    session_id: str,
    criteria: list[Criterion],
    max_turns: int,
    rubric_description: str,
    session_dir: Path,
    policy: Policy,
) -> tuple[list[SessionEvidence], list[CriterionVerdict], str | None]:
    """One rollout of a session, then reruns for criteria the explorer left unmeasured.

    A rerun is a new explorer session (after a reset) over only the criteria whose verdict
    is `insufficient_evidence`; its verdicts replace theirs.

    With `policy.defect_reruns`, criteria whose verdict shows an app defect are then re-tested
    the same way. Such a verdict is replaced only by a rerun verdict with a higher score; a
    rerun that shows the defect again, or shows nothing, leaves the failure in place.
    """
    ev, verdicts, judge_resolved = await _run_explorer_session_once(
        target,
        explorer,
        judge,
        session_id,
        criteria,
        max_turns,
        rubric_description,
        session_dir,
        policy,
    )
    evidences = [ev] if ev is not None else []
    for rerun in range(1, policy.evidence_reruns + 1):
        if any(v.status == "error" for v in verdicts):
            break
        redo_ids = {
            v.criterion_id
            for v in verdicts
            if v.failure_source == "insufficient_evidence"
        }
        if not redo_ids:
            break
        ev, again, j_res = await _run_explorer_session_once(
            target,
            explorer,
            judge,
            session_id,
            [c for c in criteria if c.id in redo_ids],
            max_turns,
            rubric_description,
            session_dir.with_name(f"{session_dir.name}_rerun{rerun}"),
            policy,
        )
        if ev is not None:
            evidences.append(ev)
        judge_resolved = j_res or judge_resolved
        replaced = {
            v.criterion_id: v.model_copy(update={"evidence_reruns": rerun})
            for v in again
        }
        verdicts = [replaced.get(v.criterion_id, v) for v in verdicts]

    retestable = {c.id for c in criteria if not c.negate}
    for rerun in range(1, policy.defect_reruns + 1):
        if any(v.status == "error" for v in verdicts):
            break
        redo_ids = {
            v.criterion_id
            for v in verdicts
            if v.failure_source == "app_defect" and v.criterion_id in retestable
        }
        if not redo_ids:
            break
        ev, again, j_res = await _run_explorer_session_once(
            target,
            explorer,
            judge,
            session_id,
            [c for c in criteria if c.id in redo_ids],
            max_turns,
            rubric_description,
            session_dir.with_name(f"{session_dir.name}_defect{rerun}"),
            policy,
        )
        if ev is not None:
            evidences.append(ev)
        judge_resolved = j_res or judge_resolved
        second = {v.criterion_id: v for v in again}
        merged: list[CriterionVerdict] = []
        for v in verdicts:
            new = second.get(v.criterion_id)
            if new is None:
                merged.append(v)
            elif new.status == "error":
                merged.append(new)
            elif (new.score or 0.0) > (v.score or 0.0):
                merged.append(
                    new.model_copy(
                        update={
                            "defect_reruns": rerun,
                            "evidence_reruns": v.evidence_reruns,
                            "first_failure": v.reason,
                        }
                    )
                )
            else:
                merged.append(v.model_copy(update={"defect_reruns": rerun}))
        verdicts = merged
    return evidences, verdicts, judge_resolved


def _optional_logfire_span(trace_name: str | None) -> Any:
    if not trace_name:
        return nullcontext()
    try:
        import logfire  # type: ignore[import-not-found]

        logfire.configure(send_to_logfire="if-token-present", console=False)
        logfire.instrument_pydantic_ai()
        return logfire.span(trace_name)
    except Exception:  # noqa: BLE001
        return nullcontext()


async def run_cua(
    target: AppTarget,
    rubric: Rubric,
    out_dir: Path,
    *,
    explorer: CuaExplorer,
    judge: MultimodalJudge,
    policy: Policy | None = None,
    params: dict[str, Any] | None = None,
    trace_name: str | None = None,
) -> CuaReport:
    """Run all rubric sessions using the Explorer -> Judge pipeline."""
    cfg = policy or Policy()
    traces_dir = out_dir / "cua_traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    rubric_sha = rubric.sha256

    all_verdicts: list[CriterionVerdict] = []
    all_sessions: list[SessionEvidence] = []
    explorer_resolved: str | None = None
    judge_resolved: str | None = None

    with _optional_logfire_span(trace_name):
        for session in rubric.sessions:
            s_root = traces_dir / session.id
            if cfg.samples == 1:
                evs, verdicts, j_res = await _run_explorer_session(
                    target,
                    explorer,
                    judge,
                    session.id,
                    session.criteria,
                    session.max_turns,
                    session.description,
                    s_root / "run_1",
                    cfg,
                )
                for ev in evs:
                    all_sessions.append(ev)
                    explorer_resolved = ev.model_resolved or explorer_resolved
                judge_resolved = j_res or judge_resolved
                all_verdicts.extend(verdicts)
                continue

            per_criterion_votes: dict[str, list[CriterionVerdict]] = {
                c.id: [] for c in session.criteria
            }
            hard_error: list[CriterionVerdict] | None = None
            for run_idx in range(1, cfg.samples + 1):
                evs, verdicts, j_res = await _run_explorer_session(
                    target,
                    explorer,
                    judge,
                    session.id,
                    session.criteria,
                    session.max_turns,
                    session.description,
                    s_root / f"run_{run_idx}",
                    cfg,
                )
                for ev in evs:
                    all_sessions.append(ev)
                    explorer_resolved = ev.model_resolved or explorer_resolved
                judge_resolved = j_res or judge_resolved
                if any(v.status == "error" for v in verdicts):
                    hard_error = verdicts
                    break
                for v in verdicts:
                    per_criterion_votes[v.criterion_id].append(v)
                if all(
                    majority_decided(
                        [x.score if x.score is not None else 0.0 for x in votes],
                        cfg.samples,
                    )
                    for votes in per_criterion_votes.values()
                ):
                    break

            if hard_error is not None:
                all_verdicts.extend(hard_error)
            else:
                for c in session.criteria:
                    all_verdicts.append(aggregate_verdicts(per_criterion_votes[c.id]))

        report = CuaReport(
            backend=explorer.name,
            explorer_model=explorer.model,
            explorer_model_resolved=explorer_resolved,
            judge_model=judge.model,
            judge_model_resolved=judge_resolved,
            provenance={
                "rubric_sha256": rubric_sha,
                "explorer_prompt_sha256": explorer.system_prompt_sha256,
                "judge_prompt_sha256": judge.system_prompt_sha256,
                "judge_schema_sha256": judge.schema_sha256,
                "include_explorer_report": str(judge.include_explorer_report).lower(),
                "samples": str(cfg.samples),
                "judge_samples": str(cfg.judge_samples),
                "evidence_reruns": str(cfg.evidence_reruns),
                "defect_reruns": str(cfg.defect_reruns),
                "unmeasured": cfg.unmeasured,
                "max_unmeasured_weight": str(cfg.max_unmeasured_weight),
            },
            params=params or {},
            verdicts=all_verdicts,
            sessions=all_sessions,
        )
        if cfg.unmeasured == "exclude":
            report.exclude_unmeasured(cfg.max_unmeasured_weight, rubric.negated_ids)
        return report


def write_reward_outputs(
    report: CuaReport,
    verifier_dir: Path,
    *,
    scoring: Literal["weighted_mean", "all_or_nothing"] = "weighted_mean",
    write_reward_txt: bool = False,
) -> float:
    """Persist reward-details.json and reward.json, or invalidate reward on infra errors."""
    verifier_dir.mkdir(parents=True, exist_ok=True)
    (verifier_dir / "reward-details.json").write_text(
        report.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )

    reward_json = verifier_dir / "reward.json"
    reward_txt = verifier_dir / "reward.txt"

    if report.has_infra_error:
        reward_json.unlink(missing_ok=True)
        reward_txt.unlink(missing_ok=True)
        errors = [
            {"criterion_id": v.criterion_id, "reason": v.reason}
            for v in report.verdicts
            if v.status == "error"
        ]
        if report.unmeasured_error is not None:
            errors.append({"criterion_id": None, "reason": report.unmeasured_error})
        (verifier_dir / "cua_error.json").write_text(
            json.dumps({"error": "cua_infra_error", "details": errors}, indent=2)
            + "\n",
            encoding="utf-8",
        )
        raise CuaInfraError(
            f"CUA verifier infrastructure error on {len(errors)} criterion(s): {errors}"
        )

    (verifier_dir / "cua_error.json").unlink(missing_ok=True)
    reward = (
        (1.0 if report.all_passed else 0.0)
        if scoring == "all_or_nothing"
        else round(report.reward, 6)
    )
    reward_json.write_text(
        json.dumps({"reward": reward}, indent=2) + "\n", encoding="utf-8"
    )
    if write_reward_txt:
        reward_txt.write_text(f"{reward}\n", encoding="utf-8")
    return reward
