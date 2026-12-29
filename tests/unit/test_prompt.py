import dataclasses
from datetime import date

import pytest

from mela_company_desk.agent.calendar import periods
from mela_company_desk.agent.prompt import correction, system, with_passages
from mela_company_desk.config.instructions import Instructions

DAY = date(2026, 12, 28)


def span(day, name, start="01-01"):
    first, last = {n: (a, b) for n, a, b in periods(day, start)}[name]
    return f"{first} {last}"


@pytest.mark.parametrize(("day", "start", "name", "expected"), [
    ("2026-12-28", "01-01", "last month", "2026-11-01 2026-11-30"),
    ("2026-01-15", "01-01", "last month", "2025-12-01 2025-12-31"),
    ("2026-03-31", "01-01", "last month", "2026-02-01 2026-02-28"),
    ("2028-03-31", "01-01", "last month", "2028-02-01 2028-02-29"),
    ("2028-02-29", "01-01", "last year", "2027-01-01 2027-12-31"),
    ("2026-02-10", "01-01", "last quarter", "2025-10-01 2025-12-31"),
    ("2026-12-28", "01-01", "this quarter", "2026-10-01 2026-12-28"),
    ("2026-12-28", "07-01", "this fiscal year", "2026-07-01 2026-12-28"),
    ("2026-06-30", "07-01", "this fiscal year", "2025-07-01 2026-06-30"),
    ("2026-06-30", "07-01", "last fiscal year", "2024-07-01 2025-06-30"),
    ("2026-07-01", "07-01", "this fiscal year", "2026-07-01 2026-07-01"),
])
def test_periods(day, start, name, expected):
    assert span(date.fromisoformat(day), name, start) == expected


def test_the_fiscal_year_is_named_only_if_it_is_another():
    assert not any("fiscal" in name for name, _, _ in periods(DAY))


def test_the_order_and_the_language(folder):
    config = folder.check(offline=True)[0]
    said = system(config, ["find_company", "spend_trend", "by_month"], DAY, "it", "en")
    parts = ["Rules:", "find_company first", "spend_trend", "Test Co", "EUR", "We make things.",
             '"commessa": a sales order', "when it is about months: by_month",
             "Today is 2026-12-28", "last year: 2025-01-01 to 2025-12-31",
             "Answer in Italian. Write numbers as 7.938,54"]
    places = [said.index(part) for part in parts]
    assert places == sorted(places)


def test_a_tool_the_caller_lacks_is_not_named(folder):
    said = system(folder.check(offline=True)[0], ["latest_invoices"], DAY, None, "it")
    for name in ("by_month", "find_company", "spend_trend", "it is about months",
                 "search_documents", "contract"):
        assert name not in said
    assert "in the language of the question; if it is unclear, in Italian" in said


def test_without_instructions(folder):
    config = dataclasses.replace(folder.check(offline=True)[0], instructions=None)
    assert "About the business" not in system(config, [], DAY, "en", "en")
    config = dataclasses.replace(config, instructions=Instructions())
    assert "Words used here" not in system(config, [], DAY, "en", "en")


def test_the_correction_names_what_is_wrong():
    assert "99, 2020-01-01" in correction(["99", "2020-01-01"], None)
    assert "Italian" in correction([], "it") and "tool result" not in correction([], "it")


def test_what_is_added_to_a_question_is_marked():
    said = with_passages("How many days?", '{"passages": []}')
    assert said.startswith("How many days?\n\nAdded automatically, not from the user")
    assert "Name its title and page" in correction((), None, ("90,00",))
