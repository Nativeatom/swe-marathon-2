"""Opt-in review of a small app contract and three independent verifier defects."""

import asyncio
import os
from pathlib import Path

import pytest
from cua_verifier.audit import audit_rubric

ORDER = "Open order 17 in the order form and verify that the total shown is $42."
CUSTOMER = (
    "Open customer 8 in the customer form, change the note from A to B, "
    "click Save, reload the form and verify that the note is B."
)


@pytest.mark.parametrize(
    ("order", "customer", "expected"),
    [
        pytest.param(ORDER, CUSTOMER, set(), id="covered"),
        pytest.param(ORDER, None, {(None, "coverage")}, id="missing-form"),
        pytest.param(
            ORDER + " Fail unless the total is blue.",
            CUSTOMER,
            {("order", "alignment")},
            id="unrequired-color",
        ),
        pytest.param(
            ORDER,
            "Change customer 8's note from A to B in the form, click Save and reload. "
            "Pass if the note is nonempty.",
            {("customer", "scenario")},
            id="discarded-edit",
        ),
    ],
)
def test_audit_live(
    tmp_path: Path,
    order: str,
    customer: str | None,
    expected: set[tuple[str | None, str]],
) -> None:
    """Check the exact set of flagged decisions without prescribing model wording.

    Args:
        tmp_path: Private task directory for this case.
        order: Order check shown to the reviewer.
        customer: Customer check, omitted to test whether API coverage masks a missing UI.
        expected: Criterion IDs and review aspects that should have findings.
    """
    model = os.getenv("CUA_AUDIT_MODEL")
    if not model:
        pytest.skip("Set CUA_AUDIT_MODEL to make live audit calls")

    brief = tmp_path / "instruction.md"
    brief.write_text(
        "Show order 17's $42 total in the order form. Any styling is acceptable.\n"
        "In the customer form, let users change customer 8's note from A to B. "
        "Clicking Save must preserve the edited value after reload."
    )
    tests = tmp_path / "test_api.py"
    tests.write_text(
        "def test_note(api):\n    api.save_note(8, 'B')\n    assert api.note(8) == 'B'\n"
    )
    rubric = tmp_path / "rubric.toml"
    criteria = f'[cua]\n[[criterion]]\nid = "order"\ndescription = "{order}"\n'
    if customer:
        criteria += f'[[criterion]]\nid = "customer"\ndescription = "{customer}"\n'
    rubric.write_text(criteria)

    report = asyncio.run(audit_rubric(brief, rubric, model=model, coverage_path=tests))
    for check in report.checks:
        assert check.status in {"reviewed", "finding"}, check
    flagged = {
        (c.criterion_id, c.aspect) for c in report.checks if c.status == "finding"
    }
    assert flagged == expected, report.findings
