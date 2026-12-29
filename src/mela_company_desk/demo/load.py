"""Puts the demo company into ``core``, and takes it out again.

It works only on a database that holds nothing else, so that invented figures never stand
beside real ones. Everything happens in one transaction, as ``core_writer``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

import psycopg
from psycopg import sql

from ..db.canonical import ENTITIES, column
from ..db.settings import Database, DatabaseError
from . import SOURCE
from .dataset import Dataset, build

#: The tables with a ``source`` of their own, each after those it refers to.
_TABLES = [entity for entity in ENTITIES if entity != "companies"]


def seed(db: Database, as_of: date, replace: bool = False) -> dict[str, int]:
    """Loads the data. Returns the number of rows per entity."""
    data = build(as_of)
    with _only_demo(db) as conn:
        if _present(conn):
            if not replace:
                raise DatabaseError(
                    f"{db} already holds the demo data; load it again with --replace")
            _delete(conn)
        _insert(conn, data)
    return {entity: len(rows) for entity, rows in data.items()}


def remove(db: Database) -> bool:
    """Whether there was anything to remove."""
    with _only_demo(db) as conn:
        found = _present(conn)
        _delete(conn)
    return found


@contextmanager
def _only_demo(db: Database) -> Iterator[psycopg.Connection]:
    with db.connect("core_writer") as conn:
        try:
            with conn.transaction():
                # Nobody else can add a company until this is done.
                conn.execute("LOCK TABLE core.companies, core.company_source_ids "
                             "IN SHARE ROW EXCLUSIVE MODE")
                if others := _others(conn):
                    raise DatabaseError(
                        f"{db} holds data that is not demo data ({', '.join(others)}); "
                        "nothing was changed")
                yield conn
        except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
            raise DatabaseError(
                f"{db} has no tables yet; run: mela-company-desk db migrate") from None
        except psycopg.Error as e:
            raise DatabaseError(
                f"nothing was changed: {e.diag.message_primary or type(e).__name__}") from None


def _others(conn: psycopg.Connection) -> list[str]:
    """The sources other than the demo, and companies that no source accounts for."""
    found: set[str] = set()
    for table in [*_TABLES, "company_source_ids"]:
        found.update(name for (name,) in conn.execute(
            sql.SQL("SELECT DISTINCT source FROM core.{} WHERE source <> %s").format(
                sql.Identifier(table)), (SOURCE,)))
    unlinked = conn.execute("""
        SELECT EXISTS (SELECT FROM core.companies c WHERE NOT EXISTS (
            SELECT FROM core.company_source_ids s WHERE s.company_id = c.id))""").fetchone()
    return [*sorted(found), *(["companies without a source"] if unlinked == (True,) else [])]


def _present(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT EXISTS (SELECT FROM core.companies)").fetchone() == (True,)


def _delete(conn: psycopg.Connection) -> None:
    for table in reversed(_TABLES):
        conn.execute(sql.SQL("DELETE FROM core.{} WHERE source = %s").format(
            sql.Identifier(table)), (SOURCE,))
    companies = [id for (id,) in conn.execute(
        "DELETE FROM core.company_source_ids WHERE source = %s RETURNING company_id", (SOURCE,))]
    conn.execute("DELETE FROM core.companies WHERE id = ANY(%s)", (companies,))


def _insert(conn: psycopg.Connection, data: Dataset) -> None:
    ids: dict[str, dict[object, int]] = {"companies": {}}
    for row in data["companies"]:
        fields = [name for name in row if name != "source_id"]
        new = conn.execute(
            sql.SQL("INSERT INTO core.companies ({}) VALUES ({}) RETURNING id").format(
                sql.SQL(", ").join(map(sql.Identifier, fields)),
                sql.SQL(", ").join(sql.Placeholder() * len(fields))),
            [row[name] for name in fields]).fetchone()
        assert new is not None
        ids["companies"][row["source_id"]] = new[0]

    with conn.cursor() as cur:
        links = [("companies", row["source_id"], row["source_id"], row["iban"])
                 for row in data["companies"]]
        links += [("accounts", row["source_id"], row["company"], None)
                  for row in data["accounts"]]
        cur.executemany(
            "INSERT INTO core.company_source_ids (source, entity, source_id, company_id, "
            "iban) VALUES (%s, %s, %s, %s, %s)",
            [(SOURCE, entity, source_id, ids["companies"][company], iban)
             for entity, source_id, company, iban in links])

        for entity in _TABLES:
            model = ENTITIES[entity]
            columns = ["source", "source_id", *(column(name, f) for name, f in model.items())]
            values = []
            for row in data[entity]:
                given: list[object] = [SOURCE, row["source_id"]]
                for name, field in model.items():
                    value = row[name]
                    given.append(ids[field.entity][value]
                                 if field.entity and value is not None else value)
                values.append(given)
            cur.executemany(
                sql.SQL("INSERT INTO core.{} ({}) VALUES ({})").format(
                    sql.Identifier(entity), sql.SQL(", ").join(map(sql.Identifier, columns)),
                    sql.SQL(", ").join(sql.Placeholder() * len(columns))), values)
            ids[entity] = dict(conn.execute(
                sql.SQL("SELECT source_id, id FROM core.{} WHERE source = %s").format(
                    sql.Identifier(entity)), (SOURCE,)).fetchall())
        cur.execute("INSERT INTO core.invoice_source_ids (source, source_id, invoice_id) "
                    "SELECT source, source_id, id FROM core.invoices")
