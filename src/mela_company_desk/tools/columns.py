"""What the columns of a list are and are called, for whoever shows it to a person."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .. import i18n
from ..config.tools import DeclaredTool

#: Columns that warn about a row, and what is said if any row of the list has one set. Where none
#: does, the column is left out.
WARNINGS = {
    "unconfirmed": "note.unconfirmed",
    "paid_in_other_currency": "note.other_currency",
    "may_be_double": "note.same_company",
}


def kinds_of(rows: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Column → what it holds: text, number, integer, date, time, boolean, company or document.
    In the order of the tool, also where the first row lacks a value."""
    found: dict[str, str] = {}
    for row in rows:
        for name, value in row.items():
            if value is not None and not isinstance(value, list | dict):
                found.setdefault(name, _kind(value))
    return with_ids({name: found[name] for row in rows for name in row if name in found})


def _kind(value: object) -> str:
    match value:
        case bool():
            return "boolean"
        case int():
            return "integer"
        case Decimal() | float():
            return "number"
        case datetime():
            return "time"
        case date():
            return "date"
    return "text"


def with_ids(kinds: Mapping[str, str]) -> dict[str, str]:
    """The id of a company or a document is there to open it, and not to be read."""
    ids = {"company_id": "company", "document_id": "document"}
    return {name: ids.get(name, kind) for name, kind in kinds.items()}


def headings(kinds: Mapping[str, str], declared: DeclaredTool | None,
             language: str) -> list[dict[str, Any]]:
    own = declared.columns if declared else {}
    return [{"name": name, "type": kind,
             "title": said(own[name], language) if name in own else i18n.column(language, name)}
            for name, kind in kinds.items()]


def said(texts: Mapping[str, str], language: str) -> str:
    """A question can be in a language that the company did not write its texts in."""
    return texts.get(language) or next(iter(texts.values()))


def silent(kinds: Mapping[str, str], rows: Iterable[Mapping[str, Any]]) -> Collection[str]:
    """The columns that would warn, and have nothing to warn about."""
    raised = {name for row in rows for name in WARNINGS if row.get(name) is True}
    return {name for name in WARNINGS if kinds.get(name) == "boolean"} - raised
