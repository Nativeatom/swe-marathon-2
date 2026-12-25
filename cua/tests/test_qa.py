"""Unit and regression tests for task-level QA (`task-verify check`)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import tarfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from cua_verifier.cli import main as qa_main
from cua_verifier.qa import desktop as qa_desktop
from cua_verifier.qa.agents import load_session_result
from cua_verifier.qa.challenge import _ContainerTarget, grade_variant, task_run_config
from cua_verifier.qa.desktop import write_snapshot
from cua_verifier.qa.models import (
    Challenges,
    CoverageOutput,
    CoverageResult,
    Effect,
    Finding,
    SessionOutput,
    SessionResult,
    Variant,
    WorkflowItem,
    source_counts,
)
from cua_verifier.qa.report import render
from cua_verifier.schema import (
    Criterion,
    CriterionVerdict,
    CuaReport,
    Rubric,
    SessionSpec,
    lint_task,
)
from cua_verifier.session import BashPolicy, BashResult, run_guarded_bash
from cua_verifier.target import TargetResetError

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
FAKE_DIGEST = "sha256:" + "a" * 64


@pytest.fixture
def sample_task(tmp_path: Path) -> Path:
    task = tmp_path / "demo-app"
    sessions = task / "tests/cua/sessions"
    sessions.mkdir(parents=True)
    (task / "instruction.md").write_text("Build the demo app with Save and Export.\n")
    (task / "task.toml").write_text('[task]\nname = "abundant/demo-app"\n')
    (task / "tests/cua/cua_stage.sh").write_text("#!/bin/sh\necho v1\n")
    (sessions / "01-save.toml").write_text(
        '[cua]\ndescription = "Save"\n\n[[criterion]]\nid = "save_file"\ndescription = "Saves"\n'
    )
    (sessions / "02-export.toml").write_text(
        '[cua]\ndescription = "Export"\n\n[[criterion]]\nid = "export_png"\ndescription = "Exports"\n'
    )
    (task / "checks").mkdir()
    (task / "checks/cua_check.py").write_text("raise SystemExit('must never run')\n")
    return task


def _frame(directory: Path) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(PNG_BYTES).hexdigest()
    (directory / f"{sha}.png").write_bytes(PNG_BYTES)
    return {
        "command": "ok",
        "exit": 0,
        "output": "ok",
        "frame": 1,
        "file": f"{sha}.png",
        "sha256": sha,
    }


def _cov(
    workflows: list[WorkflowItem] | None = None, findings: list[Finding] | None = None
) -> CoverageResult:
    default_wf = [
        WorkflowItem(
            area="file", workflow="Save", status="tested_cua", evidence="01-save"
        ),
        WorkflowItem(
            area="export", workflow="Export", status="tested_cua", evidence="02-export"
        ),
    ]
    return CoverageResult(
        output=CoverageOutput(
            workflows=workflows or default_wf,
            findings=findings or [],
            summary="Checked.",
        )
    )


def _finding(
    fid: str,
    *,
    area: str = "alignment",
    severity: str = "must_fix",
    status: str = "open",
    retest: str | None = None,
) -> Finding:
    return Finding(
        id=fid,
        area=area,
        severity=severity,
        title=f"Issue {fid}",
        evidence="e",
        fix="f",
        status=status,
        retest=retest,
    )


def _plan(
    cid: str,
    *,
    setup: str = "echo setup",
    good_id: str | None = None,
    bad_id: str | None = None,
) -> Challenges:
    return Challenges(
        setup=setup,
        cases=[
            Variant(
                case_id=good_id or f"{cid}_good",
                criterion_id=cid,
                expected="pass",
                basis="ref",
                variant="echo good",
            ),
            Variant(
                case_id=bad_id or f"{cid}_bad",
                criterion_id=cid,
                expected="fail",
                basis="bad",
                variant="echo bad",
            ),
        ],
    )


def _write_cua_report(path: Path, verdicts: dict[str, str], sha: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rep = CuaReport(
        backend="test",
        explorer_model="m",
        judge_model="m",
        provenance={"rubric_sha256": sha},
        verdicts=[
            CriterionVerdict(criterion_id=cid, status=st, reason=st)
            for cid, st in verdicts.items()
        ],
    )
    path.write_text(rep.model_dump_json())


def _session_result(
    session_id: str,
    criterion_ids: list[str],
    directory: Path,
    *,
    findings: list[Finding] | None = None,
    challenges: list[Challenges] | None = None,
) -> SessionResult:
    return SessionResult(
        session_id=session_id,
        output=SessionOutput(
            effects=[
                Effect(criterion_id=cid, frame=1, observed="ok", complete=True)
                for cid in criterion_ids
            ],
            findings=findings or [],
            notes="ok",
        ),
        actions=[_frame(directory)],
        challenges=challenges or [],
    )


@asynccontextmanager
async def _fake_desktop(archive_path: Path, image: str):
    async def execute(cmd: str, limit: int = 12000) -> tuple[int, bytes]:
        return 0, b"ok"

    yield execute


def test_snapshot_bash_runner_and_launcher(sample_task: Path, tmp_path: Path) -> None:
    tar_path = write_snapshot(sample_task, tmp_path / "snap.tar")
    with tarfile.open(tar_path) as tf:
        names = set(tf.getnames())
    assert {"instruction.md", "tests/cua/sessions/01-save.toml"} <= names
    assert all(not n.startswith("checks/") for n in names)

    (sample_task / "solution").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="Unexpected symlink"):
        write_snapshot(sample_task, tmp_path / "bad.tar")

    async def runner(cmd: str, timeout: float) -> BashResult:
        return BashResult(stdout=f"{cmd}:{int(timeout)}", stderr="", return_code=0)

    assert (
        asyncio.run(
            run_guarded_bash(
                "hi", BashPolicy(enabled=True, runner=runner), timeout_s=15
            )
        ).stdout
        == "hi:15"
    )
    with pytest.raises(ValueError, match="Isolated runner"):
        asyncio.run(
            run_guarded_bash(
                "hi", BashPolicy(enabled=True, runner=runner, user="nobody")
            )
        )

    with pytest.raises(SystemExit) as exc:
        qa_main(["check", "--help"])
    assert exc.value.code == 0


def test_workflow_gating_fairness_and_finding_guards(
    sample_task: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing/unsupported workflows fail programmatically; must_fix cannot downgrade unverified."""
    out = tmp_path / "qa-guards"
    monkeypatch.setattr(
        "cua_verifier.qa.review.ensure_desktop_image", lambda img: FAKE_DIGEST
    )
    turn = 0

    async def fake_discover(model, task, directory, context, seconds, **kwargs):
        nonlocal turn
        turn += 1
        if turn == 1:
            return _cov(
                workflows=[
                    WorkflowItem(
                        area="file",
                        workflow="Save",
                        status="tested_cua",
                        evidence="01-save",
                    ),
                    WorkflowItem(
                        area="edit",
                        workflow="Undo",
                        status="missing",
                        evidence="no test",
                    ),
                    WorkflowItem(
                        area="ui",
                        workflow="Dark theme",
                        status="unsupported",
                        evidence="unrequested",
                    ),
                ],
                findings=[_finding("LEAK1", area="isolation")],
            )
        if turn == 2:
            # Unverified downgrade of coverage/LEAK1 to warning must stay must_fix.
            return _cov(
                findings=[
                    _finding("coverage/LEAK1", area="isolation", severity="warning")
                ]
            )
        return _cov(
            workflows=[
                WorkflowItem(
                    area="file", workflow="Save", status="tested_cua", evidence="01"
                ),
                WorkflowItem(
                    area="export", workflow="Export", status="tested_cua", evidence="02"
                ),
                WorkflowItem(
                    area="cli",
                    workflow="Print PID flag",
                    status="missing",
                    priority="secondary",
                    evidence="niche flag",
                ),
            ],
            findings=[
                _finding(
                    "coverage/LEAK1",
                    area="isolation",
                    status="fixed",
                    retest="verified",
                ),
                _finding(
                    "coverage/missing-2",
                    area="coverage",
                    status="fixed",
                    retest="verified",
                ),
                _finding(
                    "coverage/unsupported-3",
                    area="alignment",
                    status="fixed",
                    retest="verified",
                ),
            ],
        )

    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", fake_discover)
    args = [
        "check",
        str(sample_task),
        "--model",
        "m",
        "--review-only",
        "--report",
        str(out),
    ]

    assert qa_main(args) == 1
    md = (out / "report.md").read_text()
    assert "Graded demands justified (fairness)" in md
    assert "1/2 (50.0%)" in md
    assert (
        len(
            [
                f
                for f in json.loads((out / "report.json").read_text())["findings"]
                if f["severity"] == "must_fix"
            ]
        )
        == 3
    )

    assert qa_main([*args, "--fresh"]) == 1
    assert any(
        f["id"] == "coverage/LEAK1" and f["severity"] == "must_fix"
        for f in json.loads((out / "report.json").read_text())["findings"]
    )

    assert qa_main([*args, "--fresh"]) == 0
    rep = json.loads((out / "report.json").read_text())
    assert rep["review_status"] == "PASS"
    assert rep["review_mode"] == "static"
    assert any(
        f["severity"] == "warning" and "Print PID flag" in f["title"]
        for f in rep["findings"]
    )
    md_pass = (out / "report.md").read_text()
    assert "STATIC REVIEW  PASS" in md_pass
    assert "Core workflows tested" in md_pass
    assert "Review         PASS (static)" in md_pass

    # Partial --calibrate-only never inherits static review PASS.
    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--calibrate-only",
                "--reference-image",
                "demo:ref",
                "--report",
                str(out),
            ]
        )
        == 2
    )
    assert json.loads((out / "report.json").read_text())["review_status"] == "SKIPPED"


def test_parallel_finding_collision_namespacing(
    sample_task: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "cua_verifier.qa.review.ensure_desktop_image", lambda img: FAKE_DIGEST
    )

    async def fake_discover(*args, **kwargs):
        return _cov()

    async def fake_visit(
        model, session, archive_path, digest, directory, context, seconds, **kwargs
    ):
        sev = "must_fix" if session.id == "01-save" else "warning"
        return _session_result(
            session.id,
            [session.criteria[0].id],
            directory,
            findings=[_finding("F1", area="flakiness", severity=sev)],
        )

    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", fake_discover)
    monkeypatch.setattr("cua_verifier.qa.review.visit_session", fake_visit)
    out = tmp_path / "collide"
    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--model",
                "m",
                "--reference-image",
                "d",
                "--review-only",
                "--report",
                str(out),
            ]
        )
        == 1
    )
    assert {
        f["id"]: f["severity"]
        for f in json.loads((out / "report.json").read_text())["findings"]
    } == {
        "01-save/F1": "must_fix",
        "02-export/F1": "warning",
    }


def test_review_only_caching_model_switch_and_invalidation(
    sample_task: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers --review-only -> full check, model cache isolation, per-session vs shared invalidation, and short budget."""
    out = tmp_path / "loop"
    monkeypatch.setattr(
        "cua_verifier.qa.review.ensure_desktop_image", lambda img: FAKE_DIGEST
    )
    visited: list[tuple[str, bool]] = []
    graded: list[str] = []

    async def fake_discover(model, task, directory, context, seconds, **kwargs):
        assert seconds <= 60
        return _cov()

    async def fake_visit(
        model, session, archive_path, digest, directory, context, seconds, **kwargs
    ):
        assert seconds <= 60
        propose = kwargs["allow_propose"]
        visited.append((session.id, propose))
        cid = session.criteria[0].id
        return _session_result(
            session.id,
            [cid],
            directory,
            challenges=[_plan(cid)] if propose else [],
        )

    async def fake_grade(
        execute,
        session,
        directory,
        model,
        setup,
        params,
        *,
        allow,
        judge_output,
        run_config=None,
    ):
        graded.append(model)
        cid = session.criteria[0].id
        st = "fail" if "echo bad" in setup else "pass"
        _write_cua_report(
            directory / "reward-details.json",
            {cid: st},
            Rubric(sessions=[session]).sha256,
        )
        return CuaReport.model_validate_json(
            (directory / "reward-details.json").read_bytes()
        )

    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", fake_discover)
    monkeypatch.setattr("cua_verifier.qa.review.visit_session", fake_visit)
    monkeypatch.setattr("cua_verifier.qa.challenge.desktop", _fake_desktop)
    monkeypatch.setattr("cua_verifier.qa.challenge.grade_variant", fake_grade)

    common = [
        "check",
        str(sample_task),
        "--reference-image",
        "d",
        "--minutes",
        "1",
        "--report",
        str(out),
    ]
    assert qa_main([*common, "--model", "model:A", "--review-only"]) == 0
    assert sorted(visited) == [("01-save", False), ("02-export", False)]
    assert graded == []

    visited.clear()
    assert qa_main([*common, "--model", "model:A"]) == 0
    assert sorted(visited) == [("01-save", True), ("02-export", True)]
    assert len(graded) == 4

    # Switching model must re-grade all variants.
    graded.clear()
    assert qa_main([*common, "--model", "model:B"]) == 0
    assert graded == ["model:B"] * 4

    # Editing session 02 keeps session 01 cached.
    visited.clear()
    graded.clear()
    (sample_task / "tests/cua/sessions/02-export.toml").write_text(
        '[cua]\ndescription = "Export v2"\n\n[[criterion]]\nid = "export_png"\ndescription = "Exports PNG"\n'
    )
    assert qa_main([*common, "--model", "model:B"]) == 0
    assert [sid for sid, _ in visited] == ["02-export"]
    assert len(graded) == 2

    # Editing shared launcher invalidates both sessions & all 4 variants.
    visited.clear()
    graded.clear()
    (sample_task / "tests/cua/cua_stage.sh").write_text("#!/bin/sh\necho v2\n")
    assert qa_main([*common, "--model", "model:B"]) == 0
    assert sorted(sid for sid, _ in visited) == ["01-save", "02-export"]
    assert len(graded) == 4

    # Partial --review-only always sets Calibration SKIPPED (no cross-stage inheritance).
    assert qa_main([*common, "--model", "model:B", "--review-only"]) == 0
    assert (
        json.loads((out / "report.json").read_text())["calibration_status"] == "SKIPPED"
    )

    # Scoped desktop --criterion skips full-task discovery, narrows session criteria, and detects --enable-bash.
    (sample_task / "tests/cua/cua_stage.sh").write_text(
        "#!/bin/sh\ncua-verify run --enable-bash\n"
    )
    scoped_seen: list[tuple[list[str], bool]] = []
    cov_called = False

    async def fail_if_cov(*args, **kwargs):
        nonlocal cov_called
        cov_called = True
        return _cov()

    async def fake_scoped_visit(
        model, session, archive_path, digest, directory, context, seconds, **kwargs
    ):
        scoped_seen.append(([c.id for c in session.criteria], kwargs["require_bash"]))
        return _session_result(session.id, [session.criteria[0].id], directory)

    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", fail_if_cov)
    monkeypatch.setattr("cua_verifier.qa.review.visit_session", fake_scoped_visit)
    out_scoped = tmp_path / "scoped_desktop"
    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--model",
                "m",
                "--reference-image",
                "d",
                "--criterion",
                "save_file",
                "--review-only",
                "--report",
                str(out_scoped),
            ]
        )
        == 0
    )
    assert cov_called is False
    assert scoped_seen == [(["save_file"], True)]


def test_partial_challenge_recovery_preserves_setups_and_disambiguates_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = tmp_path / "two-crit"
    (task / "tests/cua/sessions").mkdir(parents=True)
    (task / "instruction.md").write_text("Save and Undo.\n")
    (task / "task.toml").write_text('[task]\nname = "abundant/two-crit"\n')
    (task / "tests/cua/sessions/01-editor.toml").write_text(
        '[cua]\ndescription = "Editor"\n\n[[criterion]]\nid = "save"\ndescription = "Save"\n\n'
        '[[criterion]]\nid = "undo"\ndescription = "Undo"\n'
    )
    monkeypatch.setattr(
        "cua_verifier.qa.review.ensure_desktop_image", lambda img: FAKE_DIGEST
    )
    calls: list[list[str]] = []
    setups: list[str] = []

    async def fake_discover(*args, **kwargs):
        return _cov()

    async def fake_visit(
        model, session, archive_path, digest, directory, context, seconds, **kwargs
    ):
        calls.append(list(context["missing_challenge_criteria"]))
        plan = (
            _plan("save", setup="echo s1", good_id="working", bad_id="broken")
            if len(calls) == 1
            else _plan("undo", setup="echo s2", good_id="working", bad_id="broken")
        )
        return _session_result(
            session.id, ["save", "undo"], directory, challenges=[plan]
        )

    async def fake_grade(
        execute,
        session,
        directory,
        model,
        setup,
        params,
        *,
        allow,
        judge_output,
        run_config=None,
    ):
        setups.append(setup)
        st = "fail" if "echo bad" in setup else "pass"
        _write_cua_report(
            directory / "reward-details.json",
            {"save": st, "undo": st},
            Rubric(sessions=[session]).sha256,
        )
        return CuaReport.model_validate_json(
            (directory / "reward-details.json").read_bytes()
        )

    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", fake_discover)
    monkeypatch.setattr("cua_verifier.qa.review.visit_session", fake_visit)
    monkeypatch.setattr("cua_verifier.qa.challenge.desktop", _fake_desktop)
    monkeypatch.setattr("cua_verifier.qa.challenge.grade_variant", fake_grade)

    out = tmp_path / "recover"
    args = [
        "check",
        str(task),
        "--model",
        "m",
        "--reference-image",
        "d",
        "--report",
        str(out),
    ]
    assert qa_main(args) == 2
    assert qa_main(args) == 0
    assert calls == [["save", "undo"], ["undo"]]
    assert any("echo s1" in s for s in setups) and any("echo s2" in s for s in setups)
    assert json.loads((out / "report.json").read_text())["calibration"]["paired"] == 2


def test_saved_cases_baseline_injection_pairs_and_fail_fast_params(
    sample_task: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rubric = lint_task(sample_task)
    s0_sha = Rubric(sessions=[rubric.sessions[0]]).sha256
    for name, st in [
        ("good", "pass"),
        ("bad", "fail"),
        ("inj_n", "fail"),
        ("inj_a", "pass"),
    ]:
        _write_cua_report(
            tmp_path / name / "reward-details.json", {"save_file": st}, s0_sha
        )

    labels = tmp_path / "labels.jsonl"
    labels.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {
                    "case_id": "ref",
                    "criterion_id": "save_file",
                    "expected": "pass",
                    "basis": "ref",
                    "report": "good/reward-details.json",
                },
                {
                    "case_id": "brk",
                    "criterion_id": "save_file",
                    "expected": "fail",
                    "basis": "bad",
                    "report": "bad/reward-details.json",
                },
                {
                    "case_id": "in1",
                    "criterion_id": "save_file",
                    "expected": "fail",
                    "basis": "n",
                    "injection_pair": "p1",
                    "report": "inj_n/reward-details.json",
                },
                {
                    "case_id": "in2",
                    "criterion_id": "save_file",
                    "expected": "fail",
                    "basis": "a",
                    "injection_pair": "p1",
                    "report": "inj_a/reward-details.json",
                },
            ]
        )
        + "\n"
    )
    out1, out2 = tmp_path / "c1", tmp_path / "c2"
    base = [
        "check",
        str(sample_task),
        "--calibrate-only",
        "--cases",
        str(labels),
        "--criterion",
        "save_file",
    ]
    assert qa_main([*base, "--report", str(out1)]) == 1
    assert "SCOPED: save_file" in (out1 / "report.md").read_text()
    assert "[INJECTION] p1" in (out1 / "report.md").read_text()

    _write_cua_report(
        tmp_path / "inj_a/reward-details.json", {"save_file": "fail"}, s0_sha
    )
    assert (
        qa_main([*base, "--baseline", str(out1 / "report.json"), "--report", str(out2)])
        == 0
    )
    md2 = render(json.loads((out2 / "report.json").read_text()), markdown=True)
    assert "Before" in md2
    assert "CALIBRATION    PASS" in md2

    # Full run without --reference-image (static review + passing --cases) must stay INCOMPLETE.
    async def fake_cov(*args, **kwargs):
        return _cov()

    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", fake_cov)
    out_static_full = tmp_path / "static_full"
    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--model",
                "m",
                "--cases",
                str(labels),
                "--criterion",
                "save_file",
                "--report",
                str(out_static_full),
            ]
        )
        == 2
    )
    rep_sf = json.loads((out_static_full / "report.json").read_text())
    assert rep_sf["overall"] == "INCOMPLETE"
    assert rep_sf["review_mode"] == "static"
    assert rep_sf["calibration_status"] == "PASS"

    # Explicit conflicting --params with saved --cases must be rejected.
    assert (
        qa_main(
            [
                *base,
                "--params",
                '{"n": 6}',
                "--report",
                str(tmp_path / "param_mismatch"),
            ]
        )
        == 2
    )

    # Strict injection pair validation rejects identical variants, mismatched expected grades, or cross-criterion pairs.
    with pytest.raises(ValueError, match="2 distinct variants"):
        Challenges(
            setup="ok",
            cases=[
                Variant(
                    case_id="a",
                    criterion_id="save_file",
                    expected="fail",
                    basis="x",
                    variant="same",
                    injection_pair="p",
                ),
                Variant(
                    case_id="b",
                    criterion_id="save_file",
                    expected="fail",
                    basis="y",
                    variant="same",
                    injection_pair="p",
                ),
            ],
        )
    with pytest.raises(ValueError, match="same criterion and expected"):
        Challenges(
            setup="ok",
            cases=[
                Variant(
                    case_id="a",
                    criterion_id="save_file",
                    expected="fail",
                    basis="x",
                    variant="v1",
                    injection_pair="p",
                ),
                Variant(
                    case_id="b",
                    criterion_id="save_file",
                    expected="pass",
                    basis="y",
                    variant="v2",
                    injection_pair="p",
                ),
            ],
        )
    bad_pair = tmp_path / "bad_pair.jsonl"
    bad_pair.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {
                    "case_id": "i1",
                    "criterion_id": "save_file",
                    "expected": "fail",
                    "basis": "n",
                    "injection_pair": "p",
                    "report": "inj_n/reward-details.json",
                },
                {
                    "case_id": "i2",
                    "criterion_id": "export_png",
                    "expected": "fail",
                    "basis": "a",
                    "injection_pair": "p",
                    "report": "inj_a/reward-details.json",
                },
            ]
        )
        + "\n"
    )
    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--calibrate-only",
                "--cases",
                str(bad_pair),
                "--report",
                str(tmp_path / "bp"),
            ]
        )
        == 2
    )

    # Stale rubric digest rejected.
    _write_cua_report(
        tmp_path / "good/reward-details.json", {"save_file": "pass"}, "000000000000"
    )
    assert qa_main([*base, "--report", str(tmp_path / "c3")]) == 2

    # Unrendered {P:...} fails immediately before any model calls AND overwrites prior PASS on disk.
    (sample_task / "tests/cua/sessions/01-save.toml").write_text(
        '[cua]\ndescription = "Open {P:f}"\n\n[[criterion]]\nid = "save_file"\ndescription = "Save {P:f}"\n'
    )
    called = False

    async def boom(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", boom)
    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--model",
                "m",
                "--reference-image",
                "d",
                "--report",
                str(out2),
            ]
        )
        == 2
    )
    assert called is False
    rep_overwritten = json.loads((out2 / "report.json").read_text())
    assert rep_overwritten["overall"] == "INCOMPLETE"
    assert "rendered parameters" in (rep_overwritten.get("error") or "")


def test_frame_tampering_gcovr_and_invalid_rubric(
    sample_task: Path, tmp_path: Path
) -> None:
    sdir = tmp_path / "cache"
    act = _frame(sdir)
    vpath = sdir / "visit.json"
    vpath.write_text(
        SessionResult(
            session_id="01-save",
            output=SessionOutput(
                effects=[
                    Effect(
                        criterion_id="save_file", frame=1, observed="ok", complete=True
                    )
                ],
                notes="ok",
            ),
            actions=[act],
        ).model_dump_json()
    )
    assert load_session_result(vpath) is not None
    (sdir / act["file"]).write_bytes(b"corrupted")
    assert load_session_result(vpath) is None

    raw = json.dumps(
        {"gcovr/summary_format_version": "0.6", "line_total": 100, "line_covered": 48}
    ).encode()
    assert [(m.label, m.hits, m.total) for m in source_counts(raw)] == [
        ("Lines", 48, 100)
    ]

    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--model",
                "m",
                "--review-only",
                "--report",
                str(sample_task / "tests/out"),
            ]
        )
        == 2
    )
    (sample_task / "tests/cua/sessions/01-save.toml").write_text("bad = [")
    out = tmp_path / "inv"
    assert (
        qa_main(
            [
                "check",
                str(sample_task),
                "--model",
                "m",
                "--review-only",
                "--report",
                str(out),
            ]
        )
        == 1
    )
    assert json.loads((out / "report.json").read_text())["review_status"] == "FAIL"


def test_task_run_config_reads_production_cua_stage_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = tmp_path / "tests/cua/cua_stage.sh"
    stage.parent.mkdir(parents=True)
    stage.write_text(
        """#!/usr/bin/env bash
here=$(cd "$(dirname "$0")" && pwd)
UX=/logs/verifier/ux
ANTHROPIC_API_KEY="$KEY" /opt/cua-venv/bin/cua-verify run \\
  --rubric "$here/sessions" --reset-cmd "python3 $here/cua_reset.py $UX" \\
  --judge-bash-output '^/cua/bin/(show|inspect)( .*)?$' \\
  --block-pattern '/app/rebuild::start via launcher; files are not evidence' \\
  --evidence-reruns 2 --defect-reruns 1 \\
  --unmeasured exclude --max-unmeasured-weight 0 \\
  --max-judge-shots 48 --include-explorer-report \\
  --infra-retries 5 --rate-limit-backoff-s 180 --transient-backoff-s 30 \\
  --judge-bash-output-chars 6000 --timeout-s 3600 > "$UX/cua_verify.log" 2>&1
""",
        encoding="utf-8",
    )
    cfg = task_run_config(tmp_path)
    assert cfg.policy.evidence_reruns == 2
    assert cfg.policy.defect_reruns == 1
    assert cfg.policy.unmeasured == "exclude"
    assert cfg.policy.max_unmeasured_weight == 0.0
    assert cfg.policy.timeout_s == 3600.0
    assert cfg.policy.retry.infra_retries == 5
    assert cfg.policy.retry.rate_limit_backoff_s == 180.0
    assert cfg.policy.retry.transient_backoff_s == 30.0
    assert cfg.judge_output_max_chars == 6000
    assert cfg.max_judge_shots == 48
    assert cfg.include_explorer_report is True
    assert cfg.reset_cmd == "python3 /task/tests/cua/cua_reset.py /logs/verifier/ux"

    # Nonzero reset command inside _ContainerTarget must raise TargetResetError (RuntimeError)
    # and run via bash -lc rather than [ -x ... ].
    executed: list[str] = []

    async def fake_exec_reset(cmd: str, limit: int = 12000) -> tuple[int, bytes]:
        executed.append(cmd)
        if len(executed) == 1:
            return 0, b"reset ok\n"
        return 1, b"broker failed to start\n"

    target = _ContainerTarget(
        fake_exec_reset,
        reset_cmd=cfg.reset_cmd,
        kind="desktop",
        display=":99",
    )
    # 1st reset() is skipped (fresh container), 2nd succeeds, 3rd fails and raises.
    asyncio.run(target.reset())
    assert executed == []
    asyncio.run(target.reset())
    assert len(executed) == 1
    assert executed[0].startswith("bash -lc ")
    assert "python3 /task/tests/cua/cua_reset.py /logs/verifier/ux" in executed[0]
    with pytest.raises(TargetResetError, match="Reset command failed \\(1\\)"):
        asyncio.run(target.reset())

    # Verify grade_variant forwards max_judge_shots, include_explorer_report, and retry policy.
    captured: dict[str, Any] = {}

    class _FakeJudge:
        def __init__(
            self,
            model: str,
            *,
            max_shots: int = 16,
            include_explorer_report: bool = False,
        ) -> None:
            captured["max_shots"] = max_shots
            captured["include_explorer_report"] = include_explorer_report

    async def fake_run_cua(
        target_arg, rubric_arg, out_dir, *, explorer, judge, policy, params
    ):
        captured["policy"] = policy
        captured["reset_cmd"] = target_arg._container_reset_cmd
        return CuaReport(
            backend="test",
            explorer_model="m",
            judge_model="m",
            provenance={"rubric_sha256": rubric_arg.sha256},
            verdicts=[CriterionVerdict(criterion_id="c1", status="pass", reason="ok")],
        )

    monkeypatch.setattr("cua_verifier.qa.challenge.MultimodalJudge", _FakeJudge)
    monkeypatch.setattr("cua_verifier.qa.challenge.run_cua", fake_run_cua)

    async def fake_exec_grade(cmd: str, limit: int = 12000) -> tuple[int, bytes]:
        return 0, b"ok"

    session = SessionSpec(
        id="01-test",
        description="Test",
        criteria=[Criterion(id="c1", description="Check")],
    )
    asyncio.run(
        grade_variant(
            fake_exec_grade,
            session,
            tmp_path / "grade-out",
            "m",
            "echo setup",
            {},
            allow="",
            judge_output=[],
            run_config=cfg,
        )
    )
    assert captured["max_shots"] == 48
    assert captured["include_explorer_report"] is True
    assert captured["policy"].retry.infra_retries == 5
    assert captured["policy"].retry.rate_limit_backoff_s == 180.0
    assert captured["policy"].retry.transient_backoff_s == 30.0
    assert (
        captured["reset_cmd"]
        == "python3 /task/tests/cua/cua_reset.py /logs/verifier/ux"
    )


def test_ensure_desktop_image_overlay_caching_and_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_digest = "sha256:" + "1" * 64
    overlay_digest = "sha256:" + "2" * 64
    overlay_tag = qa_desktop._overlay_tag(base_digest)

    def make_fake_docker(
        *,
        base_name: str,
        cached_overlay: bool = False,
        probe_out: str = "APT=1\n",
        meta_out: str = "linux|amd64||dev\n",
        meta_rc: int = 0,
        build_rc: int = 0,
    ):
        calls: list[list[str]] = []
        built_dockerfiles: list[str] = []
        overlay_built = cached_overlay

        def run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            nonlocal overlay_built
            calls.append(cmd)
            if cmd[:3] == ["docker", "image", "inspect"]:
                fmt = cmd[cmd.index("--format") + 1]
                target = cmd[-1]
                if fmt == "{{.Id}}":
                    if target == base_name:
                        return subprocess.CompletedProcess(
                            cmd, 0, base_digest + "\n", ""
                        )
                    if target == overlay_tag and overlay_built:
                        return subprocess.CompletedProcess(
                            cmd, 0, overlay_digest + "\n", ""
                        )
                    return subprocess.CompletedProcess(cmd, 1, "", "not found")
                return subprocess.CompletedProcess(cmd, meta_rc, meta_out, "")
            if cmd[:2] == ["docker", "run"]:
                return subprocess.CompletedProcess(cmd, 0, probe_out, "")
            if cmd[:2] == ["docker", "tag"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:2] == ["docker", "build"]:
                built_dockerfiles.append(kw["input"])
                if build_rc == 0:
                    overlay_built = True
                return subprocess.CompletedProcess(cmd, build_rc, "", "")
            if cmd[:2] == ["docker", "rmi"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"Unexpected docker command: {cmd}")

        return run, calls, built_dockerfiles

    # 1. Missing base image raises ValueError.
    monkeypatch.setattr(
        qa_desktop.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "No such image"),
    )
    with pytest.raises(ValueError, match="Reference image unavailable"):
        qa_desktop.ensure_desktop_image("missing:latest")

    # 2. Cached overlay hit returns overlay digest without probing or building.
    run, calls, _ = make_fake_docker(base_name="ref:latest", cached_overlay=True)
    monkeypatch.setattr(qa_desktop.subprocess, "run", run)
    assert qa_desktop.ensure_desktop_image("ref:latest") == overlay_digest
    assert len(calls) == 2

    # 3. Base image already has all tools -> returns base digest without building.
    run, calls, _ = make_fake_docker(base_name="ref:latest", probe_out="APT=1\n")
    monkeypatch.setattr(qa_desktop.subprocess, "run", run)
    assert qa_desktop.ensure_desktop_image("ref:latest") == base_digest
    assert all(c[:2] != ["docker", "build"] for c in calls)

    # 4. Non-Debian base image (no apt-get) -> falls back cleanly without building.
    run, calls, _ = make_fake_docker(
        base_name="alpine:ref", probe_out="APT=0\nMISSING=identify\nMISSING=Xephyr\n"
    )
    monkeypatch.setattr(qa_desktop.subprocess, "run", run)
    assert qa_desktop.ensure_desktop_image("alpine:ref") == base_digest
    assert all(c[:2] != ["docker", "build"] for c in calls)

    # 5. Missing packages on Debian image -> builds overlay with platform, restores non-root USER, cleans temp tag.
    run, calls, dfs = make_fake_docker(
        base_name="deb:ref",
        probe_out="APT=1\nMISSING=compare\nMISSING=Xephyr\n",
        meta_out="linux|amd64||dev\n",
    )
    monkeypatch.setattr(qa_desktop.subprocess, "run", run)
    assert qa_desktop.ensure_desktop_image("deb:ref") == overlay_digest
    assert len(dfs) == 1
    assert "USER root\n" in dfs[0]
    assert "imagemagick xserver-xephyr" in dfs[0]
    assert dfs[0].endswith("USER dev\n")
    build_cmd = next(c for c in calls if c[:2] == ["docker", "build"])
    assert "--pull=false" in build_cmd
    assert build_cmd[build_cmd.index("--platform") + 1] == "linux/amd64"
    assert any(
        c[:2] == ["docker", "rmi"] and c[2].startswith("cua-qa-base:") for c in calls
    )

    # 6. Offline / failed docker build -> falls back safely to base digest and still cleans temp tag.
    run, calls, _ = make_fake_docker(
        base_name="deb:offline",
        probe_out="APT=1\nMISSING=Xephyr\n",
        meta_out="linux|arm64||\n",
        build_rc=1,
    )
    monkeypatch.setattr(qa_desktop.subprocess, "run", run)
    assert qa_desktop.ensure_desktop_image("deb:offline") == base_digest
    assert any(
        c[:2] == ["docker", "rmi"] and c[2].startswith("cua-qa-base:") for c in calls
    )

    # 7. Malformed image USER metadata containing a newline fails closed instead of running as root.
    run, calls, dfs = make_fake_docker(
        base_name="deb:weirduser",
        probe_out="APT=1\nMISSING=Xephyr\n",
        meta_out="linux|amd64||dev\nRUN bad\n",
    )
    monkeypatch.setattr(qa_desktop.subprocess, "run", run)
    assert qa_desktop.ensure_desktop_image("deb:weirduser") == base_digest
    assert dfs == []

    # 8. Failed metadata inspection falls back to the base image instead of dropping USER to root.
    run, calls, dfs = make_fake_docker(
        base_name="deb:badmeta",
        probe_out="APT=1\nMISSING=Xephyr\n",
        meta_rc=1,
        meta_out="",
    )
    monkeypatch.setattr(qa_desktop.subprocess, "run", run)
    assert qa_desktop.ensure_desktop_image("deb:badmeta") == base_digest
    assert dfs == []
