"""What there is to check now, for the desktop app of one person: it raises the notifications of
the computer, and knows which it has shown."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from typing import Any

from .. import i18n
from ..agent import calendar
from ..config.loader import Config
from ..config.notify import CHECKS, Desktop, Event
from ..config.schedules import AlertSchedule
from ..tools.registry import Caller, Registry
from .findings import Finding, find
from .message import about, line

_DAYS: int = AlertSchedule.model_fields["knowledge_days"].default


def events(config: Config, registry: Registry, caller: Caller) -> list[Event]:
    """What this person is told about: what the company wants, as far as the roles allow it."""
    wanted = (config.notify.desktop if config.notify else Desktop()).events
    may = {tool.name for tool in registry.tools(caller.roles)}
    return [event for event in wanted if CHECKS[event] in may]


def to_check(config: Config, registry: Registry, caller: Caller) -> dict[str, Any]:
    """Each kind with its findings. `complete`: what is not in it is gone. The app keeps what it
    knows about a kind that is not `ok`."""
    assert config.company
    alert = config.schedules.alert if config.schedules else None
    days = alert.knowledge_days if alert else _DAYS
    today = calendar.today(config.company)
    checks = []
    for event in events(config, registry, caller):
        found = find(registry, caller, event, today, days)
        if found.not_there:
            continue
        checks.append({
            "event": event, "title": i18n.t(caller.language, f"alert.{event}"),
            "ok": found.error is None, "complete": found.complete,
            "findings": [_shown(finding, caller.language)
                         for finding in found.findings if not finding.old]})
    return {"checks": checks}


def _shown(finding: Finding, language: str) -> dict[str, Any]:
    row = finding.row
    return {"finding": finding.name, "title": i18n.t(language, f"alert.one.{finding.event}"),
            "about": about(finding.event, row, language),
            "text": line(finding.event, row, language),
            # In a document it is part of the line.
            "to_do": None if finding.event == "knowledge_overdue" else row["to_do"],
            "company_id": row.get("company_id"), "document_id": row.get("document_id"),
            "facts": _facts(finding)}


def _facts(finding: Finding) -> dict[str, Any]:
    """What the line says, in fields: the app puts it side by side, and compares nothing."""
    row = finding.row
    match finding.event:
        case "duplicate_invoice":
            first, second = row["other_date"], row["invoice_date"]
            return {"company": row["company"], "gross": row["gross"], "currency": row["currency"],
                    # The earlier one is on the left.
                    "invoices": [{"number": row["other_number"], "date": first},
                                 {"number": row["number"], "date": second}],
                    "same_number": _bare(row["other_number"]) == _bare(row["number"]),
                    "days_apart": (date.fromisoformat(second) - date.fromisoformat(first)).days}
        case "shared_iban":
            return {"iban": row["iban"], "companies": _companies(finding.name, row)}
    return {"title": row["title"], "folder": row["folder"], "owner": row.get("owner"),
            "what": row["to_do"]}


def _bare(number: str) -> str:
    """As `invoice_checks` compares it: FT-12 is FT 12."""
    return re.sub(r"\W", "", number).upper()


def _companies(name: str, row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each with its id, which the name of the finding has in the same order. The tool gives the
    names of the others in one text: if one of them has a comma of its own, it stays one text,
    without an id."""
    first, *ids = map(int, name.removeprefix("iban:").split("-"))
    others = row["other_companies"]
    names = [others] if len(ids) == 1 else others.split(", ")
    rest = [{"company_id": id, "company": one} for id, one in zip(ids, names, strict=True)
            ] if len(names) == len(ids) else [{"company_id": None, "company": others}]
    return [{"company_id": first, "company": row["company"]}, *rest]
