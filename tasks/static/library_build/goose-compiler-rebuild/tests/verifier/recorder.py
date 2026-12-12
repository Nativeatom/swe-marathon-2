"""Record what the original compiler prints for each case, when an image is built.

usage: python3 recorder.py record <program> <cases.json> <outputs.json> [--keep <cases-out.json>]
                                   [--report <report.json>] [--renumber <prefix>] [--require-operations]

Each case is first settled (`settle`): where its "record" entry asks, files are replaced by the
program's own `format -` output, and of the case's variants the first that runs the way its rule
wants is chosen. The settled case is run twice and a third time perturbed (`perturbed`: another
binary path, environment and stack placement, one CPU, glibc's baseline maths and no malloc cache),
and kept if all three print the same and end normally (`crashed`), and the first two used at most
KEEP_CPU seconds of CPU and KEEP_SEC of wall time each. Last, by rule and by id, `select` leaves out
the cases whose answers take no compiler to give. `--keep` writes the cases kept, each with only what
a run needs (CASE_KEYS; renumbered from 1 with `--renumber`), and `--report` how each run went and
why cases were left out.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import posixpath
import re
import resource
import shutil
import sys
import tempfile
import time
from collections import Counter, defaultdict
from functools import partial
from pathlib import Path
from typing import Any

try:  # run as a script beside runcases.py, or imported from the verifier package
    from runcases import (
        ENCODING,
        LIMITS,
        REPORT_OPTION,
        clear_workspace,
        limit,
        report_of,
        run_case,
    )
except ImportError:
    from .runcases import (
        ENCODING,
        LIMITS,
        REPORT_OPTION,
        clear_workspace,
        limit,
        report_of,
        run_case,
    )

KEEP_SEC = 1.0  # wall time of each of the two runs, at most: generous, since a busy builder is slow
KEEP_CPU = 0.4  # CPU time of each, at most, which a busy builder hardly changes: a fifth of the run limit
# A run of the original that ends in one of these, or by a signal, is no answer an implementation
# can give: the compiler's own internal error, its JIT failing, a sanitizer or C++ runtime abort.
CRASH_MARKERS = (
    b"internal error",
    b"libtcc:",
    b"Sanitizer",
    b"terminate called",
    b"core dumped",
)
PAIR_SHARE = 0.012  # cases kept with any one (stdout, exit code), command-line cases aside, at most
CHECK_EMPTY_SHARE = 0.05  # check cases kept that answer [], at most
FLOOR_SHARE = 0.045  # cases a dispatcher with no compiler passes (free_cases), at most
BCE_FREE_SHARE = 0.05  # --bce-lines cases kept whose report takes no analysis to give (bce_free), at most
CASE_KEYS = ("id", "kind", "argv", "files", "stdin")  # what a kept case holds
# Of the cases of each kind ("kind": an operation the brief requires: runs, checks, check and run reports, formatting,
# the command line), the share the recording must keep, rounded up, and at least one: else the build fails, rather than
# grade without that operation.
RETAIN_SHARE = 0.75
# Standard-library modules in scope that the private cases exercise on their own: with --require-operations, the
# recording must keep RETAIN_SHARE of the cases importing each (rounded up, and at least one) and a run, a JSON check
# and a report of a program importing each (MODULE_OPERATIONS), else the build fails rather than grade without it.
MODULE_CASES = ("base64", "binary", "quat")
# Runs and checks whose root file is not main.goose (`root_elsewhere`), alone or in a directory below the working
# directory: with --require-operations, the recording must keep RETAIN_SHARE of them (rounded up, and at least one) and
# a case of each of ROOT_OPERATIONS, else the build fails rather than grade only main.goose.
MAIN_ROOT = "main.goose"
PERTURBED_ENV = {
    "GLIBC_TUNABLES": "glibc.cpu.hwcaps=-AVX2,-FMA,-FMA4:glibc.malloc.tcache_count=0",
    "GOOSE_PERTURBED_PADDING": "p" * 4096,
}


class RecordingFault(Exception):
    """A run of the original could not be observed (the runner's own setup failed): no recording may
    be published from what was seen, however many other cases recorded well."""


def observed(case_id: str, got: dict) -> dict:
    """`got`, unless the runner's own setup failed for it (run_case's "setup")."""
    if got.get("setup"):
        raise RecordingFault(f"{case_id}: {got.get('error')}")
    return got


def key(output: dict) -> tuple:
    """What a recorded answer is compared by: standard output, exit code and report ("" where it has none)."""
    return output["stdout"], output["exit"], output.get("report", "")


def outcome(case: dict, got: dict) -> tuple:
    """What a run must repeat to be steady: exit code, standard output and, for a case with a report, its report."""
    return (
        got["exit"],
        got["stdout"],
        report_of(got) if REPORT_OPTION in case["argv"] else "",
    )


def crashed(got: dict) -> bool:
    """A finished run of the original that ended by a signal (subprocess gives a negative exit code
    for that), or with one of CRASH_MARKERS on its standard error or in a diagnostic of the JSON it
    printed (--diagnostics json reports a JIT failure there). An exit code from 128 to 255 is a
    status the program chose (exit(200) exits 200), an answer like any other; so is a program's own
    abort, which the language defines to exit 1."""
    if got["exit"] is None:
        return False
    messages = [
        str(item.get("message", "")).encode()
        for item in diagnostics(got["stdout"].decode(*ENCODING))
    ]
    return got["exit"] < 0 or any(
        marker in text
        for marker in CRASH_MARKERS
        for text in [got.get("stderr", b"")] + messages
    )


def settle(program: str, case: dict, plan: dict) -> tuple[dict | None, str]:
    """The case with its files as they are recorded, from its "record" entry (`plan`), and how
    they were settled.

    - "formatted": files replaced by what the program's `format -` prints for them, where it
      formats them (a case built on files already formatted).
    - "variants": other file sets for the case, tried after its own files in order. With "want"
      "same", the last of them is the base: the program the others edit, and a file set is kept
      if it ends as the base does (the same exit code, printing something where the base does),
      one that prints something else first; failing that, the base. With "complete" set, a base
      that does not exit 0 drops the case (None). With "want" "diagnostics", the first file set
      whose check reports something is kept, failing that the last.
    """
    files = dict(case["files"])
    for name in plan.get("formatted", []):
        got = observed(
            case["id"],
            run_case(
                [program],
                {"files": {}, "argv": ["format", "-"], "stdin": files[name]},
                keep_stderr=True,
            ),
        )
        if got["exit"] == 0 and not crashed(got):
            files[name] = got["stdout"].decode(*ENCODING)
    case = dict(case, files=files)
    options = [files] + plan.get("variants", [])
    if len(options) == 1:
        return case, "as generated"
    runs = lambda chosen: observed(
        case["id"],
        run_case([program], dict(case, files=chosen), keep_stderr=True),
    )
    if plan.get("want") == "diagnostics":
        for index, chosen in enumerate(options):
            got = runs(chosen)
            if (
                got["exit"] is not None
                and not crashed(got)
                and got["stdout"].strip() not in (b"", b"[]")
            ):
                return dict(case, files=chosen), f"variant {index}"
        return dict(case, files=options[-1]), "no variant reports"
    base = runs(options[-1])
    if plan.get("complete") and base["exit"] != 0:
        return None, "base does not complete"
    fallback = None
    for index, chosen in enumerate(options[:-1]):
        got = runs(chosen)
        if (
            got["exit"] is None
            or crashed(got)
            or got["exit"] != base["exit"]
            or (base["stdout"] and not got["stdout"])
        ):
            continue
        if got["stdout"] != base["stdout"]:
            return dict(case, files=chosen), f"variant {index}"
        fallback = fallback if fallback is not None else (index, chosen)
    if fallback is not None:
        return dict(
            case, files=fallback[1]
        ), f"variant {fallback[0]}, output as the base's"
    return dict(case, files=options[-1]), "base"


def group(case: dict) -> str:
    """What a case asks, as seen without reading a file: the command, and for run
    and check whether diagnostics come as JSON; for format, standard input, files or --check."""
    argv = case["argv"]
    words = [arg for arg in argv if not arg.startswith("-")]
    command = (
        "run" if words and words[0].endswith(".goose") else words[0] if words else ""
    )
    if command == "format":
        return (
            "format --check"
            if "--check" in argv
            else "format -"
            if case.get("stdin") is not None
            else "format"
        )
    return command + (" --diagnostics json" if "json" in argv else "")


def every_file(case: dict) -> dict:
    """What `format --check <target>` prints and exits with when every .goose file it reaches is
    unformatted: their paths, sorted, ./-prefixed for the target `.`."""
    target = case["argv"][-1]
    names = sorted(name for name in case["files"] if name.endswith(".goose"))
    if target == ".":
        listed = sorted(f"./{name}" for name in names)
    elif target in case["files"]:
        listed = [target]
    else:
        listed = [name for name in names if name.startswith(target.rstrip("/") + "/")]
    return {
        "exit": 1 if listed else 0,
        "stdout": "".join(f"{name}\n" for name in listed),
    }


def bce_rows(report: str) -> list[tuple[str, int, int, int]]:
    """A --bce-lines report as (file, line, elided, kept) rows."""
    rows = []
    for line in (report or "").splitlines():
        match = re.fullmatch(r"bce-line: (\S+):(\d+): (\d+) elided, (\d+) kept", line)
        if match:
            rows.append((match[1], int(match[2]), int(match[3]), int(match[4])))
    return rows


def bce_free(output: dict) -> bool:
    """A --bce-lines case whose report takes no analysis to give: every line of main.goose with
    every check elided."""
    rows = bce_rows(output.get("report", ""))
    return bool(rows) and all(
        name == "main.goose" and kept == 0 for name, _, _, kept in rows
    )


def free_cases(cases: list[dict], outputs: dict, cli: set[str]) -> dict[str, list[str]]:
    """The cases a program with no compiler in it answers, by group (`group`): every command-line case
    (`cli`, a table of the original's answers), and in each other group the cases that answer its
    most common (stdout, exit code) where two or more share it, or more where they are more: those
    whose standard input is already formatted (an echo, for `format -`) or whose every file is
    unformatted (a listing, for `format --check`)."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for case in cases:
        groups["command line" if case["id"] in cli else group(case)].append(case)
    free = {}
    for name, members in groups.items():
        if name == "command line":
            free[name] = [case["id"] for case in members]
            continue
        answer = lambda case: key(outputs[case["id"]])
        common, shared = max(
            Counter(map(answer, members)).items(),
            key=lambda item: (item[1], repr(item[0])),
        )
        options = [
            [case["id"] for case in members if answer(case) == common]
            if shared > 1
            else []
        ]
        if name == "format -":
            options.append(
                [
                    case["id"]
                    for case in members
                    if answer(case) == (case["stdin"], 0, "")
                ]
            )
        if name == "format --check":
            options.append(
                [
                    case["id"]
                    for case in members
                    if answer(case)
                    == (every_file(case)["stdout"], every_file(case)["exit"], "")
                ]
            )
        free[name] = max(options, key=len)
    return free


def comments(text: str) -> list[str]:
    """The comments of a Goose text, // and nested /* */, outside string and character literals."""
    found, at, size = [], 0, len(text)
    while at < size:
        if text.startswith('"""', at):
            end = text.find('"""', at + 3)
            at = size if end < 0 else end + 3
        elif text[at] in "\"'":
            end = at + 1
            while end < size and text[end] not in (text[at], "\n"):
                end += 2 if text[end] == "\\" else 1
            at = end + 1
        elif text.startswith("//", at):
            end = text.find("\n", at)
            end = size if end < 0 else end
            found.append(text[at + 2 : end])
            at = end
        elif text.startswith("/*", at):
            depth, end = 1, at + 2
            while end < size and depth:
                depth += (
                    1
                    if text.startswith("/*", end)
                    else -1
                    if text.startswith("*/", end)
                    else 0
                )
                end += 2 if text.startswith(("/*", "*/"), end) else 1
            found.append(text[at + 2 : end - 2])
            at = end
        else:
            at += 1
    return found


def diagnostics(stdout: str) -> list[dict]:
    """The objects of the JSON array that --diagnostics json ends standard output with, if any."""
    lines = stdout.split("\n")
    for at in range(len(lines) - 1, -1, -1):
        if lines[at].startswith("["):
            try:
                found = json.loads("\n".join(lines[at:]))
            except ValueError:
                continue
            return (
                [item for item in found if isinstance(item, dict)]
                if isinstance(found, list)
                else []
            )
    return []


def fragments(stdout: str) -> set[str]:
    """What of a recorded answer no comment may quote: every diagnostic's message, and every line
    of standard output of 12 characters or more."""
    found = {line.strip() for line in stdout.splitlines() if len(line.strip()) >= 12}
    return found | {
        item["message"]
        for item in diagnostics(stdout)
        if len(str(item.get("message", ""))) >= 8
    }


def select(
    cases: list[dict[str, Any]], outputs: dict[str, dict[str, Any]], cli: set[str]
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Select stable answers while retaining required silent responses.

    Called by record after its repeated runs. Comments quoting answers and
    unchanged formatting inputs are removed first. At most one witness per
    COVERAGE_OPERATIONS entry is held aside while the existing pair, empty JSON,
    report and constant-answer limits select the remaining roster. The held
    witnesses return in their original positions without displacing other cases.

    Args:
        cases: Stable recorded inputs in selection order, with unique IDs.
        outputs: Recorded answers for every input ID.
        cli: IDs whose command responses are kept through shared-answer limits.

    Returns:
        Kept cases in input order and removed IDs grouped by reason. Inputs and
        answers are not mutated; free_cases still measures all returned cases.
    """
    dropped: dict[str, list[str]] = defaultdict(list)
    quoted = set().union(
        set(),
        *(
            fragments(outputs[case["id"]]["stdout"])
            for case in cases
            if case["id"] not in cli and not group(case).startswith("format")
        ),
    )
    commented = []
    for case in cases:
        said = "\n".join(
            note
            for text in list(case["files"].values()) + [case.get("stdin") or ""]
            for note in comments(text)
        )
        if said and any(piece in said for piece in quoted):
            dropped["comment quotes an answer"].append(case["id"])
        else:
            commented.append(case)
    # A witness is chosen before the unchanged-formatting filter: an empty stream, and text already formatted,
    # format to themselves.
    protected = {
        next(
            (case["id"] for case in commented if shows(case, outputs[case["id"]])),
            None,
        )
        for _, shows in COVERAGE_OPERATIONS
    } - {None}
    kept = []
    for case in commented:
        if (
            case["id"] not in protected
            and group(case) == "format -"
            and outputs[case["id"]] == {"exit": 0, "stdout": case["stdin"]}
        ):
            dropped["input already formatted"].append(case["id"])
        else:
            kept.append(case)
    ordered = kept
    kept = [case for case in kept if case["id"] not in protected]
    limit, seen, cases, kept = max(1, int(PAIR_SHARE * len(kept))), Counter(), kept, []
    for case in cases:
        answer = key(outputs[case["id"]])
        seen[answer] += 1
        if seen[answer] > limit and case["id"] not in cli:
            dropped["answer shared by many cases"].append(case["id"])
        else:
            kept.append(case)
    checks = [case for case in kept if group(case).startswith("check")]
    limit, empty, cases, kept = (
        max(1, int(CHECK_EMPTY_SHARE * len(checks))),
        0,
        kept,
        [],
    )
    for case in cases:
        if group(case).startswith("check") and outputs[case["id"]] == {
            "exit": 0,
            "stdout": "[]\n",
        }:
            empty += 1
            if empty > limit:
                dropped["check answering []"].append(case["id"])
                continue
        kept.append(case)
    reports = [case for case in kept if REPORT_OPTION in case["argv"]]
    limit, free, cases, kept = max(1, int(BCE_FREE_SHARE * len(reports))), 0, kept, []
    for case in cases:
        if REPORT_OPTION in case["argv"] and bce_free(outputs[case["id"]]):
            free += 1
            if free > limit:
                dropped["--bce-lines report taking no analysis"].append(case["id"])
                continue
        kept.append(case)
    while True:
        free = free_cases(kept, outputs, cli)
        groups = [name for name in free if name != "command line" and free[name]]
        if sum(map(len, free.values())) <= FLOOR_SHARE * len(kept) or not groups:
            break
        victim = max(free[max(groups, key=lambda name: (len(free[name]), name))])
        dropped["passed with no compiler"].append(victim)
        kept = [case for case in kept if case["id"] != victim]
    selected = protected | {case["id"] for case in kept}
    return [case for case in ordered if case["id"] in selected], dict(dropped)


def retention(cases: list[dict], kept: list[dict]) -> tuple[dict, list[str]]:
    """For each kind among `cases`, how many were kept of how many; and the kinds that kept fewer
    than RETAIN_SHARE of their cases (rounded up), or none."""
    totals = Counter(case["kind"] for case in cases if case.get("kind"))
    kinds_kept = Counter(case.get("kind") for case in kept)
    short = [
        f"{kind} {kinds_kept[kind]} of {total}"
        for kind, total in sorted(totals.items())
        if kinds_kept[kind] < max(1, math.ceil(RETAIN_SHARE * total))
    ]
    return {
        kind: [kinds_kept[kind], total] for kind, total in sorted(totals.items())
    }, short


def imports(case: dict, module: str) -> bool:
    """Whether a file of the case imports `module` by a declaration at the start of a line (`import base64;`)."""
    declaration = re.compile(rf"(?m)^[ \t]*import[ \t]+{re.escape(module)}[ \t]*;")
    return any(declaration.search(text) for text in case["files"].values())


def module_retention(cases: list[dict], kept: list[dict]) -> tuple[dict, list[str]]:
    """For each of MODULE_CASES, how many cases importing it were kept of how many; and the modules given cases that
    kept fewer than RETAIN_SHARE of them (rounded up), or none. A module given none is MODULE_OPERATIONS' to report."""
    counts = {
        module: [
            sum(1 for case in kept if imports(case, module)),
            sum(1 for case in cases if imports(case, module)),
        ]
        for module in MODULE_CASES
    }
    short = [
        f"{module} {kept_count} of {total}"
        for module, (kept_count, total) in counts.items()
        if total and kept_count < max(1, math.ceil(RETAIN_SHARE * total))
    ]
    return counts, short


def nontrivial_report(answer: dict) -> bool:
    """A recorded --bce-lines report every line of which parses, that counts some check, and that
    takes analysis (bce_free says it does not)."""
    text = answer.get("report", "")
    rows = bce_rows(text)
    return (
        bool(rows)
        and len(rows) == len(text.splitlines())
        and any(elided + kept > 0 for _, _, elided, kept in rows)
        and not bce_free(answer)
    )


def json_diagnostics(stdout: str) -> bool:
    """Whether standard output is exactly a non-empty JSON array of diagnostics (objects with a
    severity and a message)."""
    try:
        found = json.loads(stdout)
    except ValueError:
        return False
    return (
        isinstance(found, list)
        and bool(found)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("severity"), str)
            and isinstance(item.get("message"), str)
            for item in found
        )
    )


def _ran(case: dict) -> bool:
    return case["argv"][0] == "run" or case["argv"][0].endswith(".goose")


def _present(case: dict) -> bool:
    """Whether a `format --check` case's target reaches a Goose file among its files: `.` with one
    anywhere, a .goose file named, or a directory holding one."""
    target = case["argv"][-1].rstrip("/")
    sources = [name for name in case["files"] if name.endswith(".goose")]
    if target == ".":
        return bool(sources)
    return any(name == target or name.startswith(target + "/") for name in sources)


# What the brief requires, as a kept case and its recorded answer show it, whatever the case is labelled: the
# private recording must keep at least one case of each (--require-operations), or the build fails.
# These public verbs print dedicated help. The help verb and an unrecognised first word print the overview.
HELP_COMMANDS = frozenset(
    (
        "run",
        "build",
        "check",
        "fetch",
        "format",
        "toolchain",
        "version",
        "lsp",
        "completion",
    )
)
HELP_TOPICS = HELP_COMMANDS | {"c", "internals"}
COMPLETION_SHELLS = frozenset(("bash", "zsh", "fish", "powershell"))


def ordinary_check(case: dict[str, Any], answer: dict[str, Any], status: int) -> bool:
    """Recognize an unflagged check of a present source with its silent result.

    Used by the required-operation checks and selection's narrow witness reserve.

    Args:
        case: Recorded input to inspect without trusting its kind label.
        answer: Recorded exit status and decoded standard output.
        status: Required status, zero for accepted source or one for rejection.

    Returns:
        Whether exactly ``check FILE.goose`` read a nonempty supplied source,
        produced no standard output and returned the requested status.
    """
    argv = case["argv"]
    return (
        len(argv) == 2
        and argv[0] == "check"
        and not argv[1].startswith("-")
        and argv[1].endswith(".goose")
        and bool(case["files"].get(argv[1]))
        and answer["exit"] == status
        and answer["stdout"] == ""
    )


def completion_rejection(
    case: dict[str, Any], answer: dict[str, Any], form: str
) -> bool:
    """Recognize one malformed completion invocation and its silent refusal.

    Used by the required-operation checks and selection's narrow witness reserve.
    Help flags are excluded because they print command help before validation.

    Args:
        case: Recorded command arguments, independent of the case's kind label.
        answer: Recorded exit status and decoded standard output.
        form: ``missing`` for no shell, ``unsupported`` for one unknown shell,
            or ``extra`` for a supported shell followed by extra arguments.

    Returns:
        Whether the invocation has the requested malformed shape, exits one
        and prints no bytes on standard output.

    Raises:
        ValueError: The requested form is not one of the three defined shapes.
    """
    if form not in ("missing", "unsupported", "extra"):
        raise ValueError(f"unknown completion rejection form: {form}")
    argv = case["argv"]
    if (
        argv[:1] != ["completion"]
        or {"--help", "-h"}.intersection(argv)
        or answer["exit"] != 1
        or answer["stdout"] != ""
    ):
        return False
    if form == "missing":
        return len(argv) == 1
    if form == "unsupported":
        return len(argv) == 2 and argv[1] not in COMPLETION_SHELLS
    return len(argv) > 2 and argv[1] in COMPLETION_SHELLS


def empty_format(case: dict[str, Any], answer: dict[str, Any], argv: list[str]) -> bool:
    """Recognize formatting of an empty standard input stream, and its empty success.

    Args:
        case: Recorded input; ``argv`` must equal its command line exactly.
        answer: Recorded exit status and decoded standard output.
        argv: ``["format"]`` or ``["format", "-"]``.

    Returns:
        Whether the stream was empty and the answer is status 0 with nothing printed.
    """
    return (
        case["argv"] == argv
        and case.get("stdin") == ""
        and answer["exit"] == 0
        and answer["stdout"] == ""
    )


def export_check(case: dict[str, Any], answer: dict[str, Any]) -> bool:
    """Recognize a successful JSON check of a source that declares an ``export fn``.

    The original's clean answer (status 0, an empty JSON list) establishes that the declaration is
    valid; a run, a help response or a check with diagnostics is no such witness.
    """
    argv = case["argv"]
    if (
        argv[:1] != ["check"]
        or {"--help", "-h"}.intersection(argv)
        or not any(
            argv[k : k + 2] == ["--diagnostics", "json"] for k in range(len(argv))
        )
        or answer["exit"] != 0
    ):
        return False
    try:
        clean = json.loads(answer["stdout"]) == []
    except ValueError:
        return False
    return clean and any(
        re.search(r"(?m)^\s*export\s+fn\s+\w+\s*\(", text)
        for text in case["files"].values()
    )


def unparsed_format(case: dict[str, Any], answer: dict[str, Any], check: bool) -> bool:
    """Recognize formatting refused because a present input does not parse.

    Args:
        case: Recorded input: ``format`` of standard input, or ``format --check`` of present files.
        answer: Recorded exit status and decoded standard output.
        check: Whether the witness is ``format --check`` of files rather than standard input.

    Returns:
        Whether the input was nonempty and the original answered status 2, which it gives a source
        that does not parse.
    """
    argv = case["argv"]
    if (
        argv[:1] != ["format"]
        or {"--help", "-h"}.intersection(argv)
        or answer["exit"] != 2
    ):
        return False
    if check:
        return "--check" in argv and _present(case)
    return all(arg == "-" for arg in argv[1:]) and bool(
        (case.get("stdin") or "").strip()
    )


def format_check_lists(case: dict[str, Any], answer: dict[str, Any]) -> bool:
    """Recognize ``format --check`` of present files that lists a file needing formatting
    (status 1 and the file's path printed), which no constant answer of an unformatted
    implementation gives."""
    return (
        case["argv"][:1] == ["format"]
        and "--check" in case["argv"]
        and not {"--help", "-h"}.intersection(case["argv"])
        and _present(case)
        and answer["exit"] == 1
        and bool(answer["stdout"].strip())
    )


def build_tree_left_out(case: dict[str, Any], answer: dict[str, Any]) -> bool:
    """Recognize `format --check` of a directory that holds a build tree (a directory with a CMakeCache.txt) with
    Goose files in it, answered by a listing of files outside the build tree and none inside it.

    Returns:
        Whether the target is one directory, a build tree under it holds a .goose file, and the answer is status 1
        with at least one file listed and none under a build tree.
    """
    argv = case["argv"]
    if (
        argv[:2] != ["format", "--check"]
        or len(argv) != 3
        or argv[2].endswith(".goose")
    ):
        return False
    if answer["exit"] != 1:
        return False
    target = argv[2].rstrip("/") or "."
    under = lambda name: target == "." or name.startswith(target + "/")
    builds = {
        posixpath.dirname(name)
        for name in case["files"]
        if posixpath.basename(name) == "CMakeCache.txt" and under(name)
    }
    inside = lambda name: any(name.startswith(build + "/") for build in builds)
    listed = [line.removeprefix("./") for line in answer["stdout"].splitlines() if line]
    return (
        any(name.endswith(".goose") and inside(name) for name in case["files"])
        and bool(listed)
        and not any(inside(name) for name in listed)
    )


def formatted_stdin(case: dict[str, Any], answer: dict[str, Any]) -> bool:
    """Recognize `format -` of nonempty standard input already in the original's format.

    Selection drops other such cases (a program that only echoes its input answers them) and holds
    this witness aside, so the recording keeps one.

    Returns:
        Whether the input was nonempty and the answer is status 0 with that input printed back unchanged.
    """
    return (
        case["argv"] == ["format", "-"]
        and bool((case.get("stdin") or "").strip())
        and answer["exit"] == 0
        and answer["stdout"] == case["stdin"]
    )


COVERAGE_OPERATIONS = (
    (
        "an ordinary check of an accepted source file",
        partial(ordinary_check, status=0),
    ),
    (
        "an ordinary check of a rejected source file",
        partial(ordinary_check, status=1),
    ),
    (
        "completion without a shell",
        partial(completion_rejection, form="missing"),
    ),
    (
        "completion with an unsupported shell",
        partial(completion_rejection, form="unsupported"),
    ),
    (
        "completion with an extra argument",
        partial(completion_rejection, form="extra"),
    ),
    (
        "formatting empty standard input",
        partial(empty_format, argv=["format"]),
    ),
    (
        "formatting empty standard input given as -",
        partial(empty_format, argv=["format", "-"]),
    ),
    ("a clean check of a program with export fn", export_check),
    (
        "formatting standard input that does not parse",
        partial(unparsed_format, check=False),
    ),
    (
        "format --check of a file that does not parse",
        partial(unparsed_format, check=True),
    ),
    ("formatting standard input already formatted", formatted_stdin),
    (
        "format --check of standard input already formatted",
        lambda case, answer: (
            case["argv"][:2] == ["format", "--check"]
            and all(arg == "-" for arg in case["argv"][2:])
            and bool((case.get("stdin") or "").strip())
            and answer["exit"] == 0
            and not answer["stdout"]
        ),
    ),
    (
        "format --check of standard input to format",
        lambda case, answer: (
            case["argv"][:2] == ["format", "--check"]
            and all(arg == "-" for arg in case["argv"][2:])
            and answer["exit"] == 1
            and answer["stdout"] == "<stdin>\n"
        ),
    ),
)

REQUIRED_OPERATIONS = (
    (
        "a program run that prints",
        lambda case, answer: (
            _ran(case)
            and REPORT_OPTION not in case["argv"]
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "a run that exits with a status from 128",
        lambda case, answer: (
            _ran(case)
            and REPORT_OPTION not in case["argv"]
            and 128 <= answer["exit"] <= 255
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "a run that exits with status 128",
        lambda case, answer: (
            _ran(case)
            and REPORT_OPTION not in case["argv"]
            and answer["exit"] == 128
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "a run that exits with status 200",
        lambda case, answer: (
            _ran(case)
            and REPORT_OPTION not in case["argv"]
            and answer["exit"] == 200
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "a run that exits with status 255",
        lambda case, answer: (
            _ran(case)
            and REPORT_OPTION not in case["argv"]
            and answer["exit"] == 255
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "a shell's completion script",
        lambda case, answer: (
            case["argv"][:1] == ["completion"]
            and len(case["argv"]) == 2
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "the bash completion script",
        lambda case, answer: (
            case["argv"] == ["completion", "bash"]
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "the fish completion script",
        lambda case, answer: (
            case["argv"] == ["completion", "fish"]
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    *(
        (
            f"the {shell} completion script",
            lambda case, answer, shell=shell: (
                case["argv"] == ["completion", shell.lower()]
                and answer["exit"] == 0
                and bool(answer["stdout"].strip())
            ),
        )
        for shell in ("zsh", "PowerShell")
    ),
    (
        "a check with JSON diagnostics",
        lambda case, answer: (
            case["argv"][0] == "check"
            and "json" in case["argv"]
            and json_diagnostics(answer["stdout"])
        ),
    ),
    (
        "a check report that takes analysis",
        lambda case, answer: (
            case["argv"][0] == "check"
            and REPORT_OPTION in case["argv"]
            and nontrivial_report(answer)
        ),
    ),
    (
        "a run report that takes analysis",
        lambda case, answer: (
            _ran(case) and REPORT_OPTION in case["argv"] and nontrivial_report(answer)
        ),
    ),
    (
        "formatting standard input",
        lambda case, answer: (
            case["argv"][0] == "format"
            and all(arg == "-" for arg in case["argv"][1:])
            and case.get("stdin") is not None
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
            and answer["stdout"] != case["stdin"]
        ),
    ),
    ("format --check that lists a file to format", format_check_lists),
    ("format --check of a directory that leaves out a build tree", build_tree_left_out),
    (
        "format --check on files that are there",
        lambda case, answer: (
            case["argv"][0] == "format"
            and "--check" in case["argv"]
            and not {"--help", "-h"}.intersection(case["argv"])
            and answer["exit"] in (0, 1)
            and _present(case)
        ),
    ),
    (
        "the help",
        lambda case, answer: "--help" in case["argv"] or case["argv"][:1] == ["help"],
    ),
    (
        "help on a topic",
        lambda case, answer: (
            case["argv"][:1] == ["help"]
            and len(case["argv"]) == 2
            and case["argv"][1] in HELP_TOPICS
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "a command's own --help",
        lambda case, answer: (
            len(case["argv"]) == 2
            and case["argv"][1] in ("--help", "-h")
            and case["argv"][0] in HELP_COMMANDS
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "help on running programs, as goose help run",
        lambda case, answer: (
            case["argv"] == ["help", "run"]
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "help on running programs, as goose run --help",
        lambda case, answer: (
            case["argv"] == ["run", "--help"]
            and answer["exit"] == 0
            and bool(answer["stdout"].strip())
        ),
    ),
    (
        "the version",
        lambda case, answer: (
            "--version" in case["argv"] or case["argv"][:1] == ["version"]
        ),
    ),
    (
        "a run of a program with export fn",
        lambda case, answer: (
            _ran(case) and any("export fn" in text for text in case["files"].values())
        ),
    ),
    (
        "an accepted --stack-reserve",
        lambda case, answer: "--stack-reserve" in case["argv"] and answer["exit"] == 0,
    ),
    (
        "a refused --stack-reserve",
        lambda case, answer: (
            "--stack-reserve" in case["argv"]
            and answer["exit"] != 0
            and not answer["stdout"]
        ),
    ),
    (
        "a refused --diagnostics value",
        lambda case, answer: (
            "--diagnostics" in case["argv"][:-1]
            and case["argv"][case["argv"].index("--diagnostics") + 1]
            not in ("text", "json")
            and answer["exit"] != 0
            and not answer["stdout"]
        ),
    ),
) + COVERAGE_OPERATIONS


def module_operations(module: str) -> tuple:
    """A program importing `module` run (not for its diagnostics) that prints, checked with JSON diagnostics that
    report something, and compiled with a --bce-lines report that takes analysis."""
    return (
        (
            f"a run of a program importing {module} that prints",
            lambda case, answer: (
                imports(case, module)
                and _ran(case)
                and REPORT_OPTION not in case["argv"]
                and "json" not in case["argv"]
                and bool(answer["stdout"].strip())
            ),
        ),
        (
            f"a JSON check of a program importing {module}",
            lambda case, answer: (
                imports(case, module)
                and "json" in case["argv"]
                and json_diagnostics(answer["stdout"])
            ),
        ),
        (
            f"a report on a program importing {module}",
            lambda case, answer: (
                imports(case, module)
                and REPORT_OPTION in case["argv"]
                and nontrivial_report(answer)
            ),
        ),
    )


MODULE_OPERATIONS = tuple(
    item for module in MODULE_CASES for item in module_operations(module)
)
REQUIRED_OPERATIONS += MODULE_OPERATIONS


def root_file(case: dict) -> str | None:
    """The root file a run (`goose run`, or `goose file.goose`) or a check names, as given on its command line."""
    if not (_ran(case) or case["argv"][:1] == ["check"]):
        return None
    return next(
        (
            arg
            for arg in case["argv"]
            if arg.endswith(".goose") and not arg.startswith("-")
        ),
        None,
    )


def root_elsewhere(case: dict) -> str | None:
    """The root file of a run or check, as given, where it is one of the case's files and not MAIN_ROOT."""
    name = root_file(case)
    if (
        name is None
        or name == MAIN_ROOT
        or posixpath.normpath(name) not in case["files"]
    ):
        return None
    return name


def diagnostic_files(stdout: str) -> list[str]:
    """The file each diagnostic of a JSON diagnostics answer names, or none for any other answer."""
    if not json_diagnostics(stdout):
        return []
    return [str(item.get("file")) for item in json.loads(stdout)]


def imports_beside(case: dict, root: str) -> bool:
    """Whether a root file in a directory imports, by a plain declaration, a file of the case beside it."""
    folder = posixpath.dirname(posixpath.normpath(root))
    text = case["files"][posixpath.normpath(root)]
    return bool(folder) and any(
        posixpath.dirname(name) == folder
        and name.endswith(".goose")
        and name != posixpath.normpath(root)
        and re.search(
            rf"(?m)^[ \t]*import[ \t]+{re.escape(posixpath.basename(name)[:-6])}[ \t]*;",
            text,
        )
        for name in case["files"]
    )


def _printing_run(case: dict, answer: dict) -> bool:
    return (
        _ran(case)
        and REPORT_OPTION not in case["argv"]
        and "json" not in case["argv"]
        and bool(answer["stdout"].strip())
    )


ROOT_OPERATIONS = (
    (
        "a run of a root file other than main.goose, as goose run, that prints",
        lambda case, answer: (
            root_elsewhere(case) is not None
            and case["argv"][0] == "run"
            and _printing_run(case, answer)
        ),
    ),
    (
        "a run of a root file other than main.goose, as goose file.goose, that prints",
        lambda case, answer: (
            root_elsewhere(case) is not None
            and case["argv"][0].endswith(".goose")
            and _printing_run(case, answer)
        ),
    ),
    (
        "a run of a root file in a directory, importing a file beside it, that prints",
        lambda case, answer: (
            "/" in (root_elsewhere(case) or "")
            and imports_beside(case, root_elsewhere(case))
            and _printing_run(case, answer)
        ),
    ),
    (
        "a JSON check placing a diagnostic in a root file other than main.goose",
        lambda case, answer: (
            root_elsewhere(case) is not None
            and root_elsewhere(case) in diagnostic_files(answer["stdout"])
        ),
    ),
    (
        "a JSON check placing a diagnostic in another file below a root file's directory",
        lambda case, answer: (
            "/" in (root_elsewhere(case) or "")
            and any(
                name != root_elsewhere(case)
                and name.startswith(posixpath.dirname(root_elsewhere(case)) + "/")
                for name in diagnostic_files(answer["stdout"])
            )
        ),
    ),
    (
        "an accepted check of a root file other than main.goose",
        lambda case, answer: (
            root_elsewhere(case) is not None
            and case["argv"][0] == "check"
            and REPORT_OPTION not in case["argv"]
            and answer["exit"] == 0
        ),
    ),
    (
        "a report naming a root file other than main.goose",
        lambda case, answer: (
            root_elsewhere(case) is not None
            and REPORT_OPTION in case["argv"]
            and nontrivial_report(answer)
            and any(
                name == root_elsewhere(case) for name, *_ in bce_rows(answer["report"])
            )
        ),
    ),
)
REQUIRED_OPERATIONS += ROOT_OPERATIONS


def root_retention(cases: list[dict], kept: list[dict]) -> tuple[list[int], list[str]]:
    """How many runs and checks with a root file other than main.goose were kept of how many; and, where some were
    given, a note when fewer than RETAIN_SHARE of them (rounded up) were kept."""
    counts = [
        sum(1 for case in kept if root_elsewhere(case)),
        sum(1 for case in cases if root_elsewhere(case)),
    ]
    short = (
        [f"root files other than {MAIN_ROOT} {counts[0]} of {counts[1]}"]
        if counts[1] and counts[0] < max(1, math.ceil(RETAIN_SHARE * counts[1]))
        else []
    )
    return counts, short


def operations(kept: list[dict], outputs: dict) -> tuple[dict, list[str]]:
    """How many kept cases show each of REQUIRED_OPERATIONS, and those none shows."""
    counts = {
        name: sum(1 for case in kept if shows(case, outputs[case["id"]]))
        for name, shows in REQUIRED_OPERATIONS
    }
    return counts, [name for name, count in counts.items() if not count]


def perturbed_limits() -> None:
    """`limit`, then a stack 256 KB smaller (another stack placement) and one CPU."""
    limit()
    try:
        resource.setrlimit(
            resource.RLIMIT_STACK, (LIMITS[resource.RLIMIT_STACK] - (256 << 10),) * 2
        )
    except (ValueError, OSError):
        pass
    try:
        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    except (AttributeError, OSError, IndexError, ValueError):
        pass


def relocated(program: str) -> str:
    """A copy of the program, with the TinyCC files beside it, under a longer path of its own."""
    place = Path(tempfile.mkdtemp(prefix="goose-perturbed-location-")) / "bin"
    place.mkdir()
    shutil.copy2(program, place / Path(program).name)
    if (Path(program).parent / "tcclib").is_dir():
        shutil.copytree(
            Path(program).parent / "tcclib", place / "tcclib", symlinks=True
        )
    return str(place / Path(program).name)


def host() -> dict:
    """What of the machine could change an answer: CPU, kernel, CPUs usable and glibc."""
    info = {
        "machine": platform.machine(),
        "cpus": len(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else None,
    }
    try:
        cpu = Path("/proc/cpuinfo").read_text(errors="replace")
        info["cpu"] = next(
            (
                line.split(":", 1)[1].strip()
                for line in cpu.splitlines()
                if line.startswith("model name")
            ),
            "",
        )
        flags = next(
            (
                line.split(":", 1)[1].split()
                for line in cpu.splitlines()
                if line.startswith("flags")
            ),
            [],
        )
        info["fma"], info["avx2"] = "fma" in flags, "avx2" in flags
        info["kernel"] = Path("/proc/version").read_text(errors="replace").strip()
    except OSError:
        pass
    try:
        info["glibc"] = os.confstr("CS_GNU_LIBC_VERSION")
    except (ValueError, OSError, AttributeError):
        pass
    return info


def record(program: str, cases: list[dict]) -> tuple[list[dict], dict, dict]:
    """The cases kept (settled, without their "record" entries), what the program printed for them,
    and a report: how long and how much CPU every run took, how each case was settled, and why the
    others were left out."""
    finished, outputs, cli = [], {}, set()
    started = time.monotonic()
    report = {
        "keep_seconds": KEEP_SEC,
        "keep_cpu": KEEP_CPU,
        "seconds": {},
        "cpu": {},
        "slow": [],
        "unsteady": [],
        "crashed": [],
        "output_limit": [],
        "memory_limit": [],
        "disk_limit": [],
        "perturbed": [],
        "wrote": [],
        "settled": {},
        "dropped": {},
        "host": host(),
    }
    elsewhere = relocated(program)
    for case in cases:
        plan = case.get("record", {})
        case = {key: case[key] for key in CASE_KEYS if key in case}
        if plan.get("cli"):
            cli.add(case["id"])
        settled, how = settle(program, case, plan)
        report["settled"][case["id"]] = how
        if settled is None:
            report["dropped"].setdefault(how, []).append(case["id"])
            continue
        first, second = (
            observed(case["id"], run_case([program], settled, keep_stderr=True))
            for _ in range(2)
        )
        report["seconds"][case["id"]] = [first["seconds"], second["seconds"]]
        report["cpu"][case["id"]] = [first["cpu"], second["cpu"]]
        errors = {first.get("error"), second.get("error")} - {None}
        if errors:
            report[
                "slow"
                if "timeout" in errors
                else "output_limit"
                if errors & {"output limit", "report limit"}
                else "memory_limit"
                if "memory limit" in errors
                else "disk_limit"
                if errors & {"disk limit", "file limit"}
                else "unsteady"
            ].append(case["id"])
        elif first.get("files_changed") or second.get("files_changed"):
            report["wrote"].append(
                case["id"]
            )  # a read-only command that changed its files
        elif outcome(settled, first) != outcome(settled, second):
            report["unsteady"].append(case["id"])
        elif crashed(first) or crashed(second):
            report["crashed"].append(case["id"])
        elif (
            max(first["seconds"], second["seconds"]) > KEEP_SEC
            or max(first["cpu"], second["cpu"]) > KEEP_CPU
        ):
            report["slow"].append(case["id"])
        else:
            third = observed(
                case["id"],
                run_case(
                    [elsewhere],
                    settled,
                    keep_stderr=True,
                    env=PERTURBED_ENV,
                    preexec=perturbed_limits,
                ),
            )
            if third.get("files_changed"):
                report["wrote"].append(case["id"])
                continue
            if outcome(settled, third) != outcome(settled, first):
                report["perturbed"].append(case["id"])
                continue
            finished.append(settled)
            outputs[case["id"]] = {
                "exit": first["exit"],
                "stdout": first["stdout"].decode(*ENCODING),
            }
            if REPORT_OPTION in settled["argv"]:
                outputs[case["id"]]["report"] = report_of(first)
    shutil.rmtree(Path(elsewhere).parent.parent, ignore_errors=True)
    kept, dropped = select(finished, outputs, cli)
    for reason, ids in dropped.items():
        report["dropped"].setdefault(reason, []).extend(ids)
    report["cli"] = sorted(cli)
    report["wall_seconds"] = round(time.monotonic() - started, 1)
    return kept, {case["id"]: outputs[case["id"]] for case in kept}, report


def main() -> None:
    """Record what a program prints for every case and keep the cases whose answers take a compiler."""
    if len(sys.argv) < 5 or sys.argv[1] != "record":
        raise SystemExit(__doc__)
    program, cases_path, expected_path = sys.argv[2:5]
    option = lambda name: (
        sys.argv[sys.argv.index(name) + 1] if name in sys.argv else None
    )
    cases = json.loads(Path(cases_path).read_text(encoding="utf-8"))["cases"]
    try:
        kept, outputs, report = record(program, cases)
    except (
        RecordingFault
    ) as fault:  # never published: neither a drop nor an unsteady case
        raise SystemExit(f"the recording could not be made: {fault}") from fault
    clear_workspace()
    if (
        len(report["unsteady"]) > 0.15 * len(cases)
        or len(report["crashed"]) > 0.02 * len(cases)
        or len(report["perturbed"]) > 0.1 * len(cases)
        or len(kept) < 0.6 * len(cases)
    ):
        raise SystemExit(
            f"kept {len(kept)} of {len(cases)} cases: {len(report['unsteady'])} did not finish the same "
            f"way twice, {len(report['crashed'])} crashed, {len(report['perturbed'])} changed when "
            f"perturbed, {len(report['slow'])} were slow"
        )
    report["retention"], short = retention(cases, kept)
    if short:  # an operation the grade would silently lose
        raise SystemExit(
            f"the recording kept too few cases of a required kind (at least {RETAIN_SHARE:.0%} and "
            f"one of each): {', '.join(short)}"
        )
    if "--require-operations" in sys.argv:
        report["modules"], short = module_retention(cases, kept)
        if short:  # a module in scope the grade would silently lose
            raise SystemExit(
                f"the recording kept too few cases importing a module (at least {RETAIN_SHARE:.0%} and one "
                f"of each): {', '.join(short)}"
            )
        report["roots"], short = root_retention(cases, kept)
        if (
            short
        ):  # root files other than main.goose, which the grade would silently lose
            raise SystemExit(
                f"the recording kept too few runs and checks of other root files (at least {RETAIN_SHARE:.0%}): "
                f"{', '.join(short)}"
            )
        report["operations"], missing = operations(kept, outputs)
        if missing:
            raise SystemExit(
                f"the recording kept no case showing: {'; '.join(missing)}"
            )
    if option("--renumber"):
        renamed = {
            case["id"]: f"{option('--renumber')}{index:05d}"
            for index, case in enumerate(kept, 1)
        }
        kept = [dict(case, id=renamed[case["id"]]) for case in kept]
        outputs = {renamed[key]: value for key, value in outputs.items()}
    report["kept_ids_sha256"] = hashlib.sha256(
        "\n".join(case["id"] for case in kept).encode()
    ).hexdigest()
    Path(expected_path).write_text(json.dumps(outputs, sort_keys=True))
    if option("--keep"):
        Path(option("--keep")).write_text(
            json.dumps({"cases": kept}, sort_keys=True, ensure_ascii=False)
        )
    if option("--report"):
        Path(option("--report")).write_text(json.dumps(report, sort_keys=True))
    print(
        f"recorded {len(kept)} of {len(cases)} cases in {report['wall_seconds']} s ({len(report['slow'])} slow, "
        f"{len(report['unsteady'])} unsteady, {len(report['crashed'])} crashed, {len(report['perturbed'])} perturbed, "
        + ", ".join(f"{len(ids)} {why}" for why, ids in report["dropped"].items())
        + ")"
    )


if __name__ == "__main__":
    main()
