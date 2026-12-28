"""Runs a connector: from its source into ``staging``, with every run on record.

One connector is one transaction. If its source cannot be read, nothing of it changes, so that
invoices never arrive without their companies.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal

import psycopg

from ..config.connectors import ConnectorBase
from ..db.settings import Database, DatabaseError
from . import staging
from .base import Connector, NotRead, Setting, SourceError, StagingRow, Value, Watermark
from .registry import connector as make
from .staging import Placed, Rejected


@dataclass
class Counts:
    read: int = 0
    changed: int = 0
    rejected: int = 0
    skipped: int = 0


@dataclass
class Result:
    connector: str
    counts: dict[str, Counts] = field(default_factory=dict)
    rejected: list[Rejected] = field(default_factory=list)
    #: Why records were left out on purpose, and how many.
    skipped: Counter[str] = field(default_factory=Counter)
    #: Set if the run failed. Nothing was changed then.
    error: str | None = None


def sync(db: Database, settings: ConnectorBase, setting: Setting, full: bool = False) -> Result:
    """One run. A source that cannot be read is a result with an ``error``; only trouble with
    our own database raises :class:`DatabaseError`."""
    result = Result(settings.name)
    try:
        with db.connect("staging_writer") as conn, db.connect("audit_writer") as audit:
            _Run(conn, audit, settings, setting, full, result).run()
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn,
            psycopg.errors.InvalidSchemaName):
        raise DatabaseError(
            f"{db} is not up to date; run: mela-company-desk db migrate") from None
    except psycopg.Error as e:
        raise DatabaseError(f"{settings.name}: the database refused: {_reason(e)}") from None
    return result


class _Run:
    def __init__(self, conn: psycopg.Connection, audit: psycopg.Connection,
                 settings: ConnectorBase, setting: Setting, full: bool, result: Result) -> None:
        self.conn, self.audit = conn, audit
        self.settings, self.setting = settings, setting
        self.full, self.result = full, result
        self.id = uuid.uuid4().hex
        #: Entity → the id of its row in the audit.
        self.rows: dict[str, int] = {}
        #: Entity → the ids that were rejected.
        self.refused: dict[str, set[str]] = {}

    def run(self) -> None:
        name = self.settings.name
        # Held until the connection closes.
        lock = self.conn.execute(
            "SELECT pg_try_advisory_lock(hashtext('mela sync'), hashtext(%s))", (name,)).fetchone()
        if lock != (True,):
            self.result.error = "another sync of this connector is running"
            return
        self._close_crashed()
        try:
            source = make(self.settings, self.setting)
            entities = list(source.entities)
        except SourceError as e:
            self._start(["-"])
            self._fail(str(e))
            return
        self._start(entities)
        self.result.counts = {entity: Counts() for entity in entities}
        try:
            rows = self._collect(source)
            with self.conn.transaction():
                changed = staging.write(
                    self.conn, name, self.id, self.full, rows, self.result.rejected)
            for entity, count in changed.items():
                self.result.counts[entity].changed = count
            self._finish(source.watermarks())
        except SourceError as e:
            self._fail(str(e))
        except BaseException as e:
            # The message could hold anything, such as a row or a password in a URL.
            self._fail(f"stopped by {type(e).__name__}"
                       + (f": {_reason(e)}" if isinstance(e, psycopg.Error) else ""))
            if isinstance(e, psycopg.Error) or not isinstance(e, Exception):
                raise

    # -- reading --------------------------------------------------------------

    def _collect(self, source: Connector) -> dict[str, dict[str, Placed]]:
        rows: dict[str, dict[str, Placed]] = {entity: {} for entity in source.entities}
        for record in source.extract(self._watermarks()):
            try:
                found = source.map(record)
            except NotRead as e:
                self._not_read(record.entity, record.origin, e)
                continue
            for row in found:
                self.result.counts[row.entity].read += 1
            # A record counts as a whole: the second version of an invoice must not leave some
            # of its lines behind on the first.
            if not self._conflict(rows, found, record.origin):
                for row in found:
                    self._place(rows[row.entity], row, record.origin)
        self._drop_orphans(rows)
        _credit_notes_positive(rows)
        for entity, counts in self.result.counts.items():
            if counts.rejected and not rows[entity]:
                first = next(r for r in self.result.rejected if r.entity == entity)
                raise SourceError(
                    f"no row of {entity} can be read. The first: {describe(first)}")
        return rows

    def _conflict(self, rows: dict[str, dict[str, Placed]], found: Sequence[StagingRow],
                  origin: str) -> bool:
        for row in found:
            known = rows[row.entity].get(row.source_id)
            if known and known.row.rank == row.rank and known.row.values != row.values:
                self._not_read(row.entity, origin, NotRead(
                    f"differs from another one with the same id ({known.origin}), "
                    "which was kept", source_id=row.source_id), counted=True)
                return True
        return False

    def _place(self, rows: dict[str, Placed], row: StagingRow, origin: str) -> None:
        known = rows.get(row.source_id)
        if known is None:
            rows[row.source_id] = Placed(row, origin)
            return
        first = known.row
        if row.values == first.values:
            return
        newer, older = (row, first) if row.rank > first.rank else (first, row)
        if newer.partial:
            newer = replace(newer, values={
                name: older.values.get(name) if value is None else value
                for name, value in newer.values.items()})
        rows[row.source_id] = Placed(newer, origin if newer.rank == row.rank else known.origin)

    def _drop_orphans(self, rows: dict[str, dict[str, Placed]]) -> None:
        """The lines and payments of a rejected invoice are rejected too. They would otherwise
        be joined to the version of it from an earlier sync."""
        refused = self.refused.get("invoices", set()) - rows.get("invoices", {}).keys()
        for entity in ("invoice_lines", "payments"):
            for source_id, placed in list(rows.get(entity, {}).items()):
                if placed.row.values.get("invoice") in refused:
                    del rows[entity][source_id]
                    self._not_read(entity, placed.origin, NotRead(
                        "its invoice was rejected", "invoice", source_id=source_id),
                        counted=True)

    def _not_read(self, entity: str, origin: str, error: NotRead, counted: bool = False) -> None:
        counts = self.result.counts[entity]
        counts.read += not counted
        if error.skipped:
            counts.skipped += 1
            self.result.skipped[f"{entity}: {error.reason}"] += 1
        else:
            counts.rejected += 1
            if error.source_id:
                self.refused.setdefault(entity, set()).add(error.source_id)
        # Skipped ones are kept as well, so that a full run does not take them for missing.
        self.result.rejected.append(Rejected(entity, origin, error))

    # -- the audit ------------------------------------------------------------

    def _close_crashed(self) -> None:
        """With the lock held, a run that says it is running cannot be."""
        crashed = [id for (id,) in self.conn.execute(
            "SELECT id FROM audit.sync_runs WHERE connector = %s AND status = 'running'",
            (self.settings.name,))]
        for id in crashed:
            self.audit.execute(
                "UPDATE audit.sync_runs SET status = 'failed', finished_at = now(), "
                "error = 'the run was interrupted' WHERE id = %s", (id,))

    def _watermarks(self) -> dict[str, Watermark]:
        if self.full:
            return {}
        return dict(self.conn.execute(
            "SELECT DISTINCT ON (entity) entity, watermark FROM audit.sync_runs "
            "WHERE connector = %s AND status = 'ok' AND watermark IS NOT NULL "
            "ORDER BY entity, id DESC", (self.settings.name,)).fetchall())

    def _start(self, entities: Sequence[str]) -> None:
        for entity in entities:
            row = self.audit.execute(
                "INSERT INTO audit.sync_runs (run_id, connector, entity, full_sync) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (self.id, self.settings.name, entity, self.full)).fetchone()
            assert row is not None
            self.rows[entity] = row[0]

    def _finish(self, watermarks: Mapping[str, Watermark]) -> None:
        with self.audit.transaction():
            for entity, id in self.rows.items():
                counts = self.result.counts[entity]
                self.audit.execute(
                    "UPDATE audit.sync_runs SET status = 'ok', finished_at = now(), "
                    "rows_read = %s, rows_changed = %s, rows_rejected = %s, watermark = %s "
                    "WHERE id = %s",
                    (counts.read, counts.changed, counts.rejected, watermarks.get(entity), id))

    def _fail(self, error: str) -> None:
        self.result.error = error
        with self.audit.transaction():
            for entity, id in self.rows.items():
                counts = self.result.counts.get(entity, Counts())
                self.audit.execute(
                    "UPDATE audit.sync_runs SET status = 'failed', finished_at = now(), "
                    "rows_read = %s, rows_changed = 0, rows_rejected = %s, error = %s "
                    "WHERE id = %s", (counts.read, counts.rejected, error, id))


def _credit_notes_positive(rows: dict[str, dict[str, Placed]]) -> None:
    """Some systems write a credit note as a negative invoice. Here its type says what it is,
    and the metric subtracts it: a minus on top would add it."""
    turned = set()
    for source_id, placed in rows.get("invoices", {}).items():
        values = placed.row.values
        gross = values.get("gross")
        if values.get("doc_type") == "credit_note" and isinstance(gross, Decimal) and gross < 0:
            turned.add(source_id)
            _negate(rows["invoices"], source_id, "net", "vat", "gross")
    for source_id, placed in rows.get("invoice_lines", {}).items():
        values = placed.row.values
        if values.get("invoice") in turned:
            quantity = values.get("quantity")
            sign = "quantity" if isinstance(quantity, Decimal) and quantity < 0 else "unit_price"
            _negate(rows["invoice_lines"], source_id, "net", sign)
    for source_id, placed in rows.get("payments", {}).items():
        if placed.row.values.get("invoice") in turned:
            _negate(rows["payments"], source_id, "amount")


def _negate(rows: dict[str, Placed], source_id: str, *fields: str) -> None:
    placed = rows[source_id]
    values: dict[str, Value] = dict(placed.row.values)
    for name in fields:
        value = values.get(name)
        if isinstance(value, Decimal):
            values[name] = -value + 0
    rows[source_id] = Placed(replace(placed.row, values=values), placed.origin)


def describe(rejected: Rejected) -> str:
    error = rejected.error
    where = f"{rejected.origin}: {error.field}" if error.field else rejected.origin
    return f"{where}: {error.reason}"


def _reason(error: psycopg.Error) -> str:
    return error.diag.message_primary or type(error).__name__
