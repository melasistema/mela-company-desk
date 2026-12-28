"""From staging into ``core``: one row per company, and one per invoice."""

from datetime import timedelta
from decimal import Decimal

import pytest
import yaml
from conftest import DAY, EXAMPLE
from psycopg.errors import InsufficientPrivilege, ReadOnlySqlTransaction

from mela_company_desk.db.canonical import ENTITIES
from mela_company_desk.db.migrate import migrate
from mela_company_desk.demo.dataset import build
from mela_company_desk.demo.files import REGISTERED_LATER, in_erp
from mela_company_desk.demo.load import seed

SPEND = """
    SELECT c.name, currency, sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END)
    FROM core.invoices i JOIN core.companies c ON c.id = i.company_id
    WHERE direction = 'received' AND invoice_date >= '{day}'::date - make_interval(months => {n})
    GROUP BY 1, 2 ORDER BY 1, 2"""


def core(env, query):
    return env.rows(query, "tool_reader")


def one(env, query):
    ((value,),) = core(env, query)
    return value


def edit_yaml(env, name, **changes):
    path = env.root / name
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), **changes}))


def everything(env):
    """All of ``core`` with its ids, and when each row was written."""
    tables = [*ENTITIES, "company_source_ids", "invoice_source_ids", "match_suggestions",
              "match_suggestion_invoices"]
    return {t: sorted(map(str, core(env, f"SELECT * FROM core.{t}"))) for t in tables}


def by_value(rows_of, entity):
    """The rows of an entity, with every reference replaced by something that is the same in
    another database, and without what the files do not hold."""
    label = {"companies": "(SELECT name FROM core.companies r WHERE r.id = t.company_id)",
             "invoices": "(SELECT number || name FROM core.invoices r JOIN core.companies c "
                         "ON c.id = r.company_id WHERE r.id = t.invoice_id)",
             "purchase_orders": "(SELECT number FROM core.purchase_orders r "
                                "WHERE r.id = t.purchase_order_id)"}
    fields = [label[f.entity] if f.entity else f"t.{n}" for n, f in ENTITIES[entity].items()]
    return sorted(map(str, rows_of(f"SELECT {', '.join(fields)} FROM core.{entity} t")))


@pytest.fixture(scope="module")
def seeded(scratch):
    db = scratch()
    migrate(db)
    seed(db, DAY)

    def rows(query):
        with db.connect("tool_reader") as conn:
            return conn.execute(query).fetchall()
    return rows


def test_the_files_give_the_same_core_as_the_seed(env, seeded):
    out = env.sync().out
    assert "2 matches to confirm" in out
    assert "counted twice: 4 invoices received, net 4370.00 EUR" in out
    for months in (3, 6, 12):
        query = SPEND.format(day=DAY, n=months)
        expected, found = dict_of(seeded(query)), dict_of(core(env, query))
        extra = {k: v - expected[k] for k, v in found.items() if v != expected[k]}
        assert sum(extra.values()) == Decimal("4370.00")
        assert {name for name, _ in extra} == {"Pulizie Demo S.r.l.", "Trasporti Demo S.r.l."}

    env.identity("accept", 1, 2)
    for months in (3, 6, 12):
        query = SPEND.format(day=DAY, n=months)
        assert core(env, query) == seeded(query)
    # The ERP's date of that invoice is the day it was registered, and the ERP comes first.
    late = f"SELECT invoice_date FROM core.invoices WHERE source_id = '{REGISTERED_LATER}'"
    ((moved,),), ((sent,),) = core(env, late), seeded(late)
    assert moved == sent + timedelta(days=4)
    with env.db.connect() as conn:
        conn.execute("UPDATE core.invoices SET invoice_date = %s WHERE source_id = %s",
                     (sent, REGISTERED_LATER))
    for entity in ENTITIES:
        if entity != "accounts":
            assert by_value(lambda q: core(env, q), entity) == by_value(seeded, entity), entity


def dict_of(rows):
    return {(name, currency): total for name, currency, total in rows}


def test_a_second_sync_writes_nothing(env):
    env.sync()
    before = everything(env)
    env.sync()
    env.sync("--all", "--full")
    assert everything(env) == before


def test_where_a_company_and_an_invoice_come_from(env):
    env.sync()
    assert core(env, "SELECT source, matched_by, confidence FROM core.company_source_ids "
                "WHERE company_id = (SELECT company_id FROM core.company_source_ids "
                "WHERE source_id = 'V001') ORDER BY 1") == [
        ("erp", "vat_id", 1), ("sdi", "vat_id", 1)]
    assert core(env, "SELECT source, source_id, matched_by FROM core.invoice_source_ids "
                "WHERE invoice_id = (SELECT invoice_id FROM core.invoice_source_ids "
                "WHERE source_id = 'V001-001') ORDER BY 1")[0] == ("erp", "V001-001", "number")
    assert one(env, "SELECT count(*) FROM core.invoices WHERE source = 'sdi'") == 4


def test_every_load_is_on_record(env):
    env.sync()
    ((status, counts, problems, error),) = owner(
        env, "SELECT status, counts, problems, error FROM audit.load_runs")
    assert (status, problems, error) == ("ok", [], None)
    assert counts["invoices"] == {"rows": 544, "changed": 544, "removed": 0}
    assert counts["suggestions"] == 2


def owner(env, query):
    with env.db.connect() as conn:
        return conn.execute(query).fetchall()


def test_a_corrected_vat_number_moves_the_link(env):
    env.sync()
    name = "SELECT count(*) FROM core.companies WHERE name LIKE 'Acciai%'"
    assert one(env, name) == 1
    id = one(env, "SELECT company_id FROM core.company_source_ids WHERE source_id = 'V001'")
    env.edit("erp/anagrafica.csv", "IT00000010000", "IT00000990009")
    env.sync()
    assert one(env, name) == 2
    env.edit("erp/anagrafica.csv", "IT00000990009", "IT00000010000")
    env.sync()
    assert one(env, name) == 1
    assert one(env, "SELECT company_id FROM core.company_source_ids "
               "WHERE source_id = 'V001'") == id


def test_amounts_that_differ_come_from_one_source_and_are_reported(env):
    env.sync()
    env.edit("erp/fatture.csv", "8.224,80;1.809,46;10.034,26", "8.000,00;1.809,46;9.809,46")
    result = env.sync()
    assert "has other amounts than erp:V001-001" in result.err
    assert core(env, "SELECT net, vat, gross FROM core.invoices WHERE source_id = 'V001-001'") == [
        (Decimal("8000.00"), Decimal("1809.46"), Decimal("9809.46"))]
    problems = owner(env, "SELECT problems FROM audit.load_runs ORDER BY id DESC LIMIT 1")[0][0]
    assert [p[0] for p in problems] == ["sdi"] and "8224" not in str(problems)


def test_what_one_source_lacks_comes_from_the_other(env):
    env.edit("erp/fatture.csv", "V001-001;ACQ;FT;", "V001-001;ACQ;FT;", 1)
    edit_yaml(env, "identity.yaml", prefer_source=["sdi", "erp"])
    env.sync()
    # The e-invoice has no cost center.
    assert core(env, "SELECT i.source, i.cost_center, o.source_id FROM core.invoices i "
                "JOIN core.invoice_source_ids s ON s.invoice_id = i.id "
                "JOIN core.purchase_orders o ON o.id = i.purchase_order_id "
                "WHERE s.source_id = 'V001-001'") == [("sdi", "production", "V001-001")]
    # Its lines count, and those of the ERP do not on top.
    assert core(env, "SELECT DISTINCT l.source FROM core.invoice_lines l "
                "JOIN core.invoice_source_ids s USING (invoice_id) "
                "WHERE s.source_id = 'V001-001'") == [("sdi",)]
    assert one(env, "SELECT count(*) FROM (SELECT i.net - sum(l.net) AS off FROM core.invoices i "
               "JOIN core.invoice_lines l ON l.invoice_id = i.id GROUP BY i.id) x "
               "WHERE off <> 0") == 0


def test_only_one_source_counts(env):
    edit_yaml(env, "identity.yaml", invoices={"count_received_from": ["erp"]})
    out = env.sync().out
    assert "core:    540 invoices, 540 changed" in out
    # The one that the ERP has under another day, and three of a company nobody confirmed yet.
    assert "not counted, because no counting source has them: 4 invoices received" in out
    assert "1 look like one" in out
    assert "1 match to confirm" in out and "counted twice" not in out

    # An invoice that the ERP has not registered.
    path = env.root / "data/erp/fatture.csv"
    path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                            if not line.startswith("V001-001;")))
    env.sync("erp", "--full")
    assert one(env, "SELECT count(*) FROM core.invoices") == 540  # gone, and kept
    edit_yaml(env, "connectors/erp.yaml", missing="remove")
    result = env.sync("erp")
    assert "core:    539 invoices, 0 changed, 1 removed" in result.out
    assert "5 invoices received" in result.out


def test_a_record_that_is_gone(env):
    env.sync()
    before = everything(env)
    path = env.root / "data/erp/contatti.csv"
    lines = path.read_text()
    path.write_text("".join(lines.splitlines(keepends=True)[:-1]))
    assert "core: kept 1 records that are gone from erp" in env.sync("erp", "--full").out
    assert everything(env) == before
    edit_yaml(env, "connectors/erp.yaml", missing="remove")
    assert "core:     20 contacts, 0 changed, 1 removed" in env.sync("erp", "--full").out
    path.write_text(lines)
    assert "core:     21 contacts, 1 changed" in env.sync("erp").out


def test_a_company_that_is_gone_stays_while_invoices_refer_to_it(env):
    edit_yaml(env, "connectors/erp.yaml", missing="remove")
    env.sync()
    path = env.root / "data/erp/anagrafica.csv"
    path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                            if not line.startswith("C001;")))
    env.sync("erp", "--full")
    assert one(env, "SELECT count(*) FROM core.companies WHERE name LIKE 'Pompe%'") == 1
    assert one(env, "SELECT count(*) FROM core.invoices") == 544


def test_a_line_taken_off_an_invoice(env):
    env.sync()
    ((key,),) = env.rows("SELECT source_id FROM staging.erp_invoice_lines "
                         "WHERE invoice = 'V001-001' AND line_no = 2")
    path = env.root / "data/erp/righe_fatture.csv"
    path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                            if not line.startswith("V001-001;2;")))
    env.sync("erp", "--full")
    assert one(env, f"SELECT count(*) FROM core.invoice_lines WHERE source_id = '{key}'") == 0


def test_a_reference_to_nothing(env):
    env.edit("erp/pagamenti.csv", ";V001-005;", ";NOBODY;")
    env.edit("erp/contatti.csv", ";V001;", ";V999;")
    result = env.sync()
    assert "core: erp: contacts P-V001: its company is not known" in result.err
    assert "core: erp: payments PAY-V001-005: its invoice is not known" in result.err
    assert "NOBODY" not in result.err
    assert one(env, "SELECT count(*) FROM core.payments") == len(build(DAY)["payments"]) - 1


def test_payments_of_another_system(env):
    """An accounting package with payments only, by the ERP's invoice ids."""
    write_accounting(env, "pay-1;V002-001;2026-12-20;10.00\n")
    env.sync()
    paid = ("SELECT p.source, i.source_id, p.amount, p.currency FROM core.payments p "
            "JOIN core.invoices i ON i.id = p.invoice_id "
            "WHERE i.source_id IN ('V002-001', 'V002-003') ORDER BY 1")
    # The ERP has no payment for the first one yet.
    assert ("accounting", "V002-001", Decimal("10.00"), "EUR") in core(env, paid)
    # It has the one of the other, and the same payment is not added again.
    write_accounting(env, "pay-1;V002-001;2026-12-20;10.00\npay-2;V002-003;2026-12-20;10.00\n")
    env.sync()
    assert [row[:2] for row in core(env, paid)] == [("accounting", "V002-001"),
                                                    ("erp", "V002-003")]
    # Its file is taken out of the config: the data stays.
    before = everything(env)
    (env.root / "connectors/accounting.yaml").unlink()
    assert "accounting has data here and no file" in env.sync().err
    assert everything(env) == before


def write_accounting(env, rows):
    folder = env.root / "data/accounting"
    folder.mkdir(exist_ok=True)
    (folder / "payments.csv").write_text("id;invoice;day;amount\n" + rows)
    (env.root / "connectors/accounting.yaml").write_text(yaml.safe_dump({
        "name": "accounting", "kind": "file", "format": "csv", "path": "data/accounting",
        "delimiter": ";", "refers_to": "erp", "entities": {"payments": {
            "file": "payments.csv", "id": "id", "fields": {
                "invoice": "invoice", "paid_on": "day", "amount": "amount"}}}}))


def test_crm_accounts(env):
    with env.db.connect("staging_writer") as conn:
        conn.execute("CREATE TABLE staging.crm_accounts "
                     "(source_id text PRIMARY KEY, name text, vat_id text, owner text)")
        conn.execute("INSERT INTO staging.crm_accounts VALUES ('A1', 'Pompe Demo', NULL, 'x'), "
                     "('A2', 'Somebody Else', 'IT00000130006', 'x'), ('A3', NULL, NULL, 'x')")
    result = env.sync()
    # Without its legal form the name is the same, but a name alone is for a person to confirm.
    assert "3 matches to confirm" in result.out
    assert "crm: accounts A3: has no usable name" in result.err
    assert core(env, "SELECT c.name FROM core.accounts a JOIN core.companies c "
                "ON c.id = a.company_id ORDER BY a.source_id") == [
        ("Pompe Demo",), ("Pompe Demo S.p.A.",)]


# -- what a load refuses ------------------------------------------------------


def test_demo_data(env):
    seed(env.db, DAY)
    before = everything(env)
    result = env.sync(code=1)
    assert "db seed --remove" in result.err and result.out == ""
    assert owner(env, "SELECT count(*) FROM audit.sync_runs") == [(0,)]
    assert everything(env) == before
    env.run("db", "seed", "--remove")
    env.sync()
    assert "erp" in env.run("db", "seed", code=1).err


def test_a_failure_halfway(env):
    env.sync()
    before = everything(env)
    with env.db.connect() as conn:
        conn.execute("ALTER TABLE core.payments ADD CHECK (amount <> 12.34)")
    env.edit("erp/anagrafica.csv", "Acciai Demo", "Steel Demo")
    env.edit("erp/fatture.csv", "8.224,80;", "8.224,81;")
    ((amount,),) = env.rows("SELECT amount FROM staging.erp_payments "
                            "WHERE source_id = 'PAY-V001-005'")
    written = f"{amount:,}".translate(str.maketrans(",.", ".,"))
    path = env.root / "data/erp/pagamenti.csv"
    path.write_text("".join(line.replace(written, "12,34") if line.startswith("PAY-V001-005;")
                            else line for line in path.read_text().splitlines(keepends=True)))
    result = env.sync(code=1)
    assert "core was not changed" in result.err and "erp:" in result.out
    assert everything(env) == before
    status, error = owner(env, "SELECT status, error FROM audit.load_runs "
                          "ORDER BY id DESC LIMIT 1")[0]
    assert status == "failed" and "CheckViolation" in error and "12.34" not in error


def test_a_load_that_was_killed_is_closed_by_the_next(env):
    with env.db.connect("audit_writer") as conn:
        conn.execute("INSERT INTO audit.load_runs DEFAULT VALUES")
    env.sync()
    assert owner(env, "SELECT status, error FROM audit.load_runs ORDER BY id") == [
        ("failed", "the run was interrupted"), ("ok", None)]


def test_two_loads_at_once(env, monkeypatch):
    monkeypatch.setattr("mela_company_desk.identity.load._WAIT", "SET LOCAL lock_timeout = '1ms'")
    with env.db.connect("core_writer") as conn, conn.transaction():
        conn.execute("LOCK TABLE core.companies IN SHARE ROW EXCLUSIVE MODE")
        assert "another load is still running" in env.sync(code=1).err
    env.sync()


def test_staging_that_was_emptied(env):
    env.sync()
    before = everything(env)
    with env.db.connect("staging_writer") as conn:
        conn.execute("TRUNCATE staging.erp_invoices")
    assert "core has invoices of erp, and staging has none left" in env.sync("sdi", code=1).err
    assert everything(env) == before
    env.sync()
    assert everything(env) == before


def test_a_failed_connector_does_not_stop_the_load(env):
    (env.root / "data/erp/contatti.csv").unlink()
    result = env.sync(code=1)
    assert "erp:" in result.err and "nothing of it was changed" in result.err
    assert "core:     41 invoices" in result.out  # those of the other connector


def test_the_example_plants_what_the_tests_look_for():
    assert (EXAMPLE / "identity.yaml").is_file()
    data = build(DAY)
    known = in_erp(data)
    assert [a["source_id"] for a, b in zip(data["companies"], known["companies"], strict=True)
            if a != b] == ["V012"]
    ((sent, registered),) = [(a, b) for a, b in zip(data["invoices"], known["invoices"],
                                                    strict=True) if a != b]
    assert sent["source_id"] == REGISTERED_LATER and registered["invoice_date"] <= DAY


@pytest.mark.parametrize(("role", "statement"), [
    ("staging_writer", "DELETE FROM core.companies"),
    ("tool_reader", "UPDATE core.match_suggestions SET reason = 'x'"),
    ("core_writer", "DELETE FROM core.match_decisions"),
    ("core_writer", "UPDATE core.match_decisions SET same = false"),
    ("core_writer", "SELECT * FROM audit.load_runs"),
    ("audit_writer", "DELETE FROM audit.load_runs"),
    ("audit_writer", "SELECT problems FROM audit.load_runs"),
])
def test_may_not(db, role, statement):
    with db.connect(role) as conn, pytest.raises(
            (InsufficientPrivilege, ReadOnlySqlTransaction)):
        conn.execute(statement)


def test_a_tool_may_read_what_is_uncertain(db):
    with db.connect("tool_reader") as conn:
        conn.execute("SELECT * FROM core.match_suggestions JOIN core.match_suggestion_invoices "
                     "ON suggestion_id = id")
