"""``sync``: from the sources into staging, on a real database."""

import os
import re
import shutil
from datetime import timedelta
from decimal import Decimal

import pytest
import yaml
from conftest import DAY, Env
from psycopg.conninfo import make_conninfo

from mela_company_desk.config.connectors import ConnectorBase
from mela_company_desk.connectors import registry
from mela_company_desk.connectors.base import RawRecord, SourceInfo, StagingRow
from mela_company_desk.db.canonical import ENTITIES
from mela_company_desk.db.migrate import migrate
from mela_company_desk.demo.dataset import build
from mela_company_desk.demo.files import in_erp, with_einvoice, write


def test_the_example_arrives_as_the_demo_company(env):
    out = env.sync().out
    assert "erp:    540 invoices read, 540 changed\n" in out
    data = in_erp(build(DAY))
    for entity in ("companies", "contacts", "purchase_orders", "sales_orders", "invoices",
                   "invoice_lines", "payments"):
        names = list(ENTITIES[entity])
        found = {row[0]: dict(zip(names, row[1:], strict=True)) for row in env.rows(
            f"SELECT source_id, {', '.join(names)} FROM staging.erp_{entity}")}
        expected = {str(r["source_id"]).replace("/", "|") if entity == "invoice_lines"
                    else r["source_id"]: {n: r[n] for n in names} for r in data[entity]}
        assert found == expected, entity

    # What comes through SDI as well has the same figures there.
    data = build(DAY)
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


def test_a_second_run_changes_nothing_and_an_edit_changes_one_row(env):
    env.sync()
    before = env.state()
    out = env.sync().out
    assert out.count(" 0 changed") == 10 + 8  # staging, and core
    assert not re.search(r"\b[1-9]\d* (changed|removed)", out)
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


def test_a_negative_credit_note_is_loaded_positive(env):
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
                    "FROM core.invoices i JOIN core.invoice_lines l "
                    "ON l.invoice_id = i.id WHERE i.source_id = 'V001-credit'",
                    "core_writer") == [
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
    colours: list[str] = []


class Plugin:
    kind = "counter"
    settings = PluginSettings
    entities = ("companies",)
    asked = []
    rows = 3

    def __init__(self, settings, setting):
        pass

    def discover(self):
        return SourceInfo(["fine"])

    def extract(self, since):
        self.asked.append(dict(since))
        for n in range(int(since.get("companies", 0)), self.rows):
            yield RawRecord("companies", str(n), n)

    def map(self, record):
        return [StagingRow("companies", str(record.data), {"name": f"Company {record.data}"})]

    def watermarks(self, held):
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
        path.write_text(yaml.safe_dump({"name": "mine", "kind": "counter", **more}))

    write(colour="red")
    assert "mine.yaml: colour: unknown key" in env.sync("mine", code=1).err
    write()
    assert "3 companies read, 3 changed" in env.sync("mine").out
    monkeypatch.setattr(Plugin, "rows", 5)
    assert "2 companies read, 2 changed" in env.sync("mine").out
    assert "5 companies read, 0 changed" in env.sync("mine", "--full").out
    assert "0 companies read, 0 changed" in env.sync("mine").out
    write(colours=["red"])
    assert "5 companies read, 0 changed" in env.sync("mine").out  # with other settings, all of it
    assert Plugin.asked == [{}, {"companies": "3"}, {}, {"companies": "5"}, {}]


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


# -- demo files made again on another day -------------------------------------

#: Every invoice as a person sees it, without ids, which differ between two databases.
INVOICES = """
    SELECT c.name, i.direction, i.doc_type, i.number, i.invoice_date, i.net, i.vat, i.gross,
           (SELECT count(*) FROM core.invoice_lines l WHERE l.invoice_id = i.id),
           (SELECT array_agg(s.source ORDER BY s.source) FROM core.invoice_source_ids s
            WHERE s.invoice_id = i.id)
    FROM core.invoices i JOIN core.companies c ON c.id = i.company_id ORDER BY 1, 2, 3, 4, 5, 10"""
RECEIVED = "SELECT count(*), sum(net) FROM core.invoices WHERE direction = 'received'"


def core(env, query):
    with env.db.connect() as conn:
        return conn.execute(query).fetchall()


def test_demo_files_of_another_day(env, scratch, monkeypatch, capsys):
    env.sync()
    write(env.root / "data", DAY + timedelta(days=1))
    env.sync()
    doubled = core(env, RECEIVED)
    out = env.sync("--all", "--renew-demo").out
    assert re.search(r"core: .* invoices, .*[1-9]\d* removed", out)
    renewed, received = core(env, INVOICES), core(env, RECEIVED)
    held = env.rows("SELECT count(*) FROM staging.sdi_invoices")
    # The run says how many it took out.
    assert env.last("sdi")["invoices"][2] > 0

    fresh = Env(scratch(), env.root, capsys)
    migrate(fresh.db)
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**fresh.db.params))
    fresh.sync()
    assert renewed == core(fresh, INVOICES)
    assert held == fresh.rows("SELECT count(*) FROM staging.sdi_invoices")
    # Without the option there were more, or this test shows nothing.
    assert doubled[0][0] > received[0][0] and doubled[0][1] > received[0][1]


def test_renewing_in_one_step_and_again(env):
    env.sync()
    write(env.root / "data", DAY + timedelta(days=1))
    env.sync("--all", "--renew-demo")
    before = env.state()
    out = env.sync("--all", "--renew-demo").out
    assert not re.search(r"\b[1-9]\d* (changed|removed)", out)
    assert env.state() == before


def another_seller(env):
    path = sorted((env.root / "data/einvoices").iterdir())[0]
    number = path.name[2:13]
    path.write_text(path.read_text().replace(number, "01234567890"))


def another_in_staging(env):
    with env.db.connect("staging_writer") as conn:
        conn.execute("UPDATE staging.sdi_companies SET vat_id = 'IT01234567890' WHERE source_id "
                     "= (SELECT min(source_id) FROM staging.sdi_companies)")


def one_without_a_number(env):
    with env.db.connect("staging_writer") as conn:
        conn.execute("UPDATE staging.sdi_companies SET vat_id = NULL WHERE source_id "
                     "= (SELECT min(source_id) FROM staging.sdi_companies)")


def an_invoice_of_nobody(env):
    with env.db.connect("staging_writer") as conn:
        conn.execute("DELETE FROM staging.sdi_companies WHERE source_id "
                     "= (SELECT min(source_id) FROM staging.sdi_companies)")


def unreadable(env):
    sorted((env.root / "data/einvoices").iterdir())[0].write_text("<broken")


def empty(env):
    for path in (env.root / "data/einvoices").iterdir():
        path.unlink()


@pytest.mark.parametrize(("damage", "message"), [
    (another_seller, "the files hold e-invoices of others"),
    (another_in_staging, "staging holds e-invoices of others"),
    (one_without_a_number, "staging holds e-invoices of others"),
    (an_invoice_of_nobody, "staging holds e-invoices of others"),
    (unreadable, "every file has to be readable"),
    (empty, "no .xml or .p7m file"),
])
def test_only_the_demo_is_ever_renewed(env, damage, message):
    env.sync()
    write(env.root / "data", DAY + timedelta(days=1))
    damage(env)
    before, loaded = env.state(), core(env, INVOICES)
    err = env.sync("sdi", "--renew-demo", code=1).err
    assert message in err and "nothing of it was changed" in err
    assert "01234567890" not in err
    assert env.state() == before
    assert {run[0] for run in env.last("sdi").values()} == {"failed"}
    if not message.startswith("staging"):  # else the load follows what the test did to it
        assert core(env, INVOICES) == loaded
