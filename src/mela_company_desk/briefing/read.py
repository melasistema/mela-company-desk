"""Gives a briefing to whoever may use every tool that it is made of. For anybody else, and
where none was written yet, there is none."""

from __future__ import annotations

from datetime import date
from typing import Any

import psycopg
from psycopg.rows import dict_row

from ..config.loader import Config
from ..db.settings import Database, DatabaseError
from ..tools.registry import Caller, NotThere, Outcome, Registry, ToolError, as_json

#: A year of weekly ones.
_LISTED = 53
#: Says that this caller may read it. It has to be in every query on this table.
_MAY = "tools <@ %(may)s::text[]"
_MISSING = (psycopg.errors.UndefinedTable, psycopg.errors.InsufficientPrivilege,
            psycopg.errors.InvalidSchemaName)


def latest(db: Database, registry: Registry, caller: Caller) -> date | None:
    """The day of the last one that this caller may read."""
    try:
        with db.connect("tool_reader") as conn:
            found = conn.execute(f"SELECT as_of FROM reports.briefings WHERE {_MAY} "
                                 "ORDER BY run_id DESC, id LIMIT 1",
                                 _may(registry, caller)).fetchone()
            return found[0] if found else None
    except (*_MISSING, DatabaseError):
        return None  # what is wrong is said by whatever needs the database, and not by the desk


def read(db: Database, config: Config, registry: Registry, caller: Caller,
         id: int | None = None) -> Outcome:
    """One of them, or the latest in the caller's language, or else in another one."""
    assert config.company
    timezone = config.company.timezone
    params = {**_may(registry, caller), "language": caller.language, "id": id, "most": _LISTED}

    def work() -> str:
        with db.connect("tool_reader") as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT set_config('TimeZone', %s, false)", (timezone,))
            try:
                listed = cur.execute(f"""
                    SELECT DISTINCT ON (run_id) id, as_of, created_at FROM reports.briefings
                    WHERE {_MAY} ORDER BY run_id DESC, language = %(language)s DESC, id
                    LIMIT %(most)s""", params).fetchall()
                found = cur.execute(f"""
                    SELECT id, as_of, created_at, language, model, content FROM reports.briefings
                    WHERE {_MAY} AND id = %(wanted)s""", params | {
                        "wanted": id if id is not None else listed[0]["id"] if listed else None,
                    }).fetchone()
            except _MISSING:
                raise ToolError("the database has no briefings yet; somebody has to run: "
                                "mela-company-desk db migrate", "outdated") from None
        if found is None:
            raise NotThere("no such briefing for these roles")
        content: dict[str, Any] = found.pop("content")
        return as_json({**found, **content, "all": listed})

    return registry.recorded(
        caller, "briefing", {} if id is None else {"id": id}, work, lambda: "there is no briefing")


def _may(registry: Registry, caller: Caller) -> dict[str, Any]:
    return {"may": [tool.name for tool in registry.tools(caller.roles)]}
