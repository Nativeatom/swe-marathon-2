"""Lint CUA rubrics, run verification and rejudge saved evidence."""

from __future__ import annotations

import argparse
import asyncio
import json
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
from cua_verifier.session import BashPolicy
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


def _parse_blocked_patterns(entries: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in entries:
        if "::" in item:
            pat, msg = item.split("::", 1)
            out.append((pat, msg))
        else:
            out.append((item, "blocked by verifier bash policy"))
    return out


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
        blocked_patterns=_parse_blocked_patterns(args.block_pattern or []),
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


def build_parser() -> argparse.ArgumentParser:
    """Build the three CUA commands with shared rubric input options."""
    parser = argparse.ArgumentParser(
        prog="cua-verify", description="Centralized CUA verifier CLI."
    )
    parser.set_defaults(task=None, json=False)
    sub = parser.add_subparsers(dest="command", required=True)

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
    default_policy = Policy()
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
        "--max-judge-shots",
        type=int,
        help="Reselect up to N screenshots instead of replaying shots_judged (default for traces without a selection: 16).",
    )
    rej_p.add_argument("--include-explorer-report", action="store_true")
    _add_unmeasured_args(rej_p, default_policy)
    rej_p.add_argument("--out", help="Optional output path for rejudged CuaReport JSON")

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


def main(argv: list[str] | None = None) -> int:
    """Validate CLI inputs before starting any model calls and return the exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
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
