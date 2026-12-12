"""Describe a recording of the private cases, for metrics.json.

- The cases kept, by kind; the ones left out, by reason: a run took more than the recorder's
  margin, did not finish the same way twice or crashed, or the recorder's selection dropped them
  (recorder.select); and how each case was settled (recorder.settle).
- How long the kept cases' runs took.
- The recording compiler (`--build`, build.sh's build.txt: its link, its sha256, and its sha256
  without the build marker, which every build of the same sources logs), the build host, the
  recording's wall time and the sha256 of the kept ids, so that two builds can be compared.

usage: python3 recording.py <all cases.json> <kept cases.json> <expected.json> <report.json> <out.json> [--build <build.txt>]
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def describe(cases: list[dict], kept: list[dict], expected: dict, report: dict) -> dict:
    kind = {case["id"]: case.get("kind", "?") for case in cases}
    seconds = sorted(max(report["seconds"][case["id"]]) for case in kept)
    by_kind = lambda ids: dict(sorted(Counter(kind[i] for i in ids).items()))
    return {
        "cases_recorded": len(cases),
        "cases_kept": len(kept),
        "kinds_kept": by_kind(case["id"] for case in kept),
        "keep_seconds": report["keep_seconds"],
        "dropped_slow": by_kind(report["slow"]),
        "dropped_unsteady": by_kind(report["unsteady"]),
        "dropped_crashed": by_kind(report.get("crashed", [])),
        "dropped_perturbed": by_kind(report.get("perturbed", [])),
        "dropped_wrote": by_kind(report.get("wrote", [])),
        "retention": report.get("retention", {}),
        "modules": report.get("modules", {}),
        "roots": report.get("roots", []),
        "operations": report.get("operations", {}),
        "dropped_output_limit": by_kind(report.get("output_limit", [])),
        "dropped_memory_limit": by_kind(report.get("memory_limit", [])),
        "dropped_disk_limit": by_kind(report.get("disk_limit", [])),
        "keep_cpu": report.get("keep_cpu"),
        "host": report.get("host", {}),
        "wall_seconds": report.get("wall_seconds"),
        "kept_ids_sha256": report.get("kept_ids_sha256"),
        "dropped": {
            reason: by_kind(ids)
            for reason, ids in sorted(report.get("dropped", {}).items())
        },
        "settled": dict(sorted(Counter(report.get("settled", {}).values()).items())),
        "kept_seconds_max": seconds[-1] if seconds else 0.0,
        "kept_seconds_p99": seconds[int(0.99 * (len(seconds) - 1))] if seconds else 0.0,
        "kept_seconds_total": round(sum(seconds), 3),
    }


def main() -> None:
    args = sys.argv[1:]
    build = None
    if "--build" in args:
        at = args.index("--build")
        build = dict(
            line.split(" ", 1)
            for line in Path(args[at + 1]).read_text(encoding="utf-8").splitlines()
            if " " in line
        )
        del args[at : at + 2]
    cases, kept = (
        json.loads(Path(path).read_text(encoding="utf-8"))["cases"]
        for path in args[0:2]
    )
    expected, report = (
        json.loads(Path(path).read_text(encoding="utf-8")) for path in args[2:4]
    )
    described = describe(cases, kept, expected, report)
    if build is not None:
        described["build"] = build
    Path(args[4]).write_text(json.dumps(described, indent=1, sort_keys=True) + "\n")
    print(json.dumps(described, sort_keys=True))


if __name__ == "__main__":
    main()
