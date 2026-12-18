"""Exercise the author-side reference coverage command without a model or compiler."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/reference_coverage.py"


def trace(path: Path, *counts: int, checksum: str = "abc") -> Path:
    """Write a small gcovr trace with one executable line per count and return its path."""
    rows = [
        {"line_number": i, "count": count, "gcovr/md5": checksum}
        for i, count in enumerate(counts, 1)
    ]
    rows.append({"line_number": 100, "count": 7, "gcovr/excluded": True})
    path.write_text(
        json.dumps(
            {"gcovr/format_version": "0.6", "files": [{"file": "app.c", "lines": rows}]}
        )
    )
    return path


def run(*paths: Path) -> subprocess.CompletedProcess[str]:
    """Run the documented CLI on fixture paths and retain exit status and diagnostics."""
    return subprocess.run(
        [sys.executable, TOOL, *paths], check=False, capture_output=True, text=True
    )


def test_overlap_and_missing_counters(tmp_path: Path) -> None:
    """Only stages with observed hits contribute to the union of executable lines."""
    a = trace(tmp_path / "batch.json", 5, 0, 1, 0)
    b = trace(tmp_path / "gui.json", 0, 1, 2, 0)
    c = trace(tmp_path / "cua.json", 0, 0, 0, 0)
    result = json.loads(run(a, b, c).stdout)
    assert result["executable_lines"] == 4
    assert result["measured_union"] == 3
    assert result["files"]["app.c"] == {"total": 4, "hit": 3}
    assert result["stages"][a.name]["lines_hit"] == 2
    assert result["stages"][c.name]["status"] == "unverified"
    assert result["stages"][c.name]["lines_hit"] is None
    assert json.loads(run(c).stdout)["measured_union"] is None


@pytest.mark.parametrize(
    "problem", ["source", "missing", "duplicate", "summary", "negative"]
)
def test_incomparable_traces(tmp_path: Path, problem: str) -> None:
    """Mismatched source, ambiguous labels and invalid counters produce no report."""
    a = trace(tmp_path / "batch.json", 1, 0)
    b = tmp_path / "gui.json"
    if problem == "source":
        trace(b, 1, 0, checksum="different")
    elif problem == "missing":
        trace(b, 1)
    elif problem == "duplicate":
        b = a
    elif problem == "negative":
        trace(b, 1, -1)
    else:
        b.write_text('{"gcovr/summary_format_version": "0.6", "files": []}')
    result = run(a, b)
    assert result.returncode == 2 and not result.stdout
    assert "Traceback" not in result.stderr
