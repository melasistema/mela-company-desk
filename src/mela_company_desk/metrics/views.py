"""One view per metric: one row per invoice or order that counts, with the sign applied.

A view gives no totals, since only a tool knows the period. Its definition's hash is its comment
in the database, so that a view that no longer fits ``metrics.yaml`` is noticed.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping

import psycopg
from psycopg import sql

from ..config.metrics import Metric, Metrics
from ..db.canonical import ENTITIES, column
from ..db.settings import DatabaseError

OPEN_INVOICES = "v_open_invoices"
OPEN_AMOUNTS = frozenset({"gross", "paid", "outstanding"})

# In a match that waits for a person, this is the one that would no longer count.
_UNCONFIRMED = """EXISTS (
        SELECT FROM core.match_suggestion_invoices m WHERE m.invoice_id = t.id)"""

# Not a metric of metrics.yaml, because it needs the payments. A credit note is negative.
_OPEN = f"""
SELECT * FROM (
    SELECT t.id, t.direction, t.doc_type, t.number, t.company_id, c.name AS company,
        t.invoice_date, t.due_date, t.currency,
        s.sign * t.gross AS gross,
        s.sign * coalesce(p.paid, 0) AS paid,
        s.sign * (t.gross - coalesce(p.paid, 0)) AS outstanding,
        CURRENT_DATE - t.due_date AS days_overdue,
        coalesce(p.other_currency, false) AS paid_in_other_currency,
        {_UNCONFIRMED} AS unconfirmed
    FROM core.invoices t
    JOIN core.companies c ON c.id = t.company_id
    CROSS JOIN LATERAL (SELECT CASE t.doc_type WHEN 'credit_note' THEN -1 ELSE 1 END) s (sign)
    LEFT JOIN (
        SELECT p.invoice_id, sum(p.amount) FILTER (WHERE p.currency = i.currency) AS paid,
            bool_or(p.currency <> i.currency) AS other_currency
        FROM core.payments p JOIN core.invoices i ON i.id = p.invoice_id
        GROUP BY p.invoice_id) p ON p.invoice_id = t.id
) open_invoices
WHERE outstanding * CASE doc_type WHEN 'credit_note' THEN -1 ELSE 1 END > 0"""


def view(metric: str) -> str:
    return f"v_{metric}"


def definitions(metrics: Metrics) -> dict[str, sql.Composable]:
    """Every view, by its name in ``core``."""
    found: dict[str, sql.Composable] = {
        view(name): _compile(metric) for name, metric in metrics.root.items()}
    return found | {OPEN_INVOICES: sql.SQL(_OPEN)}


def _compile(metric: Metric) -> sql.Composable:
    fields = ENTITIES[metric.from_]
    invoices = metric.from_ == "invoices"
    selected: dict[str, sql.Composable] = {}

    def add(name: str) -> None:
        selected.setdefault(column(name, fields[name]), _of(column(name, fields[name])))

    selected["id"] = _of("id")
    for name in (metric.date, "currency", *(["doc_type", "number"] if invoices else [])):
        add(name)
    for name in metric.group_by:
        add(name)
        if name == "company":
            selected["company"] = sql.SQL("c.name")
    for name in metric.measures:
        selected[name] = _signed(name, metric)
    if invoices:
        selected["unconfirmed"] = sql.SQL(_UNCONFIRMED)

    where = [_condition(column(name, fields[name]), value)
             for name, value in metric.where.items()]
    return sql.SQL("SELECT {} FROM core.{} t{}{}").format(
        sql.SQL(", ").join(sql.SQL("{} AS {}").format(value, sql.Identifier(name))
                           for name, value in selected.items()),
        sql.Identifier(metric.from_),
        sql.SQL(" JOIN core.companies c ON c.id = t.company_id" if "company" in selected else ""),
        sql.SQL(" WHERE ") + sql.SQL(" AND ").join(where) if where else sql.SQL(""))


def _of(name: str) -> sql.Composable:
    return sql.SQL("t.{}").format(sql.Identifier(name))


def _signed(name: str, metric: Metric) -> sql.Composable:
    negative = [kind for kind, sign in metric.sign.items() if sign == -1]
    if not negative:
        return _of(name)
    return sql.SQL("CASE WHEN t.doc_type IN ({}) THEN -{} ELSE {} END").format(
        sql.SQL(", ").join(map(sql.Literal, negative)), _of(name), _of(name))


def _condition(name: str, value: object) -> sql.Composable:
    # As text: PostgreSQL gives a literal the type of the column it is compared with.
    texts = [str(v).lower() if isinstance(v, bool) else str(v)
             for v in (value if isinstance(value, list) else [value])]
    return sql.SQL("{} IN ({})").format(_of(name), sql.SQL(", ").join(map(sql.Literal, texts)))


# -- in the database ----------------------------------------------------------


def fingerprint(definition: sql.Composable) -> str:
    return "metrics.yaml " + hashlib.sha256(definition.as_string(None).encode()).hexdigest()


def current(conn: psycopg.Connection) -> dict[str, str | None]:
    """The views that are there, with the hash each was made from."""
    return dict(conn.execute("""
        SELECT c.relname, obj_description(c.oid, 'pg_class') FROM pg_class c
        WHERE c.relnamespace = to_regnamespace('core') AND c.relkind = 'v'
          AND starts_with(c.relname, 'v_')""").fetchall())


def outdated(conn: psycopg.Connection, names: Iterable[str],
             wanted: Mapping[str, sql.Composable]) -> list[str]:
    there = current(conn)
    return [name for name in sorted(names) if there.get(name) != fingerprint(wanted[name])]


def drop(conn: psycopg.Connection) -> None:
    for name in current(conn):
        try:
            conn.execute(sql.SQL("DROP VIEW core.{}").format(sql.Identifier(name)))
        except psycopg.errors.DependentObjectsStillExist:
            raise DatabaseError(
                f"core.{name} cannot be made again, because something else in the database "
                "is built on it; remove that first. Nothing was changed") from None


def create(conn: psycopg.Connection, wanted: Mapping[str, sql.Composable]) -> None:
    for name, definition in wanted.items():
        try:
            conn.execute(sql.SQL("CREATE VIEW core.{} AS {}").format(
                sql.Identifier(name), definition))
        except psycopg.Error as e:
            raise DatabaseError(
                f"metrics.yaml: {name.removeprefix('v_')}: cannot be made into a view: "
                f"{e.diag.message_primary}. Nothing was changed") from None
        conn.execute(sql.SQL("COMMENT ON VIEW core.{} IS {}").format(
            sql.Identifier(name), sql.Literal(fingerprint(definition))))
