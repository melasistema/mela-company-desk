"""The buttons of ``desk.yaml``: whole lists, sorted and paged, without a model.

A button runs its tool through the registry, so the roles, the read-only access, the time limit
and the audit are those of every call. What differs is the size: a model gets an extract, a
person the whole list, with totals that the database works out over all of it.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from psycopg import sql
from psycopg.rows import tuple_row
from pydantic import ValidationError

from .. import i18n
from ..config.desk import Action, Entry, Panel, Section
from ..config.errors import format_path, suggestion
from ..config.loader import Config
from ..config.notify import CHECKS, Desktop
from ..config.tools import CompanyParam, DecimalParam, IntegerParam, Param, StringParam
from ..metrics.views import COMPANIES, OPEN_INVOICES
from .columns import WARNINGS, headings, kinds_of, with_ids
from .common import payments_known, with_notes
from .declared import columns, only_views, whole
from .registry import (
    Args,
    Caller,
    NotThere,
    Outcome,
    Registry,
    Result,
    Run,
    Tool,
    ToolError,
    arguments_of,
    as_json,
    note_documents,
)

PAGE = 100
#: Rows in one export. More than this is a job for the source system.
MOST = 50_000

#: Whoever may use this tool may also open the page of a company.
_FINDER = "find_company"
_SEARCH = "search_documents"
_TREND, _MONTHS = "spend_trend", "spend_by_whole_month"
#: What the large panel of the start page compares, and how many months its chart has.
WINDOW, CHART = 3, 6
#: People of one company on its page. A directory is in the CRM.
CONTACTS = 5
# Not a name that a query is likely to have.
_PLACE = "$place"
#: How late what a list has is, in days: from and to. None is without a limit.
_AGES = ((None, 0), (1, 30), (31, 60), (61, None))


@dataclass(frozen=True)
class Order:
    column: str
    descending: bool = False


class Desk:
    def __init__(self, config: Config, registry: Registry) -> None:
        self._config, self._registry = config, registry
        found = list(config.desk.actions()) if config.desk else []
        self._buttons = {action.id: action for _, _, action in found}

    # -- which buttons there are ----------------------------------------------

    def layout(self, caller: Caller) -> Result:
        """What the app draws. A button this caller may not use is not there, nor is a section
        that has none left. `assistant`: whether there is a model, and a tool for it.
        `examples`: the questions it suggests, without those that need another tool."""
        desk = self._config.desk
        companies = isinstance(self._registry.button(_FINDER, caller.roles), Tool)
        documents = isinstance(self._registry.button("get_document", caller.roles), Tool)
        offered = {tool.name for tool in self._registry.tools(caller.roles)
                   } if self._config.llm else set()
        may = {"companies": companies, "documents": documents, "assistant": bool(offered),
               "examples": [{"question": one.question[caller.language], "icon": one.icon}
                            for one in (desk.examples if desk and offered else [])
                            if one.tool is None or one.tool in offered]}
        if desk is None:
            return {"sections": [], "company_page": [], "home": None, **may}
        places: dict[int | None, list[Result]] = {}
        for _, section, action in desk.actions():
            tool = self._registry.button(action.tool, caller.roles)
            if isinstance(tool, Tool):
                places.setdefault(section, []).append(self._described(action, tool, caller))
        titles = {button["name"]: button["title"] for i in places if i is not None
                  for button in places[i]}
        return {
            "sections": [
                {"title": section.title[caller.language],
                 "short": (section.short or section.title)[caller.language],
                 "icon": section.icon, "buttons": places[i],
                 "page": self._page(caller, section, places[i], titles)}
                for i, section in enumerate(desk.sections) if i in places],
            "company_page": places.get(None, []),
            "home": self._home(caller, titles), **may}

    def _page(self, caller: Caller, section: Section, own: list[Result],
              titles: Mapping[str, str]) -> list[Result]:
        """The panels of a department, as far as this caller may see them. The app asks for each
        on its own. `events`: the findings that belong here, by their kind."""
        found: list[Result] = []
        for part in section.page:
            if isinstance(part, Panel):
                if part.show in titles:
                    docs = self._reads_documents(part.show, caller)
                    found.append({
                        "show": part.show, "as": "documents" if docs else part.as_,
                        "title": part.title[caller.language] if part.title else titles[part.show],
                        "beside": part.beside})
            elif part == "search":
                if _SEARCH in titles:
                    found.append({"show": _SEARCH, "as": "search"})
            elif events := self._events({button["name"] for button in own}):
                found.append({"as": "findings", "events": events, "beside": True})
        return found

    def _reads_documents(self, name: str, caller: Caller) -> bool:
        tool = self._registry.button(self._buttons[name].tool, caller.roles)
        return isinstance(tool, Tool) and tool.reads == "docs"

    def _events(self, buttons: Collection[str]) -> list[str]:
        """What the company wants its people to be told about, if its list is one of these."""
        wanted = (self._config.notify.desktop if self._config.notify else Desktop()).events
        tools = {self._buttons[name].tool for name in buttons}
        return [event for event in wanted if CHECKS[event] in tools]

    def lists_of(self, caller: Caller, tools: Iterable[str]) -> list[str]:
        """For each tool the button of a department that has its list, if this caller sees one.
        Of several, the one with the least set in advance."""
        actions = [action for _, section, action in self._config.desk.actions()
                   if section is not None] if self._config.desk else []
        found = []
        for tool in tools:
            of = [action for action in actions if action.tool == tool]
            if of and isinstance(self._registry.button(tool, caller.roles), Tool):
                found.append(min(of, key=lambda action: len(action.args)).id)
        return found

    def _home(self, caller: Caller, buttons: Collection[str]) -> Result | None:
        """What is above the buttons, as far as this caller may see it. The app asks for each
        figure and for the large panel on its own."""
        home = self._config.desk.home if self._config.desk else None
        if home is None:
            return None
        return {"figures": [name for name in home.figures if name in buttons],
                "lead": home.lead if isinstance(self._lead(caller), Tool) else None,
                "lead_list": home.lead_list if home.lead_list in buttons else None}

    def _lead(self, caller: Caller) -> Tool[Any] | str:
        if not (self._config.desk and self._config.desk.home and self._config.desk.home.lead):
            return "no `lead` in desk.yaml"
        return self._registry.button(_TREND, caller.roles)

    def _described(self, action: Action, tool: Tool[Any], caller: Caller) -> Result:
        language = caller.language
        found: Result = {"name": action.id, "title": _title(action, tool, language)}
        if isinstance(action, Entry):
            found |= {"side": action.side,
                      "as": "documents" if tool.reads == "docs" else action.as_}
        if tool.declared:
            found["params"] = [
                _field(name, param, language) for name, param in tool.declared.params.items()
                if name not in action.args]
            return found
        fields = tool.fields(self._config, language, self._registry.folders(caller)
                             ) if tool.fields else []
        if tool.company:
            required = tool.args.model_fields[tool.company].is_required()
            fields.append(_company_field(tool.company, required, None, language))
        found["params"] = [field for field in fields if field["name"] not in action.args]
        return found

    # -- running one ----------------------------------------------------------

    def run(self, caller: Caller, name: str, arguments: Mapping[str, object] | None = None,
            page: int = 1, order: Order | None = None, summary: bool = False) -> Outcome:
        """One page of the list as JSON, with the totals of the whole list. ``summary``: only
        its count and totals, for a figure of the start page."""
        def only_totals(action: Action, tool: Tool[Any], args: Args, shown: Result) -> str:
            # What has a comparison is one line for each currency, and not a list to add up.
            found = self._list(caller, tool, args, None, PAGE if tool.before else 0, 0, shown)
            return as_json(with_notes({
                "name": action.id, "title": _title(action, tool, caller.language),
                "arguments": args.model_dump(by_alias=True, exclude_none=True),
                "columns": found.headings(tool, caller.language),
                "count": found.count, "totals": found.totals,
                **({"lines": [dict(zip(found.kinds, row, strict=True)) for row in found.rows]}
                   if tool.before else {})}, *found.notes))

        def work(action: Action, tool: Tool[Any], args: Args, shown: Result) -> str:
            if page < 1:
                raise ToolError("the first page is 1")
            found = self._list(caller, tool, args, order, PAGE, (page - 1) * PAGE, shown)
            pages = max(1, -(-found.count // PAGE))
            if page > pages:
                raise ToolError(f"there is no page {page}; the last one is {pages}", "page",
                                page=page, pages=pages)
            result: Result = {
                "name": action.id, "title": _title(action, tool, caller.language),
                "arguments": args.model_dump(by_alias=True, exclude_none=True),
                "columns": found.headings(tool, caller.language),
                "rows": [dict(zip(found.kinds, row, strict=True)) for row in found.rows],
                "count": found.count, "page": page, "pages": pages, "totals": found.totals}
            if order:
                result["sort"] = {"column": order.column, "descending": order.descending}
            if about := self._registry.references(caller, action.id, action.tool):
                result["reference_documents"] = about
            return as_json(with_notes(result, *found.notes))
        if summary:
            found = self._recorded(caller, name, arguments, {"summary": True}, None, only_totals)
            return self._against_before(caller, name, found) if found.ok else found
        return self._recorded(caller, name, arguments, {"page": page}, order, work)

    def _against_before(self, caller: Caller, name: str, outcome: Outcome) -> Outcome:
        """The total of what one company was billed or billed us, with the months before. Another
        tool compares them, with its own row in the audit; without it there is only the total."""
        action = self._buttons[name]
        tool = self._registry.button(action.tool, caller.roles)
        if not isinstance(tool, Tool) or tool.before is None:
            return outcome
        found: Result = json.loads(outcome.content)
        given = found["arguments"]
        for row in found.pop("lines", []):
            found["totals"].append({"currency": row["currency"], "count": row["invoices"],
                                    "amount": "net", "sums": {"net": row["net"]}})
        # Days that somebody chose have no months before them.
        if not {"start_date", "end_date"} & given.keys():
            compared = self._asked(caller, tool.before, {
                "window_months": given["months_back"], "windows": 2, "limit": 1,
                "company_id": given["company_id"]}, {"button": name, "summary": True})
            if compared.ok:
                _compare(found, json.loads(compared.content))
        return replace(outcome, content=as_json(found))

    def _asked(self, caller: Caller, name: str, arguments: Result, how: Result) -> Outcome:
        """A tool that a panel needs besides its own."""
        def work() -> str:
            tool = self._registry.button(name, caller.roles)
            if isinstance(tool, str):
                raise NotThere(tool)
            args = arguments_of(tool, arguments)
            with self._registry.reading(tool, caller, args, person=True) as run:
                return as_json(tool.run(run, args))
        return self._registry.recorded(caller, name, {**arguments, "$desk": how}, work,
                                       lambda: "there is no such panel")

    def lead(self, caller: Caller) -> Outcome:
        """The large panel of the start page: spend now and before, the top suppliers, and the
        months of the chart. Two tools, each with its row in the audit."""
        given: Result = {"window_months": WINDOW, "windows": 2, "limit": 5}
        how: Result = {"lead": True}
        if isinstance(why := self._lead(caller), str):
            def refused() -> str:
                raise NotThere(why)
            return self._registry.recorded(caller, _TREND, {**given, "$desk": how}, refused,
                                           lambda: "there is no such panel")
        trend = self._asked(caller, _TREND, given, how)
        if not trend.ok:
            return trend
        months = self._asked(caller, _MONTHS, {"months_back": CHART}, how)
        if not months.ok and months.code != "missing":
            return months
        return replace(trend, content=as_json({
            "window_months": WINDOW, "trend": json.loads(trend.content),
            # Not for a role that may only compare.
            "months": json.loads(months.content)["months"] if months.ok else []}))

    def export(self, caller: Caller, name: str, arguments: Mapping[str, object] | None = None,
               order: Order | None = None) -> Outcome:
        """The whole list as CSV, or an error if it is too long: rows are never left out."""
        def work(action: Action, tool: Tool[Any], args: Args, shown: Result) -> str:
            return _csv(self._list(caller, tool, args, order, MOST, None, shown), tool,
                        caller.language)
        return self._recorded(caller, name, arguments, {"export": True}, order, work)

    def company(self, caller: Caller, company_id: int) -> Outcome:
        """Who one company is and which systems know it, for the top of its page."""
        def work() -> str:
            tool = self._registry.button(_FINDER, caller.roles)
            if isinstance(tool, str):
                raise NotThere(tool)
            with self._registry.reading(replace(tool, views=(COMPANIES,)), caller) as run:
                return as_json(_company(run, company_id))
        return self._registry.recorded(
            caller, _FINDER, {"$desk": {"company": company_id}}, work,
            lambda: "there are no company pages")

    def document(self, caller: Caller, document_id: int, part: int,
                 with_page: int | None = None) -> Outcome:
        """The text of a document, for the page that a line of a list opens."""
        asked = {"document_id": document_id, "part": part, "with_page": with_page}
        shown: Result = {**asked, "$desk": {}}

        def work() -> str:
            tool = self._registry.button("get_document", caller.roles)
            if isinstance(tool, str):
                raise NotThere(tool)
            args = arguments_of(tool, asked)
            with self._registry.reading(tool, caller, args, person=True) as run:
                result = tool.run(run, args)
            note_documents(tool, result, shown)
            return as_json(result)
        return self._registry.recorded(
            caller, "get_document", shown, work, lambda: "there are no documents")

    def _recorded(self, caller: Caller, name: str, arguments: Mapping[str, object] | None,
                  how: Result, order: Order | None, work: Any) -> Outcome:
        action = self._buttons.get(name)
        given = dict(arguments or {})
        # The audit has what the tool was really asked, and that a person asked it.
        asked = {**given, **(action.args if action else {})}
        kept = self._registry.for_audit(action.tool, asked) if action else asked
        assert isinstance(kept, dict)
        shown = {**kept, "$desk": {"button": name, **how} | (
            {"sort": order.column, "descending": order.descending} if order else {})}

        def run() -> str:
            if action is None:
                raise NotThere("no such button in desk.yaml")
            tool = self._registry.button(action.tool, caller.roles)
            if isinstance(tool, str):
                raise NotThere(tool)
            for key in given:
                if key in action.args:
                    raise ToolError(f"{key} is set by this button and cannot be changed")
            text: str = work(action, tool, arguments_of(tool, asked), shown)
            return text

        def not_there() -> str:
            layout = self.layout(caller)
            known = [button["name"] for section in layout["sections"]
                     for button in section["buttons"]]
            known += [button["name"] for button in layout["company_page"]]
            return f'there is no button "{name[:80]}"{suggestion(name, known)}'
        return self._registry.recorded(
            caller, action.tool if action else name, shown, run, not_there)

    def _list(self, caller: Caller, tool: Tool[Any], args: Args, order: Order | None,
              limit: int, offset: int | None, shown: Result) -> _Found:
        with self._registry.reading(tool, caller, args, person=True) as run:
            if tool.declared:
                return _declared(run, tool, args, order, limit, offset)
            run.max_rows = max(run.max_rows, MOST if tool.reads == "docs" else 0)
            return _built_in(run, tool, args, order, limit, offset, shown)


# -- lists --------------------------------------------------------------------


@dataclass
class _Found:
    #: Column → what it holds: text, number, integer, date, time, boolean, list or company.
    kinds: dict[str, str]
    rows: list[tuple[Any, ...]]
    #: Of the whole list, as are the totals.
    count: int
    totals: list[Result]
    notes: list[str]

    def headings(self, tool: Tool[Any], language: str) -> list[Result]:
        return headings(self.kinds, tool.declared, language)

    def without(self, columns: Collection[str]) -> _Found:
        keep = [i for i, name in enumerate(self.kinds) if name not in columns]
        self.kinds = {name: kind for name, kind in self.kinds.items() if name not in columns}
        self.rows = [tuple(row[i] for i in keep) for row in self.rows]
        return self


def _declared(run: Run, tool: Tool[Any], args: Args, order: Order | None, limit: int,
              offset: int | None) -> _Found:
    """The query of a declared tool, with what a list needs put around it. ``offset`` None: the
    whole list, of at most ``limit`` rows."""
    assert tool.declared and run.config.company
    given: dict[str, Any] = args.model_dump(by_alias=True)
    notes = [run.text("note.no_payments")] if _unpaid_means_nothing(run, tool) else []
    # One page follows from another only if equal rows come in the same order every time.
    run.conn.execute("SET LOCAL max_parallel_workers_per_gather = 0")
    run.conn.execute("SET LOCAL synchronize_seqscans = off")
    only_views(run.conn)

    query = whole(tool.declared)
    kinds = columns(run.conn, tool.declared, query, given)
    if order:
        _known(order.column, kinds)
    # Worked out in full first, so that its plan does not depend on the page.
    head = sql.SQL("WITH list AS MATERIALIZED (SELECT * FROM {} q) ").format(query)

    warnings = [name for name in WARNINGS if kinds.get(name) == "boolean"]
    totals = tool.declared.totals
    currency = "currency" in kinds
    chosen = [sql.SQL("count(*)"),
              *(sql.SQL("coalesce(bool_or({}), false)").format(_name(n)) for n in warnings),
              *(sql.SQL("sum({})").format(_name(n)) for n in totals)]
    more = _more(kinds, totals)
    chosen += more.values()
    grouped = sql.SQL(
        "SELECT {} currency, {} FROM list {}").format(
            sql.SQL("" if currency else "NULL AS"), sql.SQL(", ").join(chosen),
            sql.SQL("GROUP BY currency ORDER BY currency <> {}, currency").format(
                sql.Literal(run.config.company.currency)) if currency else sql.SQL(""))
    with run.conn.cursor(row_factory=tuple_row) as cur:
        groups = cur.execute(head + grouped, given).fetchall()
        count = sum(group[1] for group in groups)
        if offset is None and count > limit:
            raise ToolError(f"the list has {count} rows, and an export at most {limit}; "
                            "narrow it down first", "too_long", count=count, limit=limit)
        by = sql.SQL("{} {} NULLS LAST, ").format(
            _name(order.column), sql.SQL("DESC" if order.descending else "ASC")
        ) if order else sql.SQL("")
        rows = [] if limit == 0 else cur.execute(head + sql.SQL(
            ", placed AS (SELECT *, row_number() OVER () AS {place} FROM list) "
            "SELECT * FROM placed ORDER BY {by}{place} LIMIT {limit} OFFSET {offset}").format(
                place=sql.Identifier(_PLACE), by=by, limit=sql.Literal(limit),
                offset=sql.Literal(offset or 0)), given).fetchall()

    found = _Found(
        with_ids(kinds), [row[:-1] for row in rows], count,
        [{"currency": group[0], "count": group[1], "amount": totals[0],
          "sums": dict(zip(totals, group[2 + len(warnings):-len(more) or None], strict=True)),
          **_said(dict(zip(more, group[len(group) - len(more):], strict=True)))}
         for group in groups if totals and group[1]], notes)
    raised = {name for i, name in enumerate(warnings) if any(group[2 + i] for group in groups)}
    found.notes += [run.text(WARNINGS[name]) for name in warnings if name in raised]
    return found.without(set(warnings) - raised)


def _more(kinds: Mapping[str, str], totals: Sequence[str]) -> dict[str, sql.Composable]:
    """What else can be said of the whole list, by the names of its columns: how many companies
    it is about, and how late what is in it is."""
    found: dict[str, sql.Composable] = {}
    if not totals:
        return found
    if "company_id" in kinds:
        found["companies"] = sql.SQL("count(DISTINCT company_id)")
    if kinds.get("days_overdue") == "integer":
        found["oldest"] = sql.SQL("max(days_overdue)")
        for i, (first, last) in enumerate(_AGES):
            when = sql.SQL("days_overdue BETWEEN {} AND {}").format(
                sql.SQL("'-infinity'::float8") if first is None else sql.Literal(first),
                sql.SQL("'infinity'::float8") if last is None else sql.Literal(last))
            found |= _part(str(i), when, totals[0])
        found |= _part("none", sql.SQL("days_overdue IS NULL"), totals[0])
    return found


def _part(name: str, when: sql.Composable, amount: str) -> dict[str, sql.Composable]:
    return {f"count {name}": sql.SQL("count(*) FILTER (WHERE {})").format(when),
            f"sum {name}": sql.SQL("coalesce(sum({}) FILTER (WHERE {}), 0)").format(
                _name(amount), when)}


def _said(more: Mapping[str, Any]) -> Result:
    """`by_age` splits `amount`, the first of the totals. Without a due date there is
    no saying how late."""
    found: Result = {"companies": more["companies"]} if "companies" in more else {}
    if "oldest" not in more:
        return found
    ages: list[Result] = [
        {"from": first, "to": last, "count": more[f"count {i}"], "sum": more[f"sum {i}"]}
        for i, (first, last) in enumerate(_AGES)]
    if more["count none"]:
        ages.append({"from": None, "to": None, "count": more["count none"],
                     "sum": more["sum none"]})
    return {**found, "oldest": more["oldest"], "by_age": ages}


def _unpaid_means_nothing(run: Run, tool: Tool[Any]) -> bool:
    """Whether it lists open invoices of a direction that no payment is known for."""
    assert tool.declared
    if OPEN_INVOICES not in tool.views:
        return False
    named = [d for d in ("received", "issued") if f"'{d}'" in tool.declared.sql]
    return not all(payments_known(run, d) for d in named or ("received", "issued"))


def _built_in(run: Run, tool: Tool[Any], args: Args, order: Order | None, limit: int,
              offset: int | None, shown: Result) -> _Found:
    """The table in a built-in tool's result. It is as long as the tool makes it: a top ten has
    ten rows, and sorting those does not bring in others."""
    result = tool.run(run, args)
    note_documents(tool, result, shown)
    assert tool.table
    given: Sequence[Mapping[str, Any]] = result[tool.table]
    kinds = kinds_of(given)
    if order and given:
        _known(order.column, kinds)
        key = order.column
        there = [row for row in given if row.get(key) is not None]
        there.sort(key=lambda row: row[key], reverse=order.descending)
        given = [*there, *(row for row in given if row.get(key) is None)]
    start = offset or 0
    return _Found(
        kinds,
        [tuple(row.get(name) for name in kinds) for row in given[start:start + limit]],
        len(given), [], list(result.get("notes", [])))


def _compare(found: Result, trend: Result) -> None:
    """Puts `before` and `change_pct` with each total. A currency that has only the months before
    is a total of nothing."""
    totals = {total["currency"]: total for total in found["totals"]}
    for one in [*trend.get("suppliers", []), *trend.get("customers", [])]:
        periods = {period["period"]: period for period in one["periods"]}
        total = totals.get(one["currency"])
        if total is None:
            total = {"currency": one["currency"], "count": 0, "amount": "net",
                     "sums": {"net": periods["current"]["net"]}}
            found["totals"].append(total)
        total |= {"before": periods["previous"]["net"],
                  "change_pct": periods["current"].get("change_pct")}


def _known(column: str, columns: Iterable[str]) -> None:
    names = list(columns)
    if column not in names:
        raise ToolError(f'there is no column "{column[:80]}" to sort by'
                        f"{suggestion(column, names)} (one of: {', '.join(names)})")


def _name(column: str) -> sql.Composable:
    return sql.Identifier(column.replace("%", "%%"))


def _company(run: Run, company_id: int) -> Result:
    # The largest id there can be: a longer number is an error in the database.
    found = run.rows(
        "SELECT company_id, company, vat_id, tax_id, country, city, email, phone, is_supplier, "
        "is_customer, crm_owner, crm_status, may_be_double FROM core.v_companies "
        "WHERE company_id = %(id)s", {"id": company_id}) if 0 < company_id < 2 ** 63 else []
    if not found:
        raise ToolError(f"there is no company with the id {company_id}", "company")
    systems = run.rows(
        "SELECT source AS name, array_agg(DISTINCT source_id ORDER BY source_id) AS ids "
        "FROM core.company_source_ids WHERE company_id = %(id)s GROUP BY source ORDER BY source",
        {"id": company_id})
    contacts = run.rows(
        "SELECT name, job_title, email, phone FROM core.contacts WHERE company_id = %(id)s "
        "ORDER BY lower(name), id LIMIT %(most)s", {"id": company_id, "most": CONTACTS})
    double = found[0].pop("may_be_double")
    return with_notes({**found[0], "contacts": contacts, "systems": systems},
                      run.text(WARNINGS["may_be_double"]) if double else None)


# -- texts and fields ---------------------------------------------------------


def _title(action: Action, tool: Tool[Any], language: str) -> str:
    titles = action.title or (tool.declared.title if tool.declared else None)
    # `config check` sees to it that there is one.
    return titles[language] if titles else action.id


def _field(name: str, param: Param, language: str) -> Result:
    """What the app needs to ask for one parameter."""
    if isinstance(param, CompanyParam):
        return _company_field(name, not param.optional, param.title, language)
    found: Result = {
        "name": name, "type": param.type,
        "title": param.title[language] if param.title else i18n.column(language, name),
        "required": param.default is None}
    if param.default is not None:
        found["default"] = param.default
    if isinstance(param, IntegerParam | DecimalParam):
        found |= {"min": param.min, "max": param.max}
    if isinstance(param, StringParam):
        found |= {"choices": param.choices} if param.choices else {"max_length": param.max_length}
    return found


def _company_field(name: str, required: bool, title: Mapping[str, str] | None,
                   language: str) -> Result:
    return {"name": name, "type": "company", "required": required,
            "title": title[language] if title else i18n.column(language, "company")}


def wrong_args(action: Action, tool: Tool[Any]) -> list[tuple[str, str]]:
    """What is wrong with the `args` of a button: which one, and why."""
    given = dict(action.args)
    if tool.company:
        given.setdefault(tool.company, 1)  # it is asked for
    try:
        tool.args.model_validate(given)
    except ValidationError as e:
        # A declared parameter that is not given becomes a field.
        return [(format_path(error["loc"]), error["msg"].removeprefix("Value error, "))
                for error in e.errors(include_url=False)
                if not (error["type"] == "missing" and (tool.declared or tool.fields))]
    return []


def asked_first(action: Action, tool: Tool[Any]) -> list[str]:
    """What somebody has to fill in before the list of a button is there."""
    try:
        tool.args.model_validate(action.args)
    except ValidationError as e:
        return [format_path(error["loc"]) for error in e.errors(include_url=False)
                if error["type"] == "missing"]
    return []


# -- the export ---------------------------------------------------------------


def _csv(found: _Found, tool: Tool[Any], language: str) -> str:
    """As a spreadsheet of that language opens it: where the comma is the decimal mark, columns
    are separated by semicolons. The mark at the start tells it that the text is UTF-8."""
    found = found.without(
        [name for name, kind in found.kinds.items() if kind in ("company", "document")])
    mark = i18n.LANGUAGES[language].numbers.decimal
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";" if mark == "," else ",")
    writer.writerow(_safe(heading["title"]) for heading in found.headings(tool, language))
    for row in found.rows:
        writer.writerow(_cell(value, mark, language) for value in row)
    return "\ufeff" + out.getvalue()


def _cell(value: object, mark: str, language: str) -> str:
    match value:
        case None:
            return ""
        case bool():
            return i18n.t(language, "common.yes" if value else "common.no")
        case int() | float() | Decimal():
            return str(value).replace(".", mark)
        case datetime():
            return value.isoformat(" ", "seconds")
        case date():
            return value.isoformat()
        case list():
            return _safe(", ".join(map(str, value)))
    return _safe(str(value))


def _safe(text: str) -> str:
    """A name such as `=HYPERLINK(...)` comes from outside, and a spreadsheet would run it."""
    return f"'{text}" if text.lstrip().startswith(("=", "+", "-", "@")) else text
