"""Private controls, independent review and Chromium smoke tests for cua-verify validate."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from cua_verifier import load_rubric, validate_controls
from cua_verifier.cli import main
from PIL import Image

DEMO = Path(__file__).resolve().parents[1] / "examples" / "qa"


def write_json(path: Path, data: object) -> Path:
    """Write one fixture, creating its run directory if needed, and return its path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def rubric(tmp_path: Path) -> Path:
    """Create binary and three-level criteria with a runtime parameter."""
    path = tmp_path / "session.toml"
    path.write_text(
        """
[cua]
description = "Open project {P:seed}."
[[criterion]]
id = "open"
description = "The project opens."
[[criterion]]
id = "save"
description = "Save and reopen."
type = "rubric"
levels = ["No save", "Temporary", "Persisted"]
"""
    )
    return path


@pytest.fixture
def manifest(tmp_path: Path) -> Path:
    """Expect one working feature alongside a targeted persistence regression."""
    return write_json(
        tmp_path / "controls.json",
        {
            "version": 1,
            "task": "editor",
            "seed": 9,
            "cases": [
                {
                    "id": "lost",
                    "kind": "mutant",
                    "expected": {"*": "pass", "save": "partial"},
                }
            ],
        },
    )


@pytest.fixture
def details(tmp_path: Path, rubric: Path) -> Path:
    """Save one normal verifier result with the exact resolved session digest."""
    params = {"seed": 9}
    return write_json(
        tmp_path / "lost" / "reward-details.json",
        {
            "backend": "rejudge",
            "explorer_model": "saved",
            "judge_model": "judge",
            "provenance": {"rubric_sha256": load_rubric(rubric, params=params).sha256},
            "params": params,
            "verdicts": [
                {"criterion_id": "open", "status": "pass", "reason": "Opened"},
                {
                    "criterion_id": "save",
                    "status": "partial",
                    "failure_source": "app_defect",
                    "reason": "Lost on reopen",
                    "shots_judged": ["after.png"],
                },
            ],
        },
    )


@pytest.mark.parametrize(
    ("diagnosis", "code"),
    [
        ("confirmed", 0),
        ("unrelated", 1),
        ("unreached", 2),
        ("inactive", 2),
        ("unclear", 2),
    ],
)
def test_review(
    manifest: Path,
    rubric: Path,
    details: Path,
    tmp_path: Path,
    diagnosis: str,
    code: int,
) -> None:
    """Strict review checks a matching non-pass against the exact report and labels."""
    before = validate_controls(manifest, tmp_path, rubric=rubric)
    assert before.counts == {"match": 2}
    assert [row.needs_review for row in before.cases[0].comparisons] == [False, True]
    assert before.exit_code == 0
    assert (
        validate_controls(
            manifest, tmp_path, rubric=rubric, require_review=True
        ).exit_code
        == 2
    )
    review = write_json(
        tmp_path / "review.json",
        {
            "lost": {
                "review_key": before.cases[0].review_key,
                "criteria": {
                    "save": {
                        "outcome": diagnosis,
                        "evidence": "Checked after.png on reopen.",
                    }
                },
            }
        },
    )
    after = validate_controls(manifest, tmp_path, rubric=rubric, review=review)
    assert after.exit_code == code
    row = after.cases[0].comparisons[1]
    assert row.outcome == "match" and row.mistake is None
    assert row.review and row.review.outcome == diagnosis
    assert row.actual and row.actual.shots_judged == ["after.png"]
    assert row.actual.status == "partial"
    data = json.loads(details.read_text())
    data["verdicts"][1]["reason"] = "Different run"
    write_json(details, data)
    stale = validate_controls(manifest, tmp_path, rubric=rubric, review=review)
    assert stale.exit_code == 2 and "Stale" in str(stale.cases[0].error)


@pytest.mark.parametrize(
    ("cid", "status", "outcome"),
    [
        ("open", "fail", "false_failure"),
        ("save", "pass", "false_pass"),
        ("save", "fail", "grade_disagreement"),
    ],
)
def test_reviewed_discrepancies(
    manifest: Path,
    rubric: Path,
    details: Path,
    tmp_path: Path,
    cid: str,
    status: str,
    outcome: str,
) -> None:
    """Only a reviewed mismatch can count as a false pass, false failure or grading error."""
    data = json.loads(details.read_text())
    verdict = next(v for v in data["verdicts"] if v["criterion_id"] == cid)
    verdict.update(
        status=status, failure_source="none" if status == "pass" else "app_defect"
    )
    write_json(details, data)
    before = validate_controls(manifest, tmp_path, rubric=rubric)
    assert before.counts["mismatch"] == 1 and before.exit_code == 1
    assert all(row.mistake is None for row in before.cases[0].comparisons)
    mismatch = next(
        row for row in before.cases[0].comparisons if row.criterion_id == cid
    )
    assert mismatch.needs_review and mismatch.exit_code(require_review=True) == 2
    assessment = {
        "review_key": before.cases[0].review_key,
        "criteria": {
            "save": {
                "outcome": "confirmed",
                "evidence": "Only the in-session edit survives.",
            },
            "open": {"outcome": "confirmed", "evidence": "The initial project opens."},
        },
    }
    review = write_json(tmp_path / "review.json", {"lost": assessment})
    after = validate_controls(manifest, tmp_path, rubric=rubric, review=review)
    assert after.counts == {"match": 1, "mismatch": 1}
    reviewed = next(
        row for row in after.cases[0].comparisons if row.criterion_id == cid
    )
    assert not reviewed.needs_review and reviewed.mistake == outcome
    assert after.exit_code == 1
    assessment["criteria"][cid]["outcome"] = "unreached"
    write_json(review, {"lost": assessment})
    blocked = validate_controls(manifest, tmp_path, rubric=rubric, review=review)
    assert blocked.counts == after.counts
    assert all(row.mistake is None for row in blocked.cases[0].comparisons)
    assert blocked.exit_code == 2


@pytest.mark.parametrize(
    ("fields", "expected", "code"),
    [
        ({"status": "fail"}, "mismatch", 1),
        ({"status": "pass", "failure_source": "none"}, "mismatch", 1),
        ({"excluded": True}, "unavailable", 2),
        ({"failure_source": "insufficient_evidence"}, "unavailable", 2),
        ({}, "unavailable", 2),
    ],
)
def test_misses_and_unmeasured(
    manifest: Path,
    rubric: Path,
    details: Path,
    tmp_path: Path,
    fields: dict[str, Any],
    expected: str,
    code: int,
) -> None:
    """Report missed defects, wrong severity and incomplete observations separately."""
    data = json.loads(details.read_text())
    if fields:
        data["verdicts"][1].update(fields)
    else:
        data["verdicts"].pop()
    write_json(details, data)
    report = validate_controls(manifest, tmp_path, rubric=rubric)
    assert report.counts == {"match": 1, expected: 1}
    assert report.exit_code == code


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("context", "Expected rubric"),
        ("seed", "Expected seed"),
        ("duplicate", "Duplicate"),
        ("infra", "infrastructure"),
        ("missing", "reward-details.json"),
    ],
)
def test_invalid_artifact(
    manifest: Path,
    rubric: Path,
    details: Path,
    tmp_path: Path,
    change: str,
    message: str,
) -> None:
    """An invalid or stale case stays visible without generating any comparisons."""
    data = json.loads(details.read_text())
    context = None
    if change == "context":
        context = tmp_path / "context.md"
        context.write_text("Use the menu.")
    elif change == "seed":
        data["params"]["seed"] = 10
    elif change == "duplicate":
        data["verdicts"].append(data["verdicts"][0])
    elif change == "infra":
        data["has_infra_error"] = True
    write_json(details, data)
    if change == "missing":
        details.unlink()
    result = validate_controls(manifest, tmp_path, rubric=rubric, context_file=context)
    assert result.exit_code == 2 and not result.counts
    assert message in str(result.cases[0].error)


@pytest.mark.parametrize(
    "case",
    [
        {"id": "../bad"},
        {"id": "LOST"},
        {"expected": {"typo": "fail"}},
        {"expected": {"open": "partial"}},
        {"kind": "reference"},
        {"expected": {"*": "pass"}},
        {"runner": "false"},
    ],
)
def test_preflight(
    manifest: Path, rubric: Path, tmp_path: Path, case: dict[str, Any]
) -> None:
    """Reject the suite if a later case has invalid labels or a duplicate ID."""
    data = json.loads(manifest.read_text())
    data["cases"].append(
        {"id": "another", "kind": "mutant", "expected": {"save": "fail"}, **case}
    )
    write_json(manifest, data)
    runs = tmp_path / "runs"
    with pytest.raises(ValueError):
        validate_controls(manifest, runs, rubric=rubric)
    assert not runs.exists()


def test_pinned_subset(manifest: Path, details: Path, tmp_path: Path) -> None:
    """Archived reports require an explicit label subset and the original digest."""
    data = json.loads(manifest.read_text())
    case = data["cases"][0]
    case["rubric_sha256"] = json.loads(details.read_text())["provenance"][
        "rubric_sha256"
    ]
    write_json(manifest, data)
    with pytest.raises(ValueError, match="explicit labels"):
        validate_controls(manifest, tmp_path)
    case["expected"] = {"save": "fail"}
    write_json(manifest, data)
    assert validate_controls(manifest, tmp_path).counts == {"mismatch": 1}
    case["rubric_sha256"] = "000000000000"
    write_json(manifest, data)
    assert "Expected rubric" in str(
        validate_controls(manifest, tmp_path).cases[0].error
    )


def test_cli_rejects_bad_inputs(manifest: Path, rubric: Path, tmp_path: Path) -> None:
    """Reject duplicate labels, unknown selections and overwriting old outputs."""
    runs = tmp_path / "runs"
    args = [
        "validate",
        "--manifest",
        str(manifest),
        "--rubric",
        str(rubric),
        "--runs-dir",
        str(runs),
    ]
    assert main([*args, "--out", str(manifest)]) == 2
    assert main([*args, "--case", "missing"]) == 2
    manifest.write_text(
        manifest.read_text().replace('"save":', '"save":"pass","save":')
    )
    assert main(args) == 2
    assert not runs.exists()


def test_chromium_controls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Check that only the reload reveals the lost setting and validate both builds."""
    runs = tmp_path / "runs"
    subprocess.run(
        [sys.executable, str(DEMO / "demo.py"), str(runs)], check=True, timeout=90
    )
    args = [
        "validate",
        "--manifest",
        str(DEMO / "controls.json"),
        "--rubric",
        str(DEMO / "settings.toml"),
        "--runs-dir",
        str(runs),
    ]
    output = runs / "report.json"
    assert main([*args, "--out", str(output)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == json.loads(output.read_text())
    assert report["counts"] == {"match": 2}, report["cases"]
    assert main([*args, "--require-review"]) == 2
    strict = json.loads(capsys.readouterr().out)
    assert strict["require_review"] and strict["cases"] == report["cases"]
    mutant = report["cases"][1]
    assert mutant["comparisons"][0]["actual"]["status"] == "fail"
    green, red = (0, 128, 0), (255, 0, 0)
    for case, after_reload in (("working", green), ("forgetful", red)):
        shots = runs / case / "cua_traces/settings/run_1/shots"
        for action, color in (("clicked", green), ("reloaded", after_reload)):
            with Image.open(shots / f"save-{action}.png") as image:
                assert image.convert("RGB").getpixel((150, 50)) == color
    review = write_json(
        tmp_path / "review.json",
        {
            "forgetful": {
                "review_key": mutant["review_key"],
                "criteria": {
                    "save": {
                        "outcome": "confirmed",
                        "evidence": "Green after Save, red after reload.",
                    }
                },
            }
        },
    )
    assert main([*args, "--require-review", "--review", str(review)]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["counts"] == {"match": 2}
