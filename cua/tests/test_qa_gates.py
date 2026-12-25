"""Unit and integration tests for task verifier QA (preflight, audit, review, calibration)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import tomllib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from cua_verifier.cli import build_parser
from cua_verifier.cli import main as qa_main
from cua_verifier.qa import challenge as ch_mod
from cua_verifier.qa import review as rev_mod
from cua_verifier.qa.agents import (
    _make_static_tools,
    audit_verifier,
    load_audit_result,
    validate_audit_proofs,
)
from cua_verifier.qa.challenge import TaskRunConfig, grade_variant, task_run_config
from cua_verifier.qa.desktop import (
    python_sandbox,
    resolve_python_image,
    run_isolated_pytest,
)
from cua_verifier.qa.models import (
    AuditOutput,
    AuditResult,
    CoverageOutput,
    CoverageResult,
    Dispute,
    Finding,
    PreflightCheck,
    PreflightResult,
    ProbeRecord,
    WorkflowItem,
)
from cua_verifier.qa.preflight import (
    check_cua_lint,
    check_dockerfile_sanity,
    check_packaging_hygiene,
    check_reference_key,
    check_unit_tests,
    has_cua_rubric,
    run_preflight,
    validate_task_dir,
)
from cua_verifier.qa.report import render
from cua_verifier.qa.review import (
    _make_report,
    apply_disputes,
    dispute_finding,
    load_disputes,
    run_qa,
    save_disputes,
)
from cua_verifier.schema import Criterion, CuaReport, SessionSpec
from cua_verifier.session import BashPolicy, run_guarded_bash
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel


def _stub_passing_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rev_mod,
        "run_preflight",
        lambda *a, **kw: (
            PreflightResult(
                status="PASS",
                checks=[
                    PreflightCheck(name="dockerfile_sanity", status="PASS", detail="ok")
                ],
            ),
            None,
            None,
        ),
    )


def _make_cli_task(tmp_path: Path, name: str = "cli-solver") -> Path:
    task = tmp_path / name
    (task / "environment").mkdir(parents=True)
    (task / "tests/verifier").mkdir(parents=True)
    (task / "instruction.md").write_text("Build the CLI solver.\n", encoding="utf-8")
    (task / "task.toml").write_text(
        f'[task]\nname = "abundant/{name}"\n', encoding="utf-8"
    )
    (task / "environment/app.conf").write_text("ok=1\n", encoding="utf-8")
    (task / "environment/Dockerfile").write_text(
        "FROM ubuntu:24.04\nCOPY app.conf /etc/app.conf\n", encoding="utf-8"
    )
    (task / "tests/verify.py").write_text(
        "def grade(val: int) -> float:\n    return 1.0 if val > 0 else 0.0\n",
        encoding="utf-8",
    )
    (task / "tests/verifier/compare.py").write_text(
        "def same(a: str, b: str) -> bool:\n    return a.strip() == b.strip()\n",
        encoding="utf-8",
    )
    (task / "tests/Dockerfile").write_text(
        "FROM ubuntu:24.04\nCOPY verify.py /tests/verify.py\nCOPY verifier/ /tests/verifier/\n",
        encoding="utf-8",
    )
    return task


def _cli_cov(workflows: list[WorkflowItem] | None = None) -> CoverageResult:
    return CoverageResult(
        output=CoverageOutput(
            workflows=workflows
            or [
                WorkflowItem(
                    area="cli",
                    workflow="Solve input",
                    status="tested_deterministic",
                    evidence="tests/verify.py",
                )
            ],
            findings=[],
            summary="CLI workflows covered.",
        )
    )


def _audit_res(
    findings: list[Finding] | None = None, summary: str = "Audit complete."
) -> AuditResult:
    probe_ids = sorted({pid for f in (findings or []) for pid in f.repro_probes} or {1})
    return AuditResult(
        output=AuditOutput(findings=findings or [], summary=summary),
        actions=[
            {
                "probe_id": pid,
                "tool": "run_python",
                "code": "print('ok')",
                "exit": 0,
                "output": f"[probe #{pid}] exit=0\nok",
            }
            for pid in probe_ids
        ],
        probes=[
            ProbeRecord(
                probe_id=pid,
                code_sha256=hashlib.sha256(b"print('ok')").hexdigest(),
                rc=0,
                stdout_tail="ok\n",
                stderr_tail="",
            )
            for pid in probe_ids
        ],
    )


def test_pyproject_alias_and_cli_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    scripts = data["project"]["scripts"]
    assert scripts["cua-verify"] == "cua_verifier.cli:main"
    assert scripts["task-verify"] == "cua_verifier.cli:main"
    assert any(dep.startswith("pytest") for dep in data["project"]["dependencies"])

    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/task-verify"])
    assert build_parser().prog == "task-verify"
    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/cua-verify"])
    assert build_parser().prog == "cua-verify"

    with pytest.raises(SystemExit) as exc:
        qa_main(["check", "/tmp/x", "--preflight-only", "--review-only"])
    assert exc.value.code == 2

    with pytest.raises(SystemExit) as exc2:
        qa_main(["check", "/tmp/x", "--review-only", "--cases", "/tmp/c.jsonl"])
    assert exc2.value.code == 2


def test_preflight_cua_lint_reference_key_and_dockerfile(tmp_path: Path) -> None:
    cli_task = _make_cli_task(tmp_path)
    assert has_cua_rubric(cli_task) is False

    lint_chk, rubric, lint_err = check_cua_lint(cli_task)
    assert lint_chk.status == "SKIPPED"
    assert rubric is None and lint_err is None

    # Reference key: skipped when absent.
    assert check_reference_key(cli_task).status == "SKIPPED"

    # Reference key: missing solution key -> FAIL.
    secret = b"super-secret-reference-token-value\n"
    digest = hashlib.sha256(secret).hexdigest()
    (cli_task / "tests/verifier/reference.sha256").write_text(
        f"{digest}\n", encoding="utf-8"
    )
    missing_key = check_reference_key(cli_task)
    assert missing_key.status == "FAIL"
    assert "no matching reference key" in missing_key.detail

    # Reference key: exact match -> PASS.
    key_path = cli_task / "solution/rebuild/.reference-key"
    key_path.parent.mkdir(parents=True)
    key_path.write_bytes(secret)
    ok_key = check_reference_key(cli_task)
    assert ok_key.status == "PASS"
    assert digest[:12] in ok_key.detail

    # Reference key: mismatch -> FAIL without leaking raw secret.
    key_path.write_bytes(b"tampered-secret-value\n")
    bad_key = check_reference_key(cli_task)
    assert bad_key.status == "FAIL"
    assert "tampered-secret-value" not in bad_key.detail

    # Dockerfile sanity: PASS with multi-stage --from, heredocs, globs, and continuations.
    (cli_task / "environment/Dockerfile").write_text(
        "FROM ubuntu:24.04 AS build\n"
        "COPY --chown=root:root app.* \\\n"
        "     /etc/\n"
        "COPY <<EOF /etc/motd\n"
        "hello\n"
        "EOF\n"
        "FROM ubuntu:24.04\n"
        "COPY --from=build /etc/app.conf /etc/app.conf\n",
        encoding="utf-8",
    )
    assert check_dockerfile_sanity(cli_task).status == "PASS"

    # Dockerfile sanity: missing local COPY target -> FAIL.
    (cli_task / "tests/Dockerfile").write_text(
        "FROM ubuntu:24.04\nCOPY does_not_exist.py /tests/\n", encoding="utf-8"
    )
    bad_df = check_dockerfile_sanity(cli_task)
    assert bad_df.status == "FAIL"
    assert "does_not_exist.py" in bad_df.detail

    # CUA rubric lint: valid -> PASS, malformed -> FAIL.
    sessions = cli_task / "tests/cua/sessions"
    sessions.mkdir(parents=True)
    (sessions / "01-main.toml").write_text(
        '[cua]\ndescription = "Main"\n\n[[criterion]]\nid = "c1"\ndescription = "Check"\n',
        encoding="utf-8",
    )
    assert has_cua_rubric(cli_task) is True
    cua_ok, loaded, err = check_cua_lint(cli_task)
    assert cua_ok.status == "PASS" and loaded is not None and err is None

    (sessions / "01-main.toml").write_text("broken = [\n", encoding="utf-8")
    cua_bad, loaded_bad, err_bad = check_cua_lint(cli_task)
    assert cua_bad.status == "FAIL" and loaded_bad is None and err_bad is not None


def test_preflight_nonexistent_empty_all_skipped_and_relative_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Nonexistent task directory fails BEFORE creating --report dir.
    missing = tmp_path / "does-not-exist"
    report_dir = tmp_path / "should-not-be-created"
    assert validate_task_dir(missing) is not None
    assert (
        qa_main(
            ["check", str(missing), "--preflight-only", "--report", str(report_dir)]
        )
        == 1
    )
    assert not report_dir.exists()

    pre_missing, _, _ = run_preflight(missing)
    assert pre_missing.status == "FAIL"
    assert pre_missing.checks[0].name == "task_path"

    with pytest.raises(ValueError, match="does not exist"):
        asyncio.run(run_qa(missing, None, report_dir, preflight_only=True))
    assert not report_dir.exists()

    # 2. Empty directory AND ordinary non-task project (only tests/) fail BEFORE creating --report dir.
    empty = tmp_path / "empty-dir"
    empty.mkdir()
    assert (
        qa_main(["check", str(empty), "--preflight-only", "--report", str(report_dir)])
        == 1
    )
    assert not report_dir.exists()
    assert run_preflight(empty)[0].status == "FAIL"

    plain_py = tmp_path / "ordinary-python-project"
    (plain_py / "tests").mkdir(parents=True)
    (plain_py / "tests/test_app.py").write_text("def test_ok(): assert True\n")
    assert validate_task_dir(plain_py) is not None
    assert (
        qa_main(
            ["check", str(plain_py), "--preflight-only", "--report", str(report_dir)]
        )
        == 1
    )
    assert not report_dir.exists()
    assert run_preflight(plain_py)[0].status == "FAIL"

    # 3. Valid minimal task where all 4 preflight checks are SKIPPED NEVER reports PASS.
    bare = tmp_path / "bare-task"
    bare.mkdir()
    (bare / "instruction.md").write_text("Minimal task.\n", encoding="utf-8")
    pre_bare, _, _ = run_preflight(bare)
    assert all(c.status == "SKIPPED" for c in pre_bare.checks)
    assert pre_bare.status == "SKIPPED"
    bare_out = tmp_path / "bare-report"
    assert (
        qa_main(["check", str(bare), "--preflight-only", "--report", str(bare_out)])
        == 2
    )
    rep_bare = json.loads((bare_out / "report.json").read_text(encoding="utf-8"))
    assert rep_bare["preflight_status"] == "SKIPPED"
    assert rep_bare["overall"] == "INCOMPLETE"

    # 4. Relative task path resolves and passes absolute task + test paths identically to absolute path.
    task = _make_cli_task(tmp_path, "rel-task")
    (task / "tests/test_rel.py").write_text(
        "def test_ok(): assert True\n", encoding="utf-8"
    )
    seen_calls: list[tuple[Path, list[Path]]] = []

    def fake_runner(
        resolved_task: Path, files: list[Path], image: str, timeout_s: int
    ) -> subprocess.CompletedProcess[str]:
        seen_calls.append((resolved_task, files))
        return subprocess.CompletedProcess(["docker"], 0, "1 passed in 0.01s\n", "")

    monkeypatch.chdir(tmp_path)
    rel_path = Path("rel-task")
    pre_rel, _, _ = run_preflight(rel_path, unit_test_runner=fake_runner)
    pre_abs, _, _ = run_preflight(task.resolve(), unit_test_runner=fake_runner)
    assert pre_rel.status == "PASS"
    assert pre_abs.status == "PASS"
    assert seen_calls[0] == seen_calls[1]
    assert seen_calls[0][0] == task.resolve()
    assert seen_calls[0][1] == [(task / "tests/test_rel.py").resolve()]


def test_preflight_unit_tests_isolated_runner_and_no_host_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _make_cli_task(tmp_path, "unit-demo")
    # Non-test helper under checks/ must never be executed.
    (task / "checks").mkdir()
    (task / "checks/helper.py").write_text(
        "raise SystemExit('must never run')\n", encoding="utf-8"
    )
    assert check_unit_tests(task).status == "SKIPPED"

    test_file = task / "tests/test_grade.py"
    test_file.write_text(
        "from verify import grade\n\ndef test_ok():\n    assert grade(2) == 1.0\n",
        encoding="utf-8",
    )

    # 1. Mocked isolated runner verifies PASS, optional dep SKIPPED, and FAIL handling.
    res_pass = check_unit_tests(
        task,
        runner=lambda t, f, img, to: subprocess.CompletedProcess(
            ["docker"], 0, "1 passed in 0.02s\n", ""
        ),
    )
    assert res_pass.status == "PASS"
    assert "1 passed" in res_pass.detail

    res_skip = check_unit_tests(
        task,
        runner=lambda t, f, img, to: subprocess.CompletedProcess(
            ["docker"],
            2,
            "",
            (
                "ImportError while importing test module '/task/tests/test_grade.py'.\n"
                "ModuleNotFoundError: No module named 'nonexistent_third_party_pkg_xyz_999'\n"
            ),
        ),
    )
    assert res_skip.status == "SKIPPED"
    assert "nonexistent_third_party_pkg_xyz_999" in res_skip.detail

    # Real failures (ZeroDivisionError or bare pytest `E   assert` / `E   Failed:`) alongside a
    # missing optional dep must FAIL, not SKIP.
    for failure_out in (
        "E   ZeroDivisionError: division by zero\nE   ModuleNotFoundError: No module named 'missing_dep'\n",
        "E   assert 1 == 2\nE   ModuleNotFoundError: No module named 'missing_dep'\n2 failed in 0.02s\n",
        "E   Failed: boom\nE   ModuleNotFoundError: No module named 'missing_dep'\n2 failed in 0.02s\n",
    ):
        res_mixed = check_unit_tests(
            task,
            runner=lambda t, f, img, to, out=failure_out: subprocess.CompletedProcess(
                ["docker"], 1, out, ""
            ),
        )
        assert res_mixed.status == "FAIL"

    res_fail = check_unit_tests(
        task,
        runner=lambda t, f, img, to: subprocess.CompletedProcess(
            ["docker"],
            1,
            "FAILED tests/test_grade.py::test_fail - AssertionError: assert 0.0 == 1.0\n1 failed\n",
            "",
        ),
    )
    assert res_fail.status == "FAIL"

    pre, _, _ = run_preflight(
        task,
        unit_test_runner=lambda t, f, img, to: subprocess.CompletedProcess(
            ["docker"], 1, "AssertionError: boom\n1 failed\n", ""
        ),
    )
    assert pre.status == "FAIL"

    # 2. Verify run_isolated_pytest constructs hardened --network=none :ro Docker command without host secrets.
    captured_cmds: list[list[str]] = []

    def fake_docker_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        assert "env" not in kwargs
        return subprocess.CompletedProcess(cmd, 0, "1 passed\n", "")

    monkeypatch.setattr("cua_verifier.qa.desktop.subprocess.run", fake_docker_run)
    run_isolated_pytest(task, [test_file], image="sha256:" + "a" * 64, timeout_s=60)
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert cmd[:4] == ["docker", "run", "--rm", "--pull=never"]
    assert "--network=none" in cmd
    assert "--memory=2g" in cmd
    assert "--cpus=2" in cmd
    assert f"{task.resolve()}:/task:ro" in cmd
    assert "cache_dir=/tmp/pytest_cache" in cmd
    assert "/task/tests/test_grade.py" in cmd

    # 3. If Docker is unavailable, NEVER silently fall back to executing untrusted tests on the host!
    def forbid_subprocess(*args, **kwargs):
        raise AssertionError(
            "Must NEVER invoke host subprocess when Docker is unavailable"
        )

    monkeypatch.setattr(
        "cua_verifier.qa.preflight.resolve_python_image", lambda img=None: None
    )
    monkeypatch.setattr("cua_verifier.qa.preflight.subprocess.run", forbid_subprocess)
    monkeypatch.setattr("cua_verifier.qa.desktop.subprocess.run", forbid_subprocess)
    no_docker = check_unit_tests(task)
    assert no_docker.status == "SKIPPED"
    assert "refusing to run untrusted unit tests on host" in no_docker.detail


def test_python_sandbox_docker_command_and_no_host_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _make_cli_task(tmp_path, "py-sandbox-task")
    monkeypatch.setenv("SUPER_SECRET_API_KEY", "never-pass-to-container")

    # 1. Unavailable Docker runtime refuses to run untrusted audit probes on host.
    monkeypatch.setattr(
        "cua_verifier.qa.agents.resolve_python_image", lambda img=None: None
    )
    with pytest.raises(
        RuntimeError, match="refusing to run untrusted audit probes on host"
    ):
        asyncio.run(
            audit_verifier(
                FunctionModel(lambda m, i: ModelResponse(parts=[])),
                task,
                tmp_path / "no-docker-audit",
                {"prior_findings": [], "verifier_files": ["tests/verify.py"]},
                seconds=10,
            )
        )

    # 2. Verify python_sandbox starts a --network=none container with /task:ro and tmpfs /work.
    docker_sync_cmds: list[list[str]] = []
    docker_exec_cmds: list[tuple[Any, ...]] = []

    def fake_sync(cmd, **kwargs):
        docker_sync_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    class _FakeStream:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._done = False

        async def read(self, n: int = 65536) -> bytes:
            if self._done:
                return b""
            self._done = True
            return self._data

    class _FakeStdin:
        def __init__(self) -> None:
            self.written = bytearray()

        def write(self, data: bytes) -> None:
            self.written.extend(data)

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

    class _FakeProc:
        def __init__(self) -> None:
            self.stdin = _FakeStdin()
            self.stdout = _FakeStream(b"probe-ok\n")
            self.stderr = _FakeStream(b"")
            self.returncode = 0

        async def wait(self) -> int:
            return 0

        def kill(self) -> None:
            return None

    async def fake_exec(*args, **kwargs):
        docker_exec_cmds.append(args)
        return _FakeProc()

    monkeypatch.setattr("cua_verifier.qa.desktop.subprocess.run", fake_sync)
    monkeypatch.setattr(
        "cua_verifier.qa.desktop.asyncio.create_subprocess_exec", fake_exec
    )

    async def run_probe():
        async with python_sandbox(task, "sha256:" + "b" * 64) as exec_py:
            return await exec_py("print('hi')", probe_id=1, timeout_s=20)

    rc, stdout, stderr = asyncio.run(run_probe())
    assert rc == 0 and stdout == "probe-ok\n" and stderr == ""
    start_cmd = docker_sync_cmds[0]
    assert start_cmd[:3] == ["docker", "run", "--rm"]
    assert "--network=none" in start_cmd
    assert "--memory=2g" in start_cmd
    assert "--cpus=2" in start_cmd
    assert f"{task.resolve()}:/task:ro" in start_cmd
    assert "/work:rw,mode=1777" in start_cmd
    assert "PYTHONPATH=/task/tests:/task" in start_cmd
    assert "TASK_DIR=/task" in start_cmd
    assert all("SUPER_SECRET_API_KEY" not in arg for arg in start_cmd)
    assert docker_sync_cmds[-1][:3] == ["docker", "rm", "-f"]
    assert docker_exec_cmds[0][:3] == ("docker", "exec", "-i")

    # 3. resolve_python_image returns None cleanly when docker is missing.
    def missing_docker(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr("cua_verifier.qa.desktop.subprocess.run", missing_docker)
    assert resolve_python_image() is None


def test_audit_verifier_per_finding_probe_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _make_cli_task(tmp_path, "sandbox-task")
    # Static file reader must preserve leading dots in dotfiles like solution/.reference-key.
    (task / "solution").mkdir(parents=True, exist_ok=True)
    (task / "solution/.reference-key").write_text("ref-token\n", encoding="utf-8")
    _, read_task_file = _make_static_tools(task)
    assert "1: ref-token" in read_task_file("solution/.reference-key")
    assert "1: ref-token" in read_task_file("./solution/.reference-key")

    executed_probes: list[tuple[int, str]] = []

    @asynccontextmanager
    async def fake_sandbox(t: Path, img: str):
        assert t == task.resolve()

        async def exec_python(
            code: str, *, probe_id: int, timeout_s: int = 20
        ) -> tuple[int, str, str]:
            executed_probes.append((probe_id, code))
            return 0, f"ran probe {probe_id}\n", ""

        yield exec_python

    step = 0

    def fake_model_missing_and_bogus(
        messages: list[ModelMessage], info: AgentInfo
    ) -> ModelResponse:
        nonlocal step
        step += 1
        final_tool = info.output_tools[0].name
        if step == 1:
            # Attempt 1: open must_fix WITHOUT repro_probes -> must retry.
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        final_tool,
                        {
                            "findings": [
                                {
                                    "id": "AUD-1",
                                    "area": "grading",
                                    "severity": "must_fix",
                                    "title": "Unverified claim",
                                    "evidence": "guessed",
                                    "fix": "fix it",
                                }
                            ],
                            "summary": "Speculative.",
                        },
                    )
                ]
            )
        if step == 2:
            return ModelResponse(
                parts=[ToolCallPart("run_python", {"code": "print('probe1')"})]
            )
        if step == 3:
            # Attempt 2: cite unexecuted probe ID 99 -> must retry!
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        final_tool,
                        {
                            "findings": [
                                {
                                    "id": "AUD-1",
                                    "area": "grading",
                                    "severity": "must_fix",
                                    "title": "Claim citing bogus probe",
                                    "evidence": "fake",
                                    "fix": "fix it",
                                    "repro_probes": [99],
                                }
                            ],
                            "summary": "Bogus probe.",
                        },
                    )
                ]
            )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    final_tool,
                    {
                        "findings": [
                            {
                                "id": "AUD-1",
                                "area": "grading",
                                "severity": "must_fix",
                                "title": "Verified defect",
                                "evidence": "[probe #1] ran probe 1",
                                "fix": "Harden comparator.",
                                "repro_probes": [1],
                            }
                        ],
                        "summary": "Confirmed via probe #1.",
                    },
                )
            ]
        )

    out_dir = tmp_path / "audit-out"
    res1 = asyncio.run(
        audit_verifier(
            FunctionModel(fake_model_missing_and_bogus),
            task,
            out_dir,
            {"prior_findings": [], "verifier_files": ["tests/verify.py"]},
            seconds=30,
            sandbox_factory=fake_sandbox,
            request_limit=20,
        )
    )
    assert step == 4
    assert res1.output.findings[0].repro_probes == [1]

    # Run 2: multiple distinct findings reusing one probe [1] must be rejected until probe #2 runs.
    executed_probes.clear()
    step2 = 0

    def fake_model_reuse(
        messages: list[ModelMessage], info: AgentInfo
    ) -> ModelResponse:
        nonlocal step2
        step2 += 1
        final_tool = info.output_tools[0].name
        if step2 == 1:
            return ModelResponse(
                parts=[ToolCallPart("run_python", {"code": "print('probe1')"})]
            )
        if step2 == 2:
            # Two distinct findings (one open must_fix, one fixed) both citing ONLY probe #1 -> rejected!
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        final_tool,
                        {
                            "findings": [
                                {
                                    "id": "AUD-1",
                                    "area": "grading",
                                    "severity": "must_fix",
                                    "title": "First defect",
                                    "evidence": "probe #1",
                                    "fix": "fix 1",
                                    "repro_probes": [1],
                                },
                                {
                                    "id": "AUD-2",
                                    "area": "grading",
                                    "severity": "must_fix",
                                    "title": "Second defect piggybacking on probe #1",
                                    "evidence": "probe #1",
                                    "fix": "fix 2",
                                    "status": "fixed",
                                    "retest": "claimed fixed",
                                    "repro_probes": [1],
                                },
                            ],
                            "summary": "Piggybacked.",
                        },
                    )
                ]
            )
        if step2 == 3:
            return ModelResponse(
                parts=[ToolCallPart("run_python", {"code": "print('probe2')"})]
            )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    final_tool,
                    {
                        "findings": [
                            {
                                "id": "AUD-1",
                                "area": "grading",
                                "severity": "must_fix",
                                "title": "First verified defect",
                                "evidence": "[probe #1] ran probe 1",
                                "fix": "Harden comparator 1.",
                                "repro_probes": [1],
                            },
                            {
                                "id": "AUD-2",
                                "area": "grading",
                                "severity": "must_fix",
                                "title": "Second verified defect",
                                "evidence": "[probe #2] ran probe 2",
                                "fix": "Harden comparator 2.",
                                "status": "fixed",
                                "retest": "[probe #2] confirmed fixed",
                                "repro_probes": [2],
                            },
                        ],
                        "summary": "Confirmed via distinct probes.",
                    },
                )
            ]
        )

    res = asyncio.run(
        audit_verifier(
            FunctionModel(fake_model_reuse),
            task,
            out_dir,
            {"prior_findings": [], "verifier_files": ["tests/verify.py"]},
            seconds=30,
            sandbox_factory=fake_sandbox,
            request_limit=20,
        )
    )
    assert step2 == 4
    assert [pid for pid, _ in executed_probes] == [1, 2]
    assert len(res.probes) == 2
    assert res.probes[0].probe_id == 1
    assert res.probes[0].code_sha256 == hashlib.sha256(b"print('probe1')").hexdigest()
    assert res.probes[0].stdout_tail == "ran probe 1"
    assert "[probe #1]" in res.actions[0]["output"]
    assert "[probe #2]" in res.actions[1]["output"]
    assert res.output.findings[0].repro_probes == [1]
    assert res.output.findings[1].repro_probes == [2]
    assert all(f.stage == "audit" for f in res.output.findings)

    saved = out_dir / "audit.json"
    saved.write_text(res.model_dump_json(indent=2), encoding="utf-8")
    assert load_audit_result(saved) is not None

    # Tampered audit.json citing a non-recorded probe ID must fail cache validation.
    tampered = json.loads(saved.read_text(encoding="utf-8"))
    tampered["output"]["findings"][0]["repro_probes"] = [42]
    saved.write_text(json.dumps(tampered), encoding="utf-8")
    assert load_audit_result(saved) is None

    # Cached open must_fix / fixed findings with missing or reused probes must also fail cache validation.
    missing_probe = json.loads(res.model_dump_json())
    missing_probe["output"]["findings"][0]["repro_probes"] = []
    saved.write_text(json.dumps(missing_probe), encoding="utf-8")
    assert load_audit_result(saved) is None

    reused_probe = json.loads(res.model_dump_json())
    reused_probe["output"]["findings"][1]["repro_probes"] = [1]
    saved.write_text(json.dumps(reused_probe), encoding="utf-8")
    assert load_audit_result(saved) is None

    fixed_no_probe = json.loads(res.model_dump_json())
    fixed_no_probe["output"]["findings"][0]["status"] = "fixed"
    fixed_no_probe["output"]["findings"][0]["repro_probes"] = []
    saved.write_text(json.dumps(fixed_no_probe), encoding="utf-8")
    assert load_audit_result(saved) is None

    # Downgrading a prior audit must_fix to a retested warning WITHOUT an executed probe must fail validation.
    retested_warn_no_probe = json.loads(res.model_dump_json())
    retested_warn_no_probe["output"]["findings"][0]["severity"] = "warning"
    retested_warn_no_probe["output"]["findings"][0]["retest"] = "looks fine"
    retested_warn_no_probe["output"]["findings"][0]["repro_probes"] = []
    saved.write_text(json.dumps(retested_warn_no_probe), encoding="utf-8")
    assert load_audit_result(saved) is None

    # Order-independent proof matching: [1],[1,2] and [1,2],[1] must both pass; [1,2],[1,2],[1,2] must fail.
    f_a = res.output.findings[0].model_copy(update={"id": "AUD-1", "repro_probes": [1]})
    f_b = res.output.findings[1].model_copy(
        update={"id": "AUD-2", "repro_probes": [1, 2]}
    )
    f_c = res.output.findings[1].model_copy(
        update={"id": "AUD-3", "repro_probes": [1, 2]}
    )
    ok_fwd, err_fwd = validate_audit_proofs(
        AuditOutput(summary="ok", findings=[f_a, f_b]), res.probes
    )
    ok_rev, err_rev = validate_audit_proofs(
        AuditOutput(summary="ok", findings=[f_b, f_a]), res.probes
    )
    assert ok_fwd is not None and not err_fwd
    assert ok_rev is not None and not err_rev

    bad_3, err_3 = validate_audit_proofs(
        AuditOutput(
            summary="bad",
            findings=[
                f_a.model_copy(update={"repro_probes": [1, 2]}),
                f_b,
                f_c,
            ],
        ),
        res.probes,
    )
    assert bad_3 is None and err_3


def test_cli_only_task_4_gate_pass_audit_caching_and_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _make_cli_task(tmp_path, "kicad-like")
    out = tmp_path / "qa-report"

    # 1. --preflight-only passes with zero --model and skips audit/review/calibration.
    assert qa_main(["check", str(task), "--preflight-only", "--report", str(out)]) == 0
    rep_pre = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert rep_pre["overall"] == "PASS"
    assert rep_pre["task_kind"] == "cli"
    assert rep_pre["preflight_status"] == "PASS"
    assert rep_pre["audit_status"] == "SKIPPED"
    assert rep_pre["review_status"] == "SKIPPED"
    assert rep_pre["calibration_status"] == "SKIPPED"
    assert "PREFLIGHT      PASS" in (out / "report.md").read_text(encoding="utf-8")

    # 2. Full check on CLI-only task WITHOUT --reference-image:
    #    First pass: audit finds AUD-1 (FAIL), review passes (PASS), calibration SKIPPED -> overall FAIL.
    audit_calls: list[dict[str, Any]] = []

    async def fake_audit(model, t, directory, context, seconds, **kwargs):
        audit_calls.append(context)
        if len(audit_calls) == 1:
            return _audit_res(
                findings=[
                    Finding(
                        id="1",
                        area="grading",
                        severity="must_fix",
                        title="False pass on empty output",
                        evidence="run_python: grade(1) == 1.0",
                        fix="Reject empty output.",
                        repro_probes=[1],
                    )
                ],
                summary="Found 1 material false pass.",
            )
        return _audit_res(
            findings=[
                Finding(
                    id="AUD-1",
                    area="grading",
                    severity="must_fix",
                    title="False pass on empty output",
                    evidence="run_python: grade(1) == 1.0",
                    fix="Reject empty output.",
                    status="fixed",
                    retest="run_python confirmed empty output now returns 0.0.",
                    repro_probes=[1],
                ),
                Finding(
                    id="AUD-2",
                    area="grading",
                    severity="warning",
                    title="Minor log verbosity",
                    evidence="cosmetic",
                    fix="Optional cleanup.",
                ),
            ],
            summary="Prior finding fixed on retest.",
        )

    async def fake_cov(*args, **kwargs):
        return _cli_cov()

    monkeypatch.setattr("cua_verifier.qa.review.audit_verifier", fake_audit)
    monkeypatch.setattr("cua_verifier.qa.review.discover_coverage", fake_cov)

    # Use a fresh report dir so run 1 starts with no prior report.
    out2 = tmp_path / "qa-cli-full"
    assert qa_main(["check", str(task), "--model", "m", "--report", str(out2)]) == 1
    rep1 = json.loads((out2 / "report.json").read_text(encoding="utf-8"))
    assert rep1["overall"] == "FAIL"
    assert rep1["preflight_status"] == "PASS"
    assert rep1["audit_status"] == "FAIL"
    assert rep1["review_status"] == "PASS"  # Independent from audit FAIL!
    assert rep1["calibration_status"] == "SKIPPED"
    assert audit_calls[0]["prior_findings"] == []
    assert any(f["id"] == "AUD-1" and f["stage"] == "audit" for f in rep1["findings"])

    # Re-running with no file changes hits audit cache (audit_verifier NOT called again).
    assert (
        qa_main(
            ["check", str(task), "--model", "m", "--review-only", "--report", str(out2)]
        )
        == 1
    )
    assert len(audit_calls) == 1

    # 3. Modify tests/verify.py -> cache misses, full audit rechecks prior AUD-1,
    #    and full CLI-only check achieves overall PASS WITHOUT --reference-image!
    (task / "tests/verify.py").write_text(
        "def grade(val: int) -> float:\n    return 1.0 if val > 10 else 0.0\n",
        encoding="utf-8",
    )
    assert qa_main(["check", str(task), "--model", "m", "--report", str(out2)]) == 0
    assert len(audit_calls) == 2
    last_ctx = audit_calls[-1]
    assert [f["id"] for f in last_ctx["prior_findings"]] == ["AUD-1"]

    rep_pass = json.loads((out2 / "report.json").read_text(encoding="utf-8"))
    assert rep_pass["overall"] == "PASS"
    assert rep_pass["task_kind"] == "cli"
    assert rep_pass["preflight_status"] == "PASS"
    assert rep_pass["audit_status"] == "PASS"
    assert rep_pass["review_status"] == "PASS"
    assert rep_pass["calibration_status"] == "SKIPPED"
    md = render(rep_pass, markdown=True)
    assert "Task Verifier QA" in md
    assert "OVERALL        PASS" in md
    assert "Preflight      PASS" in md
    assert "Audit          PASS" in md
    assert "Review         PASS (static)" in md
    assert "Calibration    SKIPPED" in md
    assert "1 warning" in md
    assert "[CUA:" not in md
    assert "Oddish" not in md

    # Re-running again with no further edits hits the updated cache cleanly.
    assert (
        qa_main(
            ["check", str(task), "--model", "m", "--review-only", "--report", str(out2)]
        )
        == 0
    )
    assert len(audit_calls) == 2

    # --fresh ignores audit cache and passes any remaining open prior findings (none here).
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--model",
                "m",
                "--review-only",
                "--fresh",
                "--report",
                str(out2),
            ]
        )
        == 0
    )
    assert len(audit_calls) == 3
    assert audit_calls[-1]["prior_findings"] == []

    # --fresh with an OPEN prior AUD-1 still passes AUD-1 for retest so it can be closed.
    out_fresh_open = tmp_path / "qa-report-fresh-open"
    open_calls: list[dict[str, Any]] = []

    async def fake_audit_open_then_fix(model, t, directory, context, seconds, **kwargs):
        open_calls.append(context)
        if len(open_calls) == 1:
            return _audit_res(
                findings=[
                    Finding(
                        id="1",
                        area="grading",
                        severity="must_fix",
                        title="False pass",
                        evidence="probe #1",
                        fix="fix it",
                        repro_probes=[1],
                    )
                ],
                summary="Found AUD-1.",
            )
        return _audit_res(
            findings=[
                Finding(
                    id="AUD-1",
                    area="grading",
                    severity="must_fix",
                    title="False pass",
                    evidence="probe #1",
                    fix="fix it",
                    status="fixed",
                    retest="probe #1 confirmed fixed",
                    repro_probes=[1],
                )
            ],
            summary="Closed AUD-1 on --fresh retest.",
        )

    monkeypatch.setattr(
        "cua_verifier.qa.review.audit_verifier", fake_audit_open_then_fix
    )
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--model",
                "m",
                "--review-only",
                "--report",
                str(out_fresh_open),
            ]
        )
        == 1
    )
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--model",
                "m",
                "--review-only",
                "--fresh",
                "--report",
                str(out_fresh_open),
            ]
        )
        == 0
    )
    assert [f["id"] for f in open_calls[-1]["prior_findings"]] == ["AUD-1"]

    # Attempting to downgrade an open AUD-1 must_fix to a warning with retest text
    # but NO executed repro_probes must keep severity=must_fix and FAIL audit.
    out_downgrade = tmp_path / "qa-report-downgrade"
    dg_calls = 0

    async def fake_audit_downgrade(model, t, directory, context, seconds, **kwargs):
        nonlocal dg_calls
        dg_calls += 1
        if dg_calls == 1:
            return _audit_res(
                findings=[
                    Finding(
                        id="1",
                        area="grading",
                        severity="must_fix",
                        title="False pass",
                        evidence="probe #1",
                        fix="fix it",
                        repro_probes=[1],
                    )
                ],
                summary="Found AUD-1.",
            )
        return _audit_res(
            findings=[
                Finding(
                    id="AUD-1",
                    area="grading",
                    severity="warning",
                    title="False pass",
                    evidence="probe #1",
                    fix="fix it",
                    retest="looks fine without probe",
                    repro_probes=[],
                )
            ],
            summary="Tried downgrading AUD-1 without probe.",
        )

    monkeypatch.setattr("cua_verifier.qa.review.audit_verifier", fake_audit_downgrade)
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--model",
                "m",
                "--review-only",
                "--report",
                str(out_downgrade),
            ]
        )
        == 1
    )
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--model",
                "m",
                "--review-only",
                "--fresh",
                "--report",
                str(out_downgrade),
            ]
        )
        == 1
    )
    rep_dg = json.loads((out_downgrade / "report.json").read_text(encoding="utf-8"))
    assert rep_dg["audit_status"] == "FAIL"
    assert rep_dg["overall"] == "FAIL"
    assert any(
        f["id"] == "AUD-1" and f["severity"] == "must_fix" for f in rep_dg["findings"]
    )

    # 4. Audit error rolls up INCOMPLETE cleanly (exit 2), including missing Docker runtime.
    async def boom_audit(*args, **kwargs):
        raise UserError("model unavailable")

    monkeypatch.setattr("cua_verifier.qa.review.audit_verifier", boom_audit)
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--model",
                "m",
                "--review-only",
                "--fresh",
                "--report",
                str(out2),
            ]
        )
        == 2
    )
    rep_err = json.loads((out2 / "report.json").read_text(encoding="utf-8"))
    assert rep_err["audit_status"] == "INCOMPLETE"
    assert rep_err["review_status"] == "PASS"
    assert rep_err["overall"] == "INCOMPLETE"

    async def no_docker_audit(*args, **kwargs):
        raise RuntimeError("Isolated Docker Python runtime unavailable")

    monkeypatch.setattr("cua_verifier.qa.review.audit_verifier", no_docker_audit)
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--model",
                "m",
                "--review-only",
                "--fresh",
                "--report",
                str(out2),
            ]
        )
        == 2
    )
    rep_nodocker = json.loads((out2 / "report.json").read_text(encoding="utf-8"))
    assert rep_nodocker["audit_status"] == "INCOMPLETE"
    assert "Docker" in (rep_nodocker.get("audit_error") or "")

    # 5. CLI-only task rejects --calibrate-only cleanly with exit 2.
    assert (
        qa_main(
            ["check", str(task), "--calibrate-only", "--report", str(tmp_path / "cal")]
        )
        == 2
    )

    # 6. Invalid --params after a prior PASS overwrites the saved report with INCOMPLETE (no stale PASS).
    assert (
        qa_main(
            [
                "check",
                str(task),
                "--preflight-only",
                "--params",
                str(tmp_path / "missing-params.json"),
                "--report",
                str(out),
            ]
        )
        == 2
    )
    rep_stale = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert rep_stale["overall"] == "INCOMPLETE"
    assert "missing-params.json" in (rep_stale.get("error") or "")
    assert "INCOMPLETE" in (out / "report.md").read_text(encoding="utf-8")


def test_calibration_bash_output_matches_production_middle_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Default judge_output_max_chars matches production BashPolicy (4000, not 12000).
    assert (
        TaskRunConfig().judge_output_max_chars
        == BashPolicy().judge_output_max_chars
        == 4000
    )
    assert task_run_config(tmp_path).judge_output_max_chars == 4000

    # Long command output (7512 chars ending with RESULT: SAME) must keep the final result
    # via production middle-clipping instead of head-truncating at judge_output_max_chars.
    payload = ("X" * 7490 + "\nRESULT: SAME\n").encode("utf-8")
    captured_judge_output: list[str] = []

    async def fake_exec(cmd: str, limit: int = 12000) -> tuple[int, bytes]:
        if cmd == "show check":
            return 0, payload[:limit]
        return 0, b""

    async def fake_run_cua(target, rubric, out_dir, *, explorer, judge, policy, params):
        res = await run_guarded_bash("show check", explorer.bash_policy)
        captured_judge_output.append(
            res.format_for_judge(explorer.bash_policy.judge_output_max_chars)
        )
        return CuaReport(
            backend="desktop",
            explorer_model="m",
            judge_model="m",
            all_passed=True,
            reward=1.0,
            verdicts=[],
            sessions=[],
            provenance={"rubric_sha256": rubric.sha256},
        )

    monkeypatch.setattr(ch_mod, "run_cua", fake_run_cua)
    monkeypatch.setattr(ch_mod, "write_reward_outputs", lambda *a, **kw: 1.0)
    sess = SessionSpec(
        id="s1",
        description="g",
        criteria=[Criterion(id="c1", description="d")],
    )
    asyncio.run(
        grade_variant(
            fake_exec,
            sess,
            tmp_path / "run",
            "test:m",
            "true",
            {},
            allow=r"show check",
            judge_output=[r"show check"],
            run_config=TaskRunConfig(),
        )
    )

    assert len(captured_judge_output) == 1
    out_txt = captured_judge_output[0]
    assert "RESULT: SAME" in out_txt
    assert len(out_txt) <= 4100


def test_dispute_cli_flips_pass_preserves_audit_trail_and_withdraws(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "rep"
    out.mkdir()
    base = _make_report(
        task="demo-cli",
        task_kind="cli",
        revision="rev123",
        model="test:m",
        overall="FAIL",
        preflight_status="PASS",
        audit_status="FAIL",
        review_status="PASS",
        review_mode="static",
        calibration_status="SKIPPED",
        audit_summary="Found one edge case.",
        coverage_summary="Coverage checked.",
        findings=[
            Finding(
                id="AUD-001",
                area="grading",
                severity="must_fix",
                title="Architectural exception",
                evidence="Probe #1",
                fix="Do something",
                stage="audit",
                repro_probes=[1],
            ).model_dump(),
            Finding(
                id="AUD-002",
                area="alignment",
                severity="warning",
                title="Minor note",
                evidence="Obs",
                fix="Optional",
                stage="audit",
            ).model_dump(),
        ],
    )
    (out / "report.json").write_text(json.dumps(base, indent=2), encoding="utf-8")

    # Warnings and preflight cannot be disputed.
    assert qa_main(["dispute", str(out), "AUD-002", "--reason", "not blocking"]) == 2
    assert qa_main(["dispute", str(out), "PREFLIGHT", "--reason", "ignore"]) == 2
    capsys.readouterr()

    # Disputing the sole blocking audit finding flips OVERALL to PASS (manually verified).
    rc = qa_main(["dispute", str(out), "AUD-001", "--reason", "Expected oracle design"])
    assert rc == 0
    stdout = capsys.readouterr().out
    assert "PASS (manually verified)" in stdout
    assert "DISPUTED (MANUALLY WAIVED)" in stdout
    assert "Expected oracle design" in stdout
    assert "AUD-001" in load_disputes(out)

    saved = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert saved["overall"] == "PASS"
    assert saved["audit_status"] == "PASS"
    assert saved["manually_verified"] is True
    assert saved["disputes"]["AUD-001"]["reason"] == "Expected oracle design"
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "## Disputed (manually waived)" in md
    assert "Expected oracle design" in md

    # Withdrawing restores FAIL and removes disputes.json.
    rc_w = qa_main(["dispute", str(out), "AUD-001", "--withdraw"])
    assert rc_w == 1
    assert not (out / "disputes.json").exists()
    reverted = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert reverted["overall"] == "FAIL"
    assert reverted["audit_status"] == "FAIL"
    assert reverted["manually_verified"] is False
    assert reverted["disputes"] == {}


def test_dispute_never_waives_preflight_or_calibration_and_stops_retest_spiral(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Preflight FAIL and Calibration FAIL remain FAIL even when all audit/review findings are disputed.
    disputes = {
        "AUD-001": Dispute(
            finding_id="AUD-001",
            task="demo",
            stage="audit",
            title="Edge",
            reason="Waived",
            created_at="2026-12-24T00:00:00+00:00",
        )
    }
    rep_pre = _make_report(
        task="demo",
        task_kind="cli",
        revision="rev1",
        overall="FAIL",
        preflight_status="FAIL",
        audit_status="FAIL",
        review_status="PASS",
        calibration_status="SKIPPED",
        findings=[
            Finding(
                id="AUD-001",
                area="grading",
                severity="must_fix",
                title="Edge",
                evidence="P1",
                fix="F",
                stage="audit",
                repro_probes=[1],
            ).model_dump()
        ],
    )
    res_pre = apply_disputes(rep_pre, disputes)
    assert res_pre["audit_status"] == "PASS"
    assert res_pre["preflight_status"] == "FAIL"
    assert res_pre["overall"] == "FAIL"
    assert res_pre["manually_verified"] is False

    rep_cal = dict(rep_pre, preflight_status="PASS", calibration_status="FAIL")
    res_cal = apply_disputes(rep_cal, disputes)
    assert res_cal["overall"] == "FAIL"
    assert res_cal["manually_verified"] is False

    # 2. Iterative run_qa skips already-disputed IDs in prior_findings passed to the audit agent
    #    while keeping the disputed finding transparently visible in report.json.
    task = tmp_path / "cli-task"
    (task / "tests").mkdir(parents=True)
    (task / "instruction.md").write_text("Build CLI.\n", encoding="utf-8")
    (task / "tests" / "grade.py").write_text(
        "def ok(): return True\n", encoding="utf-8"
    )
    report_dir = tmp_path / "rep"
    report_dir.mkdir()
    prior_finding = Finding(
        id="AUD-001",
        area="grading",
        severity="must_fix",
        title="Contrived edge",
        evidence="Probe #1",
        fix="Fix it",
        stage="audit",
        repro_probes=[1],
    )
    (report_dir / "report.json").write_text(
        json.dumps(
            {
                "task": task.name,
                "revision": "old",
                "findings": [prior_finding.model_dump()],
            }
        ),
        encoding="utf-8",
    )
    save_disputes(
        report_dir,
        {
            "AUD-001": Dispute(
                finding_id="AUD-001",
                task=task.name,
                stage="audit",
                title=prior_finding.title,
                reason="Waived",
                created_at="2026-12-24T00:00:00+00:00",
            )
        },
    )

    seen_prior: list[list[dict[str, Any]]] = []

    async def fake_audit(model, t, directory, context, seconds, **kwargs):
        seen_prior.append(list(context.get("prior_findings", [])))
        return _audit_res(summary="No new defects.")

    async def fake_cov(*args, **kwargs):
        return _cli_cov()

    monkeypatch.setattr(rev_mod, "audit_verifier", fake_audit)
    monkeypatch.setattr(rev_mod, "discover_coverage", fake_cov)
    _stub_passing_preflight(monkeypatch)

    final = asyncio.run(run_qa(task, None, report_dir, model="test:m"))
    assert seen_prior == [[]], (
        "Disputed finding must not be re-injected as open prior blocker"
    )
    assert final["overall"] == "PASS"
    assert final["manually_verified"] is True
    assert "AUD-001" in final["disputes"]
    assert any(f["id"] == "AUD-001" for f in final["findings"])


def test_dispute_scopes_to_task_and_title_and_preserves_incomplete_or_skipped_gates(
    tmp_path: Path,
) -> None:
    # 1. Stale dispute for coverage/missing-1 ("Export PDF") must NOT waive a new finding
    #    with the same positional ID ("Delete account") or a different task.
    stale_disputes = {
        "coverage/missing-1": Dispute(
            finding_id="coverage/missing-1",
            task="task-a",
            stage="review",
            title="Missing check for Export PDF",
            reason="PDF export waived",
            created_at="2026-12-24T00:00:00+00:00",
        )
    }
    new_finding = Finding(
        id="coverage/missing-1",
        area="coverage",
        severity="must_fix",
        title="Missing check for Delete account",
        evidence="Core workflow missing",
        fix="Add test",
        stage="review",
    )
    rep_renamed = _make_report(
        task="task-a",
        task_kind="cli",
        revision="rev2",
        overall="FAIL",
        preflight_status="PASS",
        audit_status="PASS",
        review_status="FAIL",
        calibration_status="SKIPPED",
        coverage_summary="Checked.",
        findings=[new_finding.model_dump()],
    )
    res_renamed = apply_disputes(rep_renamed, stale_disputes)
    assert res_renamed["overall"] == "FAIL"
    assert res_renamed["review_status"] == "FAIL"
    assert res_renamed["manually_verified"] is False
    assert res_renamed["disputes"] == {}

    rep_other_task = dict(
        rep_renamed,
        task="task-b",
        findings=[
            new_finding.model_copy(
                update={"title": "Missing check for Export PDF"}
            ).model_dump()
        ],
    )
    res_other = apply_disputes(rep_other_task, stale_disputes)
    assert res_other["overall"] == "FAIL"
    assert res_other["disputes"] == {}

    # 2. INCOMPLETE review stays INCOMPLETE even if every open finding is disputed,
    #    and a CUA desktop report with empty sessions cannot become PASS.
    match_dispute = {
        "coverage/AUD-1": Dispute(
            finding_id="coverage/AUD-1",
            task="gui-task",
            stage="review",
            title="Minor gap",
            reason="Waived",
            created_at="2026-12-24T00:00:00+00:00",
        )
    }
    f_rev = Finding(
        id="coverage/AUD-1",
        area="coverage",
        severity="must_fix",
        title="Minor gap",
        evidence="Obs",
        fix="Fix",
        stage="review",
    ).model_dump()
    rep_inc = _make_report(
        task="gui-task",
        task_kind="cua",
        image="sha256:abc",
        revision="rev1",
        overall="INCOMPLETE",
        preflight_status="PASS",
        audit_status="PASS",
        review_status="INCOMPLETE",
        calibration_status="PASS",
        coverage_summary="Done.",
        sessions=[],
        findings=[f_rev],
    )
    res_inc = apply_disputes(rep_inc, match_dispute)
    assert res_inc["review_status"] == "INCOMPLETE"
    assert res_inc["overall"] == "INCOMPLETE"
    assert res_inc["manually_verified"] is False

    rep_empty_sess = dict(rep_inc, review_status="FAIL", overall="FAIL")
    res_empty_sess = apply_disputes(rep_empty_sess, match_dispute)
    assert res_empty_sess["review_status"] == "INCOMPLETE"
    assert res_empty_sess["overall"] == "INCOMPLETE"
    assert res_empty_sess["manually_verified"] is False

    # 3. Preflight-only (skipped review gate) never marks itself manually_verified and
    #    dispute_finding refuses disputing findings on skipped gates.
    rep_pre_only = _make_report(
        task="gui-task",
        task_kind="cua",
        mode="preflight",
        revision="rev1",
        overall="PASS",
        preflight_status="PASS",
        findings=[f_rev],
    )
    res_pre_only = apply_disputes(rep_pre_only, match_dispute)
    assert res_pre_only["manually_verified"] is False

    out = tmp_path / "skip_rep"
    out.mkdir()
    (out / "report.json").write_text(json.dumps(rep_pre_only), encoding="utf-8")
    with pytest.raises(ValueError, match="SKIPPED gate"):
        dispute_finding(out, "coverage/AUD-1", reason="Should fail")

    # 4. Malformed disputes.json lacking required scoping fields fails validation cleanly.
    bad_dir = tmp_path / "bad_disputes"
    bad_dir.mkdir()
    (bad_dir / "disputes.json").write_text(
        json.dumps(
            {
                "coverage/AUD-1": {
                    "finding_id": "coverage/AUD-1",
                    "reason": "Missing task/stage/title",
                    "created_at": "2026-12-24T00:00:00+00:00",
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_disputes(bad_dir)


def test_task_verify_naming_env_vars_and_skip_reasons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TASK_QA_MODEL", "primary:m")
    monkeypatch.setenv("TASK_QA_IMAGE", "primary:img")
    ns_primary = build_parser().parse_args(["check", "some-task"])
    assert ns_primary.model == "primary:m"
    assert ns_primary.reference_image == "primary:img"

    # Unified "Task Verifier QA" header and plain-English SKIPPED reasons.
    cli_rep = _make_report(
        task="cli-demo",
        task_kind="cli",
        revision="rev1",
        overall="PASS",
        preflight_status="PASS",
        audit_status="PASS",
        review_status="PASS",
        review_mode="static",
        calibration_status="SKIPPED",
        skip_reasons={"calibration": "no CUA rubric"},
    )
    cli_txt = render(cli_rep)
    assert "cli-demo — Task Verifier QA" in cli_txt
    assert "Calibration    SKIPPED (no CUA rubric)" in cli_txt

    gui_rev = _make_report(
        task="gui-demo",
        task_kind="cua",
        mode="review",
        revision="rev1",
        overall="PASS",
        preflight_status="PASS",
        audit_status="PASS",
        review_status="PASS",
        review_mode="desktop",
        calibration_status="SKIPPED",
        skip_reasons={"calibration": "--review-only"},
    )
    gui_txt = render(gui_rev)
    assert "gui-demo — Task Verifier QA" in gui_txt
    assert "Calibration    SKIPPED (--review-only)" in gui_txt

    # CUA rubric lint failure must report (invalid rubric), never (no verifier code) or (--review-only).
    lint_fail_rep = _make_report(
        task="broken-gui",
        task_kind="cua",
        revision="invalid",
        overall="FAIL",
        preflight_status="FAIL",
        audit_status="SKIPPED",
        review_status="FAIL",
        calibration_status="SKIPPED",
        skip_reasons={"audit": "invalid rubric", "calibration": "invalid rubric"},
        lint_error="Bad TOML",
    )
    lint_txt = render(lint_fail_rep)
    assert "Audit          SKIPPED (invalid rubric)" in lint_txt
    assert "Calibration    SKIPPED (invalid rubric)" in lint_txt
    assert "no verifier code" not in lint_txt
    assert "--review-only" not in lint_txt


def test_preflight_packaging_hygiene_warns_non_blocking(tmp_path: Path) -> None:
    task = tmp_path / "clean-task"
    (task / "environment").mkdir(parents=True)
    (task / "solution").mkdir()
    (task / "tests").mkdir()
    (task / "task.toml").write_text('[task]\nname = "clean-task"\n')
    (task / "instruction.md").write_text("Build the tool.\n")
    (task / "tests/test.sh").write_text("#!/bin/sh\nexit 0\n")

    clean = check_packaging_hygiene(task)
    assert clean.name == "packaging"
    assert clean.status == "PASS"

    # Authoring provenance and local caches trigger a non-blocking WARN (Preflight stays PASS).
    (task / "README.md").write_text("Author notes; not shipped.\n")
    (task / "scripts").mkdir()
    (task / ".ruff_cache").mkdir()
    (task / "tests/test_verifier_qa.py").write_text("def test_x(): pass\n")
    (task / "tests/__pycache__").mkdir()

    dirty = check_packaging_hygiene(task)
    assert dirty.status == "WARN"
    for expected in (
        "README.md",
        "scripts/",
        ".ruff_cache/",
        "tests/test_verifier_qa.py",
        "__pycache__/",
    ):
        assert expected in dirty.detail

    pre, _, _ = run_preflight(task)
    assert pre.status == "PASS"
    pkg = next(c for c in pre.checks if c.name == "packaging")
    assert pkg.status == "WARN"


def test_default_report_dir_does_not_self_flag_packaging_or_promote_bare_task(
    tmp_path: Path,
) -> None:
    # 1. Instruction-only task with default report dir (TASK/experiment/task-qa) must stay SKIPPED.
    bare = tmp_path / "bare-task"
    bare.mkdir()
    (bare / "instruction.md").write_text("Only an instruction.\n")
    default_report = bare / "experiment/task-qa"

    rep = asyncio.run(run_qa(bare, None, default_report, preflight_only=True))
    assert rep["preflight_status"] == "SKIPPED"
    assert rep["overall"] == "INCOMPLETE"
    pkg = next(c for c in rep["preflight"]["checks"] if c["name"] == "packaging")
    assert pkg["status"] == "SKIPPED"

    # Re-running against the same default report dir must NOT warn about its own experiment/task-qa.
    rep2 = asyncio.run(run_qa(bare, None, default_report, preflight_only=True))
    assert rep2["preflight_status"] == "SKIPPED"
    pkg2 = next(c for c in rep2["preflight"]["checks"] if c["name"] == "packaging")
    assert pkg2["status"] == "SKIPPED"

    # 2. Clean task with default report dir gets packaging PASS (no self-warning).
    clean = tmp_path / "clean-task"
    (clean / "environment").mkdir(parents=True)
    (clean / "environment/Dockerfile").write_text("FROM python:3.13-slim\n")
    (clean / "solution").mkdir()
    (clean / "tests").mkdir()
    (clean / "task.toml").write_text('[task]\nname = "clean-task"\n')
    (clean / "instruction.md").write_text("Build it.\n")
    clean_rep = asyncio.run(
        run_qa(clean, None, clean / "experiment/task-qa", preflight_only=True)
    )
    assert clean_rep["preflight_status"] == "PASS"
    clean_pkg = next(
        c for c in clean_rep["preflight"]["checks"] if c["name"] == "packaging"
    )
    assert clean_pkg["status"] == "PASS"

    # 3. Nested caches are caught, and file symlinks in tests/ are not followed.
    (clean / "tests/sub/.ruff_cache").mkdir(parents=True)
    (clean / "tests/sub/.DS_Store").write_text("junk")
    ext = tmp_path / "outside.py"
    ext.write_text("x = 1\n")
    (clean / "tests/test_verifier_qa.py").symlink_to(ext)
    nested_pkg = check_packaging_hygiene(
        clean, ignore_paths=(clean / "experiment/task-qa",)
    )
    assert nested_pkg.status == "WARN"
    assert ".ruff_cache/" in nested_pkg.detail
    assert ".DS_Store" in nested_pkg.detail
    assert "tests/test_verifier_qa.py" not in nested_pkg.detail

    # Advisory packaging WARN alone on a task without substantive checks never promotes SKIPPED -> PASS.
    only_readme = tmp_path / "readme-only"
    only_readme.mkdir()
    (only_readme / "instruction.md").write_text("Only instruction.\n")
    (only_readme / "README.md").write_text("Notes.\n")
    pre_warn, _, _ = run_preflight(only_readme)
    assert pre_warn.status == "SKIPPED"


def test_cross_gate_finding_id_collision_cannot_waive_audit_blocker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = tmp_path / "collision-task"
    (task / "tests").mkdir(parents=True)
    (task / "instruction.md").write_text("Build CLI.\n")
    (task / "tests/grade.py").write_text("def grade(): return 1\n")
    report_dir = tmp_path / "rep"
    report_dir.mkdir()

    # Pre-existing open audit finding AUD-1.
    prior_audit = Finding(
        id="AUD-1",
        area="grading",
        severity="must_fix",
        title="Audit blocker",
        evidence="Probe #1",
        fix="Fix comparator",
        stage="audit",
        repro_probes=[1],
    )
    (report_dir / "report.json").write_text(
        json.dumps(
            {
                "task": task.name,
                "revision": "old",
                "findings": [prior_audit.model_dump()],
            }
        ),
        encoding="utf-8",
    )

    async def fake_audit(*args, **kwargs):
        return _audit_res(summary="Rechecked")

    # Coverage emits a DIFFERENT finding also using id="AUD-1".
    async def fake_cov(*args, **kwargs):
        return CoverageResult(
            output=CoverageOutput(
                summary="Coverage issue",
                workflows=[
                    WorkflowItem(
                        area="CLI",
                        workflow="Main command",
                        status="tested_deterministic",
                        evidence="tests/grade.py",
                    )
                ],
                findings=[
                    Finding(
                        id="AUD-1",
                        area="coverage",
                        severity="must_fix",
                        title="Unrelated coverage blocker",
                        evidence="instruction.md",
                        fix="Add check",
                    )
                ],
            ),
            actions=[],
        )

    monkeypatch.setattr(rev_mod, "audit_verifier", fake_audit)
    monkeypatch.setattr(rev_mod, "discover_coverage", fake_cov)
    _stub_passing_preflight(monkeypatch)

    rep = asyncio.run(run_qa(task, None, report_dir, model="test:m"))
    (report_dir / "report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    ids = {f["id"] for f in rep["findings"]}
    assert "AUD-1" in ids
    assert "coverage/AUD-1" in ids
    assert rep["audit_status"] == "FAIL"
    assert rep["review_status"] == "FAIL"
    assert rep["overall"] == "FAIL"

    # Disputing only the coverage finding must leave audit_status FAIL and overall FAIL.
    after_one = dispute_finding(report_dir, "coverage/AUD-1", reason="Waived coverage")
    assert after_one["review_status"] == "PASS"
    assert after_one["audit_status"] == "FAIL"
    assert after_one["overall"] == "FAIL"

    # A review dispute must NEVER waive a later audit finding that shares the same ID and title.
    cross_gate_rep = _make_report(
        task=task.name,
        task_kind="cli",
        revision="rev2",
        overall="FAIL",
        preflight_status="PASS",
        audit_status="FAIL",
        review_status="PASS",
        calibration_status="SKIPPED",
        coverage_summary="ok",
        findings=[
            Finding(
                id="coverage/AUD-1",
                area="grading",
                severity="must_fix",
                title="Unrelated coverage blocker",
                evidence="Probe #1",
                fix="Fix",
                stage="audit",
                repro_probes=[1],
            ).model_dump()
        ],
    )
    checked = apply_disputes(cross_gate_rep, load_disputes(report_dir))
    assert checked["audit_status"] == "FAIL"
    assert checked["overall"] == "FAIL"
    assert checked["disputes"] == {}


def test_multistep_root_rejected_with_actionable_diagnostic(tmp_path: Path) -> None:
    root = tmp_path / "legacy-solver-port"
    (root / "steps/01-port").mkdir(parents=True)
    (root / "steps/02-verify").mkdir(parents=True)
    (root / "task.toml").write_text('[task]\nname = "legacy"\n')

    err = validate_task_dir(root)
    assert err is not None
    assert "multi-step" in err.lower()
    assert "01-port" in err and "02-verify" in err

    # Individual step dir with instruction.md is accepted.
    step1 = root / "steps/01-port"
    (step1 / "instruction.md").write_text("Port step 1.\n")
    assert validate_task_dir(step1) is None

    # Root with steps containing step tasks is STILL rejected even if root also has instruction.md.
    (root / "instruction.md").write_text("Top-level overview.\n")
    err_with_instr = validate_task_dir(root)
    assert err_with_instr is not None
    assert "multi-step" in err_with_instr.lower()


def test_calibration_production_policy_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = tmp_path / "tests/cua/cua_stage.sh"
    stage.parent.mkdir(parents=True)
    stage.write_text(
        """#!/usr/bin/env bash
cua-verify run \\
  --enable-bash --bash-user cuaobs \\
  --judge-bash-output '^/cua/bin/inspect [^;&|]+$' \\
  --block-pattern '/app/rebuild::blocked source tree' \\
  --judge-concurrency 7
""",
        encoding="utf-8",
    )
    cfg = task_run_config(tmp_path)
    assert cfg.has_stage_script is True
    assert cfg.enable_bash is True
    assert cfg.bash_user == "cuaobs"
    assert cfg.block_patterns == ("/app/rebuild::blocked source tree",)
    assert cfg.judge_output_patterns == (r"^/cua/bin/inspect [^;&|]+$",)
    assert cfg.policy.judge_concurrency == 7

    sess = SessionSpec(
        id="s1",
        description="g",
        criteria=[Criterion(id="c1", description="d")],
    )

    # Missing production --bash-user in reference image must fail calibration instead of running as root.
    async def exec_missing_user(cmd: str, limit: int = 12000) -> tuple[int, bytes]:
        if "id -u" in cmd:
            return 1, b""
        return 0, b""

    with pytest.raises(ValueError, match="Production --bash-user 'cuaobs'"):
        asyncio.run(
            grade_variant(
                exec_missing_user,
                sess,
                tmp_path / "out-missing",
                "test:m",
                "true",
                {},
                allow=r".*",
                judge_output=[r".*"],
                run_config=cfg,
            )
        )

    # When --bash-user exists, commands run under setpriv, production --block-pattern blocks /app/rebuild,
    # and production --judge-bash-output overrides wider proposed plan patterns.
    executed_cmds: list[str] = []
    policy_checks: dict[str, Any] = {}

    async def exec_with_user(cmd: str, limit: int = 12000) -> tuple[int, bytes]:
        executed_cmds.append(cmd)
        if "id -u" in cmd:
            return 0, b"10002\n10002\n/cua/home-obs\n"
        return 0, b"inspected ok\n"

    async def fake_run_cua(target, rubric, out_dir, *, explorer, judge, policy, params):
        bp = explorer.bash_policy
        policy_checks["blocked"] = bp.check("cat /app/rebuild/main.c")
        policy_checks["judge_inspect"] = bp.judge_sees_output("/cua/bin/inspect foo")
        policy_checks["judge_other"] = bp.judge_sees_output("echo secret")
        policy_checks["concurrency"] = policy.judge_concurrency
        await run_guarded_bash("/cua/bin/inspect foo", bp)
        return CuaReport(
            backend="desktop",
            explorer_model="m",
            judge_model="m",
            all_passed=True,
            reward=1.0,
            verdicts=[],
            sessions=[],
            provenance={"rubric_sha256": rubric.sha256},
        )

    monkeypatch.setattr(ch_mod, "run_cua", fake_run_cua)
    monkeypatch.setattr(ch_mod, "write_reward_outputs", lambda *a, **k: 1.0)
    asyncio.run(
        grade_variant(
            exec_with_user,
            sess,
            tmp_path / "out-ok",
            "test:m",
            "true",
            {},
            allow=r".*",
            judge_output=[r".*"],
            run_config=cfg,
        )
    )
    assert policy_checks["blocked"] == "blocked source tree"
    assert policy_checks["judge_inspect"] is True
    assert policy_checks["judge_other"] is False
    assert policy_checks["concurrency"] == 7
    assert any(
        "setpriv --reuid=10002 --regid=10002" in c
        and "PATH=/usr/local/bin:/usr/bin:/bin" in c
        and "USER=cuaobs" in c
        and "LOGNAME=cuaobs" in c
        and "/bin/sh -c" in c
        and "{ cd /cua/home-obs 2>/dev/null || cd /; } &&" in c
        for c in executed_cmds
    )

    # Empty allow must NOT silently disable production --enable-bash.
    executed_cmds.clear()
    asyncio.run(
        grade_variant(
            exec_with_user,
            sess,
            tmp_path / "out-empty-allow",
            "test:m",
            "true",
            {},
            allow="",
            judge_output=[],
            run_config=cfg,
        )
    )
    assert any("setpriv --reuid=10002 --regid=10002" in c for c in executed_cmds)

    # Trailing shell comment with apostrophe parses cleanly without falling back to unrestricted config.
    comment_task = tmp_path / "comment-stage"
    (comment_task / "tests/cua").mkdir(parents=True)
    (comment_task / "tests/cua/cua_stage.sh").write_text(
        "#!/usr/bin/env bash\ncua-verify run --enable-bash --bash-user cuaobs --block-pattern '/app/rebuild::blocked' # don't drop confinement\n",
        encoding="utf-8",
    )
    comment_cfg = task_run_config(comment_task)
    assert comment_cfg.policy_error is None
    assert comment_cfg.bash_user == "cuaobs"
    assert comment_cfg.block_patterns == ("/app/rebuild::blocked",)

    # Unresolved or dangling --bash-user must fail closed (policy_error), never fall back to root.
    for case_name, stage_line in (
        ("unresolved-stage", 'cua-verify run --enable-bash --bash-user "$OBSERVER"\n'),
        ("dangling-stage", "cua-verify run --enable-bash --bash-user\n"),
        ("flag-as-user-stage", "cua-verify run --bash-user --enable-bash\n"),
    ):
        bad_task = tmp_path / case_name
        (bad_task / "tests/cua").mkdir(parents=True)
        (bad_task / "tests/cua/cua_stage.sh").write_text(
            f"#!/usr/bin/env bash\n{stage_line}",
            encoding="utf-8",
        )
        bad_cfg = task_run_config(bad_task)
        assert bad_cfg.policy_error is not None
        with pytest.raises(ValueError, match="production --bash-user"):
            asyncio.run(
                grade_variant(
                    exec_with_user,
                    sess,
                    tmp_path / f"out-{case_name}",
                    "test:m",
                    "true",
                    {},
                    allow=r".*",
                    judge_output=[],
                    run_config=bad_cfg,
                )
            )


def test_fresh_preflight_keeps_disputed_audit_trail_and_next_step_guard(
    tmp_path: Path,
) -> None:
    task = tmp_path / "dispute-fresh"
    (task / "environment").mkdir(parents=True)
    (task / "environment/Dockerfile").write_text("FROM python:3.13-slim\n")
    (task / "tests").mkdir()
    (task / "instruction.md").write_text("Build it.\n")
    rep_dir = tmp_path / "rep"
    rep_dir.mkdir()

    f = Finding(
        id="AUD-1",
        area="grading",
        severity="must_fix",
        title="Edge case",
        evidence="Probe #1",
        fix="Fix",
        stage="audit",
        repro_probes=[1],
    )
    (rep_dir / "report.json").write_text(
        json.dumps(
            _make_report(
                task=task.name,
                task_kind="cli",
                revision="rev1",
                overall="PASS",
                manually_verified=True,
                preflight_status="PASS",
                audit_status="PASS",
                review_status="PASS",
                calibration_status="SKIPPED",
                findings=[f.model_dump()],
            )
        ),
        encoding="utf-8",
    )
    save_disputes(
        rep_dir,
        {
            "AUD-1": Dispute(
                finding_id="AUD-1",
                task=task.name,
                stage="audit",
                title=f.title,
                reason="Intentional",
                created_at="2026-12-25T00:00:00+00:00",
            )
        },
    )
    rep = asyncio.run(run_qa(task, None, rep_dir, preflight_only=True, fresh=True))
    (rep_dir / "report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    assert "AUD-1" in rep["disputes"]
    assert any(item["id"] == "AUD-1" for item in rep["findings"])
    withdrawn = dispute_finding(rep_dir, "AUD-1", withdraw=True)
    assert withdrawn["disputes"] == {}
    assert any(item["id"] == "AUD-1" for item in withdrawn["findings"])

    # Report recommends live trials ONLY when Preflight/Audit/Review all pass.
    passing_cua = _make_report(
        task="demo-cua",
        task_kind="cua",
        mode="review",
        revision="rev1",
        overall="PASS",
        preflight_status="PASS",
        audit_status="PASS",
        review_status="PASS",
        review_mode="static",
        calibration_status="SKIPPED",
    )
    assert "Ready for live trials" in render(passing_cua, markdown=True)

    failed_audit_cua = dict(
        passing_cua, overall="FAIL", audit_status="FAIL", findings=[f.model_dump()]
    )
    assert "Ready for live trials" not in render(failed_audit_cua, markdown=True)

    incomplete_audit_cua = dict(
        passing_cua, overall="INCOMPLETE", audit_status="INCOMPLETE"
    )
    assert "Ready for live trials" not in render(incomplete_audit_cua, markdown=True)


def test_minimum_evidence_guards_subprocess_handling_and_multi_refkey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Multiple conflicting reference.sha256 digests must FAIL instead of checking only first.
    rk_task = tmp_path / "rk-task"
    (rk_task / "tests/verifier").mkdir(parents=True)
    (rk_task / "solution").mkdir()
    (rk_task / "solution/reference.key").write_text("secret\n")
    good_sha = hashlib.sha256(b"secret\n").hexdigest()
    bad_sha = "0" * 64
    (rk_task / "tests/verifier/reference.sha256").write_text(f"{good_sha}\n{bad_sha}\n")
    rk = check_reference_key(rk_task)
    assert rk.status == "FAIL"

    # 2. TASK_QA_PYTHON_IMAGE env var is honored.
    seen_img: list[str] = []
    monkeypatch.setenv("TASK_QA_PYTHON_IMAGE", "my-task-py:latest")
    monkeypatch.setattr(
        "cua_verifier.qa.desktop._inspect_image_id",
        lambda name: seen_img.append(name) or "sha256:" + "a" * 64,
    )
    assert resolve_python_image() == "sha256:" + "a" * 64
    assert seen_img == ["my-task-py:latest"]

    # 3. Zero-probe audit + exclusively uncertain workflows + subprocess error all produce INCOMPLETE.
    task = tmp_path / "ev-task"
    (task / "tests").mkdir(parents=True)
    (task / "instruction.md").write_text("Build it.\n")
    (task / "tests/grade.py").write_text("def ok(): return 1\n")

    async def zero_probe_audit(*args, **kwargs):
        return AuditResult(
            output=AuditOutput(summary="Looks fine", findings=[]),
            actions=[],
            probes=[],
        )

    async def all_uncertain_cov(*args, **kwargs):
        return CoverageResult(
            output=CoverageOutput(
                summary="Cannot inspect",
                workflows=[
                    WorkflowItem(
                        area="Core",
                        workflow="Main feature",
                        priority="core",
                        status="uncertain",
                        evidence="Not visible",
                    ),
                    WorkflowItem(
                        area="Secondary",
                        workflow="Version flag",
                        priority="secondary",
                        status="tested_deterministic",
                        evidence="tests/grade.py",
                    ),
                ],
                findings=[],
            ),
            actions=[],
        )

    monkeypatch.setattr(rev_mod, "audit_verifier", zero_probe_audit)
    monkeypatch.setattr(rev_mod, "discover_coverage", all_uncertain_cov)
    _stub_passing_preflight(monkeypatch)
    rep = asyncio.run(run_qa(task, None, tmp_path / "rep1", model="test:m"))
    assert rep["audit_status"] == "INCOMPLETE"
    assert rep["review_status"] == "INCOMPLETE"
    assert rep["overall"] == "INCOMPLETE"

    async def crashing_cov(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ["docker", "run"])

    monkeypatch.setattr(rev_mod, "discover_coverage", crashing_cov)
    rep2 = asyncio.run(run_qa(task, None, tmp_path / "rep2", model="test:m"))
    assert rep2["review_status"] == "INCOMPLETE"
    assert rep2["coverage_error"] is not None
