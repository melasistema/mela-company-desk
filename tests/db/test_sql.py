"""``kind: sql``: from another PostgreSQL database, as a user that can only read."""

import shutil
from decimal import Decimal

import pytest
import yaml
from conftest import EXAMPLE, Env
from psycopg import sql as compose
from psycopg.conninfo import make_conninfo

from mela_company_desk.db.migrate import migrate

TABLES = """
CREATE TABLE suppliers (code text, name text, vat text, updated_at timestamptz);
CREATE TABLE bills (no text, supplier text, kind text, day date, net numeric, vat numeric,
                    updated_at timestamptz);
CREATE TABLE lines (bill text, line int, net numeric, updated_at timestamptz);
CREATE TABLE paid (id int, bill text, day date, amount numeric, updated_at timestamptz);
INSERT INTO suppliers VALUES
    ('S1', 'Test Supply S.r.l.', 'IT00000000001', '2025-12-01 10:00Z'),
    ('S2', 'Test Metal S.p.A.', 'IT00000000002', '2026-01-01 10:00Z');
INSERT INTO bills VALUES
    ('B1', 'S1', 'invoice', '2026-01-02', 100, 22, '2026-01-02 10:00Z'),
    ('B2', 'S2', 'invoice', '2026-01-03', 200, 44, '2026-01-03 10:00Z');
INSERT INTO lines VALUES ('B1', 1, 100, '2026-01-02 10:00Z'), ('B2', 1, 200, '2026-01-03 10:00Z');
INSERT INTO paid VALUES (1, 'B1', '2026-01-20', 122, '2026-01-20 10:00Z');
"""

ERP = {
    "name": "live", "kind": "sql", "connection": "${LIVE_URL}", "missing": "remove",
    "entities": {
        "companies": {"table": "suppliers", "id": "code", "watermark": "updated_at",
                      "fields": {"name": "name", "vat_id": "vat"}},
        "invoices": {
            # A percent sign, a brace and a comment at the end all have to arrive as they are.
            "query": "WITH b AS (SELECT *, net + vat AS gross FROM bills WHERE no LIKE 'B%' AND "
                     "no <> '{}') SELECT * FROM b ORDER BY no; ",
            "id": "no", "watermark": "updated_at",
            "fields": {"company": "supplier", "direction": {"value": "received"},
                       "doc_type": "kind", "number": "no", "invoice_date": "day", "net": "net",
                       "vat": "vat", "gross": "gross"}},
        "invoice_lines": {
            "query": "SELECT * FROM lines -- all of them", "id": ["bill", "line"],
            "watermark": "updated_at",
            "fields": {"invoice": "bill", "line_no": "line", "net": "net"}},
        "payments": {"table": "public.paid", "id": "id", "watermark": "updated_at",
                     "fields": {"invoice": "bill", "paid_on": "day", "amount": "amount"}},
    },
}


class Live(Env):
    """A company whose only source is a database, and that database."""

    def __init__(self, db, root, capsys, source):
        super().__init__(db, root, capsys)
        self.source = source
        self.settings = yaml.safe_load(yaml.safe_dump(ERP))
        self.save()

    def save(self):
        (self.root / "connectors/live.yaml").write_text(yaml.safe_dump(self.settings))

    def change(self, statement):
        with self.source.connect() as conn:
            conn.execute(statement)

    def core(self):
        """What the company sees, without ids that depend on the order of the syncs."""
        return {
            "companies": self.rows("SELECT name, vat_id FROM core.companies ORDER BY 1",
                                   "core_writer"),
            "invoices": self.rows("""
                SELECT i.source_id, c.name, i.doc_type, i.net, i.gross,
                    ARRAY(SELECT l.net FROM core.invoice_lines l WHERE l.invoice_id = i.id
                          ORDER BY 1),
                    ARRAY(SELECT p.amount FROM core.payments p WHERE p.invoice_id = i.id
                          ORDER BY 1)
                FROM core.invoices i JOIN core.companies c ON c.id = i.company_id
                ORDER BY 1""", "core_writer"),
        }


@pytest.fixture
def make_live(server, scratch, tmp_path, monkeypatch, capsys):
    source = scratch()
    role = f"reader_{source.name}"
    with source.connect() as conn:
        conn.execute(TABLES)
        name = compose.Identifier(role)
        conn.execute(compose.SQL("CREATE ROLE {} LOGIN PASSWORD 'only-reads'").format(name))
        conn.execute(compose.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(name))
    monkeypatch.setenv("LIVE_URL", f"postgresql://{role}:only-reads@{source.host}:{source.port}/"
                                   f"{source.name}")
    count = 0

    def make():
        nonlocal count
        count += 1
        db, root = scratch(), tmp_path / f"config{count}"
        migrate(db)
        shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("data", "connectors"))
        (root / "connectors").mkdir()
        identity = yaml.safe_load((root / "identity.yaml").read_text())
        identity["prefer_source"] = ["live"]
        identity.pop("invoices", None)
        (root / "identity.yaml").write_text(yaml.safe_dump(identity))
        live = Live(db, root, capsys, source)
        live.role = role
        live.use = lambda: monkeypatch.setenv("DATABASE_URL", make_conninfo(**db.params))
        live.use()
        return live

    yield make
    with source.connect() as conn:
        name = compose.Identifier(role)
        conn.execute(compose.SQL("DROP OWNED BY {0}; DROP ROLE {0}").format(name))


@pytest.fixture
def live(make_live):
    return make_live()


def test_step_by_step_is_the_same_as_everything_at_once(live, make_live):
    steps = [
        # Nothing at all, then something new.
        "SELECT 1",
        "INSERT INTO bills VALUES ('B3', 'S1', 'invoice', '2026-02-01', 50, 11, "
        "'2026-02-01 10:00Z')",
        # Its line and a payment come later.
        "INSERT INTO lines VALUES ('B3', 1, 50, '2026-02-01 11:00Z');"
        "INSERT INTO paid VALUES (2, 'B3', '2026-02-10', 61, '2026-02-10 10:00Z')",
        # A correction of an old invoice.
        "UPDATE bills SET net = 210, vat = 46.2, updated_at = '2026-02-11 10:00Z' WHERE no = 'B2';"
        "UPDATE lines SET net = 210, updated_at = '2026-02-11 10:00Z' WHERE bill = 'B2'",
        # A transaction that began before the last sync, and was seen only after it.
        "INSERT INTO bills VALUES ('B4', 'S2', 'invoice', '2026-02-11', 70, 15.4, "
        "'2026-02-11 09:50Z')",
        # A negative credit note, then its line, then the money that comes back.
        "INSERT INTO bills VALUES ('B5', 'S2', 'credit_note', '2026-02-12', -10, -2.2, "
        "'2026-02-12 10:00Z')",
        "INSERT INTO lines VALUES ('B5', 1, -10, '2026-02-13 10:00Z')",
        "INSERT INTO paid VALUES (3, 'B5', '2026-02-20', -12.2, '2026-02-20 10:00Z')",
        # The money before its credit note.
        "INSERT INTO paid VALUES (4, 'B6', '2026-02-20', -6.1, '2026-02-21 10:00Z')",
        "INSERT INTO bills VALUES ('B6', 'S1', 'credit_note', '2026-02-20', -5, -1.1, "
        "'2026-02-22 10:00Z')",
        # One with no time, that is changed twice without anybody setting one.
        "INSERT INTO suppliers VALUES ('S3', 'Test Tools', 'IT00000000003', NULL)",
        "UPDATE suppliers SET name = 'Test Tools S.r.l.' WHERE code = 'S3'",
        # A time far in the future does not stop what follows it.
        "UPDATE suppliers SET updated_at = '2062-01-01' WHERE code = 'S1'",
        "UPDATE suppliers SET name = 'Test Metal 2', updated_at = '2026-03-01' WHERE code = 'S2'",
    ]
    live.sync()
    for step in steps:
        live.change(step)
        live.use()
        live.sync()
        fresh = make_live()
        fresh.sync()
        assert live.core() == fresh.core(), step
    found = {row[0]: row[2:] for row in live.core()["invoices"]}
    ten = Decimal("10.00")
    assert found["B5"] == ("credit_note", ten, Decimal("12.20"), [ten], [Decimal("12.20")])

    # What was deleted counts until everything is read again.
    live.change("DELETE FROM paid WHERE id = 1; DELETE FROM lines WHERE bill = 'B1'; "
                "DELETE FROM bills WHERE no = 'B1'")
    live.use()
    live.sync()
    fresh = make_live()
    fresh.sync()
    assert live.core() != fresh.core()
    live.use()
    live.sync("--all", "--full")
    assert live.core() == fresh.core()


def test_only_what_changed_is_read(live):
    assert "2 invoices read, 2 changed" in live.sync().out
    # The newest one is always read again.
    out = live.sync().out
    assert "1 invoices read, 0 changed" in out and "1 payments read, 0 changed" in out
    assert live.rows("SELECT DISTINCT watermark FROM audit.sync_runs WHERE entity = 'invoices'") \
        == [("2026-01-03T10:00:00+00:00",)]


def test_a_rejected_row_is_read_until_it_is_repaired(live):
    live.sync()
    live.change("INSERT INTO bills VALUES "
                "('B8', 'S1', 'odd', '2026-02-01', 50, 11, '2026-02-01 10:00Z'),"
                "('B9', 'S1', 'invoice', '2026-03-01', 90, 19.8, '2026-03-01 10:00Z');"
                "INSERT INTO lines VALUES ('B8', 1, 50, '2026-02-01 10:00Z')")
    for _ in range(3):
        result = live.sync()
        assert "B8: doc_type: should be one of" in result.err
        assert "invoices: until its rejected rows can be read, each sync starts from 2026-02-01" \
            in result.out
    # Repaired by hand, and with no new time.
    live.change("UPDATE bills SET kind = 'invoice' WHERE no = 'B8'")
    assert "until" not in live.sync().out
    assert [(i[0], i[5]) for i in live.core()["invoices"]][-2:] == [
        ("B8", [Decimal("50.00")]), ("B9", [])]
    assert "1 invoices read" in live.sync().out


def test_one_new_row_that_is_rejected_does_not_stop_the_rest(live):
    live.change("DELETE FROM bills WHERE no = 'B2'")
    live.sync()
    live.change("UPDATE bills SET kind = 'odd', updated_at = '2026-05-01';"
                "UPDATE suppliers SET name = 'Test New', updated_at = '2026-05-01'")
    assert "2 companies read, 2 changed" in live.sync().out


def test_other_settings_read_everything_again(live):
    live.sync()
    live.settings["entities"]["companies"]["fields"]["name"] = {
        "from": "name", "transform": "upper"}
    live.settings["schedule"] = "every 5m"
    live.save()
    out = live.sync().out
    assert "2 companies read, 2 changed" in out and "1 invoices read" in out
    # Back to the first ones: what was read in between was read with the others.
    live.settings["entities"]["companies"]["fields"]["name"] = "name"
    live.save()
    assert "2 companies read, 2 changed" in live.sync().out
    assert "hunter" not in str(live.rows("SELECT * FROM audit.sync_runs"))


def test_a_table_that_is_empty(live):
    live.change("DELETE FROM paid")
    assert "0 payments read" in live.sync().out  # a new company: nothing was paid yet
    live.change("INSERT INTO paid VALUES (1, 'B1', '2026-01-20', 122, '2026-01-20 10:00Z')")
    live.sync()
    live.change("DELETE FROM paid")
    assert "0 payments read" in live.sync().out
    result = live.sync("--all", "--full", code=1)
    assert "payments: the source has none now, and had some before" in result.err
    assert live.core()["invoices"][0][-1] == [Decimal("122.00")]


@pytest.mark.parametrize(("change", "message"), [
    ({"table": "nowhere"}, 'companies: the database says: relation "nowhere" does not exist'),
    ({"id": "cod"}, 'companies: there is no column "cod"; did you mean "code"?'),
    ({"table": None, "query": "SELECT *, 1 AS code FROM suppliers"}, "more than one column"),
    ({"watermark": "name"}, 'the watermark "name" should be a time'),
    ({"table": None, "query": "DELETE FROM suppliers RETURNING *"}, "should be one SELECT"),
    ({"table": None, "query": "WITH x AS (DELETE FROM suppliers RETURNING *) SELECT * FROM x"},
     "may only read"),
    ({"table": None, "query": "SELECT * FROM suppliers LIMIT 5"}, "has a LIMIT"),
    ({"table": None, "query": "SELECT * FROM suppliers) AS a, (SELECT 1"}, "is not SQL"),
    ({"table": None, "query": "SELECT code, name, vat, now() + name::interval AS updated_at "
                              "FROM suppliers"}, "the database gave an error"),
])
def test_what_is_refused(live, change, message):
    entity = live.settings["entities"]["companies"]
    entity.update(change)
    live.settings["entities"]["companies"] = {k: v for k, v in entity.items() if v is not None}
    live.save()
    result = live.sync(code=1)
    assert message in result.err
    assert "Test Supply" not in result.err and "only-reads" not in result.err


@pytest.mark.parametrize(("url", "message"), [
    ("mysql://u:hunter2@h/db", "other databases cannot be read yet"),
    ("postgresql://u:hunt@er2@h/db", "special characters in the password"),
    ("postgresql://u:hunter2@127.0.0.1:1/db", "cannot connect"),
])
def test_an_address_that_does_not_work(live, monkeypatch, url, message):
    monkeypatch.setenv("LIVE_URL", url)
    result = live.sync(code=1)
    assert message in result.err
    assert "hunt" not in result.err + result.out + str(live.rows("SELECT * FROM audit.sync_runs"))


def test_the_source_is_never_written_to(live, monkeypatch):
    # As the owner, who could: a function that writes is stopped by the transaction.
    monkeypatch.setenv("LIVE_URL", "postgresql://{user}:{password}@{host}:{port}/{dbname}".format(
        **live.source.params))
    live.change("CREATE FUNCTION touch() RETURNS int LANGUAGE sql AS "
                "$$ DELETE FROM paid; SELECT 1 $$")
    live.settings["entities"]["companies"].pop("table")
    live.settings["entities"]["companies"]["query"] = "SELECT *, touch() FROM suppliers"
    live.save()
    live.sync(code=1)
    with live.source.connect() as conn:
        assert conn.execute("SELECT count(*) FROM paid").fetchone() == (1,)


def test_config_check(live, monkeypatch):
    for name in ("LOCAL_LLM_KEY", "ANTHROPIC_API_KEY", "ALERT_WEBHOOK_URL"):
        monkeypatch.setenv(name, "x")
    (live.root / "llm.yaml").unlink()
    (live.root / "schedules.yaml").unlink()
    out = live.run("config", "check", "--dir", str(live.root)).out
    assert "connectors/live.yaml: companies: can be read; " in out
    assert "may also write" not in out
    live.change(compose.SQL("GRANT UPDATE ON paid TO {}").format(compose.Identifier(live.role)))
    assert "its user may also write" in live.run("config", "check", "--dir", str(live.root)).out


def test_values_of_many_types(live):
    live.change("ALTER TABLE suppliers ADD city text[], ADD email uuid DEFAULT gen_random_uuid(), "
                "ADD country double precision DEFAULT 1.5")
    fields = live.settings["entities"]["companies"]["fields"]
    fields |= {"email": "email", "country": "country"}
    live.save()
    live.sync()
    assert live.rows("SELECT count(DISTINCT email), min(country) FROM staging.live_companies") == [
        (2, "1.5")]
    live.change("UPDATE suppliers SET city = '{a,b}' WHERE code = 'S1'")
    fields["city"] = "city"
    live.save()
    assert "S1: city: holds something that is not one value" in live.sync().err


def test_a_time_in_another_zone_is_the_day_in_the_company(live):
    live.change("ALTER TABLE bills ALTER day TYPE timestamptz USING day AT TIME ZONE 'Europe/Rome';"
                "UPDATE bills SET day = '2026-01-31 23:00Z' WHERE no = 'B1';"
                "UPDATE bills SET day = '2026-01-31 22:30Z' WHERE no = 'B2'")
    live.sync()
    assert live.rows("SELECT source_id, invoice_date::text FROM staging.live_invoices ORDER BY 1") \
        == [("B1", "2026-02-01"), ("B2", "2026-01-31")]
