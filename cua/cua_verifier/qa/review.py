"""Task verifier QA orchestration: preflight, code audit, review, and calibration."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from pydantic_ai.exceptions import AgentRunError, ModelAPIError, UserError

from cua_verifier.qa.agents import (
    AUDIT_INSTRUCTIONS,
    COVERAGE_INSTRUCTIONS,
    SESSION_INSTRUCTIONS,
    audit_verifier,
    discover_coverage,
    load_audit_result,
    load_coverage_result,
    load_session_result,
    missing_challenge_criteria,
    session_complete,
    visit_session,
)
from cua_verifier.qa.challenge import (
    compare_baseline,
    exercise,
    read_controls,
    summarize_calibration,
    task_run_config,
)
from cua_verifier.qa.desktop import (
    digest_paths,
    ensure_desktop_image,
    shared_exec_digest,
    write_snapshot,
)
from cua_verifier.qa.models import (
    AuditResult,
    Challenges,
    CoverageResult,
    Dispute,
    Finding,
    Observation,
    PreflightResult,
    SessionResult,
    WorkflowItem,
)
from cua_verifier.qa.preflight import (
    has_cua_rubric,
    run_preflight,
    validate_task_dir,
    verifier_code_files,
)
from cua_verifier.qa.report import render
from cua_verifier.schema import Rubric, SessionSpec

DISPUTES_FILE = "disputes.json"
TASK_SRC_DIRS = ("tests", "checks", "environment", "solution")
DESKTOP_REQUIRED_ERROR = (
    "Desktop evidence required for full PASS "
    "(pass --reference-image or run --review-only)."
)


@dataclass
class _RunConfig:
    task: Path
    task_name: str
    has_cua: bool
    rubric: Rubric | None
    target_sessions: list[SessionSpec]
    verifier_files: list[str]
    report_dir: Path
    revision: str
    shared_exec_sha: str
    params: dict[str, Any]
    model: str | None
    digest: str | None
    archive_path: Path | None
    cases: Path | None
    supplied_plan: Challenges | None
    baseline: Path | None
    selected: set[str] | None
    mode: Literal["full", "review", "calibrate"]
    run_audit: bool
    run_review: bool
    run_calibration: bool
    skip_reasons: dict[str, str]
    preflight: PreflightResult
    deadline: float
    concurrency: int
    fresh: bool
    prior_raw: dict[str, Any] | None
    earlier_findings: list[Finding]
    disputed_earlier: list[Finding] = field(default_factory=list)
    disputes: dict[str, Dispute] = field(default_factory=dict)


@dataclass
class _ReviewOutputs:
    audit: AuditResult | None = None
    audit_error: str | None = None
    coverage: CoverageResult | None = None
    coverage_error: str | None = None
    sessions: dict[str, SessionResult] = field(default_factory=dict)
    session_dirs: dict[str, Path] = field(default_factory=dict)
    session_errors: dict[str, str] = field(default_factory=dict)
    proposed_plans: dict[str, list[Challenges]] = field(default_factory=dict)


def _short_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:16]


def _make_report(
    *,
    task: str,
    task_kind: Literal["cua", "cli"],
    revision: str,
    mode: str = "full",
    params: dict[str, Any] | None = None,
    model: str | None = None,
    image: str | None = None,
    selected: set[str] | None = None,
    overall: str = "INCOMPLETE",
    manually_verified: bool = False,
    preflight_status: str = "SKIPPED",
    audit_status: str = "SKIPPED",
    review_status: str = "SKIPPED",
    review_mode: str | None = None,
    calibration_status: str = "SKIPPED",
    skip_reasons: dict[str, str] | None = None,
    error: str | None = None,
    lint_error: str | None = None,
    preflight: dict[str, Any] | None = None,
    audit_error: str | None = None,
    audit_summary: str | None = None,
    coverage_error: str | None = None,
    coverage_summary: str | None = None,
    workflows: list[dict[str, Any]] | None = None,
    sessions: list[dict[str, Any]] | None = None,
    source_coverage: list[dict[str, Any]] | None = None,
    findings: list[dict[str, Any]] | None = None,
    disputes: dict[str, dict[str, Any]] | None = None,
    calibration: dict[str, Any] | None = None,
    proposed_challenges: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Construct a schema-complete QA report dictionary."""
    return {
        "task": task,
        "task_kind": task_kind,
        "mode": mode,
        "revision": revision,
        "params": params or {},
        "model": model,
        "image": image,
        "scoped": bool(selected),
        "selected_criteria": sorted(selected) if selected else [],
        "overall": overall,
        "manually_verified": manually_verified,
        "preflight_status": preflight_status,
        "audit_status": audit_status,
        "review_status": review_status,
        "review_mode": review_mode,
        "calibration_status": calibration_status,
        "skip_reasons": skip_reasons or {},
        "error": error,
        "lint_error": lint_error,
        "preflight": preflight or {"status": preflight_status, "checks": []},
        "audit_error": audit_error,
        "audit_summary": audit_summary,
        "coverage_error": coverage_error,
        "coverage_summary": coverage_summary,
        "workflows": workflows or [],
        "sessions": sessions or [],
        "source_coverage": source_coverage or [],
        "findings": findings or [],
        "disputes": disputes or {},
        "calibration": calibration,
        "proposed_challenges": proposed_challenges or {},
    }


def write_report(report_dir: Path, report: dict[str, Any]) -> None:
    """Persist ``report.json`` and rendered ``report.md`` into ``report_dir``."""
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    (report_dir / "report.md").write_text(
        render(report, markdown=True), encoding="utf-8"
    )


def write_blocked_report(
    task: Path,
    report_dir: Path,
    *,
    error: str,
    model: str | None = None,
    selected: set[str] | None = None,
) -> dict[str, Any]:
    """Build a blocked report and update ``report_dir`` when it safely belongs to ``task``."""
    resolved_task = task.resolve()
    report = _make_report(
        task=resolved_task.name,
        task_kind="cua" if has_cua_rubric(resolved_task) else "cli",
        revision="blocked",
        model=model,
        selected=selected,
        overall="INCOMPLETE",
        error=error,
    )
    in_task_src = any(
        report_dir.resolve().is_relative_to((resolved_task / folder).resolve())
        for folder in TASK_SRC_DIRS
    )
    if not in_task_src and report_dir.exists():
        prior_file = report_dir / "report.json"
        can_update = True
        if prior_file.is_file():
            try:
                prior_raw = json.loads(prior_file.read_bytes())
            except (OSError, ValueError):
                prior_raw = None
            if (
                isinstance(prior_raw, dict)
                and prior_raw.get("task") != resolved_task.name
            ):
                can_update = False
            elif isinstance(prior_raw, dict) and isinstance(
                prior_raw.get("findings"), list
            ):
                report["findings"] = [
                    f
                    for f in prior_raw["findings"]
                    if isinstance(f, dict) and f.get("status") == "open"
                ]
        if can_update:
            write_report(report_dir, report)
    return report


def _append_challenge_plans(
    prior: list[Challenges], fresh: list[Challenges]
) -> list[Challenges]:
    """Preserve prior frozen plans and setups, disambiguating duplicate case_ids."""
    plans = list(prior)
    used_ids = {c.case_id for p in plans for c in p.cases}
    for plan in fresh:
        renamed = []
        for case in plan.cases:
            cid = case.case_id
            if cid in used_ids:
                cid = f"{case.criterion_id}/{cid}"
            suffix = 2
            while cid in used_ids:
                cid = f"{case.criterion_id}/{case.case_id}-{suffix}"
                suffix += 1
            used_ids.add(cid)
            renamed.append(case.model_copy(update={"case_id": cid}))
        plans.append(plan.model_copy(update={"cases": renamed}))
    return plans


def _write_json_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def _load_prior_report(report_dir: Path, task_name: str) -> dict[str, Any] | None:
    path = report_dir / "report.json"
    if not path.is_file():
        return None
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict) or raw.get("task") != task_name:
        raise ValueError("Choose a separate --report directory for this task")
    return raw


def _is_audit_finding(item: Finding) -> bool:
    if item.stage == "audit":
        return True
    if item.stage == "review":
        return False
    return item.id.startswith("AUD-")


def _coverage_all_uncertain(workflows: list[Any]) -> bool:
    """True when core workflows (or all listed workflows) are exclusively uncertain."""
    if not workflows:
        return False
    statuses: list[tuple[str, str]] = []
    for item in workflows:
        if isinstance(item, WorkflowItem):
            statuses.append((item.priority, item.status))
        elif isinstance(item, dict):
            statuses.append(
                (str(item.get("priority", "core")), str(item.get("status", "")))
            )
    if not statuses:
        return False
    core = [st for prio, st in statuses if prio == "core"]
    target = core if core else [st for _, st in statuses]
    return bool(target) and all(st == "uncertain" for st in target)


def _dispute_matches(dispute: Dispute, task_name: str, finding: Finding) -> bool:
    """True only when a dispute targets the same task, gate stage, finding ID, and title."""
    finding_stage = "audit" if _is_audit_finding(finding) else "review"
    return (
        dispute.task == task_name
        and dispute.stage == finding_stage
        and dispute.finding_id == finding.id
        and dispute.title == finding.title
    )


def load_disputes(report_dir: Path) -> dict[str, Dispute]:
    """Load recorded finding disputes from report_dir/disputes.json."""
    path = report_dir / DISPUTES_FILE
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError(f"Invalid {DISPUTES_FILE} in {report_dir}: {exc}") from exc
    if not isinstance(raw, dict):
        raise TypeError(
            f"Invalid {DISPUTES_FILE} in {report_dir}: expected JSON object"
        )
    out: dict[str, Dispute] = {}
    for fid, payload in raw.items():
        if not isinstance(payload, dict):
            raise TypeError(f"Invalid dispute entry {fid!r} in {path}")
        dispute = Dispute.model_validate(payload)
        if dispute.finding_id != fid:
            raise ValueError(
                f"Dispute key {fid!r} does not match finding_id {dispute.finding_id!r}"
            )
        out[fid] = dispute
    return out


def save_disputes(report_dir: Path, disputes: dict[str, Dispute]) -> None:
    """Persist or clear report_dir/disputes.json."""
    path = report_dir / DISPUTES_FILE
    if not disputes:
        path.unlink(missing_ok=True)
        return
    report_dir.mkdir(parents=True, exist_ok=True)
    payload = {fid: disputes[fid].model_dump() for fid in sorted(disputes)}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def apply_disputes(
    report: dict[str, Any], disputes: dict[str, Dispute]
) -> dict[str, Any]:
    """Recompute audit, review, and overall status after applying recorded disputes.

    Preflight, calibration, and INCOMPLETE gates are never waived into PASS.
    """
    updated = dict(report)
    task_name = str(updated.get("task") or "")
    findings = [
        Finding.model_validate(f)
        for f in updated.get("findings", [])
        if isinstance(f, dict)
    ]
    active_disputes = {
        f.id: disputes[f.id]
        for f in findings
        if f.status == "open"
        and f.severity == "must_fix"
        and f.id in disputes
        and _dispute_matches(disputes[f.id], task_name, f)
    }
    updated["disputes"] = {
        fid: active_disputes[fid].model_dump() for fid in sorted(active_disputes)
    }

    preflight_status = updated.get("preflight_status", "SKIPPED")
    audit_status = updated.get("audit_status", "SKIPPED")
    review_status = updated.get("review_status", "SKIPPED")
    calibration_status = updated.get("calibration_status", "SKIPPED")

    if audit_status in ("FAIL", "PASS"):
        open_audit = [
            f
            for f in findings
            if _is_audit_finding(f)
            and f.status == "open"
            and f.severity == "must_fix"
            and f.id not in active_disputes
        ]
        if updated.get("audit_error") is not None:
            audit_status = "INCOMPLETE"
        elif open_audit:
            audit_status = "FAIL"
        else:
            audit_status = "PASS"

    if review_status in ("FAIL", "PASS"):
        open_review = [
            f
            for f in findings
            if not _is_audit_finding(f)
            and f.status == "open"
            and f.severity == "must_fix"
            and f.id not in active_disputes
        ]
        if updated.get("lint_error") or open_review:
            review_status = "FAIL"
        else:
            coverage_incomplete = (
                bool(updated.get("coverage_error"))
                or _coverage_all_uncertain(updated.get("workflows") or [])
                or (
                    not (updated.get("scoped") and updated.get("image"))
                    and updated.get("coverage_summary") is None
                    and not updated.get("workflows")
                )
            )
            sessions = updated.get("sessions") or []
            sessions_incomplete = (
                updated.get("task_kind") == "cua"
                and bool(updated.get("image"))
                and (
                    not sessions
                    or any(
                        s.get("missing") or s.get("evidence") is None for s in sessions
                    )
                )
            )
            review_status = (
                "INCOMPLETE" if (coverage_incomplete or sessions_incomplete) else "PASS"
            )

    updated["audit_status"] = audit_status
    updated["review_status"] = review_status

    if updated.get("revision") == "blocked":
        overall = "INCOMPLETE"
    else:
        active = [
            s
            for s in (preflight_status, audit_status, review_status, calibration_status)
            if s != "SKIPPED"
        ]
        mode = updated.get("mode")
        full_run = (
            mode == "full"
            if mode is not None
            else (review_status != "SKIPPED" and calibration_status != "SKIPPED")
        )
        missing_desktop = (
            full_run
            and updated.get("task_kind") == "cua"
            and updated.get("image") is None
        )
        if "FAIL" in active:
            overall = "FAIL"
        elif active and all(s == "PASS" for s in active) and not missing_desktop:
            overall = "PASS"
        else:
            overall = "INCOMPLETE"
        if (
            missing_desktop
            and overall == "INCOMPLETE"
            and all(s == "PASS" for s in active)
        ):
            updated["error"] = DESKTOP_REQUIRED_ERROR
        elif updated.get("error") == DESKTOP_REQUIRED_ERROR and overall != "INCOMPLETE":
            updated["error"] = None

    effective_disputes = [
        f
        for f in findings
        if f.id in active_disputes
        and (
            (_is_audit_finding(f) and audit_status != "SKIPPED")
            or (not _is_audit_finding(f) and review_status != "SKIPPED")
        )
    ]
    updated["overall"] = overall
    updated["manually_verified"] = bool(effective_disputes and overall == "PASS")
    return updated


def dispute_finding(
    report_dir: Path,
    finding_id: str,
    *,
    reason: str | None = None,
    withdraw: bool = False,
) -> dict[str, Any]:
    """Record or withdraw a dispute on one open must_fix finding and rewrite reports."""
    report_file = report_dir / "report.json"
    if not report_file.is_file():
        raise ValueError(f"No report.json found in {report_dir}")
    try:
        report = json.loads(report_file.read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read {report_file}: {exc}") from exc
    if not isinstance(report, dict):
        raise TypeError(f"Invalid report format in {report_file}")

    disputes = load_disputes(report_dir)
    if withdraw:
        if finding_id not in disputes:
            raise ValueError(f"No dispute recorded for {finding_id!r} in {report_dir}")
        del disputes[finding_id]
    else:
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ValueError("Provide a non-empty --reason when disputing a finding")
        if finding_id.upper() in ("PREFLIGHT", "INJECTION"):
            raise ValueError(f"{finding_id} failures cannot be disputed")
        matches = [
            f
            for f in report.get("findings", [])
            if isinstance(f, dict) and f.get("id") == finding_id
        ]
        if not matches:
            raise ValueError(
                f"Finding {finding_id!r} not found in {report_file} "
                "(preflight and calibration failures cannot be disputed)"
            )
        target = Finding.model_validate(matches[0])
        if target.status != "open":
            raise ValueError(
                f"Finding {finding_id!r} is already {target.status}; "
                "only open must_fix findings can be disputed"
            )
        if target.severity != "must_fix":
            raise ValueError(
                f"Finding {finding_id!r} is a non-blocking warning; "
                "only must_fix findings can be disputed"
            )
        gate_status = (
            report.get("audit_status", "SKIPPED")
            if _is_audit_finding(target)
            else report.get("review_status", "SKIPPED")
        )
        if gate_status == "SKIPPED":
            raise ValueError(
                f"Finding {finding_id!r} belongs to a SKIPPED gate in {report_file}; "
                "dispute it on a report where that gate ran"
            )
        task_name = str(report.get("task") or "").strip()
        if not task_name:
            raise ValueError(f"Missing task name in {report_file}")
        disputes[finding_id] = Dispute(
            finding_id=finding_id,
            task=task_name,
            stage="audit" if _is_audit_finding(target) else "review",
            title=target.title,
            reason=clean_reason,
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )

    save_disputes(report_dir, disputes)
    updated = apply_disputes(report, disputes)
    write_report(report_dir, updated)
    return updated


def _namespace_findings(
    items: list[Finding],
    *,
    stage: Literal["audit", "review"],
    prefix: str,
    known_ids: set[str],
    reserved_ids: set[str] | frozenset[str] = frozenset(),
) -> list[Finding]:
    """Namespace newly emitted findings by owning stage/source so IDs never collide across stages."""
    out: list[Finding] = []
    for item in items:
        fid = item.id
        needs_prefix = fid in reserved_ids or (
            (fid not in known_ids and not fid.startswith(prefix))
            if stage == "audit"
            else (fid.startswith("AUD-") or (fid not in known_ids and "/" not in fid))
        )
        if needs_prefix:
            fid = f"{prefix}{fid}"
        while fid in reserved_ids:
            fid = f"{prefix}{fid}"
        out.append(item.model_copy(update={"id": fid, "stage": stage}))
    return out


def _combine_gate_findings(
    audit_findings: list[Finding], review_findings: list[Finding]
) -> list[Finding]:
    """Combine separately merged audit and review findings while guaranteeing disjoint IDs."""
    audit_ids = {f.id for f in audit_findings}
    disjoint_review: list[Finding] = []
    for item in review_findings:
        fid = item.id
        while fid in audit_ids:
            fid = f"review/{fid}"
        disjoint_review.append(
            item if fid == item.id else item.model_copy(update={"id": fid})
        )
    return sorted(
        [*audit_findings, *disjoint_review],
        key=lambda f: (f.status == "fixed", f.severity != "must_fix", f.id),
    )


def _merge_findings(earlier: list[Finding], fresh: list[Finding]) -> list[Finding]:
    """Merge findings while preserving stronger severity (must_fix > warning) and open blockers."""
    merged: dict[str, Finding] = {}
    for item in fresh:
        prev = merged.get(item.id)
        if prev is None:
            merged[item.id] = item
            continue
        if prev.status == "open" and item.status == "fixed":
            continue
        if prev.severity == "must_fix" and item.severity == "warning":
            continue
        merged[item.id] = item
    for old in earlier:
        if old.severity != "must_fix":
            continue
        if old.id not in merged:
            merged[old.id] = old
        elif merged[old.id].severity == "warning" and (
            not merged[old.id].retest
            or (_is_audit_finding(old) and not merged[old.id].repro_probes)
        ):
            # Never allow downgrading an existing must_fix without retest (and probe proof for audit findings).
            merged[old.id] = merged[old.id].model_copy(update={"severity": "must_fix"})
    return sorted(
        merged.values(),
        key=lambda f: (f.status == "fixed", f.severity != "must_fix", f.id),
    )


def _enforce_workflow_findings(
    workflows: list[WorkflowItem], findings: list[Finding]
) -> list[Finding]:
    """Guarantee missing core workflows and unsupported demands block PASS; missing secondary stays a warning."""
    out = list(findings)
    for idx, item in enumerate(workflows, 1):
        if item.status not in ("missing", "unsupported"):
            continue
        is_missing = item.status == "missing"
        area = "coverage" if is_missing else "alignment"
        severity = (
            "warning" if is_missing and item.priority == "secondary" else "must_fix"
        )
        already_covered = any(
            f.status == "open"
            and (f.severity == "must_fix" or f.severity == severity)
            and f.area == area
            and item.workflow.casefold() in f"{f.title} {f.evidence}".casefold()
            for f in out
        )
        if already_covered:
            continue
        out.append(
            Finding(
                id=f"coverage/{'missing' if is_missing else 'unsupported'}-{idx}",
                area=area,
                severity=severity,
                title=(
                    f"Missing check for {item.workflow}"
                    if is_missing
                    else f"Unsupported graded demand: {item.workflow}"
                ),
                evidence=f"{item.area}: {item.evidence}",
                fix=(
                    "Add a CUA criterion or deterministic test verifying this workflow."
                    if is_missing
                    else "Document this requirement in instruction.md or remove the check."
                ),
                stage="review",
            )
        )
    return _merge_findings([], out)


def _summarize_sessions(
    cfg: _RunConfig, outputs: _ReviewOutputs
) -> list[dict[str, Any]]:
    rows = []
    for session in cfg.target_sessions:
        item = outputs.sessions.get(session.id)
        s_dir = outputs.session_dirs.get(session.id)
        cids = [c.id for c in session.criteria]
        done = (
            {e.criterion_id for e in item.output.effects if e.complete}
            if item
            else set()
        )
        missing = [cid for cid in cids if cid not in done]
        rel = (
            str(s_dir.relative_to(cfg.report_dir)) if s_dir and s_dir.exists() else None
        )
        rows.append(
            {
                "id": session.id,
                "total": len(cids),
                "exercised": len(cids) - len(missing),
                "missing": missing,
                "evidence": f"{rel}/visit.json" if item and rel else None,
                "log": f"{rel}/attempt.jsonl"
                if s_dir and (s_dir / "attempt.jsonl").is_file() and rel
                else None,
                "detail": outputs.session_errors.get(session.id)
                or (item.output.notes if item else "Not run"),
                "effects": [
                    {
                        **e.model_dump(),
                        "file": f"{rel}/{item.actions[e.frame - 1]['file']}"
                        if rel
                        else None,
                    }
                    for e in item.output.effects
                ]
                if item
                else [],
            }
        )
    return rows


def _format_agent_error(
    exc: Exception, *, subject: str, actor: str, timeout_hint: str
) -> str:
    """Format model, timeout, agent, and runtime failures into a consistent message."""
    if isinstance(exc, (UserError, ModelAPIError)):
        return f"{actor} unavailable ({type(exc).__name__}). Check model and login."
    if isinstance(exc, TimeoutError):
        return f"{subject} timed out. {timeout_hint}"
    if isinstance(exc, AgentRunError):
        return f"{subject} stopped: {type(exc).__name__}"
    return str(exc)


async def _run_audit_and_review(cfg: _RunConfig) -> _ReviewOutputs:
    """Run verifier code audit, coverage discovery, and reference desktop sessions in parallel."""
    if not cfg.model:
        raise ValueError("Provide --model (or TASK_QA_MODEL) to run QA review")

    outputs = _ReviewOutputs()
    total_left = max(1, int(cfg.deadline - time.monotonic()))
    review_seconds = (
        total_left
        if not cfg.run_calibration or not cfg.digest
        else min(total_left, max(15, int(total_left * 0.6)))
    )
    review_deadline = time.monotonic() + review_seconds
    earlier_review = [f for f in cfg.earlier_findings if not _is_audit_finding(f)]
    earlier_audit = [f for f in cfg.earlier_findings if _is_audit_finding(f)]
    shared_ctx = {
        "previous_findings": [f.model_dump() for f in earlier_review],
        "previous_coverage_summary": (cfg.prior_raw or {}).get("coverage_summary"),
    }
    audit_prompt_hash = _short_hash(AUDIT_INSTRUCTIONS)
    cov_prompt = _short_hash(COVERAGE_INSTRUCTIONS)
    ses_prompt = _short_hash(SESSION_INSTRUCTIONS)

    async def run_audit_job() -> None:
        assert cfg.model is not None
        audit_key = _short_hash(
            {
                "image": cfg.digest or "default-python",
                "revision": cfg.revision,
                "model": cfg.model,
                "prompt": audit_prompt_hash,
            }
        )
        audit_dir = cfg.report_dir / "audit" / audit_key
        audit_file = audit_dir / "audit.json"
        if not cfg.fresh and (cached := load_audit_result(audit_file)) is not None:
            outputs.audit = cached
            return
        budget = max(1, int(review_deadline - time.monotonic()))
        print(f"Verifier audit · {budget}s", file=sys.stderr)
        audit_ctx = {
            "prior_findings": [
                f.model_dump()
                for f in earlier_audit
                if not cfg.fresh or f.severity == "must_fix"
            ],
            "verifier_files": cfg.verifier_files,
        }
        try:
            result = await audit_verifier(
                cfg.model,
                cfg.task,
                audit_dir,
                audit_ctx,
                budget,
                image=cfg.digest,
            )
        except (
            UserError,
            ModelAPIError,
            TimeoutError,
            AgentRunError,
            RuntimeError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            outputs.audit_error = _format_agent_error(
                exc,
                subject="Verifier audit",
                actor="Auditor",
                timeout_hint="Rerun with more --minutes.",
            )
        else:
            outputs.audit = result
            _write_json_atomic(audit_file, result.model_dump_json(indent=2))

    async def run_coverage_job() -> None:
        assert cfg.model is not None
        cov_key = _short_hash(
            {
                "image": cfg.digest or "static",
                "revision": cfg.revision,
                "rubric_sha": cfg.rubric.sha256 if cfg.rubric else "cli-only",
                "model": cfg.model,
                "prompt": cov_prompt,
            }
        )
        cov_dir = cfg.report_dir / "coverage" / cov_key
        cov_file = cov_dir / "coverage.json"
        if not cfg.fresh and (cached := load_coverage_result(cov_file)) is not None:
            outputs.coverage = cached
            return
        budget = max(1, int(review_deadline - time.monotonic()))
        print(
            f"Coverage discovery · {'desktop' if cfg.digest else 'static'} · {budget}s",
            file=sys.stderr,
        )
        try:
            result = await discover_coverage(
                cfg.model,
                cfg.task,
                cov_dir,
                shared_ctx,
                budget,
                archive_path=cfg.archive_path,
                digest=cfg.digest,
            )
        except (
            UserError,
            ModelAPIError,
            TimeoutError,
            AgentRunError,
            RuntimeError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            outputs.coverage_error = _format_agent_error(
                exc,
                subject="Coverage discovery",
                actor="Reviewer",
                timeout_hint="Rerun with more --minutes.",
            )
        else:
            outputs.coverage = result
            _write_json_atomic(cov_file, result.model_dump_json(indent=2))

    require_bash = task_run_config(cfg.task).enable_bash
    sem = asyncio.Semaphore(max(1, cfg.concurrency))

    async def run_session_job(index: int, session: SessionSpec) -> None:
        assert (
            cfg.archive_path is not None
            and cfg.digest is not None
            and cfg.model is not None
        )
        s_key = _short_hash(
            {
                "image": cfg.digest,
                "shared_exec_sha": cfg.shared_exec_sha,
                "session_sha": Rubric(sessions=[session]).sha256,
                "params": cfg.params,
                "model": cfg.model,
                "prompt": ses_prompt,
            }
        )
        s_dir = cfg.report_dir / "sessions" / f"{index:02d}-{s_key}"
        s_file = s_dir / "visit.json"
        outputs.session_dirs[session.id] = s_dir
        need_challenges = cfg.run_calibration and cfg.supplied_plan is None
        prior = None if cfg.fresh else load_session_result(s_file)
        prior_plans_for_session = prior.challenges if prior else []
        missing_ch = (
            missing_challenge_criteria(session, prior_plans_for_session)
            if need_challenges
            else []
        )
        if prior is not None:
            outputs.sessions[session.id] = prior
            if prior.challenges:
                outputs.proposed_plans[session.id] = list(prior.challenges)
            if session_complete(session, prior, need_challenges=need_challenges):
                return

        async with sem:
            left = int(review_deadline - time.monotonic())
            if left < 15:
                outputs.session_errors[session.id] = "Waiting for review budget"
                return
            share = (left * max(1, cfg.concurrency)) // max(1, len(cfg.target_sessions))
            per_session = max(15, min(left, max(240, share)))
            print(
                f"Reference session {index}/{len(cfg.target_sessions)} · {session.id} · {per_session}s",
                file=sys.stderr,
            )
            ctx = {
                **shared_ctx,
                "previous_notes": prior.output.notes if prior else None,
                "missing_challenge_criteria": missing_ch,
                "existing_challenges": (
                    [p.model_dump() for p in prior_plans_for_session]
                    if prior_plans_for_session
                    else None
                ),
            }
            try:
                result = await visit_session(
                    cfg.model,
                    session,
                    cfg.archive_path,
                    cfg.digest,
                    s_dir,
                    ctx,
                    per_session,
                    allow_propose=need_challenges and bool(missing_ch),
                    require_bash=require_bash,
                )
            except (
                UserError,
                ModelAPIError,
                TimeoutError,
                AgentRunError,
                RuntimeError,
                OSError,
                subprocess.SubprocessError,
            ) as exc:
                outputs.session_errors[session.id] = _format_agent_error(
                    exc,
                    subject="Session",
                    actor="Reviewer",
                    timeout_hint="See attempt.jsonl and rerun to resume.",
                )
                return
            merged_plans = _append_challenge_plans(
                prior_plans_for_session, result.challenges
            )
            if merged_plans:
                result = result.model_copy(update={"challenges": merged_plans})
                outputs.proposed_plans[session.id] = merged_plans
            outputs.sessions[session.id] = result
            _write_json_atomic(s_file, result.model_dump_json(indent=2))

    jobs = []
    if cfg.run_audit:
        jobs.append(run_audit_job())
    if cfg.run_review:
        if not (cfg.selected and cfg.digest):
            jobs.append(run_coverage_job())
        if cfg.has_cua and cfg.digest:
            jobs.extend(
                run_session_job(i, s) for i, s in enumerate(cfg.target_sessions, 1)
            )
    if jobs:
        await asyncio.gather(*jobs)
    return outputs


async def _run_calibration(
    cfg: _RunConfig, proposed_plans: dict[str, list[Challenges]]
) -> tuple[list[Observation], str | None]:
    """Score saved controls or execute working/defective/injection variants in parallel."""
    rows: list[Observation] = []
    errors: list[str] = []
    if cfg.rubric is None:
        return rows, None
    if cfg.cases is not None:
        try:
            rows.extend(
                read_controls(cfg.task, cfg.cases, expected_params=cfg.params or None)
            )
        except (OSError, ValueError) as exc:
            errors.append(str(exc))

    plans = (
        [cfg.supplied_plan]
        if cfg.supplied_plan is not None
        else []
        if cfg.cases is not None
        else [
            plan for s in cfg.target_sessions for plan in proposed_plans.get(s.id, [])
        ]
    )
    if cfg.selected:
        filtered: list[Challenges] = []
        for plan in plans:
            scoped_cases = [c for c in plan.cases if c.criterion_id in cfg.selected]
            if scoped_cases:
                filtered.append(plan.model_copy(update={"cases": scoped_cases}))
        plans = filtered
    if not plans:
        return rows, ("; ".join(errors) if errors else None)
    if not cfg.digest or cfg.archive_path is None:
        return rows, "Running challenge variants requires --reference-image"
    if not cfg.model:
        return rows, "Running challenge variants requires --model"

    cal_sem = asyncio.Semaphore(max(1, cfg.concurrency))
    run_cfg = task_run_config(cfg.task)

    async def run_plan(plan: Challenges) -> tuple[list[Observation], str | None]:
        assert (
            cfg.rubric is not None
            and cfg.archive_path is not None
            and cfg.digest is not None
            and cfg.model is not None
        )
        try:
            batch = await exercise(
                plan,
                cfg.rubric,
                cfg.archive_path,
                cfg.digest,
                cfg.shared_exec_sha,
                cfg.model,
                cfg.report_dir,
                cfg.deadline,
                cfg.params,
                concurrency=cfg.concurrency,
                semaphore=cal_sem,
                fresh=cfg.fresh,
                run_config=run_cfg,
            )
            return batch, None
        except ValueError as exc:
            return [], str(exc)

    for batch, plan_error in await asyncio.gather(*(run_plan(p) for p in plans)):
        rows.extend(batch)
        if plan_error is not None:
            errors.append(plan_error)
    return rows, ("; ".join(dict.fromkeys(errors)) if errors else None)


def _build_report(
    cfg: _RunConfig,
    outputs: _ReviewOutputs,
    cal_rows: list[Observation],
    cal_error: str | None,
) -> dict[str, Any]:
    """Merge preflight, audit, review, and calibration results into one QA report."""
    earlier_audit = [f for f in cfg.earlier_findings if _is_audit_finding(f)]
    earlier_review = [f for f in cfg.earlier_findings if not _is_audit_finding(f)]
    disputed_audit = [f for f in cfg.disputed_earlier if _is_audit_finding(f)]
    disputed_review = [f for f in cfg.disputed_earlier if not _is_audit_finding(f)]
    known_audit_ids = {f.id for f in earlier_audit + disputed_audit}
    known_review_ids = {f.id for f in earlier_review + disputed_review}

    fresh_audit = (
        _namespace_findings(
            outputs.audit.output.findings,
            stage="audit",
            prefix="AUD-",
            known_ids=known_audit_ids,
            reserved_ids=known_review_ids,
        )
        if outputs.audit
        else []
    )
    audit_findings = _merge_findings(earlier_audit + disputed_audit, fresh_audit)
    all_audit_ids = {f.id for f in audit_findings}

    fresh_review: list[Finding] = []
    if outputs.coverage:
        fresh_review.extend(
            _namespace_findings(
                outputs.coverage.output.findings,
                stage="review",
                prefix="coverage/",
                known_ids=known_review_ids,
                reserved_ids=all_audit_ids,
            )
        )
    for sid, item in outputs.sessions.items():
        fresh_review.extend(
            _namespace_findings(
                item.output.findings,
                stage="review",
                prefix=f"{sid}/",
                known_ids=known_review_ids,
                reserved_ids=all_audit_ids,
            )
        )
    review_findings = _merge_findings(earlier_review + disputed_review, fresh_review)
    workflows = outputs.coverage.output.workflows if outputs.coverage else []
    if workflows:
        review_findings = _enforce_workflow_findings(workflows, review_findings)

    findings = _combine_gate_findings(audit_findings, review_findings)
    sessions_summary = (
        _summarize_sessions(cfg, outputs) if cfg.run_review and cfg.has_cua else []
    )
    source_coverage = [
        m.model_dump()
        for m in (
            (outputs.coverage.source_coverage if outputs.coverage else [])
            + [m for row in cal_rows for m in row.source]
        )
    ]

    preflight_status = cfg.preflight.status

    audit_error = outputs.audit_error
    if (
        cfg.run_audit
        and audit_error is None
        and outputs.audit is not None
        and not outputs.audit.probes
    ):
        audit_error = (
            "Verifier audit executed zero run_python probes against verifier code."
        )
    open_audit_must_fix = [
        f for f in audit_findings if f.status == "open" and f.severity == "must_fix"
    ]
    if not cfg.run_audit:
        audit_status = "SKIPPED"
    elif audit_error is not None or outputs.audit is None:
        audit_status = "INCOMPLETE"
    elif open_audit_must_fix:
        audit_status = "FAIL"
    else:
        audit_status = "PASS"

    coverage_error = outputs.coverage_error
    if cfg.run_review and coverage_error is None and _coverage_all_uncertain(workflows):
        coverage_error = "Coverage discovery resolved zero tested workflows (all core scope uncertain)."
    open_review_must_fix = [
        f for f in review_findings if f.status == "open" and f.severity == "must_fix"
    ]
    if not cfg.run_review:
        review_status = "SKIPPED"
    elif open_review_must_fix:
        review_status = "FAIL"
    elif (
        (not (cfg.selected and cfg.digest) and outputs.coverage is None)
        or coverage_error is not None
        or (
            cfg.has_cua
            and cfg.digest
            and any(s["missing"] or s["evidence"] is None for s in sessions_summary)
        )
    ):
        review_status = "INCOMPLETE"
    else:
        review_status = "PASS"

    calibration_summary: dict[str, Any] | None = None
    if not cfg.run_calibration and not cal_rows and cal_error is None:
        calibration_status = "SKIPPED"
    elif cal_error is not None:
        calibration_status = "INCOMPLETE"
        calibration_summary = {"status": "INCOMPLETE", "error": cal_error, "cases": []}
    elif cfg.rubric is None:
        calibration_status = "SKIPPED"
    elif not cal_rows:
        calibration_status = "INCOMPLETE"
        calibration_summary = summarize_calibration(cfg.rubric, [], cfg.selected)
    else:
        try:
            calibration_summary = summarize_calibration(
                cfg.rubric, cal_rows, cfg.selected
            )
            if cfg.baseline is not None:
                calibration_summary["before"] = compare_baseline(
                    cfg.baseline, calibration_summary, cfg.rubric, cfg.task_name
                )
            calibration_status = calibration_summary["status"]
        except (OSError, TypeError, ValueError) as exc:
            calibration_status = "INCOMPLETE"
            calibration_summary = {
                "status": "INCOMPLETE",
                "error": str(exc),
                "cases": [],
            }

    report = _make_report(
        task=cfg.task_name,
        task_kind="cua" if cfg.has_cua else "cli",
        mode=cfg.mode,
        revision=cfg.revision,
        params=cfg.params,
        model=cfg.model,
        image=cfg.digest,
        selected=cfg.selected,
        preflight_status=preflight_status,
        audit_status=audit_status,
        review_status=review_status,
        review_mode=(
            None if not cfg.run_review else ("desktop" if cfg.digest else "static")
        ),
        calibration_status=calibration_status,
        skip_reasons=cfg.skip_reasons,
        preflight=cfg.preflight.model_dump(),
        audit_error=audit_error,
        audit_summary=outputs.audit.output.summary if outputs.audit else None,
        coverage_error=coverage_error,
        coverage_summary=(
            outputs.coverage.output.summary if outputs.coverage else None
        ),
        workflows=[w.model_dump() for w in workflows],
        sessions=sessions_summary,
        source_coverage=source_coverage,
        findings=[f.model_dump() for f in findings],
        calibration=calibration_summary,
        proposed_challenges={
            k: [p.model_dump() for p in plans]
            for k, plans in outputs.proposed_plans.items()
        },
    )
    return apply_disputes(report, cfg.disputes)


async def run_qa(
    task: Path,
    rubric: Rubric | None,
    report_dir: Path,
    *,
    lint_error: str | None = None,
    model: str | None = None,
    image: str | None = None,
    params: dict[str, Any] | None = None,
    cases: Path | None = None,
    challenges_path: Path | None = None,
    baseline: Path | None = None,
    selected: set[str] | None = None,
    preflight_only: bool = False,
    review_only: bool = False,
    calibrate_only: bool = False,
    minutes: int = 30,
    concurrency: int = 3,
    fresh: bool = False,
) -> dict[str, Any]:
    """Run task verifier QA (preflight, verifier audit, review, and calibration)."""
    task = task.resolve()
    if (path_error := validate_task_dir(task)) is not None:
        raise ValueError(path_error)
    task_name = task.name
    if any(
        report_dir.resolve().is_relative_to((task / folder).resolve())
        for folder in TASK_SRC_DIRS
    ):
        raise ValueError(
            "Choose a report directory outside tests, checks, environment and solution"
        )
    disputes = load_disputes(report_dir) if report_dir.exists() else {}
    prior_raw = (
        _load_prior_report(report_dir, task_name) if report_dir.exists() else None
    )
    all_earlier_open = [
        Finding.model_validate(f)
        for f in (prior_raw or {}).get("findings", [])
        if isinstance(f, dict) and f.get("status") == "open"
    ]
    verifier_files = [p.relative_to(task).as_posix() for p in verifier_code_files(task)]
    has_verifier = bool(verifier_files)
    run_audit = (
        (not preflight_only) and (not calibrate_only) and has_verifier and not selected
    )
    run_review = (not preflight_only) and (not calibrate_only)
    earlier_findings = [
        f
        for f in all_earlier_open
        if not (f.id in disputes and _dispute_matches(disputes[f.id], task_name, f))
    ]
    disputed_earlier = [
        f
        for f in all_earlier_open
        if f.severity == "must_fix"
        and f.id in disputes
        and _dispute_matches(disputes[f.id], task_name, f)
        and (
            not fresh
            or (_is_audit_finding(f) and not run_audit)
            or (not _is_audit_finding(f) and not run_review)
        )
    ]
    prior_plans: dict[str, list[Challenges]] = {
        sid: [Challenges.model_validate(p) for p in raw_plans if isinstance(p, dict)]
        for sid, raw_plans in (prior_raw or {}).get("proposed_challenges", {}).items()
        if isinstance(raw_plans, list)
    }

    has_cua = rubric is not None or lint_error is not None or has_cua_rubric(task)
    if calibrate_only:
        preflight = PreflightResult(status="SKIPPED", checks=[])
    else:
        preflight, rubric, lint_error = await asyncio.to_thread(
            run_preflight,
            task,
            params=params,
            rubric=rubric,
            lint_error=lint_error,
            image=image,
            ignore_paths=(report_dir,),
        )
    report_dir.mkdir(parents=True, exist_ok=True)
    task_kind: Literal["cua", "cli"] = "cua" if has_cua else "cli"
    mode_name = (
        "preflight"
        if preflight_only
        else "calibrate"
        if calibrate_only
        else "review"
        if review_only
        else "full"
    )

    def _early_report(
        *,
        overall: str,
        revision: str,
        audit_status: str = "SKIPPED",
        review_status: str = "SKIPPED",
        review_mode: str | None = None,
        calibration_status: str = "SKIPPED",
        skip_reasons: dict[str, str] | None = None,
        error: str | None = None,
        lint_err: str | None = None,
    ) -> dict[str, Any]:
        return _make_report(
            task=task_name,
            task_kind=task_kind,
            mode=mode_name,
            revision=revision,
            params=params,
            model=model,
            selected=selected,
            overall=overall,
            preflight_status=preflight.status,
            audit_status=audit_status,
            review_status=review_status,
            review_mode=review_mode,
            calibration_status=calibration_status,
            skip_reasons=skip_reasons,
            error=error,
            lint_error=lint_err,
            preflight=preflight.model_dump(),
            findings=[f.model_dump() for f in (earlier_findings + disputed_earlier)],
            disputes={
                f.id: disputes[f.id].model_dump()
                for f in disputed_earlier
                if f.id in disputes
            },
            proposed_challenges={
                k: [p.model_dump() for p in plans] for k, plans in prior_plans.items()
            },
        )

    revision_error: str | None = None
    try:
        revision = digest_paths(task)
    except (OSError, ValueError) as exc:
        revision_error = str(exc)
        revision = "invalid" if (has_cua and rubric is None) else "blocked"

    if preflight_only:
        skip_reasons = {
            "audit": "--preflight-only",
            "review": "--preflight-only",
            "calibration": "no CUA rubric" if not has_cua else "--preflight-only",
        }
        if revision_error is not None:
            return _early_report(
                overall="INCOMPLETE",
                revision="blocked",
                skip_reasons=skip_reasons,
                error=revision_error,
                lint_err=lint_error,
            )
        pre_overall = (
            "INCOMPLETE" if preflight.status == "SKIPPED" else preflight.status
        )
        pre_error = (
            "All preflight checks were skipped; nothing verified."
            if preflight.status == "SKIPPED"
            else None
        )
        return _early_report(
            overall=pre_overall,
            revision=revision,
            skip_reasons=skip_reasons,
            error=pre_error,
            lint_err=lint_error,
        )

    if has_cua and rubric is None:
        return _early_report(
            overall="FAIL",
            revision="invalid",
            review_status="FAIL",
            skip_reasons={"audit": "invalid rubric", "calibration": "invalid rubric"},
            lint_err=lint_error or "Invalid rubric",
        )

    run_calibration = not review_only and (
        has_cua or cases is not None or challenges_path is not None
    )
    skip_reasons = {}
    if calibrate_only:
        skip_reasons["preflight"] = "--calibrate-only"
    if not run_audit:
        skip_reasons["audit"] = (
            "--calibrate-only"
            if calibrate_only
            else "scoped to --criterion"
            if selected
            else "no verifier code"
        )
    if not run_review:
        skip_reasons["review"] = "--calibrate-only"
    if not run_calibration:
        skip_reasons["calibration"] = (
            "no CUA rubric" if not has_cua else "--review-only"
        )

    def _blocked_report(message: str, *, rev: str = "blocked") -> dict[str, Any]:
        return _early_report(
            overall="INCOMPLETE",
            revision=rev,
            audit_status="INCOMPLETE" if run_audit else "SKIPPED",
            review_status="INCOMPLETE" if run_review else "SKIPPED",
            review_mode=(
                None if not run_review else ("desktop" if image else "static")
            ),
            calibration_status="INCOMPLETE" if run_calibration else "SKIPPED",
            skip_reasons=skip_reasons,
            error=message,
        )

    if not has_cua and (
        calibrate_only or selected or cases is not None or challenges_path is not None
    ):
        return _blocked_report(
            "Task has no CUA rubric under tests/cua/ (CLI-only task)"
        )

    if (
        rubric is not None
        and selected
        and (unknown := selected - {c.id for c in rubric.criteria})
    ):
        return _blocked_report(f"Unknown criteria: {sorted(unknown)}")

    target_sessions = (
        [
            (
                s.model_copy(
                    update={"criteria": [c for c in s.criteria if c.id in selected]}
                )
                if selected
                else s
            )
            for s in rubric.sessions
            if not selected or any(c.id in selected for c in s.criteria)
        ]
        if rubric is not None
        else []
    )
    if (
        run_calibration
        and cases is None
        and (image is not None or challenges_path is not None)
    ):
        unrendered = [s.id for s in target_sessions if "{P:" in s.model_dump_json()]
        if unrendered:
            shown = ", ".join(unrendered[:6])
            more = f" (+{len(unrendered) - 6} more)" if len(unrendered) > 6 else ""
            return _blocked_report(
                f"Sessions need rendered parameters (pass --params JSON_OR_FILE or use --review-only): {shown}{more}"
            )

    if revision_error is not None:
        return _blocked_report(revision_error)

    try:
        supplied_plan = (
            Challenges.model_validate_json(challenges_path.read_bytes())
            if challenges_path
            else None
        )
        if (run_audit or run_review) and not model:
            raise ValueError("Provide --model (or TASK_QA_MODEL) to run QA review")
        digest = ensure_desktop_image(image) if image else None
    except (OSError, ValueError) as exc:
        return _blocked_report(str(exc))

    run_mode: Literal["full", "review", "calibrate"] = (
        "calibrate" if calibrate_only else "review" if review_only else "full"
    )
    with TemporaryDirectory(prefix="cua-qa-snap-") as snap_dir:
        archive_path = (
            write_snapshot(task, Path(snap_dir) / "task.tar") if digest else None
        )
        cfg = _RunConfig(
            task=task,
            task_name=task_name,
            has_cua=has_cua,
            rubric=rubric,
            target_sessions=target_sessions,
            verifier_files=verifier_files,
            report_dir=report_dir,
            revision=revision,
            shared_exec_sha=shared_exec_digest(task),
            params=params or {},
            model=model,
            digest=digest,
            archive_path=archive_path,
            cases=cases,
            supplied_plan=supplied_plan,
            baseline=baseline,
            selected=selected,
            mode=run_mode,
            run_audit=run_audit,
            run_review=run_review,
            run_calibration=run_calibration,
            skip_reasons=skip_reasons,
            preflight=preflight,
            deadline=time.monotonic() + minutes * 60,
            concurrency=concurrency,
            fresh=fresh,
            prior_raw=prior_raw,
            earlier_findings=earlier_findings,
            disputed_earlier=disputed_earlier,
            disputes=disputes,
        )
        reuse_plans = (
            not fresh
            and prior_raw is not None
            and prior_raw.get("revision") == revision
            and (prior_raw.get("params") or {}) == cfg.params
            and prior_raw.get("image") == digest
        )
        outputs = (
            _ReviewOutputs(proposed_plans=dict(prior_plans) if reuse_plans else {})
            if not (run_audit or run_review)
            else await _run_audit_and_review(cfg)
        )
        cal_rows, cal_error = (
            ([], None)
            if not run_calibration
            else await _run_calibration(cfg, outputs.proposed_plans)
        )
    return _build_report(cfg, outputs, cal_rows, cal_error)
