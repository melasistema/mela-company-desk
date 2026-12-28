"""The demo company in the database: loaded, found by plain SQL, and taken out again."""

from datetime import date

import pytest

from mela_company_desk.cli import main
from mela_company_desk.db.canonical import ENTITIES
from mela_company_desk.db.migrate import migrate
from mela_company_desk.db.settings import DatabaseError
from mela_company_desk.demo import load

TABLES = [*ENTITIES, "company_source_ids"]
DAYS = [date(2024, 2, 29), date(2026, 1, 1), date(2026, 5, 31), date(2026, 12, 28)]


@pytest.fixture(scope="module")
def own(scratch):
    """A database of its own: the seed refuses one where other tests left rows."""
    made = scratch()
    migrate(made)
    return made


@pytest.fixture
def empty(own):
    with own.connect() as conn:
        conn.execute("TRUNCATE core.companies, audit.sync_runs, audit.tool_calls CASCADE")
    return own


@pytest.fixture(scope="module", params=DAYS, ids=str)
def seeded(request, own):
    with own.connect() as conn:
        conn.execute("TRUNCATE core.companies CASCADE")
    load.seed(own, request.param)

    def rows(query):
        with own.connect("tool_reader") as conn:
            return conn.execute(query, {"day": request.param}).fetchall()
    return rows


def counts(db):
    with db.connect() as conn:
        return {t: conn.execute(f"SELECT count(*) FROM core.{t}").fetchone()[0] for t in TABLES}


# -- the planted situations ---------------------------------------------------


@pytest.mark.parametrize(("months", "name"), [
    (3, "Meccanica Falconi S.r.l."),
    (6, "Acciaierie Valdoro S.r.l."),
    (12, "Macchine Utensili Corvara S.p.A."),
])
def test_the_top_supplier(seeded, months, name):
    top = seeded(f"""
        SELECT c.name, sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END) AS spend
        FROM core.invoices i JOIN core.companies c ON c.id = i.company_id
        WHERE direction = 'received' AND currency = 'EUR'
          AND invoice_date >= %(day)s::date - make_interval(months => {months})
        GROUP BY c.name ORDER BY spend DESC LIMIT 2""")
    assert top[0][0] == name
    assert top[0][1] > top[1][1] * 105 / 100  # not by chance


def test_similar_names(seeded):
    assert seeded("SELECT name FROM core.companies WHERE name ILIKE '%%falcon%%' ORDER BY 1") == [
        ("Meccanica Falcone S.n.c.",), ("Meccanica Falconi S.r.l.",)]


def test_credit_notes(seeded):
    assert seeded("""
        SELECT direction, c.name FROM core.invoices i JOIN core.companies c ON c.id = company_id
        WHERE doc_type = 'credit_note' AND invoice_date > %(day)s::date - 40 AND net > 0
        ORDER BY 1""") == [
        ("issued", "Nastri Quarzano S.r.l."), ("received", "Acciaierie Valdoro S.r.l.")]


OPEN = """
    SELECT c.name, i.direction, i.due_date, i.gross, i.gross - coalesce(p.paid, 0) AS open
    FROM core.invoices i JOIN core.companies c ON c.id = i.company_id
    LEFT JOIN (SELECT invoice_id, sum(amount) AS paid FROM core.payments GROUP BY 1) p
           ON p.invoice_id = i.id
    WHERE i.due_date < %(day)s AND i.gross > coalesce(p.paid, 0)"""


def test_who_owes_money(seeded):
    overdue = seeded(OPEN)
    assert {row[1] for row in overdue} == {"issued"}  # we pay on time ourselves
    assert {row[0] for row in overdue} == {
        "Riduttori Valmarina S.r.l.", "Carpenteria Altolago S.r.l.", "Valvole Pregnana S.r.l."}
    ages = seeded(f"SELECT (%(day)s::date - due_date - 1) / 30 FROM ({OPEN}) o "
                  "WHERE name LIKE 'Carpenteria%%' ORDER BY 1")
    assert ages == [(0,), (1,), (2,)]
    (part,) = [row for row in overdue if row[0].startswith("Valvole")]
    assert 0 < part[4] < part[3]


def test_an_invoice_sent_twice(seeded):
    assert seeded("""
        SELECT c.name FROM core.invoices a JOIN core.invoices b
            ON b.company_id = a.company_id AND b.gross = a.gross AND b.direction = a.direction
           AND b.number <> a.number AND b.id > a.id
           AND abs(b.invoice_date - a.invoice_date) <= 7
        JOIN core.companies c ON c.id = a.company_id
        WHERE a.direction = 'received'""") == [("Utensileria Montebruno S.p.A.",)]


def test_a_shared_iban(seeded):
    assert seeded("""
        SELECT array_agg(name ORDER BY name) FROM core.companies WHERE iban IS NOT NULL
        GROUP BY iban HAVING count(*) > 1""") == [
        (["Imballaggi Serravento S.r.l.", "Lubrificanti Nordalpe S.r.l."],)]


def test_invoices_and_their_orders(seeded):
    assert seeded("""
        SELECT c.name FROM core.invoices i JOIN core.companies c ON c.id = i.company_id
        WHERE direction = 'received' AND purchase_order_id IS NULL""") == [
        ("Lubrificanti Nordalpe S.r.l.",)]
    assert seeded("""
        SELECT c.name, sum(i.net) - o.total_net FROM core.invoices i
        JOIN core.purchase_orders o ON o.id = i.purchase_order_id
        JOIN core.companies c ON c.id = i.company_id
        WHERE doc_type = 'invoice' GROUP BY c.name, o.id
        HAVING sum(i.net) > o.total_net AND count(*) = 1""") == [
        ("Trasporti Rivachiara S.r.l.", 185)]


def test_both_supplier_and_customer(seeded):
    assert seeded("""
        SELECT c.name FROM core.invoices i JOIN core.companies c ON c.id = i.company_id
        GROUP BY c.name HAVING count(DISTINCT direction) = 2""") == [
        ("Trattamenti Solvara S.r.l.",)]


def test_a_foreign_currency(seeded):
    assert seeded("""
        SELECT DISTINCT c.name, currency FROM core.invoices i
        JOIN core.companies c ON c.id = i.company_id WHERE currency <> 'EUR'""") == [
        ("Toolmark Precision Inc.", "USD")]


# -- loading and removing -----------------------------------------------------


def test_only_core_is_filled(empty):
    reported = load.seed(empty, DAYS[-1])
    found = counts(empty)
    assert all(found.values())
    assert found == {**reported, "company_source_ids":
                     reported["companies"] + reported["accounts"]}
    with empty.connect() as conn:
        assert conn.execute("SELECT (SELECT count(*) FROM audit.sync_runs), "
                            "(SELECT count(*) FROM audit.tool_calls)").fetchone() == (0, 0)
        assert conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'staging'"
                            ).fetchone() == (0,)


def test_a_second_seed_needs_replace(empty):
    load.seed(empty, date(2026, 1, 1))
    before = counts(empty)
    with pytest.raises(DatabaseError, match="--replace"):
        load.seed(empty, date(2026, 1, 1))
    assert counts(empty) == before
    load.seed(empty, date(2026, 1, 1), replace=True)
    assert counts(empty) == before


def test_remove(empty):
    load.seed(empty, DAYS[-1])
    assert load.remove(empty)
    assert not any(counts(empty).values())
    assert not load.remove(empty)


@pytest.mark.parametrize("demo_first", [False, True])
@pytest.mark.parametrize(("link", "named"), [(True, "erp"), (False, "companies without")])
def test_other_data_is_never_touched(empty, demo_first, link, named):
    if demo_first:
        load.seed(empty, DAYS[-1])
    with empty.connect("core_writer") as conn:
        (company,) = conn.execute(
            "INSERT INTO core.companies (name) VALUES ('Real') RETURNING id").fetchone()
        if link:
            conn.execute("INSERT INTO core.company_source_ids VALUES ('erp', 'companies', '1', %s)",
                         (company,))
    before = counts(empty)
    for action in (lambda: load.seed(empty, DAYS[-1]), lambda: load.remove(empty),
                   lambda: load.seed(empty, DAYS[-1], replace=True)):
        with pytest.raises(DatabaseError, match=named):
            action()
    assert counts(empty) == before


def test_a_failure_leaves_the_old_data(empty, monkeypatch):
    load.seed(empty, DAYS[-1])
    before = counts(empty)

    def broken(as_of):
        data = build(as_of)
        data["payments"][-1]["currency"] = "euro"
        return data

    build = load.build
    monkeypatch.setattr(load, "build", broken)
    with pytest.raises(DatabaseError, match="nothing was changed"):
        load.seed(empty, DAYS[-1], replace=True)
    assert counts(empty) == before


def test_a_database_without_tables(scratch):
    bare = scratch()
    with pytest.raises(DatabaseError, match="db migrate"):
        load.seed(bare, DAYS[-1])


def test_the_command(empty, monkeypatch, capsys):
    monkeypatch.setattr("mela_company_desk.cli.database", lambda: empty)
    assert main(["db", "seed", "--as-of", "2026-06-15"]) == 0
    assert "up to 2026-06-15" in capsys.readouterr().out
    assert main(["db", "seed"]) == 1
    assert "--replace" in capsys.readouterr().err
    assert main(["db", "seed", "--remove"]) == 0
    assert main(["db", "seed", "--remove"]) == 0
    assert "no demo data" in capsys.readouterr().out
