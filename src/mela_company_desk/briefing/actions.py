"""What to do, the most urgent first. Rules rank it, and no model."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from .. import i18n
from .facts import Section

#: More than this is a list, and no briefing.
MOST = 10

SEVERITIES = ("critical", "high", "medium", "low")
_OF_ISSUE = {
    "possible_duplicate": "critical", "shared_iban": "critical", "above_order": "high",
    "without_order": "low", "double_record": "low"}
#: Days overdue. Less than the second is nothing for a briefing.
_LONG, _LATE = 90, 30


def build(sections: Sequence[Section], language: str,
          currency: str) -> tuple[list[dict[str, Any]], bool]:
    """The first ones, and whether there are more. ``currency``: the company's own, which comes
    first. Amounts in different currencies are not compared."""
    found: list[tuple[int, bool, Decimal, dict[str, Any]]] = []

    def add(severity: str, title: str, text: str, to_do: str, row: Mapping[str, Any],
            amount: object = 0) -> None:
        found.append((SEVERITIES.index(severity), row.get("currency", currency) != currency,
                      -Decimal(str(amount)), {
                          "severity": severity, "title": title, "text": text, "to_do": to_do,
                          "company_id": row.get("company_id")}))

    def t(key: str, **values: object) -> str:
        return i18n.t(language, f"briefing.{key}", **values)

    def money(value: str) -> str:
        return i18n.money(Decimal(value), language)

    complete = True
    for section in sections:
        if section.name == "receivables":
            for row in section.rows:
                days = row["most_days_overdue"]
                if days <= _LATE:
                    continue
                long = days > _LONG
                add("high" if long else "medium", f"{t('do.overdue')}: {row['company']}", t(
                    "line.overdue", amount=money(row["outstanding"]), currency=row["currency"],
                    invoices=i18n.count(language, row["invoices"], "invoice"),
                    date=row["oldest_due_date"], days=i18n.count(language, days, "day")),
                    t("advice.overdue_long" if long else "advice.overdue"), row,
                    row["outstanding"])
        elif section.name in ("invoices", "companies"):
            for row in section.rows:
                issue = row["issue"]
                who = row["company"]
                if issue == "shared_iban":
                    who += f", {row['other_companies']}"
                add(_OF_ISSUE[issue], f"{i18n.t(language, f'value.{issue}')}: {who}",
                    _line(row, t, money), row["to_do"], row,
                    row.get("over_by") or row.get("gross") or 0)
            if waiting := section.result.get("matches_to_confirm"):
                add("low", t("do.matches"), t("matches", count=i18n.number(waiting, language)),
                    t("advice.matches"), {})
        else:
            continue
        complete &= section.complete
    # The sort is stable: what is equal stays as the tools ranked it.
    found.sort(key=lambda one: one[:3])
    return [one for *_, one in found[:MOST]], len(found) > MOST or not complete


def _line(row: Mapping[str, Any], t: Any, money: Any) -> str:
    match row["issue"]:
        case "possible_duplicate":
            text = t("line.duplicate", number=row["number"], date=row["invoice_date"],
                     other=row["other_number"], other_date=row["other_date"],
                     gross=money(row["gross"]), currency=row["currency"])
        case "above_order":
            text = t("line.above_order", order=row["purchase_order"],
                     billed=money(row["billed_net"]), total=money(row["order_net"]),
                     over=money(row["over_by"]), currency=row["currency"])
        case "without_order":
            text = t("line.without_order", number=row["number"], date=row["invoice_date"],
                     net=money(row["net"]), currency=row["currency"])
        case "shared_iban":
            text = t("line.shared_iban", iban=row["iban"])
        case _:
            text = t("line.double_record", system=row["system"], records=row["records"])
    return str(text)
