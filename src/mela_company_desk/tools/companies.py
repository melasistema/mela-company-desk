"""Which companies there are, and what their ids are."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from ..identity import normalize
from .common import maybe_same, with_notes
from .registry import Args, Result, Run, Tool

Kind = Literal["any", "supplier", "customer"]
_KIND = "supplier: we buy from them. customer: we sell to them."

# What a company is follows from its documents.
_COMPANIES = """
    SELECT c.id AS company_id, c.name AS company, c.vat_id, c.city, c.country, k.*
    FROM core.companies c CROSS JOIN LATERAL (SELECT
        EXISTS (SELECT FROM core.invoices i
                WHERE i.company_id = c.id AND i.direction = 'received')
            OR EXISTS (SELECT FROM core.purchase_orders o WHERE o.company_id = c.id)
            AS is_supplier,
        EXISTS (SELECT FROM core.invoices i
                WHERE i.company_id = c.id AND i.direction = 'issued')
            OR EXISTS (SELECT FROM core.sales_orders o WHERE o.company_id = c.id)
            AS is_customer) k"""
_OF_KIND = """(%(kind)s::text = 'any' OR (%(kind)s::text = 'supplier' AND is_supplier)
    OR (%(kind)s::text = 'customer' AND is_customer))"""


class FindCompany(Args):
    query: str = Field(min_length=2, max_length=200, description=(
        "The name or part of it, a VAT number, a tax code, or the company's code in the ERP."))
    kind: Kind = Field("any", description=_KIND)
    limit: int = Field(5, ge=1, le=20)


def _find(run: Run, args: FindCompany) -> Result:
    text = args.query.strip()
    vat, tax = normalize.vat_id(text), normalize.tax_id(text)
    rows = run.rows(f"""
        SELECT c.*, match FROM ({_COMPANIES}) c
        -- The country may be missing on one side, and must not be another one.
        CROSS JOIN LATERAL (SELECT regexp_replace(upper(c.vat_id), '[^0-9A-Z]', '', 'g')) b (bare)
        CROSS JOIN LATERAL (SELECT
            regexp_replace(bare, '^[A-Z]{{2}}', '') AS number,
            coalesce(substring(bare FROM '^[A-Z]{{2}}'), '') AS country) n
        CROSS JOIN LATERAL (
            SELECT round(greatest(
                CASE WHEN (n.number = %(vat)s::text
                        AND (%(country)s::text IN ('', n.country) OR n.country = ''))
                    OR EXISTS (SELECT FROM core.companies t WHERE t.id = c.company_id
                        AND regexp_replace(upper(t.tax_id), '[^0-9A-Z]', '', 'g')
                            IN (%(tax)s::text, %(vat)s::text))
                    OR EXISTS (SELECT FROM core.company_source_ids s
                        WHERE s.company_id = c.company_id
                          AND lower(s.source_id) = lower(%(text)s::text))
                    OR lower(c.company) = lower(%(text)s::text) THEN 1 END,
                CASE WHEN strpos(lower(c.company), lower(%(name)s::text)) > 0 THEN 0.95 END,
                word_similarity(%(name)s::text, c.company),
                (SELECT max(word_similarity(%(name)s::text, a.name)) FROM core.accounts a
                 WHERE a.company_id = c.company_id))::numeric, 2) AS match) m
        WHERE match >= 0.5 AND {_OF_KIND}
        ORDER BY match DESC, similarity(%(name)s::text, company) DESC, company, company_id
        LIMIT %(limit)s""", {
            "text": text, "name": normalize.name(text) or text,
            "vat": vat.number if vat else None, "country": vat.country if vat else None,
            "tax": tax.country + tax.number if tax else None,
            "kind": args.kind, "limit": min(args.limit, run.max_rows)})
    return _result(run, {"companies": rows, "count": len(rows)})


class ListCompanies(Args):
    kind: Kind = Field("any", description=_KIND)
    name: str | None = Field(None, min_length=2, max_length=200,
                             description="Only names that contain this.")
    limit: int = Field(50, ge=1, le=100)
    offset: int = Field(0, ge=0, le=1_000_000, description="How many to skip, for the next page.")


def _list(run: Run, args: ListCompanies) -> Result:
    limit = min(args.limit, run.max_rows)
    params = {"kind": args.kind, "name": args.name, "limit": limit, "offset": args.offset}
    chosen = (f"FROM ({_COMPANIES}) c WHERE {_OF_KIND} AND (%(name)s::text IS NULL "
              "OR strpos(lower(company), lower(%(name)s::text)) > 0)")
    total = run.row(f"SELECT count(*) AS n {chosen}", params)["n"]
    rows = run.rows(f"SELECT * {chosen} ORDER BY lower(company), company_id "
                    "LIMIT %(limit)s OFFSET %(offset)s", params)
    result: Result = {"kind": args.kind, "total": total, "offset": args.offset,
                      "companies": rows, "count": len(rows)}
    if args.offset + len(rows) < total:
        result["next_offset"] = args.offset + len(rows)
        return _result(run, result, run.text("note.more_companies", shown=len(rows), total=total))
    return _result(run, result)


def _result(run: Run, result: Result, note: str | None = None) -> Result:
    others = maybe_same(run, [row["company_id"] for row in result["companies"]])
    for row in result["companies"]:
        if row["company_id"] in others:
            row["may_be_same_as"] = others[row["company_id"]]
    return with_notes(result, note,
                      run.text("note.same_company") if others else None,
                      None if result["companies"] else run.text("note.no_company"))


TOOLS: tuple[Tool[Any], ...] = (
    Tool("find_company", """
        Finds companies by name, VAT number or code, and returns their ids. Call it first whenever
        the user names a company: other tools need the id. match 1.00 is a full match: if exactly
        one company has it, that is the one meant, however close the others are. If several have
        it, or none has and several are close, ask the user. may_be_same_as names a record that may
        be the same company; say so, because its figures are separate.""", FindCompany, _find),
    Tool("list_companies", """
        Lists all suppliers, all customers or every company by name, and how many there are. To
        look for one company use find_company. Call it once: total is the full number, and if
        there is a next_offset, answer with this page, say how many of the total it shows, and
        get the next page only if the user asks for it.""", ListCompanies, _list),
)
