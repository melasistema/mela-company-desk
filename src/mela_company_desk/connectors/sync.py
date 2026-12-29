"""Runs a connector: from its source into ``staging``, with every run on record.

One connector is one transaction. If its source cannot be read, nothing of it changes, so that
invoices never arrive without their companies.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import psycopg

from ..config.connectors import ConnectorBase, EinvoiceConnector
from ..db.settings import Database, DatabaseError
from ..demo.dataset import VAT_IDS
from . import staging
from .base import Connector, NotRead, RawRecord, Setting, SourceError, StagingRow, Watermark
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
    #: Entities with a rejected row that the next sync reads again, and from where. None: from
    #: the start.
    held: dict[str, Watermark | None] = field(default_factory=dict)
    #: Set if the run failed. Nothing was changed then.
    error: str | None = None
    #: False if there was no run at all, because another one has the source.
    recorded: bool = True


def sync(db: Database, settings: ConnectorBase, setting: Setting, full: bool = False,
         renew_demo: bool = False) -> Result:
    """One run. A source that cannot be read is a result with an ``error``; only trouble with
    our own database raises :class:`DatabaseError`.

    ``renew_demo`` takes out the e-invoices of the demo company that its files no longer hold.
    """
    result = Result(settings.name)
    try:
        with db.connect("staging_writer") as conn, db.connect("audit_writer") as audit:
            _Run(conn, audit, settings, setting, full, renew_demo, result).run()
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn,
            psycopg.errors.InvalidSchemaName):
        raise DatabaseError(
            f"{db} is not up to date; run: mela-company-desk db migrate") from None
    except psycopg.Error as e:
        raise DatabaseError(f"{settings.name}: the database refused: {_reason(e)}") from None
    return result


class _Run:
    def __init__(self, conn: psycopg.Connection, audit: psycopg.Connection,
                 settings: ConnectorBase, setting: Setting, full: bool,
                 renew_demo: bool, result: Result) -> None:
        self.conn, self.audit = conn, audit
        self.settings, self.setting = settings, setting
        self.full, self.result = full, result
        self.renew_demo = renew_demo and isinstance(settings, EinvoiceConnector)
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
            self.result.recorded = False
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
                gone = self._delete_old_demo(rows) if self.renew_demo else {}
                changed = staging.write(
                    self.conn, name, self.id, self.full, rows, self.result.rejected)
            for entity, count in changed.items():
                self.result.counts[entity].changed = count + gone.get(entity, 0)
            self._finish(self._next(source))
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
        since = self._watermarks(source.entities)
        for record in source.extract(since):
            try:
                found = source.map(record)
            except NotRead as e:
                self._not_read(record.entity, record.origin, e, record.mark)
                continue
            for row in found:
                self.result.counts[row.entity].read += 1
            # A record counts as a whole: the second version of an invoice must not leave some
            # of its lines behind on the first.
            if not self._conflict(rows, found, record):
                for row in found:
                    self._place(rows[row.entity], Placed(row, record.origin, record.mark))
        self._drop_orphans(rows)
        for entity, counts in self.result.counts.items():
            if entity in since:
                continue  # a single new record, and that one rejected, is no reason to stop
            if not counts.read and staging.has_rows(self.conn, self.settings.name, entity):
                raise SourceError(f"{entity}: the source has none now, and had some before")
            if counts.rejected and not rows[entity]:
                first = next(r for r in self.result.rejected if r.entity == entity)
                raise SourceError(
                    f"no row of {entity} can be read. The first: {describe(first)}")
        return rows

    def _conflict(self, rows: dict[str, dict[str, Placed]], found: Sequence[StagingRow],
                  record: RawRecord) -> bool:
        for row in found:
            known = rows[row.entity].get(row.source_id)
            if known and known.row.rank == row.rank and known.row.values != row.values:
                self._not_read(row.entity, record.origin, NotRead(
                    f"differs from another one with the same id ({known.origin}), "
                    "which was kept", source_id=row.source_id), record.mark, counted=True)
                return True
        return False

    def _place(self, rows: dict[str, Placed], new: Placed) -> None:
        known = rows.get(new.row.source_id)
        if known is None:
            rows[new.row.source_id] = new
            return
        if new.row.values == known.row.values:
            return
        newer, older = (new, known) if new.row.rank > known.row.rank else (known, new)
        if newer.row.partial:
            newer = replace(newer, row=replace(newer.row, values={
                name: older.row.values.get(name) if value is None else value
                for name, value in newer.row.values.items()}))
        rows[new.row.source_id] = newer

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
                        placed.mark, counted=True)

    def _not_read(self, entity: str, origin: str, error: NotRead, mark: Any,
                  counted: bool = False) -> None:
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
        self.result.rejected.append(Rejected(entity, origin, error, mark))

    def _delete_old_demo(self, rows: dict[str, dict[str, Placed]]) -> dict[str, int]:
        """Demo files made on another day hold other e-invoices. A real one is never deleted,
        whatever happened to its file, so this refuses all but the demo company."""
        if any(not r.error.skipped for r in self.result.rejected):
            raise SourceError("with --renew-demo every file has to be readable")
        read = {placed.row.values.get("vat_id") for placed in rows["companies"].values()}
        held = staging.vat_ids(self.conn, self.settings.name)
        for where, found in (("the files hold", read), ("staging holds", held)):
            if found - VAT_IDS:
                raise SourceError(f"--renew-demo is only for the demo company, and {where} "
                                  "e-invoices of others")
        # With no invoice at all in the files there is nothing to go by.
        if not rows["invoices"]:
            return {}
        return staging.delete_others(self.conn, self.settings.name, rows)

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

    def _watermarks(self, entities: Sequence[str]) -> dict[str, Watermark]:
        """Where the last good run of each entity stopped. If its settings have changed since,
        what was read with the old ones has to be read again, so there is no watermark."""
        if self.full:
            return {}
        found = self.conn.execute(
            "SELECT DISTINCT ON (entity) entity, watermark, settings_hash FROM audit.sync_runs "
            "WHERE connector = %s AND status = 'ok' ORDER BY entity, id DESC",
            (self.settings.name,)).fetchall()
        return {entity: watermark for entity, watermark, settings in found
                if entity in entities and watermark is not None
                and settings == _settings_hash(self.settings, entity)}

    def _next(self, source: Connector) -> Mapping[str, Watermark]:
        held: dict[str, list[Any]] = {}
        for rejected in self.result.rejected:
            if not rejected.error.skipped:
                held.setdefault(rejected.entity, []).append(rejected.mark)
        found, free = source.watermarks(held), source.watermarks({})
        self.result.held = {entity: found.get(entity) for entity in held
                            if found.get(entity) != free.get(entity)}
        return found

    def _start(self, entities: Sequence[str]) -> None:
        for entity in entities:
            row = self.audit.execute(
                "INSERT INTO audit.sync_runs (run_id, connector, entity, full_sync, settings_hash) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (self.id, self.settings.name, entity, self.full,
                 _settings_hash(self.settings, entity))).fetchone()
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


def _settings_hash(settings: ConnectorBase, entity: str) -> str:
    """Of everything that decides what a record becomes. A secret is only stars in it."""
    given = settings.model_dump(mode="json", by_alias=True, exclude_defaults=True,
                                exclude={"enabled", "schedule", "full", "entities"})
    own = getattr(settings, "entities", {}).get(entity)
    if own is not None:
        given["entity"] = own.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    return hashlib.sha256(json.dumps(given, sort_keys=True).encode()).hexdigest()


def describe(rejected: Rejected) -> str:
    error = rejected.error
    where = f"{rejected.origin}: {error.field}" if error.field else rejected.origin
    return f"{where}: {error.reason}"


def _reason(error: psycopg.Error) -> str:
    return error.diag.message_primary or type(error).__name__
