"""Applies the numbered SQL files in ``migrations/``, each one once.

Forward only: a mistake is corrected by a new file. An applied file is never edited, and its
checksum is kept to notice when one was.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from ..metrics import views as metric_views
from .roles import apply_roles
from .settings import Database, DatabaseError

FOLDER = Path(__file__).parent / "migrations"
_FILE = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")
# Any number does, as long as every run asks for the same one.
_LOCK = 7_305_112_026


@dataclass(frozen=True)
class Migration:
    name: str
    sql: bytes

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql).hexdigest()


def migrations(folder: Path = FOLDER) -> list[Migration]:
    found = []
    for number, path in enumerate(sorted(folder.glob("*.sql")), start=1):
        match = _FILE.fullmatch(path.name)
        if not match or int(match[1]) != number:
            raise DatabaseError(
                f"{path.name}: migrations are named NNNN_name.sql and numbered without gaps; "
                f"expected number {number:04}")
        # The same checksum whatever line endings git checked the file out with.
        found.append(Migration(path.name, path.read_bytes().replace(b"\r\n", b"\n")))
    return found


@dataclass(frozen=True)
class Result:
    applied: list[str]
    #: The metric views that were created or changed.
    views: list[str]
    #: Roles that cannot log in, because their password is not set.
    without_password: list[str]


def migrate(db: Database, files: Sequence[Migration] | None = None,
            views: Mapping[str, sql.Composable] | None = None) -> Result:
    """All or nothing. Without ``views`` those in the database stay as they are."""
    files = migrations() if files is None else files
    with db.connect() as conn:
        # Held until the connection closes, so a second run waits for this one.
        conn.execute("SELECT pg_advisory_lock(%s)", (_LOCK,))
        with conn.transaction():
            applied, changed = _update(conn, files, views)
        try:
            without_password = apply_roles(conn, db)
        except psycopg.Error as e:
            raise DatabaseError(f"cannot set up the database roles: {_reason(e)}") from None
    return Result(applied, changed, without_password)


def _update(conn: psycopg.Connection, files: Sequence[Migration],
            views: Mapping[str, sql.Composable] | None) -> tuple[list[str], list[str]]:
    before = metric_views.current(conn)
    if views is None:
        return _apply(conn, files), []
    changed = [name for name, definition in views.items()
               if before.get(name) != metric_views.fingerprint(definition)]
    if not changed and before.keys() == views.keys() and not _waiting(conn, files):
        return _apply(conn, files), []  # which also checks the files that were applied
    # A migration may change a table that a view reads.
    metric_views.drop(conn)
    applied = _apply(conn, files)
    metric_views.create(conn, views)
    return applied, changed


def _waiting(conn: psycopg.Connection, files: Sequence[Migration]) -> bool:
    if conn.execute("SELECT to_regclass('public.schema_migrations')").fetchone() == (None,):
        return True
    done = {name for (name,) in conn.execute("SELECT name FROM public.schema_migrations")}
    return any(file.name not in done for file in files)


def _apply(conn: psycopg.Connection, files: Sequence[Migration]) -> list[str]:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS public.schema_migrations (
            name       text PRIMARY KEY,
            checksum   text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now()
        )""")
    done: dict[str, str] = dict(
        conn.execute("SELECT name, checksum FROM public.schema_migrations").fetchall())

    if unknown := sorted(done.keys() - {f.name for f in files}):
        raise DatabaseError(
            f"the database has migrations this version does not know ({', '.join(unknown)}); "
            "it was set up by a newer version")
    for file in files:
        if file.name in done and done[file.name] != file.checksum:
            raise DatabaseError(
                f"{file.name} was edited after it was applied; put it back and write a new "
                "migration instead")

    applied = []
    for file in files:
        if file.name in done:
            continue
        try:
            with conn.transaction():
                conn.execute(file.sql)
                conn.execute(
                    "INSERT INTO public.schema_migrations (name, checksum) VALUES (%s, %s)",
                    (file.name, file.checksum))
        except psycopg.Error as e:
            raise DatabaseError(
                f"{file.name} failed and was undone: {_reason(e)}") from None
        applied.append(file.name)
    return applied


def _reason(error: psycopg.Error) -> str:
    return error.diag.message_primary or type(error).__name__
