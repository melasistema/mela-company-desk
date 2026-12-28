"""Where a person settles what the rules leave open.

A decision is about two source records, so it holds for every later load. It is written in the
transaction that loads ``core`` again, and if that fails it is not kept.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

from ..config.loader import Config
from ..db.settings import Database, DatabaseError
from .load import Loaded, Staged, Total, errors, label, load
from .resolve import Decision, Key

_PAIR = "source_a, entity_a, source_id_a, source_b, entity_b, source_id_b"


@dataclass(frozen=True)
class Side:
    key: Key
    #: The record as its source has it, by the fields of the canonical model.
    row: dict[str, Any]
    #: The company it belongs to in ``core``.
    company: str


@dataclass(frozen=True)
class Pending:
    #: The number to accept or reject it by.
    number: int
    a: Side
    b: Side
    #: See :class:`.resolve.Match`.
    reason: str
    confidence: float | None
    #: The invoices that are counted twice if the two are the same, by direction and currency.
    doubtful: dict[tuple[str, str], Total]


def pending(db: Database) -> list[Pending]:
    with errors(db), db.connect("core_writer") as conn:
        return [
            Pending(id, _side(conn, Key(*a)), _side(conn, Key(*b)), reason, confidence,
                    _doubtful(conn, id))
            for id, *a, b1, b2, b3, reason, confidence in conn.execute(
                f"SELECT id, {_PAIR}, reason, confidence::float8 "
                "FROM core.match_suggestions ORDER BY id").fetchall() for b in [(b1, b2, b3)]]


def _side(conn: psycopg.Connection, key: Key) -> Side:
    cur = conn.execute(sql.SQL("SELECT * FROM {} WHERE source_id = %s").format(
        sql.Identifier("staging", f"{key.source}_{key.entity}")), (key.source_id,))
    values = cur.fetchone() or ()
    row = dict(zip([c.name for c in cur.description or ()], values, strict=False))
    if key.entity == "invoices":
        found = conn.execute(
            "SELECT c.name FROM core.invoice_source_ids s JOIN core.invoices i "
            "ON i.id = s.invoice_id JOIN core.companies c ON c.id = i.company_id "
            "WHERE (s.source, s.source_id) = (%s, %s)", (key.source, key.source_id)).fetchone()
    else:
        found = conn.execute(
            "SELECT c.name FROM core.company_source_ids s JOIN core.companies c "
            "ON c.id = s.company_id WHERE (s.source, s.entity, s.source_id) = (%s, %s, %s)",
            tuple(key)).fetchone()
    return Side(key, row, found[0] if found else "")


def _doubtful(conn: psycopg.Connection, suggestion: int) -> dict[tuple[str, str], Total]:
    return {(direction, currency): Total(count, net) for direction, currency, count, net
            in conn.execute("""
                SELECT direction, currency, count(*),
                       sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END)
                FROM core.match_suggestion_invoices s JOIN core.invoices i ON i.id = s.invoice_id
                WHERE suggestion_id = %s GROUP BY 1, 2 ORDER BY 1 DESC, 2""", (suggestion,))}


def answer(db: Database, config: Config, numbers: Sequence[int], same: bool,
           by: str | None = None) -> Loaded:
    """Accepts or rejects suggestions, all of them or none, and loads ``core`` again."""
    def decide(conn: psycopg.Connection, rows: Staged) -> list[Decision]:
        found = {row[0]: Decision(Key(*row[1:4]), Key(*row[4:7]), same) for row in conn.execute(
            f"SELECT id, {_PAIR} FROM core.match_suggestions WHERE id = ANY(%s)",
            (list(numbers),))}
        if missing := [str(n) for n in numbers if n not in found]:
            raise DatabaseError(f"no match is waiting under {', '.join(missing)}; "
                                "nothing was changed. See: mela-company-desk identity review")
        return list(found.values())
    return load(db, config, decide, by)


def settle(db: Database, config: Config, a: str, b: str, same: bool,
           by: str | None = None) -> Loaded:
    """Says of any two records that they are the same, or that they are not."""
    def decide(conn: psycopg.Connection, rows: Staged) -> list[Decision]:
        ones, others = _records(rows, a), _records(rows, b)
        found = [(x, y) for x in ones for y in others
                 if (x.entity == "invoices") == (y.entity == "invoices")]
        if len(found) != 1:
            which = " or ".join(f"{k.source}.{k.entity}:{k.source_id}" for k in (*ones, *others))
            raise DatabaseError(
                (f"{a} and {b} can be several records; say which: {which}" if found else
                 f"{a} and {b} are a company and an invoice") + ". Nothing was changed")
        x, y = found[0]
        if x == y:
            raise DatabaseError(f"{a} and {b} are the same record")
        if same and x.entity == "invoices":
            one, other = (rows[k.source, k.entity][k.source_id] for k in (x, y))
            for field in ("direction", "doc_type"):
                if one[field] != other[field]:
                    raise DatabaseError(
                        f"{label(x)} is {one[field]} and {label(y)} is {other[field]}, so they "
                        "cannot be one invoice. Nothing was changed")
        return [Decision(min(x, y), max(x, y), same)]
    return load(db, config, decide, by)


def _records(rows: Staged, written: str) -> list[Key]:
    """``erp:V001``, or ``erp.invoices:V001`` where a source has several records with that id."""
    where, colon, id = written.partition(":")
    source, _, entity = where.partition(".")
    if not colon or not id:
        raise DatabaseError(f'"{written}" should be a record like erp:V001')
    found = [Key(source, kind, id) for kind in ("companies", "accounts", "invoices")
             if entity in ("", kind) and id in rows.get((source, kind), {})]
    if not found:
        raise DatabaseError(f"there is no company or invoice {written}. Nothing was changed")
    return found
