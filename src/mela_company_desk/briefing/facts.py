"""What the briefing is about: a few fixed calls of the tools that everybody uses."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from .. import i18n
from ..db.settings import DatabaseError
from ..tools.registry import Caller, Registry

type Name = Literal["spend", "trend", "receivables", "invoices", "companies"]

YEAR = 12
#: Months of each of the two periods that are compared.
WINDOW = 3
CHECKED = 3
_TOP = 5
#: Rows of each list that stay under its text. The buttons have the whole lists.
_KEPT = 20

#: Section → the tool, what it is asked, and where its rows are.
_CALLS: Mapping[Name, tuple[str, Mapping[str, object], str]] = {
    "spend": ("top_suppliers", {"months_back": YEAR, "limit": _TOP}, "companies"),
    "trend": ("spend_trend", {"window_months": WINDOW, "limit": _TOP}, "suppliers"),
    "receivables": ("overdue_receivables", {"limit": 100, "invoices_per_customer": 0},
                    "customers"),
    "invoices": ("invoice_checks", {"months_back": CHECKED, "limit": 200}, "findings"),
    "companies": ("company_checks", {"limit": 200}, "findings"),
}
#: Whoever may not use one of these may not read a briefing that has it.
TOOLS = tuple(tool for tool, _, _ in _CALLS.values())


@dataclass(frozen=True)
class Section:
    name: Name
    tool: str
    #: As the tool gave it: amounts are text.
    result: Mapping[str, Any]
    #: `columns` and `rows`, for people. None: the list is empty.
    table: Mapping[str, Any] | None
    #: What has to be known about that list.
    notes: list[str]

    @property
    def rows(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.result[_CALLS[self.name][2]]
        return found

    @property
    def complete(self) -> bool:
        """Nothing was left out of its rows, so what is not in them is not there."""
        if self.name == "receivables":
            there = sum(int(row["customers"]) for row in self.result["totals"])
        else:
            there = int(self.result.get("count", len(self.rows)))
        return len(self.rows) == there


def collect(registry: Registry, caller: Caller) -> list[Section]:
    """A tool that this company does not have, or that knows nothing without payments, is left
    out. One that fails ends it: half a briefing would look like good news."""
    found = []
    for name, (tool, arguments, _) in _CALLS.items():
        outcome = registry.call(caller, tool, arguments)
        if outcome.code in ("missing", "no_payments"):
            continue
        if not outcome.ok:
            raise DatabaseError(f"{tool}: {outcome.reason}")
        result, table, notes = json.loads(outcome.content), None, []
        if outcome.table:
            rows = outcome.table.rows
            rows = result[rows] if isinstance(rows, str) else rows
            # What to do about each stands above the lists already.
            table = {"columns": [c for c in outcome.table.columns if c["name"] != "to_do"],
                     "rows": rows[:_KEPT]}
            notes = result.get("notes", [])
            if len(rows) > _KEPT:
                cut = {i18n.t(caller.language, "note.more_rows", shown=shown)
                       for shown in (_KEPT, len(rows))}
                notes = [i18n.t(caller.language, "note.more_rows", shown=_KEPT),
                         *(note for note in notes if note not in cut)]
        found.append(Section(name, tool, result, table, notes))
    if not found:
        raise DatabaseError("this company has none of the tools that a briefing is made of")
    return found


def figures(sections: Sequence[Section]) -> list[dict[str, Any]]:
    """The totals above the text, as the tools gave them, with one entry for each currency.
    The desktop app words them."""
    found = []
    for section in sections:
        result = section.result
        match section.name:
            case "spend":
                found.append({"name": section.name, "months": YEAR, "totals": [
                    {"currency": total["currency"], "amount": total["net"],
                     "companies": total["companies"]} for total in result["totals"]]})
            case "trend":
                totals = []
                for total in result["all_suppliers"]:
                    now, before = total["periods"]
                    totals.append({"currency": total["currency"], "amount": now["net"],
                                   "before": before["net"], "change_pct": now.get("change_pct")})
                found.append({"name": section.name, "months": WINDOW, "totals": [
                    # A currency that only the months before have.
                    total for total in totals if Decimal(total["amount"])]})
            case "receivables":
                found.append({"name": section.name, "totals": [
                    {"currency": total["currency"], "amount": total["outstanding"],
                     "companies": total["customers"],
                     # Of a list that was cut, the oldest is not known.
                     "oldest": max(row["most_days_overdue"] for row in section.rows
                                   if row["currency"] == total["currency"])
                     if section.complete else None} for total in result["totals"]]})
    return found
