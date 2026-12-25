"""Task verifier QA: preflight, verifier code audit, review/coverage, and calibration."""

from __future__ import annotations

from cua_verifier.qa.preflight import has_cua_rubric, validate_task_dir
from cua_verifier.qa.report import render
from cua_verifier.qa.review import (
    dispute_finding,
    run_qa,
    write_blocked_report,
    write_report,
)

__all__ = [
    "dispute_finding",
    "has_cua_rubric",
    "render",
    "run_qa",
    "validate_task_dir",
    "write_blocked_report",
    "write_report",
]
