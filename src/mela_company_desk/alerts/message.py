"""The words of a message. Plain text, which every chat shows as it is."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from .. import i18n
from ..config.notify import Event
from .findings import Finding

#: Of one kind. The rest is counted.
MOST = 10


def text(language: str, company: str, today: str, news: Sequence[tuple[Finding, bool]],
         gone: Mapping[Event, int], notes: Sequence[str]) -> str:
    """``news``: each finding, and whether it was sent before."""
    def t(key: str, **values: object) -> str:
        return i18n.t(language, key, **values)

    parts = [t("alert.head", company=plain(company), date=today)]
    events = list(dict.fromkeys(finding.event for finding, _ in news))
    for event in events:
        of = [(finding, again) for finding, again in news if finding.event == event]
        lines = [f"{t(f'alert.{event}')}: {len(of)}"]
        for finding, again in of[:MOST]:
            mark = t("alert.again" if again else "alert.new")
            lines.append(f"• [{mark}] {line(finding.event, _harmless(finding.row), language)}")
        if len(of) > MOST:
            lines.append(t("alert.more", count=len(of) - MOST))
        # The same for all of a kind, so once is enough.
        if advice := list(dict.fromkeys(str(f.row["to_do"]) for f, _ in of[:MOST]
                                        if f.event != "knowledge_overdue")):
            lines += [plain(sentence) for sentence in advice]
        parts.append("\n".join(lines))
    if gone:
        parts.append(t("alert.gone", kinds=", ".join(
            f"{t(f'alert.{event}')} ({count})" for event, count in gone.items())))
    if any(finding.event != "knowledge_overdue" for finding, _ in news):
        parts.append(t("note.leads"))
    parts += notes
    return "\n\n".join(parts)


def _harmless(row: Mapping[str, Any]) -> Mapping[str, Any]:
    return {key: plain(value) if isinstance(value, str) else value for key, value in row.items()}


def line(event: Event, row: Mapping[str, Any], language: str) -> str:
    """One finding in a line."""
    match event:
        case "duplicate_invoice":
            return i18n.t(
                language, "alert.duplicate_line", company=row["company"], number=row["number"],
                date=row["invoice_date"], other=row["other_number"], other_date=row["other_date"],
                gross=i18n.money(Decimal(row["gross"]), language), currency=row["currency"])
        case "shared_iban":
            return i18n.t(language, "alert.iban_line", iban=row["iban"], companies=", ".join(
                [str(row["company"]), str(row["other_companies"])]))
    owner = f" ({row['owner']})" if row.get("owner") else ""
    return f"{row['folder']}: {row['title']}{owner}. {row['to_do']}"


def about(event: Event, row: Mapping[str, Any], language: str) -> str:
    """Whom it is about, and how much: what stands under its title in the desktop app."""
    match event:
        case "duplicate_invoice":
            return (f"{row['company']}, {i18n.money(Decimal(row['gross']), language)} "
                    f"{row['currency']}")
        case "shared_iban":
            return f"{row['company']}, {row['other_companies']}"
    return str(row["title"])


def plain(text: str) -> str:
    """A name from the data as it is, but on one line and without what a chat acts on: a mention
    such as <!channel> or @all, a link, or a picture."""
    text = " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())
    text = text.translate({ord("<"): "‹", ord(">"): "›", ord("@"): "＠", ord("`"): "'"})
    text = re.sub(r"\]\s*(?=[(\[:])", "] ", text)
    return re.sub(r":\s*//", ": / /", text)
