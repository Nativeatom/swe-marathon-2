"""Summarize gcovr JSON traces from separate grading stages on one reference build."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

type Line = tuple[str, int]


def read_trace(raw: bytes) -> tuple[dict[Line, str], set[Line]]:
    """Index executable locations and hits in a full gcovr trace.

    Args:
        raw: Output of gcovr --json, with per-line source checksums.

    Returns:
        Source checksums by file and line, and the subset with positive counts.

    Raises:
        ValueError: The trace is empty, ambiguous or lacks line-level data.
    """
    data = json.loads(raw)
    if not isinstance(data, dict) or "gcovr/format_version" not in data:
        raise ValueError("Expected gcovr --json output, not a summary")
    source: dict[Line, str] = {}
    hits: set[Line] = set()
    for file in data["files"]:
        for row in file["lines"]:
            if row.get("gcovr/excluded") or row.get("gcovr/noncode"):
                continue
            key = file["file"], row["line_number"]
            checksum = row.get("gcovr/md5")
            count = row["count"]
            if not checksum or key in source or type(count) is not int or count < 0:
                raise ValueError(f"Invalid line data for {key}")
            source[key] = checksum
            if count:
                hits.add(key)
    if not source:
        raise ValueError("No executable lines in trace")
    return source, hits


def summarize(paths: list[Path]) -> dict:
    """Compare stages without double-counting shared paths or inferring absent hits.

    Args:
        paths: One full trace per stage. Basenames identify stages in the report.

    Returns:
        Measured union and per-file counts. A trace with no hits is inconclusive
        because a killed application can leave every counter at zero.

    Raises:
        ValueError: Missing, invalid or incomparable traces.
        OSError: A trace cannot be read.
    """
    stages = {}
    baseline = None
    covered: set[Line] = set()
    for path in paths:
        if path.name in stages:
            raise ValueError(f"Duplicate stage filename: {path.name}")
        raw = path.read_bytes()
        try:
            source, hits = read_trace(raw)
        except (KeyError, TypeError, AttributeError, ValueError) as error:
            raise ValueError(f"{path.name}: invalid gcovr trace ({error})") from error
        if baseline is not None and source != baseline:
            raise ValueError(
                f"{path.name}: executable lines or source checksums differ"
            )
        baseline = source
        covered.update(hits)
        stages[path.name] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "lines_hit": len(hits) if hits else None,
            "status": "measured" if hits else "unverified",
        }
    if baseline is None:
        raise ValueError("Supply at least one trace")
    totals = Counter(name for name, _ in baseline)
    counts = Counter(name for name, _ in covered)
    return {
        "version": 1,
        "stages": stages,
        "executable_lines": len(baseline),
        "measured_union": len(covered) if covered else None,
        "files": {
            name: {"total": total, "hit": counts[name] if covered else None}
            for name, total in sorted(totals.items())
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("traces", metavar="TRACE", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        print(json.dumps(summarize(args.traces), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
