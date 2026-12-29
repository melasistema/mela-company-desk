"""Reads the SQL of a declared tool, to refuse what it must not do before it is ever run.

The database refuses the same things again: the tool runs as a role that may only read the
views. This check is there to say it early, and in words that name the view.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from typing import Literal

import sqlglot
from sqlglot import exp

from ..config.errors import suggestion

_FORBIDDEN = (exp.Into, exp.Lock, exp.DML, exp.DDL, exp.Command)
# They run SQL from a text, change a setting such as the role, or look into the server.
_FUNCTIONS = re.compile(r"set_config|dblink.*|lo_.*|pg_.*|.*_to_xml(schema|_and_xmlschema)?")

Found = tuple[Literal["error", "warning"], str]


def problems(sql: str, views: Collection[str] | None, amounts: Collection[str]) -> Iterator[Found]:
    """``views`` are the names that exist in ``core``, or None if they are not known, and
    ``amounts`` the columns that hold money."""
    query = only_reads(sql)
    if isinstance(query, str):
        yield "error", query
        return
    for function in query.find_all(exp.Anonymous):
        if _FUNCTIONS.fullmatch(function.name.lower()):
            yield "error", f"may not call {function.name.lower()}()"

    read = tables(query)
    if not read:
        yield "error", "should read one of the views in core"
    for schema, name in sorted(read):
        if schema != "core" or not name.startswith("v_"):
            yield "error", (f"may only read the views core.v_...; it names "
                            f"{f'{schema}.' if schema else ''}{name}")
        elif views is not None and name not in views:
            yield "error", f"there is no view core.{name}{suggestion(name, views)}"
    columns = {column.name.lower() for column in query.find_all(exp.Column)}
    if columns & set(amounts) and "currency" not in columns and not query.find(exp.Star):
        yield "warning", ("reads amounts and never mentions `currency`; amounts in different "
                          "currencies would be added up or look alike")


def only_reads(sql: str) -> exp.Query | str:
    """The query, or what is wrong with it. Also for the queries of a connector."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except sqlglot.errors.SqlglotError as e:
        line = getattr(e, "errors", None) and e.errors[0].get("line")  # type: ignore[attr-defined]
        return "is not SQL that can be read" + (f" (line {line})" if line else "")
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        return "should be one SELECT"
    query = statements[0]
    # A SELECT is a statement too, and DDL to sqlglot, so only what is not a query counts.
    if any(not isinstance(node, exp.Query) for node in query.find_all(*_FORBIDDEN)):
        return "may only read: no INTO, no FOR UPDATE, and nothing that writes"
    return query


def returned(sql: str) -> set[str] | None:
    """The columns of its result, or None if only the database can tell."""
    query = sqlglot.parse_one(sql, read="postgres")
    if not isinstance(query, exp.Query) or any(s.is_star for s in query.selects):
        return None
    return set(query.named_selects)


def tables(query: exp.Expr) -> set[tuple[str, str]]:
    """Schema and name of everything it reads, without its own WITH queries."""
    own = {cte.alias_or_name for cte in query.find_all(exp.CTE)}
    return {(table.db, table.name) for table in query.find_all(exp.Table)
            if isinstance(table.this, exp.Identifier) and (table.db or table.name not in own)}


def views_read(sql: str) -> set[str]:
    return {name for _, name in tables(sqlglot.parse_one(sql, read="postgres"))}
