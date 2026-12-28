"""Runs a tool declared in ``tools/<name>.yaml``: fixed SQL, with its parameters bound."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row
from pydantic import Field, create_model

from ..config.tools import (
    BooleanParam,
    CompanyParam,
    DateParam,
    DecimalParam,
    DeclaredTool,
    IntegerParam,
    Param,
    StringParam,
    replace_params,
    subquery,
)
from ..db.roles import VIEW_READER
from ..db.settings import Database
from ..metrics.views import BUILT_IN
from .registry import Args, Result, Run, Tool, ToolError, exact
from .sql_check import views_read

_TYPES = {"integer": "integer", "decimal": "numeric", "string": "text", "date": "date",
          "boolean": "boolean", "company": "bigint"}

#: PostgreSQL's number for a type → what a column is to whoever shows it. The rest is text.
_KINDS = {20: "integer", 21: "integer", 23: "integer", 700: "number", 701: "number",
          1700: "number", 1082: "date", 1114: "time", 1184: "time", 16: "boolean",
          1009: "list", 1015: "list"}


def tool(declared: DeclaredTool) -> Tool[Args]:
    query = bound(declared)
    read = views_read(declared.sql)

    def run(run: Run, args: Args) -> Result:
        return _run(run, declared, query, args)

    return Tool(
        declared.name, declared.description, _args(declared), run,
        tuple(sorted(name.removeprefix("v_") for name in read - BUILT_IN.keys())),
        tuple(sorted(read & BUILT_IN.keys())), f"tools/{declared.name}.yaml", declared=declared,
        company=next((name for name, param in declared.params.items()
                      if isinstance(param, CompanyParam)), None))


def _run(run: Run, declared: DeclaredTool, query: str, args: Args) -> Result:
    given = args.model_dump(by_alias=True)
    limit = min(declared.limit, run.max_rows)
    only_views(run.conn)
    # A cursor takes one query only, and none that writes.
    with psycopg.ServerCursor(run.conn, "declared_tool", row_factory=tuple_row) as cur:
        cur.execute(query, given)
        found = cur.fetchmany(limit + 1)
        names = [column.name for column in cur.description or ()]
    _no_name_twice(names)
    rows = [dict(zip(names, row, strict=True)) for row in found[:limit]]
    result: Result = {"arguments": given, "rows": rows, "count": len(rows)}
    if len(found) > limit:
        result |= {"more": True, "notes": [run.text("note.more_rows", shown=limit)]}
    return result


def _no_name_twice(names: Iterable[str]) -> None:
    if twice := [name for name, number in Counter(names).items() if number > 1]:
        raise ToolError(f"the SQL of this tool returns two columns called {twice[0]}")


def only_views(conn: psycopg.Connection) -> None:
    """Until the transaction ends. The role can read the views and nothing else."""
    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(VIEW_READER)))


def columns(conn: psycopg.Connection, declared: DeclaredTool, query: sql.Composable,
            given: Mapping[str, object]) -> dict[str, str]:
    """The columns of ``query`` and what each is, without reading a row."""
    cur = conn.execute(sql.SQL("SELECT * FROM {} q LIMIT 0").format(query), given)
    found = [(column.name, _KINDS.get(column.type_code, "text"))
             for column in cur.description or ()]
    _no_name_twice(name for name, _ in found)
    kinds = dict(found)
    for name in declared.totals:
        if name not in kinds:
            raise ToolError(f"`totals` names the column {name}, which the SQL does not return")
        if kinds[name] not in ("integer", "number"):
            raise ToolError(f"`totals` names the column {name}, which is not a number")
    return kinds


def unusable(db: Database, tools: Iterable[DeclaredTool]) -> dict[str, str]:
    """The tools whose SQL does not fit the views, such as one with a misspelt column. Nothing
    is read: PostgreSQL only plans the query, with empty parameters."""
    found = {}
    with db.connect() as conn:
        for declared in tools:
            types = {name: _type_of(declared, name) for name in declared.params}
            query = replace_params(declared.sql, _nothing(types), str)
            try:
                with conn.transaction():
                    only_views(conn)
                    conn.execute(f"EXPLAIN {query}", prepare=True)
                    columns(conn, declared, whole(declared), dict.fromkeys(declared.params))
            except ToolError as e:
                found[declared.name] = str(e)
            except psycopg.Error as e:
                found[declared.name] = e.diag.message_primary or type(e).__name__
    return found


def _nothing(types: Mapping[str, str]) -> Callable[[str], str]:
    return lambda name: f"NULL::{types[name]}"


def _type_of(declared: DeclaredTool, name: str) -> str:
    param = declared.params[name]
    if isinstance(param, IntegerParam) and max(abs(param.min), abs(param.max)) >= 2**31:
        return "bigint"  # which functions such as make_interval() do not take
    return _TYPES[param.type]


def whole(declared: DeclaredTool) -> sql.Composable:
    """The query in brackets, to be read from. The line break ends a comment it may end in."""
    return sql.SQL("({}\n)").format(sql.SQL(bound(declared, subquery(declared.sql))))


def bound(declared: DeclaredTool, text: str | None = None) -> str:
    """The SQL as psycopg takes it: a parameter with its type, and every other % doubled."""
    return replace_params(
        text or declared.sql,
        lambda name: f"%({name})s::{_type_of(declared, name)}",
        lambda text: text.replace("%", "%%"))


def _args(declared: DeclaredTool) -> type[Args]:
    fields: dict[str, Any] = {}
    for name, param in declared.params.items():
        default: object = ...
        if param.default is not None:
            default = (exact(param.default) if isinstance(param, DecimalParam)
                       else param.default)
        # An alias, since a name such as `json` or `copy` is taken in every pydantic model.
        description = param.description
        if isinstance(param, CompanyParam):
            description = description or "The id from find_company."
            default = None if param.optional else default
        fields[f"param_{name}"] = (
            _type(param), Field(default, alias=name, description=description))
    return create_model(f"{declared.name}_args", __base__=Args, **fields)


def _type(param: Param) -> Any:
    match param:
        case IntegerParam():
            return Annotated[int, Field(ge=param.min, le=param.max)]
        case DecimalParam():
            return Annotated[Decimal, Field(ge=exact(param.min), le=exact(param.max))]
        case StringParam(choices=[_, *_] as choices):
            return Literal[tuple(choices)]
        case StringParam():
            return Annotated[str, Field(max_length=param.max_length)]
        case DateParam():
            return date
        case BooleanParam():
            return bool
        case CompanyParam():
            id = Annotated[int, Field(ge=1, le=2**63 - 1)]
            return id | None if param.optional else id
