"""What several tools ask for and return in the same way."""

from __future__ import annotations

from collections.abc import Collection
from datetime import date
from typing import Self

from pydantic import Field, model_validator

from .registry import Args, Result, Run, ToolError


class Period(Args):
    months_back: int | None = Field(
        None, ge=1, le=120, description="The last N months up to today: 3 for 'the last 3 months'.")
    start_date: date | None = Field(
        None, description="First day, YYYY-MM-DD. Use it instead of months_back.")
    end_date: date | None = Field(
        None, description="Last day, YYYY-MM-DD, with start_date. Default: today.")

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if (self.months_back is None) == (self.start_date is None):
            raise ValueError("give either months_back or start_date")
        if self.months_back is not None and self.end_date is not None:
            raise ValueError("end_date goes with start_date, not with months_back")
        return self


def period(run: Run, args: Period) -> Result:
    """Both days are included."""
    found = run.row(
        "SELECT coalesce(%(start)s::date, "
        "    (CURRENT_DATE - make_interval(months => %(months)s::integer))::date) AS start_date, "
        "  coalesce(%(end)s::date, CURRENT_DATE) AS end_date",
        {"start": args.start_date, "months": args.months_back, "end": args.end_date})
    if found["start_date"] > found["end_date"]:
        raise ToolError("start_date is after end_date")
    return found


def company(run: Run, company_id: int) -> Result:
    """The company, and those that a person has not told apart from it yet."""
    rows = run.rows("SELECT id AS company_id, name AS company, vat_id FROM core.companies "
                    "WHERE id = %(id)s", {"id": company_id})
    if not rows:
        raise ToolError(f"there is no company with the id {company_id}; find_company gives the id")
    if others := maybe_same(run, [company_id]).get(company_id):
        rows[0]["may_be_same_as"] = others
    return rows[0]


def maybe_same(run: Run, ids: Collection[int]) -> dict[int, list[Result]]:
    found: dict[int, list[Result]] = {}
    for row in run.rows("""
            WITH pairs AS (
                SELECT a.company_id AS a, b.company_id AS b
                FROM core.match_suggestions s
                JOIN core.company_source_ids a ON (a.source, a.entity, a.source_id)
                    = (s.source_a, s.entity_a, s.source_id_a)
                JOIN core.company_source_ids b ON (b.source, b.entity, b.source_id)
                    = (s.source_b, s.entity_b, s.source_id_b)
                WHERE a.company_id <> b.company_id)
            SELECT DISTINCT p.a AS id, c.id AS company_id, c.name AS company
            FROM (SELECT a, b FROM pairs UNION SELECT b, a FROM pairs) p
            JOIN core.companies c ON c.id = p.b
            WHERE p.a = ANY(%(ids)s) ORDER BY 1, 2""", {"ids": list(ids)}):
        found.setdefault(row.pop("id"), []).append(row)
    return found


def with_notes(result: Result, *notes: str | None) -> Result:
    if given := [note for note in notes if note]:
        result["notes"] = given
    return result


def payments_known(run: Run, direction: str) -> bool:
    """Whether any payment of such an invoice is on record. Without one, "unpaid" means nothing."""
    return bool(run.row(
        "SELECT EXISTS (SELECT FROM core.payments p JOIN core.invoices i ON i.id = p.invoice_id "
        "WHERE i.direction = %(direction)s) AS known", {"direction": direction})["known"])
