"""Single invoices, and what customers still owe."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from ..metrics.views import OPEN_INVOICES
from .common import company, payments_known, with_notes
from .registry import Args, Result, Run, Tool, ToolError


class LatestInvoices(Args):
    company_id: int = Field(ge=1, le=2**63 - 1, description="The id from find_company.")
    direction: Literal["received", "issued"] = Field(
        "received", description="received: from this supplier. issued: ours to this customer.")
    limit: int = Field(1, ge=1, le=20)


def _latest(run: Run, args: LatestInvoices) -> Result:
    found = company(run, args.company_id)
    rows = run.rows("""
        SELECT i.number, i.doc_type, i.invoice_date, i.due_date, i.net, i.vat, i.gross,
            i.currency, i.cost_center, o.number AS purchase_order, p.paid,
            i.gross - p.paid AS outstanding, p.last_payment, p.other_currency,
            CURRENT_DATE - i.due_date AS days_overdue,
            EXISTS (SELECT FROM core.match_suggestion_invoices m
                    WHERE m.invoice_id = i.id) AS unconfirmed
        FROM core.invoices i
        LEFT JOIN core.purchase_orders o ON o.id = i.purchase_order_id
        CROSS JOIN LATERAL (
            SELECT coalesce(sum(p.amount) FILTER (WHERE p.currency = i.currency), 0) AS paid,
                max(p.paid_on) AS last_payment,
                coalesce(bool_or(p.currency <> i.currency), false) AS other_currency
            FROM core.payments p WHERE p.invoice_id = i.id) p
        WHERE i.company_id = %(id)s AND i.direction = %(direction)s
        ORDER BY i.invoice_date DESC, i.id DESC LIMIT %(limit)s""",
        {"id": args.company_id, "direction": args.direction,
         "limit": min(args.limit, run.max_rows)})
    known = payments_known(run, args.direction)
    unconfirmed = any(row["unconfirmed"] for row in rows)
    other = any(row.pop("other_currency") for row in rows)
    for row in rows:
        if not known:
            del row["paid"], row["outstanding"], row["last_payment"]
        if not row["unconfirmed"]:
            del row["unconfirmed"]
        _stands(row, run.person)
    return with_notes(
        {"company": found, "direction": args.direction, "invoices": rows},
        run.text("note.unconfirmed") if unconfirmed else None,
        run.text("note.same_company") if "may_be_same_as" in found else None,
        run.text("note.other_currency") if other else None,
        None if known or not rows else run.text("note.no_payments"))


def _stands(row: Result, person: bool) -> None:
    """For a list that people read: how it stands with this invoice, in a word, and how late it is
    while something is open. A model reads the amounts."""
    days = row.pop("days_overdue")
    if not person:
        return
    credit = row["doc_type"] == "credit_note"
    if credit:
        row["payment"] = "credit_note"
        # Nobody owes what is open of it, and in the column of what is owed it would look so.
        if "outstanding" in row:
            row["outstanding"] = None
    elif "outstanding" in row:
        row["payment"] = "unpaid" if row["outstanding"] > 0 else "paid"
    row["days_overdue"] = days if row.get("payment") == "unpaid" else None


class Overdue(Args):
    company_id: int | None = Field(None, ge=1, le=2**63 - 1, description=(
        "One customer, by the id from find_company. Leave out for all."))
    min_days_overdue: int = Field(1, ge=1, le=3650, description="Late by at least this many days.")
    limit: int = Field(20, ge=1, le=100, description="How many customers, the largest debt first.")
    invoices_per_customer: int = Field(3, ge=0, le=20, description=(
        "How many invoices to list for each customer, the oldest first."))


_AGES = """
    coalesce(sum(outstanding) FILTER (WHERE days_overdue <= 30), 0) AS days_1_30,
    coalesce(sum(outstanding) FILTER (WHERE days_overdue BETWEEN 31 AND 60), 0) AS days_31_60,
    coalesce(sum(outstanding) FILTER (WHERE days_overdue BETWEEN 61 AND 90), 0) AS days_61_90,
    coalesce(sum(outstanding) FILTER (WHERE days_overdue > 90), 0) AS days_over_90"""
_SUMS = f"""
    sum(outstanding) AS outstanding, count(*) AS invoices, min(due_date) AS oldest_due_date,
    max(days_overdue) AS most_days_overdue, {_AGES},
    count(*) FILTER (WHERE unconfirmed) AS unconfirmed_invoices,
    coalesce(sum(outstanding) FILTER (WHERE unconfirmed), 0) AS unconfirmed_outstanding,
    bool_or(paid_in_other_currency) AS other_currency"""


def _overdue(run: Run, args: Overdue) -> Result:
    found = None if args.company_id is None else company(run, args.company_id)
    if not payments_known(run, "issued"):
        raise ToolError("no payments from customers are on record, so what is overdue cannot be "
                        "told; every invoice would look unpaid", "no_payments")
    assert run.config.company
    params = {"id": args.company_id, "days": args.min_days_overdue,
              "limit": min(args.limit, run.max_rows), "each": args.invoices_per_customer,
              "own": run.config.company.currency}
    ours = f"""core.{OPEN_INVOICES} WHERE direction = 'issued'
        AND (%(id)s::bigint IS NULL OR company_id = %(id)s)"""
    late = f"{ours} AND doc_type = 'invoice' AND days_overdue >= %(days)s"

    totals = run.rows(f"""
        SELECT currency, count(DISTINCT company_id) AS customers, {_SUMS} FROM {late}
        GROUP BY currency ORDER BY currency <> %(own)s, currency""", params)
    customers = run.rows(f"""
        SELECT company_id, company, currency, {_SUMS} FROM {late}
        GROUP BY company_id, company, currency
        ORDER BY currency <> %(own)s, currency, outstanding DESC, company_id
        LIMIT %(limit)s""", params)
    listed: dict[tuple[int, str], list[Result]] = {}
    for row in run.rows(f"""
            SELECT * FROM (
                SELECT company_id, currency, number, invoice_date, due_date, days_overdue, gross,
                    paid, outstanding, row_number() OVER (PARTITION BY company_id, currency
                        ORDER BY due_date, invoice_date, id) AS place
                FROM {late}) i
            WHERE place <= %(each)s AND company_id = ANY(%(shown)s) ORDER BY place""",
            {**params, "shown": [c["company_id"] for c in customers]}):
        del row["place"]
        listed.setdefault((row.pop("company_id"), row.pop("currency")), []).append(row)
    credit = {(row["company_id"], row["currency"]): row["amount"] for row in run.rows(f"""
        SELECT company_id, currency, -sum(outstanding) AS amount FROM {ours}
            AND doc_type = 'credit_note' GROUP BY company_id, currency""", params)}
    undated = run.rows(f"""
        SELECT currency, count(*) AS invoices, sum(outstanding) AS outstanding FROM {ours}
            AND doc_type = 'invoice' AND due_date IS NULL
        GROUP BY currency ORDER BY currency""", params)

    for customer in customers:
        key = customer["company_id"], customer["currency"]
        if key in credit:
            customer["open_credit_notes"] = credit[key]
        if args.invoices_per_customer:
            customer["oldest_invoices"] = listed.get(key, [])
    unconfirmed = any(row["unconfirmed_invoices"] for row in totals)
    other = any(row["other_currency"] for row in totals)
    for row in (*totals, *customers):
        del row["other_currency"]
        if not row["unconfirmed_invoices"]:
            del row["unconfirmed_invoices"], row["unconfirmed_outstanding"]
    result: Result = {"as_of": run.row("SELECT CURRENT_DATE AS today")["today"],
                      "min_days_overdue": args.min_days_overdue,
                      "totals": totals, "customers": customers}
    if found:
        result = {"company": found, **result}
    if undated:
        result["without_due_date"] = undated
    return with_notes(
        result,
        run.text("note.unconfirmed") if unconfirmed else None,
        run.text("note.same_company") if "may_be_same_as" in (found or {}) else None,
        run.text("note.other_currency") if other else None,
        run.text("note.credit_notes")
        if any("open_credit_notes" in c for c in customers) else None,
        run.text("note.no_due_date") if undated else None,
        None if totals else run.text("note.no_overdue"))


TOOLS: tuple[Tool[Any], ...] = (
    Tool("latest_invoices", """
        The most recent invoices and credit notes with one company, newest first, with number,
        dates, amounts and what is paid. Use it for 'the latest invoice from supplier X'. The
        amounts of a credit note are positive; doc_type tells which it is.""",
         LatestInvoices, _latest, table="invoices", company="company_id"),
    Tool("overdue_receivables", """
        What customers owe us past the due date: for each customer and in total, how much, since
        when, split by age, and the oldest invoices. Amounts include VAT, less what was paid.
        open_credit_notes and without_due_date are not part of these amounts.""",
         Overdue, _overdue, views=(OPEN_INVOICES,), table="customers", company="company_id"),
)
