"""Lint, check, run and rejudge CUA rubrics and saved evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from cua_verifier.executor import (
    CuaInfraError,
    Policy,
    RetryPolicy,
    run_cua,
    write_reward_outputs,
)
from cua_verifier.explorer import PydanticAiExplorer
from cua_verifier.judge import MultimodalJudge, rejudge_run
from cua_verifier.schema import Rubric, lint_task, load_rubric
from cua_verifier.session import BashPolicy, parse_blocked_patterns
from cua_verifier.target import AppTarget


def _parse_params(raw: str) -> dict[str, Any]:
    """Read --params as an inline JSON object or a UTF-8 file containing one."""
    if not raw:
        return {}
    if raw.lstrip().startswith("{"):
        return json.loads(raw)
    path = Path(raw)
    if path.is_file():
        params = json.loads(path.read_text(encoding="utf-8"))
    else:
        try:
            params = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"No parameter file found at {path}") from exc
    if not isinstance(params, dict):
        raise TypeError("--params must contain a JSON object")
    return params


async def _cmd_run(
    args: argparse.Namespace, rubric: Rubric, params: dict[str, Any]
) -> int:
    """Run verification with validated inputs and return the CLI exit code."""
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    target = AppTarget(
        kind=args.target_kind,
        url=args.url,
        display=args.display,
        width=args.width,
        height=args.height,
        reset_cmd=args.reset_cmd or None,
        health_url=args.health_url,
        health_timeout_s=args.health_timeout_s,
    )

    policy = Policy(
        samples=args.samples,
        judge_samples=args.judge_samples,
        judge_concurrency=args.judge_concurrency,
        timeout_s=args.timeout_s,
        on_turn_limit=args.on_turn_limit,
        evidence_reruns=args.evidence_reruns,
        defect_reruns=args.defect_reruns,
        unmeasured=args.unmeasured,
        max_unmeasured_weight=args.max_unmeasured_weight,
        retry=RetryPolicy(
            infra_retries=args.infra_retries,
            rate_limit_backoff_s=args.rate_limit_backoff_s,
            transient_backoff_s=args.transient_backoff_s,
        ),
    )

    bash_policy = BashPolicy(
        enabled=args.enable_bash,
        blocked_patterns=parse_blocked_patterns(args.block_pattern or []),
        judge_output_patterns=list(args.judge_bash_output or []),
        judge_output_max_chars=args.judge_bash_output_chars,
        user=args.bash_user,
    )
    problem = bash_policy.user_problem() if args.enable_bash else None
    if problem is not None:
        print(f"CUA infrastructure error: {problem}", file=sys.stderr)
        return 2
    explorer = PydanticAiExplorer(
        args.explorer_model,
        bash_policy=bash_policy,
        headless=not args.headed,
    )
    judge = MultimodalJudge(
        args.judge_model or args.explorer_model,
        max_shots=args.max_judge_shots,
        include_explorer_report=args.include_explorer_report,
    )
    report = await run_cua(
        target,
        rubric,
        out_dir,
        explorer=explorer,
        judge=judge,
        policy=policy,
        params=params,
        trace_name=args.trace_name,
    )

    reward_dir = Path(args.reward_dir) if args.reward_dir else out_dir
    try:
        reward = write_reward_outputs(
            report,
            reward_dir,
            scoring=args.scoring,
            write_reward_txt=args.write_reward_txt,
        )
    except CuaInfraError as exc:
        print(f"CUA infrastructure error: {exc}", file=sys.stderr)
        return 2

    print(
        json.dumps(
            {
                "reward": reward,
                "all_passed": report.all_passed,
                "verdicts": [
                    {
                        "id": v.criterion_id,
                        "status": v.status,
                        "score": v.score,
                        "failure_source": v.failure_source,
                        "excluded": v.excluded,
                        "agreement": v.agreement,
                        "reason": v.reason,
                    }
                    for v in report.verdicts
                ],
            },
            indent=2,
        )
    )
    return 0


async def _cmd_rejudge(
    args: argparse.Namespace, rubric: Rubric, params: dict[str, Any]
) -> int:
    """Run the Judge on saved evidence with validated inputs and return the CLI exit code."""
    judge = MultimodalJudge(
        args.judge_model,
        max_shots=args.max_judge_shots if args.max_judge_shots is not None else 16,
        include_explorer_report=args.include_explorer_report,
    )
    try:
        report = await rejudge_run(
            Path(args.run_dir),
            rubric,
            judge,
            params=params,
            judge_samples=args.judge_samples,
            judge_concurrency=args.judge_concurrency,
            reward_details=args.reward_details,
            reselect_shots=args.max_judge_shots is not None,
            criterion_ids=set(args.criterion) if args.criterion else None,
        )
    except (OSError, ValueError) as exc:
        print(f"Cannot load saved CUA evidence: {exc}", file=sys.stderr)
        return 2
    if args.unmeasured == "exclude":
        report.exclude_unmeasured(args.max_unmeasured_weight, rubric.negated_ids)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "reward": report.reward,
                "has_infra_error": report.has_infra_error,
                "include_explorer_report": args.include_explorer_report,
                "verdicts": [
                    {
                        "id": v.criterion_id,
                        "status": v.status,
                        "score": v.score,
                        "failure_source": v.failure_source,
                        "excluded": v.excluded,
                        "agreement": v.agreement,
                        "reason": v.reason,
                    }
                    for v in report.verdicts
                ],
            },
            indent=2,
        )
    )
    return 2 if report.has_infra_error else 0


def _cmd_lint(rubric: Rubric, *, as_json: bool) -> int:
    """Print the validated session and criterion counts and return success."""
    sessions, criteria = len(rubric.sessions), len(rubric.criteria)
    if as_json:
        print(json.dumps({"ok": True, "sessions": sessions, "criteria": criteria}))
    else:
        print(f"OK: {sessions} session(s), {criteria} criteria")
    return 0


def _emit_qa_report(
    report: dict[str, Any],
    report_dir: Path,
    *,
    as_json: bool,
    indent: int | None = None,
) -> int:
    """Print a QA report as JSON or rendered text and return its CLI exit code."""
    from cua_verifier.qa import render

    if as_json:
        print(json.dumps(report, indent=indent))
    else:
        print(render(report), end="")
        print(f"Full report  {report_dir / 'report.md'}")
    return {"PASS": 0, "FAIL": 1, "INCOMPLETE": 2}[report["overall"]]


def _cmd_check(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Run task verifier QA (lazy-imports cua_verifier.qa)."""
    only_flags = [
        name
        for name, active in (
            ("--preflight-only", args.preflight_only),
            ("--review-only", args.review_only),
            ("--calibrate-only", args.calibrate_only),
        )
        if active
    ]
    if len(only_flags) > 1:
        parser.error(f"Use at most one of {', '.join(only_flags)}")
    if not 1 <= args.minutes <= 240:
        parser.error("--minutes must be between 1 and 240")
    if not 1 <= args.concurrency <= 16:
        parser.error("--concurrency must be between 1 and 16")
    if (args.preflight_only or args.review_only) and (
        args.cases or args.challenges or args.baseline
    ):
        parser.error(
            f"{only_flags[0]} cannot be combined with --cases, --challenges or --baseline"
        )

    from cua_verifier.qa import (
        has_cua_rubric,
        run_qa,
        validate_task_dir,
        write_blocked_report,
        write_report,
    )

    task = args.task.resolve()
    if (path_error := validate_task_dir(task)) is not None:
        if args.json:
            print(
                json.dumps(
                    {
                        "overall": "FAIL",
                        "preflight_status": "FAIL",
                        "error": path_error,
                    }
                )
            )
        else:
            print(path_error, file=sys.stderr)
        return 1

    report_dir = args.report or (task / "experiment/task-qa")
    selected = set(args.criterion) if args.criterion else None
    try:
        params = _parse_params(args.params) if args.params else {}
    except (OSError, TypeError, ValueError) as exc:
        try:
            err_report = write_blocked_report(
                task,
                report_dir,
                error=str(exc),
                model=args.model,
                selected=selected,
            )
        except OSError as write_exc:
            print(
                f"Warning: could not update report in {report_dir}: {write_exc}",
                file=sys.stderr,
            )
            err_report = {"overall": "INCOMPLETE", "error": str(exc)}
        if args.json:
            print(json.dumps(err_report))
        else:
            print(exc, file=sys.stderr)
        return 2

    if has_cua_rubric(task):
        try:
            rubric = lint_task(task, params=params or None)
            lint_error = None
        except (OSError, TypeError, ValueError) as exc:
            rubric = None
            lint_error = str(exc)
    else:
        rubric = None
        lint_error = None

    try:
        report = asyncio.run(
            run_qa(
                task,
                rubric,
                report_dir,
                lint_error=lint_error,
                model=args.model,
                image=args.reference_image,
                params=params,
                cases=args.cases,
                challenges_path=args.challenges,
                baseline=args.baseline,
                selected=selected,
                preflight_only=args.preflight_only,
                review_only=args.review_only,
                calibrate_only=args.calibrate_only,
                minutes=args.minutes,
                concurrency=args.concurrency,
                fresh=args.fresh,
            )
        )
        write_report(report_dir, report)
    except (OSError, TypeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"overall": "INCOMPLETE", "error": str(exc)}))
        else:
            print(exc, file=sys.stderr)
        return 2

    return _emit_qa_report(report, report_dir, as_json=args.json)


def _cmd_dispute(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Record or withdraw a reviewer dispute on one non-preflight blocking finding."""
    if bool(args.reason) == bool(args.withdraw):
        parser.error("Specify either --reason TEXT or --withdraw (not both)")

    from cua_verifier.qa import dispute_finding

    try:
        report = dispute_finding(
            args.report_dir,
            args.finding_id,
            reason=args.reason,
            withdraw=args.withdraw,
        )
    except (OSError, TypeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(exc, file=sys.stderr)
        return 2

    return _emit_qa_report(report, args.report_dir, as_json=args.json, indent=2)


def _add_unmeasured_args(p: argparse.ArgumentParser, default_policy: Policy) -> None:
    p.add_argument(
        "--unmeasured",
        choices=["fail", "exclude"],
        default=default_policy.unmeasured,
        help="Criteria still insufficient_evidence: score as judged, or leave out of the reward",
    )
    p.add_argument(
        "--max-unmeasured-weight",
        type=float,
        default=default_policy.max_unmeasured_weight,
        help="With --unmeasured exclude: larger unmeasured share of rubric weight is an infra error",
    )


def _add_run_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser], default_policy: Policy
) -> argparse.ArgumentParser:
    run_p = sub.add_parser(
        "run", help="Run CUA verification against a web or X11 desktop target."
    )
    run_p.add_argument(
        "--rubric",
        required=True,
        help="Path to a .toml rubric file or directory of .toml files",
    )
    run_p.add_argument(
        "--out-dir", required=True, help="Directory for traces, evidence, and reports"
    )
    run_p.add_argument(
        "--reward-dir",
        help="Optional verifier dir for reward.json (defaults to --out-dir)",
    )
    run_p.add_argument("--target-kind", choices=["web", "desktop"], default="web")
    run_p.add_argument("--url", help="Target URL when --target-kind=web")
    run_p.add_argument(
        "--display", help="X11 DISPLAY (e.g. :99) when --target-kind=desktop"
    )
    run_p.add_argument("--width", type=int, default=1280)
    run_p.add_argument("--height", type=int, default=800)
    run_p.add_argument(
        "--reset-cmd",
        help="Shell command string to reset target state before each session",
    )
    run_p.add_argument("--health-url", help="Optional health check URL")
    run_p.add_argument("--health-timeout-s", type=float, default=30.0)
    run_p.add_argument("--explorer-model", default="anthropic:claude-sonnet-4-6")
    run_p.add_argument(
        "--judge-model", help="Judge model (defaults to --explorer-model)"
    )
    default_retry = default_policy.retry
    run_p.add_argument(
        "--samples",
        type=int,
        default=default_policy.samples,
        help="Rollout samples per session (early-stop majority)",
    )
    run_p.add_argument(
        "--judge-samples",
        type=int,
        default=default_policy.judge_samples,
        help="Judge samples per criterion per rollout",
    )
    run_p.add_argument(
        "--judge-concurrency",
        type=int,
        default=default_policy.judge_concurrency,
        help="Maximum criteria judged in parallel per session (default: 4)",
    )
    run_p.add_argument(
        "--on-turn-limit",
        choices=["error", "judge"],
        default=default_policy.on_turn_limit,
    )
    run_p.add_argument("--timeout-s", type=float, default=default_policy.timeout_s)
    run_p.add_argument("--infra-retries", type=int, default=default_retry.infra_retries)
    run_p.add_argument(
        "--rate-limit-backoff-s", type=float, default=default_retry.rate_limit_backoff_s
    )
    run_p.add_argument(
        "--transient-backoff-s", type=float, default=default_retry.transient_backoff_s
    )
    run_p.add_argument("--max-judge-shots", type=int, default=16)
    run_p.add_argument("--include-explorer-report", action="store_true")
    run_p.add_argument(
        "--evidence-reruns",
        type=int,
        default=default_policy.evidence_reruns,
        help="Extra explorer sessions for criteria judged insufficient_evidence",
    )
    run_p.add_argument(
        "--defect-reruns",
        type=int,
        default=default_policy.defect_reruns,
        help=(
            "Extra explorer sessions for criteria judged app_defect; a criterion fails only "
            "if no re-test shows it working"
        ),
    )
    _add_unmeasured_args(run_p, default_policy)
    run_p.add_argument("--enable-bash", action="store_true")
    run_p.add_argument(
        "--bash-user",
        help="Account the bash tool runs as (verifier must be root; needs setpriv)",
    )
    run_p.add_argument(
        "--block-pattern",
        action="append",
        help="Regex or 'regex::reason' blocked in bash",
    )
    run_p.add_argument(
        "--judge-bash-output",
        action="append",
        metavar="REGEX",
        help=(
            "Show the judge the captured output of bash commands matching this regex "
            "(re.search; repeatable). Other commands reach the judge as command + exit code only"
        ),
    )
    run_p.add_argument(
        "--judge-bash-output-chars",
        type=int,
        default=4000,
        help="Per-command cap on the output shown to the judge (clipped in the middle)",
    )
    run_p.add_argument(
        "--headed",
        action="store_true",
        help="Run Chromium non-headless for local debugging",
    )
    run_p.add_argument(
        "--scoring",
        choices=["weighted_mean", "all_or_nothing"],
        default="weighted_mean",
    )
    run_p.add_argument("--write-reward-txt", action="store_true")
    run_p.add_argument("--trace-name", help="Optional Logfire span name")
    return run_p


def _add_rejudge_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser], default_policy: Policy
) -> argparse.ArgumentParser:
    rej_p = sub.add_parser(
        "rejudge",
        help="Call the Judge again on saved evidence without running the Explorer.",
    )
    rej_p.add_argument(
        "--run-dir", required=True, help="Directory containing saved cua_traces/"
    )
    rej_p.add_argument(
        "--criterion",
        action="append",
        metavar="ID",
        help="Only grade this criterion (repeatable). The reward covers selected criteria only.",
    )
    rej_p.add_argument(
        "--reward-details",
        type=Path,
        help="Original reward-details.json if stored separately from the run",
    )
    rej_p.add_argument(
        "--rubric",
        required=True,
        help="Path to a .toml rubric file or directory of .toml files",
    )
    rej_p.add_argument(
        "--judge-model", required=True, help="Pydantic AI model string for the judge"
    )
    rej_p.add_argument(
        "--judge-samples",
        type=int,
        default=1,
        help="Judge samples per criterion (early-stop majority)",
    )
    rej_p.add_argument(
        "--judge-concurrency",
        type=int,
        default=default_policy.judge_concurrency,
        help="Maximum criteria judged in parallel (default: 4)",
    )
    rej_p.add_argument(
        "--max-judge-shots",
        type=int,
        help="Reselect up to N screenshots instead of replaying shots_judged (default for traces without a selection: 16).",
    )
    rej_p.add_argument("--include-explorer-report", action="store_true")
    _add_unmeasured_args(rej_p, default_policy)
    rej_p.add_argument("--out", help="Optional output path for rejudged CuaReport JSON")
    return rej_p


def _add_lint_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> argparse.ArgumentParser:
    lint_p = sub.add_parser(
        "lint",
        help="Statically check CUA TOML rubric files and placeholders.",
    )
    source = lint_p.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "task", type=Path, nargs="?", help="Task or step directory containing tests/cua"
    )
    source.add_argument(
        "--rubric",
        help="Path to a .toml rubric file or directory of .toml files",
    )
    lint_p.add_argument(
        "--json",
        action="store_true",
        help="Emit lint result as JSON",
    )
    return lint_p


def _add_check_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    check_p = sub.add_parser(
        "check",
        help="Run pre-trial task verifier QA (preflight, audit, review, and calibration).",
    )
    check_p.add_argument("task", type=Path, help="Path to the task or step directory")
    check_p.add_argument(
        "--model",
        default=os.environ.get("TASK_QA_MODEL"),
        help="Pydantic AI model ID (or set TASK_QA_MODEL), e.g. openai-codex:MODEL",
    )
    check_p.add_argument(
        "--reference-image",
        default=os.environ.get("TASK_QA_IMAGE"),
        help="Local Docker image for isolated reference desktop & calibration (or set TASK_QA_IMAGE)",
    )
    check_p.add_argument(
        "--preflight-only",
        action="store_true",
        help="Run deterministic preflight checks only with no model calls",
    )
    check_p.add_argument(
        "--review-only",
        action="store_true",
        help="Run preflight, verifier audit, and review/coverage without calibration",
    )
    check_p.add_argument(
        "--calibrate-only",
        action="store_true",
        help="Run calibration only using --cases, --challenges, or cached plans",
    )
    check_p.add_argument(
        "--cases",
        type=Path,
        help="JSONL file of labeled controls pointing to saved reward-details.json reports",
    )
    check_p.add_argument(
        "--challenges",
        type=Path,
        help="JSON file with pinned working/defective variant setups for Explorer+Judge runs",
    )
    check_p.add_argument(
        "--baseline",
        type=Path,
        help="Prior report.json to compare calibration metrics against on the same labels",
    )
    check_p.add_argument(
        "--criterion",
        action="append",
        metavar="ID",
        help="Limit review sessions and calibration to this criterion (repeatable)",
    )
    check_p.add_argument(
        "--params",
        help="Static rubric parameters as JSON string or path to a JSON file",
    )
    check_p.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Max parallel desktop containers (default 3)",
    )
    check_p.add_argument(
        "--minutes",
        type=int,
        default=30,
        help="Total time budget in minutes (1–240, default 30)",
    )
    check_p.add_argument(
        "--report",
        type=Path,
        metavar="DIR",
        help="Directory for report.md, report.json and session caches (default TASK/experiment/task-qa)",
    )
    check_p.add_argument(
        "--fresh",
        action="store_true",
        help="Ignore cached sessions, coverage and variants for a clean full pass",
    )
    check_p.add_argument(
        "--json", action="store_true", help="Print the full report as JSON on stdout"
    )


def _add_dispute_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    dispute_p = sub.add_parser(
        "dispute",
        help="Dispute (or withdraw a dispute on) a non-preflight blocking QA finding.",
    )
    dispute_p.add_argument(
        "report_dir",
        type=Path,
        help="Report directory containing report.json",
    )
    dispute_p.add_argument(
        "finding_id",
        help="ID of an open blocking finding from report.json (e.g. AUD-001 or coverage/AUD-02)",
    )
    dispute_p.add_argument(
        "--reason",
        help="Human reviewer justification for disputing this finding",
    )
    dispute_p.add_argument(
        "--withdraw",
        action="store_true",
        help="Withdraw a previously recorded dispute on this finding",
    )
    dispute_p.add_argument(
        "--json", action="store_true", help="Print the updated report as JSON on stdout"
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the verifier CLI commands (exposed as both cua-verify and task-verify)."""
    invoked = Path(sys.argv[0]).name if sys.argv else ""
    prog = invoked if invoked in ("cua-verify", "task-verify") else "cua-verify"
    parser = argparse.ArgumentParser(
        prog=prog, description="Task and CUA verifier CLI."
    )
    parser.set_defaults(task=None, json=False)
    sub = parser.add_subparsers(dest="command", required=True)
    default_policy = Policy()

    run_p = _add_run_parser(sub, default_policy)
    rej_p = _add_rejudge_parser(sub, default_policy)
    lint_p = _add_lint_parser(sub)
    _add_check_parser(sub)
    _add_dispute_parser(sub)

    for command in (run_p, rej_p, lint_p):
        command.add_argument(
            "--context-file",
            help="File of shared instructions prepended to every session",
        )
        command.add_argument(
            "--params",
            help="Values for {P:name} placeholders as a JSON object or a path to one",
        )

    return parser


def _use_system_ca_bundle() -> None:
    """Prefer the OS CA bundle when present so sandbox proxy roots are trusted."""
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return
    for bundle in (
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
    ):
        if Path(bundle).is_file():
            os.environ["SSL_CERT_FILE"] = bundle
            return


def main(argv: list[str] | None = None) -> int:
    """Validate CLI inputs before starting any model calls and return the exit code."""
    _use_system_ca_bundle()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        return _cmd_check(parser, args)
    if args.command == "dispute":
        return _cmd_dispute(parser, args)
    if args.command == "run":
        if args.samples < 1:
            parser.error("--samples must be >= 1")
        if args.judge_samples < 1:
            parser.error("--judge-samples must be >= 1")
        if args.judge_concurrency < 1:
            parser.error("--judge-concurrency must be >= 1")
        if args.evidence_reruns < 0:
            parser.error("--evidence-reruns must be >= 0")
        if args.defect_reruns < 0:
            parser.error("--defect-reruns must be >= 0")
        if not 0.0 <= args.max_unmeasured_weight <= 1.0:
            parser.error("--max-unmeasured-weight must be between 0 and 1")
        if args.judge_bash_output and not args.enable_bash:
            parser.error("--judge-bash-output requires --enable-bash")
        for pattern in args.judge_bash_output or []:
            try:
                re.compile(pattern)
            except re.error as exc:
                parser.error(
                    f"--judge-bash-output {pattern!r} is not a valid regex: {exc}"
                )
        if args.judge_bash_output_chars < 1:
            parser.error("--judge-bash-output-chars must be >= 1")
    if args.command == "rejudge":
        if args.judge_samples < 1:
            parser.error("--judge-samples must be >= 1")
        if args.judge_concurrency < 1:
            parser.error("--judge-concurrency must be >= 1")
        if not 0.0 <= args.max_unmeasured_weight <= 1.0:
            parser.error("--max-unmeasured-weight must be between 0 and 1")
    if args.task is not None and args.context_file is not None:
        parser.error("use --rubric with --context-file to specify custom paths")

    try:
        params = _parse_params(args.params) if args.params is not None else None
        if args.task is not None:
            rubric = lint_task(args.task, params=params)
        else:
            context = (
                Path(args.context_file).read_text(encoding="utf-8")
                if args.context_file
                else ""
            )
            rubric = load_rubric(
                Path(args.rubric),
                params,
                context=context,
                for_lint=args.command == "lint",
            )
    except (TypeError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "errors": [str(exc)]}))
        else:
            print(exc, file=sys.stderr)
        return 1

    if args.command == "lint":
        return _cmd_lint(rubric, as_json=args.json)
    execute = _cmd_run if args.command == "run" else _cmd_rejudge
    return asyncio.run(execute(args, rubric, params or {}))


if __name__ == "__main__":
    raise SystemExit(main())
