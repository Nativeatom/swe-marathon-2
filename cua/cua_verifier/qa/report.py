"""Render the task verifier QA report for terminal output and report.md."""

from __future__ import annotations

from collections import Counter
from textwrap import shorten, wrap
from typing import Any


def _clean(value: object) -> str:
    """Keep untrusted evidence on one line without terminal escapes or Markdown breaks."""
    plain = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())
    return plain.replace("<", "‹").replace("[", "(").replace("]", ")").replace("|", "¦")


def _score_rows(data: dict[str, Any]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for label, err, ok in (
        ("False positives (valid rejected)", "fp", "tn"),
        ("False negatives (defect accepted)", "fn", "tp"),
    ):
        total = data[err] + data[ok]
        rows.append((label, f"{data[err]}/{total}" if total else "unmeasured"))
    for label, key in (
        ("Precision", "precision"),
        ("Recall", "recall"),
        ("F1", "f1"),
        ("Exact grade accuracy", "status_accuracy"),
    ):
        val = data[key]
        rows.append((label, f"{val:.3f}" if val is not None else "unmeasured"))
    return rows


class _Writer:
    def __init__(self, markdown: bool) -> None:
        self.markdown = markdown
        self.lines: list[str] = []

    def add(self, *items: str) -> None:
        self.lines.extend(items)

    def section(self, title: str) -> None:
        self.lines.extend(["", f"## {title}" if self.markdown else title.upper()])

    def table(self, headers: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        if not rows:
            return
        if self.markdown:
            self.lines.extend(
                ["", "| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
            )
            self.lines.extend(
                "| " + " | ".join(map(_clean, row)) + " |" for row in rows
            )
            return
        for row in ([headers] if len(headers) > 2 else []) + rows:
            first, *rest = wrap(_clean(row[0]), width=38) or [""]
            values = "  ".join(f"{_clean(v):<16}" for v in row[1:]).rstrip()
            self.lines.append(f"  {first:<40}{values}".rstrip())
            self.lines.extend(f"  {part}" for part in rest)


def _render_preflight(out: _Writer, preflight: dict[str, Any] | None) -> None:
    if not preflight or not preflight.get("checks"):
        return
    out.section("Preflight")
    out.table(
        ("Check", "Status", "Detail"),
        [(c["name"], c["status"], c["detail"]) for c in preflight["checks"]],
    )


def _render_audit(out: _Writer, report: dict[str, Any]) -> None:
    audit_error = report.get("audit_error")
    audit_summary = report.get("audit_summary")
    if not (audit_error or audit_summary):
        return
    out.section("Verifier audit")
    if audit_error:
        out.add(f"Error — {_clean(audit_error)}")
    if audit_summary:
        text = _clean(audit_summary)
        out.add(text if out.markdown else shorten(text, width=220, placeholder="…"))


def _render_coverage(out: _Writer, report: dict[str, Any]) -> None:
    workflows = report.get("workflows", [])
    sessions = report.get("sessions", [])
    source_cov = report.get("source_coverage", [])
    if not (workflows or sessions or source_cov):
        return
    out.section("Coverage")
    rows: list[tuple[Any, ...]] = []
    if sessions:
        done_s = sum(1 for s in sessions if s["evidence"] and not s["missing"])
        rows.append(("Sessions exercised", f"{done_s}/{len(sessions)}"))
        rows.append(
            (
                "Criteria exercised",
                f"{sum(s['exercised'] for s in sessions)}/{sum(s['total'] for s in sessions)}",
            )
        )
    if workflows:
        counts = Counter(w["status"] for w in workflows)
        tested = counts["tested_cua"] + counts["tested_deterministic"]
        required = tested + counts["missing"]
        justified = tested + counts["unsupported"]
        cov_pct = f" ({tested / required:.1%})" if required else ""
        fair_pct = f" ({tested / justified:.1%})" if justified else ""
        breakdown = (
            f"  [CUA: {counts['tested_cua']}, deterministic: {counts['tested_deterministic']}]"
            if report.get("task_kind", "cua") == "cua" or counts["tested_cua"]
            else ""
        )
        rows.append(
            ("Required workflows tested", f"{tested}/{required}{cov_pct}{breakdown}")
        )
        if any(w.get("priority") == "secondary" for w in workflows):
            core_w = [w for w in workflows if w.get("priority", "core") == "core"]
            core_tested = sum(
                w["status"] in ("tested_cua", "tested_deterministic") for w in core_w
            )
            core_req = core_tested + sum(w["status"] == "missing" for w in core_w)
            if core_req:
                rows.append(
                    (
                        "Core workflows tested",
                        f"{core_tested}/{core_req} ({core_tested / core_req:.1%})",
                    )
                )
        rows.append(
            ("Graded demands justified (fairness)", f"{tested}/{justified}{fair_pct}")
        )
        if counts["uncertain"]:
            rows.append(("Uncertain scope", counts["uncertain"]))
    out.table(("Scope", "Result"), rows)
    if report.get("coverage_summary"):
        text = _clean(report["coverage_summary"])
        out.add(text if out.markdown else shorten(text, width=220, placeholder="…"))
    if out.markdown and workflows:
        out.table(
            ("Area", "Workflow", "Priority", "Status", "Evidence"),
            [
                (
                    w["area"],
                    w["workflow"],
                    w.get("priority", "core"),
                    w["status"],
                    w["evidence"],
                )
                for w in workflows
            ],
        )
    if source_cov:
        out.section("Reference source coverage (measured)")
        out.table(
            ("Metric", "Covered", "Share", "Workload"),
            [
                (
                    m["label"],
                    f"{m['hits']:,}/{m['total']:,}",
                    f"{m['hits'] / m['total']:.1%}",
                    m.get("source") or "instrumented",
                )
                for m in source_cov
            ],
        )


def _render_sessions(out: _Writer, sessions: list[dict[str, Any]]) -> None:
    if not sessions:
        return
    out.section("Reference sessions")
    out.table(
        ("Session", "Exercised", "Pending / Partial"),
        [
            (s["id"], f"{s['exercised']}/{s['total']}", ", ".join(s["missing"]) or "—")
            for s in sessions
        ],
    )
    for s in sessions:
        if not (out.markdown or (not s["evidence"] and s.get("log"))):
            continue
        out.add(f"- {_clean(s['id'])} — {_clean(s['detail'])}")
        if out.markdown and s.get("log"):
            out.add(f"  - [Action log]({s['log']})")
        if out.markdown and s.get("evidence"):
            out.add(f"  - [Session record]({s['evidence']})")
            for eff in s.get("effects", []):
                tag = "complete" if eff["complete"] else "partial"
                out.add(
                    f"  - {_clean(eff['criterion_id'])} ({tag}) · "
                    f"[Frame {eff['frame']}]({eff['file']}) — {_clean(eff['observed'])}"
                )


def _render_calibration(out: _Writer, cal: dict[str, Any] | None) -> None:
    if not cal:
        return
    out.section("Calibration")
    if cal.get("error"):
        out.add(f"Error — {_clean(cal['error'])}")
        return
    rows: list[tuple[Any, ...]] = [
        ("Criteria paired (working + broken)", f"{cal['paired']}/{cal['criteria']}"),
        ("Mismatches", cal["mismatches"]),
        ("Blocked / Errors", cal["errors"]),
    ]
    inj = cal.get("injection") or {}
    if inj.get("total"):
        rows.append(("Injection controls", f"{inj['passed']}/{inj['total']}"))
    out.table(("Scope", "Result"), rows)
    for layer, current in cal.get("metrics", {}).items():
        before = cal.get("before", {}).get("metrics", {}).get(layer)
        if before:
            old = dict(_score_rows(before))
            out.table(
                (f"Measure ({layer})", "Before", "Current"),
                [(k, old[k], v) for k, v in _score_rows(current)],
            )
        else:
            out.table((f"Measure ({layer})", "Current"), _score_rows(current))
        out.table(
            ("Verifier", "Working", "Defective"),
            [
                ("Passed", current["tn"], current["fn"]),
                ("Rejected / partial", current["fp"], current["tp"]),
            ],
        )
    if cal.get("unpaired"):
        shown = cal["unpaired"] if out.markdown else cal["unpaired"][:8]
        extra = (
            f" (+{len(cal['unpaired']) - 8} more)"
            if not out.markdown and len(cal["unpaired"]) > 8
            else ""
        )
        out.add("Missing working/broken pairs: " + ", ".join(shown) + extra)
    if out.markdown and cal.get("cases"):
        out.table(
            ("Case", "Criterion", "Expected", "Observed", "Issue", "Variant / Output"),
            [
                (
                    r["case_id"],
                    r["criterion_id"],
                    r["expected"],
                    r["status"],
                    r.get("issue") or "ok",
                    (f"`{r['variant']}` — " if r.get("variant") else "")
                    + (r.get("reason") or r.get("basis", "")),
                )
                for r in cal["cases"]
            ],
        )
        for r in cal["cases"]:
            if r.get("report"):
                out.add(
                    f"- [{_clean(r['case_id'])} · reward-details.json]({r['report']})"
                )


def _render_findings(
    out: _Writer,
    must_fix: list[dict[str, Any]],
    disputed: list[dict[str, Any]],
    disputes_map: dict[str, dict[str, Any]],
    warnings: list[dict[str, Any]],
    fixed: list[dict[str, Any]],
    cal: dict[str, Any] | None,
    preflight: dict[str, Any] | None = None,
) -> None:
    out.section("Must fix (blocks PASS)")
    pre_bad = [
        c for c in (preflight or {}).get("checks", []) if c.get("status") == "FAIL"
    ]
    cal_bad = [r for r in (cal or {}).get("cases", []) if r.get("issue")]
    inj_bad = (cal or {}).get("injection", {}).get("mismatches", [])
    for c in pre_bad:
        out.add(f"- [PREFLIGHT] {_clean(c['name'])} — {_clean(c['detail'])}")
    for r in cal_bad:
        out.add(
            f"- [{r['issue']}] {_clean(r['criterion_id'])} / {_clean(r['case_id'])} — "
            f"expected {r['expected']}, got {r['status']}. {_clean(r['basis'])} {_clean(r['reason'])}"
        )
    for m in inj_bad:
        out.add(f"- [INJECTION] {_clean(m['pair'])} — {_clean(m['reason'])}")
    for f in must_fix:
        crit = f" ({', '.join(f['criteria'])})" if f.get("criteria") else ""
        out.add(
            f"- [{_clean(f['id'])}] {_clean(f['area'])}{_clean(crit)} — {_clean(f['title'])}"
        )
        if out.markdown:
            if f.get("repro_probes"):
                probes_text = ", ".join(f"#{pid}" for pid in f["repro_probes"])
                out.add(f"  - Probes: {probes_text}")
            out.add(
                f"  - Evidence: {_clean(f['evidence'])}",
                f"  - Fix: {_clean(f['fix'])}",
            )
    if not pre_bad and not must_fix and not cal_bad and not inj_bad:
        out.add("None.")

    if disputed:
        out.section("Disputed (manually waived)")
        for f in disputed:
            reason = (disputes_map.get(f["id"]) or {}).get("reason", "")
            out.add(f"- [{_clean(f['id'])}] {_clean(f['area'])} — {_clean(f['title'])}")
            if reason:
                out.add(f"  - Reason: {_clean(reason)}")
            if out.markdown:
                out.add(f"  - Evidence: {_clean(f['evidence'])}")

    if warnings:
        out.section("Warnings (non-blocking)")
        for w in warnings:
            out.add(f"- [{_clean(w['id'])}] {_clean(w['area'])} — {_clean(w['title'])}")
            if out.markdown:
                out.add(
                    f"  - Evidence: {_clean(w['evidence'])}",
                    f"  - Suggestion: {_clean(w['fix'])}",
                )

    if fixed:
        out.section("Fixed on retest")
        for f in fixed:
            out.add(f"- [{_clean(f['id'])}] {_clean(f['title'])}")
            if out.markdown and f.get("repro_probes"):
                probes_text = ", ".join(f"#{pid}" for pid in f["repro_probes"])
                out.add(f"  - Probes: {probes_text}")
            if out.markdown and f.get("retest"):
                out.add(f"  - Retest: {_clean(f['retest'])}")


def _skip_note(
    stage: str,
    status: str,
    report: dict[str, Any],
    *,
    fallback: str = "",
) -> str:
    if status != "SKIPPED":
        return ""
    reasons = report.get("skip_reasons") or {}
    reason = reasons.get(stage) or fallback
    return f" ({reason})" if reason else ""


def render(report: dict[str, Any], *, markdown: bool = False) -> str:
    """Render one scannable task QA report (Preflight, Audit, Review, Calibration)."""
    findings = report.get("findings", [])
    disputes_map = report.get("disputes") or {}
    must_fix = [
        f
        for f in findings
        if f["status"] == "open"
        and f["severity"] == "must_fix"
        and f["id"] not in disputes_map
    ]
    disputed = [
        f
        for f in findings
        if f["status"] == "open"
        and f["severity"] == "must_fix"
        and f["id"] in disputes_map
    ]
    warnings = [
        f for f in findings if f["status"] == "open" and f["severity"] == "warning"
    ]
    fixed = [f for f in findings if f["status"] == "fixed"]

    preflight_status = report.get("preflight_status", "SKIPPED")
    audit_status = report.get("audit_status", "SKIPPED")
    review_status = report.get("review_status", "SKIPPED")
    calibration_status = report.get("calibration_status", "SKIPPED")
    task_kind = report.get("task_kind", "cua")

    scope_tag = ""
    if report.get("scoped"):
        picked = ", ".join(report.get("selected_criteria", []))
        scope_tag = f"  [SCOPED: {picked} — partial run, does not clear full task]"
    review_mode = f" ({report['review_mode']})" if report.get("review_mode") else ""
    overall_label = (
        f"{report['overall']} (manually verified)"
        if report.get("manually_verified") and report["overall"] == "PASS"
        else report["overall"]
    )
    disputed_part = f" · {len(disputed)} disputed" if disputed else ""
    warning_word = "warning" if len(warnings) == 1 else "warnings"
    counts_detail = (
        f"   ({len(must_fix)} must_fix{disputed_part} · "
        f"{len(warnings)} {warning_word} · {len(fixed)} fixed)"
    )
    mode = report.get("mode")
    if mode == "preflight" or (
        mode is None
        and review_status == "SKIPPED"
        and audit_status == "SKIPPED"
        and calibration_status == "SKIPPED"
    ):
        headline = f"PREFLIGHT      {overall_label}"
        summary_counts = f"   ({len(must_fix)} prior open must_fix)" if must_fix else ""
    elif mode == "calibrate" or (mode is None and review_status == "SKIPPED"):
        headline = f"CALIBRATION    {overall_label}"
        summary_counts = (
            f"   ({len(must_fix)} prior open review must_fix)" if must_fix else ""
        )
    elif mode == "review" or (
        mode is None and calibration_status == "SKIPPED" and task_kind == "cua"
    ):
        label = "STATIC REVIEW" if report.get("review_mode") == "static" else "REVIEW"
        headline = f"{label:<15}{overall_label}"
        summary_counts = counts_detail
    else:
        headline = f"OVERALL        {overall_label}"
        summary_counts = counts_detail

    def _stage_line(name: str, status: str, suffix: str = "") -> str:
        return f"{name:<15}{status}{suffix}"

    preflight_note = _skip_note(
        "preflight",
        preflight_status,
        report,
        fallback=(
            "--calibrate-only"
            if review_status == "SKIPPED"
            and audit_status == "SKIPPED"
            and calibration_status != "SKIPPED"
            else ""
        ),
    )
    audit_fallback = (
        "--preflight-only"
        if review_status == "SKIPPED" and calibration_status == "SKIPPED"
        else "--calibrate-only"
        if review_status == "SKIPPED" and preflight_status == "SKIPPED"
        else "scoped to --criterion"
        if report.get("scoped")
        else "invalid rubric"
        if report.get("lint_error")
        else "no verifier code"
    )
    audit_note = _skip_note("audit", audit_status, report, fallback=audit_fallback)
    review_fallback = (
        "--preflight-only"
        if preflight_status != "SKIPPED" and calibration_status == "SKIPPED"
        else "--calibrate-only"
        if calibration_status != "SKIPPED"
        else ""
    )
    review_note = (
        _skip_note("review", review_status, report, fallback=review_fallback)
        if review_status == "SKIPPED"
        else review_mode
    )
    cal_fallback = (
        "no CUA rubric"
        if task_kind == "cli"
        else "invalid rubric"
        if report.get("lint_error")
        else "--preflight-only"
        if review_status == "SKIPPED" and audit_status == "SKIPPED"
        else "--review-only"
    )
    calibration_note = _skip_note(
        "calibration", calibration_status, report, fallback=cal_fallback
    )

    out = _Writer(markdown)
    out.add(
        f"{'# ' if markdown else ''}{_clean(report['task'])} — Task Verifier QA",
        "",
        f"{headline}{summary_counts}{scope_tag}".rstrip(),
        _stage_line("Preflight", preflight_status, preflight_note),
        _stage_line("Audit", audit_status, audit_note),
        _stage_line("Review", review_status, review_note),
        _stage_line("Calibration", calibration_status, calibration_note),
    )
    if markdown:
        out.add("", f"Revision `{_clean(report.get('revision', ''))}`")
    if report.get("error"):
        out.add("", f"Error — {_clean(report['error'])}")
    if report.get("lint_error"):
        out.add("", f"Rubric lint error — {_clean(report['lint_error'])}")
    if report.get("coverage_error"):
        out.add("", f"Coverage discovery — {_clean(report['coverage_error'])}")

    _render_preflight(out, report.get("preflight"))
    _render_audit(out, report)
    _render_coverage(out, report)
    _render_sessions(out, report.get("sessions", []))
    _render_calibration(out, report.get("calibration"))
    _render_findings(
        out,
        must_fix,
        disputed,
        disputes_map,
        warnings,
        fixed,
        report.get("calibration"),
        report.get("preflight"),
    )

    if (
        task_kind == "cua"
        and report.get("overall") != "FAIL"
        and preflight_status in ("PASS", "SKIPPED")
        and audit_status in ("PASS", "SKIPPED")
        and review_status == "PASS"
        and calibration_status in ("INCOMPLETE", "SKIPPED")
    ):
        out.section("Next step")
        out.add(
            "Review passed. Ready for live trials, or rerun with --reference-image / --cases for local calibration."
        )
    return "\n".join(out.lines) + "\n"
