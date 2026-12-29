from datetime import date, datetime
from decimal import Decimal

from mela_company_desk.config.tools import DeclaredTool
from mela_company_desk.tools.columns import headings, kinds_of, silent


def test_what_a_column_holds():
    rows = [{"company_id": 1, "number": "00123", "gross": None, "paid": True, "lines": [1]},
            {"company_id": 2, "number": "7", "gross": Decimal("7"), "day": date(2026, 1, 2),
             "at": datetime(2026, 1, 2), "never": None}]
    assert kinds_of(rows) == {
        "company_id": "company", "number": "text", "gross": "number", "paid": "boolean",
        "day": "date", "at": "time"}


def test_a_heading_in_a_language_that_the_company_did_not_write():
    declared = DeclaredTool.model_construct(columns={"cost_center": {"it": "Reparto"}})
    assert [h["title"] for h in headings({"cost_center": "text", "net": "number"}, declared, "en")
            ] == ["Reparto", "Net"]


def test_a_warning_without_a_reason_is_left_out():
    kinds = {"unconfirmed": "boolean", "may_be_double": "boolean", "net": "number"}
    assert silent(kinds, [{"unconfirmed": True, "may_be_double": False}]) == {"may_be_double"}
