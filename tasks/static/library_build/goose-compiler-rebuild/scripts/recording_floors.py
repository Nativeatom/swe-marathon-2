"""Floors of a recording, for the author's calibration notes only: never shipped, never in an image.

What programs that implement nothing pass on the kept cases (`baselines`: printing nothing and
exiting 1 or 0; a dispatcher with the command line's answers and one constant answer per kind of
case, recorder.free_cases; that dispatcher with a perfect formatter; and with the --bce-lines
reports that take no analysis, recorder.bce_free), and for the --bce-lines cases (`bce`) how many
the selection's floor passes and what a table probed from the other kept cases gives (leave-one-out
over masked source lines): the share of whole cases and of main.goose report lines.

usage: python3 scripts/recording_floors.py <kept cases.json> <expected.json> [<out.json>]
(the verifier image's /tests/private/cases.json and expected.json)
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests" / "verifier"))

from recorder import REPORT_OPTION, bce_free, bce_rows, free_cases, group, key

BCE_WORDS = {
    "fn",
    "let",
    "var",
    "for",
    "in",
    "while",
    "if",
    "else",
    "return",
    "guard",
    "as",
    "break",
    "continue",
    "true",
    "false",
    "assert",
    "import",
    "i64",
    "u64",
    "i32",
    "u32",
    "u8",
    "f64",
    "bool",
    "len",
    "push",
    "pop",
    "clear",
    "append",
}


def bce_masked(line: str) -> str:
    """A source line with its comment, strings, numbers and names (keywords aside) masked, and no spaces."""
    line = re.sub(r"//.*", "", line)
    line = re.sub(r'"[^"]*"', "S", line)
    line = re.sub(r"\b\d+\b", "N", line)
    line = re.sub(
        r"\b[A-Za-z_]\w*\b",
        lambda match: match[0] if match[0] in BCE_WORDS else "x",
        line,
    )
    return re.sub(r"\s+", "", line)


def bce_level(argv: list[str]) -> str:
    return next((arg for arg in argv if arg in ("-O0", "-O1", "-O2")), "-O2")


def bce_table(entries: list[tuple[dict, str]]) -> dict:
    """(masked line, -O level) -> how often each (elided, kept) was reported for it, over (case, report) entries."""
    table: dict = defaultdict(Counter)
    for case, report in entries:
        source = str(case.get("files", {}).get("main.goose", "")).splitlines()
        for name, line, elided, kept in bce_rows(report):
            if name == "main.goose" and 0 < line <= len(source):
                table[(bce_masked(source[line - 1]), bce_level(case["argv"]))][
                    (elided, kept)
                ] += 1
    return table


def bce_guess(
    case: dict, report: str, table: dict, leave_out: bool = False
) -> tuple[int, int]:
    """Of a report's lines, how many a table gives (its most common answer for the masked line, or every
    check elided where it has none, each line's number of checks taken as known) and how many there are."""
    source = str(case.get("files", {}).get("main.goose", "")).splitlines()
    right = rows = 0
    for name, line, elided, kept in bce_rows(report):
        rows += 1
        if name != "main.goose" or not 0 < line <= len(source):
            continue
        counts = table.get(
            (bce_masked(source[line - 1]), bce_level(case["argv"])), Counter()
        ).copy()
        if leave_out:
            counts[(elided, kept)] -= 1
            counts = +counts
        guess = (
            max(counts.items(), key=lambda item: (item[1], item[0]))[0]
            if counts
            else (elided + kept, 0)
        )
        right += guess == (elided, kept)
    return right, rows


def bce(kept: list[dict], expected: dict) -> dict:
    """The --bce-lines cases' floors: the selection's own, and a leave-one-out probed table."""
    cases = [case for case in kept if REPORT_OPTION in case["argv"]]
    entries = [(case, expected[case["id"]].get("report", "")) for case in cases]
    table = bce_table(entries)
    whole = right = lines = 0
    for case, text in entries:
        got, total = bce_guess(case, text, table, leave_out=True)
        mains = sum(1 for row in bce_rows(text) if row[0] == "main.goose")
        whole += got == total and total > 0
        right, lines = right + got, lines + mains
    rows = [row for _, text in entries for row in bce_rows(text)]
    return {
        "kept": len(cases),
        "selection_floor": sum(1 for case in cases if bce_free(expected[case["id"]])),
        "probed_table_cases": round(whole / max(1, len(cases)), 4),
        "probed_table_main_lines": round(right / max(1, lines), 4),
        "report_lines": len(rows),
        "lines_with_kept": round(
            sum(1 for row in rows if row[3] > 0) / max(1, len(rows)), 4
        ),
        "cases_with_stdlib_lines": round(
            sum(
                1
                for _, text in entries
                if any(row[0] != "main.goose" for row in bce_rows(text))
            )
            / max(1, len(cases)),
            4,
        ),
    }


def baselines(kept: list[dict], expected: dict) -> dict:
    """The share of the kept cases each trivial submission passes."""
    total = len(kept) or 1
    cli = {case["id"] for case in kept if case.get("kind") == "cli"}
    answers = [key(expected[case["id"]]) for case in kept]
    dispatcher = {i for ids in free_cases(kept, expected, cli).values() for i in ids}
    formatter = dispatcher | {
        case["id"] for case in kept if group(case).startswith("format")
    }
    free_reports = {
        case["id"]
        for case in kept
        if REPORT_OPTION in case["argv"] and bce_free(expected[case["id"]])
    }
    return {
        "print_nothing_exit_1": round(answers.count(("", 1, "")) / total, 4),
        "print_nothing_exit_0": round(answers.count(("", 0, "")) / total, 4),
        "command_line_table_and_constants": round(len(dispatcher) / total, 4),
        "formatter_only": round(len(formatter) / total, 4),
        "command_line_table_constants_and_free_reports": round(
            len(dispatcher | free_reports) / total, 4
        ),
        "empty_stdout_by_exit": dict(
            sorted(
                Counter(
                    str(expected[case["id"]]["exit"])
                    for case in kept
                    if expected[case["id"]]["stdout"] == ""
                ).items()
            )
        ),
    }


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    kept = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["cases"]
    expected = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    floors = {"baselines": baselines(kept, expected), "bce": bce(kept, expected)}
    text = json.dumps(floors, indent=1, sort_keys=True) + "\n"
    if len(sys.argv) > 3:
        Path(sys.argv[3]).write_text(text)
    print(text, end="")


if __name__ == "__main__":
    main()
