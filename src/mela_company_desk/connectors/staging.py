"""The tables in ``staging``: one per connector and entity, shaped like the canonical model."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

from ..db.canonical import ENTITIES, SQL_TYPES
from .base import NotRead, StagingRow, Value


@dataclass(frozen=True)
class Rejected:
    entity: str
    origin: str
    error: NotRead
    #: The mark of its record.
    mark: Any = None


@dataclass(frozen=True)
class Placed:
    """A row, and where it was in the source."""

    row: StagingRow
    origin: str
    #: The mark of its record.
    mark: Any = None


def write(conn: psycopg.Connection, connector: str, run_id: str, full: bool,
          rows: Mapping[str, Mapping[str, Placed]],
          rejected: Sequence[Rejected]) -> dict[str, int]:
    """Brings the tables up to date, inside the caller's transaction. Returns the number of
    rows that changed, per entity. Nothing is deleted here."""
    _write_rejected(conn, connector, run_id, rejected)
    return {entity: _write(conn, f"{connector}_{entity}", entity, full, found,
                           [r for r in rejected if r.entity == entity])
            for entity, found in rows.items()}


def has_rows(conn: psycopg.Connection, connector: str, entity: str) -> bool:
    """Whether earlier syncs found any that are still there."""
    name = f"{connector}_{entity}"
    if not _exists(conn, name):
        return False
    return conn.execute(sql.SQL("SELECT FROM {} WHERE missing_since IS NULL LIMIT 1").format(
        sql.Identifier("staging", name))).fetchone() is not None


def vat_ids(conn: psycopg.Connection, connector: str) -> set[str | None]:
    """The VAT numbers of all companies in the tables of an e-invoice connector. None stands for
    a company without one, and for one that only an invoice names."""
    companies, invoices = (f"{connector}_{entity}" for entity in ("companies", "invoices"))
    if not _exists(conn, companies) or not _exists(conn, invoices):
        return set()
    return {number for (number,) in conn.execute(sql.SQL(
        "SELECT DISTINCT c.vat_id FROM {} c FULL JOIN {} i ON i.company = c.source_id").format(
            sql.Identifier("staging", companies), sql.Identifier("staging", invoices)))}


def delete_others(conn: psycopg.Connection, connector: str,
                  rows: Mapping[str, Mapping[str, Placed]]) -> dict[str, int]:
    """Deletes what is not among these rows, and returns how many, per entity. Only for demo
    data: see ``sync --renew-demo``."""
    return {entity: conn.execute(
                sql.SQL("DELETE FROM {} WHERE source_id <> ALL(%s)").format(
                    sql.Identifier("staging", f"{connector}_{entity}")), (list(found),)).rowcount
            for entity, found in rows.items() if _exists(conn, f"{connector}_{entity}")}


def _exists(conn: psycopg.Connection, name: str) -> bool:
    return conn.execute("SELECT FROM pg_tables WHERE schemaname = 'staging' AND tablename = %s",
                        (name,)).fetchone() is not None


def _write(conn: psycopg.Connection, name: str, entity: str, full: bool,
           rows: Mapping[str, Placed], rejected: Sequence[Rejected]) -> int:
    table = sql.Identifier("staging", name)
    fields = list(ENTITIES[entity])
    conn.execute(sql.SQL("""
        CREATE TABLE IF NOT EXISTS {} (
            source_id      text PRIMARY KEY,
            origin         text NOT NULL,
            row_hash       text NOT NULL,
            first_seen_at  timestamptz NOT NULL DEFAULT now(),
            changed_at     timestamptz NOT NULL DEFAULT now(),
            missing_since  timestamptz
        )""").format(table))
    for field, about in ENTITIES[entity].items():
        # A reference holds the id as the source writes it.
        kind = "text" if about.type == "reference" else SQL_TYPES[about.type]
        conn.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} {}").format(
            table, sql.Identifier(field), sql.SQL(kind)))

    known = {source_id: (row_hash, missing) for source_id, row_hash, missing in conn.execute(
        sql.SQL("SELECT source_id, row_hash, missing_since IS NOT NULL FROM {}").format(table))}
    changed = []
    for source_id, placed in rows.items():
        values = [placed.row.values.get(field) for field in fields]
        digest = _hash(fields, values)
        if known.get(source_id) != (digest, False):
            changed.append([source_id, placed.origin, digest, *values])
    columns = ["source_id", "origin", "row_hash", *fields]
    with conn.cursor() as cur:
        cur.executemany(sql.SQL("""
            INSERT INTO {} ({}) VALUES ({})
            ON CONFLICT (source_id) DO UPDATE
            SET {}, changed_at = now(), missing_since = NULL""").format(
                table, sql.SQL(", ").join(map(sql.Identifier, columns)),
                sql.SQL(", ").join(sql.Placeholder() * len(columns)),
                sql.SQL(", ").join(
                    sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(column))
                    for column in columns[1:])), changed)

    # A rejected row whose id could not be read might be any of those not found.
    if not full or any(r.error.source_id is None and not r.error.skipped for r in rejected):
        return len(changed)
    still_there = [*rows, *(r.error.source_id for r in rejected if r.error.source_id)]
    missing = conn.execute(sql.SQL("""
        UPDATE {} SET missing_since = now(), changed_at = now()
        WHERE missing_since IS NULL AND source_id <> ALL(%s)""").format(table), (still_there,))
    return len(changed) + missing.rowcount


def _hash(fields: Sequence[str], values: Sequence[Value]) -> str:
    # By name, so that a field added to the model later changes only the rows that have it.
    data = {f: str(v) for f, v in zip(fields, values, strict=True) if v is not None}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _write_rejected(conn: psycopg.Connection, connector: str, run_id: str,
                    rejected: Sequence[Rejected]) -> None:
    """The rows the latest run could not read."""
    table = sql.Identifier("staging", f"{connector}_rejected")
    conn.execute(sql.SQL("""
        CREATE TABLE IF NOT EXISTS {} (
            run_id       text NOT NULL,
            entity       text NOT NULL,
            origin       text NOT NULL,
            source_id    text,
            field        text,
            reason       text NOT NULL,
            rejected_at  timestamptz NOT NULL DEFAULT now()
        )""").format(table))
    conn.execute(sql.SQL("DELETE FROM {}").format(table))
    with conn.cursor() as cur:
        cur.executemany(sql.SQL(
            "INSERT INTO {} (run_id, entity, origin, source_id, field, reason) "
            "VALUES (%s, %s, %s, %s, %s, %s)").format(table),
            [(run_id, r.entity, r.origin, r.error.source_id, r.error.field or None,
              r.error.reason) for r in rejected if not r.error.skipped])
