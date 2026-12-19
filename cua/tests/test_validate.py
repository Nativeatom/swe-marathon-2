"""Compare known labels against saved CUA reports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cua_verifier import load_rubric, validate_controls
from cua_verifier.cli import main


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


def test_matching_labels(
    manifest: Path,
    rubric: Path,
    details: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Check wildcard expansion, a partial match and the saved CLI report."""
    output = tmp_path / "check.json"
    args = [
        "validate",
        "--manifest",
        str(manifest),
        "--runs-dir",
        str(tmp_path),
        "--rubric",
        str(rubric),
        "--out",
        str(output),
    ]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == json.loads(output.read_text())
    assert report["counts"] == {"match": 2} and report["passed"]
    opened, saved = report["cases"][0]["comparisons"]
    assert opened["expected"] == "pass"
    assert saved["expected"] == saved["actual"]["status"] == "partial"
    assert saved["actual"]["shots_judged"] == ["after.png"]


def test_incomplete_batch(
    manifest: Path, rubric: Path, details: Path, tmp_path: Path
) -> None:
    """A missing case takes precedence over a mismatch without hiding it."""
    suite = json.loads(manifest.read_text())
    suite["cases"][0]["expected"] = {"save": "fail"}
    suite["cases"].append(
        {"id": "missing", "kind": "reference", "expected": {"*": "pass"}}
    )
    write_json(manifest, suite)
    report = validate_controls(manifest, tmp_path, rubric=rubric)
    assert report.counts == {"mismatch": 1}
    assert report.exit_code == 2 and report.cases[1].error
    selected = validate_controls(manifest, tmp_path, rubric=rubric, case_ids=["lost"])
    assert selected.exit_code == 1 and selected.counts == report.counts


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
