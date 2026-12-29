"""What a person should look at: invoices that came twice or do not fit their order, and companies
that share a bank account or are in one system twice.

Each finding is a lead and no proof. It has a name made of ids, such as ``invoices:12-34``, by
which a person can say that it is fine; it is then left out. The alert uses these tools too, so
that nobody is warned about something the lists do not show.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import Field

from ..identity import normalize
from ..identity.resolve import COMMON
from .common import payments_known, with_notes
from .registry import Args, Result, Run, Tool

#: Two invoices with the same amounts are further apart than this if they are, say, a monthly
#: fee. Measured on two years of the demo company: 31 days gave 38 pairs, and 10 gave the one
#: that was planted.
_CLOSE = 10

type InvoiceIssue = Literal["possible_duplicate", "above_order", "without_order"]
type CompanyIssue = Literal["shared_iban", "double_record"]


class InvoiceChecks(Args):
    issue: InvoiceIssue | None = Field(None, description=(
        "possible_duplicate: the same supplier and amounts twice. above_order: billed more than "
        "the purchase order. without_order: no purchase order. Leave out for all."))
    months_back: int = Field(3, ge=1, le=24, description="Invoices of the last N months.")
    limit: int = Field(50, ge=1, le=200)


# An invoice that waits in `identity review` may be one that another system has too, and not one
# that came twice. It is left out until a person has said so.
_COUNTED = """
    SELECT i.id, i.company_id, c.name AS company, i.doc_type, i.number, i.invoice_date, i.source,
        i.net, i.gross, i.currency, i.purchase_order_id
    FROM core.invoices i JOIN core.companies c ON c.id = i.company_id
    WHERE i.direction = 'received' AND NOT EXISTS (
        SELECT FROM core.match_suggestion_invoices m WHERE m.invoice_id = i.id)"""

_DUPLICATES = f"""
    WITH counted AS MATERIALIZED ({_COUNTED}),
    bills AS (SELECT * FROM counted WHERE doc_type = 'invoice' AND gross > 0),
    pairs AS (
        SELECT b.*, a.id AS other_id, a.number AS other_number, a.invoice_date AS other_date,
            b.invoice_date - a.invoice_date <= {_CLOSE} AS close,
            upper(regexp_replace(a.number, '\\W', '', 'g'))
                = upper(regexp_replace(b.number, '\\W', '', 'g')) AS same_number
        FROM bills b JOIN bills a USING (company_id, currency, net, gross)
        WHERE (a.invoice_date, a.id) < (b.invoice_date, b.id)
          AND b.invoice_date >= (CURRENT_DATE - make_interval(months => %(months)s))::date
          AND a.invoice_date >= b.invoice_date - 366)
    SELECT p.*, paid.a AND paid.b AS both_paid
    FROM pairs p
    CROSS JOIN LATERAL (SELECT
        coalesce((SELECT sum(amount) FROM core.payments WHERE invoice_id = p.id
                  AND currency = p.currency), 0) >= p.gross AS b,
        coalesce((SELECT sum(amount) FROM core.payments WHERE invoice_id = p.other_id
                  AND currency = p.currency), 0) >= p.gross AS a) paid
    WHERE (
        -- A number is used again in another year.
        p.same_number AND extract(year FROM p.other_date) = extract(year FROM p.invoice_date)
        -- An amount that comes every week is no mistake.
        OR p.close AND NOT EXISTS (
            SELECT FROM bills c WHERE (c.company_id, c.currency, c.net, c.gross)
                    = (p.company_id, p.currency, p.net, p.gross)
                AND c.id NOT IN (p.id, p.other_id)
                AND c.invoice_date BETWEEN p.other_date - {_CLOSE} AND p.invoice_date + {_CLOSE}))
      AND NOT EXISTS (
        SELECT FROM counted n WHERE n.doc_type = 'credit_note'
            AND (n.company_id, n.currency, n.gross) = (p.company_id, p.currency, p.gross)
            AND n.invoice_date >= p.other_date)
    ORDER BY p.invoice_date DESC, p.id DESC, p.other_id DESC"""

# A difference below one is a matter of rounding. An order without a total is a frame for others.
_ABOVE = f"""
    WITH billed AS (
        SELECT purchase_order_id AS id, max(company_id) AS company_id, max(company) AS company,
            count(*) AS invoices, max(invoice_date) AS invoice_date,
            string_agg(number, ', ' ORDER BY invoice_date, id) AS number,
            sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END) AS net, currency
        FROM ({_COUNTED}) i
        WHERE purchase_order_id IS NOT NULL AND id <> ALL(%(twice)s)
        GROUP BY purchase_order_id, currency)
    SELECT b.id, b.company_id, b.company, b.invoices, b.number, b.invoice_date, b.currency,
        o.number AS purchase_order, o.total_net AS order_net, b.net AS billed_net,
        b.net - o.total_net AS over_by
    FROM billed b JOIN core.purchase_orders o ON o.id = b.id AND o.currency = b.currency
    WHERE o.total_net > 0 AND b.net - o.total_net >= 1
      AND b.invoice_date >= (CURRENT_DATE - make_interval(months => %(months)s))::date
    ORDER BY b.net - o.total_net DESC, b.id"""

# Only where an order is usual: for a supplier who has invoices with one, and in a system that
# says which order an invoice is for.
_WITHOUT = f"""
    WITH ordered AS (SELECT DISTINCT company_id, source FROM core.invoices
                     WHERE direction = 'received' AND purchase_order_id IS NOT NULL)
    SELECT i.* FROM ({_COUNTED}) i
    WHERE doc_type = 'invoice' AND purchase_order_id IS NULL
      AND company_id IN (SELECT company_id FROM ordered)
      AND source IN (SELECT source FROM ordered)
      AND invoice_date >= (CURRENT_DATE - make_interval(months => %(months)s))::date
    ORDER BY net DESC, id"""


def _invoices(run: Run, args: InvoiceChecks) -> Result:
    params: dict[str, Any] = {"months": args.months_back}
    known = payments_known(run, "received")
    fine, found = _Fine(run), []
    twice: list[int] = []
    # Also looked for if only orders are asked for: what came twice is not billed too high.
    for row in run.rows(_DUPLICATES, params):
        name = f"invoices:{row['other_id']}-{row['id']}"
        # One that a person accepted does count for its order.
        if not fine.has(name):
            twice.append(row["id"])
            found.append({
                "issue": "possible_duplicate", **_bill(row),
                "other_number": row["other_number"], "other_date": row["other_date"],
                "to_do": run.text("check.both_paid" if known and row["both_paid"]
                                  else "check.possible_duplicate"), "finding": name})
    if args.issue in (None, "above_order"):
        for row in run.rows(_ABOVE, params | {"twice": twice}):
            # With another invoice on the order it has to be looked at again.
            name = f"order:{row['id']}-{row['invoices']}"
            if not fine.has(name):
                found.append({
                    "issue": "above_order", "company_id": row["company_id"],
                    "company": row["company"], "number": row["number"],
                    "invoice_date": row["invoice_date"], "currency": row["currency"],
                    "purchase_order": row["purchase_order"], "order_net": row["order_net"],
                    "billed_net": row["billed_net"], "over_by": row["over_by"],
                    "to_do": run.text("check.above_order"), "finding": name})
    if args.issue in (None, "without_order"):
        for row in run.rows(_WITHOUT, params):
            name = f"invoice:{row['id']}"
            if not fine.has(name) and row["id"] not in twice:
                found.append({"issue": "without_order", **_bill(row),
                              "to_do": run.text("check.without_order"), "finding": name})
    since = run.row("SELECT (CURRENT_DATE - make_interval(months => %(months)s))::date AS "
                    "start_date, CURRENT_DATE AS end_date", params)
    return _result(run, {"period": since}, [
        row for row in found if args.issue in (None, row["issue"])], args.limit, fine)


def _bill(row: Result) -> Result:
    return {name: row[name] for name in (
        "company_id", "company", "number", "invoice_date", "net", "gross", "currency")}


class CompanyChecks(Args):
    issue: CompanyIssue | None = Field(None, description=(
        "shared_iban: different companies with one bank account. double_record: one company that "
        "a system has twice. Leave out for both."))
    limit: int = Field(50, ge=1, le=200)


_SHARED = """
    SELECT s.iban, c.id, c.name AS company FROM (
        SELECT DISTINCT iban, company_id FROM core.company_source_ids WHERE iban IN (
            SELECT iban FROM core.company_source_ids WHERE iban IS NOT NULL
            GROUP BY iban HAVING count(DISTINCT company_id) BETWEEN 2 AND %(common)s)) s
    JOIN core.companies c ON c.id = s.company_id ORDER BY s.iban, c.id"""

_WAITING = """
    SELECT DISTINCT a.company_id AS a, b.company_id AS b FROM core.match_suggestions s
    JOIN core.company_source_ids a ON (a.source, a.entity, a.source_id)
        = (s.source_a, s.entity_a, s.source_id_a)
    JOIN core.company_source_ids b ON (b.source, b.entity, b.source_id)
        = (s.source_b, s.entity_b, s.source_id_b)
    WHERE a.company_id <> b.company_id"""

_TWICE = """
    SELECT s.company_id, c.name AS company, s.source, s.entity, count(*) AS times,
        string_agg(s.source_id, ', ' ORDER BY s.source_id) AS records
    FROM core.company_source_ids s JOIN core.companies c ON c.id = s.company_id
    GROUP BY s.company_id, c.name, s.source, s.entity HAVING count(*) > 1
    ORDER BY count(*) DESC, lower(c.name), s.company_id, s.source, s.entity"""


def _companies(run: Run, args: CompanyChecks) -> Result:
    fine, found = _Fine(run), []
    if args.issue in (None, "shared_iban"):
        for iban, companies in _shared(run).items():
            name = "iban:" + "-".join(str(row["id"]) for row in companies)
            if not fine.has(name):
                found.append({
                    "issue": "shared_iban", "company_id": companies[0]["id"],
                    "company": companies[0]["company"],
                    "other_companies": ", ".join(row["company"] for row in companies[1:]),
                    "iban": f"{iban[:2]}…{iban[-4:]}", "to_do": run.text("check.shared_iban"),
                    "finding": name})
    if args.issue in (None, "double_record"):
        for row in run.rows(_TWICE):
            name = f"records:{row['company_id']}-{row['source']}-{row['entity']}-{row['times']}"
            if not fine.has(name):
                found.append({
                    "issue": "double_record", "company_id": row["company_id"],
                    "company": row["company"], "system": row["source"],
                    "records": row["records"], "to_do": run.text("check.double_record"),
                    "finding": name})
    about: Result = {}
    if args.issue is None and (waiting := run.row(
            "SELECT count(*) AS n FROM core.match_suggestions")["n"]):
        about["matches_to_confirm"] = waiting
    return _result(run, about, found, args.limit, fine)


def _shared(run: Run) -> dict[str, list[Result]]:
    """IBAN → the companies that have it. Two that a person is still asked about count as one if
    their names are alike. With other names they stay apart: a new record without a VAT number
    and with the account of somebody else is what a fraud looks like."""
    accounts: dict[str, list[Result]] = defaultdict(list)
    for row in run.rows(_SHARED, {"common": COMMON}):
        accounts[row["iban"]].append(row)
    waiting = {frozenset((row["a"], row["b"])) for row in run.rows(_WAITING)} if accounts else set()

    def same(a: Result, b: Result) -> bool:
        return frozenset((a["id"], b["id"])) in waiting and (
            normalize.name(a["company"]) == normalize.name(b["company"]))
    found = {}
    for iban, rows in accounts.items():
        kept: list[Result] = []
        for row in rows:
            if not any(same(row, other) for other in kept):
                kept.append(row)
        if len(kept) > 1:
            found[iban] = kept
    return found


class _Fine:
    """What people have said is fine, and how much of it was left out."""

    def __init__(self, run: Run) -> None:
        self._names = {row["finding"] for row in run.rows(
            "SELECT finding FROM (SELECT DISTINCT ON (finding) finding, fine "
            "FROM reports.decisions ORDER BY finding, id DESC) d WHERE fine")}
        self.count = 0

    def has(self, finding: str) -> bool:
        found = finding in self._names
        self.count += found
        return found


def _result(run: Run, about: Result, found: Sequence[Result], limit: int, fine: _Fine) -> Result:
    counts: dict[str, int] = defaultdict(int)
    for row in found:
        counts[row["issue"]] += 1
    shown = list(found[:min(limit, run.max_rows)])
    return with_notes(
        {**about, "findings": shown, "count": len(found), "by_issue": dict(counts)},
        run.text("note.leads") if found else run.text("note.nothing_found"),
        run.text("note.checked", count=fine.count) if fine.count else None,
        run.text("note.more_rows", shown=len(shown)) if len(shown) < len(found) else None)


TOOLS: tuple[Tool[Any], ...] = (
    Tool("invoice_checks", """
        Invoices from suppliers that somebody should check: possible duplicates (one that came
        twice), more billed than the purchase order, or no purchase order. Use it for 'did we get
        or pay an invoice twice?' and for invoices that do not fit their order. Findings are
        leads, not proof.""",
         InvoiceChecks, _invoices, table="findings"),
    Tool("company_checks", """
        Companies that somebody should check: different companies with the same bank account
        (IBAN), which can be fraud, or one company that a system has twice. Findings are leads,
        not proof.""",
         CompanyChecks, _companies, table="findings"),
)
