"""What the scheduled jobs have in common: a row in the audit, and one run at a time."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .db.settings import Database, DatabaseError


class Busy(Exception):
    """Another run is still going."""


@contextmanager
def recorded(db: Database, job: str) -> Iterator[tuple[psycopg.Connection, int, Any]]:
    """The row of a scheduled job in the audit, and the lock that keeps a second one away."""
    with db.connect("audit_writer") as conn:
        found = conn.execute("SELECT pg_try_advisory_lock(hashtext('mela job'), hashtext(%s))",
                             (job,)).fetchone()
        if found != (True,):
            raise Busy(f"another run of the {job} is still going")
        try:
            conn.execute("UPDATE audit.job_runs SET status = 'failed', finished_at = now(), "
                         "error = 'the run was interrupted' WHERE job = %s AND status = 'running'",
                         (job,))
            row = conn.execute("INSERT INTO audit.job_runs (job) VALUES (%s) RETURNING id",
                               (job,)).fetchone()
        except (psycopg.errors.UndefinedTable, psycopg.errors.InsufficientPrivilege):
            raise DatabaseError(
                f"{db} is not up to date; run: mela-company-desk db migrate") from None
        assert row is not None
        id: int = row[0]

        def done(counts: Mapping[str, Any], error: str | None) -> None:
            conn.execute(
                "UPDATE audit.job_runs SET status = %s, finished_at = now(), counts = %s, "
                "error = %s WHERE id = %s",
                ("failed" if error else "ok", Jsonb(counts), error and error[:1000], id))
        try:
            yield conn, id, done
        except BaseException as e:
            if not conn.broken:
                done({}, str(e) if isinstance(e, DatabaseError) else type(e).__name__)
            raise
