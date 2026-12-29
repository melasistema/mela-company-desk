"""The buttons of ``desk.yaml``: whole lists, sorted and paged, without a model.

A button runs its tool through the registry, so the roles, the read-only access, the time limit
and the audit are those of every call. What differs is the size: a model gets an extract, a
person the whole list, with totals that the database works out over all of it.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from psycopg import sql
from psycopg.rows import tuple_row
from pydantic import ValidationError

from .. import i18n
from ..config.desk import Action
from ..config.errors import format_path, suggestion
from ..config.loader import Config
from ..config.tools import CompanyParam, DecimalParam, IntegerParam, Param, StringParam
from ..metrics.views import COMPANIES, OPEN_INVOICES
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

#: Columns that warn about a row, and what is said if any row of the list has one set. Where none
#: does, the column is left out.
_WARNINGS = {
    "unconfirmed": "note.unconfirmed",
    "paid_in_other_currency": "note.other_currency",
    "may_be_double": "note.same_company",
}
#: Whoever may use this tool may also open the page of a company.
_FINDER = "find_company"
# Not a name that a query is likely to have.
_PLACE = "$place"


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
        that has none left."""
        desk = self._config.desk
        companies = isinstance(self._registry.button(_FINDER, caller.roles), Tool)
        documents = isinstance(self._registry.button("get_document", caller.roles), Tool)
        may = {"companies": companies, "documents": documents}
        if desk is None:
            return {"sections": [], "company_page": [], **may}
        places: dict[int | None, list[Result]] = {}
        for _, section, action in desk.actions():
            tool = self._registry.button(action.tool, caller.roles)
            if isinstance(tool, Tool):
                places.setdefault(section, []).append(self._described(action, tool, caller))
        return {
            "sections": [
                {"title": section.title[caller.language], "buttons": places[i]}
                for i, section in enumerate(desk.sections) if i in places],
            "company_page": places.get(None, []), **may}

    def _described(self, action: Action, tool: Tool[Any], caller: Caller) -> Result:
        language = caller.language
        found: Result = {"name": action.id, "title": _title(action, tool, language)}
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
            page: int = 1, order: Order | None = None) -> Outcome:
        """One page of the list as JSON, with the totals of the whole list."""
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
        return self._recorded(caller, name, arguments, {"page": page}, order, work)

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
        own = tool.declared.columns if tool.declared else {}
        return [{"name": name, "type": kind,
                 "title": own[name][language] if name in own else i18n.column(language, name)}
                for name, kind in self.kinds.items()]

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

    warnings = [name for name in _WARNINGS if kinds.get(name) == "boolean"]
    totals = tool.declared.totals
    currency = "currency" in kinds
    chosen = [sql.SQL("count(*)"),
              *(sql.SQL("coalesce(bool_or({}), false)").format(_name(n)) for n in warnings),
              *(sql.SQL("sum({})").format(_name(n)) for n in totals)]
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
        rows = cur.execute(head + sql.SQL(
            ", placed AS (SELECT *, row_number() OVER () AS {place} FROM list) "
            "SELECT * FROM placed ORDER BY {by}{place} LIMIT {limit} OFFSET {offset}").format(
                place=sql.Identifier(_PLACE), by=by, limit=sql.Literal(limit),
                offset=sql.Literal(offset or 0)), given).fetchall()

    found = _Found(
        _with_company(kinds), [row[:-1] for row in rows], count,
        [{"currency": group[0], "count": group[1],
          "sums": dict(zip(totals, group[2 + len(warnings):], strict=True))}
         for group in groups if totals and group[1]], notes)
    raised = {name for i, name in enumerate(warnings) if any(group[2 + i] for group in groups)}
    found.notes += [run.text(_WARNINGS[name]) for name in warnings if name in raised]
    return found.without(set(warnings) - raised)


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
    kinds: dict[str, str] = {}
    for row in given:
        for name, value in row.items():
            if value is not None and not isinstance(value, list | dict):
                kinds.setdefault(name, _kind(value))
    # In the order of the tool, also where the first row lacks a value.
    kinds = {name: kinds[name] for row in given for name in row if name in kinds}
    if order and given:
        _known(order.column, kinds)
        key = order.column
        there = [row for row in given if row.get(key) is not None]
        there.sort(key=lambda row: row[key], reverse=order.descending)
        given = [*there, *(row for row in given if row.get(key) is None)]
    start = offset or 0
    return _Found(
        _with_company(kinds),
        [tuple(row.get(name) for name in kinds) for row in given[start:start + limit]],
        len(given), [], list(result.get("notes", [])))


def _kind(value: object) -> str:
    match value:
        case bool():
            return "boolean"
        case int():
            return "integer"
        case Decimal() | float():
            return "number"
        case datetime():
            return "time"
        case date():
            return "date"
    return "text"


def _with_company(kinds: Mapping[str, str]) -> dict[str, str]:
    """The id of a company or a document is there to open it, and not to be read."""
    ids = {"company_id": "company", "document_id": "document"}
    return {name: ids.get(name, kind) for name, kind in kinds.items()}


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
    double = found[0].pop("may_be_double")
    return with_notes({**found[0], "systems": systems},
                      run.text(_WARNINGS["may_be_double"]) if double else None)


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
