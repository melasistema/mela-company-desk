"""``sync``: from the sources into staging, on a real database."""

import os
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from psycopg.conninfo import make_conninfo

from mela_company_desk.cli import main
from mela_company_desk.config.connectors import ConnectorBase
from mela_company_desk.connectors import registry
from mela_company_desk.connectors.base import RawRecord, SourceInfo, StagingRow
from mela_company_desk.db.canonical import ENTITIES
from mela_company_desk.db.migrate import migrate
from mela_company_desk.demo.dataset import build
from mela_company_desk.demo.files import with_einvoice, write

EXAMPLE = Path(__file__).parents[2] / "config.example"
DAY = date(2026, 12, 28)


class Env:
    def __init__(self, db, root, capsys):
        self.db, self.root, self.capsys = db, root, capsys

    def sync(self, *args, code=0):
        self.capsys.readouterr()
        assert main(["sync", "--dir", str(self.root), *(args or ["--all"])]) == code
        return self.capsys.readouterr()

    def rows(self, query, role="staging_writer"):
        with self.db.connect(role) as conn:
            return conn.execute(query).fetchall()

    def state(self):
        """Everything in staging, except which run it was."""
        tables = [t for (t,) in self.rows(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'staging' ORDER BY 1")]
        return {t: sorted(map(str, self.rows(f"SELECT * FROM staging.{t}"))) for t in tables}

    def last(self, connector="erp"):
        """entity → (status, read, changed, rejected, error) of the latest run."""
        return {entity: tuple(rest) for entity, *rest in self.rows(
            "SELECT entity, status, rows_read, rows_changed, rows_rejected, error "
            "FROM audit.sync_runs WHERE run_id = (SELECT run_id FROM audit.sync_runs "
            f"WHERE connector = '{connector}' ORDER BY id DESC LIMIT 1)")}

    def edit(self, file, old, new, count=1):
        path = self.root / "data" / file
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new, count))


@pytest.fixture
def env(scratch, tmp_path, monkeypatch, capsys):
    db = scratch()
    migrate(db)
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**db.params))
    # Another part of the config needs these, and sync does not.
    for name in ("LOCAL_LLM_KEY", "ANTHROPIC_API_KEY", "ALERT_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    # Files a developer has generated in the example have other dates.
    shutil.copytree(EXAMPLE, tmp_path / "config", ignore=shutil.ignore_patterns("data"))
    write(tmp_path / "config/data", DAY)
    return Env(db, tmp_path / "config", capsys)


def test_the_example_arrives_as_the_demo_company(env):
    out = env.sync().out
    assert "erp:    540 invoices read, 540 changed\n" in out
    data = build(DAY)
    for entity in ("companies", "contacts", "purchase_orders", "sales_orders", "invoices",
                   "invoice_lines", "payments"):
        names = list(ENTITIES[entity])
        found = {row[0]: dict(zip(names, row[1:], strict=True)) for row in env.rows(
            f"SELECT source_id, {', '.join(names)} FROM staging.erp_{entity}")}
        expected = {str(r["source_id"]).replace("/", "|") if entity == "invoice_lines"
                    else r["source_id"]: {n: r[n] for n in names} for r in data[entity]}
        assert found == expected, entity

    # What comes through SDI as well has the same figures there.
    vat_ids = {r["source_id"]: r["vat_id"] for r in data["companies"]}
    numbers = {r["source_id"]: r["number"] for r in data["purchase_orders"]}
    fields = ("company", "number", "invoice_date", "due_date", "doc_type", "net", "vat", "gross",
              "purchase_order")
    twice = {(vat_ids[r["company"]], *(r[f] for f in fields[1:-1]),
              numbers.get(r["purchase_order"])) for r in with_einvoice(data, DAY)}
    assert set(env.rows(f"SELECT {', '.join(fields)} FROM staging.sdi_invoices")) == twice
    assert len(twice) == 41
    # A credit note has no IBAN on it, and does not take away the one that is known.
    assert env.rows("SELECT count(*) FROM staging.sdi_companies WHERE iban IS NULL") == [(0,)]

    assert env.last()["invoices"] == ("ok", 540, 540, 0, None)
    assert set(env.last("sdi")) == {"companies", "invoices", "invoice_lines"}
    assert env.rows("SELECT count(*) FROM core.companies", "tool_reader") == [(0,)]


def test_a_second_run_changes_nothing_and_an_edit_changes_one_row(env):
    env.sync()
    before = env.state()
    out = env.sync().out
    assert out.count(" 0 changed") == len(out.splitlines()) == 10
    assert env.state() == before
    env.edit("erp/contatti.csv", "Demo Contact V001", "Somebody Else")
    assert "21 contacts read, 1 changed" in env.sync("erp").out
    assert env.rows("SELECT name, changed_at > first_seen_at FROM staging.erp_contacts "
                    "WHERE source_id = 'P-V001'") == [("Somebody Else", True)]


def remove(path):
    shutil.rmtree(path) if path.is_dir() else path.unlink()


def break_every_date(env):
    env.edit("erp/pagamenti.csv", "/20", "-20", count=-1)


@pytest.mark.parametrize(("damage", "message"), [
    (lambda e: remove(e.root / "data/erp"), "the folder data/erp does not exist"),
    (lambda e: [remove(p) for p in (e.root / "data/erp").iterdir()], "no file in data/erp"),
    (lambda e: e.edit("erp/fatture.csv", "imponibile", "netto"), 'no column "imponibile"'),
    (lambda e: (e.root / "data/erp/pagamenti.csv").write_text(
        "id;fattura;data;importo;valuta;metodo\n"), "payments: no rows in pagamenti.csv"),
    (break_every_date, "no row of payments can be read. The first: pagamenti.csv:2: paid_on"),
])
def test_a_failed_run_changes_nothing(env, damage, message):
    env.sync()
    before = env.state()
    env.edit("erp/contatti.csv", "Demo Contact V001", "Somebody Else")
    damage(env)
    result = env.sync(code=1)
    assert message in result.err and "nothing of it was changed" in result.err
    assert "sdi:" in result.out  # the other connector still runs
    assert env.state() == before
    assert {(status, changed) for status, _, changed, _, _ in env.last().values()} == {
        ("failed", 0)}
    assert all(message in run[-1] for run in env.last().values())

    shutil.rmtree(env.root / "data")
    write(env.root / "data", DAY)
    env.sync()
    assert env.last()["payments"][0] == "ok"


def test_a_crash_halfway(env, monkeypatch):
    env.sync()
    before = env.state()
    env.edit("erp/contatti.csv", "Demo Contact V001", "Somebody Else")

    def crash(self):
        raise RuntimeError("postgresql://u:hunter2@h")

    monkeypatch.setattr(registry.FileReader, "extract", lambda self, since: crash(self))
    err = env.sync("erp", code=1).err
    assert "stopped by RuntimeError" in err and "hunter2" not in err
    assert env.state() == before
    monkeypatch.undo()


def test_a_run_that_was_killed_is_closed_by_the_next(env):
    with env.db.connect("audit_writer") as conn:
        conn.execute("INSERT INTO audit.sync_runs (run_id, connector, entity, full_sync) "
                     "VALUES ('dead', 'erp', 'invoices', false)")
    env.sync("erp")
    assert env.rows("SELECT status, error FROM audit.sync_runs WHERE run_id = 'dead'") == [
        ("failed", "the run was interrupted")]


def test_two_syncs_of_one_connector(env):
    with env.db.connect("staging_writer") as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext('mela sync'), hashtext('erp'))")
        result = env.sync(code=1)
    assert "erp: another sync of this connector is running" in result.err
    assert "sdi:" in result.out


def test_a_rejected_row_keeps_its_last_good_version(env):
    env.sync()
    env.edit("erp/fatture.csv", "8.224,80;", "8224.8O;")
    result = env.sync("erp")
    assert "540 invoices read, 0 changed, 1 rejected" in result.out
    assert "fatture.csv:2: net: is not a number in the form its transform gives" in result.err
    assert "8224.8O" not in result.out + result.err
    # The lines and the payment of that invoice are left as they were, with it.
    assert env.rows("SELECT entity, origin, source_id, field FROM staging.erp_rejected "
                    "WHERE entity = 'invoices'") == [
        ("invoices", "fatture.csv:2", "V001-001", "net")]
    assert "its invoice was rejected" in result.err
    assert env.rows("SELECT net FROM staging.erp_invoices WHERE source_id = 'V001-001'") == [
        (Decimal("8224.80"),)]
    assert env.last()["invoices"] == ("ok", 540, 0, 1, None)
    env.edit("erp/fatture.csv", "8224.8O;", "8.224,80;")
    env.sync("erp")
    assert env.rows("SELECT count(*) FROM staging.erp_rejected") == [(0,)]


def test_only_a_full_run_notes_what_is_gone(env):
    env.sync("erp")
    path = env.root / "data/erp/contatti.csv"
    lines = path.read_text().splitlines(keepends=True)
    path.write_text("".join(lines[:-1]))
    missing = "SELECT source_id FROM staging.erp_contacts WHERE missing_since IS NOT NULL"
    env.sync("erp")
    assert env.rows(missing) == []
    assert "20 contacts read, 1 changed" in env.sync("erp", "--full").out
    assert env.rows(missing) == [("P-C009",)]
    path.write_text("".join(lines))
    assert "21 contacts read, 1 changed" in env.sync("erp").out
    assert env.rows(missing) == []


def test_a_negative_credit_note_is_stored_positive(env):
    path = env.root / "data/erp/fatture.csv"
    (row,) = [x for x in path.read_text().splitlines() if x.startswith("V001-credit;")]
    cells = row.split(";")
    for i in (7, 8, 9):
        cells[i] = f"-{cells[i]}"
    env.edit("erp/fatture.csv", row, ";".join(cells))
    env.edit("erp/righe_fatture.csv", "V001-credit;1;Steel bar C45, diameter 60 mm, kg;1.500;1,48;",
             "V001-credit;1;Steel bar C45, diameter 60 mm, kg;-1.500;1,48;-")
    env.sync("erp")
    assert env.rows("SELECT i.net, i.gross, l.net, l.quantity, l.unit_price "
                    "FROM staging.erp_invoices i JOIN staging.erp_invoice_lines l "
                    "ON l.invoice = i.source_id WHERE i.source_id = 'V001-credit'") == [
        tuple(map(Decimal, ("2220.00", "2708.40", "2220.00", "1500.000", "1.4800")))]


def test_the_same_einvoice_again_and_a_different_one_with_its_id(env):
    folder = env.root / "data/einvoices"
    first = sorted(folder.iterdir())[0]
    env.sync("sdi")
    shutil.copy(first, folder / "z-copy.xml")
    assert "0 changed\n" in env.sync("sdi").out.splitlines(keepends=True)[1]
    text = first.read_text()
    line = text[text.index("      <DettaglioLinee>"):text.index("      <DatiRiepilogo>")]
    (folder / "z-copy.xml").write_text(
        text.replace(line, line * 3).replace("<ImponibileImporto>", "<ImponibileImporto>1"))
    before = env.state()["sdi_invoice_lines"]
    result = env.sync("sdi")
    assert f"z-copy.xml: differs from another one with the same id ({first.name})" in result.err
    assert "42 invoices read, 0 changed, 1 rejected" in result.out
    assert env.state()["sdi_invoice_lines"] == before


def test_the_newest_file_wins(env):
    env.sync("erp")
    head, row = (env.root / "data/erp/contatti.csv").read_text().splitlines()[:2]
    new = env.root / "data/erp/contatti-2.csv"
    new.write_text(f"{head}\n{row.replace('Demo Contact V001', 'Somebody Else')}\n")
    os.utime(env.root / "data/erp/contatti.csv", (1e9, 1e9))
    name = "SELECT name, origin FROM staging.erp_contacts WHERE source_id = 'P-V001'"
    env.sync("erp")
    assert env.rows(name) == [("Somebody Else", "contatti-2.csv:2")]
    os.utime(new, (1e8, 1e8))
    env.sync("erp")
    assert env.rows(name) == [("Demo Contact V001", "contatti.csv:2")]


class PluginSettings(ConnectorBase):
    kind: str
    rows: int


class Plugin:
    kind = "counter"
    settings = PluginSettings
    entities = ("companies",)
    asked = []

    def __init__(self, settings, setting):
        self.rows = settings.rows

    def discover(self):
        return SourceInfo(["fine"])

    def extract(self, since):
        self.asked.append(dict(since))
        for n in range(int(since.get("companies", 0)), self.rows):
            yield RawRecord("companies", str(n), n)

    def map(self, record):
        return [StagingRow("companies", str(record.data), {"name": f"Company {record.data}"})]

    def watermarks(self):
        return {"companies": str(self.rows)}


class Entry:
    name = "counter"

    @staticmethod
    def load():
        return Plugin


def test_a_plugin_with_a_watermark(env, monkeypatch):
    monkeypatch.setattr(registry, "entry_points", lambda group: [Entry])
    Plugin.asked.clear()
    path = env.root / "connectors/mine.yaml"

    def write(**more):
        path.write_text(yaml.safe_dump({"name": "mine", "kind": "counter", "rows": 3, **more}))

    write(colour="red")
    assert "mine.yaml: colour: unknown key" in env.sync("mine", code=1).err
    write()
    assert "3 companies read, 3 changed" in env.sync("mine").out
    write(rows=5)
    assert "2 companies read, 2 changed" in env.sync("mine").out
    assert "5 companies read, 0 changed" in env.sync("mine", "--full").out
    assert "0 companies read, 0 changed" in env.sync("mine").out
    assert Plugin.asked == [{}, {"companies": "3"}, {}, {"companies": "5"}]


def test_a_database_that_is_not_migrated(scratch, env, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**scratch().params))
    err = env.sync(code=1).err
    assert "db migrate" in err and "Traceback" not in err


def test_a_field_added_to_the_model_later(env):
    env.sync("erp")
    with env.db.connect("staging_writer") as conn:
        conn.execute("ALTER TABLE staging.erp_companies DROP COLUMN city")
    env.edit("erp/anagrafica.csv", "Brescia", "Bergamo")
    env.sync("erp")
    assert env.rows("SELECT city FROM staging.erp_companies WHERE source_id = 'V001'") == [
        ("Bergamo",)]


