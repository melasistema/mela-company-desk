"""Loads ``core`` from everything in ``staging``, in one transaction, as ``core_writer``.

What ``core`` should hold is worked out in full on every load, and only the differences are
written. So a load that is repeated changes nothing, and a value corrected in a source corrects
what followed from it.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from ..config.connectors import MappedConnector
from ..config.identity import Identity
from ..config.loader import Config
from ..db.canonical import ENTITIES, column
from ..db.settings import Database, DatabaseError
from ..demo import SOURCE as DEMO
from . import normalize
from .invoices import Invoice, Paired, pair
from .resolve import Decision, Key, Match, Record, Resolved, keep_ids, resolve

#: A row of staging, by the field names of the canonical model.
Row = Mapping[str, Any]
#: The rows of each connector and entity, by the id they have in the source.
Staged = dict[tuple[str, str], dict[str, Row]]
#: What a person decides, looked up in the same transaction that applies it.
Decide = Callable[[psycopg.Connection, Staged], Sequence[Decision]]

#: How long a load waits for another one, or for ``db seed``, to finish.
_WAIT = "SET LOCAL lock_timeout = '10min'"
#: Problems kept per load in the audit.
_KEPT = 1000
_COMPANIES = ("companies", "accounts")
_AMOUNTS = ("net", "vat", "gross", "currency")
_GONE = "missing_since"


@dataclass(frozen=True)
class Problem:
    """A record that was not loaded, or not as the source has it. Never repeats a value."""

    key: Key
    reason: str

    def __str__(self) -> str:
        return f"{self.key.source}: {self.key.entity} {self.key.source_id}: {self.reason}"


@dataclass
class Count:
    rows: int = 0
    changed: int = 0
    removed: int = 0


@dataclass
class Total:
    """Invoices added up, credit notes subtracted."""

    invoices: int = 0
    net: Decimal = Decimal(0)

    def add(self, row: Row) -> None:
        self.invoices += 1
        self.net += -row["net"] if row["doc_type"] == "credit_note" else row["net"]


@dataclass
class Loaded:
    counts: dict[str, Count] = field(default_factory=dict)
    #: Companies and invoices that more than one record was joined into.
    joined: dict[str, int] = field(default_factory=dict)
    #: Matches that wait for a person.
    suggestions: int = 0
    #: What may be counted twice until they are settled, by direction and currency.
    doubtful: dict[tuple[str, str], Total] = field(default_factory=dict)
    #: Left out because of ``invoices.count_..._from``, by direction and currency.
    not_counted: dict[tuple[str, str], Total] = field(default_factory=dict)
    #: How many of those look like one that does count.
    not_counted_alike: int = 0
    #: Records that are gone from their source and are still in ``core``, by source.
    kept: Counter[str] = field(default_factory=Counter)
    orders_not_found: int = 0
    #: Connectors with data here and no file in the config folder.
    unknown_sources: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


def check(db: Database) -> None:
    """Refuses a database that a load would refuse, before any source is read."""
    with errors(db), db.connect("core_writer") as conn:
        _refuse_demo(conn, db)


def load(db: Database, config: Config, decide: Decide | None = None,
         decided_by: str | None = None) -> Loaded:
    """One load. ``decide`` adds decisions first; if anything fails, they are not kept either."""
    with (errors(db), db.connect("core_writer") as conn,
          db.connect("audit_writer") as audit):
        # Every connector's rows as of one moment, although another sync may be writing.
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        run: int | None = None
        try:
            with conn.transaction():
                conn.execute(_WAIT)
                # The same lock as `db seed`, and taken before the first look at the data.
                conn.execute("LOCK TABLE core.companies, core.company_source_ids "
                             "IN SHARE ROW EXCLUSIVE MODE")
                _refuse_demo(conn, db)
                audit.execute("UPDATE audit.load_runs SET status = 'failed', finished_at = now(), "
                              "error = 'the run was interrupted' WHERE status = 'running'")
                started = audit.execute(
                    "INSERT INTO audit.load_runs DEFAULT VALUES RETURNING id").fetchone()
                assert started is not None
                run = started[0]
                result = _Load(conn, config).run(decide, decided_by)
        except BaseException as e:
            if run is not None:
                audit.execute(
                    "UPDATE audit.load_runs SET status = 'failed', finished_at = now(), "
                    "error = %s WHERE id = %s", (_describe(e), run))
            raise
        audit.execute(
            "UPDATE audit.load_runs SET status = 'ok', finished_at = now(), counts = %s, "
            "problems = %s WHERE id = %s", (Jsonb(_summary(result)), Jsonb(
                [[*p.key, p.reason] for p in result.problems[:_KEPT]]), run))
    return result


def _describe(error: BaseException) -> str:
    if isinstance(error, DatabaseError):
        return str(error)
    # The message could hold anything, such as a row.
    reason = f": {error.diag.message_primary}" if isinstance(error, psycopg.Error) else ""
    return f"stopped by {type(error).__name__}{reason}"


def _summary(result: Loaded) -> dict[str, Any]:
    return {
        **{entity: vars(count) for entity, count in result.counts.items()},
        "joined": result.joined, "suggestions": result.suggestions,
        "problems": len(result.problems), "orders_not_found": result.orders_not_found,
        "kept": dict(result.kept),
    }


@contextmanager
def errors(db: Database) -> Iterator[None]:
    try:
        yield
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn,
            psycopg.errors.InvalidSchemaName):
        raise DatabaseError(
            f"{db} is not up to date; run: mela-company-desk db migrate") from None
    except psycopg.errors.LockNotAvailable:
        raise DatabaseError("another load is still running; nothing was changed") from None
    except psycopg.Error as e:
        raise DatabaseError("core was not changed: "
                            f"{e.diag.message_primary or type(e).__name__}") from None


def _refuse_demo(conn: psycopg.Connection, db: Database) -> None:
    found = conn.execute("SELECT EXISTS (SELECT FROM core.company_source_ids WHERE source = %s)",
                         (DEMO,)).fetchone()
    if found == (True,):
        raise DatabaseError(f"{db} holds the demo data, and real data never goes beside it; "
                            "take it out first with: mela-company-desk db seed --remove")


class _Load:
    def __init__(self, conn: psycopg.Connection, config: Config) -> None:
        assert config.company is not None and config.identity is not None
        self.conn, self.config = conn, config
        self.currency = config.company.currency
        self.identity: Identity = config.identity
        self.result = Loaded()
        self.rows: Staged = {}
        #: Rows of ``core`` that are no longer wanted, by entity.
        self.stale: dict[str, set[int]] = {}
        #: Company records and invoice records, each with its row in ``core``.
        self.company_of: dict[Key, int] = {}
        self.invoice_of: dict[Key, int] = {}

    def run(self, decide: Decide | None, decided_by: str | None) -> Loaded:
        self._read()
        new = list(decide(self.conn, self.rows)) if decide else []
        with self.conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO core.match_decisions (source_a, entity_a, source_id_a, source_b, "
                "entity_b, source_id_b, same, decided_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [(*d.a, *d.b, d.same, decided_by) for d in new])
        decisions = [Decision(Key(*row[:3]), Key(*row[3:6]), row[6]) for row in self.conn.execute(
            "SELECT source_a, entity_a, source_id_a, source_b, entity_b, source_id_b, same "
            "FROM core.match_decisions ORDER BY id")]

        companies = self._resolve([d for d in decisions if d.a.entity != "invoices"])
        stale_companies = self._companies(companies)
        self._owned("accounts")
        self._owned("contacts")
        self._owned("purchase_orders")
        self._owned("sales_orders")
        invoices = self._pair([d for d in decisions if d.a.entity == "invoices"])
        stale_invoices = self._invoices(invoices)
        self._parts("invoice_lines")
        self._parts("payments")
        self._suggestions(companies, invoices)
        # Last, once nothing refers to them any more.
        self._delete("invoices", stale_invoices)
        for entity in ("purchase_orders", "sales_orders", "contacts", "accounts"):
            self._delete(entity, self.stale[entity])
        self._delete("companies", stale_companies)

        group_of = {key: n for n, group in enumerate([*companies.groups, *invoices.groups])
                    for key in group}
        for d in new:
            if (group_of.get(d.a) == group_of.get(d.b)) != d.same:
                raise DatabaseError(
                    f"{label(d.a)} and {label(d.b)} cannot be the same, because of earlier "
                    "decisions about other records of theirs; nothing was changed")
        for d in [*companies.not_applied, *invoices.not_applied]:
            self._problem(d.a, f"was said to be the same as {label(d.b)}, "
                               "which a later decision contradicts")
        for rule, key in companies.common:
            self._problem(key, f"too many records have the same {rule} to match them by it")
        self.result.problems.sort(key=lambda p: p.key)
        return self.result

    def _problem(self, key: Key, reason: str) -> None:
        self.result.problems.append(Problem(key, reason))

    # -- staging --------------------------------------------------------------

    def _read(self) -> None:
        for (table,) in self.conn.execute(
                "SELECT tablename::text FROM pg_tables WHERE schemaname = 'staging' "
                "ORDER BY 1").fetchall():
            for entity in ENTITIES:
                if table.endswith(f"_{entity}"):
                    source = table.removesuffix(f"_{entity}")
                    self.rows[source, entity] = self._table(source, entity, table)
        sources = {source for source, _ in self.rows}
        self.result.unknown_sources = sorted(sources - self.config.connectors.keys())
        self._refuse_lost()
        for source in sources:
            self._credit_notes_positive(source)
        self._drop_gone()

    def _table(self, source: str, entity: str, table: str) -> dict[str, Row]:
        # A field that the model got later is not in the table until the connector runs again.
        cur = self.conn.execute(sql.SQL("SELECT * FROM {}").format(
            sql.Identifier("staging", table)))
        names = [c.name for c in cur.description or ()]
        fields = ENTITIES[entity]
        found: dict[str, Row] = {}
        for values in cur:
            given = dict(zip(names, values, strict=True))
            row: dict[str, Any] = {f: given.get(f) for f in fields}
            if "currency" in fields:
                row["currency"] = row["currency"] or self.currency
            row[_GONE] = given.get(_GONE)
            key = Key(source, entity, given["source_id"])
            wrong = [f for f, about in fields.items()
                     if (row[f] is None and about.must_be_mapped)
                     or (row[f] is not None and about.choices and row[f] not in about.choices)
                     or (f == "currency" and not re.fullmatch("[A-Z]{3}", row[f]))]
            if wrong:
                self._problem(key, f"has no usable {', '.join(wrong)}, so it was not loaded")
            else:
                found[key.source_id] = row
        return found

    def _credit_notes_positive(self, source: str) -> None:
        """Some systems write a credit note as a negative invoice. Here its type says what it is,
        and the metric subtracts it: a minus on top would add it. Staging keeps what the source
        says, because a payment may arrive days before or after its credit note."""
        turned = set()
        for id, row in self.rows.get((source, "invoices"), {}).items():
            if row["doc_type"] == "credit_note" and row["gross"] < 0:
                turned.add(id)
                self._negate(source, "invoices", id, "net", "vat", "gross")
        for id, row in self.rows.get((source, "invoice_lines"), {}).items():
            if row["invoice"] in turned:
                quantity = row["quantity"]
                sign = "quantity" if quantity is not None and quantity < 0 else "unit_price"
                self._negate(source, "invoice_lines", id, "net", sign)
        for id, row in self.rows.get((source, "payments"), {}).items():
            if row["invoice"] in turned:
                self._negate(source, "payments", id, "amount")

    def _negate(self, source: str, entity: str, id: str, *fields: str) -> None:
        row = self.rows[source, entity][id]
        # Adding 0 turns -0.00 into 0.00.
        self.rows[source, entity][id] = {**row, **{
            name: -row[name] + 0 for name in fields if row[name] is not None}}

    def _refuse_lost(self) -> None:
        """Staging never deletes. If all of a source is gone from it, something went wrong
        there, and ``core`` must not follow."""
        for entity in ENTITIES:
            table = {"companies": "company_source_ids", "invoices": "invoice_source_ids"}.get(
                entity, entity)
            where = "WHERE entity = 'companies'" if entity == "companies" else ""
            for (source,) in self.conn.execute(sql.SQL(
                    f"SELECT DISTINCT source FROM core.{{}} {where}").format(
                        sql.Identifier(table))).fetchall():
                if not self.rows.get((source, entity)):
                    raise DatabaseError(
                        f"core has {entity} of {source}, and staging has none left; "
                        "sync that connector first. Nothing was changed")

    def _drop_gone(self) -> None:
        """Takes out the records that a full sync no longer found, if the connector's file says
        so. Those that others still refer to stay."""
        gone = {(source, entity): {id for id, row in rows.items() if row[_GONE]}
                for (source, entity), rows in self.rows.items()}
        for (source, entity), ids in gone.items():
            connector = self.config.connectors.get(source)
            if isinstance(connector, MappedConnector) and connector.missing == "remove":
                if entity not in _COMPANIES:
                    for id in ids:
                        del self.rows[source, entity][id]
                    ids.clear()
        used = {found for (source, entity), rows in self.rows.items()
                for row in rows.values() if row.get("company") is not None
                if (found := self._find(source, _COMPANIES, row["company"]))}
        for (source, entity), ids in gone.items():
            connector = self.config.connectors.get(source)
            if isinstance(connector, MappedConnector) and connector.missing == "remove":
                for id in list(ids):
                    if Key(source, entity, id) not in used:
                        del self.rows[source, entity][id]
                        ids.discard(id)
            if ids:
                self.result.kept[source] += len(ids)

    def _find(self, source: str, entities: Sequence[str], id: str) -> Key | None:
        """The record that a reference of a connector points to: one of its own, or, if it does
        not provide any, one of the connector that its file names."""
        def look(other: str) -> Key | None:
            return next((Key(other, entity, id) for entity in entities
                         if id in self.rows.get((other, entity), {})), None)
        if any((source, entity) in self.rows for entity in entities):
            return look(source)
        connector = self.config.connectors.get(source)
        if connector is not None:
            other = getattr(connector, "refers_to", None)
            return look(other) if other else None
        # Its file is gone, and with it the name. If only one connector has the id, it is that.
        found = [key for other in {s for s, _ in self.rows} if (key := look(other))]
        return found[0] if len(found) == 1 else None

    # -- companies ------------------------------------------------------------

    def _rank(self, key: Key) -> tuple[Any, ...]:
        """Whose values win, first to last."""
        prefer = self.identity.prefer_source
        return (prefer.index(key.source) if key.source in prefer else len(prefer), key.source,
                self.rows[key.source, key.entity][key.source_id][_GONE] is not None,
                key.entity != "companies", key.source_id)

    def _row(self, key: Key) -> Row:
        return self.rows[key.source, key.entity][key.source_id]

    def _keys(self, *entities: str) -> Iterator[Key]:
        for (source, entity), rows in self.rows.items():
            if entity in entities:
                for id in rows:
                    yield Key(source, entity, id)

    def _resolve(self, decisions: Sequence[Decision]) -> Resolved:
        records = []
        for key in self._keys(*_COMPANIES):
            row = self._row(key)
            records.append(Record(
                key, normalize.vat_id(row.get("vat_id")), normalize.tax_id(row.get("tax_id")),
                normalize.iban(row.get("iban")), normalize.name(row["name"]),
                self._find(key.source, ("companies",), row["company"])
                if row.get("company") is not None else None))
        rule = next((r for r in self.identity.match if r.key == "name"), None)
        similar = _similar(self.conn, {r.name for r in records if r.name},
                           rule.min_similarity) if rule else {}
        return resolve(records, self.identity, similar, decisions)

    def _companies(self, resolved: Resolved) -> set[int]:
        current = {Key(*row[:3]): row[3:] for row in self.conn.execute(
            "SELECT source, entity, source_id, company_id, matched_by, confidence::float8, "
            "iban FROM core.company_source_ids")}
        ranks = {key: self._rank(key) for group in resolved.groups for key in group}
        ids = keep_ids(resolved.groups, {key: row[0] for key, row in current.items()}, ranks)
        rows = [self._golden(sorted(group, key=ranks.__getitem__)) for group in resolved.groups]
        stored, stale = self._store("companies", list(ENTITIES["companies"]), ids, rows,
                                    "WHERE id IN (SELECT company_id FROM core.company_source_ids)")
        links = {}
        for id, group in zip(stored, resolved.groups, strict=True):
            for key in group:
                self.company_of[key] = id
                why = resolved.reasons.get(key)
                links[key] = (id, why.reason if why else None, _confidence(why),
                              normalize.iban(self._row(key).get("iban")))
        _sync_links(self.conn, "company_source_ids", ("source", "entity", "source_id"),
                    ("company_id", "matched_by", "confidence", "iban"), current, links)
        self.result.joined["companies"] = sum(len(g) > 1 for g in resolved.groups)
        return stale

    def _golden(self, group: Sequence[Key]) -> tuple[Any, ...]:
        """Each field from the first record that has it, and has something usable in it."""
        usable: dict[str, Callable[[str], object]] = {
            "vat_id": normalize.vat_id, "tax_id": normalize.tax_id, "iban": normalize.iban,
            # Some exports have only a number where the name should be.
            "name": lambda text: any(c.isalpha() for c in text)}
        values = []
        for name in ENTITIES["companies"]:
            given = [v for key in group if (v := self._row(key).get(name)) is not None]
            good = [v for v in given if usable.get(name, bool)(v)]
            values.append(next(iter(good or given), None))
        return tuple(values)

    def _owned(self, entity: str) -> None:
        """The rows that belong to one company and are in one source only."""
        fields = ENTITIES[entity]
        keys, rows = [], []
        for key in sorted(self._keys(entity)):
            row = self._row(key)
            company = (self.company_of[key] if entity == "accounts"
                       else self._company(key, row["company"]))
            if company is not None:
                keys.append(key)
                rows.append((key.source, key.source_id,
                             *(company if f == "company" else row[f] for f in fields)))
        self._by_source(entity, keys, rows)

    def _company(self, key: Key, reference: str) -> int | None:
        found = self._find(key.source, _COMPANIES, reference)
        if found is None:
            self._problem(key, "its company is not known, so it was not loaded")
            return None
        return self.company_of[found]

    # -- invoices -------------------------------------------------------------

    def _pair(self, decisions: Sequence[Decision]) -> Paired:
        self.invoices: dict[Key, Invoice] = {}
        for key in sorted(self._keys("invoices")):
            row = self._row(key)
            company = self._company(key, row["company"])
            if company is not None:
                self.invoices[key] = Invoice(
                    key, company, row["direction"], row["doc_type"],
                    normalize.document_number(row["number"]), row["invoice_date"],
                    (row["net"], row["vat"], row["gross"], row["currency"]))
        self.invoice_decisions = decisions
        return pair(self.invoices.values(), decisions)

    def _counts(self, key: Key) -> bool:
        counted = self.identity.invoices.counted(self.invoices[key].direction)
        return counted is None or key.source in counted

    def _invoice_rank(self, key: Key) -> tuple[Any, ...]:
        return (not self._counts(key), *self._rank(key))

    def _invoices(self, paired: Paired) -> set[int]:
        #: Each invoice's records, the one whose amounts count first.
        self.records = [sorted(group, key=self._invoice_rank) for group in paired.groups]
        out = [group for group in self.records if not self._counts(group[0])]
        self.records = [group for group in self.records if self._counts(group[0])]
        for group in out:
            row = self._row(group[0])
            self.result.not_counted.setdefault(
                (row["direction"], row["currency"]), Total()).add(row)
        left = {key for group in out for key in group}
        alike = [m for m in paired.suggestions if (m.a in left) != (m.b in left)]
        self.result.not_counted_alike = len(
            {key for m in alike for key in (m.a, m.b) if key in left})
        paired.suggestions = [m for m in paired.suggestions
                              if m.a not in left and m.b not in left]

        orders = self._orders()
        rows = [self._invoice(group, orders) for group in self.records]
        current = {Key(source, "invoices", id): rest for source, id, *rest in self.conn.execute(
            "SELECT source, source_id, invoice_id, matched_by FROM core.invoice_source_ids")}
        ranks = {key: self._invoice_rank(key) for group in self.records for key in group}
        ids = keep_ids(self.records, {key: row[0] for key, row in current.items()}, ranks)
        self.conn.execute("SET CONSTRAINTS core.invoices_source_source_id_key DEFERRED")
        fields = [column(name, about) for name, about in ENTITIES["invoices"].items()]
        stored, stale = self._store("invoices", ["source", "source_id", *fields], ids, rows)
        links = {}
        for id, group in zip(stored, self.records, strict=True):
            for key in group:
                self.invoice_of[key] = id
                links[key] = (id, paired.reasons.get(key))
        _sync_links(self.conn, "invoice_source_ids", ("source", "source_id"),
                    ("invoice_id", "matched_by"),
                    {(k.source, k.source_id): tuple(v) for k, v in current.items()},
                    {(k.source, k.source_id): v for k, v in links.items()})
        self.result.joined["invoices"] = sum(len(g) > 1 for g in self.records)
        return stale

    def _invoice(self, group: Sequence[Key], orders: _Orders) -> tuple[Any, ...]:
        first = self._row(group[0])
        for key in group[1:]:
            if any(self._row(key)[f] != first[f] for f in _AMOUNTS):
                self._problem(key, f"has other amounts than {label(group[0])}, whose amounts count")
        values: list[Any] = [group[0].source, group[0].source_id]
        for field_name in ENTITIES["invoices"]:
            if field_name == "company":
                values.append(self.invoices[group[0]].company)
            elif field_name == "purchase_order":
                given = [(k, r) for k in group if (r := self._row(k)["purchase_order"])]
                found = [id for k, r in given if (id := orders.find(
                    k.source, r, self.invoices[group[0]].company)) is not None]
                self.result.orders_not_found += bool(given and not found)
                values.append(found[0] if found else None)
            elif field_name in _AMOUNTS:
                values.append(first[field_name])
            else:
                values.append(next((v for k in group
                                    if (v := self._row(k)[field_name]) is not None), None))
        return tuple(values)

    def _orders(self) -> _Orders:
        orders = _Orders({}, defaultdict(set))
        for source, source_id, id, company, number in self.conn.execute(
                "SELECT source, source_id, id, company_id, number FROM core.purchase_orders"):
            if id not in self.stale["purchase_orders"]:
                orders.by_id[source, source_id] = id
                if parts := normalize.document_number(number):
                    orders.by_number[company, parts].add(id)
        orders.refers_to = {name: other for name, c in self.config.connectors.items()
                            if (other := getattr(c, "refers_to", None))}
        return orders

    def _parts(self, entity: str) -> None:
        """Lines and payments. Those of one invoice all come from one source: two systems that
        both have them would add up to twice as much."""
        parts: dict[Key, dict[str, list[Key]]] = defaultdict(lambda: defaultdict(list))
        for key in sorted(self._keys(entity)):
            invoice = self._find(key.source, ("invoices",), self._row(key)["invoice"])
            if invoice is None:
                self._problem(key, "its invoice is not known, so it was not loaded")
            else:
                parts[invoice][key.source].append(key)
        keys, rows = [], []
        for group in self.records:
            # The invoice's own source first, then others that refer to it.
            found = [(record, source) for record in group
                     for source in sorted(parts.get(record, ()),
                                          key=lambda s, r=record: (s != r.source, s))]
            if not found:
                continue
            record, source = found[0]
            if entity == "invoice_lines":
                chosen = parts[record][source]
                # A line that is gone while others are there was taken off the invoice.
                chosen = [k for k in chosen if not self._row(k)[_GONE]] or chosen
            else:
                chosen = [k for r in group for k in parts.get(r, {}).get(source, ())]
            for key in chosen:
                row = self._row(key)
                keys.append(key)
                rows.append((key.source, key.source_id,
                             *(self.invoice_of[record] if f == "invoice" else row[f]
                               for f in ENTITIES[entity])))
        self._by_source(entity, keys, rows)
        self._delete(entity, self.stale[entity])

    # -- suggestions ----------------------------------------------------------

    def _suggestions(self, companies: Resolved, invoices: Paired) -> None:
        current = {tuple(row[1:7]): (row[0], *row[7:]) for row in self.conn.execute(
            "SELECT id, source_a, entity_a, source_id_a, source_b, entity_b, source_id_b, "
            "reason, confidence::float8 FROM core.match_suggestions")}
        wanted = {(*m.a, *m.b): m for m in [*companies.suggestions, *invoices.suggestions]}
        self.conn.execute("DELETE FROM core.match_suggestions WHERE id = ANY(%s)",
                          ([row[0] for pair_, row in current.items() if pair_ not in wanted],))
        ids = {}
        for pair_, m in wanted.items():
            if pair_ in current:
                id, *rest = current[pair_]
                if rest != [m.reason, _confidence(m)]:
                    self.conn.execute("UPDATE core.match_suggestions SET reason = %s, "
                                      "confidence = %s WHERE id = %s",
                                      (m.reason, _confidence(m), id))
            else:
                added = self.conn.execute(
                    "INSERT INTO core.match_suggestions (source_a, entity_a, source_id_a, "
                    "source_b, entity_b, source_id_b, reason, confidence) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (*pair_, m.reason, _confidence(m))).fetchone()
                assert added is not None
                id = added[0]
            ids[pair_] = id

        at_stake = {(ids[*m.a, *m.b], id) for m in invoices.suggestions
                    for id in self._copies([m.a, m.b])}
        by_company = defaultdict(list)
        for i in self.invoices.values():
            by_company[i.company].append(i)
        for m in companies.suggestions:
            both = [by_company[self.company_of[k]] for k in (m.a, m.b)]
            at_stake |= {(ids[*m.a, *m.b], id) for id in self._if_one(*both)}
        have = set(self.conn.execute(
            "SELECT suggestion_id, invoice_id FROM core.match_suggestion_invoices").fetchall())
        with self.conn.cursor() as cur:
            cur.executemany("DELETE FROM core.match_suggestion_invoices "
                            "WHERE suggestion_id = %s AND invoice_id = %s",
                            sorted(have - at_stake))
            cur.executemany("INSERT INTO core.match_suggestion_invoices VALUES (%s, %s)",
                            sorted(at_stake - have))

        self.result.suggestions = len(wanted)
        doubtful = {id for _, id in at_stake}
        for group in self.records:
            if self.invoice_of[group[0]] in doubtful:
                row = self._row(group[0])
                self.result.doubtful.setdefault(
                    (row["direction"], row["currency"]), Total()).add(row)

    def _copies(self, keys: Iterable[Key]) -> set[int]:
        """Of invoices that may be one, all but the one that would stay."""
        ids = [self.invoice_of[k] for k in sorted(keys, key=self._invoice_rank)
               if k in self.invoice_of]
        return set(ids) - set(ids[:1])

    def _if_one(self, some: Sequence[Invoice], others: Sequence[Invoice]) -> set[int]:
        """The invoices that would no longer count if the two companies were one."""
        side = {i.key: n for n, found in enumerate((some, others)) for i in found}
        found = pair([replace(i, company=0) for i in (*some, *others)], self.invoice_decisions)
        copies: set[int] = set()
        for group in [*found.groups, *([m.a, m.b] for m in found.suggestions)]:
            if len({side[k] for k in group}) > 1:
                copies |= self._copies(group)
        return copies

    # -- writing --------------------------------------------------------------

    def _by_source(self, entity: str, keys: Sequence[Key], rows: Sequence[tuple[Any, ...]]) -> None:
        """Stores rows that are known by their source and its id."""
        have = {(source, source_id): id for id, source, source_id in self.conn.execute(
            sql.SQL("SELECT id, source, source_id FROM core.{}").format(sql.Identifier(entity)))}
        columns = [column(name, about) for name, about in ENTITIES[entity].items()]
        _, self.stale[entity] = self._store(
            entity, ["source", "source_id", *columns],
            [have.get((k.source, k.source_id)) for k in keys], rows)

    def _store(self, table: str, columns: Sequence[str], ids: Sequence[int | None],
               rows: Sequence[tuple[Any, ...]], which: str = "") -> tuple[list[int], set[int]]:
        """Writes the rows that are new or differ. Returns the id of each row, and the ids that
        are in the table and no longer wanted."""
        names = sql.SQL(", ").join(map(sql.Identifier, columns))
        target = sql.Identifier("core", table)
        current = {row[0]: row[1:] for row in self.conn.execute(
            sql.SQL("SELECT id, {} FROM {} " + which).format(names, target))}
        changed = [(*row, id) for id, row in zip(ids, rows, strict=True)
                   if id is not None and current[id] != row]
        new = [n for n, id in enumerate(ids) if id is None]
        stored = list(ids)
        with self.conn.cursor() as cur:
            cur.executemany(sql.SQL("UPDATE {} SET {}, updated_at = now() WHERE id = %s").format(
                target, sql.SQL(", ").join(
                    sql.SQL("{} = %s").format(sql.Identifier(c)) for c in columns)), changed)
            if new:
                cur.executemany(sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING id").format(
                    target, names, sql.SQL(", ").join(sql.Placeholder() * len(columns))),
                    [rows[n] for n in new], returning=True)
                for n in new:
                    row = cur.fetchone()
                    assert row is not None
                    stored[n] = row[0]
                    cur.nextset()
        self.result.counts[table] = Count(len(rows), len(changed) + len(new))
        return [id for id in stored if id is not None], current.keys() - set(ids)

    def _delete(self, table: str, ids: set[int]) -> None:
        self.conn.execute(sql.SQL("DELETE FROM core.{} WHERE id = ANY(%s)").format(
            sql.Identifier(table)), (sorted(ids),))
        self.result.counts[table].removed = len(ids)


def _confidence(match: Match | None) -> float | None:
    """As the column keeps it."""
    return None if match is None or match.confidence is None else round(match.confidence, 3)


@dataclass
class _Orders:
    by_id: dict[tuple[str, str], int]
    by_number: dict[tuple[int, tuple[str, ...]], set[int]]
    refers_to: dict[str, str] = field(default_factory=dict)

    def find(self, source: str, reference: str, company: int) -> int | None:
        """By its id in the same system, or else by its number among the company's orders."""
        for owner in (source, self.refers_to.get(source, source)):
            if (owner, reference) in self.by_id:
                return self.by_id[owner, reference]
        found = self.by_number.get((company, normalize.document_number(reference)), set())
        return next(iter(found)) if len(found) == 1 else None


def _similar(conn: psycopg.Connection, names: set[str],
             minimum: float) -> dict[tuple[str, str], float]:
    conn.execute("CREATE TEMPORARY TABLE compared (name text) ON COMMIT DROP")
    with conn.cursor() as cur, cur.copy("COPY compared FROM STDIN") as copy:
        for one in sorted(names):
            copy.write_row((one,))
    conn.execute("CREATE INDEX ON compared USING gin (name gin_trgm_ops)")
    conn.execute("ANALYZE compared")
    conn.execute("SELECT set_config('pg_trgm.similarity_threshold', %s, true)", (str(minimum),))
    return {(a, b): score for a, b, score in conn.execute(
        "SELECT a.name, b.name, similarity(a.name, b.name) FROM compared a "
        "JOIN compared b ON a.name % b.name AND a.name < b.name")}


def _sync_links[K: tuple[str, ...]](
        conn: psycopg.Connection, table: str, key: Sequence[str], values: Sequence[str],
        current: Mapping[K, tuple[Any, ...]], wanted: Mapping[K, tuple[Any, ...]]) -> None:
    names = [*key, *values]
    with conn.cursor() as cur:
        cur.executemany(sql.SQL("DELETE FROM core.{} WHERE ({}) = ({})").format(
            sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, key)),
            sql.SQL(", ").join(sql.Placeholder() * len(key))),
            [tuple(k) for k in current if k not in wanted])
        cur.executemany(sql.SQL(
            "INSERT INTO core.{} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {}").format(
                sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, names)),
                sql.SQL(", ").join(sql.Placeholder() * len(names)),
                sql.SQL(", ").join(map(sql.Identifier, key)),
                sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(v))
                                   for v in values)),
            [(*k, *v) for k, v in wanted.items() if current.get(k) != v])


def label(key: Key) -> str:
    """As a person writes it: ``erp:V001``."""
    return f"{key.source}:{key.source_id}"
