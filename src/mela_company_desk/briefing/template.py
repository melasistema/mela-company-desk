"""The text of the briefing as code writes it: always right, and there without any model."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from .. import i18n
from ..alerts.message import plain
from .facts import WINDOW, Section

#: Companies named in a paragraph. The list under it has more.
_NAMED = 3


def title(section: Section, language: str) -> str:
    return i18n.t(language, f"briefing.{section.name}")


def paragraph(section: Section, language: str) -> str:
    def t(key: str, **values: object) -> str:
        return i18n.t(language, f"briefing.{key}", **values)

    def money(value: str) -> str:
        return i18n.money(Decimal(value), language)

    def count(n: int, noun: str) -> str:
        return i18n.count(language, n, noun)

    result, said = section.result, []
    match section.name:
        case "spend":
            days = {"start": result["period"]["start_date"], "end": result["period"]["end_date"]}
            for total in result["totals"]:
                top = [f"{row['company']} {money(row['net'])}" + (
                           f" ({i18n.number(Decimal(row['share_pct']), language)}%)"
                           if row["share_pct"] else "")
                       for row in _of(section.rows, total["currency"])]
                said.append(t(
                    "spend_text", amount=money(total["net"]), currency=total["currency"],
                    suppliers=count(total["companies"], "supplier"), top="; ".join(top), **days))
            return " ".join(said) or t("spend_none", **days)
        case "trend":
            now = result["periods"][0]
            for total in result["all_suppliers"]:
                current, before = total["periods"]
                pct, change = current.get("change_pct"), Decimal(current["change"])
                key = "text" if not pct or not change else "more" if change > 0 else "less"
                said.append(t(
                    f"trend_{key}", start=now["start_date"], end=now["end_date"],
                    amount=money(current["net"]), currency=total["currency"], months=WINDOW,
                    before=money(before["net"]),
                    **({} if key == "text" else {
                        "pct": i18n.number(abs(Decimal(pct)), language)})))
                said.append(t("trend_moves", moves="; ".join(
                    f"{row['company']} {money(row['periods'][0]['net'])}"
                    + _signed(row["periods"][0].get("change_pct"), language)
                    for row in _of(section.rows, total["currency"]))))
            return " ".join(said) or t("spend_none", start=result["periods"][-1]["start_date"],
                                       end=now["end_date"])
        case "receivables":
            for total in result["totals"]:
                said.append(t(
                    "receivables_text", date=result["as_of"], currency=total["currency"],
                    customers=count(total["customers"], "customer"),
                    amount=money(total["outstanding"])))
                if Decimal(total["days_over_90"]):
                    said.append(t("receivables_late", late=money(total["days_over_90"]),
                                  currency=total["currency"]))
                said.append(t("receivables_top", top="; ".join(t(
                    "receivables_line", company=row["company"], amount=money(row["outstanding"]),
                    invoices=count(row["invoices"], "invoice"),
                    days=count(row["most_days_overdue"], "day"))
                    for row in _of(section.rows, total["currency"]))))
            return " ".join(said) or t("receivables_none", date=result["as_of"])
    items = ", ".join(f"{i18n.t(language, f'value.{issue}')} ({i18n.number(n, language)})"
                      for issue, n in result["by_issue"].items())
    said.append(t("checks_text", items=items) if items else t("checks_none"))
    if waiting := result.get("matches_to_confirm"):
        said.append(t("matches", count=i18n.number(waiting, language)))
    return " ".join(said)


def _of(rows: Sequence[Mapping[str, Any]], currency: str) -> list[Mapping[str, Any]]:
    return [row for row in rows if row["currency"] == currency][:_NAMED]


def _signed(pct: str | None, language: str) -> str:
    if pct is None:
        return ""
    value = Decimal(pct)
    return f" ({'+' if value > 0 else ''}{i18n.number(value, language)}%)"


def message(content: Mapping[str, Any], company: str, as_of: str, language: str) -> str:
    """All of it as plain text, for a chat or a terminal."""
    def t(key: str, **values: object) -> str:
        return i18n.t(language, f"briefing.{key}", **values)

    parts = [t("head", company=plain(company), date=as_of)]
    parts += [f"{one['title']}: {plain(one['text'])}" for one in content["sections"]]
    parts.append("\n".join([f"{t('to_do')}:", *(
        f"• [{i18n.t(language, f'severity.{one["severity"]}')}] "
        f"{plain(one['title'])}\n  {plain(one['text'])} {plain(one['to_do'])}"
        for one in content["actions"])] if content["actions"] else [t("no_actions")]))
    if content["more"]:
        parts.append(t("more"))
    return "\n\n".join(parts + [plain(note) for note in content["notes"]])
