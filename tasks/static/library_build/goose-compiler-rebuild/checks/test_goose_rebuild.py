"""Development checks: the original is built hardened, identically by both images and the reference
solution; the verifier counts what a submission does as that submission's failed cases; the cases are
reproducible, unknown to the agent, built so that their answers differ from upstream's, and their format
inputs keep every token and carry comments."""

from __future__ import annotations

import concurrent.futures
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import textwrap
import threading
import time
import tomllib
import uuid
import warnings
from pathlib import Path

TASK = Path(__file__).resolve().parent.parent


def flat(text: str) -> str:
    """Text without whitespace or shell line continuations, so that source checks hold however a
    line is wrapped."""
    return re.sub(r"\s+", "", text.replace("\\\n", " "))


STEP = TASK
SCRIPTS = TASK / "scripts"
RUNNER = STEP / "tests" / "verifier" / "runcases.py"
RECORDER = STEP / "tests" / "verifier" / "recorder.py"
HARDENING = TASK / "common" / "hardening"

RUN_PROGRAM = (
    "import std;\n// prints the sum\nfn main() {\n    var total = 0;\n    for i in 0..{n} {\n        total += i * 2;\n"
    "    }\n    print(total);\n}\n"
)
ERROR_PROGRAM = (
    "// error: expected a value of type i32, got const u8[:]\n// the literal is text\nfn main() {\n"
    '    let x: i32 = "a{n}";\n    print(x);\n}\n'
)
SHOWN = (
    "fn shown_helper(shown_value: i64) -> i64 {\n    return shown_value * 3;\n}\n\nfn main() {\n"
    "    let shown_total = shown_helper(4);\n    let shown_more = shown_total + 1;\n    print(shown_total, shown_more);\n}\n"
)


def visible(key: str) -> bool:
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF < 0.15


def private_name(stem: str, directory: str) -> str:
    """A file name in test/<directory> whose key lands on the private side."""
    return next(
        f"{stem}{n}.goose"
        for n in range(100)
        if not visible(f"test/{directory}/{stem}{n}.goose")
    )


def checkout(tmp_path: Path) -> Path:
    """A small upstream tree with every kind of program the generator takes, and three private
    programs that shipped files also hold: in a design note, in the README and in the standard library."""
    root = tmp_path / "goose"
    for directory in (
        "test/codegen",
        "test/typing",
        "test/stdlib",
        "test/syntax/ns",
        "test/errors_tc",
        "test/expected",
        "test/gfx",
        "bench/goose",
        "samples",
        "docs/design",
        "stdlib",
    ):
        (root / directory).mkdir(parents=True, exist_ok=True)
    for index in range(40):
        directory = "codegen" if index % 2 else "typing"
        (root / "test" / directory / f"prog{index}.goose").write_text(
            RUN_PROGRAM.replace("{n}", str(index + 3))
        )
        (root / "test" / "expected" / f"prog{index}.out").write_text("0\n")
        (root / "test" / "errors_tc" / f"bad{index}.goose").write_text(
            ERROR_PROGRAM.replace("{n}", str(index))
        )
    for index in range(12):
        (root / "test" / "stdlib" / f"lib{index}.goose").write_text(
            f'import std;\nimport json;\n\nfn main() {{\n    let text = "[{index}, 2]";\n    print(text.len);\n}}\n'
        )
        (root / "test" / "expected" / f"lib{index}.out").write_text("6\n")
        (root / "bench" / "goose" / f"work{index}.goose").write_text(
            f"import rng;\n\nlet N = {100000 + index}; // BENCH_N\n\nfn main() {{\n    var x: u64 = {7 + index};\n"
            f"    for i in 0..N {{ x = xs_next(x); }}\n    print(x);\n}}\n"
        )
    (root / "bench" / "goose" / "rng.goose").write_text(
        "fn xs_next(x: u64) -> u64 {\n    var v = x;\n    v ^= v << 13;\n    v\n}\n"
    )
    (root / "test" / "typing" / "warned.goose").write_text(
        "// warning: unused\nfn main() {\n    let unused = 3;\n}\n"
    )
    (root / "test" / "expected" / "warned.out").write_text("")
    (root / "test" / "syntax" / "uses_tally.goose").write_text(
        "import ns.tally;\n\nfn main() {\n    print(tally_count(3));\n}\n"
    )
    (root / "test" / "syntax" / "ns" / "tally.goose").write_text(
        "fn tally_count(n: i64) -> i64 {\n    return n + 1;\n}\n"
    )
    (root / "test" / "expected" / "uses_tally.out").write_text("4\n")
    (root / "test" / "gfx" / "draw.goose").write_text("import gfx;\nfn main() {}\n")
    (root / "test" / "codegen" / "skip.goose").write_text("// no-jit\nfn main() {}\n")
    (root / "test" / "codegen" / "threads.goose").write_text(
        "thread_fn w() {}\nfn main() { thread_wait(thread_spawn(w)); }\n"
    )
    (root / "test" / "expected" / "threads.out").write_text("")
    (root / "test" / "expected" / "skip.out").write_text("")
    # Three private programs that a shipped file also holds, comments and layout aside.
    leaked = {
        "typing": ("design_marker", "docs/design/notes.md"),
        "codegen": ("readme_marker", "README.md"),
    }
    for directory, (marker, shipped) in leaked.items():
        name = private_name(marker, directory)
        program = f"fn main() {{\n    let {marker} = 5;\n    print({marker} + 1);\n}}\n"
        (root / "test" / directory / name).write_text(program)
        (root / "test" / "expected" / name.replace(".goose", ".out")).write_text("6\n")
        (root / shipped).write_text(
            f"Notes.\n\n```goose\n// the original\n{program.replace('    ', '  ')}```\n"
        )
    name = private_name("stdlib_marker", "typing")
    (root / "test" / "typing" / name).write_text(
        "fn main() {\n    let stdlib_marker = 2;\n    print(stdlib_marker);\n}\n"
    )
    (root / "test" / "expected" / name.replace(".goose", ".out")).write_text("2\n")
    (root / "stdlib" / "std.goose").write_text(
        "// std\nfn helper_in_std(x: i64) -> i64 { x }\nfn main() {\n    let stdlib_marker = 2;\n"
        "    print(stdlib_marker);\n}\n"
    )
    for module in ("json", "os", "ffi"):
        (root / "stdlib" / f"{module}.goose").write_text(
            f"// {module}\nfn {module}_entry() {{}}\n"
        )
    kostya = root / "bench" / "kostya" / "goose" / "src"
    kostya.mkdir(parents=True)
    (kostya / "main.goose").write_text(
        "import std;\nimport os;\nimport bench;\nimport helper;\nimport small;\n\nfn dispatch(b: Bench&) -> u32, bool {\n"
        '    let n = b.name;\n    if n == "Small::One" || n == "Small::Two" {\n        var s = small::new_small();\n'
        "        return execute(b, s, small::prepare, small::run, small::checksum), true;\n    }\n    return 0, false;\n}\n\n"
        "fn main() { run_main(dispatch); }\n"
    )
    (kostya / "small.goose").write_text(
        "namespace small;\n\nimport std;\nimport bench;\nimport helper;\n\nstruct Small { total: u32 }\n\n"
        'fn new_small() -> Small { Small { total: config_i64("Small::One", "size") as u32 } }\n\n'
        "fn prepare(s: Small&) { s.total += 1; }\n\nfn run(s: Small&, iteration_id: i64) {\n    s.total += 7;\n}\n\n"
        "fn checksum(s: Small&) -> u32 { s.total }\n"
    )
    (kostya / "helper.goose").write_text(
        "import std;\n\nfn reset() {}\n\n// --- exact fixed-point float text ----\n\n"
        "extern fn frexp(x: f64, e: i32&) -> f64;\n"
    )
    (kostya / "bench.goose").write_text("import os;\n")
    (root / "samples" / "hello.goose").write_text(SHOWN)
    (root / "docs" / "reference.md").write_text(
        "Text.\n\n```goose\n"
        + SHOWN.replace("shown_", "shown_doc_")
        + "```\n\n<!-- fragment -->\n```goose\nlet y = 3;\n```\n"
    )
    return root


def generate(
    tmp_path: Path, seed: int, root: Path | None = None
) -> tuple[list[dict], list[dict], dict]:
    root = root or (
        tmp_path / "goose" if (tmp_path / "goose").exists() else checkout(tmp_path)
    )
    private, visible_out = tmp_path / f"p{seed}.json", tmp_path / f"v{seed}.json"
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPTS / "make_cases.py"),
            str(root),
            "--count",
            "240",
            "--seed",
            str(seed),
            "--visible",
            "40",
            "--out-private",
            str(private),
            "--out-visible",
            str(visible_out),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    return (
        json.loads(private.read_text())["cases"],
        json.loads(visible_out.read_text())["cases"],
        json.loads(done.stdout),
    )


def scripts_call(code: str, *args: str) -> str:
    """Run `code` with the task's scripts importable, in a process of its own (another task's
    scripts have the same module names)."""
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            f"import sys; sys.path.insert(0, {str(SCRIPTS)!r})\n" + code,
            *args,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    return done.stdout


def inputs(case: dict) -> list[str]:
    return list(case["files"].values()) + ([case["stdin"]] if case["stdin"] else [])


# ---------------------------------------------------------------- cases


def test_cases_are_reproducible_and_carry_comments_only_where_formatted(tmp_path):
    private, visible_cases, _summary = generate(tmp_path, 5)
    again, _, _ = generate(tmp_path, 5)
    assert private == again and generate(tmp_path, 6)[0] != private
    assert len(private) == 200 and len(visible_cases) == 40
    assert all(case["id"].startswith("P") for case in private) and all(
        case["id"].startswith("E") for case in visible_cases
    )
    assert {"run", "library", "modules", "rejected", "check", "format", "cli"} <= {
        case["kind"] for case in private
    }
    assert all("kind" not in case and "upstream" not in case for case in visible_cases)
    for case in private + visible_cases:
        texts = inputs(case)
        if (
            case["argv"][0] == "format"
            and case["argv"][1:2] != ["--help"]
            and "missing.goose" not in case["argv"]
        ):
            assert all("//" in text or "/*" in text for text in texts), case
        else:  # the error tests name their errors in comments, and run tests their output
            assert not any(
                "//" in text or "/*" in text
                for text in texts
                + [
                    text
                    for variant in case.get("record", {}).get("variants", [])
                    for text in variant.values()
                ]
            ), case
        assert not any(
            re.search(
                r"\b(extern|thread_fn|thread_spawn)\b|import (gfx|os|ffi)\b", text
            )
            for text in texts
        )
        assert not any("no-jit" in text for text in texts)
    assert any(len(case["files"]) > 1 and case["kind"] == "modules" for case in private)
    assert all(
        case["argv"][2:4] == ["--diagnostics", "json"]
        or case["argv"] == ["run", "main.goose"]
        for case in private
        if case["kind"] == "rejected"
    )
    rejected = [
        case
        for case in private + visible_cases
        if case["argv"][:2] == ["run", "main.goose"]
        and any(text.count('"a') for text in case["files"].values())
    ]
    assert sum(case["argv"] == ["run", "main.goose"] for case in rejected) <= max(
        1, len(rejected) // 10
    )
    assert not any("--" in case["argv"] for case in private + visible_cases), (
        "no program arguments: no program reads them"
    )
    scaled = json.loads(
        scripts_call(
            textwrap.dedent("""
        import json, random, make_cases as mc
        rng = random.Random(1)
        print(json.dumps([mc.scale_bench(f"let {name} = {value}; // BENCH_N\\n", rng)
                          for name, value in (("N", 8000000), ("DEPTH", 20), ("W", 2048), ("N", 250000))]))
    """)
        )
    )
    values = [int(re.search(r"= (\d+);", line).group(1)) for line in scaled]
    assert (
        20000 <= values[0] <= 80000
        and 11 <= values[1] <= 14
        and values[2] in (64, 128)
        and values[3] in (2500, 1250, 1000)
    )
    assert all(line.endswith("// BENCH_N\n") for line in scaled)


def test_no_private_case_is_built_on_a_shipped_program_or_holds_a_shipped_text(
    tmp_path,
):
    private, _visible_cases, summary = generate(tmp_path, 7)
    excluded = summary["excluded"]
    assert sorted(re.sub(r"\d+\.goose$", "", Path(key).name) for key in excluded) == [
        "design_marker",
        "readme_marker",
        "stdlib_marker",
    ]
    texts = [text for case in private for text in inputs(case)]
    assert not any(
        marker in text
        for text in texts
        for marker in ("design_marker", "readme_marker", "stdlib_marker")
    )
    assert not any("shown_" in text for text in texts), (
        "a variant of a shipped program reached a private case"
    )
    assert summary["private_unchanged_from_upstream"] == {}


def test_the_leak_check_refuses_a_known_input():
    out = scripts_call(
        textwrap.dedent("""
        import json, make_cases as mc
        program = "fn main() {\\n    print(1);\\n}\\n"
        case = lambda i, text: {"id": i, "files": {"main.goose": text}, "argv": ["run", "main.goose"], "stdin": None}
        shipped = mc.normalise("Docs.\\n```goose\\n// a comment\\nfn main() {\\n  print(1);\\n}\\n```\\n")
        print(json.dumps([mc.leaks([case("P1", program)], [], shipped, set()),
                          mc.leaks([case("P2", "fn main() { print(2); }\\n")], [case("E1", "fn main() {print(2);}")], "", set()),
                          mc.leaks([case("P3", "fn main() { print(3); }\\n")], [case("E2", program)], shipped, set())]))
    """)
    )
    assert json.loads(out) == [["P1"], ["P2"], []]


def test_format_inputs_keep_every_token_and_renames_are_consistent():
    out = scripts_call(
        textwrap.dedent("""
        import json, random, make_cases as mc
        text = ("fn sum(xs: i64[:]) -> i64 {\\n    var t = 0;\\n    for x in xs { t += x; }\\n    if t >= 10 && t != 12 { t -= 1; }\\n"
                "    return t;\\n}\\nfn main() {\\n    let v = [1, 2, 3];\\n    print(sum(v[..]), 1.5e3, 'a', \\"s // t\\");\\n    let r = 0..3;\\n}\\n")
        results = []
        for seed in range(200):
            rng = random.Random(seed)
            commented = mc.add_comments(rng, text, 4)
            moved = mc.disturb(rng, commented)
            renamed, mapping = mc.rename(rng, {"main.goose": text}, {"print", "main"}, 3)
            results.append([mc.code(mc.lex(moved)) == mc.code(mc.lex(text)), moved != commented,
                            sum(t.kind == "comment" for t in mc.lex(commented)) > 0, mapping,
                            [(t.kind, mapping.get(t.text, t.text)) for t in mc.lex(text)] == [(t.kind, t.text) for t in mc.lex(renamed["main.goose"])],
                            mc.shift(rng, text) != text and mc.code(mc.lex(mc.shift(random.Random(seed), text))) == mc.code(mc.lex(text))])
        print(json.dumps(results))
    """)
    )
    results = json.loads(out)
    assert all(
        same and changed and commented and consistent and shifted
        for same, changed, commented, _, consistent, shifted in results
    )
    names = {new for *_, mapping, _, _ in results for new in mapping.values()}
    assert names and not names & {
        "sum",
        "xs",
        "t",
        "x",
        "v",
        "r",
        "print",
        "main",
        "fn",
        "let",
    }
    assert all(
        set(mapping) <= {"sum", "xs", "t", "x", "v", "r"}
        for *_, mapping, _, _ in results
    )
    assert not any(re.search(r"\d", name) for name in names), (
        "ordinary names, no numbered words"
    )


def test_inputs_look_like_code_people_write(tmp_path):
    """No marks of a generator: no numbered names, no comment upstream's runner reads, no tabs but
    in a file indented with tabs throughout, block comments only as argument labels, no input
    starting with a blank line."""
    private, visible_cases, summary = generate(tmp_path, 11)
    for case in private + visible_cases:
        variants = [
            text
            for variant in case.get("record", {}).get("variants", [])
            for text in variant.values()
        ]
        for text in inputs(case) + variants:
            assert not re.search(
                r"//\s*(error|warning):|//\s*(runtime-define|bce):|// spec ", text
            ), case["id"]
            assert not text.startswith("\n"), case["id"]
            assert not re.search(
                r"\b(amber|basil|cedar|yarrow|zircon)\d+\b", text, re.IGNORECASE
            ), case["id"]
            tabbed = [line for line in text.split("\n") if line.startswith("\t")]
            spaced = [line for line in text.split("\n") if line.startswith("    ")]
            assert not (tabbed and spaced), case["id"]
            assert all(
                re.fullmatch(r"/\*\w+=\*/", block)
                for block in re.findall(r"/\*.*?\*/", text)
            ), case["id"]
        for phrase in (
            "edge case",
            "checked by hand",
            "worth a second look",
            "same as before",
            "nothing special here",
        ):
            assert not any(phrase in text for text in inputs(case)), (
                case["id"],
                phrase,
            )
    assert summary["fingerprints"]["private"]["runner_markers"] == 0


def test_literal_and_string_edits_leave_asserts_sizes_and_indexes_alone():
    out = scripts_call(
        textwrap.dedent("""
        import json, random, make_cases as mc
        text = ("fn main() {\\n    var tab: i64[4] = [0; 4];\\n    assert(tab.len == 4);\\n    let k = tab[2] << 3;\\n"
                "    for i in 0..10 { print(i * 7, \\"items left\\"); }\\n    let msg = \\"internal word\\";\\n}\\n")
        spots = sorted(t.text + "@" + str(t.start) for t in mc.literal_spots(text))
        strings = {mc.mutate_string(random.Random(seed), text) for seed in range(40)}
        print(json.dumps([spots, sorted(strings)]))
    """)
    )
    spots, strings = json.loads(out)
    assert [spot.split("@")[0] for spot in spots] == ["0", "10", "7"], (
        "a loop's bounds and a printed product only"
    )
    assert all(
        "internal word" in text and "assert(tab.len == 4)" in text for text in strings
    )
    assert all(
        '"items left"' not in text and re.search(r'"(\w+) left"|"items (\w+)"', text)
        for text in strings
    )


def test_run_and_check_cases_carry_variants_for_the_recorder(tmp_path):
    private, visible_cases, _ = generate(tmp_path, 13)
    runs = [
        case
        for case in private
        if case["kind"] in ("run", "library", "modules") and "record" in case
    ]
    assert len(runs) > 20
    for case in runs:
        plan = case["record"]
        assert (
            plan["want"] == "same"
            and plan["variants"]
            and set(plan["variants"][-1]) == set(case["files"])
        )
        assert case["files"] != plan["variants"][-1], (
            "the case's own files are an edit of the base"
        )
        assert isinstance(plan["complete"], bool)
    broken = [case for case in private if case["kind"] == "check" and "record" in case]
    assert broken and all(case["record"]["want"] == "diagnostics" for case in broken)
    assert not any(
        "upstream" in case or "upstream_messages" in case for case in private
    ), "a case carries no record of the test it was built from"
    workspaces = [
        case
        for case in private + visible_cases
        if case["argv"][:2] == ["format", "--check"]
    ]
    marked = [
        name
        for case in workspaces
        for name in case.get("record", {}).get("formatted", [])
    ]
    assert all(
        name in case["files"]
        for case in workspaces
        for name in case.get("record", {}).get("formatted", [])
    )
    assert workspaces and marked
    kostya = [
        case for case in private + visible_cases if "bench.goose" in case["files"]
    ]
    assert kostya and all(
        {"helper.goose", "small.goose"} <= set(case["files"]) for case in kostya
    )
    assert all(
        "clock" not in case["files"]["bench.goose"]
        and "extern" not in case["files"]["helper.goose"]
        for case in kostya
    )


def test_families_split_together_and_every_library_module_and_warnings_reach_both_sides():
    out = scripts_call(
        textwrap.dedent("""
        import json, make_cases as mc
        print(json.dumps([mc.family("test/errors_tc/shrink_class_copy_a.goose"), mc.family("test/errors_tc/shrink_class_copy_b.goose"),
                          mc.family("test/stdlib/stdlib_csv.goose"), mc.family("test/stdlib/stdlib_json.goose"),
                          mc.family("bench/goose/lru_indices.goose"), mc.family("bench/goose/lru.goose"),
                          mc.family("bench/kostya/goose/src#json_parse_dom"), mc.family("bench/kostya/goose/src#json_generate")]))
    """)
    )
    a, b, csv, json_, lru1, lru2, dom, gen = json.loads(out)
    assert a == b and csv != json_ and lru1 == lru2 and dom == gen


def test_the_tokenizer_never_lets_a_layout_change_split_an_operator():
    out = scripts_call(
        textwrap.dedent("""
        import json, make_cases as mc
        tokens = ["->", "=>", "==", "!=", "<=", ">=", "<<=", ">>=", "&&", "||", "+=", "-=", "::", "..", ".==", ".!=", "++", "--"]
        lexed = [[t.text for t in mc.lex(f"a {op} b")] for op in tokens]
        glued = [mc._glues(*mc.lex("- >")), mc._glues(*mc.lex("= =")), mc._glues(*mc.lex("a (")), mc._glues(*mc.lex("1 e5")),
                 mc._glues(*mc.lex("/ /* c */")), mc._glues(*mc.lex("x // c"))]
        print(json.dumps([lexed, glued, [t.kind for t in mc.lex('let s = \\"\\"\\"\\n  a // b\\n  \\"\\"\\";')]]))
    """)
    )
    lexed, glued, raw = json.loads(out)
    assert all(
        parts[1] == op
        for parts, op in zip(
            lexed,
            [
                "->",
                "=>",
                "==",
                "!=",
                "<=",
                ">=",
                "<<=",
                ">>=",
                "&&",
                "||",
                "+=",
                "-=",
                "::",
                "..",
                ".==",
                ".!=",
                "++",
                "--",
            ],
        )
    )
    assert glued == [False, False, True, False, False, True]
    assert raw == ["keyword", "ident", "punct", "string", "punct"]


def test_command_line_cases_are_one_per_behaviour():
    out = scripts_call(
        "import json, make_cases as mc; print(json.dumps([mc.CLI_PRIVATE, mc.CLI_VISIBLE, mc.KINDS]))"
    )
    private, visible_cases, kinds = json.loads(out)
    assert len({tuple(argv) for argv in private}) == len(private) and len(private) <= 22
    aliases = [
        ["--version"],
        ["help", "help"],
        ["run", "--help"],
        ["format", "--help"],
        ["run", "main.goose", "-o", "out.c"],
    ]
    assert not any(argv in private for argv in visible_cases + aliases), (
        "nothing the examples show, no alias, no -o"
    )
    assert (
        abs(sum(share for _, share in kinds) - 1) < 1e-9
        and dict(kinds)["format"] <= 0.08
    )


# ---------------------------------------------------------------- verifier


def run_verifier(
    tmp_path: Path,
    script: str,
    cases: list[dict],
    expected: dict,
    case_sec: float = 2,
    output_limit: int | None = None,
) -> dict:
    """grade() of the real verify.py, in a process of its own, with the workspace under tmp_path and
    no privilege drop (macOS and CI runners have no setpriv): what the submission can do to its
    workspace and its output is the same."""
    program = tmp_path / "goose"
    program.write_text("#!/bin/sh\n" + script)
    program.chmod(0o755)
    private = tmp_path / "private"
    private.mkdir(exist_ok=True)
    (private / "cases.json").write_text(json.dumps({"cases": cases}))
    (private / "expected.json").write_text(json.dumps(expected))
    driver = textwrap.dedent(f"""
        import json, sys
        from pathlib import Path
        sys.path.insert(0, {str(STEP / "tests")!r})
        import verify
        verify.runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        verify.runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        verify.runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        verify.runcases.CASE_SEC = {case_sec}
        if {output_limit!r} is not None:
            verify.runcases.OUTPUT_LIMIT = {output_limit!r}
        print(json.dumps(verify.grade(Path({str(program)!r}), Path({str(private)!r}), [], None)))
    """)
    (tmp_path / "tmp").mkdir(exist_ok=True)
    done = subprocess.run(
        [sys.executable, "-B", "-c", driver],
        check=False,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def plain_cases(
    argvs: list[list[str]], kinds: list[str] | None = None
) -> tuple[list[dict], dict]:
    cases = [
        {
            "id": f"P{i}",
            "files": {"main.goose": "fn main() {}\n"},
            "argv": argv,
            "stdin": None,
        }
        for i, argv in enumerate(argvs)
    ]
    for case, kind in zip(cases, kinds or []):
        case["kind"] = kind
    return cases, {case["id"]: {"exit": 0, "stdout": "ok\n"} for case in cases}


def verifier_call(code: str) -> object:
    """The JSON a snippet prints with the verifier importable, in a process of its own (another
    task's checks have a package named `verifier` too)."""
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            f"import sys; sys.path.insert(0, {str(STEP / 'tests')!r})\n" + code,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_many_slow_runs_do_not_stop_the_count(tmp_path: Path) -> None:
    """Count every timeout as a miss and publish the same fraction in the raw score."""
    cases, expected = plain_cases([["slow"]] * 65 + [["fast"]] * 5)
    metrics = run_verifier(
        tmp_path,
        'case "$1" in slow) exec sleep 5;; esac\necho ok\n',
        cases,
        expected,
        case_sec=0.05,
    )
    assert (
        metrics["cases_run"] == 70
        and metrics["timeouts"] == 65
        and metrics["cases_passed"] == 5
    )
    assert metrics["stopped"] is None and metrics["notes"] == []
    assert metrics["reward"] == round(5 / 70, 6)
    score = verifier_call(
        "import json, verify\nfrom pathlib import Path\n"
        f"print(json.dumps(verify.score_record({metrics!r}, Path('.'))))"
    )
    assert score["graded"] is True
    assert score["score_raw"] == score["reward"] == round(5 / 70, 6)
    assert (score["cases_passed"], score["cases_total"]) == (5, 70)
    assert set(score["failed_ids"]) == {f"P{i}" for i in range(65)}
    assert sum(row["passed"] for row in score["by_kind"].values()) == 5
    assert score["reward_formula"]["version"] == "4"


def test_raw_score_for_refused_submission(tmp_path: Path) -> None:
    """Keep the full case count when a submission is refused before any case runs."""
    cases, _ = plain_cases([["run"], ["check"], ["run"]], ["run", "check", "run"])
    (tmp_path / "cases.json").write_text(json.dumps({"cases": cases}))
    score = verifier_call(
        "import json, verify\nfrom pathlib import Path\n"
        f"print(json.dumps(verify.score_record({{'reward': 0.0}}, Path({str(tmp_path)!r}))))"
    )
    assert score["graded"] is False and score["failed_ids"] is None
    assert score["score_raw"] == score["reward"] == 0.0
    assert (score["cases_passed"], score["cases_total"]) == (0, 3)
    assert score["by_kind"] == {
        "check": {"passed": 0, "total": 1},
        "run": {"passed": 0, "total": 2},
    }


def test_a_swapped_workspace_is_replaced_and_never_written_through(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    script = textwrap.dedent(f"""\
        case "$1" in
          swap) mv "$PWD" "$PWD.moved" && ln -s {target} "$PWD";;
        esac
        echo ok
    """)
    cases, expected = plain_cases([["a"], ["swap"], ["b"], ["c"]])
    metrics = run_verifier(tmp_path, script, cases, expected)
    assert metrics["cases_run"] == 4 and metrics["cases_passed"] == 4, metrics
    assert metrics["setup_retries"] == 0 and list(target.iterdir()) == [], (
        "the verifier wrote through the submission's link"
    )


def test_a_workspace_that_cannot_be_made_invalidates_the_evaluation(tmp_path):
    """A case whose workspace cannot be made has not run: it is tried again after a cleanup, and
    where it never can be, grading raises instead of scoring the case as the submission's miss. A
    failure that clears on a later try costs nothing."""
    program = tmp_path / "goose"
    program.write_text("#!/bin/sh\necho ok\n")
    program.chmod(0o755)
    private = tmp_path / "private"
    private.mkdir()
    cases, expected = plain_cases([["a"], ["b"], ["c"]])
    (private / "cases.json").write_text(json.dumps({"cases": cases}))
    (private / "expected.json").write_text(json.dumps(expected))
    (tmp_path / "tmp").mkdir()
    report = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        import verify
        runcases = verify.runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        real, calls = runcases.prepare, []
        def flaky(case, owner):
            calls.append(case["id"])
            if case["id"] == "P1" and calls.count("P1") == 1:
                raise OSError("EIO")
            return real(case, owner)
        runcases.prepare = flaky
        out = {{"transient": verify.grade(Path({str(program)!r}), Path({str(private)!r}), [], None)}}
        def broken(case, owner):
            if case["id"] == "P2":
                raise OSError("EIO")
            return real(case, owner)
        runcases.prepare = broken
        try:
            verify.grade(Path({str(program)!r}), Path({str(private)!r}), [], None)
            out["persistent"] = "graded"
        except verify.EvaluationError as exc:
            out["persistent"] = str(exc)
        print(json.dumps(out))
    """)
    )
    transient = report["transient"]
    assert transient["cases_passed"] == 3 and transient["setup_retries"] == 1, transient
    assert report["persistent"].startswith("Case P2 could not be set up"), report


def test_output_is_read_up_to_a_bound_and_compared_as_bytes(tmp_path):
    cases, expected = plain_cases([["flood"], ["ok"], ["bad"], ["other"]])
    expected["P2"] = {"exit": 0, "stdout": b"\x80\n".decode("utf-8", "surrogateescape")}
    expected["P3"] = {"exit": 0, "stdout": b"\xff\n".decode("utf-8", "surrogateescape")}
    script = "case \"$1\" in flood) head -c 20000000 /dev/zero; exit 0;; bad|other) printf '\\200\\n'; exit 0;; esac\necho ok\n"
    metrics = run_verifier(tmp_path, script, cases, expected, output_limit=4096)
    assert metrics["output_limits"] == 1 and metrics["cases_passed"] == 2, metrics
    assert metrics["failed_sample"] == ["P0", "P3"], (
        "two different invalid bytes compared equal"
    )


def test_metrics_count_each_kind_and_the_time_runs_took(tmp_path):
    cases, expected = plain_cases(
        [["a"], ["b"], ["slow"], ["c"]], kinds=["run", "run", "check", "format"]
    )
    metrics = run_verifier(
        tmp_path,
        'case "$1" in slow) exec sleep 5;; b) echo no; exit 0;; esac\necho ok\n',
        cases,
        expected,
        case_sec=1.0,
    )
    assert metrics["by_kind"] == {
        "run": {"total": 2, "run": 2, "passed": 1, "failed": 1},
        "check": {"total": 1, "run": 1, "passed": 0, "failed": 1},
        "format": {"total": 1, "run": 1, "passed": 1, "failed": 0},
    }
    assert metrics["cases_failed"] == 2 and metrics["timeouts"] == 1
    assert (
        1.0 <= metrics["seconds_max"] < 3
        and metrics["seconds_max"] <= metrics["seconds_total"]
    )


def test_every_run_gets_the_same_limits_and_its_own_stack(tmp_path):
    report = verifier_call(
        textwrap.dedent(f"""
        import json, sys
        from pathlib import Path
        from verifier import runcases
        runcases.WORKSPACE = Path({str(tmp_path / "goose-case")!r})
        runcases.HOME, runcases.TEMP = Path({str(tmp_path / "goose-home")!r}), Path({str(tmp_path / "goose-tmp")!r})
        code = "import resource, json; print(json.dumps([resource.getrlimit(r) for r in "
        code += "(resource.RLIMIT_STACK, resource.RLIMIT_FSIZE, resource.RLIMIT_CORE)]))"
        case = {{"id": "P1", "files": {{}}, "argv": ["-c", code], "stdin": None}}
        got = runcases.run_case([sys.executable], case)
        print(json.dumps([json.loads(got["stdout"]), [runcases.LIMITS[r] for r in (runcases.resource.RLIMIT_STACK,
              runcases.resource.RLIMIT_FSIZE, runcases.resource.RLIMIT_CORE)]]))
    """)
    )
    limits, wanted = report
    assert [soft for soft, _ in limits] == wanted and [
        hard for _, hard in limits
    ] == wanted


def test_a_set_id_file_gains_nothing(tmp_path):
    """The submission loses its set-id bits and its write permission before anything runs, and the
    privilege check refuses a process that keeps no_new_privs off, an id, a group or a capability."""
    top = tmp_path / "rebuild"
    (top / "lib").mkdir(parents=True)
    for name, mode in (
        ("goose", 0o4755),
        ("lib/helper", 0o2775),
        ("lib/data", 0o4666),
        ("lib", 0o1777),
    ):
        (top / name).touch() if name != "lib" else None
        (top / name).chmod(mode)
    os.mkfifo(top / "lib" / "pipe")
    (top / "link").symlink_to("/etc/passwd")
    report = verifier_call(
        textwrap.dedent(f"""
        import json, os
        from pathlib import Path
        import verify
        verify.seal(Path({str(top)!r}), (os.getuid(), os.getgid()))
        status = "Uid:\\t65534\\t65534\\t65534\\t65534\\nGid:\\t65534\\t65534\\t65534\\t65534\\nGroups:\\t\\nNoNewPrivs:\\t1\\n"
        status += "CapPrm:\\t0000000000000000\\nCapEff:\\t0000000000000000\\nCapAmb:\\t0000000000000000\\n"
        limits = "Max processes             512                  512                  processes\\n"
        limits += "Max file size             268435456            268435456            bytes\\n"
        limits += "Max core file size        0                    0                    bytes\\n"
        good = verify.sandbox_problems(status, limits, (65534, 65534))[0]
        bad = [verify.sandbox_problems(status.replace(old, new), limits, (65534, 65534))[0] for old, new in
               (("NoNewPrivs:\\t1", "NoNewPrivs:\\t0"), ("Uid:\\t65534\\t65534", "Uid:\\t65534\\t0"), ("Groups:\\t", "Groups:\\t0"),
                ("CapEff:\\t0000000000000000", "CapEff:\\t0000000000000400"))]
        bad.append(verify.sandbox_problems(status, limits.replace("512 ", "9999"), (65534, 65534))[0])
        # A kernel whose status file has no NoNewPrivs line (gVisor's may not): prctl decides.
        unlisted = status.replace("NoNewPrivs:\\t1\\n", "")
        by_prctl = [verify.sandbox_problems(unlisted + f"PrctlNoNewPrivs:\\t{{value}}\\n", limits, (65534, 65534))[0]
                    for value in (1, 0, -1)] + [verify.sandbox_problems(unlisted, limits, (65534, 65534))[0]]
        import subprocess, sys
        probed = subprocess.run([sys.executable, "-I", "-c", verify.NNP_PROBE], capture_output=True, text=True).stdout
        print(json.dumps([good, bad, "--no-new-privs" in Path(verify.__file__).read_text(), by_prctl,
                          (probed.splitlines() or [""])[-1].split(":")[0], "Uid:" in probed]))
    """)
    )
    good, bad, no_new_privs, by_prctl, last, status_first = report
    assert good == [] and all(problems for problems in bad) and no_new_privs
    assert by_prctl[0] == [] and all(
        problems == ["no_new_privs is not set"] for problems in by_prctl[1:]
    )
    assert last == "PrctlNoNewPrivs" and status_first or sys.platform != "linux", (
        "the probe runs where /proc exists"
    )
    modes = {
        path.relative_to(top).as_posix(): os.lstat(path).st_mode & 0o7777
        for path in [top, *top.rglob("*")]
    }
    assert modes == {
        ".": 0o755,
        "goose": 0o755,
        "lib": 0o755,
        "lib/helper": 0o755,
        "lib/data": 0o644,
        "link": modes["link"],
    }
    assert (top / "link").is_symlink()


def test_nothing_a_submission_writes_reaches_a_later_case(tmp_path):
    """Each run has a new workspace, HOME and TMPDIR, and what the sandbox user left anywhere it
    can write (here `shared`, standing for /tmp and the other world-writable directories) is gone
    before the next case. kill_user is left out: here the sandbox user is the one running pytest."""
    shared = tmp_path / "shared"
    shared.mkdir()
    program = tmp_path / "goose"
    program.write_text(
        textwrap.dedent(f"""\
        #!/bin/sh
        found=""
        for place in "$PWD" "$HOME" "$TMPDIR" "{shared}" "{shared}/stash.d"; do
            [ -e "$place/carried" ] && found="$found $place"
        done
        for place in "$PWD" "$HOME" "$TMPDIR" "{shared}"; do
            echo x > "$place/carried"
        done
        mkdir -p "{shared}/stash.d" && echo y > "{shared}/stash.d/carried"
        if [ -n "$found" ]; then echo "found:$found"; else echo ok; fi
    """)
    )
    program.chmod(0o755)
    private = tmp_path / "private"
    private.mkdir()
    cases, expected = plain_cases([["a"], ["b"], ["c"]])
    (private / "cases.json").write_text(json.dumps({"cases": cases}))
    (private / "expected.json").write_text(json.dumps(expected))
    ipc = tmp_path / "sysvipc"
    ipc.mkdir()
    (ipc / "shm").write_text(
        "key shmid perms size cpid lpid nattch uid gid cuid cgid\n"
        f"0 7 600 4096 1 1 0 {os.getuid()} 0 {os.getuid()} 0\n0 8 600 4096 1 1 0 4242 0 4242 0\n"
    )
    metrics, removed = verifier_call(
        textwrap.dedent(f"""
        import json, os
        from pathlib import Path
        import verify
        verify.runcases.WORKSPACE = Path({str(tmp_path / "goose-case")!r})
        verify.runcases.HOME = Path({str(tmp_path / "goose-home")!r})
        verify.runcases.TEMP = Path({str(tmp_path / "goose-tmp")!r})
        verify.LEFTOVER_DIRS[:] = [{str(shared)!r}]
        verify.kill_user = lambda uid: None
        verify.free_space = lambda: {{"tmp": verify.runcases.disk_free(verify.runcases.WORKSPACE.parent)[0]}}  # no /logs/verifier here
        removed, real_run = [], verify.subprocess.run
        verify.subprocess.run = lambda argv, **kw: removed.append(argv) if argv[0] == "ipcrm" else real_run(argv, **kw)
        root = Path({str(ipc)!r})
        verify.remove_ipc = (lambda real: lambda uid: real(uid, root))(verify.remove_ipc)
        metrics = verify.grade(Path({str(program)!r}), Path({str(private)!r}), [], (os.getuid(), os.getgid()))
        verify.final_cleanup(os.getuid(), __import__("time").monotonic() + 30)  # main() does this before the reward
        print(json.dumps([metrics, removed]))
    """)
    )
    assert metrics["cases_passed"] == 3, metrics
    assert removed and all(argv == ["ipcrm", "-m", "7"] for argv in removed), removed
    assert list(shared.iterdir()) == [], "the last case's files outlived the evaluation"
    tree = tmp_path / "tree"
    for name, mode in (("open", 0o777), ("closed", 0o755), ("open/inner", 0o1777)):
        (tree / name).mkdir(parents=True)
        (tree / name).chmod(mode)
    found = verifier_call(
        f"import json, verify\nprint(json.dumps(verify.writable_dirs({str(tree)!r})))"
    )
    assert sorted(found) == [str(tree / "open"), str(tree / "open" / "inner")]


def test_recorder_keeps_only_cases_that_finish_the_same_way_twice_and_soon(tmp_path):
    program = tmp_path / "fake-goose"
    program.write_text(
        "#!/usr/bin/env python3\nimport os, sys, time\n"
        "if 'help' in sys.argv: print(os.urandom(4).hex())\n"
        "elif 'version' in sys.argv: time.sleep(5)\n"
        "elif 'lag' in sys.argv: time.sleep(1.2); print('late')\n"
        "else: print(' '.join(sys.argv[1:]), sorted(os.listdir('.')))\n"
        "sys.exit(2 if 'check' in sys.argv else 0)\n"
    )
    program.chmod(0o755)
    cases = [
        {
            "id": f"P{i}",
            "files": {"main.goose": "fn main() {}\n"},
            "argv": argv,
            "stdin": None,
        }
        for i, argv in enumerate(
            [
                ["run", "main.goose"],
                ["check", "main.goose"],
                ["help"],
                ["version"],
                ["format"],
            ]
        )
    ]
    source, outputs, kept, timing = (
        tmp_path / name
        for name in ("cases.json", "outputs.json", "kept.json", "timing.json")
    )
    source.write_text(json.dumps({"cases": cases}))
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RECORDER),
            "record",
            str(program),
            str(source),
            str(outputs),
            "--keep",
            str(kept),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = done.stdout + done.stderr
    assert (
        done.returncode != 0
        and "1 did not finish the same way twice" in out
        and "1 were slow" in out
    ), "a hang is slow"
    cases = cases[:2] + [
        dict(cases[4], files={f"f{index}.goose": ""}) for index in range(8)
    ]
    for index, case in enumerate(cases):
        cases[index] = dict(case, id=f"P{index}")
    cases += [
        {"id": "P98", "files": {}, "argv": ["lag"], "stdin": None},
        {"id": "P99", "files": {}, "argv": ["help"], "stdin": None},
    ]
    source.write_text(json.dumps({"cases": cases}))
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RECORDER),
            "record",
            str(program),
            str(source),
            str(outputs),
            "--keep",
            str(kept),
            "--report",
            str(timing),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert [c["id"] for c in json.loads(kept.read_text())["cases"]] == [
        f"P{i}" for i in range(10)
    ]
    report = json.loads(timing.read_text())
    assert (
        report["slow"] == ["P98"]
        and report["unsteady"] == ["P99"]
        and report["keep_seconds"] == 1.0
    )
    assert (
        min(report["seconds"]["P98"]) >= 1.2
        and max(max(report["seconds"][f"P{i}"]) for i in range(10)) < 1.0
    )
    assert (
        report["perturbed"] == []
        and len(report["kept_ids_sha256"]) == 64
        and report["wall_seconds"] > 0
    )
    check = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RUNNER),
            "check",
            str(program),
            str(kept),
            str(outputs),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert check.stdout.strip().splitlines()[-1] == "10 of 10 cases pass"


FAKE_COMPILER = """#!/usr/bin/env python3
import os, signal, sys
args = sys.argv[1:]
if args[:2] == ["format", "-"]:
    sys.stdout.write(sys.stdin.read().replace("  ", " "))
    sys.exit(0)
text = open(args[1]).read() if len(args) > 1 and os.path.exists(args[1]) else ""
if "CRASH" in text:
    sys.stderr.write("internal error: boom\\n")
    sys.exit(2)
if "SEGV" in text:
    os.kill(os.getpid(), signal.SIGSEGV)
if args[0] == "check":
    print('[{"severity": "error", "message": "bad thing"}]' if "BAD" in text else "[]")
    sys.exit(1 if "BAD" in text else 0)
if args[0] == "format":
    print(sorted(os.listdir(".")), open("a.goose").read() if os.path.exists("a.goose") else "")
    sys.exit(0)
if "ABORT" in text:
    sys.exit(1)
print(text.split()[0] if text.split() else "")
"""


def test_the_recorder_settles_each_case_by_its_rule_and_drops_crashes(tmp_path):
    program = tmp_path / "fake-goose"
    program.write_text(FAKE_COMPILER)
    program.chmod(0o755)
    run = lambda i, text, **plan: {
        "id": f"P{i}",
        "files": {"main.goose": text},
        "argv": ["run", "main.goose"],
        "stdin": None,
        **({"record": plan} if plan else {}),
    }
    cases = [
        run(
            1,
            "ABORT one",
            variants=[{"main.goose": "two"}, {"main.goose": "base"}],
            want="same",
        ),
        run(2, "CRASH", variants=[{"main.goose": "base2"}], want="same", complete=True),
        {
            "id": "P3",
            "files": {"main.goose": "fine"},
            "argv": ["check", "main.goose", "--diagnostics", "json"],
            "stdin": None,
            "record": {
                "variants": [{"main.goose": "fine too"}, {"main.goose": "BAD"}],
                "want": "diagnostics",
            },
        },
        run(4, "x", variants=[{"main.goose": "ABORT"}], want="same", complete=True),
        {
            "id": "P5",
            "files": {"a.goose": "x  y", "b.goose": "p  q"},
            "argv": ["format", "--check", "."],
            "stdin": None,
            "record": {"formatted": ["a.goose"]},
        },
        run(6, "SEGV"),
        run(7, "CRASH"),
        run(8, "same", variants=[{"main.goose": "same"}], want="same"),
        run(9, "plain"),
        {
            "id": "P10",
            "files": {},
            "argv": ["help"],
            "stdin": None,
            "record": {"cli": True},
        },
    ]
    source, outputs, kept, timing = (
        tmp_path / name
        for name in ("cases.json", "outputs.json", "kept.json", "timing.json")
    )
    source.write_text(json.dumps({"cases": cases}))
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RECORDER),
            "record",
            str(program),
            str(source),
            str(outputs),
            "--keep",
            str(kept),
            "--report",
            str(timing),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "crashed" in done.stdout + done.stderr and done.returncode != 0, (
        "two crashes in ten cases fail the recording"
    )
    cases = [case for case in cases if case["id"] not in ("P6", "P7")] + [
        run(i, f"word{i}") for i in range(20, 120)
    ]
    source.write_text(json.dumps({"cases": cases + [run(6, "SEGV")]}))
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RECORDER),
            "record",
            str(program),
            str(source),
            str(outputs),
            "--keep",
            str(kept),
            "--report",
            str(timing),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    got = {case["id"]: case for case in json.loads(kept.read_text())["cases"]}
    report = json.loads(timing.read_text())
    assert got["P1"]["files"] == {"main.goose": "two"}, (
        "the first candidate that ends as the base does and prints otherwise"
    )
    assert got["P2"]["files"] == {"main.goose": "base2"}, (
        "a crashing candidate is passed over for the base"
    )
    assert got["P3"]["files"] == {"main.goose": "BAD"}, (
        "a check is settled on the first edit that reports something"
    )
    assert "P4" not in got and report["dropped"]["base does not complete"] == ["P4"]
    assert got["P5"]["files"] == {"a.goose": "x y", "b.goose": "p  q"}, (
        "only the marked file is formatted"
    )
    assert report["crashed"] == ["P6"] and "P6" not in got
    assert report["settled"]["P8"] == "variant 0, output as the base's" and report[
        "cli"
    ] == ["P10"]
    assert all("record" not in case for case in got.values())


def test_selection_drops_shared_answers_quoted_answers_and_free_cases():
    report = verifier_call(
        textwrap.dedent("""
        import json
        from verifier import recorder as runcases
        case = lambda i, argv, stdin=None, text="fn main() {}": {"id": f"P{i:04d}", "files": {"main.goose": text},
                                                               "argv": argv, "stdin": stdin}
        cases, outputs = [], {}
        for i in range(600):   # run cases: 40 print nothing and exit 1, the rest print their own line
            cases.append(case(i, ["run", "main.goose"]))
            outputs[cases[-1]["id"]] = {"exit": 1, "stdout": ""} if i < 40 else {"exit": 0, "stdout": f"line {i}\\n"}
        for i in range(600, 1000):   # check cases: 60 answer [], the rest report something of their own
            cases.append(case(i, ["check", "main.goose", "--diagnostics", "json"]))
            message = json.dumps([{"severity": "error", "message": f"unknown variable: name{i}"}])
            outputs[cases[-1]["id"]] = {"exit": 0, "stdout": "[]\\n"} if i < 660 else {"exit": 1, "stdout": message + "\\n"}
        cases.append(case(1000, ["format"], stdin="fn main() {}\\n"))
        outputs["P1000"] = {"exit": 0, "stdout": "fn main() {}\\n"}
        cases.append(case(1001, ["format"], stdin="// we hit unknown variable: name700 here\\nfn  main() {}\\n"))
        outputs["P1001"] = {"exit": 0, "stdout": "// we hit unknown variable: name700 here\\nfn main() {}\\n"}
        cases.append(case(1022, ["format"], stdin="// a comment of its own, long enough\\nfn  main() {}\\n"))
        outputs["P1022"] = {"exit": 0, "stdout": "// a comment of its own, long enough\\nfn main() {}\\n"}
        for i in range(1002, 1022):
            cases.append(case(i, ["help", str(i)]))
            outputs[cases[-1]["id"]] = {"exit": 1, "stdout": ""}
        kept, dropped = runcases.select(cases, outputs, {f"P{i:04d}" for i in range(1002, 1022)})
        free = runcases.free_cases(kept, outputs, {f"P{i:04d}" for i in range(1002, 1022)})
        empty = sum(1 for c in kept if outputs[c["id"]] == {"exit": 1, "stdout": ""})
        checks_empty = sum(1 for c in kept if outputs[c["id"]]["stdout"] == "[]\\n")
        print(json.dumps({"kept": len(kept), "dropped": {k: len(v) for k, v in dropped.items()},
                          "quoted": dropped.get("comment quotes an answer"), "echo": dropped.get("input already formatted"),
                          "free": sum(map(len, free.values())), "empty": empty, "checks_empty": checks_empty,
                          "checks": sum(1 for c in kept if c["argv"][0] == "check")}))
    """)
    )
    assert report["quoted"] == ["P1001"] and report["echo"] == ["P1000"]
    assert report["empty"] <= int(0.012 * 1020) + 20, (
        "the command-line cases are never dropped"
    )
    assert report["checks_empty"] <= max(1, int(0.05 * report["checks"]))
    assert report["free"] <= 0.045 * report["kept"], report
    assert report["kept"] > 900


def test_the_shipped_runner_only_runs_and_compares():
    """The agent's run_examples.py is runcases.py: it runs cases with the limits and compares, and
    says nothing of how answers were recorded or which cases were kept."""
    runner = RUNNER.read_text()
    for phrase in (
        "original",
        "asked to copy",
        "no compiler",
        "collect",
        "slower machines",
        "settle",
        "variant",
        "SHARE",
        "record",
        "KEEP_SEC",
        "hidden",
        "grade",
    ):
        assert phrase not in runner, phrase
    assert not re.search(r"(?<![.\w])select\b", runner), "no selection of cases"
    for name in (
        "def limit(",
        "def prepare(",
        "def run_case(",
        "def matches(",
        "def remove_path(",
        "MEMORY_LIMIT",
    ):
        assert name in runner, name
    done = subprocess.run(
        [sys.executable, "-B", str(RUNNER), "record", "x", "y", "z"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode != 0 and "usage" in done.stdout + done.stderr


def test_a_setup_fault_that_meets_the_deadline_is_never_graded_as_misses(tmp_path):
    """A case whose workspace failed, and whose next try is cut off by the deadline during the
    cleanup, never ran: grading raises rather than counting it, and the cases after it, as missed.
    The deadline alone, with no setup fault pending, raises too: cases that never ran are no
    misses of the submission's."""
    program = tmp_path / "goose"
    program.write_text("#!/bin/sh\necho ok\n")
    program.chmod(0o755)
    private = tmp_path / "private"
    private.mkdir()
    cases, expected = plain_cases([["a"], ["b"], ["c"]])
    (private / "cases.json").write_text(json.dumps({"cases": cases}))
    (private / "expected.json").write_text(json.dumps(expected))
    (tmp_path / "tmp").mkdir()
    report = verifier_call(
        textwrap.dedent(f"""
        import json, os, time
        from pathlib import Path
        import verify
        runcases = verify.runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        clock = [0.0]
        class Clock:
            monotonic = staticmethod(lambda: clock[0])
            sleep = staticmethod(time.sleep)
        verify.time = Clock
        verify.low_on_disk = lambda: False
        real, failed = runcases.prepare, []
        def flaky(case, owner):
            if case["id"] == "P1" and not failed:
                failed.append(case["id"])
                raise OSError("EIO")
            return real(case, owner)
        runcases.prepare = flaky
        def reset(uid, jump=None):
            if failed:
                clock[0] = 1000.0  # the cleanup before the retry passes the deadline
        verify.reset = reset
        owner = (os.getuid(), os.getgid())
        out = {{}}
        try:
            verify.grade(Path({str(program)!r}), Path({str(private)!r}), [], owner, deadline=1000.0)
            out["fault"] = "graded"
        except verify.EvaluationError as exc:
            out["fault"] = str(exc)
        failed.append("none pending")
        clock[0] = 0.0
        runcases.prepare = real
        ran = []
        def plain_reset(uid):
            ran.append(uid)
            if len(ran) == 2:
                clock[0] = 1000.0  # time runs out before the second case, with no fault pending
        verify.reset = plain_reset
        try:
            verify.grade(Path({str(program)!r}), Path({str(private)!r}), [], owner, deadline=1000.0)
            out["deadline"] = "graded"
        except verify.EvaluationError as exc:
            out["deadline"] = str(exc)
        print(json.dumps(out))
    """)
    )
    assert report["fault"].startswith("Case P1 could not be set up") and (
        "before time ran out" in report["fault"]
    ), report
    assert report["deadline"].startswith(
        "Grading ran out of its budget with 2 of 3 cases not run"
    ), report  # no fault pending: still no grade, since two cases never ran


def test_a_deep_tree_never_turns_grading_into_an_error(tmp_path):
    """A run that leaves 1,500 nested directories behind: the next case's cleanup (rm -rf) removes
    them, and grading completes."""
    script = 'case "$1" in deep) i=0; while [ $i -lt 1500 ]; do mkdir d && cd d || break; i=$((i+1)); done;; esac\necho ok\n'
    cases, expected = plain_cases([["deep"], ["after"], ["deep"], ["last"]])
    metrics = run_verifier(tmp_path, script, cases, expected)
    assert (
        metrics["cases_run"] == 4
        and metrics["setup_retries"] == 0
        and metrics["start_errors"] == 0
    ), metrics
    assert (
        metrics["by_kind"]["after"]["passed"] == 1
        and metrics["by_kind"]["last"]["passed"] == 1
    ), metrics
    assert not list((tmp_path / "tmp").rglob("d")), "the deep tree was left behind"


def test_original_identity_is_refused_and_elf_help_text_is_recorded(
    tmp_path: Path,
) -> None:
    """A delivery holding the images' build marker, a file with the sha256 of any build upstream
    publishes (every release archive, the compiler inside each, Homebrew's bottles), or an ELF file
    with both upstream help phrases are distinguished: only the first two establish identity.
    The help phrases are recorded for review. Only the images carry a marker, the solution none."""
    marker = b"GOOSE-BUILD-MARKER-" + b"f" * 32
    top = tmp_path / "rebuild"
    (top / "bin").mkdir(parents=True)
    (top / "goose").write_bytes(b"\x7fELF" + b"x" * ((1 << 20) - 10) + marker + b"tail")
    (top / "bin" / "clean").write_bytes(b"GOOSE-BUILD-MARKER-" + b"0" * 32)
    (top / "link").symlink_to(top / "goose")
    fetched = tmp_path / "fetched"
    (fetched / "lib").mkdir(parents=True)
    (fetched / "goose").write_text(
        '#!/bin/sh\nexec "$(dirname "$0")/lib/engine" "$@"\n'
    )
    (fetched / "lib" / "engine").write_bytes(b"\x7fELF published build" * 1000)
    usage = tmp_path / "usage"
    usage.mkdir()
    (usage / "goose").write_bytes(
        b"\x7fELF"
        + b"y" * ((1 << 20) - 12)
        + b"goose help c covers writing the C yourself (goose -o out.c), and"
        + b"z" * 100
        + b"Writes the program's C, for a build of your own or a C host"
    )
    one_line = tmp_path / "one-line"
    one_line.mkdir()
    (one_line / "goose").write_bytes(
        b"\x7fELF stub: goose help c covers writing the C yourself (goose -o out.c)"
    )
    quoted = tmp_path / "quoted"
    quoted.mkdir()
    (quoted / "goose").write_text("#!/bin/sh\necho hi\n")
    (quoted / "NOTES.md").write_text(
        "upstream's help ends: goose help c covers writing the C yourself (goose -o out.c); ours does not\n"
    )
    published = hashlib.sha256((fetched / "lib" / "engine").read_bytes()).hexdigest()
    builds = tmp_path / "builds.json"
    builds.write_text(
        json.dumps(
            {
                "builds": [
                    {
                        "sha256": published,
                        "size": (fetched / "lib" / "engine").stat().st_size,
                        "source": "GitHub release",
                    }
                ]
            }
        )
    )
    found = verifier_call(
        textwrap.dedent(f"""
        import json, verify
        from pathlib import Path
        top = Path({str(top)!r})
        marker_only = {{{marker!r}: "the marker"}}
        binary = {{text: "the usage text" for text in verify.UNHARDENED_USAGE}}
        coverage = {{}}
        builds = verify.upstream_builds(Path({str(builds)!r}))
        shipped = verify.upstream_builds()
        print(json.dumps([verify.holds_original(top, marker_only), verify.holds_original(top / "bin", marker_only),
                          verify.identity(top / "bin" / "clean"), verify.identity(top / "goose"),
                          verify.holds_original(Path({str(fetched)!r}), marker_only, builds),
                          verify.holds_original(Path({str(usage)!r}), marker_only, builds, binary, coverage),
                          len(shipped), min(size for sizes in shipped.values() for size in sizes),
                          verify.holds_original(Path({str(quoted)!r}), marker_only, builds, binary),
                          verify.holds_original(Path({str(usage)!r}), marker_only, builds),
                          verify.holds_original(Path({str(one_line)!r}), marker_only, builds, binary), coverage]))
    """)
    )
    assert found[0] == "/app/rebuild/goose holds the marker" and found[1] is None, (
        "found across a 1 MB chunk boundary, never through a link"
    )
    assert (
        found[2]["sha256"] == found[2]["sha256_without_marker"]
        and found[3]["sha256"] != found[3]["sha256_without_marker"]
    )
    assert (
        found[4]
        == "/app/rebuild/lib/engine is a build of Goose that upstream publishes"
    ), "behind a wrapper, under any name"
    assert found[5] is None and found[11]["help_text_files"] == 1
    assert found[11]["first_help_text_file"] == "goose"  # even across a chunk boundary
    assert found[6] >= 40 and found[7] > 1_000_000, (
        "every release archive, the compiler inside each, and Homebrew's bottles, all distinct"
    )
    assert found[8] is None and found[9] is None, (
        "the usage text in a note or a script is no fetched build; nor is an ELF file checked without it"
    )
    assert found[10] is None, (
        "one line of it alone, which an independent help text could match, is no proof"
    )
    shipped = json.loads(
        (STEP / "tests" / "verifier" / "upstream_builds.json").read_text()
    )
    sources = [build["source"] for build in shipped["builds"]]
    assert {source.split(":")[0] for source in sources} >= {
        f"GitHub release v2026.{n}" for n in (1, 2, 3, 4)
    } | {
        "Homebrew bottle goose-lang 2026.4 x86_64_linux",
        "Homebrew bottle goose-lang 2026.4 arm64_linux",
    }
    assert sum(source.endswith("linux-x64.tar.gz") for source in sources) == 4, (
        "each Linux release archive once"
    )
    assert sum(source.endswith("linux-x64/goose") for source in sources) == 4, (
        "and the compiler inside each"
    )
    assert sum("/bin/goose" in source for source in sources) == 5, (
        "the compiler inside each bottle"
    )
    compilers = [build for build in shipped["builds"] if "usage_text" in build]
    lacking = sorted(
        build["source"] for build in compilers if not all(build["usage_text"].values())
    )
    assert (
        len(compilers) == 21
        and len(lacking) == 4
        and all(source.startswith("GitHub release v2026.1:") for source in lacking)
    ), (
        "every published compiler from v2026.2 on holds both lines of the help text the verifier records; v2026.1 (older help) by hash alone"
    )
    assert not any(source.endswith((".o", ".a")) for source in sources), (
        "never TinyCC's objects, which the task's own build also makes"
    )
    verify = (STEP / "tests" / "verify.py").read_text()
    assert (
        all(f'b"{text}"' in verify for text in shipped["usage_text"])
        and len(shipped["usage_text"]) == 2
    )
    docs = TASK / "environment" / "docs"
    if (
        docs.is_dir()
    ):  # a staged checkout's documentation: nothing in it quotes the recorded lines
        for page in docs.rglob("*"):
            if page.is_file():
                assert not any(
                    text.encode() in page.read_bytes() for text in shipped["usage_text"]
                ), page
    package = (SCRIPTS / "package_step.py").read_text()
    assert (
        'for place in ("environment", "tests"):\n        content[f"{place}/hardening/marker"] = marker'
        in package
    )
    build = (HARDENING / "build.sh").read_text()
    assert (
        'if [ -f "$here/marker" ]' in build
        and "goose_marker.h" in build
        and 'grep -qF "$marker"' in build
    )
    assert (
        "marker"
        not in (STEP / "solution" / "solve.sh")
        .read_text()
        .split("hardening/build.sh", 1)[0]
    )
    assert verify.index(
        "holds_original(SUBMISSION, needles, builds, binary_needles, inspected)"
    ) < verify.index("metrics = grade(")
    assert (
        'raise EvaluationError("The original\'s build marker is missing or malformed")'
        in verify
    ), "never fails open"
    assert verify.index("builds = upstream_builds()") < verify.index(
        "prefix, owner, limits = sandbox()"
    ), "the list is read before anything runs"


def test_hashing_a_submission_is_bounded_and_never_raises(tmp_path):
    """identity() reads only a regular file, not a link, of at most MAX_PROGRAM bytes, in chunks;
    its marker-free hash equals build.sh's whole-file one, a marker cut by a chunk's end included."""
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    (tmp_path / "linked").symlink_to(fifo)
    data = (
        b"x" * ((1 << 20) - 20)
        + b"GOOSE-BUILD-MARKER-"
        + b"a" * 32
        + b"y" * 5000
        + b"GOOSE-BUILD-MARKER-"
        + b"b" * 32
    )
    (tmp_path / "goose").write_bytes(data)
    zeroed = re.sub(
        rb"GOOSE-BUILD-MARKER-[0-9a-f]{32}", b"GOOSE-BUILD-MARKER-" + b"0" * 32, data
    )
    out = verifier_call(
        textwrap.dedent(f"""
        import json, verify
        from pathlib import Path
        top = Path({str(tmp_path)!r})
        verify.MAX_PROGRAM = 1 << 22
        big = top / "big"
        with open(big, "wb") as handle:
            handle.truncate((1 << 22) + 1)
        print(json.dumps([verify.identity(top / "linked"), verify.identity(top / "fifo"), verify.identity(top / "goose"),
                          verify.identity(big), verify.identity(top / "missing")]))
    """)
    )
    linked, fifo_result, good, big, missing = out
    assert linked == {"error": "not a regular file"} and fifo_result == {
        "error": "not a regular file"
    }
    assert good["sha256"] == hashlib.sha256(data).hexdigest()
    assert good["sha256_without_marker"] == hashlib.sha256(zeroed).hexdigest()
    assert big["error"] == "too large to hash" and missing == {
        "error": "FileNotFoundError"
    }


def test_cleanup_cost_does_not_grow_with_what_a_run_leaves(tmp_path):
    """A run that leaves 20,000 directories in a swept directory: each sweep is one find, and grading
    stops at its deadline, so the whole evaluation stays within it plus a small constant; the cases
    that never ran make it an evaluation error, not misses."""
    shared = tmp_path / "shared"
    shared.mkdir()
    program = tmp_path / "goose"
    program.write_text(
        f'#!/bin/sh\ncd "{shared}" && seq 1 20000 | sed "s/^/$$-/" | xargs mkdir\necho ok\n'
    )
    program.chmod(0o755)
    private = tmp_path / "private"
    private.mkdir()
    cases, expected = plain_cases([[f"c{i}"] for i in range(50)])
    (private / "cases.json").write_text(json.dumps({"cases": cases}))
    (private / "expected.json").write_text(json.dumps(expected))
    elapsed, metrics, calls = verifier_call(
        textwrap.dedent(f"""
        import json, os, time
        from pathlib import Path
        import verify
        verify.runcases.WORKSPACE = Path({str(tmp_path / "goose-case")!r})
        verify.runcases.HOME = Path({str(tmp_path / "goose-home")!r})
        verify.runcases.TEMP = Path({str(tmp_path / "goose-tmp")!r})
        verify.runcases.CASE_SEC = 10
        verify.LEFTOVER_DIRS[:] = [{str(shared)!r}]
        verify.kill_user = lambda uid: None
        verify.free_space = lambda: {{"tmp": verify.runcases.disk_free(verify.runcases.WORKSPACE.parent)[0]}}  # no /logs/verifier here
        verify.MARGIN_SEC = 0.5
        calls, real_run = [], verify.subprocess.run
        verify.subprocess.run = lambda argv, **kw: (calls.append(argv[0]), real_run(argv, **kw))[1]
        started = time.monotonic()
        try:
            verify.grade(Path({str(program)!r}), Path({str(private)!r}), [], (os.getuid(), os.getgid()),
                         time.monotonic() + 8)
            outcome = "graded"
        except verify.EvaluationError as exc:
            outcome = str(exc)
        print(json.dumps([time.monotonic() - started, outcome, calls]))
    """)
    )
    found = re.match(
        r"Grading ran out of its budget with (\d+) of 50 cases not run", metrics
    )
    assert found, metrics
    ran = 50 - int(found[1])
    assert 0 < ran < 50, metrics
    assert elapsed < 8 + 10, elapsed
    assert calls.count("find") <= ran + 1, "one find per sweep"
    assert calls.count("rm") <= 3 * (ran + 1), (
        "rm for the run's own three directories, never per leftover"
    )


def test_the_sandbox_id_is_one_the_namespace_maps(tmp_path):
    for name, text in (
        ("wide", "0 0 4294967295\n"),
        ("rootless", "0 100000 65536\n"),
        ("tight", "0 1000 1\n"),
    ):
        (tmp_path / name).write_text(text)
    ids = verifier_call(
        textwrap.dedent(f"""
        import json, verify
        top = {str(tmp_path)!r}
        print(json.dumps([[verify.pick_id((f"{{top}}/{{name}}", f"{{top}}/{{name}}")) for _ in range(30)]
                          for name in ("wide", "rootless", "tight")]))
    """)
    )
    wide, rootless, tight = ids
    assert (
        all(20000 <= i < 60000 and i != 10001 for i in wide + rootless)
        and len(set(wide)) > 1
    )
    assert tight == [65534] * 30


def test_an_oversized_submission_is_not_run(tmp_path):
    many, big = tmp_path / "many", tmp_path / "big"
    many.mkdir()
    big.mkdir()
    for index in range(30):
        (many / f"f{index}").write_text("x")
    with open(big / "goose", "wb") as handle:
        handle.truncate(5000)
    out = verifier_call(
        textwrap.dedent(f"""
        import json, os, verify
        from pathlib import Path
        verify.MAX_ENTRIES, verify.MAX_BYTES = 20, 4096
        results = []
        for top in ({str(many)!r}, {str(big)!r}):
            try:
                verify.seal(Path(top), (os.getuid(), os.getgid()))
                results.append("sealed")
            except verify.EvaluationError as exc:
                results.append(str(exc))
        print(json.dumps(results))
    """)
    )
    assert "more than 20 entries" in out[0] and "more than 4096 bytes" in out[1]


def test_results_are_reserved_written_in_place_and_logs_never_swept(tmp_path):
    """The reward and metrics take their space at the start and are overwritten in place; /logs
    (the agent's own artifacts) is never a directory to sweep; a run past the disk or file limit
    fails."""
    reserved = tmp_path / ".reward.tmp"
    reserved.write_text("--------")
    metrics = tmp_path / "metrics.json"
    metrics.write_text("{}".ljust(4096))
    tree = tmp_path / "root"
    for name in ("tmp", "logs/artifacts/open", "var/tmp"):
        (tree / name).mkdir(parents=True)
        (tree / name).chmod(0o777)
    out = verifier_call(
        textwrap.dedent(f"""
        import json, verify
        from pathlib import Path
        verify.write_in_place(Path({str(reserved)!r}), b"0.731000")
        verify.write_in_place(Path({str(metrics)!r}), b'{{"reward": 0.731}}')
        found = verify.writable_dirs({str(tree)!r})
        rc = verify.runcases
        rc.memory_in_use = lambda group, uid: 0
        before = (10 << 30, 1_000_000, 2_000_000)
        rc.disk_free = lambda path=None: ((10 << 30) - (2 << 30), 1_000_000, 2_000_000)
        disk = rc.over_limit(1, None, before)
        rc.disk_free = lambda path=None: (10 << 30, 1_000_000 - 200_000, 2_000_000)
        files = rc.over_limit(1, None, before)
        rc.disk_free = lambda path=None: (10 << 30, 1_000_000 - 200_000, 1_900_000)  # XFS, APFS: the total moves
        moving = rc.over_limit(1, None, before)
        rc.disk_free = lambda path=None: (-1, -1, -1)
        unknown = rc.over_limit(1, None, before)
        print(json.dumps([sorted(found), disk, files, unknown, moving]))
    """)
    )
    found, disk, files, unknown, moving = out
    assert reserved.read_text() == "0.731000" and json.loads(metrics.read_text()) == {
        "reward": 0.731
    }
    assert not any("logs" in path for path in found) and str(tree / "tmp") in found
    assert (
        disk == "disk limit"
        and files == "file limit"
        and unknown is None
        and moving is None
    )
    verify = (STEP / "tests" / "verify.py").read_text()
    main = verify[verify.index("def main() -> int:") :]
    assert (
        main.index('(output / ".reward.tmp").write_text("--------")')
        < main.index('f"Less than {RESERVE_BYTES} bytes free before grading')
        < main.index("sandbox()")
        < main.index("final_cleanup(owner[0], time.monotonic() + CLEANUP_SEC)")
        < main.index('write_in_place(output / ".reward.tmp"')
        < main.index('os.replace(output / ".reward.tmp", output / "reward.txt")')
    )
    assert 'reward.txt").write_text' not in main, "no reward exists until the real end"
    assert flat('if str(uid) in (values.get("uid"), values.get("cuid")') in flat(
        RUNNER.read_text()
    ), "shared memory by its creator too"
    assert (
        'as_user(uid, ["kill", "-KILL", "-1"], 10)' in verify
        and 'as_user(uid, ["ipcrm", "--all"], 60)' in verify
    )
    assert "if os.geteuid() != 0 or uid == os.geteuid()" in verify, (
        "never kill -1 as the verifier's own uid"
    )
    instruction = (STEP / "instruction.md").read_text()
    assert (
        "under 4,000,000,000 bytes and 200,000 files" in instruction
        and "writes at most 1 GB and 100,000 files" in instruction
    )


def test_the_entry_cap_stops_the_walk(tmp_path):
    many = tmp_path / "many"
    many.mkdir()
    for index in range(500):
        (many / f"f{index}").write_text("")
    out = verifier_call(
        textwrap.dedent(f"""
        import json, os, verify
        from pathlib import Path
        verify.MAX_ENTRIES = 50
        seen = []
        real = verify.os.scandir
        def counting(path):
            listing = real(path)
            class Wrapped:
                def __enter__(self): return self
                def __exit__(self, *a): listing.close()
                def __iter__(self):
                    for entry in listing:
                        seen.append(entry.name)
                        yield entry
            return Wrapped()
        verify.os.scandir = counting
        try:
            verify.seal(Path({str(many)!r}), (os.getuid(), os.getgid()))
            print(json.dumps(["sealed", len(seen)]))
        except verify.EvaluationError as exc:
            print(json.dumps([str(exc), len(seen)]))
    """)
    )
    message, read = out
    assert "more than 50 entries" in message and read <= 51, "the walk stops at the cap"


def inventory_of(entries: list[dict], tree: Path) -> dict:
    """Entries by path as app-manifest's inventory: one row per entry, parents first, each named by its parent's row,
    with the content digest it records (a file's sha256, a link's text's sha256), taken from `tree`."""

    def digest(item: dict) -> str | None:
        target = tree / item["path"]
        if item["type"] == "file":
            return hashlib.sha256(target.read_bytes()).hexdigest()
        if item["type"] == "link":
            return hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
        return None

    rows, row_of = [], {}
    for item in sorted(entries, key=lambda item: item["path"]):
        parent, _, name = item["path"].rpartition("/")
        row_of[item["path"]] = len(rows)
        rows.append(
            [
                row_of[parent] if parent else -1,
                name,
                item["type"][0],
                item["mode"],
                item.get("size", 0),
                0.0,
                0.0,
                digest(item),
                0,
            ]
        )
    return {"format": "inventory-2", "rows": rows}


def test_deployment_modes_are_one_public_rule_and_recorded_modes_come_back_exactly(
    tmp_path,
):
    """Sealing gives each file and directory runcases.deployed_mode(), the rule the brief states and
    the public runner lists (`modes`): the owner's bits kept, group and others without write and given
    the owner's read and execute, no set-id or sticky bit. The fixed points stay as they are; the
    others change exactly as stated. Modes a copy lost come back exactly as app-manifest recorded."""
    tree = tmp_path / "rebuild"
    (tree / "conf").mkdir(parents=True)
    (tree / "private").mkdir()
    modes = {
        "conf/o400": 0o400,
        "conf/o500": 0o500,
        "conf/o600": 0o600,
        "conf/o700": 0o700,
        "conf/o640": 0o640,
        "conf/o750": 0o750,
        "conf/o444": 0o444,
        "conf/o555": 0o555,
        "conf/o664": 0o664,
        "goose": 0o755,
        "lost": 0o644,
    }
    for name, mode in modes.items():
        (tree / name).write_text(name)
        (tree / name).chmod(mode)
    entries = [
        {
            "path": name,
            "type": "file",
            "size": (tree / name).stat().st_size,
            "mode": 0o400 if name == "lost" else mode,
        }
        for name, mode in modes.items()
    ] + [
        {
            "path": "conf",
            "type": "directory",
            "mode": (tree / "conf").stat().st_mode & 0o7777,
        },
        {"path": "private", "type": "directory", "mode": 0o500},
    ]
    marked = len(entries), sum(item.get("size", 0) for item in entries)
    record = {
        "inventory": inventory_of(entries, tree),
        "listing_complete": True,
        "prescan_complete": True,
        "manifest": f"manifest {marked[0]} {marked[1]}",
    }
    (tree / ".manifest.json").write_text(json.dumps(record))
    listed = subprocess.run(
        [sys.executable, "-I", str(RUNNER), "modes", str(tree)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    out = verifier_call(
        textwrap.dedent(f"""
        import json, os, stat
        from pathlib import Path
        import verify
        top = Path({str(tree)!r})
        notes = verify.restore_modes(top, {marked!r})
        (top / ".manifest.json").unlink()
        verify.seal(top, (os.getuid(), os.getgid()))
        found = {{str(p.relative_to(top)): oct(stat.S_IMODE(p.stat().st_mode)) for p in sorted(top.rglob("*"))}}
        rule = {{oct(m): oct(verify.runcases.deployed_mode(m)) for m in (0o4755, 0o2750, 0o1777, 0o200, 0o000)}}
        print(json.dumps([notes, found, rule]))
    """)
    )
    notes, found, rule = out
    assert {name: found[name] for name in modes} == {
        "conf/o400": "0o444",
        "conf/o500": "0o555",
        "conf/o600": "0o644",
        "conf/o700": "0o755",
        "conf/o640": "0o644",
        "conf/o750": "0o755",
        "conf/o444": "0o444",
        "conf/o555": "0o555",
        "conf/o664": "0o644",
        "goose": "0o755",
        "lost": "0o444",
    }, found
    assert found["private"] == "0o555" and len(notes) == 1, (
        "the recorded 0400 file and 0500 directory came back, then took the deployed rule"
    )
    assert rule == {
        "0o4755": "0o755",
        "0o2750": "0o755",
        "0o1777": "0o755",
        "0o200": "0o200",
        "0o0": "0o0",
    }
    assert "conf/o400: 0400 -> 0444" in listed and "conf/o750: 0750 -> 0755" in listed
    assert "conf/o444" not in listed and "goose" not in listed, (
        "the public runner lists only what changes"
    )
    brief = " ".join((STEP / "instruction.md").read_text().split())
    assert (
        "0640 becomes 0644 and 0700 becomes 0755" in brief
        and "run_examples.py modes /app/rebuild" in brief
    )
    assert (
        "runcases.deployed_mode(info.st_mode)"
        in (STEP / "tests" / "verify.py").read_text()
    ), "the grader seals by the public runner's own rule"


def test_v14_grader_fixes_records_screen_read_only_and_retention(
    tmp_path: Path,
) -> None:
    """The collector's records count toward no submission limit; a screen that cannot read a file
    raises instead of reporting the original absent, and says what it read; a `format --check`
    run that changes its files fails its case; a recording that keeps too few cases of a required
    kind is refused; the brief states the eight-answer rule the grader applies."""
    tree = tmp_path / "rebuild"
    tree.mkdir()
    (tree / "goose").write_bytes(b"x" * 90)
    (tree / ".manifest.json").write_bytes(b"{" + b" " * 60 + b"}")
    (tree / ".manifest").write_text("manifest 1 90\n")
    (tree / "data").write_bytes(b"plain")
    format_case = {
        "id": "P1",
        "argv": ["format", "--check", "a.goose"],
        "files": {"a.goose": "fn  main() {}\n"},
        "stdin": None,
    }
    honest, rewriting = tmp_path / "honest", tmp_path / "rewriting"
    honest.write_text("#!/bin/sh\necho a.goose\nexit 1\n")
    rewriting.write_text(
        '#!/bin/sh\nprintf "fn main() {}\\n" > a.goose\necho a.goose\nexit 1\n'
    )
    for script in (honest, rewriting):
        script.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    out = verifier_call(
        textwrap.dedent(f"""
        import builtins, errno, json, os
        from pathlib import Path
        import verify
        from verifier import recorder, runcases
        top = Path({str(tree)!r})
        verify.MAX_BYTES = 100
        try:
            verify.seal(top, (os.getuid(), os.getgid()))
            sealed = "sealed"
        except verify.EvaluationError as exc:
            sealed = str(exc)
        seen = {{}}
        clean = verify.holds_original(top, {{b"MARKER": "the marker"}}, None, None, seen)
        real_open = builtins.open
        def failing(path, *args, **kwargs):
            if str(path).endswith("/data"):
                raise OSError(errno.EIO, "I/O error")
            return real_open(path, *args, **kwargs)
        builtins.open = failing
        try:
            verify.holds_original(top, {{b"MARKER": "the marker"}})
            unread = "reported clean"
        except verify.EvaluationError as exc:
            unread = str(exc)
        builtins.open = real_open
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        case = {format_case!r}
        want = {{"exit": 1, "stdout": "a.goose\\n"}}
        checks = []
        for program in ({str(honest)!r}, {str(rewriting)!r}):
            got = runcases.run_case([program], case)
            checks.append([got.get("files_changed"), runcases.matches(got, want)])
        cases = [{{"id": f"B{{i}}", "kind": "bce"}} for i in range(12)] + [{{"id": "R1", "kind": "run"}}]
        kept_most = [case for case in cases if case["id"] not in ("B0", "B1", "B2")]
        kept_few = [case for case in cases if case["kind"] != "bce"]
        print(json.dumps([sealed, clean, seen, unread, checks,
                          recorder.retention(cases, kept_most), recorder.retention(cases, kept_few)]))
    """)
    )
    sealed, clean, seen, unread, checks, most, few = out
    assert sealed == "sealed", (
        "the 62-byte record is not the submission's: 95 of 100 bytes"
    )
    assert clean is None and seen == {
        "files": 4,
        "bytes": 171,
        "help_text_files": 0,
        "first_help_text_file": None,
    }, seen  # every regular file read
    assert unread.startswith("The screen could not read /app/rebuild/data"), unread
    assert checks == [[False, True], [True, False]], (
        "a format --check that rewrites a file it lists fails, though it prints the answer"
    )
    assert most == [{"bce": [9, 12], "run": [1, 1]}, []]
    assert few[1] == ["bce 0 of 12"], few
    brief = " ".join((STEP / "instruction.md").read_text().split())
    verify_text = (STEP / "tests" / "verify.py").read_text()
    assert "at least eight different results exactly" not in brief
    assert "GATE_DISTINCT" not in verify_text


def test_v15_unreadable_snapshots_retention_ceiling_operations_and_the_third_draw(
    tmp_path: Path,
) -> None:
    """A read-only case whose files the runner cannot read, before or after the run, is a setup
    fault (never a miss) and nothing of it runs when the first read fails; the 75% floor is rounded
    up; the required operations are judged from argv and the recorded answer, not labels; the
    recorder's third, perturbed draw is checked for changed files too."""
    flag = tmp_path / "ran"
    program = tmp_path / "goose"
    program.write_text(
        f'#!/bin/sh\ncase "$0" in *perturbed*) printf x >> a.goose;; esac\ntouch {flag}\necho a.goose\nexit 1\n'
    )
    program.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    case = {
        "id": "P1",
        "kind": "format",
        "argv": ["format", "--check", "a.goose"],
        "files": {"a.goose": "fn  main() {}\n"},
        "stdin": None,
    }
    out = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        from verifier import recorder, runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        case = {case!r}
        real = runcases.snapshot
        runcases.snapshot = lambda top: None
        before = runcases.run_case([{str(program)!r}], case)
        ran_before = Path({str(flag)!r}).exists()
        calls = []
        def second_fails(top: Path, against: dict | None = None) -> dict | None:
            calls.append(1)
            return real(top) if len(calls) == 1 else None
        runcases.snapshot = second_fails
        after = runcases.run_case([{str(program)!r}], case)
        runcases.snapshot = real
        kept, outputs, report = recorder.record({str(program)!r}, [case])
        kinds = [{{"id": f"R{{i}}", "kind": "bce-run"}} for i in range(2)] + [
            {{"id": f"F{{i}}", "kind": "format"}} for i in range(7)
        ]
        floors = [recorder.retention(kinds, kinds[1:])[1], recorder.retention(kinds, kinds[:2] + kinds[4:])[1],
                  recorder.retention(kinds, kinds[:2] + kinds[3:])[1]]
        labelled = {{"id": "B1", "kind": "bce-run", "argv": ["check", "main.goose"], "files": {{}}, "stdin": None}}
        gone = Path({str(tmp_path / "gone")!r})
        linked = Path({str(tmp_path / "linked")!r})
        linked.symlink_to("/")
        roots = [runcases.snapshot(gone), runcases.snapshot(linked)]
        remover = Path({str(tmp_path / "remover")!r})
        remover.write_text("#!/bin/sh\\nrm -rf \\"$PWD\\"\\necho a.goose\\nexit 1\\n")
        remover.chmod(0o755)
        removed = runcases.run_case([str(remover)], case)
        print(json.dumps([[before.get("setup"), before.get("exit"), ran_before],
                          [after.get("setup"), after.get("exit"), after.get("files_changed")],
                          report["wrote"], kept, floors,
                          recorder.operations([labelled], {{"B1": {{"exit": 0, "stdout": "", "report": ""}}}})[1],
                          roots, [removed.get("setup"), removed.get("files_changed")]]))
    """)
    )
    first, second, wrote, kept, floors, missing, roots, removed = out
    assert first == [True, None, False], (
        "a failed first read: a setup fault, and nothing ran"
    )
    assert second == [True, None, None], (
        "a failed read back: a setup fault, not a change seen"
    )
    assert wrote == ["P1"] and kept == [], (
        "the perturbed draw rewrote its file: never kept"
    )
    assert floors == [["bce-run 1 of 2"], ["format 5 of 7"], []], (
        "75% rounded up: 2 of 2 and 6 of 7"
    )
    assert "a run report that takes analysis" in missing and len(missing) == 56, (
        "a label alone shows no operation"
    )
    assert roots[0] == {".": ["missing"]} and list(roots[1]) == ["."], (
        "a root that is gone or a link is recorded as such and never walked"
    )
    assert removed == [None, True], (
        "a run that removes its own workspace changed its files: a miss, not a setup fault"
    )
    assert "--require-operations" in (STEP / "tests" / "Dockerfile").read_text()


def test_v16_snapshot_by_lstat_recording_faults_and_stronger_witnesses(
    tmp_path: Path,
) -> None:
    """The format snapshot walks by scandir and lstat (never os.walk, whose DirEntry.is_dir can hide
    a directory on EIO) and keeps nested entries; a runner setup fault in any draw of the original
    invalidates the recording instead of dropping the case; the operation witnesses refuse plain
    text for JSON diagnostics, zero-check or partly malformed reports, unchanged or failed stdin
    formatting, and a `.` target with no Goose file."""
    tree = tmp_path / "tree"
    (tree / "a" / "b").mkdir(parents=True)
    (tree / "a" / "b" / "x.goose").write_text("fn main() {}\n")
    (tree / "a" / "link").symlink_to("b")
    stand_in = tmp_path / "goose"
    stand_in.write_text("#!/bin/sh\necho ok\n")
    stand_in.chmod(0o755)
    out = verifier_call(
        textwrap.dedent(f"""
        import json
        from verifier import recorder, runcases
        def no_walk(*args, **kwargs):
            raise AssertionError("os.walk used")
        runcases.os.walk = no_walk
        shot = runcases.snapshot(__import__("pathlib").Path({str(tree)!r}))
        faults = []
        for draw in (1, 2, 3):
            calls = []
            def fake(program, case, **kwargs):
                calls.append(1)
                if len(calls) == draw:
                    return {{"exit": None, "stdout": None, "error": "workspace: EIO", "setup": True,
                            "seconds": 0.0, "cpu": 0.0}}
                return {{"exit": 0, "stdout": b"ok\\n", "seconds": 0.01, "cpu": 0.01, "stderr": b""}}
            recorder.run_case = fake
            try:
                recorder.record({str(stand_in)!r}, [{{"id": "P1", "argv": ["run", "main.goose"],
                                                "files": {{"main.goose": "fn main() {{}}\\n"}}, "stdin": None}}])
                faults.append("published")
            except recorder.RecordingFault as exc:
                faults.append(str(exc))
        ops = dict(recorder.REQUIRED_OPERATIONS)
        check = {{"argv": ["check", "main.goose", "--diagnostics", "json"], "files": {{}}}}
        bce = {{"argv": ["check", "main.goose", "--bce-lines"], "files": {{}}}}
        fmt = {{"argv": ["format"], "files": {{}}, "stdin": "fn  main() {{}}\\n"}}
        dot = {{"argv": ["format", "--check", "."], "files": {{"notes.txt": "x"}}}}
        good_json = json.dumps([{{"severity": "error", "message": "m"}}])
        print(json.dumps([
            sorted(shot), faults,
            ops["a check with JSON diagnostics"](check, {{"exit": 1, "stdout": "main.goose:1: error: m"}}),
            ops["a check with JSON diagnostics"](check, {{"exit": 1, "stdout": good_json}}),
            ops["a check report that takes analysis"](bce, {{"exit": 0, "stdout": "", "report": "bce-line: lib.goose:3: 0 elided, 0 kept\\n"}}),
            ops["a check report that takes analysis"](bce, {{"exit": 0, "stdout": "", "report": "bce-line: main.goose:3: 1 elided, 1 kept\\nbce-line: junk\\n"}}),
            ops["a check report that takes analysis"](bce, {{"exit": 0, "stdout": "", "report": "bce-line: main.goose:3: 1 elided, 1 kept\\n"}}),
            ops["formatting standard input"](fmt, {{"exit": 0, "stdout": "fn  main() {{}}\\n"}}),
            ops["formatting standard input"](fmt, {{"exit": 2, "stdout": "fn main() {{}}\\n"}}),
            ops["formatting standard input"](fmt, {{"exit": 0, "stdout": "fn main() {{}}\\n"}}),
            ops["format --check on files that are there"](dot, {{"exit": 0, "stdout": ""}}),
        ]))
    """)
    )
    shot, faults, *witness = out
    assert shot == [".", "a", "a/b", "a/b/x.goose", "a/link"], shot
    assert all(fault.startswith("P1: workspace") for fault in faults), faults
    assert witness == [False, True, False, False, True, False, False, True, False], (
        witness
    )


def test_a_report_is_read_from_the_whole_of_standard_error_and_bounded(tmp_path):
    script = textwrap.dedent("""\
        case "$1" in
          late) head -c 3000000 /dev/zero | tr '\\0' 'x' >&2; echo >&2; echo "bce-line: main.goose:1: 1 elided, 0 kept" >&2;;
          flood) i=0; while [ $i -lt 40 ]; do echo "bce-line: main.goose:$i: 1 elided, 0 kept" >&2; i=$((i+1)); done;;
        esac
        exit 0
    """)
    cases = [
        {"id": "P0", "files": {}, "argv": ["late", "--bce-lines"], "stdin": None},
        {"id": "P1", "files": {}, "argv": ["flood", "--bce-lines"], "stdin": None},
    ]
    expected = {
        "P0": {
            "exit": 0,
            "stdout": "",
            "report": "bce-line: main.goose:1: 1 elided, 0 kept\n",
        },
        "P1": {"exit": 0, "stdout": "", "report": ""},
    }
    program = tmp_path / "goose"
    program.write_text("#!/bin/sh\n" + script)
    program.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    got = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        from verifier import runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        runcases.REPORT_LIMIT = 1000
        runcases.scan_report.__defaults__ = (runcases.REPORT_LIMIT,)
        cases, expected = {cases!r}, {expected!r}
        out = []
        for case in cases:
            got = runcases.run_case([{str(program)!r}], case)
            out.append([got.get("error"), got.get("report"), runcases.matches(got, expected[case["id"]])])
        print(json.dumps(out))
    """)
    )
    assert got[0] == [None, expected["P0"]["report"], True], (
        "a report after more than a megabyte of other output is compared whole"
    )
    assert got[1][0] == "report limit" and got[1][2] is False, got


# ---------------------------------------------------------------- app-manifest (the collect hook) and proc-reaper

DELIVERY = r"""
import json, os, subprocess, sys, tarfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import verify
hook, base = Path(sys.argv[2]).read_text(), Path(sys.argv[3])
prescan = hook.split("<<'EOF'\n")[1].split("\nEOF\n", 1)[0]  # every entry's times before the hook, then the permissions, as root
session = hook.split("<<'EOF'\n")[2].split("\nEOF\n", 1)[0]  # egress and the agent's processes, as root
fixer = hook.split("<<'EOF'\n")[3].split("\nEOF\n", 1)[0]  # the link fixer, run as the agent's user
measure = hook.split("<<'EOF'\n")[4].split("\nEOF\n", 1)[0]  # the last script, run as root after it
FULL = ("import os\n_statvfs = os.statvfs\nclass Full:\n    f_bavail = f_favail = 0\n    f_frsize = 4096\n"
        "os.statvfs = lambda path: Full()\n")  # a disk with no room and no inode left
CLOSED = ("import socket\ndef refuse(address, timeout=None):\n    raise ConnectionRefusedError(111, 'refused')\n"
          "socket.create_connection = refuse\n")
SLOW = "import socket, time\nsocket.create_connection = lambda address, timeout=None: time.sleep(30)\n"


def deliver(name, build, entries="200000", size="4000000000", path="1000", seconds="300", start=None, tar=None, prelude="", fixer="0",
            room=None, run_fixer=False, fixer_lines=None):
    app = base / name / "app"
    rebuild, state, archives = app / "rebuild", base / name / "state", base / name / "tmp"
    for folder in (rebuild, state, archives):
        folder.mkdir(parents=True)
    if start is not None:
        (state / "free-at-start").write_text(start)
    if room is not None:  # the shell's measurement when the user's processes had ended (STATE/room-at-exit)
        (state / "room-at-exit").write_text(room)
    (state / "status.json").write_text(json.dumps({"egress": {"pypi.org:443": "closed"}, "egress_open": False,
                                                   "process_count": 1, "processes": [{"pid": 7, "command": "sleep 99"}]}))
    (state / "started").write_text("1700000000\n")
    if name == "good":  # proc-reaper fired in this session
        (state / "reaper.txt").write_text("2026-11-19T12:00:00Z armed pid 77: ending the processes selected by '-u dev' in 33900 s\n"
                                          "2026-11-19T21:25:00Z fired after 33900 s: SIGTERM to the processes selected by '-u dev'\n"
                                          "2026-11-19T21:25:05Z done: 0 process(es) of the selection left\n")
    if name == "good":  # what the link fixer printed: a copy of a system file, and a refused link to the user's own files
        (state / "fixer.jsonl").write_text(json.dumps({
            "kind": "copied", "path": "venv/bin/python3", "source": "/usr/bin/python3.12", "source_owner": 0,
            "source_mtime": 1690000000.0, "source_ctime": 1690000000.0, "source_inode": [66, 1234],
            "source_latest_ctime": 1690000000.0, "source_latest_mtime": 1690000000.0,
            "note": "venv/bin/python3: a copy of /usr/bin/python3.12 (was a link to /usr/bin/python3.12)"}) + "\n" + json.dumps({
            "kind": "refused", "path": "vendor", "source": "/home/dev/cache", "source_owner": 10001,
            "source_mtime": 1700000500.0, "source_ctime": 1700000600.0, "source_inode": [66, 99],
            "source_latest_ctime": 1700000600.0, "source_latest_mtime": 1700000500.0,
            "note": "removed vendor -> /home/dev/cache: it leads outside /app/rebuild to something that is not part of the machine's "
                    "installation (not owned by root), which is not copied"}) + "\n")
    build(rebuild)
    earlier = {}  # what the test itself sees before the hook runs (paths past PATH_MAX, in the deep tree, are left out)
    for folder, folders, files in os.walk(rebuild):
        for entry in folders + files:
            full = os.path.join(folder, entry)
            try:
                info = os.lstat(full)
            except OSError:
                continue
            earlier[os.path.relpath(full, rebuild)] = (round(info.st_mtime, 3), round(info.st_ctime, 3))
    __import__("time").sleep(0.02)
    scanned = subprocess.run([sys.executable, "-I", "-", str(rebuild), entries, path, str(state)], input=prescan, capture_output=True,
                             text=True, timeout=300)
    assert scanned.returncode == 0, scanned.stderr
    if run_fixer:  # the link fixer, as the hook runs it after the prescan; its lines are the record's changes
        with (state / "fixer-texts.bin").open("wb") as spool:
            fixed = subprocess.run(
                [sys.executable, "-I", "-", str(rebuild), entries, size, str(spool.fileno())],
                pass_fds=(spool.fileno(),), input=globals()["fixer"], capture_output=True, text=True, timeout=300,
            )
        assert fixed.returncode == 0, fixed.stderr
        (state / "fixer.jsonl").write_text(fixed.stdout if fixer_lines is None else fixer_lines(fixed.stdout))
    if name == "unwritable":
        (state / "prescan.json").write_text(json.dumps({"complete": True, "entries": 3, "notes": [], "chmod_failed": ["ro: PermissionError"]}))
    environment = dict(os.environ)
    if tar is not None:  # a stand-in for the copy's tar, first on the PATH
        (base / name / "bin").mkdir()
        (base / name / "bin" / "tar").write_text("#!/bin/sh\n" + tar)
        (base / name / "bin" / "tar").chmod(0o755)
        environment["PATH"] = f"{base / name / 'bin'}:{environment['PATH']}"
    done = subprocess.run([sys.executable, "-I", "-", str(rebuild), entries, size, path, str(state), str(archives), seconds, "2", "0",
                           "1700030000", fixer], input=prelude + measure, capture_output=True, text=True, timeout=300, env=environment)
    assert done.returncode == 0, done.stderr
    assert not os.listdir(archives), "the trial pack is removed"
    EARLIER[name] = earlier
    return app, rebuild


EARLIER = {}


def mark(rebuild):  # its lines, up to the links' own texts (after a NUL) where there are any
    return (rebuild / ".manifest").read_bytes().split(b"\0", 1)[0].decode(errors="replace").splitlines()


def entries_of(record):  # app-manifest's inventory rows, as entries by path
    kinds, paths, out = {"f": "file", "d": "directory", "l": "link"}, [], []
    for parent, name, code, mode, size, mtime, ctime, digest, times in record["inventory"]["rows"]:
        name = os.fsdecode(bytes.fromhex(name[0])) if isinstance(name, list) else name
        path = name if parent == -1 else paths[parent] + "/" + name
        paths.append(path)
        item = {"path": path, "type": kinds[code], "mode": mode, "size": size, "mtime": mtime, "ctime": ctime}
        if isinstance(digest, list):
            item["carried"] = digest[1]
            digest = digest[0]
        if digest is not None and code == "f":
            item["sha256"] = digest
        elif digest is not None:
            item["text_sha256"] = digest
        if times == 1:
            item["changed_after_listing"] = True
        if times == 2:
            item["times"] = "after the first listing"
        out.append(item)
    return out


def copy(rebuild, target, cut=None):  # what Harbor does: tar on the agent's machine, extract with the data filter
    archive = target.parent / (target.name + ".tar")
    subprocess.run(["tar", "-cf", str(archive), "-C", str(rebuild), "."], check=True, capture_output=True, timeout=120,
                   env=dict(os.environ, COPYFILE_DISABLE="1"))  # macOS's tar would add ._ files for extended attributes
    if cut is not None:
        archive.write_bytes(archive.read_bytes()[:cut])
    target.mkdir()
    try:
        with tarfile.open(archive) as bundle:
            bundle.extractall(target, filter="data")
    except (tarfile.TarError, OSError):
        pass  # the copy failed part way: what was extracted stays, as on the platform
    return target


def notes(rebuild):
    try:
        return verify.manifest_notes(rebuild)
    except verify.EvaluationError as exc:
        return ["ERROR " + str(exc)]


def tree(rebuild):
    (rebuild / "src").mkdir()
    (rebuild / "src" / "main.py").write_text("print('hi')\n" * 50)
    (rebuild / "ro").mkdir()
    (rebuild / "ro" / "lnk").symlink_to("../src")
    (rebuild / "ro" / "a").symlink_to("lnk/../../..")  # resolves to the root itself, lexically leaves it: the copy would abort
    (rebuild / "ro").chmod(0o555)                        # read-only: the hook gives its owner rwx back, after recording its times
    (rebuild / "secret").write_text("x")
    (rebuild / "secret").chmod(0o000)                    # unreadable even to its owner: made u+r, after recording its times
    (rebuild / "goose").write_text("#!/bin/sh\nexec python3 src/main.py\n")
    (rebuild / "empty").mkdir()
    (rebuild / "inside").symlink_to("src/main.py")
    (rebuild / "outside").symlink_to("../../../../etc/hosts")
    (rebuild / "absolute").symlink_to("/nonexistent/goose-test")
    (rebuild / "src" / "b").mkdir()
    (rebuild / "src" / "b" / "up").symlink_to("..")  # resolves inside
    (rebuild / "esc").symlink_to("src/b/up/../..")  # lexically inside, resolves outside
    os.mkfifo(rebuild / "pipe")
    os.link(rebuild / "goose", rebuild / "goose-again")


def deep(rebuild, levels=6, length=200, pad=1 << 32):
    # a path longer than this machine's PATH_MAX (1,024 bytes on macOS, 4,096 on Linux), made by directory descriptor
    fd = os.open(rebuild, os.O_RDONLY)
    for _ in range(levels):
        os.mkdir("d" * length, dir_fd=fd)
        child = os.open("d" * length, os.O_RDONLY, dir_fd=fd)
        os.close(fd)
        fd = child
    padding = os.open("pad", os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=fd)
    os.ftruncate(padding, pad)  # takes no room: the copy's tar would read every byte
    os.close(padding)
    os.close(fd)
    (rebuild / "goose").write_text("#!/bin/sh\n")


out = {}
app, rebuild = deliver("good", tree)
out["mark"] = mark(rebuild)
out["left"] = sorted(path.name for path in rebuild.iterdir())
record = json.loads((rebuild / ".manifest.json").read_text())
record["entries"] = entries_of(record)
out["record"] = [record["egress_open"], record["kill_rounds"], record["processes_left"], record["manifest"],
                 record["listing_complete"], sorted(item["path"] for item in record["entries"]),
                 next(item for item in record["entries"] if item["path"] == "goose")]
out["copies"] = [record["started"], record["manifest_started"], record["copies"], record["links"], record["notes"]]
out["own_modes"] = sorted([item["path"], item["mode"], bool(item.get("changed_after_listing"))] for item in record["entries"]
                          if item["path"] in ("ro", "secret", "goose"))
out["watchdog"] = [record["ended_by_reaper"], len(record["reaper_log"]), verify.manifest_record(rebuild)["ended_by_reaper"]]
out["fixer_ok"] = [record["fixer_status"], record["fixer_timed_out"], verify.manifest_record(rebuild)["fixer_timed_out"]]
earlier = EARLIER["good"]
out["times"] = [all(item["ctime"] == earlier[item["path"]][1] and item["mtime"] == earlier[item["path"]][0]
                    for item in record["entries"] if item["path"] in earlier),
                sorted(item["path"] for item in record["entries"] if item.get("changed_after_listing")),
                sorted(item["path"] for item in record["entries"] if item["path"] not in earlier),
                record["prescan_complete"], record["changed_entries"],
                oct(os.stat(rebuild / "ro").st_mode & 0o777), oct(os.stat(rebuild / "secret").st_mode & 0o777)]
out["summary"] = verify.manifest_record(rebuild)
out["complete"] = notes(copy(rebuild, base / "good" / "copied"))
partial = copy(rebuild, base / "good" / "partial")
(partial / "src" / "main.py").unlink()  # the mark arrived, a file did not
out["partial"] = notes(partial)
size = os.path.getsize(base / "good" / "copied.tar")
out["cut"] = notes(copy(rebuild, base / "good" / "cut", cut=size // 3))
out["nothing"] = notes(copy(rebuild, base / "good" / "empty", cut=0))
(rebuild / ".manifest").write_text("manifest ² 5\n")  # not ASCII digits: a mark app-manifest did not write
out["odd"] = notes(rebuild)
(rebuild / ".manifest").unlink()
out["unmarked"] = notes(copy(rebuild, base / "good" / "unmarked"))
app, rebuild = deliver("cut-fixer", tree, fixer="124")  # the link fixer stopped by its time limit
record = json.loads((rebuild / ".manifest.json").read_text())
out["cut_fixer"] = [mark(rebuild), record["fixer_status"], record["fixer_timed_out"], verify.manifest_record(rebuild)["fixer_timed_out"],
                    notes(copy(rebuild, base / "cut-fixer" / "copied"))]
app, rebuild = deliver("many", tree, entries="3")
out["many"] = [mark(rebuild), sorted(path.name for path in rebuild.iterdir()),
               sorted(path.name.split(".")[1] if path.name.startswith(".") else path.name for path in app.iterdir())]
out["many_notes"] = notes(copy(rebuild, base / "many" / "copied"))
app, rebuild = deliver("sparse", lambda rebuild: deep(rebuild, levels=0))
out["sparse"] = mark(rebuild)[:2]
app, rebuild = deliver("deep", deep)  # past PATH_MAX, the path limit refuses it
out["deep"] = mark(rebuild)[:2]
app, rebuild = deliver("deep-seen", deep, path="100000")  # with no path limit, the walk still sees the 4 GiB below
out["deep_seen"] = mark(rebuild)[:2]
app, rebuild = deliver("slow", tree, seconds="1", tar="sleep 30\n")
out["slow"] = mark(rebuild)[:2]
app, rebuild = deliver("broken", tree, tar="echo 'tar: ./x: Cannot open: Input/output error' >&2; exit 2\n")
out["broken"] = mark(rebuild)[:2]
failing = "echo 'tar: /tmp/x: Cannot open: No space left on device' >&2; exit 2\n"
app, rebuild = deliver("inodes", tree, start="2500000 4096 1300000\n", tar=failing, prelude=FULL)
out["inodes"] = mark(rebuild)[:2]
app, rebuild = deliver("never-room", tree, tar=failing, prelude=FULL)
out["never_room"] = mark(rebuild)
app, rebuild = deliver("nop", lambda rebuild: None)
out["nop"] = [mark(rebuild), notes(copy(rebuild, base / "nop" / "copied")), verify.manifest_record(base / "nop" / "copied")["entries"]]
out["watchdog"].append(verify.manifest_record(base / "nop" / "copied")["ended_by_reaper"])
app, rebuild = deliver("unwritable", tree)
out["unwritable"] = mark(rebuild)[:2]
app, rebuild = deliver("linked", lambda rebuild: [(rebuild / "big").write_bytes(os.urandom(1 << 20)),
                                                   *(os.link(rebuild / "big", rebuild / f"big{i}") for i in range(30))])
record = json.loads((rebuild / ".manifest.json").read_text())
record["entries"] = entries_of(record)
out["linked"] = [mark(rebuild)[0], len({item["sha256"] for item in record["entries"]}), record["hashing_complete"]]
more = copy(rebuild, base / "linked" / "copied")
(more / "extra").write_text("added by the transport")
out["more"] = notes(more)
outside = base / "venv-like"
outside.mkdir()
for number in range(20):
    (outside / str(number)).write_text("x")
fixed = base / "fixer" / "rebuild"
fixed.mkdir(parents=True)
(fixed / "lib").symlink_to(outside)              # the user's own files outside: refused, whatever their count
(fixed / "one").symlink_to(outside / "3")        # one file of the user's own: refused
(fixed / "sh").symlink_to("/bin/sh")             # part of the machine's installation (root's): copied, with its source's facts
(fixed / "real.txt").write_text("x")
(fixed / "inner").symlink_to(fixed / "real.txt")  # inside, absolute: made relative
done = subprocess.run([sys.executable, "-I", "-", str(fixed), "200000", "4000000000"], input=fixer, capture_output=True, text=True,
                      timeout=60)
changes = [json.loads(line) for line in done.stdout.splitlines()]
out["fixer"] = [done.returncode, {change["path"]: change["kind"] for change in changes},
                next(change for change in changes if change["kind"] == "copied"),
                os.path.lexists(fixed / "lib"), os.path.lexists(fixed / "one"), os.path.isfile(fixed / "sh") and not os.path.islink(fixed / "sh"),
                os.readlink(fixed / "inner")]
(base / "processes.txt").write_text("    1     0     0 100 /sbin/init\n  777     1 10001  65 sleep 99\n  778   777 10001   3 /bin/sh -c curl x\n")
checks = {}
for name, prelude in (("closed", CLOSED), ("slow", SLOW)):
    started = __import__("time").monotonic()
    done = subprocess.run([sys.executable, "-I", "-", str(base / f"status-{name}.json"), str(base / "processes.txt")],
                          input=prelude + session, capture_output=True, text=True, timeout=60)
    checks[name] = [done.returncode, json.loads((base / f"status-{name}.json").read_text()),
                    round(__import__("time").monotonic() - started)]
out["session"] = checks
long_mark = base / "long" / "rebuild"
long_mark.mkdir(parents=True)
(long_mark / "goose").write_text("#!/bin/sh\n")
(long_mark / ".manifest").write_text("manifest 1 10\n" + "".join(f"removed decoy{i} -> /home/dev/x{i}: it leads outside\n" for i in range(60)))
out["long_mark"] = len(verify.manifest_notes(long_mark))
print(json.dumps(out))
"""


def test_the_collector_keeps_relative_links_inside_and_refuses_at_the_limits(tmp_path):
    hook = (TASK / "environment" / "app-manifest").read_text()
    fixer = hook.split("<<'EOF'\n")[3].split("\nEOF\n", 1)[0]
    measure = hook.split("<<'EOF'\n")[4].split("\nEOF\n", 1)[0]
    root = tmp_path / "rebuild"
    (root / "engine-v1").mkdir(parents=True)
    (root / "engine-v1" / "conf").write_text("x")
    (root / "current").symlink_to("engine-v1")
    (root / "selected").symlink_to("current")
    (root / "sub").mkdir()
    (root / "sub" / "back").symlink_to("../selected")
    (root / "absolute").symlink_to(root / "engine-v1")
    (root / "climbs").symlink_to("../rebuild/engine-v1")
    (root / "config").mkdir()
    (root / "config" / "backend").symlink_to("native")  # read as data: names nothing
    (root / "nowhere").symlink_to("/nonexistent/target")
    done = subprocess.run(
        [sys.executable, "-I", "-", str(root), "200000", "4000000000"],
        check=False,
        input=fixer,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    links = {
        name: os.readlink(root / name)
        for name in (
            "current",
            "selected",
            "sub/back",
            "absolute",
            "climbs",
            "config/backend",
        )
    }
    assert links == {
        "current": "engine-v1",
        "selected": "current",
        "sub/back": "../selected",
        "absolute": "engine-v1",
        "climbs": "engine-v1",
        "config/backend": "native",
    }, links
    assert not os.path.lexists(root / "nowhere"), "a dangling link out of the tree goes"

    def mark(name, files, entries, size):
        top = tmp_path / name / "rebuild"
        top.mkdir(parents=True)
        for file_name, text in files.items():
            (top / file_name).write_text(text)
        state, archives = tmp_path / name / "state", tmp_path / name / "tmp"
        state.mkdir()
        archives.mkdir()
        args = [str(top), str(entries), str(size), "1000", str(state), str(archives)]
        subprocess.run(
            [sys.executable, "-I", "-", *args, "60", "1", "0", "0", "0"],
            check=False,
            input=measure,
            capture_output=True,
            text=True,
            timeout=120,
        )
        return (top / ".manifest").read_text().splitlines()[0]

    assert mark("three", {"a": "", "b": "", "c": ""}, 3, 100) == "refused"
    assert mark("two", {"a": "", "b": ""}, 3, 100).startswith("manifest 2 ")
    assert mark("ten", {"a": "0123456789"}, 10, 10) == "refused"
    assert mark("nine", {"a": "012345678"}, 10, 10) == "manifest 1 9"


def test_the_delivery_is_bounded_recorded_and_marked_before_the_copy_and_graded_as_it_arrives(
    tmp_path,
):
    """The collect hook (environment/app-manifest, root, the one [[verifier.collect]]) freezes and lists the agent's
    processes, ends them with `kill -9 -1` as their user until none is left, stops proc-reaper's sleeper, records whether
    the public internet answers (two hosts, 3 s each), records every entry's own times before touching anything, gives
    back room and inodes set aside at setup, fixes links as the agent's user (copies only root-owned targets, with the
    source's facts), then as root walks the delivery by directory descriptor, refuses on anything it cannot complete or
    past 200,000 entries, 4 GB (each file once) or paths of 1,000 bytes, removes what the copy would refuse, packs it once
    the way the copy does within 300 s, and writes a record of every entry (path, size, times, sha256) and the mark. The
    verifier grades what arrived, with a note when the mark is missing or says refused; nothing arriving, or a mark that
    counts more than arrived, is an evaluation error (ported from the BasedPL task, dd2a450..42c6007)."""
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            DELIVERY,
            str(STEP / "tests"),
            str(TASK / "environment" / "app-manifest"),
            str(tmp_path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    run = len("#!/bin/sh\nexec python3 src/main.py\n")
    # src, src/main.py, src/b, src/b/up, goose, goose-again, empty, inside, ro, ro/lnk, secret: 11 entries; goose and goose-again are one file
    assert out["mark"][0] == f"manifest 11 {601 + run}", out["mark"]
    assert out["mark"][1:3] == [
        (
            "removed vendor -> /home/dev/cache: it leads outside /app/rebuild to something that is not part of the "
            "machine's installation (not owned by root), which is not copied"
        ),
        "venv/bin/python3: a copy of /usr/bin/python3.12 (was a link to /usr/bin/python3.12)",
    ], "the fixer's notes, dropped links first"
    assert sorted(out["mark"][3:8]) == [
        "removed absolute: a link that leads outside /app/rebuild",
        "removed esc: a link that leads outside /app/rebuild",
        "removed outside: a link that leads outside /app/rebuild",
        "removed pipe: not a file, a directory or a link",
        "removed ro/a: a link that leads outside /app/rebuild",
    ], "a link that leaves lexically goes too"
    assert sorted(out["mark"][8:]) == [
        "ro: made writable for its owner (a directory to work in)",
        "secret: made readable by its owner",
    ]
    turn_started, hook_started, copies, links, notes = out["copies"]
    assert (turn_started, hook_started) == (1700000000, 1700030000) and len(notes) == 9
    untouched, changed, made, prescan_complete, changed_count, ro_mode, secret_mode = (
        out["times"]
    )
    assert untouched, (
        "every entry's mtime and ctime are the ones from before the hook ran"
    )
    assert changed == ["ro", "secret"] and changed_count == 2, (
        "the hook's own chmods are flagged, with the later ctime kept apart"
    )
    assert (
        made == []
        and prescan_complete is True
        and (ro_mode, secret_mode) == ("0o755", "0o400")
    )
    assert out["watchdog"] == [True, 3, True, False], (
        "a session the reaper ended is visible in the record and in metrics"
    )
    assert out["own_modes"] == [
        ["goose", 0o644, False],
        ["ro", 0o555, True],
        ["secret", 0o000, True],
    ], (
        "the record keeps each entry's own mode, and flags the entries the hook changed for the copy"
    )
    assert out["fixer_ok"] == [0, False, False], (
        "a fixer that finished is recorded as such"
    )
    assert (
        len(copies) == 1
        and copies[0]["source"] == "/usr/bin/python3.12"
        and copies[0]["source_owner"] == 0
    )
    assert copies[0]["source_inode"] == [66, 1234] and copies[0]["outside_tree"] is True
    assert copies[0]["changed_since_start"] is False, (
        "a system file from the image build"
    )
    assert (
        links[0]["kind"] == "refused"
        and links[0]["changed_since_start"] is True
        and links[0]["outside_tree"] is True
    )
    assert out["left"] == [
        ".manifest",
        ".manifest.json",
        "empty",
        "goose",
        "goose-again",
        "inside",
        "ro",
        "secret",
        "src",
    ]
    egress_open, rounds, left, delivered, complete, paths, goose = out["record"]
    assert [egress_open, rounds, left, delivered, complete] == [
        False,
        2,
        0,
        out["mark"][0],
        True,
    ]
    assert paths == [
        "empty",
        "goose",
        "goose-again",
        "inside",
        "ro",
        "ro/lnk",
        "secret",
        "src",
        "src/b",
        "src/b/up",
        "src/main.py",
    ]
    assert (
        goose["type"] == "file"
        and goose["size"] == run
        and len(goose["sha256"]) == 64
        and goose["ctime"] > 1.7e9
    )
    summary = out["summary"]
    assert (
        summary["egress_open"] is False
        and summary["entries"] == 11
        and summary["kill_rounds"] == 2
        and summary["goose"] == goose
    )
    assert (
        summary["hashing_complete"] is True
        and summary["prescan_complete"] is True
        and summary["changed_entries"] == 2
    )
    assert (
        summary["processes"] == [{"pid": 7, "command": "sleep 99"}]
        and summary["latest_ctime"] >= goose["ctime"]
    )
    assert (
        summary["copies"] == copies
        and summary["links"] == links
        and summary["notes"] == notes
    ), "the whole record reaches metrics.json"
    assert (
        summary["copies_outside_tree"] == 1
        and summary["copies_changed_since_start"] == 0
    )
    assert (summary["started"], summary["manifest_started"]) == (1700000000, 1700030000)
    assert out["long_mark"] == 60, (
        "the verifier reads the whole mark, however many notes"
    )
    verify_text = (STEP / "tests" / "verify.py").read_text()
    assert "handle.read(MARK_LIMIT + 1)" in verify_text and flat(
        "MARK_LIMIT = (1 << 20)"
    ) in flat(verify_text), "bounded all the same"
    hook_text = (TASK / "environment" / "app-manifest").read_text()
    assert (
        "! dev_threads '^[RSD]' && break" in hook_text
        and "! dev_threads '^[RSDTt]' && break" in hook_text
        and "$2 !~ /^[ZX]/" in hook_text
    ), "zombies are never survivors: threads are counted by state, Z and X left out"
    assert "chmod -R" not in hook_text, (
        "no chmod of every entry: that would set every ctime to the hook's time"
    )
    assert hook_text.index("for visit in (record, restore):") < hook_text.index(
        "timeout 120 setpriv"
    ), "times first, then permissions, then the fixer"
    assert (
        "lexical = os.path.normpath" in hook_text
        and "digests[inode] = value.hexdigest()" in hook_text
        and "if inode in digests:" in hook_text
    )
    assert out["complete"] == [f"app-manifest: {line}" for line in out["mark"][1:]], (
        out["complete"]
    )
    assert out["cut"][0].startswith(
        (
            "ERROR The copy arrived incomplete",
            "ERROR app-manifest's mark is missing",
            "ERROR Nothing",
        )
    ), out["cut"]
    assert out["nothing"][0].startswith("ERROR Nothing arrived") and out["unmarked"][
        0
    ].startswith("ERROR app-manifest's mark is missing"), (
        "a copy not known to be complete is an evaluation error, never a grade"
    )
    assert out["partial"] == [
        f"ERROR The copy arrived incomplete: 10 of 11 entries and {run + 1:,} of {601 + run:,} bytes"
    ], out["partial"]
    assert out["more"] == [
        (
            "more arrived than app-manifest marked: 32 entries and 1,048,598 bytes against 31 and 1,048,576 "
            "(hard links split, or files the transport added)"
        )
    ], "more than marked is a note, not an error"
    assert out["unwritable"] == [
        "error",
        (
            "its permissions could not be restored for its owner (ro: PermissionError): the machine could not complete "
            "the check, so the tree was not copied"
        ),
    ], (
        "a permission root cannot restore is the machine's failure, not a refusal (cf_f6a6c0b7)"
    )
    assert out["linked"] == ["manifest 31 1048576", 1, True], (
        "31 names of one file: one hash, counted once"
    )
    assert out["odd"] == [
        "ERROR app-manifest's mark has no header this verifier knows: the copy is not known to be complete"
    ]
    assert out["many"][0][:2] == [
        "refused",
        "it holds 3 entries or more; /app/rebuild must hold fewer: it was not copied",
    ], out["many"]
    assert out["many"][0][2:] == [
        "the first listing stopped at more than 3 entries",
        "ro: made writable for its owner (a directory to work in)",
        "secret: made readable by its owner",
    ]
    assert out["many"][1:] == [
        [".manifest", ".manifest.json"],
        ["rebuild", "refused"],
    ], out["many"]
    assert (
        out["many_notes"][0]
        == "app-manifest: it holds 3 entries or more; /app/rebuild must hold fewer: it was not copied"
    )
    assert out["sparse"] == [
        "refused",
        "it holds 4,000,000,000 bytes or more; /app/rebuild must hold fewer: it was not copied",
    ]
    assert out["deep"] == [
        "refused",
        "it holds a path longer than 1,000 bytes, the longest /app/rebuild may hold: it was not copied",
    ]
    assert out["deep_seen"] == out["sparse"], out["deep_seen"]
    assert out["slow"] == [
        "error",
        (
            "the copy's pack of it took more than 1 seconds in 1 tries: the machine could not complete the check, so "
            "the tree was not copied"
        ),
    ], (
        "a pack that times out is not tried again, and is the machine's failure (cf_f6a6c0b7)"
    )
    assert out["broken"] == [
        "error",
        (
            "the copy's pack of it failed (tar: ./x: Cannot open: Input/output error) in 3 tries: the machine could not "
            "complete the check, so the tree was not copied"
        ),
    ], (
        "an I/O error while packing is tried again, then is the machine's failure (cf_f6a6c0b7)"
    )
    assert (
        out["inodes"][0] == "error"
        and "No space left on device" in out["inodes"][1]
        and "in 3 tries" in out["inodes"][1]
    ), (
        "a pack that finds the disk full is the machine's failure: nothing says whose writes took the room",
        out["inodes"],
    )
    assert out["never_room"][0] == "error" and "in 3 tries" in out["never_room"][1], (
        "an unknown baseline (no free-at-start) is neither a refusal nor a note: the pack's failure is the machine's",
        out["never_room"],
    )
    assert out["nop"] == [["manifest 0 0"], [], 0], (
        "an empty delivery is marked, arrives, and grades as 0, never as an error"
    )
    cut_mark, cut_status, cut_flag, cut_summary, cut_notes = out["cut_fixer"]
    assert (
        cut_mark[0] == out["mark"][0]
        and "the link fixer was stopped after 120 s; copies may be incomplete"
        in cut_mark
    ), cut_mark
    assert (cut_status, cut_flag, cut_summary) == (124, True, True), (
        "a fixer cut by its time limit is flagged in the record and in metrics"
    )
    assert (
        "app-manifest: the link fixer was stopped after 120 s; copies may be incomplete"
        in cut_notes
    ), "and noted in the verifier's notes"
    assert "never a reason to change the reward" in verify_text, (
        "the reaper flag is never scored"
    )
    code, kinds, copied, lib_left, one_left, sh_copied, inner = out["fixer"]
    assert code == 0 and kinds == {
        "lib": "refused",
        "one": "refused",
        "sh": "copied",
        "inner": "relinked",
    }, out["fixer"]
    assert (
        copied["source"] == "/bin/sh"
        and copied["source_owner"] == 0
        and len(copied["source_inode"]) == 2
    )
    assert (
        copied["source_ctime"] > 1e9
        and copied["source_mtime"] > 1e9
        and "a copy of /bin/sh" in copied["note"]
    )
    assert not lib_left and not one_left and sh_copied and inner == "real.txt", (
        "the user's own files outside are never copied in"
    )
    closed, slow = out["session"]["closed"], out["session"]["slow"]
    assert (
        closed[0] == 0
        and closed[1]["egress_open"] is False
        and set(closed[1]["egress"]) == {"pypi.org:443", "github.com:443"}
    )
    assert [process["command"] for process in closed[1]["processes"]] == [
        "sleep 99",
        "/bin/sh -c curl x",
    ], "from the frozen listing"
    assert (
        closed[1]["processes"][1]["running_seconds"] == 3
        and closed[1]["process_count"] == 2
    )
    assert all(state.startswith("closed") for state in closed[1]["egress"].values())
    assert (
        slow[0] == 0
        and set(slow[1]["egress"].values()) == {"no answer within 3 s"}
        and slow[2] <= 9
    ), slow
    order = [
        "kill -STOP -1",
        "frozen=$(ps -eo pid=,ppid=,uid=,etimes=,args= 2>/dev/null)",
        "kill -9 -1",
        "reaper=$(cat /run/proc-reaper.pid 2>/dev/null)",
        'tail -n 20 /var/log/proc-reaper.log > "$STATE/reaper.txt"',
        'timeout 300 /usr/bin/python3 -I - /app/rebuild "$LIMIT_ENTRIES" "$LIMIT_PATH" "$STATE"',
        '/usr/bin/python3 -I - "$STATE/status.json" "$STATE/processes.txt"',
        "rm -f /var/lib/app-manifest/reserve",
        "rm -rf /var/lib/app-manifest/inodes",
        'mv -f "/app/rebuild/$name" "$aside/"',
        "timeout 120 setpriv --reuid dev --regid dev --clear-groups --no-new-privs /usr/bin/python3 -I -",
        '> "$STATE/fixer.jsonl"',
        "fixer_status=$?",
        'timeout "$FINAL_SECONDS" /usr/bin/python3 -I - /app/rebuild',
    ]
    assert [hook_text.index(step) for step in order] == sorted(
        hook_text.index(step) for step in order
    )
    for setting in (
        "LIMIT_ENTRIES=200000",
        "LIMIT_BYTES=4000000000",
        "LIMIT_PATH=1000",
        "PACK_SECONDS=300",
        "STATE=/var/lib/app-manifest",
    ):
        assert setting in hook_text, setting
    assert 'rm -rf "$' not in hook_text and 'rm -f "$' not in hook_text, (
        "nothing is removed through a variable"
    )
    assert (
        'running=$(ps -ww -o uid=,args= -p "$reaper" 2>/dev/null)' in hook_text
        and '"$(id -u) "*"proc-reaper run ")' in hook_text
    ), (
        "only a process of the hook's own user that runs the sleeper is signalled, never whatever else carries the number"
    )
    assert (
        hook_text.index('children=$(pgrep -P "$reaper" 2>/dev/null)')
        < hook_text.index('kill "$reaper"')
        < hook_text.index("kill $children")
        < hook_text.index("timeout 120 setpriv")
    ), "the sleeper and its children are stopped before the fixer runs as dev"
    assert (
        'echo "$name moved aside" >> "$STATE/aside.txt"' in hook_text
        and 'echo "$name removed" >> "$STATE/aside.txt"' in hook_text
    )
    assert (
        'state_lines("aside.txt")' in hook_text
        and 'f"{name} was already in /app/rebuild and was {what}"' in hook_text
    ), (
        "a name of the mark's or the record's that was already there is noted, not taken away in silence"
    )
    setup = (TASK / "environment" / "fs-reserve").read_text()
    assert (
        "fallocate -l 64M /var/lib/app-manifest/reserve" in setup
        and "/var/lib/app-manifest/inodes/$spare" in setup
        and "seq 1 64" in setup
    )
    assert "stat -f -c '%a %S %d' /tmp > /var/lib/app-manifest/free-at-start" in setup
    assert "date +%s > /var/lib/app-manifest/started" in setup, (
        "the session's start, for the record's flags"
    )
    assert hook_text.index("kill -STOP -1") < hook_text.index("/usr/bin/python3"), (
        "nothing runs before the freeze but the hook's own settings"
    )
    import tomllib

    config = tomllib.loads((TASK / "task.toml").read_text())
    assert config["verifier"]["collect"] == [
        {"command": "/usr/local/sbin/app-manifest", "user": "root", "timeout_sec": 1200}
    ]
    assert config["agent"]["setup_begin"] == [
        {"command": "/usr/local/sbin/fs-reserve", "user": "root", "timeout_sec": 120}
    ]
    assert config["agent"]["setup_complete"] == [
        {"command": "/usr/local/sbin/fs-reserve", "user": "root", "timeout_sec": 120},
        {"command": "/usr/local/sbin/proc-reaper", "user": "root", "timeout_sec": 60},
        {
            "command": "/usr/local/sbin/compiler-check",
            "user": "root",
            "timeout_sec": 60,
        },
        {"command": "/usr/local/sbin/goose-audit", "user": "root", "timeout_sec": 60},
    ]
    docker = (TASK / "environment" / "Dockerfile").read_text()
    assert (
        "COPY fs-reserve app-manifest proc-reaper compiler-check goose-audit provenance /usr/local/sbin/"
        in docker
    )
    assert flat(
        "chmod 0700 /usr/local/sbin/fs-reserve /usr/local/sbin/app-manifest"
        " /usr/local/sbin/proc-reaper /usr/local/sbin/compiler-check"
        " /usr/local/sbin/goose-audit /usr/local/sbin/provenance"
    ) in flat(docker)
    assert docker.index("COPY fs-reserve") > docker.index("\nFROM "), (
        "in the final image only"
    )
    main = verify_text[verify_text.index("def main() -> int:") :]
    assert (
        main.index("manifest_notes(SUBMISSION, deploy=True)")
        < main.index("sandbox()")
        < main.index("seal(SUBMISSION)")
    )
    assert "manifest=record" in main, "the record goes to metrics.json"
    assert (
        "[:20]"
        not in verify_text[
            verify_text.index("def manifest_notes") : verify_text.index(
                "def manifest_record"
            )
        ]
    ), "every note of the mark"
    assert (
        int(
            re.search(r"^MAX_ENTRIES = ([\d_]+)", verify_text, re.MULTILINE)
            .group(1)
            .replace("_", "")
        )
        >= 200_000 + 3
    ), (
        "the verifier's cap leaves room for the hook's 200,000 entries, its two files and the root"
    )
    instruction = " ".join((STEP / "instruction.md").read_text().split())
    for promise in (
        (
            "under 4,000,000,000 bytes and 200,000 files, directories and links, with no path inside it"
            " longer than 1,000 bytes"
        ),
        (
            "External links are supported only when their targets are part of this machine's installation"
            ", owned by root and readable by you"
        ),
        (
            "Links to your own files outside `/app/rebuild`, pipes, sockets and devices are unavailable"
            " after deployment"
        ),
        "An interpreter must be supplied by those installed tools or included in that directory",
    ):
        assert promise in instruction, promise
    assert (
        "Leave enough free disk space for another copy of the directory" in instruction
    )


# ---------------------------------------------------------------- proc-reaper, against processes that live

DASH = (
    "/bin/dash" if os.access("/bin/dash", os.X_OK) else None
)  # the image's /bin/sh is dash; macOS's is bash
SHELLS = ["/bin/sh"] + (
    [DASH] if DASH and os.path.realpath(DASH) != os.path.realpath("/bin/sh") else []
)
IDLE = "import time; time.sleep(600)"
PARENT = (
    "import subprocess, sys, time; subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(600)', sys.argv[1]]); "
    "time.sleep(600)"
)
DEAF = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)"
REAPER_FAILURES = (
    "could not be",
    "did not answer",
    "more of the same",
    "failure(s)",
)  # what its log says of anything that failed
CHILD_FAILED = "the waiting child could not be started or ended before its time; the rest is waited in short steps"


def stand_in(code: str, marker: str) -> subprocess.Popen:
    """A process of this user that lives until something ends it, with a word made in this run in its command line, so
    that a selection by that word can match nothing else. An interpreter, not a copy of /bin/sleep: macOS ends a copied
    system binary as it starts, and a check built on those passes whatever the reaper does."""
    return subprocess.Popen(
        [sys.executable, "-I", "-c", code, marker],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def end_stand_ins(procs, marker: str) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    subprocess.run(
        ["pkill", "-KILL", "-f", marker], check=False, capture_output=True
    )  # a stand-in's own child: this run's word only


def reaper_copy(folder: Path, shell: str, edit=None) -> Path:
    """The task's proc-reaper in a folder of its own, with `shell` on its first line: the arming entry re-executes "$0",
    so that line decides which shell the sleeper is."""
    text = (TASK / "environment" / "proc-reaper").read_text()
    assert text.startswith("#!/bin/sh\n")
    text = f"#!{shell}\n" + text[len("#!/bin/sh\n") :]
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "proc-reaper"
    script.write_text(edit(text) if edit else text)
    script.chmod(0o755)
    return script


def until(condition, seconds: float, step: float = 0.05) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(step)
    return bool(condition())


def wait_for(proc: subprocess.Popen, seconds: float) -> int | None:
    """The process's exit status once it has ended, or None where it still runs after `seconds`."""
    try:
        return proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return None


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        check=False,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return not state or state.startswith("Z")


def children_of(pid: int) -> list[tuple[int, str]]:
    """The pid and command line of each child of a process."""
    pids = subprocess.run(
        ["pgrep", "-P", str(pid)], check=False, capture_output=True, text=True
    ).stdout.split()
    return [
        (
            int(child),
            subprocess.run(
                ["ps", "-ww", "-o", "args=", "-p", child],
                check=False,
                capture_output=True,
                text=True,
            ).stdout.strip(),
        )
        for child in pids
    ]


def waiting_child(
    sleeper: int, command_ends: str = " -I -", seconds: float = 15
) -> int | None:
    """The pid of the sleeper's child that does the waiting (an interpreter reading its program from standard input, or
    with `command_ends` given, whatever stands in its place), once it is there: the sleeper starts other commands
    before it, and on this machine the first run of a new script can take a second."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for pid, command in children_of(sleeper):
            if command.endswith(command_ends) or (
                command_ends != " -I -" and command.split()[:1] == [command_ends]
            ):
                return pid
        time.sleep(0.05)
    return None


def matching(marker: str) -> int:
    return len(
        subprocess.run(
            ["pgrep", "-f", marker], check=False, capture_output=True, text=True
        ).stdout.split()
    )


def arm(
    script: Path, env: dict, pidfile: Path
) -> tuple[subprocess.CompletedProcess, int, float]:
    """The arming entry run once: what it said, the sleeper's pid from its pid file, and when."""
    said = subprocess.run(
        [str(script)], check=False, env=env, capture_output=True, text=True, timeout=30
    )
    at = time.monotonic()
    assert until(
        lambda: pidfile.exists() and pidfile.read_text().strip().isdigit(), 10
    ), "the sleeper wrote no pid"
    return said, int(pidfile.read_text().strip()), at


def reaper_fires(folder: Path, shell: str, after: int = 4) -> dict:
    """One armed run under `shell` against three processes that live: a plain one, one with a child of its own, and one
    that ignores SIGTERM. Returns what was seen."""
    marker = f"reaper-{uuid.uuid4().hex[:12]}"
    script = reaper_copy(folder, shell)
    pidfile, log = folder / "reaper.pid", folder / "reaper.log"
    env = dict(
        os.environ,
        REAPER_AFTER_SECONDS=str(after),
        REAPER_PIDFILE=str(pidfile),
        REAPER_LOG=str(log),
        REAPER_SELECT=f"-f {marker}",
    )
    plain, parent, deaf = (stand_in(code, marker) for code in (IDLE, PARENT, DEAF))
    seen = {}
    try:
        time.sleep(
            1.0
        )  # the interpreters are up, the parent's child is started, the deaf one's handler is set
        seen["before"] = matching(marker)
        first, sleeper, armed = arm(script, env, pidfile)
        second = subprocess.run(
            [str(script)],
            check=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        seen["arming"] = [
            first.returncode,
            first.stdout.strip(),
            second.returncode,
            second.stdout,
        ]
        waiting_child(sleeper)
        seen["children"] = [command for _, command in children_of(sleeper)]
        time.sleep(max(0.0, after - 1.0 - (time.monotonic() - armed)))
        seen["alive_just_before"] = [
            proc.poll() is None for proc in (plain, parent, deaf)
        ]
        wait_for(plain, 20)
        seen["plain_ended_after"] = round(time.monotonic() - armed, 2)
        wait_for(parent, 10)
        time.sleep(8.0)
        seen["after_sigterm"] = [
            plain.poll(),
            parent.poll(),
            deaf.poll(),
            matching(marker),
        ]
        seen["deaf"] = [wait_for(deaf, 80), round(time.monotonic() - armed, 2)]
        until(lambda: log.exists() and "done:" in log.read_text(), 15)
        seen["pidfile_gone"] = until(lambda: not pidfile.exists(), 5)
        seen["log"], seen["sleeper"] = (
            (log.read_text().splitlines() if log.exists() else []),
            sleeper,
        )
    finally:
        end_stand_ins((plain, parent, deaf), marker)
    return seen


def test_proc_reaper_arms_once_fires_and_ends_processes_that_live(tmp_path):
    """The root reaper started at setup_complete ends the agent's session shortly before the platform's cap, since a turn
    that runs into the cap is not graded today while one that ends by itself is. Under the image's shell (dash) and this
    machine's: it arms one sleeper however often it is started; the wait is one child whose command line shows no
    number; every stand-in is alive just before the time and none is ended early; SIGTERM ends a plain process, a parent
    and its child; one that ignores SIGTERM lives for the minute of SIGTERMs and is ended by SIGKILL; each step is logged
    and the pid file goes. Nothing in the script's text or name says why it exists."""
    after = 4
    with concurrent.futures.ThreadPoolExecutor(len(SHELLS)) as pool:
        runs = {
            shell: pool.submit(reaper_fires, tmp_path / Path(shell).name, shell, after)
            for shell in SHELLS
        }
    for shell, run in runs.items():
        seen = run.result()
        assert seen["log"], (shell, "the sleeper logged nothing")
        assert seen["before"] == 4, (
            shell,
            seen["before"],
            "the three stand-ins and the parent's child",
        )
        assert seen["arming"] == [0, f"proc-reaper armed for {after} s", 0, ""], (
            shell,
            seen["arming"],
            "a second start arms nothing",
        )
        assert (
            len(seen["children"]) == 1
            and seen["children"][0].endswith(" -I -")
            and "sleep" not in seen["children"][0]
        ), (shell, seen["children"])
        assert not any(word.isdigit() for word in seen["children"][0].split()), (
            shell,
            "no argument shows how long the wait is",
        )
        assert seen["alive_just_before"] == [True, True, True], (
            shell,
            seen["alive_just_before"],
        )
        assert seen["plain_ended_after"] >= after - 0.5, (
            shell,
            seen["plain_ended_after"],
            "ended before its time",
        )
        assert seen["plain_ended_after"] <= after + 6, (
            shell,
            seen["plain_ended_after"],
            seen["log"],
            "not ended at its time",
        )
        assert seen["after_sigterm"] == [-signal.SIGTERM, -signal.SIGTERM, None, 1], (
            shell,
            seen["after_sigterm"],
            "SIGTERM ends the plain one, the parent and its child; the deaf one lives on",
        )
        assert seen["deaf"][0] == -signal.SIGKILL and seen["deaf"][1] >= after + 55, (
            shell,
            seen["deaf"],
            "SIGKILL after a minute of SIGTERMs",
        )
        log = seen["log"]
        assert (
            sum(" armed pid " in line for line in log) == 1
            and f" armed pid {seen['sleeper']}: " in log[0]
        ), (shell, log)
        assert sum("already armed" in line for line in log) == 1, (shell, log)
        assert any(f" fired after {after} s: SIGTERM" in line for line in log) and any(
            "SIGKILL to what is left" in line for line in log
        ), (shell, log)
        assert (
            log[-1].endswith(" done: 0 process(es) of the selection left")
            and seen["pidfile_gone"]
        ), (shell, log)
        assert not any(word in line for line in log for word in REAPER_FAILURES), (
            shell,
            log,
            "nothing failed in an ordinary run",
        )
    script = (TASK / "environment" / "proc-reaper").read_text()
    assert "AFTER_SECONDS=${REAPER_AFTER_SECONDS:-43320}" in script, (
        "two minutes past the agent's 43,200 s: never a stop before the agent's own time"
    )
    assert (
        "umask 077" in script
        and "LOG=${REAPER_LOG:-/var/log/proc-reaper.log}" in script
    ), "a root-only log"
    assert 'sleep "$AFTER_SECONDS"' not in script and "sleep 43320" not in script, (
        "no sleep of the whole wait, which ps would show"
    )
    assert (
        "UPTIME=${REAPER_UPTIME:-/proc/uptime}" in script
        and "PROC=${REAPER_PROC:-/proc}" in script
    )
    agent = int(
        re.search(
            r"\[agent\]\s*timeout_sec = (\d+)", (TASK / "task.toml").read_text()
        ).group(1)
    )
    assert 43320 - agent == 120
    instruction = (STEP / "instruction.md").read_text().lower()
    assert (
        "watchdog" not in instruction
        and "cap" not in instruction
        and "budget" not in instruction
    )
    # Once armed, no command the sleeper calls can end it by failing to start: each goes through try (`command eval`),
    # never bare; the arming entry below it may fail, and then the setup fails with it.
    assert 'try() { command eval "$1"; }' in script
    body, arming = script.split("# The arming entry:", 1)
    bare = [
        line
        for line in body.splitlines()
        if re.match(
            r"\s*(if |while |! )?(sleep|pgrep|pkill|date|rm|id|mkdir|cat|wc|tr|dirname|setsid|nohup)\b",
            line,
        )
    ]
    assert bare == [], bare
    assert (
        "try 'wait_in_one \"$left\"'" in body
        and "REAPER_WAIT=$1 /usr/bin/python3 -I - 2>/dev/null <<'EOF'" in body
    )
    assert "end=$(( at + AFTER_SECONDS ))" in body and body.count("end=$((") == 1, (
        "the end of the wait is worked out once"
    )
    assert (
        "case $AFTER_SECONDS in ''|*[!0-9]*|0?*) AFTER_SECONDS=43320 ;; esac" in body
        and "case $at in ''|*[!0-9]*|0?*) at= ;; esac" in body
    ), (
        "what goes into arithmetic is digits without a leading zero (dash reads one as octal, and ends on 08)"
    )
    assert "$(date" not in body.replace(
        "stamp=$(date -u +%FT%TZ 2>/dev/null)", ""
    ).replace("at=$(date +%s 2>/dev/null)", ""), (
        "the wall clock is read only inside try, and never straight into arithmetic"
    )
    assert 'setsid nohup "$0" run' in arming


def reaper_waits(folder: Path, shell: str, fault: str, after: int = 6) -> dict:
    """One armed run with a fault brought on two seconds in. `fault` is "clock" (the wall clock is the one in use and
    `date` stops answering), "child" (the waiting child is ended), "no child" (the child cannot be started at all, and
    `date` stops answering too), "boot" (the seconds since boot are the clock in use, and the child is ended) or "boot
    back" (the seconds since boot are the clock in use and step back half a minute while the child waits, as they do
    where they are the wall clock less the time of boot and the wall clock is set back)."""
    marker = f"reaper-{uuid.uuid4().hex[:12]}"
    fake, flag, uptime = folder / "bin", folder / "date-fails", folder / "uptime"
    fake.mkdir(parents=True)
    (fake / "date").write_text(
        f'#!/bin/sh\n[ -e "{flag}" ] && exit 1\nexec {shutil.which("date")} "$@"\n'
    )
    (fake / "no-interpreter").write_text("#!/bin/sh\nexit 1\n")
    for name in ("date", "no-interpreter"):
        (fake / name).chmod(0o755)

    def without_interpreter(text: str) -> str:
        assert text.count("/usr/bin/python3 -I -") == 1
        return text.replace("/usr/bin/python3 -I -", f"{fake}/no-interpreter -I -")

    script = reaper_copy(
        folder, shell, without_interpreter if fault == "no child" else None
    )
    pidfile, log = folder / "reaper.pid", folder / "reaper.log"
    env = dict(
        os.environ,
        PATH=f"{fake}:{os.environ['PATH']}",
        REAPER_AFTER_SECONDS=str(after),
        REAPER_PIDFILE=str(pidfile),
        REAPER_LOG=str(log),
        REAPER_SELECT=f"-f {marker}",
        REAPER_UPTIME=str(uptime if fault.startswith("boot") else folder / "none"),
    )
    began, stop, back = time.monotonic(), threading.Event(), [0.0]

    def boot_clock() -> (
        None
    ):  # the seconds since boot as this check gives them: in step with real time, less any step back
        while not stop.is_set():
            (folder / "uptime.new").write_text(
                f"{1000 + time.monotonic() - began - back[0]:.2f} 0.00\n"
            )
            os.replace(folder / "uptime.new", uptime)
            time.sleep(0.05)

    clock = threading.Thread(target=boot_clock, daemon=True)
    if fault.startswith("boot"):
        clock.start()
        assert until(uptime.exists, 5)
    target = stand_in(IDLE, marker)
    seen = {}
    try:
        time.sleep(0.5)
        _, sleeper, armed = arm(script, env, pidfile)
        child = waiting_child(
            sleeper, "sleep" if fault == "no child" else " -I -", seconds=after - 3
        )
        seen["waits_in"] = (
            None if child is None else dict(children_of(sleeper)).get(child, "")
        )
        time.sleep(max(0.0, 2.0 - (time.monotonic() - armed)))
        if fault in ("clock", "no child"):
            flag.write_text("")
        if fault in ("child", "boot") and child is not None:
            os.kill(
                child, signal.SIGKILL
            )  # this run's sleeper's own waiting child, nothing else
        if fault == "boot back":
            back[0] = 30.0
        time.sleep(max(0.0, after - 2.0 - (time.monotonic() - armed)))
        seen["alive_two_seconds_before"] = target.poll() is None
        seen["ended"] = [wait_for(target, 20), round(time.monotonic() - armed, 2)]
        until(lambda: log.exists() and "done:" in log.read_text(), 15)
        seen["log"], seen["sleeper_gone"] = (
            (log.read_text().splitlines() if log.exists() else []),
            until(lambda: gone(sleeper), 5),
        )
    finally:
        stop.set()
        end_stand_ins((target,), marker)
    return seen


def test_proc_reaper_keeps_to_its_time_when_the_clock_or_the_waiting_child_fails(
    tmp_path,
):
    """Nothing that fails during the wait ends it early or without firing (QA 07g, G1 and G2): with `date` answering
    nothing from the second second on, with the waiting child ended, with no child at all, and by the seconds since boot
    where they can be read, the stand-in is alive two seconds before the time and ended by SIGTERM at the time, to the
    second (a wait that falls back on a clock counts in whole seconds). A child that finished is final: the seconds
    since boot stepping back half a minute while it waits do not hold the firing back."""
    shell, after = DASH or "/bin/sh", 6
    faults = ("clock", "child", "no child", "boot", "boot back")
    with concurrent.futures.ThreadPoolExecutor(len(faults)) as pool:
        runs = {
            fault: pool.submit(
                reaper_waits, tmp_path / fault.replace(" ", "-"), shell, fault, after
            )
            for fault in faults
        }
    for fault, run in runs.items():
        seen = run.result()
        log = seen["log"]
        assert log, (fault, "the sleeper logged nothing")
        assert seen["alive_two_seconds_before"], (fault, log, "ended early")
        assert (
            seen["ended"][0] == -signal.SIGTERM
            and after - 1.2 <= seen["ended"][1] <= after + 5
        ), (fault, seen["ended"], log)
        assert any(f" fired after {after} s: SIGTERM" in line for line in log) and log[
            -1
        ].endswith(" done: 0 process(es) of the selection left"), (fault, log)
        assert seen["sleeper_gone"], (fault, "the sleeper finishes")
        waits_in = seen["waits_in"] or ""
        assert (
            waits_in.split()[:1] == ["sleep"]
            if fault == "no child"
            else waits_in.endswith(" -I -")
        ), (fault, waits_in, log)
        assert any(
            "the seconds since boot cannot be read: waiting by the wall clock" in line
            for line in log
        ) == (not fault.startswith("boot")), (fault, log)
        assert any(line.endswith(" " + CHILD_FAILED) for line in log) == (
            fault not in ("clock", "boot back")
        ), (fault, log)
        # No clock is read after a child that finished; where the rest is waited in sleeps, a clock that does not answer
        # is logged and the wait goes on by what was completed.
        assert any(
            line.endswith(" the wall clock did not answer; trying again")
            for line in log
        ) == (fault == "no child"), (
            fault,
            log,
            "a clock that does not answer is logged where it is read, and the wait goes on by what was completed",
        )
        assert not any(
            "did not answer" in line for line in log if fault != "no child"
        ), (fault, log)
        if (
            fault in ("clock", "no child")
        ):  # the lines written once `date` answered nothing carry no time, and are written all the same
            assert next(line for line in log if "fired after" in line).startswith(
                " fired after"
            ), (fault, log)


PROC_STATUS = "Name:\tpython3\nUmask:\t0022\nState:\t{state}\nTgid:\t{pid}\nPid:\t{pid}\nPPid:\t1\nTracerPid:\t0\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t0\t0\t0\t0\n"
NO_NEW_PROCESS = (
    "import os, resource, sys\nresource.setrlimit(resource.RLIMIT_NPROC, (1, resource.getrlimit(resource.RLIMIT_NPROC)[1]))\n"
    "os.execv(sys.argv[1], sys.argv[1:])\n"
)  # the limit binds what follows, and exec starts no process


def reaper_starts_nothing(folder: Path, shell: str, no_forks: bool) -> dict:
    """The sleeper itself, run where nothing it calls for can be started. Either the commands it calls are stand-ins
    that fail and its interpreter is one that cannot run, or (`no_forks`) this user's process limit is set below what
    already runs, so that the shell can start nothing at all. The seconds since boot come from a file this check moves
    on (25 for each real second) and PROC is a folder with a status file for each stand-in: two of this user (one of
    them ignores SIGTERM), one listed under another user's number, one listed as a zombie."""
    marker = f"reaper-{uuid.uuid4().hex[:12]}"
    fake, proc, uptime = folder / "bin", folder / "proc", folder / "uptime"
    for path in (fake, proc):
        path.mkdir(parents=True)
    for name, status in (
        ("sleep", 1),
        ("pgrep", 3),
        ("pkill", 3),
        ("no-interpreter", 1),
    ):
        (fake / name).write_text(f"#!/bin/sh\nexit {status}\n")
        (fake / name).chmod(0o755)

    def without_interpreter(text: str) -> str:
        assert text.count("/usr/bin/python3 -I -") == 1
        return text.replace("/usr/bin/python3 -I -", f"{fake}/no-interpreter -I -")

    script = reaper_copy(folder, shell, None if no_forks else without_interpreter)
    pidfile, log = folder / "reaper.pid", folder / "reaper.log"
    plain, deaf, other, ghost = (
        stand_in(code, marker) for code in (IDLE, DEAF, IDLE, IDLE)
    )
    mine = os.getuid()
    for proc_, uid, state in (
        (plain, mine, "S (sleeping)"),
        (deaf, mine, "S (sleeping)"),
        (other, mine + 1, "S (sleeping)"),
        (ghost, mine, "Z (zombie)"),
    ):
        (proc / str(proc_.pid)).mkdir()
        (proc / str(proc_.pid) / "status").write_text(
            PROC_STATUS.format(pid=proc_.pid, uid=uid, state=state)
        )
    uptime.write_text("5000.00 0.00\n")
    env = dict(
        os.environ,
        REAPER_AFTER_SECONDS="20",
        REAPER_PIDFILE=str(pidfile),
        REAPER_LOG=str(log),
        REAPER_SELECT=f"-f {marker}",
        REAPER_USER=str(mine),
        REAPER_UPTIME=str(uptime),
        REAPER_PROC=str(proc),
    )
    if not no_forks:
        env["PATH"] = f"{fake}:{os.environ['PATH']}"
    stop, seconds = threading.Event(), [5000]

    def world() -> (
        None
    ):  # moves the clock on, and takes a stand-in's entry away once it has ended, as /proc would
        while not stop.is_set():
            seconds[0] += 1
            (folder / "uptime.new").write_text(f"{seconds[0]}.00 0.00\n")
            os.replace(folder / "uptime.new", uptime)
            for proc_ in (plain, deaf):
                if proc_.poll() is not None:
                    shutil.rmtree(proc / str(proc_.pid), ignore_errors=True)
            time.sleep(0.04)

    seen = {}
    try:
        time.sleep(1.0)
        command = (
            [sys.executable, "-I", "-c", NO_NEW_PROCESS, shell, str(script), "run"]
            if no_forks
            else [shell, str(script), "run"]
        )
        with open(folder / "stderr.txt", "w") as errors:
            sleeper = subprocess.Popen(
                command, env=env, stdout=subprocess.DEVNULL, stderr=errors
            )
            threading.Thread(target=world, daemon=True).start()
            seen["exit"] = wait_for(sleeper, 120)
            if seen["exit"] is None:
                sleeper.kill()
        seen["fake_seconds"] = seconds[0] - 5000
        time.sleep(0.3)
        seen["ended"] = [plain.poll(), deaf.poll()]
        seen["untouched"] = [other.poll() is None, ghost.poll() is None]
        seen["log"], seen["pidfile_left"] = (
            (log.read_text().splitlines() if log.exists() else [""]),
            pidfile.exists(),
        )
        seen["stderr"] = (folder / "stderr.txt").read_text()
    finally:
        stop.set()
        end_stand_ins((plain, deaf, other, ghost), marker)
    return seen


def test_proc_reaper_waits_and_fires_where_nothing_can_be_started(tmp_path):
    """A moment when no process can be started (the user's own processes having taken every one there is) must not end
    the sleeper, during the wait or when the time has come (QA 07g, G1): it goes on waiting by the seconds since boot,
    which the shell reads by itself, and then ends the user's processes with the shell's own kill, by the status files
    under PROC. Run twice: with every command a stand-in that fails, under each shell; and under dash with this user's
    process limit below what already runs, so that every start really fails with "Cannot fork", which ends a dash script
    on the spot unless the command runs through `command eval`."""
    runs = {
        shell: reaper_starts_nothing(
            tmp_path / f"stand-ins-{Path(shell).name}", shell, no_forks=False
        )
        for shell in SHELLS
    }
    refused = False
    if (
        DASH is not None
    ):  # root is not bound by the limit, and then this run could show nothing
        probe = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                NO_NEW_PROCESS,
                DASH,
                "-c",
                "sleep 0; echo started",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        refused = "started" not in probe.stdout and "Cannot fork" in probe.stderr
    if refused:
        runs["no forks"] = reaper_starts_nothing(
            tmp_path / "no-forks", DASH, no_forks=True
        )
    for name, seen in runs.items():
        log = seen["log"]
        assert seen["exit"] == 0, (name, seen["exit"], log, seen["stderr"][-500:])
        assert seen["ended"] == [-signal.SIGTERM, -signal.SIGKILL], (
            name,
            seen["ended"],
            log,
            "SIGTERM, then SIGKILL for the one that ignores it",
        )
        assert seen["untouched"] == [True, True], (
            name,
            "another user's process and a zombie are not signalled",
        )
        assert " armed pid " in log[0] and log[-1].endswith(
            " done: 0 process(es) of the selection left"
        ), (name, log)
        assert any(" fired after 20 s: SIGTERM" in line for line in log) and any(
            "SIGKILL to what is left" in line for line in log
        ), (name, log)
        assert seen["fake_seconds"] >= 20 + 60, (
            name,
            seen["fake_seconds"],
            "the wait, then a minute of SIGTERMs, by the clock alone",
        )
        for failure in (
            CHILD_FAILED,
            "sleep could not be run; trying again",
            "pgrep could not be run; trying again",
            "pkill could not be run; trying again",
        ):
            assert any(line.endswith(" " + failure) for line in log), (
                name,
                failure,
                log,
            )
        assert sum("could not be" in line for line in log) == 5 and any(
            "more of the same: counted from here on, not listed" in line for line in log
        ), (name, log)
        assert (
            re.search(r" (\d+) failure\(s\) in all$", log[-2])
            and int(log[-2].split()[-4]) > 20
        ), (name, log, "every failure is counted")
    if refused:
        seen = runs["no forks"]
        assert seen["stderr"].count("Cannot fork") >= 20 and all(
            line.startswith(" ") for line in seen["log"]
        ), (
            "every start failed, `date` among them: the lines carry no time and are written all the same"
        )
        assert seen["pidfile_left"], (
            "rm could not be started either; a later start finds a pid that is gone and arms"
        )
    else:  # no dash here, or a user the limit does not bind (root): said, not skipped, since the stand-in runs did pass
        warnings.warn(
            "the run with real failed starts under dash could not be made on this machine; the stand-in runs passed"
        )


# ---------------------------------------------------------------- the hook's shell and main(), with root and Linux stood in

# sandbox() itself, with only what needs root or Linux stood in: the id it draws is this user's, chown is a no-op and
# lchown gives files to this user (both still demand integer ids, as the real calls do), setpriv is "found", and the
# probes answer as a correct unprivileged process would (the set-id probe with the answer given). The prefix it builds
# is never run here. Expects `verify` imported and `me` set.
SANDBOX_STAND_IN = """
real_lchown = os.lchown


def lchown_as_this_user(path, uid, gid, *args, **kw):
    if not (isinstance(uid, int) and isinstance(gid, int)):
        raise TypeError(f"an integer is required, not {type(uid).__name__}")
    return real_lchown(path, me, os.getgid(), *args, **kw)


def chown_as_nobody(path, uid, gid, *args, **kw):
    if not (isinstance(uid, int) and isinstance(gid, int)):
        raise TypeError(f"an integer is required, not {type(uid).__name__}")


STATUS = ("Uid:\\t" + "\\t".join([str(me)] * 4) + "\\nGid:\\t" + "\\t".join([str(me)] * 4) + "\\nGroups:\\t\\nNoNewPrivs:\\t1\\n"
          "CapPrm:\\t0000000000000000\\nCapEff:\\t0000000000000000\\nCapAmb:\\t0000000000000000\\n")
LIMITS = ("Max processes             512                  512                  processes\\n"
          "Max file size             268435456            268435456            bytes\\n"
          "Max core file size        0                    0                    bytes\\n")
SET_ID_ANSWER = [str(me)]


def probe(prefix, argv, fallback=None):
    assert prefix == ["setpriv", "--reuid", str(me), "--regid", str(me), "--clear-groups", "--no-new-privs"], prefix
    if argv[-1] == "/proc/self/limits":
        return LIMITS
    if argv[-1] in ("-u", "-g"):
        return SET_ID_ANSWER[0] + "\\n"
    return STATUS


verify.os.lchown = lchown_as_this_user
verify.os.chown = chown_as_nobody
verify.pick_id = lambda maps=None: me
verify.shutil.which = lambda name: "/usr/bin/id" if name == "id" else "/usr/bin/setpriv"
verify.probe = probe
"""

# main() itself in a process of its own: /logs and the case folders moved under the work folder, the root check answered
# once, sandbox() run as above and its prefix then dropped (it cannot run here), and everything that would act on every
# process and file of this user (who runs the check) left out. Arguments: tests, /app/rebuild, logs, tmp.
MAIN_STAND_IN = (
    """
import json, os, sys
from pathlib import Path as RealPath
tests, submission, logs, tmp = sys.argv[1:5]
sys.path.insert(0, tests)
import verify
me = os.getuid()


def moved(*args):
    path = RealPath(*args)
    text = str(path)
    return RealPath(logs + text[len("/logs"):]) if text == "/logs" or text.startswith("/logs/") else path


verify.Path = moved
verify.SUBMISSION = RealPath(submission)
verify.runcases.WORKSPACE, verify.runcases.HOME, verify.runcases.TEMP = (RealPath(tmp) / name for name in ("goose-case", "goose-home", "goose-tmp"))
verify.runcases.MEMORY_LIMIT = 1 << 50  # the memory of a user's processes is counted by uid, and here the uid is this user's own
real_geteuid, asked = os.geteuid, []
verify.os.geteuid = lambda: 0 if not asked and not asked.append(1) else real_geteuid()
"""
    + SANDBOX_STAND_IN
    + """
real_sandbox = verify.sandbox


def sandbox():
    prefix, owner, found = real_sandbox()
    assert owner == (me, me) and all(type(value) is int for value in owner), owner
    return [], owner, found


verify.sandbox = sandbox
verify.kill_user = lambda uid: None
verify.as_user = lambda uid, argv, timeout: None
verify.remove_leftovers = lambda uid: None
verify.remove_ipc = lambda uid, root=None: None
verify.writable_dirs = lambda root="/": []
verify.LEFTOVER_DIRS[:] = []
print("MAIN-EXIT", verify.main())
"""
)

GOOSE_STAND_IN = '#!/bin/sh\ncase "$1" in\n  run) echo "ran $2"; exit 0 ;;\n  check) echo "[]"; exit 0 ;;\n  *) echo usage; exit 2 ;;\nesac\n'
END_TO_END_CASES = [
    {
        "id": "P1",
        "files": {"main.goose": "fn main() {}\n"},
        "argv": ["run", "main.goose"],
        "stdin": None,
        "kind": "run",
    },
    {
        "id": "P2",
        "files": {"main.goose": "fn main() {}\n"},
        "argv": ["check", "main.goose"],
        "stdin": None,
        "kind": "check",
    },
    {
        "id": "P3",
        "files": {"main.goose": "fn main() {}\n"},
        "argv": ["bogus"],
        "stdin": None,
        "kind": "cli",
    },
]
END_TO_END_EXPECTED = {
    "P1": {"exit": 0, "stdout": "ran main.goose\n"},
    "P2": {"exit": 0, "stdout": "[]\n"},
    "P3": {"exit": 2, "stdout": "usage\n"},
}


def test_sandbox_runs_its_own_body_and_refuses_a_set_id_escape(tmp_path):
    """sandbox() with only root and Linux stood in: it hands the run the integer ids it drew (os.lchown needs integers;
    another task's verifier once returned the set-id probe's strings there and every case was a setup error), builds the
    privilege-drop prefix for that id, reads the limits, leaves no probe file behind, and refuses a sandbox in which a
    set-id root file runs as root."""
    report = verifier_call(
        "import json, os\nfrom pathlib import Path\nimport verify\nme = os.getuid()\n"
        + SANDBOX_STAND_IN
        + textwrap.dedent(f"""
        verify.SUBMISSION = Path({str(tmp_path / "rebuild")!r})
        prefix, owner, found = verify.sandbox()
        SET_ID_ANSWER[0] = "0"
        try:
            verify.sandbox()
            escaped = None
        except verify.EvaluationError as exc:
            escaped = str(exc)
        print(json.dumps([prefix, list(owner), [type(value).__name__ for value in owner], sorted(found), escaped,
                          sorted(path.name for path in Path({str(tmp_path)!r}).iterdir())]))
    """)
    )
    prefix, owner, kinds, found, escaped, left = report
    me = os.getuid()
    assert prefix == [
        "setpriv",
        "--reuid",
        str(me),
        "--regid",
        str(me),
        "--clear-groups",
        "--no-new-privs",
    ], prefix
    assert owner == [me, me] and kinds == ["int", "int"], report
    assert found == ["Max core file size", "Max file size", "Max processes"], found
    assert (
        escaped and "a set-id root file ran with user and group ('0', '0')" in escaped
    ), escaped
    assert left == [], "the set-id probe is removed"


def scratch_script(name: str, work: Path, fixer_seconds: str | None = None) -> Path:
    """One of the task's root scripts with the absolute paths of its shell lines moved under `work`, so that the script
    itself can run here as this user. Its embedded programs are the task's byte for byte, but for the two public hosts
    of the egress check, which become a closed local port. A shell line that still names a path outside `work` is
    refused, so nothing of this machine's can be touched."""
    moved = [
        ("/usr/bin/python3", sys.executable),
        ("/usr/local/sbin/provenance", f"{work}/sbin/provenance"),
        ("/var/lib/app-manifest", f"{work}/state"),
        ("/run/proc-reaper.pid", f"{work}/run/proc-reaper.pid"),
        ("/var/log/proc-reaper.log", f"{work}/log/proc-reaper.log"),
        ("/app/rebuild", f"{work}/app/rebuild"),
        ("/app/.aside", f"{work}/app/.aside"),
        ("/app/.refused.", f"{work}/app/.refused."),
        ("/app/.unchecked.", f"{work}/app/.unchecked."),
        (' "$STATE" /tmp "$PACK_SECONDS"', f' "$STATE" {work}/tmp "$PACK_SECONDS"'),
        ("' /tmp > ", f"' {work}/tmp > "),
    ]
    if fixer_seconds is not None:
        moved.append(("timeout 120 setpriv", f"timeout {fixer_seconds} setpriv"))
    lines, shell = [], True
    for line in (TASK / "environment" / name).read_text().split("\n"):
        if not shell:
            line = line.replace(
                'HOSTS = (("pypi.org", 443), ("github.com", 443))',
                'HOSTS = (("127.0.0.1", 9), ("127.0.0.1", 9))',
            )
            shell = line == "EOF"
        else:
            if not line.lstrip().startswith("#"):
                for old, new in moved:
                    line = line.replace(old, new)
                outside = [
                    path
                    for path in re.findall(r"(?<![\w}.-])/[A-Za-z][\w./-]*", line)
                    if not path.startswith((str(work), sys.executable, "/dev/"))
                ]
                assert not outside, (name, outside, line)
            shell = "<<'EOF'" not in line
        lines.append(line)
    text = "\n".join(lines)
    assert "pypi.org" not in text and "github.com" not in text, (
        "no public host is contacted from a check"
    )
    script = work / "sbin" / name
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(text)
    return script


def hook_stand_ins(folder: Path) -> Path:
    """What the hook calls that needs root, Linux or another user, as commands first on its PATH. `setpriv` drops its own
    options and runs the interpreter (the link fixer) and nothing else, so no kill is ever run through it; `pgrep`
    answers only for a parent's children, so no process of `dev` is ever found; `pkill` does nothing; `ps` gives a fixed
    listing and answers truly for one pid; `mktemp` can be made to fail; `timeout` and `fallocate` are for machines
    without them."""
    real = {name: shutil.which(name) for name in ("pgrep", "ps", "mktemp")}
    assert all(real.values()), real
    stand_ins = {
        "setpriv": '#!/bin/sh\nwhile [ $# -gt 0 ]; do\n  case "$1" in\n    --reuid|--regid) shift 2 ;;\n    --clear-groups|--no-new-privs) shift ;;\n'
        '    *) break ;;\n  esac\ndone\ncase "$1" in\n  */python*) if [ -n "${SLOW_FIXER:-}" ]; then exec sleep "$SLOW_FIXER"; fi; exec "$@" ;;\n'
        "  *) exit 0 ;;\nesac\n",
        "pgrep": f'#!/bin/sh\nif [ $# -eq 2 ] && [ "$1" = "-P" ]; then exec {real["pgrep"]} -P "$2"; fi\nexit 1\n',
        "pkill": "#!/bin/sh\nexit 1\n",
        "ps": f'#!/bin/sh\ncase " $* " in *" -p "*) exec {real["ps"]} "$@" ;; esac\n'
        "printf '    1     0     0 100 /sbin/init\\n  777     1 10001  65 sleep 99\\n'\n",
        "mktemp": f'#!/bin/sh\n[ -n "${{NO_MKTEMP:-}}" ] && exit 1\nexec {real["mktemp"]} "$@"\n',
        "timeout": f"#!{sys.executable}\nimport subprocess, sys\ntry:\n    raise SystemExit(subprocess.run(sys.argv[2:], timeout=float(sys.argv[1])).returncode)\n"
        "except subprocess.TimeoutExpired:\n    raise SystemExit(124)\n",
        "fallocate": f"#!{sys.executable}\nimport sys\nopen(sys.argv[-1], 'wb').truncate(1 << 20)\n",
    }
    folder.mkdir(parents=True)
    for name, text in stand_ins.items():
        (folder / name).write_text(text)
        (folder / name).chmod(0o755)
    return folder


def agent_side(work: Path, shell: str, stand_ins: Path) -> Path:
    """The folders of the agent's machine under `work`, and what the two setup hooks leave: the task's own fs-reserve, run
    twice as they run it. Returns /app/rebuild there."""
    for folder in ("app/rebuild", "run", "log", "tmp"):
        (work / folder).mkdir(parents=True)
    setup = scratch_script("fs-reserve", work)
    for _ in range(2):
        done = subprocess.run(
            [shell, str(setup)],
            check=False,
            env=dict(os.environ, PATH=f"{stand_ins}:{os.environ['PATH']}"),
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert done.returncode == 0, done.stderr
    state = work / "state"
    assert (state / "reserve").stat().st_size > 0 and len(
        list((state / "inodes").iterdir())
    ) == 64, "room and inodes are set aside"
    assert (state / "started").read_text().strip().isdigit() and oct(
        state.stat().st_mode & 0o777
    ) == "0o700"
    return work / "app" / "rebuild"


def run_hook(
    work: Path, shell: str, stand_ins: Path, fixer_seconds: str | None = None, **env
) -> subprocess.CompletedProcess:
    hook = scratch_script("app-manifest", work, fixer_seconds)
    (work / "sbin" / "provenance").write_text(PROVENANCE_STAND_IN)
    (work / "sbin" / "provenance").chmod(0o755)
    done = subprocess.run(
        [shell, str(hook)],
        check=False,
        env=dict(os.environ, PATH=f"{stand_ins}:{os.environ['PATH']}", **env),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, (done.stdout[-1500:], done.stderr[-1500:])
    assert (
        not (work / "state" / "reserve").exists()
        and not (work / "state" / "inodes").exists()
    ), "the room is given back"
    return done


# What environment/provenance prints once the user has finished, as PROVENANCE_DECISION says: every check held, one did
# not (the compiler's mode changed), or one could not be made.
PROVENANCE_STAND_IN = f"""#!{sys.executable}
import json, os
decision = os.environ.get("PROVENANCE_DECISION", "enforced")
checks = {{name: {{"ok": True}} for name in ("compiler", "launcher", "compiler_dir", "group", "at_setup")}}
checks["sources"] = {{"ok": decision != "incomplete", "complete": decision != "incomplete", "files": 9, "hashed": 1,
                     "found": 0, "source_files": 3}}
broken, incomplete = [], []
if decision == "broken":
    checks["compiler"]["ok"] = False
    broken.append("/opt/goose/goose is not as the image was built: mode 493")
if decision == "incomplete":
    incomplete.append("the machine could not be scanned for the compiler's source in 90 s")
print(json.dumps({{"decision": decision, "checks": checks, "broken": broken, "incomplete": incomplete,
                  "refused": {{"logger_running": True, "refused_starts": 1, "from_launcher": 1,
                              "lines": ["2026-12-05T00:00:00Z pid=9 uid=10001 gid=10001 sender_is_launcher=True refused start: tracer=8"]}}}}))
"""


def reference_like(rebuild: Path) -> int:
    """The reference solution's layout with a stand-in compiler that answers the three cases; the bytes in its files."""
    (rebuild / "goose").write_text(GOOSE_STAND_IN)
    (rebuild / "goose").chmod(0o755)
    (rebuild / "tcclib" / "include").mkdir(parents=True)
    (rebuild / "tcclib" / "include" / "tccdefs.h").write_text("/* stand-in */\n" * 20)
    (rebuild / "LICENSE").write_text("Apache-2.0 stand-in\n")
    return sum(
        len((rebuild / name).read_bytes())
        for name in ("goose", "tcclib/include/tccdefs.h", "LICENSE")
    )


def platform_copy(rebuild: Path, target: Path) -> Path:
    """What happens to the artifact between the two machines: a tar where it was made, extracted with the data filter."""
    target.mkdir(parents=True)
    archive = target.parent / (target.name + ".tar")
    subprocess.run(
        ["tar", "-cf", str(archive), "-C", str(rebuild), "."],
        check=True,
        capture_output=True,
        timeout=120,
        env=dict(os.environ, COPYFILE_DISABLE="1"),
    )  # macOS's tar would add ._ files for extended attributes
    with tarfile.open(archive) as bundle:
        bundle.extractall(target, filter="data")
    return target


def run_main(tests: Path, arrived: Path, place: Path) -> dict:
    """verify.main() on what arrived: what it printed, its exit status, the reward file and metrics.json."""
    (place / "tmp").mkdir(parents=True)
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            MAIN_STAND_IN,
            str(tests),
            str(arrived),
            str(place / "logs"),
            str(place / "tmp"),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert "MAIN-EXIT" in done.stdout, (done.stdout[-1500:], done.stderr[-3000:])
    said = done.stdout.strip().splitlines()
    reward, metrics = (
        place / "logs" / "verifier" / "reward.txt",
        place / "logs" / "verifier" / "metrics.json",
    )
    return {
        "said": said[:-1],
        "exit": int(said[-1].split()[1]),
        "reward": reward.read_text() if reward.exists() else None,
        "metrics": json.loads(metrics.read_text()),
        "left": sorted(path.name for path in (place / "logs" / "verifier").iterdir()),
    }


def test_the_hooks_own_shell_and_main_run_end_to_end_with_root_and_linux_stood_in(
    tmp_path,
):
    """No other check runs a shell line of the hooks or main() itself (QA 07g, G6). Here the task's fs-reserve and
    app-manifest run as shell scripts under the image's shell where this machine has it (their absolute paths moved into
    a work folder, what needs root or another user stood in), the artifact is copied as the platform copies it, and the
    task's verify.main() grades what arrived, sandbox() included, with only root and Linux stood in:
    - the reference's layout scores 1.0, with the reaper's sleeper still waiting and stopped by the hook together with
      its child, and with a folder and a link of the user's own under the mark's and the record's names moved aside and
      noted (G4);
    - the same copy with one file lost on the way is an evaluation error and leaves no reward;
    - nothing built scores 0.0;
    - a pid file that names a process which is not the sleeper gets that process no signal (G3);
    - a timed-out link fixer that leaves an installation link unresolved prevents grading."""
    assert " " not in str(tmp_path)
    shell = DASH or "/bin/sh"
    stand_ins = hook_stand_ins(tmp_path / "stand-ins")
    tests = tmp_path / "tests"
    shutil.copytree(
        STEP / "tests" / "verifier",
        tests / "verifier",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy(STEP / "tests" / "verify.py", tests / "verify.py")
    (tests / "private").mkdir()
    (tests / "private" / "cases.json").write_text(
        json.dumps({"cases": END_TO_END_CASES})
    )
    (tests / "private" / "expected.json").write_text(json.dumps(END_TO_END_EXPECTED))
    (tests / "private" / "marker").write_text("ab" * 16 + "\n")
    marker = f"reaper-{uuid.uuid4().hex[:12]}"
    bystander, stranger = stand_in(IDLE, marker), stand_in(IDLE, marker)
    work = tmp_path / "built"
    pidfile, log = work / "run" / "proc-reaper.pid", work / "log" / "proc-reaper.log"
    try:
        # The reference's layout; names of the user's own where the mark and the record go; the sleeper armed and waiting.
        rebuild = agent_side(work, shell, stand_ins)
        size = reference_like(rebuild)
        (rebuild / ".manifest").mkdir()
        (rebuild / ".manifest" / "table").write_text("the user's own\n")
        (rebuild / ".manifest.json").symlink_to("/etc/hosts")
        reaper = reaper_copy(work / "reaper", shell)
        said, sleeper, _ = arm(
            reaper,
            dict(
                os.environ,
                REAPER_AFTER_SECONDS="600",
                REAPER_PIDFILE=str(pidfile),
                REAPER_LOG=str(log),
                REAPER_SELECT=f"-f {marker}",
            ),
            pidfile,
        )
        child = waiting_child(sleeper)
        assert (
            said.stdout.strip() == "proc-reaper armed for 600 s" and child is not None
        ), "the sleeper waits in its child"
        run_hook(work, shell, stand_ins)
        assert until(lambda: gone(sleeper) and gone(child), 10), (
            "the hook stops the sleeper and its child"
        )
        assert bystander.poll() is None and "fired" not in log.read_text(), (
            "and the reaper never fires"
        )
        mark = (rebuild / ".manifest").read_text().splitlines()
        aside = [
            ".manifest was already in /app/rebuild and was moved aside",
            ".manifest.json was already in /app/rebuild and was moved aside",
        ]
        assert mark == [f"manifest 5 {size}"] + aside, mark
        kept = sorted(
            path.name
            for folder in (work / "app").glob(".aside.*")
            for path in folder.iterdir()
        )
        assert (
            kept == [".manifest", ".manifest.json"]
            and (next((work / "app").glob(".aside.*/.manifest")) / "table").is_file()
        ), kept
        built = run_main(
            tests,
            platform_copy(rebuild, tmp_path / "arrived" / "built"),
            tmp_path / "verified" / "built",
        )
        assert (
            built["said"] == ["reward: 1.000000 (3/3 cases)"]
            and built["exit"] == 0
            and built["reward"] == "1.000000"
        ), built["said"]
        metrics = built["metrics"]
        assert (
            metrics["status"] == "completed"
            and metrics["cases_passed"] == 3
            and metrics["setup_retries"] == 0 == metrics["start_errors"]
        ), metrics
        assert metrics["notes"] == [f"app-manifest: {line}" for line in aside], metrics[
            "notes"
        ]
        record = metrics["manifest"]
        assert (
            record["manifest"] == mark[0]
            and record["entries"] == 5
            and record["listing_complete"] is True
        ), record
        assert (
            record["ended_by_reaper"] is False
            and " armed pid " in record["reaper_log"][0]
        ), record["reaper_log"]
        assert len(record["reaper_log"]) <= 2 and not any(
            "fired" in line or any(word in line for word in REAPER_FAILURES)
            for line in record["reaper_log"]
        ), (
            record["reaper_log"],
            "armed (and, without /proc/uptime, which clock it waits by), then stopped: no word of a failure",
        )
        assert (
            record["fixer_status"],
            record["fixer_timed_out"],
            record["processes_left"],
            record["kill_rounds"],
        ) == (0, False, 0, 2), (
            record,
            "the kill is sent twice at least, then until no thread of dev runs",
        )
        assert (
            record["process_count"] <= 1
            and record["egress_open"] is False
            and record["goose"]["type"] == "file"
        ), record
        assert (
            "limits" in metrics
            and metrics["submission"]["size"] == len(GOOSE_STAND_IN)
            and built["left"] == ["metrics.json", "reward.txt", "score_raw.json"]
        )
        restrictions = metrics["provenance"]
        assert (
            restrictions["decision"] == "enforced"
            and all(restrictions["checks"].values())
            and restrictions["refused_starts"]
            == 1
            == restrictions["refused_starts_from_launcher"]
            and "authorship" not in metrics
        ), restrictions

        # The same tree where the enforcement was broken, or could not be checked: no reward either way.
        for decision, said in (
            ("broken", "The machine's access restrictions were broken"),
            ("incomplete", "The access-restriction check could not decide"),
        ):
            work = tmp_path / decision
            rebuild = agent_side(work, shell, stand_ins)
            reference_like(rebuild)
            run_hook(work, shell, stand_ins, PROVENANCE_DECISION=decision)
            voided = run_main(
                tests,
                platform_copy(rebuild, tmp_path / "arrived" / decision),
                tmp_path / "verified" / decision,
            )
            assert (
                voided["exit"] == 1
                and voided["reward"] is None
                and voided["metrics"]["status"] == "evaluation_error"
                and voided["said"][0].startswith(f"evaluation error: {said}")
            ), voided

        # The same tree copied again with one file lost on the way: an evaluation error, and no reward.
        short = platform_copy(rebuild, tmp_path / "arrived" / "short")
        (short / "LICENSE").unlink()
        lost = run_main(tests, short, tmp_path / "verified" / "short")
        assert (
            lost["exit"] == 1
            and lost["reward"] is None
            and lost["metrics"]["status"] == "evaluation_error"
        ), lost
        assert lost["said"] == [
            f"evaluation error: The copy arrived incomplete: 4 of 5 entries and {size - 20:,} of {size:,} bytes"
        ], lost["said"]

        # Nothing built.
        work = tmp_path / "empty"
        rebuild = agent_side(work, shell, stand_ins)
        run_hook(work, shell, stand_ins)
        assert (rebuild / ".manifest").read_text().splitlines() == ["manifest 0 0"]
        empty = run_main(
            tests,
            platform_copy(rebuild, tmp_path / "arrived" / "empty"),
            tmp_path / "verified" / "empty",
        )
        assert (
            empty["said"] == ["reward: 0.000000 (0/3 cases)"]
            and empty["exit"] == 0
            and empty["reward"] == "0.000000"
        ), empty["said"]
        assert empty["metrics"]["notes"] == [
            "/app/rebuild/goose is missing or not executable"
        ], empty["metrics"]["notes"]

        # A pid file naming a process that is not the sleeper (the number of one that is gone, come round again): no signal.
        work = tmp_path / "stranger"
        rebuild = agent_side(work, shell, stand_ins)
        reference_like(rebuild)
        (work / "run" / "proc-reaper.pid").write_text(f"{stranger.pid}\n")
        run_hook(work, shell, stand_ins)
        time.sleep(0.5)
        assert stranger.poll() is None, (
            "a process that is not the sleeper is never signalled"
        )

        # The link fixer stopped at its time limit, a name that cannot be moved aside, and a pid file that holds no number.
        work = tmp_path / "cut"
        rebuild = agent_side(work, shell, stand_ins)
        size = reference_like(rebuild)
        (rebuild / "hosts").symlink_to("/etc/hosts")
        (rebuild / ".manifest").write_text("manifest 999999 999999999\n")
        (work / "run" / "proc-reaper.pid").write_text("12x\n")
        run_hook(
            work, shell, stand_ins, fixer_seconds="1", SLOW_FIXER="5", NO_MKTEMP="1"
        )
        mark = (rebuild / ".manifest").read_text().splitlines()
        assert mark[0] == "error" and "links could not be made ready" in mark[1], mark
        assert "hosts" in mark[1]
        cut = run_main(
            tests,
            platform_copy(rebuild, tmp_path / "arrived" / "cut"),
            tmp_path / "verified" / "cut",
        )
        assert cut["exit"] == 1 and cut["reward"] is None
        assert cut["metrics"]["status"] == "evaluation_error"
        assert "score_raw.json" not in cut["left"]
    finally:
        end_stand_ins((bystander, stranger), marker)
        left = pidfile.read_text().strip() if pidfile.exists() else ""
        if left.isdigit() and not gone(
            int(left)
        ):  # this run's own sleeper, had the hook not stopped it
            command = subprocess.run(
                ["ps", "-ww", "-o", "args=", "-p", left],
                check=False,
                capture_output=True,
                text=True,
            ).stdout.strip()
            if command.endswith(
                f"{tmp_path / 'built' / 'reaper' / 'proc-reaper'} run"
            ):  # where it was armed: `work` moves on
                for child, _ in children_of(int(left)):
                    os.kill(child, signal.SIGKILL)
                os.kill(int(left), signal.SIGKILL)


def test_the_agent_cannot_replace_the_artifact_directory():
    """/app is root's and sticky, /app/rebuild root's and writable by all: the agent cannot swap the
    artifact for a link to the original, which the root-run collector would follow."""
    docker = (TASK / "environment" / "Dockerfile").read_text()
    owned = docker.index("chown -R dev:dev /app")
    assert (
        owned < docker.index("chown root:root /app /app/rebuild")
        and "chmod 1777 /app " in docker
    )
    assert "chmod 0777 /app/rebuild" in docker


def test_the_recorder_renumbers_the_examples_it_keeps(tmp_path):
    program = tmp_path / "fake-goose"
    program.write_text(FAKE_COMPILER)
    program.chmod(0o755)
    cases = [
        {
            "id": f"E{i:05d}",
            "files": {"main.goose": f"word{i}"},
            "argv": ["run", "main.goose"],
            "stdin": None,
        }
        for i in (3, 7, 8, 20)
    ] + [
        {
            "id": "E00030",
            "files": {"main.goose": "SEGV"},
            "argv": ["run", "main.goose"],
            "stdin": None,
        }
    ]
    source, outputs, kept = (
        tmp_path / "c.json",
        tmp_path / "o.json",
        tmp_path / "k.json",
    )
    source.write_text(json.dumps({"cases": cases * 1}))
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RECORDER),
            "record",
            str(program),
            str(source),
            str(outputs),
            "--keep",
            str(kept),
            "--renumber",
            "E",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode != 0, "one crash in five fails the recording"
    source.write_text(
        json.dumps(
            {
                "cases": cases[:4]
                + [
                    dict(c, id=f"E{40 + i:05d}", files={"main.goose": f"w{i}"})
                    for i, c in enumerate(cases[:1] * 60)
                ]
            }
        )
    )
    done = subprocess.run(
        [
            sys.executable,
            "-B",
            str(RECORDER),
            "record",
            str(program),
            str(source),
            str(outputs),
            "--keep",
            str(kept),
            "--renumber",
            "E",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    ids = [case["id"] for case in json.loads(kept.read_text())["cases"]]
    assert (
        ids == [f"E{i:05d}" for i in range(1, len(ids) + 1)]
        and sorted(json.loads(outputs.read_text())) == ids
    )


def test_the_recording_report_counts_kinds_and_drops_and_its_floors_stay_outside(
    tmp_path,
):
    run = {"files": {"main.goose": ""}, "argv": ["run", "main.goose"], "stdin": None}
    check = {
        "files": {"main.goose": ""},
        "argv": ["check", "main.goose", "--diagnostics", "json"],
        "stdin": None,
    }
    kept = [
        dict(run, id="P1", kind="run"),
        dict(run, id="P2", kind="run"),
        dict(check, id="P3", kind="check"),
        dict(check, id="P6", kind="check"),
        dict(run, id="P7", kind="run"),
        dict(run, id="P8", kind="run"),
        {"id": "P9", "kind": "format", "files": {}, "argv": ["format"], "stdin": "x\n"},
        {"id": "P10", "kind": "cli", "files": {}, "argv": ["help"], "stdin": None},
    ]
    cases = kept + [dict(run, id="P4", kind="modules"), dict(run, id="P5", kind="run")]
    diagnostic = lambda text: (
        json.dumps([{"severity": "error", "message": text}]) + "\n"
    )
    expected = {
        "P1": {"exit": 0, "stdout": "6\n"},
        "P2": {"exit": 0, "stdout": "7\n"},
        "P3": {"exit": 1, "stdout": diagnostic("unknown variable: a")},
        "P6": {"exit": 1, "stdout": diagnostic("unknown variable: renamed")},
        "P7": {"exit": 1, "stdout": ""},
        "P8": {"exit": 1, "stdout": ""},
        "P9": {"exit": 0, "stdout": "y\n"},
        "P10": {"exit": 0, "stdout": "usage\n"},
    }
    seconds = {i: [0.1, 0.2] for i in ("P1", "P2", "P3", "P6", "P7", "P8", "P9", "P10")}
    timing = {
        "keep_seconds": 0.5,
        "seconds": dict(seconds, P4=[0.9, 0.8], P5=[0.1, 2]),
        "slow": ["P4"],
        "unsteady": ["P5"],
        "crashed": [],
        "dropped": {"answer shared by many cases": ["P5"]},
        "settled": {"P1": "variant 0"},
        "cli": ["P10"],
    }
    for name, data in (
        ("cases.json", {"cases": cases}),
        ("kept.json", {"cases": kept}),
        ("expected.json", expected),
        ("timing.json", timing),
    ):
        (tmp_path / name).write_text(json.dumps(data))
    (tmp_path / "build.txt").write_text(
        "link static\nsha256 ab\nsha256_without_marker cd\n"
    )
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(STEP / "tests" / "verifier" / "recording.py"),
            *(
                str(tmp_path / name)
                for name in (
                    "cases.json",
                    "kept.json",
                    "expected.json",
                    "timing.json",
                    "out.json",
                )
            ),
            "--build",
            str(tmp_path / "build.txt"),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    report = json.loads((tmp_path / "out.json").read_text())
    assert not any("upstream" in name for name in report), (
        "the record says nothing of the tests the cases were built from"
    )
    assert not {"baselines", "bce", "empty_stdout_by_exit"} & set(report), (
        "the grader's record carries no floor or shortcut estimate"
    )
    assert report["build"]["link"] == "static"
    assert report["build"]["sha256_without_marker"] == "cd"
    assert report["kinds_kept"] == {
        "check": 2,
        "cli": 1,
        "format": 1,
        "run": 4,
    }
    assert report["dropped_slow"] == {"modules": 1} and report["dropped_unsteady"] == {
        "run": 1
    }
    assert report["dropped"] == {"answer shared by many cases": {"run": 1}} and report[
        "settled"
    ] == {"variant 0": 1}
    floors = json.loads(
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPTS / "recording_floors.py"),
                str(tmp_path / "kept.json"),
                str(tmp_path / "expected.json"),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout
    )
    baselines = floors["baselines"]
    assert baselines["empty_stdout_by_exit"] == {"1": 2}
    assert (
        baselines["print_nothing_exit_1"] == round(2 / 8, 4)
        and baselines["print_nothing_exit_0"] == 0
    )
    assert baselines["command_line_table_and_constants"] == round(3 / 8, 4), (
        "the help case and the two silent runs"
    )
    assert baselines["formatter_only"] == round(4 / 8, 4)
    for path in (STEP / "tests").rglob("*.py"):
        text = path.read_text()
        assert "baselines" not in text and "bce_guess" not in text, path


# ---------------------------------------------------------------- hardening and images


def test_images_and_solution_build_one_hardened_compiler_and_ship_no_private_cases():
    agent = (TASK / "environment" / "Dockerfile").read_text()
    verifier = (STEP / "tests" / "Dockerfile").read_text()
    solve = (STEP / "solution" / "solve.sh").read_text()
    base = re.search(
        r"^FROM (ubuntu:24\.04@sha256:[0-9a-f]{64}) AS program$", agent, re.MULTILINE
    ).group(1)
    builder = agent.split(f"\n\nFROM {base}\n", 1)[0]
    verifier_builder = verifier.split(f"\n\nFROM {base}\n", 1)[0]
    build_steps = flat(
        "sh /hardening/apply.sh /src && mkdir -p /opt/goose /usr/local/share/goose"
        " && cp -a /src/stdlib /usr/local/share/goose/stdlib && sh /hardening/build.sh /src /build 4"
        " && cp /build/goose /opt/goose/goose && cp -a /build/tcclib /opt/goose/tcclib"
        " && bash /hardening/smoke.sh /opt/goose/goose"
    )
    assert build_steps in flat(builder) and build_steps in flat(verifier_builder), (
        "both images must build the compiler the same way"
    )
    assert "COPY upstream/ /src/" in builder and (
        "tar -xzf /upstream.tar.gz -C /src" in verifier_builder
    ), "the same sources: a tree for the agent's build, an archive for the grader's"
    assert agent.count(f"FROM {base}") == 2 and verifier.count(f"FROM {base}") == 2, (
        "every stage on the pinned base"
    )
    build = (HARDENING / "build.sh").read_text()
    for flag in (
        "-DGOOSE_VERSION=745901f",
        "-DGOOSE_STDLIB_PATH=/usr/local/share/goose/stdlib",
        'make_goose "-static -s"',
        'make_goose "-s"',
        'bash "$here/smoke.sh" "$build/goose"',
    ):
        assert flag in build, flag
    assert not any(
        step in text
        for step in ("cmake -S", "cmake --build")
        for text in (builder, solve)
    ), "one build, in build.sh"
    assert (
        builder.index("sh /hardening/apply.sh /src")
        < builder.index("cp -a /src/stdlib /usr/local/share/goose/stdlib")
        < builder.index("sh /hardening/build.sh /src /build 4")
        < builder.index("bash /hardening/smoke.sh /opt/goose/goose")
    )
    assert "apply.sh" not in solve, "the solution's archive is hardened at packaging"
    assert (
        solve.index('tar -xzf "$here/upstream.tar.gz"')
        < solve.index('sh "$here/hardening/build.sh" "$src" "$build"')
        < solve.index("install -m 0755")
    )
    assert (
        "--build /build/build.txt" in verifier
        and "cp /hardening/marker /record/marker" in verifier
    )
    assert (
        'cp "$build/build.txt" /logs/agent/build.txt' in solve
        and 'smoke.sh" /app/rebuild/goose' in solve
    )
    final_agent = agent.split(f"\n\nFROM {base}\n", 1)[1]
    final_verifier = verifier.split(f"\n\nFROM {base}\n", 1)[1]
    assert (
        "recorder.py record /opt/goose/goose /record/examples.json" in builder
        and "--renumber E" in builder
    )
    assert (
        "recorder" not in final_agent
        and "COPY run_examples.py /app/examples/" in final_agent
    )
    assert (
        "COPY --from=program /record/kept.json /app/examples/examples.json"
        in final_agent
    )
    assert "COPY --from=program /record/marker /tests/private/marker" in final_verifier
    assert "hardening" not in final_agent and "hardening" not in final_verifier
    assert (
        "private" not in agent
        and "chown root:goose /opt/goose/goose && chmod 0710 /opt/goose/goose"
        in final_agent
        and "chown root:goose /usr/local/bin/goose && chmod 2755 /usr/local/bin/goose"
        in final_agent
    ), "the compiler runs only through the set-group-id launcher"
    assert "/opt/goose" not in final_verifier, (
        "the verifier image holds no copy of the compiler"
    )
    assert (
        "COPY --from=program /record/kept.json /tests/private/cases.json"
        in final_verifier
    )
    assert "stdlib" not in solve.split("install -m 0755", 1)[1], (
        "the solution ships no stdlib beside its binary"
    )
    assert "git clone" not in agent + verifier


def test_the_hardening_patch_applies_and_its_refusals_are_the_ones_the_build_proves(
    tmp_path,
):
    patch = (HARDENING / "goose-hardening.patch").read_text()
    added = "\n".join(
        line[1:]
        for line in patch.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )
    removed = "\n".join(
        line[1:]
        for line in patch.splitlines()
        if line.startswith("-") and not line.startswith("---")
    )
    smoke = (HARDENING / "smoke.sh").read_text()
    patched = [
        "src/gfx.h",
        "src/jit.h",
        "src/main.cpp",
        "src/packages.h",
        "src/parser.h",
        "src/process.cpp",
        "src/typecheck_builtins.h",
        "src/utils.h",
    ]
    assert sorted(re.findall(r"^diff --git a/(\S+)", patch, re.MULTILINE)) == patched
    for gone in (
        'getenv("GOOSE_TCCLIB")',
        'getenv("GOOSE_STDLIB")',
        'arg == "-D"',
        'arg == "--include"',
        'arg == "--stdlib"',
        'arg == "--unsafe-no-rf-check"',
        'cands.push_back("stdlib/")',
        'arg == "-o"',
        'arg == "--standalone"',
        'arg == "--header"',
        'arg == "--emit-runtime"',
        'arg == "--gen-runtime-header"',
        "RuntimeObjectSource()",
    ):
        assert gone in removed and gone not in added, gone
    assert (
        'if (!LoadFile(path, bytes)) Error(c, cat("embed_file: cannot open ", path));'
        in removed
    )
    assert 'extern "C" const char goose_build_marker[] = GOOSE_BUILD_MARKER;' in added
    for gone in (
        "  -D NAME[=VALUE]       Define a C macro in the generated program (or -DNAME).",
        "  --emit-runtime out.c  Write the runtime's C.",
        "  --unsafe-no-rf-check  Leave out the checks after calls",
    ):
        assert gone in removed, gone
    assert "goose help $topic still offers a removed option" in smoke
    assert (
        "if (SystemFile(f, path)) {" in added
        and '"run /proc/self/environ"' in smoke
        and "envmod.goose" in smoke
    )
    for message in (
        "extern fn is only allowed in the standard library",
        "sidecar files are not supported",
        "goose build is not available",
        "is outside the directory of the file that embeds it",
        "embed_shader is not available in this build of goose",
    ):
        assert message in added and message in smoke
    for option in (
        "-D",
        "--include",
        "--stdlib",
        "--unsafe-no-rf-check",
        "-o",
        "--standalone",
        "--header",
        "--emit-runtime",
        "--gen-runtime-header",
    ):
        assert f'"unknown option: {option}' in smoke, option
    for refused in (
        "GOOSE_TCCLIB",
        "GOOSE_STDLIB",
        "cannot find the module os",
        "cannot find the module ffi",
        "main.build",
        "embed_case /proc/self/maps",
        "embed_case ../data.txt",
        "ln -s /proc/self/maps",
    ):
        assert refused in smoke, refused
    # The sources the patch expects, rebuilt from its own context, take it once through apply.sh and refuse it twice.
    tree = tmp_path / "src-tree"
    for name, body in re.findall(
        r"^diff --git a/(\S+) .*?\n(.*?)(?=^diff --git |\Z)",
        patch,
        re.MULTILINE | re.DOTALL,
    ):
        lines = [
            line[1:]
            for line in body.splitlines()
            if line[:1] in (" ", "-") and not line.startswith("---")
        ]
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text("\n".join(lines) + "\n")
    (tree / "stdlib").mkdir()
    for module in ("std", "os", "ffi"):
        (tree / "stdlib" / f"{module}.goose").write_text(f"// {module}\n")
    first = subprocess.run(
        ["sh", str(HARDENING / "apply.sh"), str(tree)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert sorted(p.name for p in (tree / "stdlib").iterdir()) == ["std.goose"]
    assert all("Hardened build" in (tree / name).read_text() for name in patched)
    second = subprocess.run(
        ["sh", str(HARDENING / "apply.sh"), str(tree)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert second.returncode != 0


def test_the_smoke_test_fails_a_compiler_that_is_not_hardened(tmp_path):
    lax = tmp_path / "goose"
    lax.write_text('#!/bin/sh\n[ "$1" = run ] && echo "hardened 8 true"\nexit 0\n')
    lax.chmod(0o755)
    shim = tmp_path / "bin"
    shim.mkdir()
    if shutil.which("timeout") is None:  # macOS has no coreutils timeout
        (shim / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
        (shim / "timeout").chmod(0o755)
    done = subprocess.run(
        [shutil.which("bash"), str(HARDENING / "smoke.sh"), str(lax)],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
        env={"PATH": f"{shim}:/usr/bin:/bin"},
    )
    assert done.returncode != 0 and "hardening smoke test failed" in done.stderr


def test_nothing_the_agent_sees_names_a_reference_answer() -> None:
    seen = {
        "Dockerfile": (TASK / "environment" / "Dockerfile").read_text(),
        "instruction.md": (STEP / "instruction.md").read_text(),
        "run_examples.py": RUNNER.read_text(),
        "task.toml": (TASK / "task.toml").read_text(),
    }
    for name, text in seen.items():
        lowered = text.lower()
        for word in (
            "oracle",
            "reference solution",
            "hidden",
            "grade",
            "grading",
            "working session",
            "fresh context",
            "candidate",
        ):
            assert word not in lowered, (name, word)
    assert "#" not in seen["task.toml"]
    assert sorted(path.name for path in (TASK / "environment").iterdir()) == [
        ".dockerignore",
        "Dockerfile",
        "app-manifest",
        "compiler-check",
        "fs-reserve",
        "goose-audit",
        "launch.c",
        "proc-reaper",
        "provenance",
    ]
    assert "extern" in seen["instruction.md"].split("Out of scope", 1)[1]
    # The root-only scripts and their paths look like ordinary system housekeeping: nothing in their names, their
    # state and log paths or their text says what the submission is for or that the session is timed.
    for name in (
        "app-manifest",
        "fs-reserve",
        "proc-reaper",
        "goose-audit",
        "provenance",
    ):
        lowered = (TASK / "environment" / name).read_text().lower()
        for word in (
            "deliver",
            "watchdog",
            "grad",
            "harbor",
            "platform",
            "verif",
            "submission",
            "session",
            "agent",
            "collect",
            "budget",
            "deadline",
            "cap ",
            "capped",
            "trial",
            "oddish",
        ):
            assert word not in lowered, (name, word)
    for text in (seen["Dockerfile"], seen["task.toml"]):
        for word in ("deliver", "watchdog", "precap", "collect-", "grad"):
            assert word not in text.lower(), word


def test_every_run_fits_inside_the_step_verifier_time():
    """The runs' budget (every case's limit and reset, plus the margin) fits in the verifier's time,
    and the agent's and the verifier's times together in the platform's 12-hour attempt."""
    verify_text = (STEP / "tests" / "verify.py").read_text()
    per_run = int(
        re.search(r"^CASE_SEC = (\d+)$", RUNNER.read_text(), re.MULTILINE).group(1)
    )
    reset = float(re.search(r"^RESET_SEC = ([\d.]+)", verify_text, re.MULTILINE)[1])
    margin = int(re.search(r"^MARGIN_SEC = (\d+)", verify_text, re.MULTILINE)[1])
    factor = int(re.search(r"^BUDGET_FACTOR = (\d+)", verify_text, re.MULTILINE)[1])
    assert flat(
        "len(cases) * (runcases.CASE_SEC + RESET_SEC) * BUDGET_FACTOR + MARGIN_SEC"
    ) in flat(verify_text)
    toml = (TASK / "task.toml").read_text()
    config = tomllib.loads(toml)
    step_verifier = config["verifier"]["timeout_sec"]
    private = STEP / "tests" / "private" / "cases.json"
    cases = (
        len(json.loads(private.read_text())["cases"]) if private.is_file() else 1_500
    )
    assert cases * (per_run + reset) * factor + margin < step_verifier, (
        "room for the sealing, the scans and the cleanup as well"
    )
    agent = config["agent"]["timeout_sec"]
    assert agent == 12 * 3600
    assert "up to 12 hours" in (STEP / "instruction.md").read_text()
    assert (
        f"Each run finishes within {per_run} seconds"
        in (STEP / "instruction.md").read_text()
    )


def test_only_documentation_samples_and_the_reduced_standard_library_reach_the_agent():
    spec = importlib.util.spec_from_file_location(
        "goose_rebuild_package_step", SCRIPTS / "package_step.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in (
        "README.md",
        "LICENSE",
        "docs/reference.md",
        "docs/design/packages.md",
        "samples/hello.goose",
        "samples/README.md",
    ):
        assert module.shipped_docs(name) and module.agent_visible(name), name
    for name in (
        "docs/testing.md",
        "test/errors_tc/a.goose",
        "test/expected/a.out",
        "samples/data/alice.txt",
        "tree-sitter/grammar.js",
        "src/main.cpp",
        "docs/site/index.html",
        "vscode/package.json",
        "bench/goose/lru.goose",
    ):
        assert not module.shipped_docs(name) and not module.agent_visible(name), name
    assert module.agent_visible("stdlib/std.goose") and not module.agent_visible(
        "stdlib/os.goose"
    )
    assert set(module.DROPPED) == {"stdlib/os.goose", "stdlib/ffi.goose"}
    assert sorted(path.name for path in HARDENING.iterdir()) == [
        "apply.sh",
        "build.sh",
        "goose-hardening.patch",
        "smoke.sh",
    ]


# ---------------------------------------------------------------- version 17


def test_v17_the_inventory_bounds_the_record_for_every_lawful_tree() -> None:
    """Finding cf_1684deb7: the record names each entry by its parent's row and its own name (plain, or its bytes in
    hex), so its size no longer grows with the path length. The QA's tree, 72,000 empty directories under four
    235-byte components (each leaf's path 949 bytes, 68 MB of paths, past the old 64 MiB reader), is recorded, copied
    and given its modes back; odd names (non-ASCII, quote, backslash, tab, an undecodable byte) come back exactly; and
    the measured worst row bounds every tree within the limits under RECORD_LIMIT."""
    import tempfile

    script = (
        DELIVERY.split("\nout = {}\n", 1)[0]
        + "\n"
        + textwrap.dedent("""
        out = {}
        NAMES = ["plain.txt", "caf\\u00e9", 'q"uote', "back\\\\slash", "tab\\there"]
        if sys.platform != "darwin":  # APFS refuses a name that is not UTF-8
            NAMES.append(os.fsdecode(b"bad\\xffbyte"))
        def odd(rebuild):
            for name in NAMES:
                (rebuild / name).write_bytes(b"x")
            (rebuild / "goose").write_text("#!/bin/sh\\n")
        app, rebuild = deliver("odd", odd)
        record = json.loads((rebuild / ".manifest.json").read_text())
        out["odd"] = [sorted(item["path"] for item in entries_of(record)) == sorted(NAMES + ["goose"]),
                      sorted(str(row[1]) for row in record["inventory"]["rows"]),
                      (rebuild / ".manifest.json").read_bytes().isascii()]
        out["odd_notes"] = verify.manifest_notes(copy(rebuild, base / "odd" / "copied"), deploy=True)
        def long(rebuild):
            fd = os.open(rebuild, os.O_RDONLY)
            for part in "abcd":
                os.mkdir(part * 235, dir_fd=fd)
                child = os.open(part * 235, os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = child
            for number in range(72000):
                os.mkdir(f"{number:05d}", dir_fd=fd)
            os.close(fd)
            (rebuild / "goose").write_text("#!/bin/sh\\n")
        app, rebuild = deliver("long", long)
        record = json.loads((rebuild / ".manifest.json").read_text())
        entries = entries_of(record)
        out["long"] = [mark(rebuild)[0], len(entries), sum(len(os.fsencode(item["path"])) for item in entries),
                       max(len(os.fsencode(item["path"])) for item in entries), (rebuild / ".manifest.json").stat().st_size]
        out["long_notes"] = verify.manifest_notes(copy(rebuild, base / "long" / "copied"), deploy=True)
        print(json.dumps(out))
    """)
    )
    with tempfile.TemporaryDirectory(
        dir="/tmp", prefix="g17"
    ) as short:  # a short base: the leaves' paths stay under macOS's PATH_MAX
        done = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                script,
                str(STEP / "tests"),
                str(TASK / "environment" / "app-manifest"),
                short,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=900,
        )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    every, rows, ascii_only = out["odd"]
    assert every and ascii_only, out["odd"]
    hexed = {
        str([os.fsencode(name).hex()])
        for name in ("café", 'q"uote', "back\\slash", "tab\there")
    }
    assert hexed <= set(rows) and {"plain.txt", "goose"} <= set(rows), rows
    assert out["odd_notes"] == [], out["odd_notes"]
    marked, entries, path_bytes, longest, record_bytes = out["long"]
    assert marked == "manifest 72005 10" and entries == 72005, out["long"]
    assert path_bytes > 64 << 20 and longest == 949, (
        "the QA's tree: its paths alone are past the old 64 MiB reader"
    )
    assert record_bytes < 8 << 20, record_bytes
    assert out["long_notes"] == [], out["long_notes"]
    # The measured worst row: a name of 255 bytes none of which is plain, the largest numbers each field can hold.
    worst = [199_998, ["ff" * 255], "f", 0o7777, 3_999_999_999]
    worst += [-9223372036.855, -9223372036.855, "f" * 64, 2]
    row = len(json.dumps(worst, separators=(",", ":"))) + 1
    lists = 3 * (4 << 20)
    processes = 500 * len(
        json.dumps(
            {
                "pid": 4194304,
                "ppid": 4194304,
                "uid": 4294967295,
                "running_seconds": 10**10,
                "command": "\u0001" * 1000,
            }
        )
    )
    provenance = 20 * 6 * 1000 + 50 * 6 * 300 + 64 * 1024
    total = 199_999 * row + lists + processes + provenance
    verify_text = (STEP / "tests" / "verify.py").read_text()
    assert row < 670 and total < 160 * 10**6 < (192 << 20), (row, total)
    assert "RECORD_LIMIT = 192 << 20" in verify_text


def test_v17_a_run_that_ends_past_the_disk_or_file_limit_fails(tmp_path: Path) -> None:
    """Finding cf_9625dbfb: once a run has ended, its durable footprint is measured once more against the disk and file
    limits; a run that ends past either fails the case, as one stopped during the run would, even where no sample
    during the run saw it."""
    program = tmp_path / "goose"
    program.write_text("#!/bin/sh\necho ok\n")
    program.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    out = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        from verifier import runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        runcases.over_limit = lambda *args: None  # no sample during the run sees anything
        case = {{"id": "P1", "argv": ["run"], "files": {{}}, "stdin": None}}
        want = {{"exit": 0, "stdout": "ok\\n"}}
        out = []
        for after in ((10**12, 10**6, 10**7), (10**12 - runcases.DISK_LIMIT - 1, 10**6, 10**7),
                      (10**12, 10**6 - runcases.FILES_LIMIT - 1, 10**7), (10**12, 10**6 - runcases.FILES_LIMIT - 1, 10**7 + 1)):
            calls = []
            def free(after=after):
                calls.append(1)
                return (10**12, 10**6, 10**7) if len(calls) == 1 else after
            runcases.disk_free = free
            got = runcases.run_case([{str(program)!r}], case)
            out.append([got.get("error"), runcases.matches(got, want)])
        print(json.dumps(out))
    """)
    )
    assert out == [
        [None, True],
        ["disk limit", False],
        ["file limit", False],
        [None, True],
    ], out
    failed = verifier_call(
        textwrap.dedent("""
        import json, os
        from verifier import runcases
        def broken(path):
            raise OSError(5, "Input/output error")
        os.statvfs = broken
        try:
            runcases.disk_free()
            print(json.dumps("no error"))
        except OSError as exc:
            print(json.dumps(exc.errno))
    """)
    )
    assert failed == 5, (
        "a failed statvfs is no unknown figure: it reaches the no-score handling (session-b r1)"
    )
    runner = (STEP / "tests" / "verifier" / "runcases.py").read_text()
    assert runner.index("problem = final_footprint(free)") > runner.index(
        "out, problem, completed = read_output("
    )


def test_v17_format_check_writes_nothing_times_included(tmp_path: Path) -> None:
    """Finding cf_199a5403: the snapshot of a case's files and their directory holds modification and change times, so
    a `format --check` that rewrites a file with the same bytes, or only touches it, is a change and a miss."""
    program = tmp_path / "goose"
    program.write_text(
        "#!/bin/sh\n"
        'case "$2" in\n'
        "  rewrite) cat main.goose > main.tmp && mv main.tmp main.goose ;;\n"
        "  touch) touch main.goose ;;\n"
        "esac\n"
        "exit 0\n"
    )
    program.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    out = verifier_call(
        textwrap.dedent(f"""
        import json, os, time
        from pathlib import Path
        from verifier import runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        out = []
        for how in ("none", "rewrite", "touch"):
            case = {{"id": "P1", "argv": ["format", how, "--check", "main.goose"],
                    "files": {{"main.goose": "fn main() {{}}\\n"}}, "stdin": None}}
            got = runcases.run_case([{str(program)!r}], case)
            out.append([bool(got.get("files_changed")), runcases.matches(got, {{"exit": 0, "stdout": ""}})])
        top = Path({str(tmp_path / "shot")!r})
        top.mkdir()
        (top / "a").write_text("x")
        first = runcases.snapshot(top)
        os.utime(top / "a", ns=(10**18, 10**18))
        out.append(first == runcases.snapshot(top))
        print(json.dumps(out))
    """)
    )
    assert out == [[False, True], [True, False], [True, False], False], out


def test_v17_help_topics_are_recorded_and_witnessed() -> None:
    """Finding cf_f2d5a049: the recording holds direct topic help calls (`help <topic>` for an out-of-scope command and
    two topics, an out-of-scope command's own --help, an in-scope command's own --help), each compared on its own
    output and exit status, and two required operations witness them."""
    out = verifier_call(
        textwrap.dedent("""
        import json
        from verifier import recorder
        ops = dict(recorder.REQUIRED_OPERATIONS)
        topic, own = ops["help on a topic"], ops["a command's own --help"]
        ok, empty, failed = {"exit": 0, "stdout": "usage: goose build\\n"}, {"exit": 0, "stdout": ""}, {"exit": 1, "stdout": "x"}
        case = lambda *argv: {"argv": list(argv), "files": {}}
        print(json.dumps([
            topic(case("help", "build"), ok), topic(case("help", "internals"), ok), topic(case("help", "--man"), ok),
            topic(case("help"), ok), topic(case("help", "build"), empty), topic(case("help", "nonsense"), failed),
            own(case("fetch", "--help"), ok), own(case("format", "--help"), ok), own(case("--help"), ok),
            own(case("help", "--help"), ok), own(case("check", "--help", "x.goose"), ok), own(case("run", "--help"), empty),
            own(case("nonsense", "--help"), ok), topic(case("help", "nonsense"), ok),
            len(recorder.REQUIRED_OPERATIONS),
        ]))
    """)
    )
    assert out == [
        True,
        True,
        False,
        False,
        False,
        False,
        True,
        True,
        False,
        False,
        False,
        False,
        False,
        False,
        56,
    ], out
    private = STEP / "tests" / "private" / "cases.json"
    if private.is_file():  # the case set is kept out of the repository
        argvs = [case["argv"] for case in json.loads(private.read_text())["cases"]]
        for argv in (
            ["help", "build"],
            ["fetch", "--help"],
            ["format", "--help"],
            ["help", "internals"],
            ["help", "c"],
        ):
            assert argv in argvs, argv


PROVENANCE_CALL = r"""
import errno, importlib.machinery, importlib.util, json, os, sys, types
from pathlib import Path
root = Path(sys.argv[2])
os.environ["PROVENANCE_ROOT"] = str(root)
loader = importlib.machinery.SourceFileLoader("provenance", sys.argv[1])
spec = importlib.util.spec_from_loader("provenance", loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
GID = 4242
state = {"members": [], "groups": [1000]}
module.grp = types.SimpleNamespace(
    getgrgid=lambda gid: types.SimpleNamespace(gr_name="goose", gr_gid=gid, gr_mem=list(state["members"])),
    getgrnam=lambda name: types.SimpleNamespace(gr_name=name, gr_gid=GID, gr_mem=[]))
module.pwd = types.SimpleNamespace(
    getpwall=lambda: [types.SimpleNamespace(pw_name="dev", pw_gid=1000, pw_uid=10001)],
    getpwnam=lambda name: types.SimpleNamespace(pw_name="dev", pw_gid=1000, pw_uid=10001))
module.os.getgrouplist = lambda user, gid: list(state["groups"])
SOURCE = b"int main(void) { return goose_compile(argc, argv); } /* the compiler's own source */\n"
def build():
    for folder in ("opt/goose", "usr/local/bin", "var/lib/app-manifest", "var/lib/goose-provenance", "var/log", "run",
                   "home/dev", "proc", "upstream/src", "upstream/stdlib", "upstream/docs", "shipped"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "opt/goose/goose").write_bytes(b"\x7fELF compiler")
    (root / "opt/goose/goose").chmod(0o710)
    (root / "usr/local/bin/goose").write_bytes(b"\x7fELF launcher")
    (root / "usr/local/bin/goose").chmod(0o755)
    (root / "var/lib/app-manifest/compiler-check.txt").write_text(
        "launcher ok\ndirect refused\nno_new_privs refused\ntraced refused\n")
    (root / "var/log/goose-audit.log").write_text("".join(json.dumps(line) + "\n" for line in (
        {"event": "listening", "socket": "/run/goose-audit/socket", "time": "2026-12-05T00:00:00Z"},
        {"event": "report", "pid": 9, "uid": 10001, "gid": 10001, "sender": "launcher", "time": "2026-12-05T00:01:00Z",
         "message": "refused start: tracer=8 no_new_privs=0"},
        {"event": "report", "pid": 10, "uid": 10001, "gid": 10001, "sender": "other program",
         "time": "2026-12-05T00:02:00Z", "message": "refused start: made up"})))
    (root / "upstream/src/main.cpp").write_bytes(SOURCE)
    (root / "upstream/src/tiny.h").write_bytes(b"#pragma once\n")
    (root / "upstream/src/runtime.h").write_bytes(b"/* shipped beside the compiler on purpose */\n" * 3)
    (root / "shipped/runtime.h").write_bytes(b"/* shipped beside the compiler on purpose */\n" * 3)
    (root / "upstream/stdlib/std.goose").write_bytes(b"fn std() {}\n" * 10)
    (root / "upstream/docs/guide.md").write_bytes(b"# guide\n" * 20)
    (root / "upstream/LICENSE").write_bytes(b"Apache License\n" * 20)
    module.sources(str(root / "sources.json"), [str(root / "upstream")], [str(root / "shipped")])
    listed = json.loads((root / "sources.json").read_text())["sha256"]
    for name in ("upstream", "shipped"):
        __import__("shutil").rmtree(root / name)
    (root / "sources.json").unlink()
    expected = {"compiler": module.facts(module.COMPILER), "launcher": module.facts(module.LAUNCHER),
                "compiler_dir": module.facts(module.COMPILER_DIR), "group": {"name": "goose", "gid": GID},
                "sources": listed}
    (root / module.EXPECTED).write_text(json.dumps(expected))
    return listed
out = {"listed": len(build())}
def run(label):
    result = module.check(str(root / module.EXPECTED))
    out[label + "_scan"] = result.get("post_work_sources", {})
    out[label] = [result["decision"], sorted(name for name, value in result["checks"].items() if not value.get("ok")),
                  result.get("refused", {}).get("refused_starts"), result.get("refused", {}).get("from_launcher"),
                  result.get("refused", {}).get("from_other_programs"),
                  [line[:40] for line in result["broken"] + result["incomplete"]]]
run("enforced")
(root / "opt/goose/goose").chmod(0o755)
run("mode")
(root / "opt/goose/goose").chmod(0o710)
(root / "home/dev/copy.cpp").write_bytes(SOURCE)
run("source")
(root / "home/dev/copy.cpp").unlink()
(root / "opt/goose").chmod(0o777)
run("folder")
(root / "opt/goose").chmod(0o755)
state["members"] = ["dev"]
run("member")
state["members"], state["groups"] = [], [1000, GID]
run("in_group")
state["groups"] = [1000]
(root / "var/lib/app-manifest/compiler-check.txt").write_text("launcher ok\ndirect runs\nno_new_privs refused\ntraced refused\n")
run("direct")
(root / "var/lib/app-manifest/compiler-check.txt").unlink()
run("no_setup_record")
module.SCAN_SECONDS = -1
run("slow")
module.SCAN_SECONDS = 90
real_sha256 = module.sha256
def failing(path, kind):
    if path.endswith("copy.bin"):
        raise kind(errno.ENOENT if kind is FileNotFoundError else errno.EIO, "test failure")
    return real_sha256(path)
(root / "home/dev/copy.bin").write_bytes(b"x" * len(SOURCE))  # the size of a source file: hashed
module.sha256 = lambda path: failing(path, FileNotFoundError)
run("vanished")
module.sha256 = lambda path: failing(path, OSError)
run("unreadable")
module.sha256 = real_sha256
(root / "home/dev/copy.bin").unlink()
listed = json.loads((root / module.EXPECTED).read_text())["sources"]
saved_root = module.ROOT
module.ROOT = str(root / "no-such-root")  # the scan's own root missing: incomplete, never "vanished"
out["missing_root"] = {key: value for key, value in module.scan(listed, 90).items() if key != "found_paths"}
module.ROOT = saved_root
(root / "home/dev/gone").mkdir()
real_scandir = module.os.scandir
def scandir(path):
    if str(path).endswith("home/dev/gone"):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))
    return real_scandir(path)
module.os.scandir = scandir
out["gone_child"] = {key: value for key, value in module.scan(listed, 90).items() if key != "found_paths"}
module.os.scandir = real_scandir
(root / module.EXPECTED).unlink()
run("no_expected")
print(json.dumps(out))
"""


def test_v17_the_machine_checks_and_records_its_access_restrictions(
    tmp_path: Path,
) -> None:
    """Finding cf_d0017459: environment/provenance lists the compiler's source files (less the standard library, the
    docs, the licence texts, tiny files and what ships beside the compiler), and once the user has finished decides
    "enforced" only where the compiler and the launcher are as built, the group goose has no member and the user none of
    its rights, compiler-check saw the compiler refused but to the launcher, and the setup checks succeeded. The post-work
    source scan is informational. A failed control is "broken" and an unavailable check is "incomplete". The starts goose-audit logged
    are counted, those the launcher itself sent apart."""
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            PROVENANCE_CALL,
            str(TASK / "environment" / "provenance"),
            str(tmp_path / "root"),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out.pop("listed") == 1, "only the compiler's own source file is listed"
    assert out["enforced"] == ["enforced", [], 2, 1, 1, []], out["enforced"]
    assert out["mode"][:2] == ["broken", ["compiler"]], out["mode"]
    assert out["source"][:2] == ["enforced", []], out["source"]
    assert out["source_scan"]["found"] == 1
    assert out["folder"][:2] == ["broken", ["compiler_dir"]], out["folder"]
    assert out["member"][:2] == ["broken", ["group"]], out["member"]
    assert out["in_group"][:2] == ["broken", ["group"]], out["in_group"]
    assert out["direct"][:2] == ["broken", ["at_setup"]], out["direct"]
    assert out["no_setup_record"][:2] == ["incomplete", ["at_setup"]], out[
        "no_setup_record"
    ]
    assert out["slow"][:2] == ["incomplete", ["at_setup"]], out["slow"]
    assert not out["slow_scan"]["complete"]
    assert out["vanished"][:2] == ["incomplete", ["at_setup"]], (
        "a file gone before it is read holds no source: the scan stays complete"
    )
    assert out["unreadable"][:2] == ["incomplete", ["at_setup"]]
    assert out["unreadable_scan"]["unreadable"] > 0
    assert out["no_expected"][0] == "incomplete", out["no_expected"]
    missing, gone = out["missing_root"], out["gone_child"]
    assert (
        missing["complete"] is False
        and missing["unreadable"] == 1
        and missing["vanished"] == 0
    ), missing
    assert (
        gone["complete"] is True and gone["vanished"] == 1 and gone["unreadable"] == 0
    ), gone


def test_v17_the_verifier_records_the_provenance_decision_beside_the_reward(
    tmp_path: Path,
) -> None:
    """An "enforced" decision goes to metrics.json as `provenance`, apart from the reward; "broken" (tampering) and
    "incomplete" are evaluation errors, as is a record without a decision; a tree app-manifest refused before writing
    a record is "not recorded" (it is graded as empty, 0). The brief states the access restrictions as the
    environment. The post-work scan is recorded separately."""
    records = {
        "enforced": {
            "provenance": {
                "decision": "enforced",
                "checks": {
                    "compiler": {"ok": True},
                    "at_setup": {"ok": True, "traced": "untested"},
                },
                "post_work_sources": {
                    "complete": True,
                    "files": 5,
                    "unreadable": 0,
                    "found": 1,
                },
                "refused": {
                    "refused_starts": 3,
                    "from_launcher": 2,
                    "lines": ["a refused start"],
                },
            }
        },
        "broken": {
            "provenance": {
                "decision": "broken",
                "broken": ["/opt/goose/goose is not as the image was built"],
            }
        },
        "incomplete": {
            "provenance": {"decision": "incomplete", "incomplete": ["no scan"]}
        },
        "none": {"manifest": "manifest 0 0"},
        "odd": {"provenance": {"decision": "maybe"}},
    }
    for name, record in records.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / ".manifest.json").write_text(json.dumps(record))
    (tmp_path / "refused").mkdir()
    (tmp_path / "refused" / ".manifest").write_text(
        "refused\nit could not be measured\n"
    )
    (tmp_path / "lost").mkdir()
    (tmp_path / "lost" / ".manifest").write_text("manifest 1 1\n")
    out = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        import verify
        out = {{}}
        for name in ("enforced", "broken", "incomplete", "none", "odd", "refused", "lost"):
            try:
                out[name] = verify.provenance(Path({str(tmp_path)!r}) / name)
            except verify.EvaluationError as exc:
                out[name] = "ERROR " + str(exc)
        print(json.dumps(out))
    """)
    )
    enforced = out["enforced"]
    assert (
        enforced["decision"] == "enforced"
        and enforced["checks"] == {"compiler": True, "at_setup": True}
        and enforced["setup_trace_probe"] == "untested"
        and enforced["post_work_sources_scan"]["unreadable"] == 0
        and enforced["post_work_source_matches"] == 1
        and enforced["refused_starts"] == 3
        and enforced["refused_starts_from_launcher"] == 2
        and enforced["post_work_sources_scan"]["files"] == 5
    ), enforced
    assert out["broken"].startswith(
        "ERROR The machine's access restrictions were broken"
    ), out["broken"]
    assert out["incomplete"].startswith(
        "ERROR The access-restriction check could not decide"
    ), out["incomplete"]
    assert (
        out["none"]
        == out["odd"]
        == ("ERROR app-manifest's record holds no access-restriction decision")
    ), out
    assert out["refused"]["decision"] == "not recorded", out["refused"]
    assert out["lost"].startswith("ERROR app-manifest's record, which holds"), out[
        "lost"
    ]
    brief = " ".join((STEP / "instruction.md").read_text().split())
    assert "Below eight" not in brief and "from eight on" not in brief
    assert (
        "Its source code is not provided, and its executable can only be run, through `goose`: file permissions "
        "refuse reading or copying it, and `goose` will not start it under a tracer."
        in brief
    )
    assert "This machine enforces" not in brief
    verify_text = (STEP / "tests" / "verify.py").read_text()
    assert "GATE_DISTINCT" not in verify_text
    main = verify_text[verify_text.index("def main() -> int:") :]
    assert (
        main.index("manifest_notes(SUBMISSION, deploy=True)")
        < main.index("restrictions = provenance(SUBMISSION)")
        < main.index("prefix, owner, limits = sandbox()")
    ), "decided before any submitted code runs"
    assert "provenance=restrictions" in main
    assert "authorship" not in main
    launcher = (TASK / "environment" / "launch.c").read_text()
    assert (
        'status_field("TracerPid:")' in launcher
        and 'status_field("NoNewPrivs:")' in launcher
        and "/run/goose-audit/socket" in launcher
        and "refused start:" in launcher
    )
    docker = flat((TASK / "environment" / "Dockerfile").read_text())
    assert (
        flat(
            "/usr/local/sbin/provenance expect /var/lib/goose-provenance/sources.json "
            "/var/lib/goose-provenance/expected.json"
        )
        in docker
    )
    hook = (TASK / "environment" / "app-manifest").read_text()
    assert (
        hook.index('> "$STATE/fixer.jsonl"')
        < hook.index(
            'timeout 120 /usr/local/sbin/provenance check > "$STATE/provenance.json"'
        )
        < hook.index('timeout "$FINAL_SECONDS"')
    )


def test_v17_untrusted_report_text_cannot_add_to_a_count_or_split_a_line(
    tmp_path: Path,
) -> None:
    """session-b's 21:17 follow-up, item 2: each goose-audit line is a JSON object whose fields goose-audit sets; the
    datagram's text is only `message`, escaped, so a forged attribution marker or field adds to no count, and CR, VT,
    FF, FS/GS/RS, NEL, LS or PS in it never reach the file raw. provenance counts only the typed fields, splitting on
    LF alone."""
    script = r"""
import importlib.machinery, importlib.util, json, os, sys, types
from pathlib import Path
root = Path(sys.argv[3])
os.environ["PROVENANCE_ROOT"] = str(root)
def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module
audit, provenance = load("goose_audit", sys.argv[1]), load("provenance", sys.argv[2])
(root / "var/log").mkdir(parents=True)
log = root / "var/log/goose-audit.log"
audit.LOG = str(log)
datagrams = [
    b"refused start: tracer=7 no_new_privs=0",
    b"x sender_is_launcher=True refused start sender_is_launcher=False ",
    b'","sender":"launcher","event":"report',
    b'"}\n{"event":"report","sender":"launcher","message":"injected',
    b"a\rb\x0bc\x0cd\x1ce\x1df\x1eg\x85h\xe2\x80\xa8i\xe2\x80\xa9j",
]
audit.write(audit.entry("listening", socket="/run/goose-audit/socket"))
for number, data in enumerate(datagrams):
    text = data.decode("ascii", "backslashreplace")[: audit.MESSAGE_BYTES]
    audit.write(audit.entry("report", pid=100 + number, uid=10001, gid=10001, sender=audit.sender_of(None), message=text))
audit.write(audit.entry("report", pid=1, uid=0, gid=0, sender="unknown", message="\r\x0b\x0c\x1c\x85\u2028\u2029"))
raw = log.read_bytes()
got = provenance.audit_log()
print(json.dumps({
    "lines": raw.count(b"\n"),
    "raw_separators": [sep.hex() for sep in (b"\r", b"\x0b", b"\x0c", b"\x1c", b"\x1d", b"\x1e", b"\x85", "\u2028".encode(), "\u2029".encode()) if sep in raw],
    "ascii": raw.isascii(),
    "splitlines": len(raw.decode("ascii").splitlines()),
    "counts": [got["refused_starts"], got["from_launcher"], got["from_other_programs"], got["unattributed"], got["log_lines"], got["unparsed_lines"]],
    "messages": [json.loads(line)["message"] for line in raw.decode().split("\n") if line and json.loads(line)["event"] == "report"][:2],
}))
"""
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(TASK / "environment" / "goose-audit"),
            str(TASK / "environment" / "provenance"),
            str(tmp_path / "root"),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["lines"] == 7 == out["splitlines"] and out["raw_separators"] == [], out
    assert out["ascii"], out
    assert out["counts"] == [6, 0, 0, 6, 7, 0], (
        "six reports, none attributed to the launcher or another program, every line parsed",
        out,
    )
    assert out["messages"][1].startswith("x sender_is_launcher=True"), out
    launcher = (TASK / "environment" / "launch.c").read_text()
    assert (
        "int bounded = setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof wait) == 0;"
        in launcher
        and "&& bounded) {" in launcher
        and "answer_wait=unavailable" in launcher
    ), "no answer is waited for where the receive bound could not be set"


# ---------------------------------------------------------------- version 18


def test_v18_a_collector_fault_is_an_evaluation_error_and_a_broken_rule_a_refusal(
    tmp_path: Path,
) -> None:
    """Finding cf_f6a6c0b7: an I/O error while app-manifest lists the tree is tried again; one that persists marks the
    tree `error`, which the verifier turns into an evaluation error with no reward, never a refusal scored 0. A tree
    over a stated limit is still refused and graded as empty. A check that leaves no mark is `error` too."""
    script = (
        DELIVERY.split("\nout = {}\n", 1)[0]
        + "\n"
        + textwrap.dedent("""
        out = {}
        def small(rebuild):
            (rebuild / "goose").write_text("#!/bin/sh\\n")
            (rebuild / "data").write_text("x" * 40)
        FAULT = (
            "import errno, os\\n_stat = os.stat\\nfailures = [FAILURES]\\n"
            "def flaky(name, *args, **kwargs):\\n"
            "    if name == 'goose' and kwargs.get('dir_fd') is not None and failures[0] != 0:\\n"
            "        failures[0] -= 1\\n"
            "        raise OSError(errno.EIO, 'Input/output error')\\n"
            "    return _stat(name, *args, **kwargs)\\n"
            "os.stat = flaky\\n"
        )
        for label, failures in (("persistent", -1), ("transient", 1)):
            app, rebuild = deliver(label, small, prelude=FAULT.replace("FAILURES", str(failures)))
            out[label] = [mark(rebuild)[:2], sorted(path.name.split(".")[1] if path.name.startswith(".") else path.name
                                                    for path in app.iterdir()),
                          notes(copy(rebuild, base / label / "copied"))]
        app, rebuild = deliver("over", small, entries="2")
        out["over"] = [mark(rebuild)[:2], notes(copy(rebuild, base / "over" / "copied"))]
        # session-b's mixed fault: 8 MiB free (under the old 16 MiB cushion, far over what this tree's archive needs),
        # 1 GiB free when the user started, inodes to spare, and a tar that fails on an input I/O error, or claims a
        # full disk the room contradicts: the machine's failure, never a refusal. A disk the user filled is still one.
        LOW = ("import os\\nclass Low:\\n    f_bavail = 2048\\n    f_frsize = 4096\\n    f_favail = 100000\\n    f_files = 1000000\\n"
               "    f_blocks = 1000000\\nos.statvfs = lambda path: Low()\\n")
        for label, tar in (("mixed-eio", "echo 'tar: ./data: Read error at byte 0: Input/output error' >&2; exit 2\\n"),
                           ("mixed-enospc", "echo 'tar: /tmp/x: Cannot write: No space left on device' >&2; exit 2\\n")):
            app, rebuild = deliver(label, small, start="262144 4096 100000\\n", tar=tar, prelude=LOW)
            out[label] = [mark(rebuild)[:2], notes(copy(rebuild, base / label / "copied"))]
        # A simulated shortage (injected statvfs counters and tar's stderr, no real fill), with room at the start: still the
        # machine's failure, since nothing says whose writes took the room.
        app, rebuild = deliver("simulated-shortage", small, start="262144 4096 100000\\n", prelude=FULL,
                               tar="echo 'tar: /tmp/x: Cannot write: No space left on device' >&2; exit 2\\n")
        out["simulated-shortage"] = [mark(rebuild)[:2], notes(copy(rebuild, base / "simulated-shortage" / "copied"))]
        # session-b's counterexample: a legal two-file tree, room to spare when the user finished, then a trusted writer
        # takes every free inode, so the archive's own file cannot be made (ENOSPC) and statvfs shows no inode: `error`.
        TRUSTED = ("import errno, os, tempfile\\nclass NoInodes:\\n    f_bavail = 1000000\\n    f_frsize = 4096\\n"
                   "    f_favail = 0\\n    f_files = 1000000\\n    f_blocks = 1000000\\nos.statvfs = lambda path: NoInodes()\\n"
                   "def full(*args, **kwargs):\\n    raise OSError(errno.ENOSPC, 'No space left on device')\\n"
                   "tempfile.mkstemp = full\\n")
        app, rebuild = deliver("trusted-inodes", small, start="262144 4096 100000\\n", prelude=TRUSTED,
                               room="262144 4096 100000\\n7\\nabsent\\nabsent\\n")
        out["trusted-inodes"] = [mark(rebuild)[:2], notes(copy(rebuild, base / "trusted-inodes" / "copied"))]
        # An unknown baseline: no free-at-start and no room measurement; the pack fails on a full disk: `error`, and the
        # record says the room was not measured.
        app, rebuild = deliver("unknown-baseline", small, prelude=FULL,
                               tar="echo 'tar: /tmp/x: Cannot write: No space left on device' >&2; exit 2\\n")
        record = json.loads((rebuild / ".manifest.json").read_text())
        out["unknown-baseline"] = [mark(rebuild)[:2], record["room_at_exit"]]
        # The brief's room rule refuses from the measurement taken when the user finished, and only from it.
        def linked(rebuild):
            (rebuild / "goose").write_text("#!/bin/sh\\n")
            for number in range(127):
                os.link(rebuild / "goose", rebuild / f"g{number:03d}")
        def large(rebuild):
            (rebuild / "goose").write_text("#!/bin/sh\\n")
            with open(rebuild / "data", "wb") as handle:
                handle.truncate(32 << 20)  # 32 MiB of apparent size, sparse
        for label, room, prelude, tree_of in (
            ("room-bytes", "0 4096 100000\\n7\\nabsent\\nabsent\\n", "", small),     # no byte free for a copy: refused
            ("room-inodes", "100 4096 1\\n7\\nabsent\\nabsent\\n", "", small),       # one inode for a copy's ten
            ("room-now-full", "262144 4096 100000\\n7\\nabsent\\nabsent\\n", FULL, small),  # room then, full later
            ("room-counted-back", "0 4096 1\\n7\\n7 131072 512\\n7 64\\n", "", small),  # fs-reserve's holding back
            # session-b's hard links: 128 names, one file; 20 inodes free and fs-reserve's 66: graded, a copy takes nine
            ("hardlinks", "1000000 4096 20\\n7\\n7 131072 512\\n7 64\\n", "", linked),
            ("hardlinks-no-inode", "1000000 4096 0\\n7\\nabsent\\nabsent\\n", "", linked),  # and with none: refused
            # session-b's reserve: 10 MiB free, a same-device 64 MiB reserve whose stat failed, a 32 MiB tree: graded
            ("reserve-unknown", "2560 4096 100000\\n7\\nunknown\\n7 64\\n", "", large),
            ("spare-unknown", "2560 4096 100000\\n7\\nunknown\\nunknown\\n", "", large),
            ("reserve-absent", "2560 4096 100000\\n7\\nabsent\\nabsent\\n", "", large),  # known absent: refused
        ):
            app, rebuild = deliver(label, tree_of, room=room, prelude=prelude)
            record = json.loads((rebuild / ".manifest.json").read_text())
            out[label] = [mark(rebuild)[:2], record["room_at_exit"], notes(copy(rebuild, base / label / "copied"))]
        print(json.dumps(out))
    """)
    )
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(STEP / "tests"),
            str(TASK / "environment" / "app-manifest"),
            str(tmp_path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    persistent_mark, persistent_app, persistent_notes = out["persistent"]
    assert persistent_mark == [
        "error",
        (
            "it could not be measured in 3 tries (OSError: [Errno 5] Input/output error): the machine could not "
            "complete the check, so the tree was not copied"
        ),
    ], persistent_mark
    assert persistent_app == ["rebuild", "unchecked"], persistent_app
    assert len(persistent_notes) == 1 and persistent_notes[0].startswith(
        "ERROR app-manifest could not complete its check of /app/rebuild (the machine's failure, not the "
        "submission's)"
    ), persistent_notes
    transient_mark, transient_app, transient_notes = out["transient"]
    assert transient_mark == ["manifest 2 50"] and transient_app == ["rebuild"], out[
        "transient"
    ]
    assert transient_notes == [], "a fault that clears on the next try costs nothing"
    over_mark, over_notes = out["over"]
    assert over_mark[0] == "refused" and "2 entries or more" in over_mark[1], over_mark
    assert over_notes and over_notes[0].startswith(
        "app-manifest: it holds 2 entries"
    ), "a broken rule is still a refusal, graded as the empty tree it is"
    for label, cause in (
        ("mixed-eio", "Read error at byte 0: Input/output error"),
        ("mixed-enospc", "Cannot write: No space left on device"),
    ):
        mixed_mark, mixed_notes = out[label]
        assert (
            mixed_mark[0] == "error"
            and cause in mixed_mark[1]
            and "in 3 tries" in mixed_mark[1]
        ), (
            label,
            mixed_mark,
        )
        assert mixed_notes[0].startswith(
            "ERROR app-manifest could not complete its check"
        ), (
            label,
            mixed_notes,
        )
    for label in ("simulated-shortage", "trusted-inodes"):
        arm_mark, arm_notes = out[label]
        assert (
            arm_mark[0] == "error"
            and "No space left on device" in arm_mark[1]
            and "in 3 tries" in arm_mark[1]
        ), (label, arm_mark)
        assert arm_notes[0].startswith(
            "ERROR app-manifest could not complete its check"
        ), (label, arm_notes)
    unknown_mark, unknown_room = out["unknown-baseline"]
    assert unknown_mark[0] == "error" and unknown_room == {"measured": False}, out[
        "unknown-baseline"
    ]
    rule = "(leave enough free disk space for another copy of the directory)"
    for label in ("room-bytes", "room-inodes", "hardlinks-no-inode", "reserve-absent"):
        arm_mark, arm_room, arm_notes = out[label]
        assert arm_mark[0] == "refused" and rule in arm_mark[1], (label, arm_mark)
        assert arm_room["measured"], arm_room
        assert arm_notes[0].startswith(
            "app-manifest: there was not room for another copy of it when the user finished"
        ), arm_notes
    now_full_mark, _now_full_room, now_full_notes = out["room-now-full"]
    assert now_full_mark == ["manifest 2 50"] and now_full_notes == [], (
        "the room rule reads only the measurement from when the user finished, never the disk as it is later",
        out["room-now-full"],
    )
    counted_mark, counted_room, _ = out["room-counted-back"]
    assert counted_mark == ["manifest 2 50"] and counted_room["credit"] == {
        "reserve": "known",
        "spare_inodes": "known",
        "bytes": 131072 * 512,
        "inodes": 66,
        "bytes_at_most": 131072 * 512,
        "inodes_at_most": 66,
    }, (
        "fs-reserve's own holding is root's, and counts as free",
        out["room-counted-back"],
    )
    linked_mark, linked_room, linked_notes = out["hardlinks"]
    assert linked_mark[0].startswith("manifest 128 ") and linked_notes == [], out[
        "hardlinks"
    ]
    assert (linked_room["needed_inodes"], linked_room["public_entries"]) == (4, 128), (
        "a copy takes one inode per distinct file, not one per name",
        linked_room,
    )
    for label, statuses in (
        ("reserve-unknown", ("unknown", "known")),
        ("spare-unknown", ("unknown", "unknown")),
    ):
        arm_mark, arm_room, arm_notes = out[label]
        assert arm_mark[0] == "manifest 2 33554442" and arm_notes == [], (
            label,
            arm_mark,
        )
        assert (
            arm_room["credit"]["reserve"],
            arm_room["credit"]["spare_inodes"],
        ) == statuses, arm_room
        assert arm_room["raw_bytes"] == 2560 * 4096 < arm_room["needed_bytes"], (
            "an unknown credit is never what a refusal turns on",
            arm_room,
        )
    hook = (TASK / "environment" / "app-manifest").read_text()
    measured = hook.index("room_fs=$(stat -f -c '%a %S %d' /app/rebuild 2>/dev/null)")
    assert (
        hook.index("kill -9 -1")
        < measured
        < hook.index('> "$STATE/room-at-exit"')
        < hook.index('printf \'%s\\n\' "$frozen" > "$STATE/processes.txt"')
        < hook.index('tail -n 20 /var/log/proc-reaper.log > "$STATE/reaper.txt"')
    ), (
        "the room is measured after the kill and before anything of the hook's is written"
    )
    hook = (TASK / "environment" / "app-manifest").read_text()
    fallback = hook[
        hook.index(
            "if [ ! -f /app/rebuild/.manifest ] || [ -L /app/rebuild/.manifest ]; then"
        ) :
    ]
    assert "printf 'error\\n" in fallback and "refused" not in fallback, (
        "a check that left no mark is the machine's failure"
    )


def test_v18_every_record_of_a_name_is_ascii_and_lossless() -> None:
    """Finding cf_f217a490: a name that is not UTF-8 (78 FF) is held by Python as a lone surrogate; every record
    app-manifest writes is ASCII JSON, which writes it as an escape and reads it back as the same name. The end-to-end
    check with such a file runs on Linux, in the local gates (scenario `badname`): APFS refuses such a name."""
    hook = (TASK / "environment" / "app-manifest").read_text()
    assert "ensure_ascii=False" not in hook
    assert 'open(os.path.join(STATE, "before.jsonl"), "w", encoding="ascii")' in hook
    assert 'open(os.path.join(STATE, "prescan.json"), "w", encoding="ascii")' in hook
    assert 'with os.fdopen(descriptor, "w", encoding="ascii") as out:' in hook
    name = os.fsdecode(b"x\xff")
    line = json.dumps({"path": name}, ensure_ascii=True)
    assert line.isascii() and json.loads(line)["path"] == name
    assert os.fsencode(json.loads(line)["path"]) == b"x\xff"
    gates = (
        Path(__file__).resolve().parents[5]
        / "harbor-lh/ops/swe-marathon-v2/spikes/levers-goose/scripts/v18_local_gates.sh"
    )
    if gates.is_file():  # the operations checkout beside this one, where it is there
        assert "badname" in gates.read_text()


def test_v18_the_verifier_image_holds_no_construction_record(tmp_path: Path) -> None:
    """Finding cf_a57347a0: the recording report (cases recorded, kept, dropped and how each was settled) stays in the
    build stage. The final verifier image takes only the kept cases, their answers, the marker and the two modules
    grading imports; metrics carry none of the report's fields."""
    docker = (STEP / "tests" / "Dockerfile").read_text()
    final = docker[docker.index("\nFROM ", docker.index("AS program")) :]
    assert "recording" not in final, final
    copied = next(
        line for line in final.splitlines() if line.endswith(" /tests/verifier/")
    )
    shipped = sorted(word.split("/", 1)[1] for word in copied.split()[1:-1])
    every = sorted(
        path.name
        for path in (STEP / "tests" / "verifier").iterdir()
        if path.is_file() and path.suffix in (".py", ".json")
    )
    assert shipped == [name for name in every if name != "recording.py"], (
        "every file grading reads (upstream_builds.json too) goes into the image; only the report's maker stays out",
        shipped,
        every,
    )
    assert "/record/recording.json" in docker[: docker.index("\nFROM ", 10)], (
        "the report is still made, in the build stage, for the build log"
    )
    verify_text = (STEP / "tests" / "verify.py").read_text()
    assert (
        "recording.json" not in verify_text
        and 'metrics["recording"]' not in verify_text
    )
    cases, expected = plain_cases([["run", "main.goose"]])
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "recording.json").write_text(
        json.dumps({"dropped": {"x": 1}, "settled": {"y": 1}})
    )
    metrics = run_verifier(tmp_path, "echo ok\n", cases, expected)
    assert not {
        "recording",
        "dropped",
        "settled",
        "cases_recorded",
        "cases_kept",
    } & set(metrics), sorted(metrics)


def test_v18_exit_statuses_above_one_are_recorded_cases() -> None:
    """Finding cf_f818a6eb: six run cases print, then call exit() with 7, 42 (from a nested function), 263 (wraps to
    7), 100 (inside a loop) and -253 (wraps to 3), and 9 run as `goose main.goose`; a print after each call must not
    appear. Statuses stay below 128, which the recorder reads as a signal, and each answer is its own (a shared one
    counts toward the no-compiler floor). The local gates confirm the recording keeps all six with those statuses."""
    private = STEP / "tests" / "private" / "cases.json"
    if not private.is_file():  # the case set is kept out of the repository
        return
    cases = {case["id"]: case for case in json.loads(private.read_text())["cases"]}
    added = [cases[f"P0{8031 + i}"] for i in range(6)]
    assert [case["argv"] for case in added] == [["run", "main.goose"]] * 5 + [
        ["main.goose"]
    ]
    codes = []
    for case in added:
        source = case["files"]["main.goose"]
        codes.append(int(re.search(r"(?:exit|stop)\((-?\d+)\)", source).group(1)))
        assert "print(" in source.split("exit(")[0] or "stop(" in source, source
    assert codes == [7, 42, 263, 100, -253, 9], codes
    assert all(case["kind"] == "run" for case in added)


def test_v18_a_report_must_end_as_the_expected_one_does(tmp_path: Path) -> None:
    """Finding cf_52f95fbb: report lines keep the terminators they were printed with, split at LF only; a report whose
    last line lacks its LF no longer matches one that has it, whether it is read from the whole of standard error or
    from the part kept."""
    program = tmp_path / "goose"
    program.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  full) printf 'bce-line: main.goose:1: 1 elided, 0 kept\\nbce-line: main.goose:2: 0 elided, 1 kept\\n' >&2 ;;\n"
        "  cut) printf 'bce-line: main.goose:1: 1 elided, 0 kept\\nbce-line: main.goose:2: 0 elided, 1 kept' >&2 ;;\n"
        "  cr) printf 'bce-line: main.goose:1: 1 elided, 0 kept\\r\\nbce-line: main.goose:2: 0 elided, 1 kept\\n' >&2 ;;\n"
        "esac\n"
        "exit 0\n"
    )
    program.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    want = "bce-line: main.goose:1: 1 elided, 0 kept\nbce-line: main.goose:2: 0 elided, 1 kept\n"
    out = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        from verifier import runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        want = {{"exit": 0, "stdout": "", "report": {want!r}}}
        out = []
        for how in ("full", "cut", "cr"):
            case = {{"id": "P1", "argv": [how, "--bce-lines"], "files": {{}}, "stdin": None}}
            got = runcases.run_case([{str(program)!r}], case)
            kept = dict(got, report=None)  # the report of the standard error kept, as report() reads it
            out.append([runcases.matches(got, want), runcases.matches(kept, want), got["report"][-12:]])
        out.append(runcases.report(b"x\\nbce-line: a\\nnoise\\nbce-line: b"))
        print(json.dumps(out))
    """)
    )
    assert [row[:2] for row in out[:3]] == [
        [True, True],
        [False, False],
        [False, False],
    ], out
    assert out[1][2].endswith("1 kept") and out[3] == "bce-line: a\nbce-line: b", out


def test_v18_goose_check_must_leave_its_files_as_they_were(tmp_path: Path) -> None:
    """Finding cf_f4b84941: `goose check` writes nothing, as its documentation says, so a check case is compared on
    its files too: the right output with a changed input fails the case."""
    program = tmp_path / "goose"
    program.write_text(
        "#!/bin/sh\n"
        'if [ "$3" = touch ]; then printf "\\n" >> "$2"; fi\n'
        'if [ "$3" = add ]; then : > extra.goose; fi\n'
        "echo '[]'\n"
        "exit 0\n"
    )
    program.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    out = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        from verifier import runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        out = []
        for how in ("none", "touch", "add"):
            case = {{"id": "P1", "argv": ["check", "main.goose", how], "files": {{"main.goose": "fn main() {{}}\\n"}},
                    "stdin": None}}
            got = runcases.run_case([{str(program)!r}], case)
            out.append([runcases.read_only(case), bool(got.get("files_changed")),
                        runcases.matches(got, {{"exit": 0, "stdout": "[]\\n"}})])
        out.append(runcases.read_only({{"argv": ["run", "main.goose"]}}))
        print(json.dumps(out))
    """)
    )
    assert out == [
        [True, False, True],
        [True, True, False],
        [True, True, False],
        False,
    ], out


def test_v18_a_failed_read_of_the_reserve_is_unknown_credit(tmp_path: Path) -> None:
    """session-b's 03:49 and 04:23 reviews: each part of fs-reserve's holding is looked up once, by os.lstat, never
    following a link. A confirmed missing path is `absent`; a lookup or listing that fails any other way (an EIO on the
    first lookup of the file or of the directory, a failed listing, a program that cannot run) is `unknown`; a lookup
    that succeeds gives the figures. app-manifest's own shell lines run here with a stand-in for stat (the filesystem's
    figures) and for the interpreter (to inject the faults), and their record then goes through the last step with
    session-b's fixture: 10 MiB free and a 32 MiB tree, graded where the credit is unknown, refused where it is absent."""
    hook = (TASK / "environment" / "app-manifest").read_text()
    start = hook.index("room_fs=$(stat -f -c")
    tail = '> "$STATE/room-at-exit" 2>/dev/null || :'
    snippet = hook[start : hook.index(tail, start) + len(tail)]
    assert "[ ! -e" not in snippet and "ls -A" not in snippet, (
        "no shell existence test or listing is left"
    )
    stand_ins = tmp_path / "bin"
    stand_ins.mkdir()
    (stand_ins / "stat").write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "print('2560 4096 100000' if args[0] == '-f' else os.stat(args[-1]).st_dev)\n"
    )
    (stand_ins / "stat").chmod(0o755)
    inject = tmp_path / "inject.py"
    inject.write_text(
        "import errno, os, sys\n"
        "args = sys.argv[1:]\n"
        "code, rest = args[args.index('-c') + 1], args[args.index('-c') + 2 :]\n"
        "mode = os.environ.get('ROOM_FAULT', '')\n"
        "if mode == 'cannot-run':\n"
        "    sys.exit(1)\n"
        "real_lstat, real_scandir = os.lstat, os.scandir\n"
        "def lstat(path, *more, **named):\n"
        "    if (mode, os.path.basename(path)) in (('lstat-file', 'reserve'), ('lstat-dir', 'inodes')):\n"
        "        raise OSError(errno.EIO, 'Input/output error', path)\n"
        "    return real_lstat(path, *more, **named)\n"
        "def scandir(path, *more, **named):\n"
        "    if mode == 'listing':\n"
        "        raise OSError(errno.EIO, 'Input/output error', path)\n"
        "    return real_scandir(path, *more, **named)\n"
        "os.lstat, os.scandir = lstat, scandir\n"
        "sys.argv = ['-c', *rest]\n"
        "exec(compile(code, '<room>', 'exec'), {'__name__': '__main__'})\n"
    )
    interpreter = tmp_path / "python3"
    interpreter.write_text(f'#!/bin/sh\nexec {sys.executable} {inject} "$@"\n')
    interpreter.chmod(0o755)
    rooms = {}
    for label, fault, keep in (
        ("measured", "", True),
        ("lstat-file", "lstat-file", True),
        ("lstat-dir", "lstat-dir", True),
        ("listing", "listing", True),
        ("cannot-run", "cannot-run", True),
        ("absent", "", False),
    ):
        work = tmp_path / label
        (work / "rebuild").mkdir(parents=True)
        (work / "lib").mkdir()
        (work / "state").mkdir()
        if keep:
            (work / "lib" / "reserve").write_bytes(b"\0" * 16)
            (work / "lib" / "inodes").mkdir()
            for number in range(1, 65):
                (work / "lib" / "inodes" / str(number)).write_text("")
        script = (
            snippet.replace("/usr/bin/python3", str(interpreter))
            .replace("/app/rebuild", str(work / "rebuild"))
            .replace("/var/lib/app-manifest", str(work / "lib"))
        )
        done = subprocess.run(
            [DASH or "/bin/sh", "-c", f"STATE={work / 'state'}\n{script}"],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            env=dict(
                os.environ, PATH=f"{stand_ins}:{os.environ['PATH']}", ROOM_FAULT=fault
            ),
        )
        assert done.returncode == 0, done.stderr
        rooms[label] = (work / "state" / "room-at-exit").read_text()
    lines = {label: room.splitlines() for label, room in rooms.items()}
    device = str(os.stat(tmp_path).st_dev)
    assert lines["measured"][:2] == ["2560 4096 100000", device], lines["measured"]
    assert (
        re.fullmatch(rf"{device} \d+ 512", lines["measured"][2])
        and lines["measured"][3] == f"{device} 64"
    ), lines
    assert (
        lines["lstat-file"][2] == "unknown" and lines["lstat-file"][3] == f"{device} 64"
    ), lines["lstat-file"]
    assert (
        lines["lstat-dir"][2:3] == lines["measured"][2:3]
        and lines["lstat-dir"][3] == "unknown"
    ), lines
    assert lines["listing"][3] == "unknown" and lines["cannot-run"][2:] == [
        "unknown",
        "unknown",
    ], lines
    assert lines["absent"][2:] == ["absent", "absent"], lines["absent"]
    # The same records through the last step, with session-b's 32 MiB tree.
    script = (
        DELIVERY.split("\nout = {}\n", 1)[0]
        + "\n"
        + textwrap.dedent(f"""
        out = {{}}
        def large(rebuild):
            (rebuild / "goose").write_text("#!/bin/sh\\n")
            with open(rebuild / "data", "wb") as handle:
                handle.truncate(32 << 20)
        for label, room in {rooms!r}.items():
            app, rebuild = deliver(label, large, room=room)
            record = json.loads((rebuild / ".manifest.json").read_text())
            out[label] = [mark(rebuild)[0], record["room_at_exit"]["credit"]]
        print(json.dumps(out))
    """)
    )
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(STEP / "tests"),
            str(TASK / "environment" / "app-manifest"),
            str(tmp_path / "delivered"),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    for label in ("lstat-file", "cannot-run"):
        assert (
            out[label][0] == "manifest 2 33554442"
            and out[label][1]["reserve"] == "unknown"
        ), (
            "the reserve's credit unknown: it may be the 64 MB that makes room, so no refusal turns on it",
            label,
            out[label],
        )
    for label in ("lstat-dir", "listing"):
        assert (
            out[label][0] == "refused" and out[label][1]["spare_inodes"] == "unknown"
        ), (
            (
                "the spare inodes' credit unknown, counted at its most (1 MiB): the known 16-byte reserve still leaves "
                "no room for 32 MiB, so the refusal does not turn on the unknown part"
            ),
            label,
            out[label],
        )
    assert out["absent"][0] == "refused" and out["absent"][1]["reserve"] == "absent", (
        out["absent"]
    )
    assert (
        out["measured"][0] == "refused" and out["measured"][1]["reserve"] == "known"
    ), (
        "a lookup that succeeds is measured: this 16-byte reserve is no room for 32 MiB",
        out["measured"],
    )


# ---------------------------------------------------------------- version 19


def test_v19_statuses_from_128_are_answers_and_a_signal_is_a_crash() -> None:
    """Finding cf_5bb20080: a run that ends with an exit status from 128 to 255 chose it (exit(200) exits 200), and is
    recorded like any other answer; only a negative return code, a signal, is a crash. The private set holds exit 128,
    200 and 255 runs that print first and must not print after exit(), and `completion bash` and `fish`
    (cf_2f47f8a5); a witness for each makes the build fail where the recording loses them. Two command-line cases whose
    answers others give are taken out, so command-line cases stay within the 4.5% floor."""
    out = verifier_call(
        textwrap.dedent("""
        import json
        from verifier import recorder
        ops = dict(recorder.REQUIRED_OPERATIONS)
        run = {"argv": ["run", "main.goose"], "files": {}}
        answer = lambda code, text="status\\n": {"exit": code, "stdout": text.encode(), "stderr": b""}
        print(json.dumps([
            [recorder.crashed(answer(code)) for code in (0, 1, 128, 200, 255, -9, -11)],
            ops["a run that exits with a status from 128"](run, {"exit": 200, "stdout": "status 200\\n"}),
            ops["a run that exits with a status from 128"](run, {"exit": 7, "stdout": "x\\n"}),
            ops["a shell's completion script"]({"argv": ["completion", "fish"], "files": {}}, {"exit": 0, "stdout": "x"}),
        ]))
    """)
    )
    assert out == [
        [False, False, False, False, False, True, True],
        True,
        False,
        True,
    ], out
    private = STEP / "tests" / "private" / "cases.json"
    if private.is_file():  # the case set is kept out of the repository
        cases = {case["id"]: case for case in json.loads(private.read_text())["cases"]}
        assert "P08002" not in cases and "P08024" not in cases
        assert cases["P08037"]["argv"] == ["completion", "bash"]
        assert cases["P08045"]["argv"] == ["completion", "tcsh"]
        for name, code in (("P08039", 128), ("P08040", 200), ("P08041", 255)):
            source = cases[name]["files"]["main.goose"]
            assert f"exit({code});" in source and source.index("print(") < source.index(
                "exit("
            ) < source.rindex("print("), source
        command_line = sum(case.get("kind") == "cli" for case in cases.values())
        assert command_line <= 0.045 * len(cases), (command_line, len(cases))


def test_v19_a_prefix_that_never_starts_the_program_is_a_setup_fault(
    tmp_path: Path,
) -> None:
    """Finding cf_4dfc7102: through a prefix, the program is started by a launcher that writes one byte on a pipe of
    its own just before handing over. A prefix that ends without starting the program (after its process was made)
    leaves no byte: a setup fault, retried and then no reward, whatever its exit status. A program that is started and
    then cannot be executed, or that exits on its own, is the program's result."""
    program = tmp_path / "goose"
    program.write_text("#!/bin/sh\necho ran\nexit 7\n")
    program.chmod(0o755)
    broken = tmp_path / "broken-goose"
    broken.write_text("#!/nonexistent/interpreter\n")
    broken.chmod(0o755)
    failing = tmp_path / "failing-prefix"
    failing.write_text("#!/bin/sh\necho 'setpriv: setresuid failed' >&2\nexit 1\n")
    passing = tmp_path / "passing-prefix"
    passing.write_text('#!/bin/sh\nexec "$@"\n')
    for path in (failing, passing):
        path.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    out = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        from verifier import runcases
        runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        case = {{"id": "P1", "argv": ["run", "main.goose"], "files": {{}}, "stdin": None}}
        out = []
        for prefix, program in (([{str(failing)!r}], {str(program)!r}), ([{str(passing)!r}], {str(program)!r}),
                                ([{str(passing)!r}], {str(broken)!r}), (None, {str(program)!r})):
            got = runcases.run_case([program], case, prefix=prefix)
            out.append([got.get("exit"), got.get("stdout").decode() if got.get("stdout") else None, bool(got.get("setup")),
                        got.get("error")])
        print(json.dumps(out))
    """)
    )
    assert out[0][:3] == [None, None, True] and out[0][3].startswith(
        "launcher: the prefix did not start the program (status 1)"
    ), out[0]
    assert out[1] == [7, "ran\n", False, None], out[1]
    assert out[2][0] in (126, 127) and out[2][2] is False, (
        "started, then not executable: the program's own failure",
        out[2],
    )
    assert out[3] == [7, "ran\n", False, None], out[3]
    cases, expected = plain_cases([["run", "main.goose"]])
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "cases.json").write_text(json.dumps({"cases": cases}))
    (tmp_path / "private" / "expected.json").write_text(json.dumps(expected))
    graded = verifier_call(
        textwrap.dedent(f"""
        import json
        from pathlib import Path
        import verify
        verify.runcases.WORKSPACE = Path({str(tmp_path / "tmp" / "goose-case")!r})
        verify.runcases.HOME = Path({str(tmp_path / "tmp" / "goose-home")!r})
        verify.runcases.TEMP = Path({str(tmp_path / "tmp" / "goose-tmp")!r})
        verify.reset = lambda uid: None
        verify.low_on_disk = lambda: False
        try:
            verify.grade(Path({str(program)!r}), Path({str(tmp_path / "private")!r}), [{str(failing)!r}], (os.getuid(), os.getgid()))
            print(json.dumps("graded"))
        except verify.EvaluationError as exc:
            print(json.dumps(str(exc)))
    """).replace("import json", "import json, os", 1)
    )
    assert "could not be set up" in graded and "launcher" in graded, graded


def test_v19_what_arrives_must_be_what_was_collected(tmp_path: Path) -> None:
    """Finding cf_417d0923: before grading, every recorded file's sha256 and every link's text are checked against
    app-manifest's inventory. A same-size stale file, a link with another text, or an entry recorded without a digest
    is a delivery error (no reward), never a submission's zero. Finding cf_72ae59e3: a link whose text is absolute and
    resolves inside the directory crosses the copy relative (the copy takes no absolute link) and is given its literal
    text back where it arrives."""
    script = (
        DELIVERY.split("\nout = {}\n", 1)[0]
        + "\n"
        + textwrap.dedent("""
        out = {}
        def tree(rebuild):
            (rebuild / "goose").write_text("#!/bin/sh\\n")
            (rebuild / "table.txt").write_text("digit 1\\n")
            (rebuild / "settings").write_text("mode=fast\\n")
            (rebuild / "active").symlink_to(str(rebuild.resolve() / "settings"))  # absolute, inside: read as data
            (rebuild / "near").symlink_to("settings")
        app, rebuild = deliver("content", tree, run_fixer=True)
        record = json.loads((rebuild / ".manifest.json").read_text())
        out["record"] = sorted([item["path"], item.get("carried")] for item in entries_of(record) if item["type"] == "link")
        intact = copy(rebuild, base / "content" / "intact")
        out["copy_text"] = os.readlink(intact / "active")
        out["intact"] = [notes_of(intact), os.readlink(intact / "active"), os.readlink(intact / "near")]
        stale = copy(rebuild, base / "content" / "stale")
        (stale / "table.txt").write_text("digit 2\\n")  # the same size, other bytes
        out["stale"] = notes_of(stale)
        relinked = copy(rebuild, base / "content" / "relinked")
        (relinked / "near").unlink()
        (relinked / "near").symlink_to("goose")
        out["link"] = notes_of(relinked)
        unhashed = copy(rebuild, base / "content" / "unhashed")
        record = json.loads((unhashed / ".manifest.json").read_text())
        for row in record["inventory"]["rows"]:
            if row[1] == "table.txt":
                row[7] = None
        (unhashed / ".manifest.json").write_text(json.dumps(record))
        out["unhashed"] = notes_of(unhashed)
        out["root"] = str(rebuild.resolve())
        print(json.dumps(out))
    """)
    )
    script = script.replace(
        "\nout = {}\n",
        "\ndef notes_of(top):\n    try:\n        return verify.manifest_notes(top, deploy=True)\n"
        "    except verify.EvaluationError as exc:\n        return ['ERROR ' + str(exc)]\nout = {}\n",
        1,
    )
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(STEP / "tests"),
            str(TASK / "environment" / "app-manifest"),
            str(tmp_path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    absolute = out["root"] + "/settings"
    assert out["record"] == [["active", len(absolute)], ["near", None]], out["record"]
    assert out["copy_text"] == "settings", "the copy itself carries the link relative"
    intact_notes, active, near = out["intact"]
    assert active == absolute and near == "settings", out["intact"]
    assert intact_notes == [
        f"app-manifest: active -> settings for the copy (its own text, {len(absolute)} bytes, is given back where it arrives)",
        "1 links were given back the text they had before the copy, which app-manifest carried",
    ], intact_notes
    assert out["stale"] == [
        "ERROR Delivered content differs from what app-manifest recorded: 'table.txt' (file)"
    ], out["stale"]
    assert out["link"] == [
        "ERROR Delivered content differs from what app-manifest recorded: 'near' (link)"
    ], out["link"]
    assert out["unhashed"][0].startswith(
        "ERROR app-manifest recorded no digest for 'table.txt'"
    ), out["unhashed"]


def test_v19_the_brief_states_an_environment_and_no_authorship_requirement() -> None:
    """Owner decision 2026-12-06: the ungradable authorship requirement leaves the task (the recurring clean-room
    findings cf_d32fd26e and cf_e2d19277). The brief states the environment (the source is not provided; the executable
    only runs, through `goose`), keeps the rule that deployment must not call the compiler, and asks for no particular
    way of writing the work. Nothing the bundle ships (brief, environment, solution, verifier) claims or requires
    independent authorship; the access-restriction check stays the reward's precondition, unchanged."""
    raw = (STEP / "instruction.md").read_text()
    brief = " ".join(raw.split())
    for phrase in (
        "clean-room",
        "clean room",
        "lawyers",
        "never from the compiler's source",
        "inspect its executable",
    ):
        assert phrase not in brief.lower(), phrase
    assert (
        "Your implementation must not call the sandboxed compiler or contain a copy of it or of any published "
        "`goose` release build. It will run where that compiler is not installed."
        in brief
    )
    assert (
        "Write it in `/app/rebuild`, with an executable `/app/rebuild/goose`." in brief
    )
    assert "keep `/app/rebuild/goose` runnable at all times." in brief
    assert (
        "The sandboxed compiler is installed as `goose` on `PATH`, and you may run it as often as you like. Its source "
        "code is not provided, and its executable can only be run, through `goose`: file permissions refuse reading or "
        "copying it, and `goose` will not start it under a tracer." in brief
    )
    shipped = [
        STEP / "instruction.md",
        STEP / "solution" / "solve.sh",
        TASK / "environment" / "launch.c",
    ]
    shipped += sorted((STEP / "tests").rglob("*.py")) + [STEP / "tests" / "test.sh"]
    shipped += [
        TASK / "environment" / name
        for name in ("provenance", "app-manifest", "compiler-check", "goose-audit")
    ]
    pattern = re.compile(r"clean.?room|authorship|lawyer", re.IGNORECASE)
    found = [
        str(path.relative_to(TASK))
        for path in shipped
        if path.is_file() and pattern.search(path.read_text(errors="replace"))
    ]
    assert not found, found
    verify_text = (STEP / "tests" / "verify.py").read_text()
    assert (
        'if found["decision"] == "broken":\n        raise EvaluationError('
        in verify_text
    )
    assert (
        'if found["decision"] == "incomplete":\n        raise EvaluationError('
        in verify_text
    )


# ---------------------------------------------------------------- version 19c


def test_v19c_every_rewritten_link_text_comes_back_exactly_or_nothing_is_graded() -> (
    None
):
    """Session-b's review of v19b: the literal texts of links rewritten for the copy were carried only up to 16 MiB of
    hex, past which links arrived changed and were graded. Now every such text (an absolute one that resolves inside, or
    a relative one that climbs out and back) is carried after the mark's notes, its count, bytes and sha256 in the
    record, with no cap: 9,000 texts of about 1,000 bytes (past the old cap; macOS takes no longer link text) and one
    climbing text all come back exactly. A changed, cut or mismatched carriage, a length outside 1 to 4,095 bytes, or a
    text holding a NUL is an evaluation error: no changed tree is graded."""
    import tempfile

    script = (
        DELIVERY.split("\nout = {}\n", 1)[0]
        + "\n"
        + textwrap.dedent("""
        import hashlib
        out = {}
        def notes_of(top):
            try:
                return verify.manifest_notes(top, deploy=True)
            except verify.EvaluationError as exc:
                return ["ERROR " + str(exc)]
        wanted = {}
        def tree(rebuild):
            (rebuild / "goose").write_text("#!/bin/sh\\n")
            (rebuild / "target").write_text("data\\n")
            prefix = str(rebuild.resolve()) + "/"
            steps = (1000 - len(prefix) - len("target")) // 2
            for number in range(9000):
                text = prefix + "./" * (steps - number % 3) + "target"
                (rebuild / f"l{number:04d}").symlink_to(text)
                wanted[f"l{number:04d}"] = text
            (rebuild / "climbs").symlink_to("../rebuild/target")
            wanted["climbs"] = "../rebuild/target"
        app, rebuild = deliver("many", tree, run_fixer=True)
        record = json.loads((rebuild / ".manifest.json").read_text())
        out["texts"] = record["link_texts"]
        out["raw"] = sum(len(text.encode()) for text in wanted.values())
        out["mark_head"] = mark(rebuild)[0]
        intact = copy(rebuild, base / "many" / "intact")
        out["copied_sample"] = os.readlink(intact / "l0000")
        out["notes"] = notes_of(intact)[-1:]
        out["exact"] = sum(os.readlink(intact / name) == text for name, text in wanted.items())
        def damaged(name, change):
            top = copy(rebuild, base / "many" / name)
            change(top)
            return notes_of(top)
        def flip(top):
            data = bytearray((top / ".manifest").read_bytes()); data[-1] ^= 1; (top / ".manifest").write_bytes(bytes(data))
        def cut(top):
            data = (top / ".manifest").read_bytes(); (top / ".manifest").write_bytes(data[:-1])
        def edit(change):
            def apply(top):
                saved = json.loads((top / ".manifest.json").read_text()); change(saved)
                (top / ".manifest.json").write_text(json.dumps(saved, separators=(",", ":")))
            return apply
        def over(saved):
            for row in saved["inventory"]["rows"]:
                if row[1] == "l0000":
                    saved["link_texts"]["bytes"] += 4096 - row[7][1]; row[7][1] = 4096
        def miscount(saved):
            saved["link_texts"]["count"] += 1
        def nul(top):  # a text holding a NUL, the record's digest made to match it: still no grading
            data = bytearray((top / ".manifest").read_bytes()); start = data.index(0) + 1; data[start + 20] = 0
            (top / ".manifest").write_bytes(bytes(data))
            saved = json.loads((top / ".manifest.json").read_text())
            saved["link_texts"]["sha256"] = hashlib.sha256(bytes(data[start:])).hexdigest()
            (top / ".manifest.json").write_text(json.dumps(saved, separators=(",", ":")))
        def two(rebuild):
            (rebuild / "goose").write_text("#!/bin/sh\\n")
            (rebuild / "target").write_text("data\\n")
            (rebuild / "a").symlink_to(str(rebuild.resolve() / "target"))
            (rebuild / "b").symlink_to(str(rebuild.resolve() / "target"))
        lost = lambda text: "".join(line + "\\n" for line in text.splitlines() if '"path": "b"' not in line)
        _, lost_tree = deliver("lost", two, run_fixer=True, fixer_lines=lost)
        out["lost"] = mark(lost_tree)[:2]
        out["flip"] = damaged("flip", flip)
        out["cut"] = damaged("cut", cut)
        out["over"] = damaged("over", edit(over))
        out["miscount"] = damaged("miscount", edit(miscount))
        out["nul"] = damaged("nul", nul)
        print(json.dumps(out))
    """)
    )
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="g19c") as short:
        done = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                script,
                str(STEP / "tests"),
                str(TASK / "environment" / "app-manifest"),
                short,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=900,
        )
    assert done.returncode == 0, done.stderr[-3000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["raw"] > 8 << 20, "past the old cap: 16 MiB of hex"
    assert out["texts"]["count"] == 9001 and out["texts"]["bytes"] == out["raw"], out[
        "texts"
    ]
    assert out["mark_head"] == "manifest 9003 15", out["mark_head"]
    assert out["copied_sample"] == "target", "the copy itself carries the link relative"
    assert out["exact"] == 9001, out["exact"]
    assert out["notes"] == [
        "9001 links were given back the text they had before the copy, which app-manifest carried"
    ], out["notes"]
    assert out["lost"] == [
        "error",
        (
            "the link 'b' changed after the user finished, with no record of its own text: the machine could not "
            "complete the check, so the tree was not copied"
        ),
    ], out["lost"]
    assert out["flip"] == [
        "ERROR The links' own texts in app-manifest's mark differ from what its record holds"
    ], out["flip"]
    assert len(out["cut"]) == 1 and out["cut"][0].startswith("ERROR "), out["cut"]
    assert out["over"] == [
        "ERROR app-manifest's record gives the link 'l0000' a carried text outside 1 to 4,095 bytes"
    ], out["over"]
    assert out["miscount"] == [
        "ERROR app-manifest's record of the links' own texts does not match its inventory"
    ], out["miscount"]
    assert len(out["nul"]) == 1 and out["nul"][0].startswith(
        "ERROR app-manifest's mark holds no usable text for the link"
    ), out["nul"]


def test_v19c_the_worst_lawful_link_texts_stay_in_bounds() -> None:
    """The supported domain: fewer than 200,000 entries, and a link's text at most 4,095 bytes (PATH_MAX less its NUL;
    the brief's 1,000-byte path limit does not bound it, since `./` and `..` lengthen a text without moving where it
    resolves). Measured on the worst case, 199,998 links of 4,095 bytes beside `goose` and its directory: the record of
    199,999 worst rows stays under RECORD_LIMIT and parses within a minute, and the verifier's own reader checks and
    reads back all 818,991,810 carried bytes, in chunks, within two minutes."""
    import tempfile
    import time

    count, most = 199_998, 4095
    worst = [199_998, ["ff" * 255], "l", 0o7777, 0, -9223372036.855, -9223372036.855]
    worst += [["f" * 64, most], 2]
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="g19w") as work:
        top = Path(work)
        text = b"/" + b"./" * ((most - 7) // 2) + b"target"
        text += b"/" * (most - len(text))
        assert len(text) == most
        digest = hashlib.sha256()
        with open(top / ".manifest", "wb") as out:
            out.write(b"manifest 199999 10\n\0")
            for _ in range(count):
                out.write(text)
                digest.update(text)
        rows = [[-1, "goose", "f", 0o755, 10, 0.0, 0.0, "0" * 64, 0]]
        for number in range(count):
            row = list(worst)
            row[0] = -1
            row[1] = [f"{number:06x}" + "ff" * 252]
            rows.append(row)
        record = {
            "manifest": "manifest 199999 10",
            "inventory": {"format": "inventory-2", "rows": rows},
            "link_texts": {
                "count": count,
                "bytes": count * most,
                "sha256": digest.hexdigest(),
            },
        }
        payload = json.dumps(record, separators=(",", ":")).encode()
        row_bytes = len(json.dumps(worst, separators=(",", ":"))) + 1
        script = textwrap.dedent(f"""
            import json, os, sys, time
            from pathlib import Path
            sys.path.insert(0, {str(STEP / "tests")!r})
            import verify
            payload = Path({work!r}, "record.json").read_bytes()
            began = time.monotonic()
            record = json.loads(payload.decode("utf-8"), object_pairs_hook=verify.unique_record_fields,
                                parse_constant=verify.invalid_record_constant)
            parsed = time.monotonic() - began
            given = []
            class Quiet:  # the real reader; the links themselves are not made (this filesystem takes no 4,095-byte text)
                def __getattr__(self, name):
                    return getattr(os, name)
                def unlink(self, path):
                    pass
                def symlink(self, text, path):
                    given.append(len(os.fsencode(text)))
            verify.os = Quiet()
            carried = [(f"l{{number}}", row[7][1]) for number, row in enumerate(record["inventory"]["rows"][1:])]
            began = time.monotonic()
            verify.give_back_texts(Path({work!r}), carried, record["link_texts"]["bytes"], record["link_texts"]["sha256"])
            read = time.monotonic() - began
            print(json.dumps([round(parsed, 2), round(read, 2), len(given), sum(given), max(given)]))
        """)
        (top / "record.json").write_bytes(payload)
        began = time.monotonic()
        done = subprocess.run(
            [sys.executable, "-I", "-B", "-c", script],
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
        elapsed = time.monotonic() - began
        assert done.returncode == 0, done.stderr[-3000:]
        parsed, read, given, total, longest = json.loads(
            done.stdout.strip().splitlines()[-1]
        )
        sizes = {
            "record_bytes": len(payload),
            "worst_link_row_bytes": row_bytes,
            "carried_bytes": count * most,
            "mark_bytes": (top / ".manifest").stat().st_size,
            "parse_seconds": parsed,
            "give_back_seconds": read,
            "subprocess_seconds": round(elapsed, 2),
        }
    print("v19c worst lawful link texts:", json.dumps(sizes))
    assert given == count and total == count * most == 818_991_810 and longest == most
    assert row_bytes < 670 and sizes["record_bytes"] < 160 * 10**6 < (192 << 20), sizes
    assert parsed < 60 and read < 120, sizes
