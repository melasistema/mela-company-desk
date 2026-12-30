"""What there is to check now, for the desktop app of one person: it raises the notifications of
the computer, and knows which it has shown."""

from __future__ import annotations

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
            "company_id": row.get("company_id"), "document_id": row.get("document_id")}
