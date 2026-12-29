"""How fresh the data is: when each source was last read, and whether the last try worked."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

from ..config.connectors import ConnectorBase
from ..db.settings import Database, DatabaseError
from ..timetable import expected_by

# A run that is still going, or that crashed, says nothing yet: the one before it counts.
_SOURCES = """
    SELECT c.name, coalesce(last.status, 'never') AS status, good.finished_at AS synced_at
    FROM unnest(%(names)s::text[]) WITH ORDINALITY c (name, place)
    LEFT JOIN LATERAL (
        SELECT status FROM audit.sync_runs r
        WHERE r.connector = c.name AND r.status <> 'running' ORDER BY id DESC LIMIT 1
    ) last ON true
    LEFT JOIN LATERAL (
        SELECT finished_at FROM audit.sync_runs r
        WHERE r.connector = c.name AND r.status = 'ok' ORDER BY id DESC LIMIT 1
    ) good ON true
    ORDER BY c.place"""

# What was read is seen only once it is put together into the master records.
_LOAD = """
    SELECT coalesce((SELECT status FROM audit.load_runs WHERE status <> 'running'
                     ORDER BY id DESC LIMIT 1), 'never') AS status,
        (SELECT finished_at FROM audit.load_runs WHERE status = 'ok'
         ORDER BY id DESC LIMIT 1) AS loaded_at"""


def status(db: Database, connectors: Sequence[ConnectorBase], timezone: str,
           zone: ZoneInfo) -> dict[str, Any]:
    """A source is ``stale`` once a scheduled sync of it was missed. Times are the
    company's, and ``zone`` is that of the schedules. Why a run failed is for
    the log and the command line."""
    try:
        with db.connect("audit_writer") as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT set_config('TimeZone', %s, false)", (timezone,))
            sources = cur.execute(_SOURCES, {"names": [c.name for c in connectors]}).fetchall()
            now = datetime.now(UTC)
            for source, connector in zip(sources, connectors, strict=True):
                source["stale"] = source["synced_at"] is not None and now > expected_by(
                    connector.schedule, source["synced_at"], zone)
            return {"sources": sources, "load": cur.execute(_LOAD).fetchone()}
    except (psycopg.errors.InsufficientPrivilege, psycopg.errors.UndefinedTable,
            psycopg.errors.InvalidSchemaName) as e:
        raise OutOfDate(f"{db} is not up to date ({e.diag.message_primary}); "
                        "run: mela-company-desk db migrate") from None


class OutOfDate(DatabaseError):
    """The database lacks a table or a right that this version needs."""
