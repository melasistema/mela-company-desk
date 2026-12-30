"""Spend and revenue: totals, rankings and trends over the metric views.

Suppliers and customers are the same queries over two views. Amounts in different currencies
are never added: every total, share and rank is within one currency.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from psycopg import sql
from pydantic import Field

from .. import i18n
from ..metrics.views import view
from .common import Period, company, period, with_notes
from .registry import Args, Params, Result, Run, Tool

SPEND, REVENUE = "supplier_spend", "customer_revenue"

_TOTALS = """
    sum(net) AS net, sum(vat) AS vat, sum(gross) AS gross,
    count(*) FILTER (WHERE doc_type = 'invoice') AS invoices,
    count(*) FILTER (WHERE doc_type = 'credit_note') AS credit_notes,
    count(*) FILTER (WHERE unconfirmed) AS unconfirmed_invoices,
    coalesce(sum(net) FILTER (WHERE unconfirmed), 0) AS unconfirmed_net"""


def _over(run: Run, metric: str, query: str, params: Params) -> list[Result]:
    """``query`` with {view} and {day} filled in from the metric's definition."""
    assert run.config.metrics
    return run.rows(sql.SQL(query).format(
        view=sql.Identifier("core", view(metric)),
        day=sql.Identifier(run.config.metrics.root[metric].date)), params)


def _doubt(run: Run, *lists: list[Result]) -> str | None:
    """The note, if anything here may count twice. Where nothing does, its columns go."""
    doubt = False
    for rows in lists:
        for row in rows:
            if row["unconfirmed_invoices"]:
                doubt = True
            else:
                del row["unconfirmed_invoices"], row["unconfirmed_net"]
    return run.text("note.unconfirmed") if doubt else None


# -- one company --------------------------------------------------------------


class CompanyPeriod(Period):
    company_id: int = Field(ge=1, le=2**63 - 1, description="The id from find_company.")


def _total(metric: str) -> Any:
    def total(run: Run, args: CompanyPeriod) -> Result:
        found = company(run, args.company_id)
        days = period(run, args)
        rows = _over(run, metric, f"""
            SELECT currency, {_TOTALS} FROM {{view}}
            WHERE company_id = %(id)s AND {{day}} BETWEEN %(start_date)s AND %(end_date)s
            GROUP BY currency ORDER BY currency""", {"id": args.company_id, **days})
        return with_notes(
            {"company": found, "period": days, "totals": rows}, _doubt(run, rows),
            run.text("note.same_company") if "may_be_same_as" in found else None,
            None if rows else run.text("note.no_invoices"))
    return total


# -- the ranking --------------------------------------------------------------


class Ranking(Period):
    rank_by: Literal["net", "gross"] = Field("net", description="net is without VAT.")
    limit: int = Field(10, ge=1, le=50, description="How many companies, for each currency.")


def _top(metric: str) -> Any:
    def top(run: Run, args: Ranking) -> Result:
        days = period(run, args)
        by = args.rank_by  # one of two words, checked above
        rows = _over(run, metric, f"""
            SELECT * FROM (
                SELECT rank() OVER (PARTITION BY currency ORDER BY {by} DESC) AS rank, *,
                    round(100 * {by} / nullif(sum({by}) OVER (PARTITION BY currency), 0), 2)
                        AS share_pct
                FROM (SELECT company_id, company, currency, {_TOTALS} FROM {{view}}
                      WHERE {{day}} BETWEEN %(start_date)s AND %(end_date)s
                      GROUP BY company_id, company, currency) c) r
            WHERE rank <= %(limit)s
            ORDER BY currency <> %(own)s, currency, rank, company, company_id
            LIMIT %(most)s""",
            {**days, "limit": args.limit, "own": _own(run), "most": run.max_rows})
        totals = _over(run, metric, f"""
            SELECT currency, count(DISTINCT company_id) AS companies, {_TOTALS} FROM {{view}}
            WHERE {{day}} BETWEEN %(start_date)s AND %(end_date)s
            GROUP BY currency ORDER BY currency <> %(own)s, currency""",
            {**days, "own": _own(run)})
        return with_notes(
            {"period": days, "ranked_by": by, "companies": rows, "totals": totals},
            _doubt(run, rows, totals), None if rows else run.text("note.no_invoices"))
    return top


def _own(run: Run) -> str:
    assert run.config.company
    return run.config.company.currency


# -- the trend ----------------------------------------------------------------


class Trend(Args):
    window_months: int = Field(3, ge=1, le=24, description=(
        "Length of each period: 1 for month over month, 3 for quarters, 12 for years."))
    windows: int = Field(2, ge=2, le=12, description="How many periods, one after the other.")
    company_id: int | None = Field(None, ge=1, le=2**63 - 1, description=(
        "One supplier, by the id from find_company. Leave out for all."))
    rank_by: Literal["current", "increase", "decrease"] = Field("current", description=(
        "Which suppliers come first: the highest spend now, or the one that rose or fell most."))
    limit: int = Field(10, ge=1, le=50, description="How many suppliers, for each currency.")


#: What the companies of a metric are called in a result.
_WHO = {SPEND: "suppliers", REVENUE: "customers"}

# Window 0 ends today. No day is in two windows, and the first one is that of supplier_spend.
_WINDOWS = """
    SELECT k AS nth, CASE WHEN k = 0 THEN 'current' WHEN k = 1 THEN 'previous'
            ELSE k || ' before' END AS label,
        (CURRENT_DATE - make_interval(months => (k + 1) * %(months)s::integer))::date
            AS start_date,
        CASE WHEN k = 0 THEN CURRENT_DATE
            ELSE (CURRENT_DATE - make_interval(months => k * %(months)s::integer))::date - 1
        END AS end_date
    FROM generate_series(0, %(windows)s::integer - 1) k"""


def _trend(metric: str) -> Any:
    def trend(run: Run, args: Trend) -> Result:
        return _compared(run, args, metric)
    return trend


def _compared(run: Run, args: Trend, metric: str) -> Result:
    found = None if args.company_id is None else company(run, args.company_id)
    params = {"months": args.window_months, "windows": args.windows, "id": args.company_id,
              "limit": args.limit, "own": _own(run)}
    windows = run.rows(f"{_WINDOWS} ORDER BY k", params)
    order = {"current": "net", "increase": "change", "decrease": "-change"}[args.rank_by]
    rows = _over(run, metric, f"""
        WITH w AS ({_WINDOWS}),
        spend AS (
            SELECT w.nth, s.currency, s.company_id, s.company,
                -- 0 stands for all of them: no company has it, and unlike NULL it can be joined.
                coalesce(s.company_id, 0) AS who, sum(s.net) AS net,
                count(*) FILTER (WHERE s.unconfirmed) AS unconfirmed_invoices,
                coalesce(sum(s.net) FILTER (WHERE s.unconfirmed), 0) AS unconfirmed_net
            FROM w JOIN {{view}} s ON s.{{day}} BETWEEN w.start_date AND w.end_date
            WHERE %(id)s::bigint IS NULL OR s.company_id = %(id)s
            -- Each supplier, and all of them together.
            GROUP BY GROUPING SETS (
                (w.nth, s.currency, s.company_id, s.company), (w.nth, s.currency))),
        whole AS (  -- also the windows without an invoice
            SELECT o.*, w.nth, coalesce(s.net, 0) AS net,
                coalesce(s.unconfirmed_invoices, 0) AS unconfirmed_invoices,
                coalesce(s.unconfirmed_net, 0) AS unconfirmed_net
            FROM (SELECT DISTINCT currency, who, company_id, company FROM spend) o
            CROSS JOIN w LEFT JOIN spend s ON s.nth = w.nth AND s.currency = o.currency
                AND s.who = o.who),
        compared AS (
            SELECT *, net - previous AS change,
                round(100 * (net - previous) / nullif(abs(previous), 0), 2) AS change_pct
            FROM (SELECT *, lag(net) OVER (
                    PARTITION BY currency, who ORDER BY whole.nth DESC) AS previous
                  FROM whole) p),
        ranked AS (
            SELECT currency, who,
                row_number() OVER (PARTITION BY currency, who = 0
                    ORDER BY {order} DESC, who) AS place
            FROM compared WHERE compared.nth = 0)
        SELECT c.* FROM compared c JOIN ranked r ON r.currency = c.currency AND r.who = c.who
        WHERE r.place <= %(limit)s
        ORDER BY c.currency <> %(own)s, c.currency, r.place, c.nth""", params)
    note = _doubt(run, rows)

    labels = {w["nth"]: w["label"] for w in windows}
    companies: dict[tuple[str, int | None], Result] = {}
    for row in rows:
        key = row["currency"], row["company_id"]
        entry = companies.setdefault(key, {
            "company_id": row["company_id"], "company": row["company"],
            "currency": row["currency"], "periods": []})
        if row["change"] is not None:
            row["direction"] = _direction(row["net"], row["change"])
        entry["periods"].append({"period": labels[row["nth"]], "net": row["net"]} | {
            name: row[name] for name in ("direction", "change", "change_pct",
                                         "unconfirmed_invoices", "unconfirmed_net")
            if row.get(name) is not None})
    result: Result = {
        "periods": [{k: v for k, v in w.items() if k != "nth"} for w in windows],
        _WHO[metric]: [e for (_, id), e in companies.items() if id is not None],
        f"all_{_WHO[metric]}": [{k: v for k, v in e.items() if not k.startswith("company")}
                                for (_, id), e in companies.items() if id is None]}
    if found:  # one company is not all of them
        del result[f"all_{_WHO[metric]}"]
        result = {"company": found, **result}
    return with_notes(result, note,
                      run.text("note.same_company") if "may_be_same_as" in (found or {}) else None,
                      None if rows else run.text("note.no_invoices"))


# -- the months of a chart ----------------------------------------------------


class WholeMonths(Args):
    months_back: int = Field(6, ge=1, le=36, description=(
        "How many calendar months. The last one is the current one, up to today."))
    company_id: int | None = Field(None, ge=1, le=2**63 - 1, description=(
        "One supplier, by the id from find_company. Leave out for all."))


def _whole_months(metric: str) -> Any:
    def months(run: Run, args: WholeMonths) -> Result:
        return _by_month(run, args, metric)
    return months


def _by_month(run: Run, args: WholeMonths, metric: str) -> Result:
    """Also the months without an invoice, so that a chart has no gap that nobody sees."""
    found = None if args.company_id is None else company(run, args.company_id)
    rows = _over(run, metric, """
        WITH m AS (
            SELECT k::date AS month, least((k + interval '1 month')::date - 1, CURRENT_DATE) AS last
            FROM generate_series(
                date_trunc('month', CURRENT_DATE::timestamp)
                    - make_interval(months => %(months)s::integer - 1),
                date_trunc('month', CURRENT_DATE::timestamp), interval '1 month') k),
        s AS (
            SELECT date_trunc('month', {day}::timestamp)::date AS month, currency, net, unconfirmed
            FROM {view}
            WHERE {day} BETWEEN (SELECT min(month) FROM m) AND CURRENT_DATE
                AND (%(id)s::bigint IS NULL OR company_id = %(id)s))
        SELECT m.month, m.last AS end_date, c.currency, coalesce(sum(s.net), 0) AS net,
            count(*) FILTER (WHERE s.unconfirmed) AS unconfirmed_invoices,
            coalesce(sum(s.net) FILTER (WHERE s.unconfirmed), 0) AS unconfirmed_net
        FROM m CROSS JOIN (SELECT DISTINCT currency FROM s) c
        LEFT JOIN s ON s.month = m.month AND s.currency = c.currency
        GROUP BY m.month, m.last, c.currency
        ORDER BY c.currency <> %(own)s, c.currency, m.month""",
        {"months": args.months_back, "id": args.company_id, "own": _own(run)})
    result: Result = {"months": rows}
    if found:
        result = {"company": found, **result}
    return with_notes(result, _doubt(run, rows),
                      run.text("note.same_company") if "may_be_same_as" in (found or {}) else None,
                      None if rows else run.text("note.no_invoices"))


def _side_by_side(result: Result, language: str) -> list[Result]:
    """One row for each supplier and period, the periods with their days."""
    days = {w["label"]: {"start_date": w["start_date"], "end_date": w["end_date"]}
            for w in result["periods"]}
    everyone = {"company": i18n.t(language, "common.all_suppliers")}
    return [{"company_id": of.get("company_id"), "company": of.get("company"),
             **({} if "company" in of else everyone), **days[period["period"]],
             "currency": of["currency"],
             **{name: period.get(name) for name in ("net", "change", "change_pct")}}
            for of in [*result["suppliers"], *result.get("all_suppliers", [])]
            for period in of["periods"]]


def _direction(net: Decimal, change: Decimal) -> str:
    """In a word, so that no model has to read it from a sign."""
    if net == change and net > 0:  # there was nothing before
        return "new"
    return "growing" if change > 0 else "shrinking" if change < 0 else "flat"


_DOUBT = """unconfirmed_net is the part that may be counted twice until somebody confirms a match;
        if it is there, say so."""

TOOLS: tuple[Tool[Any], ...] = (
    Tool("supplier_spend", f"""
        How much we spent with one supplier over a period: net, VAT and gross, credit notes
        deducted, for each currency. {_DOUBT}""", CompanyPeriod, _total(SPEND), (SPEND,),
         table="totals", company="company_id", before="spend_trend"),
    Tool("top_suppliers", f"""
        Suppliers ranked by what we spent with them over a period, with their share and the total
        of all suppliers. Use it for the biggest, most important or most valuable supplier, and
        for total spend. {_DOUBT}""", Ranking, _top(SPEND), (SPEND,), table="companies"),
    Tool("customer_revenue", f"""
        How much we invoiced to one customer over a period: net, VAT and gross, credit notes
        deducted, for each currency. {_DOUBT}""", CompanyPeriod, _total(REVENUE), (REVENUE,),
         table="totals", company="company_id", before="revenue_trend"),
    Tool("top_customers", f"""
        Customers ranked by what we invoiced to them over a period, with their share and the total
        of all customers. Use it for the biggest or best customer, and for total revenue.
        {_DOUBT}""", Ranking, _top(REVENUE), (REVENUE,), table="companies"),
    Tool("spend_trend", f"""
        Compares spend across periods of equal length that end today, for each supplier and for all
        together, with the change from one period to the one before and its direction. Use it for
        every question about growth, decline or 'compared with before', instead of working out
        dates or differences. {_DOUBT}""", Trend, _trend(SPEND), (SPEND,),
         flat=_side_by_side, company="company_id"),
    Tool("spend_by_whole_month", """
        Net spend for each calendar month, credit notes deducted, for the chart of the desktop
        app.""", WholeMonths, _whole_months(SPEND), (SPEND,), table="months",
         company="company_id", for_people=True),
    Tool("revenue_trend", """
        Compares revenue across periods of equal length that end today, for the page of a customer
        in the desktop app.""", Trend, _trend(REVENUE), (REVENUE,), company="company_id",
         for_people=True),
    Tool("revenue_by_whole_month", """
        Net revenue for each calendar month, credit notes deducted, for the chart of the desktop
        app.""", WholeMonths, _whole_months(REVENUE), (REVENUE,), table="months",
         company="company_id", for_people=True),
)
