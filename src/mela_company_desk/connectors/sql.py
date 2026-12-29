"""``kind: sql``: a table or a query per entity, in a PostgreSQL database.

It reads in one transaction, so that invoices and their lines are from the same moment. The
transaction is read-only and is never committed. What the user of the source may do is still the
best guard, so it should be one that can only read.
"""

from __future__ import annotations

from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

import psycopg
from psycopg import conninfo, sql

from ..config.connectors import ConnectorBase, SqlConnector, SqlEntity
from ..config.errors import suggestion
from .base import RawRecord, Setting, SourceError, SourceInfo, Watermark
from .mapped import Incremental, Line, Mark
from .mapping import Cell, CellError, Mapper

#: A limit per batch of rows, so that a query gone wrong does not hold the source up for hours.
_TIMEOUT = "10min"
_BATCH = 5000


def problem(query: str, incremental: bool) -> str | None:
    """What is wrong with the ``query`` of an entity, if anything."""
    # Imported here: only a folder with SQL in it needs the parser.
    from ..tools.sql_check import only_reads

    found = only_reads(query)
    if isinstance(found, str):
        return found
    if incremental and any(found.args.get(part) for part in ("limit", "offset", "fetch")):
        return ("has a LIMIT, which would hide what changed; leave it out, or leave out "
                "`watermark`")
    return None


class SqlReader(Incremental):
    kind: ClassVar[str] = "sql"
    settings: ClassVar[type[ConnectorBase]] = SqlConnector
    unmarked_comes_again: ClassVar[bool] = True

    def __init__(self, settings: SqlConnector, setting: Setting) -> None:
        super().__init__(settings.entities, setting)
        self._settings = settings
        self._timezone = setting.company.timezone

    def discover(self) -> SourceInfo:
        found = []
        with self._open() as conn:
            for entity, mapping in self._settings.entities.items():
                self._check(conn, entity, mapping)
                found.append(f"{entity}: can be read")
            if _may_write(conn):
                found.append("its user may also write; one that can only read is safer")
        return SourceInfo(found)

    def extract(self, since: Mapping[str, Watermark]) -> Iterator[RawRecord]:
        with self._open() as conn:
            for entity, mapping in self._settings.entities.items():
                mapper = self._mappers[entity]
                lines = self._read(conn, entity, mapping, self._start(entity, since))
                yield from self._group(mapper, lines)

    def _read(self, conn: psycopg.Connection, entity: str, mapping: SqlEntity,
              start: Mark | None) -> Iterator[Line]:
        self._check(conn, entity, mapping)
        mapper, column = self._mappers[entity], mapping.watermark
        columns = self._columns(entity, mapping)
        query = sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(map(sql.Identifier, columns)), _source(mapping))
        if column is not None and start is not None:
            # One without a value would never be found by its time, so it is read every time.
            query += sql.SQL(" WHERE {0} >= {1} OR {0} IS NULL").format(
                sql.Identifier(column), sql.Literal(start))
        with conn.cursor(name="mela_sync") as cur:
            cur.itersize = _BATCH
            cur.execute(query)
            for number, values in enumerate(cur, start=1):
                row = {name: _cell(value) for name, value in zip(columns, values, strict=True)}
                mark = None if column is None else self._mark(
                    entity, column, values[columns.index(column)])
                self._saw(entity, mark)
                yield Line(_origin(mapper, row, number), row, mark)

    def _columns(self, entity: str, mapping: SqlEntity) -> list[str]:
        return list(dict.fromkeys([
            *self._mappers[entity].columns, *([mapping.watermark] if mapping.watermark else [])]))

    def _check(self, conn: psycopg.Connection, entity: str, mapping: SqlEntity) -> None:
        if mapping.query and (wrong := problem(mapping.query, bool(mapping.watermark))):
            raise SourceError(f"{entity}: the query {wrong}")
        try:
            described = conn.execute(
                sql.SQL("SELECT * FROM {} LIMIT 0").format(_source(mapping))).description
        except psycopg.Error as e:
            raise SourceError(f"{entity}: {_reason(e)}") from None
        names = [column.name for column in described or ()]
        for column in self._columns(entity, mapping):
            if names.count(column) > 1:
                raise SourceError(f'{entity}: the query has more than one column "{column}"')
            if column not in names:
                raise SourceError(f'{entity}: there is no column "{column}"'
                                  f"{suggestion(column, names)}. The columns: "
                                  f"{', '.join(names)[:300]}")

    @staticmethod
    def _mark(entity: str, column: str, value: Any) -> Mark | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, date | int):
            raise SourceError(f'{entity}: the watermark "{column}" should be a time, a date or a '
                              "whole number")
        return value

    @contextmanager
    def _open(self) -> Generator[psycopg.Connection]:
        try:
            with self._connect() as conn:
                conn.read_only = True
                conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                conn.execute("SELECT set_config('statement_timeout', %s, true), "
                             "set_config('lock_timeout', '30s', true), "
                             "set_config('TimeZone', %s, true)", (_TIMEOUT, self._timezone))
                try:
                    yield conn
                finally:
                    conn.close()  # never a commit
        except psycopg.Error as e:
            raise SourceError(_reason(e)) from None

    def _connect(self) -> psycopg.Connection:
        url = self._settings.connection.get_secret_value()
        if not url.startswith(("postgresql://", "postgres://")):
            raise SourceError("`connection` should be postgresql://user:password@host:port/database;"
                              " other databases cannot be read yet")
        try:
            params: dict[str, Any] = dict(conninfo.conninfo_to_dict(url))
        except psycopg.Error:  # its message repeats part of the URL
            params = {}
        # An "@" left in the host means a password with an unescaped "@": say nothing of it.
        if not params.get("host") or "@" in str(params["host"]):
            raise SourceError("`connection` is not a valid address; special characters in the "
                              "password are written as %XX")
        params.setdefault("connect_timeout", 10)
        params.setdefault("application_name", "mela-company-desk")
        try:
            # Without prepared statements, which some connection poolers do not carry over.
            return psycopg.connect(**params, prepare_threshold=None)
        except psycopg.OperationalError as e:
            raise SourceError(f"cannot connect ({' '.join(str(e).split())})") from None


def _source(mapping: SqlEntity) -> sql.Composable:
    if mapping.table is not None:
        return sql.Identifier(*mapping.table.split("."))
    # On lines of its own: the query may end in a comment.
    query = (mapping.query or "").strip().rstrip(";")
    return sql.SQL("(\n{}\n) AS source").format(sql.SQL(query))


def _origin(mapper: Mapper, row: Mapping[str, Cell], number: int) -> str:
    ids: Sequence[Cell] = [row[column] for column in mapper.id_columns]
    if any(isinstance(cell, CellError) or cell in (None, "") for cell in ids):
        return f"row {number}"
    return "|".join(str(cell) for cell in ids)


def _cell(value: Any) -> Cell:
    if isinstance(value, float):
        return Decimal(repr(value))
    if value is None or isinstance(value, str | bool | int | Decimal | date):
        return value
    if isinstance(value, bytes | list | dict | tuple):
        return CellError("holds something that is not one value")
    return str(value)


def _may_write(conn: psycopg.Connection) -> bool:
    return conn.execute("""
        SELECT EXISTS (
            SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p') AND n.nspname !~ '^(pg_|information_schema)'
                AND has_schema_privilege(n.oid, 'USAGE')
                AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE'))
        """).fetchone() == (True,)


def _reason(error: psycopg.Error) -> str:
    """Class 42 is about names and rights. Other messages can repeat a value of the source."""
    if (error.sqlstate or "").startswith("42") and error.diag.message_primary:
        return f"the database says: {error.diag.message_primary}"
    if isinstance(error, psycopg.errors.QueryCanceled):
        return f"the database took longer than {_TIMEOUT}"
    if isinstance(error, psycopg.errors.LockNotAvailable):
        return "a table is locked by another program"
    if error.sqlstate is None and isinstance(error, psycopg.OperationalError):
        return "the connection was lost"
    return f"the database gave an error ({type(error).__name__})"


