"""What there is to warn about, as the tools say it to somebody with the roles of a webhook."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ..config.notify import CHECKS, Event
from ..tools.registry import Caller, Registry

#: How far back the tools look, so that a finding is not taken for settled just because time
#: passed, and how old an invoice may be and still be news.
MONTHS = 12
NEWS = timedelta(days=92)

_ARGUMENTS: Mapping[Event, Mapping[str, Any]] = {
    "duplicate_invoice": {"issue": "possible_duplicate", "months_back": MONTHS, "limit": 200},
    "shared_iban": {"issue": "shared_iban", "limit": 200},
}


@dataclass(frozen=True)
class Finding:
    event: Event
    #: Made of ids. A new review date makes it another one.
    name: str
    #: As the tool gave it.
    row: Mapping[str, Any]
    #: Too old to be told for the first time.
    old: bool = False


@dataclass(frozen=True)
class Found:
    event: Event
    findings: tuple[Finding, ...] = ()
    #: Nothing was cut, so what is not here is gone.
    complete: bool = True
    #: Why there is no result.
    error: str | None = None
    #: The roles may not use the tool, or there are no documents.
    not_there: bool = False


def find(registry: Registry, caller: Caller, event: Event, today: date, days: int) -> Found:
    """``days``: how long before a review is due it is reported."""
    arguments = _ARGUMENTS.get(event, {"within_days": days})
    outcome = registry.call(caller, CHECKS[event], arguments)
    if not outcome.ok:
        return Found(event, complete=False, error=outcome.reason or "it failed",
                     not_there=outcome.code == "missing")
    result = json.loads(outcome.content)
    if event == "knowledge_overdue":
        rows = result["documents"]
        findings = [found for row in rows if (found := _document(row, today, days))]
    else:
        rows = result["findings"]
        findings = [Finding(event, row["finding"], row, "invoice_date" in row and (
            date.fromisoformat(row["invoice_date"]) < today - NEWS)) for row in rows]
    # Two rows about one file have one name.
    kept = {finding.name: finding for finding in findings}
    return Found(event, tuple(kept.values()), len(rows) == result["count"])


def _document(row: Mapping[str, Any], today: date, days: int) -> Finding | None:
    if row["document_id"] is None:
        # A line of the register. The audit does not get the name of a file.
        path = hashlib.sha256(f"{row['folder']}/{row['path']}".encode()).hexdigest()[:12]
        return Finding("knowledge_overdue", f"register:{path}", row)
    if row["review_by"] is None or date.fromisoformat(
            row["review_by"]) > today + timedelta(days=days):
        return None  # it lacks something else, which can wait for whoever opens the list
    return Finding("knowledge_overdue", f"document:{row['document_id']}:{row['review_by']}", row)
