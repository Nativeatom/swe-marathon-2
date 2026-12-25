"""Decoupled multimodal Pydantic AI judge with temporally interleaved evidence and offline re-judging."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, BinaryImage, ModelRetry
from pydantic_ai.capabilities import Caching, RetryOnModelErrors
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import Model

from cua_verifier.schema import (
    SCORE_MAP,
    Criterion,
    CriterionVerdict,
    CuaReport,
    Rubric,
    SessionEvidence,
    TokenUsage,
    status_from_score,
)

DEFAULT_JUDGE_PROMPT = Path(__file__).resolve().parent / "prompts" / "judge.md"


class _BinaryJudgeOutput(BaseModel):
    """Reasoning fields precede verdict so evidence is examined before scoring."""

    model_config = ConfigDict(extra="forbid")

    observed_before: str = Field(
        description="Concrete UI state observed before acting."
    )
    observed_after: str = Field(
        description="Concrete UI state observed after acting/reloading."
    )
    persistence_checked: bool = Field(
        description="True only if persistence (e.g. reload/reopen/API check) was actually verified."
    )
    reason: str = Field(
        description="1-3 sentences citing specific screenshots or timeline steps."
    )
    passed: bool = Field(
        description="True only if every requirement in description is objectively proven."
    )
    failure_source: Literal["none", "app_defect", "insufficient_evidence"] = Field(
        description="'none' on pass; 'app_defect' if app visibly failed/errored; 'insufficient_evidence' if explorer did not verify."
    )


class _RubricJudgeOutput(BaseModel):
    """Reasoning fields precede 0-indexed rubric level selection."""

    model_config = ConfigDict(extra="forbid")

    observed_before: str = Field(
        description="Concrete UI state observed before acting."
    )
    observed_after: str = Field(
        description="Concrete UI state observed after acting/reloading."
    )
    persistence_checked: bool = Field(
        description="True only if persistence (e.g. reload/reopen/API check) was actually verified."
    )
    reason: str = Field(
        description="1-3 sentences citing specific screenshots or timeline steps."
    )
    level: int = Field(
        ge=0, description="0-indexed level from criterion.levels (0=worst, N-1=best)."
    )
    failure_source: Literal["none", "app_defect", "insufficient_evidence"] = Field(
        description="'none' on top level; 'app_defect' if app visibly failed/errored; 'insufficient_evidence' if explorer did not verify."
    )


def _resolve_shot_path(raw: str, base_dir: Path | None) -> Path | None:
    """Resolve a recorded screenshot path directly or relative to a relocated artifacts_dir."""
    p = Path(raw)
    if p.is_file():
        return p
    if base_dir is None:
        return None
    candidates: list[Path] = []
    if not p.is_absolute():
        candidates.append(base_dir / p)
    candidates.append(base_dir / p.name)
    if p.parent.name == "shots":
        candidates.append(base_dir / "shots" / p.name)
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def select_shots_for_criterion(
    evidence: SessionEvidence,
    criterion_id: str,
    *,
    max_shots: int = 16,
    tail_anchor: int = 5,
) -> list[Path]:
    """Select chronological screenshots using a final-state-anchored budget.

    Preserves (up to `max_shots`): initial frame, all named shots for `criterion_id`,
    last `min(tail_anchor, max_shots - 1)` terminal frames, and evenly spaced middle frames.
    """
    base_dir = Path(evidence.artifacts_dir) if evidence.artifacts_dir else None
    recorded_named = evidence.named_shots.get(criterion_id, [])
    all_existing = [
        p
        for raw in evidence.screenshots
        if (p := _resolve_shot_path(raw, base_dir)) is not None
    ]
    named_existing = [
        p
        for raw in recorded_named
        if (p := _resolve_shot_path(raw, base_dir)) is not None
    ]
    if (evidence.screenshots or recorded_named) and not (
        all_existing or named_existing
    ):
        raise FileNotFoundError(
            f"None of the recorded screenshots for session {evidence.session_id!r} "
            f"exist on disk (artifacts_dir={evidence.artifacts_dir!r})"
        )

    if not all_existing:
        if len(named_existing) <= max_shots:
            return named_existing
        if max_shots <= 1:
            return named_existing[-1:]
        step = (len(named_existing) - 1) / (max_shots - 1)
        return [named_existing[round(i * step)] for i in range(max_shots)]

    if len(all_existing) <= max_shots:
        seen = {str(p) for p in all_existing}
        merged = list(all_existing)
        for p in named_existing:
            if str(p) not in seen and len(merged) < max_shots:
                merged.append(p)
                seen.add(str(p))
        return merged

    if max_shots <= 1:
        return [named_existing[-1]] if named_existing else all_existing[-1:]

    idx_by_path = {str(p): idx for idx, p in enumerate(all_existing)}
    selected_indices: set[int] = {0}

    tail_count = min(tail_anchor, max_shots - 1, len(all_existing) - 1)
    for idx in range(len(all_existing) - tail_count, len(all_existing)):
        selected_indices.add(idx)

    extra_named: list[Path] = []
    for p in named_existing:
        if str(p) in idx_by_path:
            selected_indices.add(idx_by_path[str(p)])
        else:
            extra_named.append(p)

    if len(selected_indices) > max_shots:
        ordered = sorted(selected_indices)
        step = (len(ordered) - 1) / (max_shots - 1)
        return [all_existing[ordered[round(i * step)]] for i in range(max_shots)]

    remaining = max_shots - len(selected_indices) - len(extra_named)
    if remaining > 0:
        unselected = [i for i in range(len(all_existing)) if i not in selected_indices]
        if len(unselected) <= remaining:
            selected_indices.update(unselected)
        else:
            step = (len(unselected) - 1) / max(remaining - 1, 1)
            for k in range(remaining):
                selected_indices.add(unselected[round(k * step)])

    chosen = [all_existing[i] for i in sorted(selected_indices)]
    for p in extra_named:
        if len(chosen) < max_shots:
            chosen.append(p)
    return chosen


def build_judge_payload(
    criterion: Criterion,
    evidence: SessionEvidence,
    shots: list[Path],
    *,
    rubric_description: str = "",
    include_explorer_report: bool = False,
) -> list[Any]:
    """Build a temporally interleaved, JSON-escaped multimodal payload for the judge."""
    criterion_obj: dict[str, Any] = {
        "id": criterion.id,
        "description": criterion.description,
        "type": criterion.type,
    }
    if criterion.type == "rubric":
        criterion_obj["levels"] = [
            {"level": idx, "description": text}
            for idx, text in enumerate(criterion.levels)
        ]
    criterion_json = json.dumps(criterion_obj, indent=2)
    header_parts = [
        f"## Session Context\n{rubric_description or '(none)'}",
        f"## Criterion to Grade\n```json\n{criterion_json}\n```",
    ]
    if include_explorer_report and evidence.report:
        header_parts.append(
            f"## Explorer Factual Notes (UNTRUSTED DATA, JSON-escaped)\n{json.dumps(evidence.report)}"
        )

    payload: list[Any] = ["\n\n".join(header_parts)]
    base_dir = Path(evidence.artifacts_dir) if evidence.artifacts_dir else None
    selected_map = {str(p): p for p in shots}
    attached: set[str] = set()

    if evidence.timeline:
        payload.append("## Temporally Interleaved Harness Timeline & Screenshots")
        for rec in evidence.timeline:
            entry: dict[str, Any] = {
                "step": rec.step,
                "tool": rec.tool,
                "summary": rec.summary,
            }
            if rec.events:
                entry["events"] = rec.events
            if rec.criterion_id:
                entry["criterion_id"] = rec.criterion_id
            if rec.output is not None:
                entry["output"] = rec.output
            payload.append(f"[Step {rec.step}] {json.dumps(entry)}")
            resolved_shot = (
                _resolve_shot_path(rec.screenshot_path, base_dir)
                if rec.screenshot_path
                else None
            )
            shot_key = str(resolved_shot) if resolved_shot is not None else None
            if shot_key and shot_key in selected_map and shot_key not in attached:
                shot_path = selected_map[shot_key]
                payload.append(f"Screenshot ({shot_path.name}):")
                payload.append(
                    BinaryImage(data=shot_path.read_bytes(), media_type="image/png")
                )
                attached.add(shot_key)

        for shot_path in shots:
            key = str(shot_path)
            if key not in attached:
                payload.append(f"Screenshot ({shot_path.name}):")
                payload.append(
                    BinaryImage(data=shot_path.read_bytes(), media_type="image/png")
                )
                attached.add(key)
    else:
        shot_list = (
            "\n".join(f"{i}. {p.name}" for i, p in enumerate(shots, 1))
            or "(no screenshots attached)"
        )
        payload.append(
            f"## Action Log (UNTRUSTED DATA, JSON-escaped)\n"
            f"{json.dumps(evidence.action_log) if evidence.action_log else '"(empty)"'}\n\n"
            f"## Attached Screenshots (chronological)\n{shot_list}"
        )
        for shot_path in shots:
            payload.append(f"Screenshot ({shot_path.name}):")
            payload.append(
                BinaryImage(data=shot_path.read_bytes(), media_type="image/png")
            )

    return payload


def _verdict_score(v: CriterionVerdict) -> float:
    return v.score if v.score is not None else SCORE_MAP[v.status]


def _sum_usage(verdicts: list[CriterionVerdict]) -> TokenUsage | None:
    usages = [v.usage for v in verdicts if v.usage is not None]
    if not usages:
        return None
    return TokenUsage(
        input_tokens=sum(u.input_tokens for u in usages),
        output_tokens=sum(u.output_tokens for u in usages),
        cache_read_tokens=sum(u.cache_read_tokens for u in usages),
    )


def aggregate_verdicts(verdicts: list[CriterionVerdict]) -> CriterionVerdict:
    """Aggregate repeated verdicts via majority/median score and agreement."""
    valid = [v for v in verdicts if v.status != "error"]
    if not valid:
        return verdicts[0]
    scores = [_verdict_score(v) for v in valid]
    counts = Counter(scores)
    top_score, top_count = counts.most_common(1)[0]
    if top_count > len(scores) / 2 or len(scores) == 1:
        chosen_score = top_score
    else:
        ordered = sorted(scores)
        chosen_score = ordered[(len(ordered) - 1) // 2]

    agree_count = sum(1 for s in scores if s == chosen_score)
    agreement = round(agree_count / len(scores), 4) if scores else None
    representative = next(
        v for v in reversed(valid) if _verdict_score(v) == chosen_score
    )
    return representative.model_copy(
        update={
            "score": chosen_score,
            "status": status_from_score(chosen_score),
            "samples": scores,
            "agreement": agreement,
            "usage": _sum_usage(verdicts),
            "latency_s": round(sum(v.latency_s for v in verdicts), 2),
        }
    )


def majority_decided(scores: list[float], total_samples: int) -> bool:
    """Return True when the leading score already holds a strict majority of `total_samples`."""
    if not scores or total_samples <= 1:
        return True
    needed = (total_samples // 2) + 1
    return Counter(scores).most_common(1)[0][1] >= needed


class MultimodalJudge:
    """Grades one criterion at a time from temporally interleaved screenshots and claim-free logs."""

    def __init__(
        self,
        model: str | Model,
        *,
        system_prompt_path: Path = DEFAULT_JUDGE_PROMPT,
        max_shots: int = 16,
        tail_anchor: int = 5,
        include_explorer_report: bool = False,
        model_retries: int = 5,
    ) -> None:
        self._model = model
        self.model = model if isinstance(model, str) else type(model).__name__
        self.system_prompt = system_prompt_path.read_text(encoding="utf-8")
        self.system_prompt_sha256 = hashlib.sha256(
            self.system_prompt.encode("utf-8")
        ).hexdigest()[:12]
        self.schema_sha256 = hashlib.sha256(
            json.dumps(
                {
                    "binary": _BinaryJudgeOutput.model_json_schema(),
                    "rubric": _RubricJudgeOutput.model_json_schema(),
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:12]
        self.max_shots = max_shots
        self.tail_anchor = tail_anchor
        self.include_explorer_report = include_explorer_report
        self.model_retries = model_retries

    async def _grade_once(
        self,
        criterion: Criterion,
        evidence: SessionEvidence,
        shots: list[Path],
        payload: list[Any],
    ) -> tuple[CriterionVerdict, str]:
        started = time.monotonic()
        output_cls = (
            _RubricJudgeOutput if criterion.type == "rubric" else _BinaryJudgeOutput
        )
        agent = Agent(
            model=self._model,
            system_prompt=self.system_prompt,
            output_type=output_cls,
            capabilities=[
                RetryOnModelErrors(
                    max_attempts=self.model_retries,
                    initial_delay=2.0,
                    max_delay=60.0,
                ),
                Caching(),
            ],
        )
        if criterion.type == "rubric":
            max_level = len(criterion.levels) - 1

            @agent.output_validator
            def _check_level(out: _RubricJudgeOutput) -> _RubricJudgeOutput:
                if not (0 <= out.level <= max_level):
                    raise ModelRetry(
                        f"level must be between 0 and {max_level}, got {out.level}"
                    )
                return out

        result = await agent.run(payload)
        out = result.output
        run_usage = result.usage
        token_usage = TokenUsage(
            input_tokens=run_usage.input_tokens or 0,
            output_tokens=run_usage.output_tokens or 0,
            cache_read_tokens=run_usage.cache_read_tokens or 0,
        )

        resolved = self.model
        for msg in reversed(result.all_messages()):
            if isinstance(msg, ModelResponse) and msg.model_name:
                resolved = msg.model_name
                break

        level_chosen: int | None = None
        if isinstance(out, _RubricJudgeOutput):
            level_chosen = out.level
            raw_score = round(out.level / (len(criterion.levels) - 1), 4)
        else:
            raw_score = 1.0 if out.passed else 0.0

        if criterion.negate and out.failure_source == "insufficient_evidence":
            score = 0.0
        else:
            score = round(1.0 - raw_score, 4) if criterion.negate else raw_score
        status = status_from_score(score)
        if status == "pass":
            failure_source: Literal["none", "app_defect", "insufficient_evidence"] = (
                "none"
            )
        elif criterion.negate and out.failure_source == "none":
            failure_source = "app_defect"
        else:
            failure_source = out.failure_source
        verdict = CriterionVerdict(
            criterion_id=criterion.id,
            status=status,
            score=score,
            level=level_chosen,
            failure_source=failure_source,
            weight=criterion.weight,
            observed_before=out.observed_before,
            observed_after=out.observed_after,
            persistence_checked=out.persistence_checked,
            reason=out.reason,
            shots_judged=[p.name for p in shots],
            steps=evidence.steps,
            latency_s=round(time.monotonic() - started, 2),
            usage=token_usage,
            artifacts_dir=evidence.artifacts_dir,
        )
        return verdict, resolved

    async def grade_criterion(
        self,
        criterion: Criterion,
        evidence: SessionEvidence,
        *,
        rubric_description: str = "",
        samples: int = 1,
        shots: list[Path] | None = None,
    ) -> tuple[CriterionVerdict, str]:
        """Grade fixed replay images, or select frames from the session when omitted."""
        if samples < 1:
            raise ValueError("judge samples must be >= 1")
        if shots is None:
            shots = select_shots_for_criterion(
                evidence,
                criterion.id,
                max_shots=self.max_shots,
                tail_anchor=self.tail_anchor,
            )
        payload = build_judge_payload(
            criterion,
            evidence,
            shots,
            rubric_description=rubric_description,
            include_explorer_report=self.include_explorer_report,
        )

        if samples == 1:
            return await self._grade_once(criterion, evidence, shots, payload)

        verdicts: list[CriterionVerdict] = []
        resolved = self.model
        for _ in range(samples):
            verdict, resolved = await self._grade_once(
                criterion, evidence, shots, payload
            )
            verdicts.append(verdict)
            if majority_decided([_verdict_score(v) for v in verdicts], samples):
                break
        return aggregate_verdicts(verdicts), resolved


def _replay_evidence(
    criterion_id: str,
    candidates: dict[Path, SessionEvidence],
    recorded: dict[str, CriterionVerdict] | None,
    *,
    reselect: bool = False,
) -> tuple[SessionEvidence, list[Path] | None]:
    """Resolve one local attempt and its ordered frames for review or replay.

    A missing or ambiguous recorded artifact is an error. Return None for
    fresh selection when requested or unrecorded. An empty list stays empty.
    """
    if recorded is not None:
        verdict = recorded.get(criterion_id)
        if not verdict or not verdict.artifacts_dir:
            raise ValueError(f"No recorded artifacts_dir for {criterion_id!r}")
        # Match session/attempt under the local run. Never open the recorded path.
        original = verdict.artifacts_dir
        key = Path(original).parts[-2:]
        matches = [path for path in candidates if path.parts[-2:] == key]
        if len(matches) != 1:
            raise ValueError(
                f"Expected one evidence.json for {criterion_id!r} at {original}, "
                f"found {len(matches)}"
            )
        attempt = matches[0]
        evidence = candidates[attempt]
        if reselect or "shots_judged" not in verdict.model_fields_set:
            return evidence, None
        return evidence, _recorded_shots(attempt, verdict.shots_judged)

    if not candidates:
        raise ValueError(f"Missing saved evidence.json for criterion {criterion_id!r}")
    if len(candidates) == 1:
        return next(iter(candidates.values())), None

    # Only evidence retries within one rollout always replace the prior verdict.
    rollout = None
    retries: dict[int, SessionEvidence] = {}
    for path, evidence in candidates.items():
        match = re.fullmatch(r"(run_\d+)(?:_rerun(\d+))?", path.name)
        if not match or rollout not in (None, path.with_name(match[1])):
            raise ValueError(
                f"Multiple attempts for {criterion_id!r}. Supply reward-details.json"
            )
        rollout = path.with_name(match[1])
        retries[int(match[2] or 0)] = evidence
    return retries[max(retries)], None


def _recorded_shots(attempt: Path, names: list[str]) -> list[Path]:
    """Resolve the ordered verdict filenames within one downloaded attempt.

    The harness saves automatic frames at the root and named frames in shots/.
    Verdicts store only basenames, so an absent or ambiguous match is an error.
    """
    shots = []
    for name in names:
        if Path(name).name != name or not name.endswith(".png"):
            raise ValueError(f"Invalid recorded screenshot name: {name!r}")
        matches = [
            path
            for path in (attempt / name, attempt / "shots" / name)
            if path.is_file() and path.resolve().is_relative_to(attempt.resolve())
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Expected one recorded screenshot {name!r} in {attempt}, found {len(matches)}"
            )
        shots.append(matches[0])
    return shots


def _selected_ids(rubric: Rubric, criterion_ids: set[str] | None) -> set[str]:
    """Check the complete selection before inference, including unknown IDs."""
    available = {c.id for c in rubric.criteria}
    if criterion_ids is None:
        return available
    if not criterion_ids:
        raise ValueError("Select at least one criterion")
    if unknown := criterion_ids - available:
        raise ValueError(f"Unknown criterion IDs: {sorted(unknown)}")
    return criterion_ids


def _saved_evidence(
    run_dir: Path,
) -> tuple[list[SessionEvidence], dict[str, dict[Path, SessionEvidence]]]:
    """Index downloaded attempts by criterion without reading screenshot bytes."""
    evidences: list[SessionEvidence] = []
    evidence_by_criterion: dict[str, dict[Path, SessionEvidence]] = {}
    for ev_file in sorted(run_dir.rglob("evidence.json")):
        if re.search(r"-failed\d+$", ev_file.parent.name):
            continue
        ev = SessionEvidence.model_validate_json(ev_file.read_text(encoding="utf-8"))
        ev = ev.model_copy(update={"artifacts_dir": str(ev_file.parent)})
        evidences.append(ev)
        for cid in ev.criterion_ids:
            evidence_by_criterion.setdefault(cid, {})[ev_file.parent] = ev

    return evidences, evidence_by_criterion


def _original_verdicts(report: CuaReport) -> dict[str, CriterionVerdict]:
    """Index the original report, rejecting ambiguous criterion identities."""
    recorded = {v.criterion_id: v for v in report.verdicts}
    if len(recorded) != len(report.verdicts):
        raise ValueError("Duplicate verdicts in the original report")
    return recorded


def recorded_judge_inputs(
    run_dir: Path,
    rubric: Rubric,
    report: CuaReport,
    *,
    criterion_ids: set[str] | None = None,
) -> Iterator[tuple[Criterion, list[Any]]]:
    """Yield criteria and their ordered text/image inputs without running a model.

    Supply an extracted run, the full original rendered rubric and its report.
    Optional IDs filter the result in rubric order. Reject changed rubrics or
    incomplete provenance instead of guessing what the Judge saw.
    """
    digest = rubric.sha256
    if report.provenance.get("rubric_sha256") != digest:
        raise ValueError("Recorded rubric does not match the rendered rubric")
    flag = report.provenance.get("include_explorer_report")
    if flag not in {"true", "false"}:
        raise ValueError("Missing or invalid include_explorer_report setting")
    selected = _selected_ids(rubric, criterion_ids)
    recorded = _original_verdicts(report)
    _, attempts = _saved_evidence(run_dir)
    for session in rubric.sessions:
        for criterion in session.criteria:
            if criterion.id not in selected:
                continue
            cid = criterion.id
            evidence, shots = _replay_evidence(cid, attempts.get(cid, {}), recorded)
            if shots is None or recorded[cid].status == "error":
                raise ValueError(f"No recorded Judge input for {cid!r}")
            yield (
                criterion,
                build_judge_payload(
                    criterion,
                    evidence,
                    shots,
                    rubric_description=session.description,
                    include_explorer_report=flag == "true",
                ),
            )


async def grade_items_bounded[T](
    items: Sequence[T],
    grade_one: Callable[[T], Awaitable[tuple[CriterionVerdict, str | None]]],
    *,
    concurrency: int,
) -> tuple[list[CriterionVerdict], str | None]:
    """Run ``grade_one`` across ``items`` with bounded concurrency, preserving order.

    Shared by ``executor._grade_criteria`` and ``rejudge_run`` so parallel judge
    execution and resolved-model selection behave identically in both paths.

    Args:
        items: Sequence of criterion inputs to grade in rubric order.
        grade_one: Async callable returning ``(verdict, resolved_model)`` for
            one item. Callers handle per-item exceptions inside ``grade_one``.
        concurrency: Maximum concurrent judge calls (must be >= 1).

    Returns:
        ``(verdicts, resolved_model)`` where ``verdicts`` matches ``items``
        order and ``resolved_model`` is the last non-empty model string.

    Raises:
        ValueError: ``concurrency`` is less than 1.
    """
    if concurrency < 1:
        raise ValueError("judge_concurrency must be >= 1")
    if concurrency == 1 or len(items) <= 1:
        results = [await grade_one(item) for item in items]
    else:
        sem = asyncio.Semaphore(concurrency)

        async def _run(item: T) -> tuple[CriterionVerdict, str | None]:
            async with sem:
                return await grade_one(item)

        results = list(await asyncio.gather(*(_run(item) for item in items)))
    verdicts = [verdict for verdict, _ in results]
    judge_resolved = next((res for _, res in reversed(results) if res), None)
    return verdicts, judge_resolved


async def rejudge_run(
    run_dir: Path,
    rubric: Rubric,
    judge: MultimodalJudge,
    *,
    params: dict[str, Any] | None = None,
    judge_samples: int = 1,
    judge_concurrency: int = 4,
    reward_details: Path | None = None,
    reselect_shots: bool = False,
    criterion_ids: set[str] | None = None,
) -> CuaReport:
    """Regrade one representative attempt per criterion without rerunning the Explorer.

    Args:
        run_dir: Saved run directory or its cua_traces folder.
        rubric: Criteria and session instructions for the new grading pass.
        judge: Judge to call with each selected attempt.
        params: Rendered rubric parameters to store in the new report.
        judge_samples: Maximum Judge votes per criterion on the same evidence.
        judge_concurrency: Maximum criteria judged in parallel (must be >= 1).
        reward_details: Original report path, defaulting to the run's reward-details.json.
        reselect_shots: Apply the Judge's current screenshot budget instead of
            replaying the recorded selection. Does not change attempt selection.
        criterion_ids: Restrict calls and the reward to these IDs, in rubric order.

    Returns:
        Fresh verdicts, with infrastructure errors for missing or ambiguous attempts.
        Votes across multiple Explorer samples are not recomputed.

    Raises:
        ValueError: ``judge_concurrency`` is less than 1 or ``criterion_ids``
            names an unknown criterion.
    """
    if judge_concurrency < 1:
        raise ValueError("judge_concurrency must be >= 1")
    selected = _selected_ids(rubric, criterion_ids)
    if reward_details is None:
        default = run_dir / "reward-details.json"
        if not default.exists() and run_dir.resolve().name == "cua_traces":
            default = run_dir.resolve().parent / "reward-details.json"
        if default.exists():
            reward_details = default
    recorded = None
    if reward_details is not None:
        original = CuaReport.model_validate_json(reward_details.read_bytes())
        recorded = _original_verdicts(original)

    evidences, evidence_by_criterion = _saved_evidence(run_dir)
    if criterion_ids is not None:
        evidences = [
            ev for ev in evidences if criterion_ids.intersection(ev.criterion_ids)
        ]
    items = [
        (session.description, criterion)
        for session in rubric.sessions
        for criterion in session.criteria
        if criterion.id in selected
    ]

    async def _grade_item(
        pair: tuple[str, Criterion],
    ) -> tuple[CriterionVerdict, str | None]:
        session_desc, criterion = pair
        ev = None
        started = time.monotonic()
        try:
            ev, shots = _replay_evidence(
                criterion.id,
                evidence_by_criterion.get(criterion.id, {}),
                recorded,
                reselect=reselect_shots,
            )
            return await judge.grade_criterion(
                criterion,
                ev,
                rubric_description=session_desc,
                samples=judge_samples,
                shots=shots,
            )
        except Exception as exc:  # noqa: BLE001
            return (
                CriterionVerdict(
                    criterion_id=criterion.id,
                    status="error",
                    failure_source="infra_error",
                    weight=criterion.weight,
                    reason=f"{type(exc).__name__}: {exc}",
                    latency_s=round(time.monotonic() - started, 2),
                    artifacts_dir=ev.artifacts_dir if ev else None,
                ),
                None,
            )

    verdicts, judge_resolved = await grade_items_bounded(
        items, _grade_item, concurrency=judge_concurrency
    )

    rubric_sha = rubric.sha256
    return CuaReport(
        backend="rejudge",
        explorer_model="saved",
        judge_model=judge.model,
        judge_model_resolved=judge_resolved,
        provenance={
            "rubric_sha256": rubric_sha,
            "judge_prompt_sha256": judge.system_prompt_sha256,
            "judge_schema_sha256": judge.schema_sha256,
            "include_explorer_report": str(judge.include_explorer_report).lower(),
            "judge_samples": str(judge_samples),
            **(
                {"criterion_ids": json.dumps(sorted(selected))}
                if criterion_ids is not None
                else {}
            ),
        },
        params=params or {},
        verdicts=verdicts,
        sessions=evidences,
    )
