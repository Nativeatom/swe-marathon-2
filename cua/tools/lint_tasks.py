"""Lint changed CUA tasks in a GitHub pull request checkout."""

import os
import re
import subprocess
from pathlib import Path

from cua_verifier.schema import LintError, lint_task


def affected_tasks() -> list[Path]:
    """Compare the merge commit to its first parent from the repository root.

    Return each surviving task or step once. Changes to the verifier or this
    workflow check all tracked rubrics. Git failures must fail the job.
    """
    changed = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD"]
    )
    files = os.fsdecode(changed).split("\0")
    if any(
        p.startswith("cua/") or p == ".github/workflows/cua-lint.yml" for p in files
    ):
        tracked = subprocess.check_output(["git", "ls-files", "-z", "tasks"])
        files = os.fsdecode(tracked).split("\0")
    roots = {
        Path(p.split("/tests/cua/", 1)[0])
        for p in files
        if p.startswith("tasks/") and "/tests/cua/" in p
    }
    return sorted(task for task in roots if (task / "tests/cua").is_dir())


def escape(value: str) -> str:
    """Keep task text within a single GitHub Actions workflow command."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def report_error(task: Path, error: Exception) -> None:
    """Emit one Actions annotation for a failed task, locating TOML errors."""
    location = ""
    if isinstance(error, LintError):
        path = error.path or task / "tests/cua/context.md"
        filename = escape(str(path)).replace(",", "%2C").replace(":", "%3A")
        location = f" file={filename}"
        if match := re.search(r"\(at line (\d+), column (\d+)\)$", str(error)):
            location += f",line={match[1]},col={match[2]}"
    message = escape(f"{task}: {error}")
    print(f"::error{location}::{message}")


def main() -> int:
    """Lint all affected rubrics and return 1 if any task failed."""
    failed = False
    for task in affected_tasks():
        try:
            rubric = lint_task(task)
        except (OSError, ValueError) as exc:
            report_error(task, exc)
            failed = True
        else:
            print(
                f"{escape(str(task))}: sessions={len(rubric.sessions)} criteria={len(rubric.criteria)}"
            )
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
