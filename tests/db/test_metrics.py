"""metrics.yaml as views in a real database."""

import pytest
from psycopg.conninfo import make_conninfo

from mela_company_desk.config import inspect
from mela_company_desk.config.init import available, init
from mela_company_desk.config.metrics import Metrics
from mela_company_desk.db.migrate import Migration, migrate, migrations
from mela_company_desk.db.settings import DatabaseError
from mela_company_desk.metrics.views import definitions
from mela_company_desk.tools.declared import unusable

SPEND = {"description": "d", "from": "invoices", "where": {"direction": "received"},
         "sign": {"credit_note": -1}, "date": "invoice_date", "measures": ["net"],
         "group_by": ["company", "cost_center"]}


def views(**metrics):
    return definitions(Metrics.model_validate({n: SPEND | m for n, m in metrics.items()}))


@pytest.fixture
def db(scratch):
    db = scratch()
    migrate(db)
    with db.connect() as conn:
        conn.execute("INSERT INTO core.companies (name) VALUES ('Test Supply S.r.l.')")
        for n, (direction, kind, net, center) in enumerate([
                ("received", "invoice", 100, "it's"), ("received", "credit_note", 30, None),
                ("received", "invoice", 7, "other"), ("issued", "invoice", 1000, None)]):
            conn.execute(
                "INSERT INTO core.invoices (source, source_id, company_id, direction, doc_type, "
                "number, invoice_date, net, vat, gross, currency, cost_center) SELECT 'erp', "
                "%s, id, %s, %s, 'N', '2026-01-01', %s, 0, %s, 'EUR', %s FROM core.companies",
                (n, direction, kind, net, net, center))
    return db


def net(db, view="v_spend"):
    with db.connect("tool_reader") as conn:
        return [float(n) for (n,) in conn.execute(f"SELECT net FROM core.{view} ORDER BY 1")]


def test_what_counts_and_with_which_sign(db):
    migrate(db, views=views(
        spend={}, plain={"sign": {}},
        one={"where": {"direction": "received", "cost_center": "it's"}},
        some={"where": {"cost_center": ["it's", "other"]}},
        tricky={"where": {"cost_center": "x' OR 'a' = 'a"}}))
    assert net(db) == [-30, 7, 100]
    assert net(db, "v_plain") == [7, 30, 100]
    assert net(db, "v_one") == [100]
    assert net(db, "v_some") == [7, 100]
    assert net(db, "v_tricky") == []


def test_the_columns(db):
    migrate(db, views=views(spend={}, ordered={
        "from": "purchase_orders", "where": {}, "sign": {}, "date": "order_date",
        "measures": ["total_net"], "group_by": []}))
    with db.connect("tool_reader") as conn:
        for view, wanted in {
                "v_spend": ["id", "invoice_date", "currency", "doc_type", "number", "company_id",
                            "company", "cost_center", "net", "unconfirmed"],
                "v_ordered": ["id", "order_date", "currency", "total_net"]}.items():
            cur = conn.execute(f"SELECT * FROM core.{view}")
            assert [c.name for c in cur.description] == wanted


def test_views_follow_the_file(db):
    assert migrate(db, views=views(spend={}, old={})).views == [
        "v_spend", "v_old", "v_open_invoices", "v_companies", "v_orders"]
    assert migrate(db, views=views(spend={}, old={})).views == []
    assert migrate(db, views=views(spend={"measures": ["net", "gross"]})).views == ["v_spend"]
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass('core.v_old')").fetchone() == (None,)


def test_a_view_that_cannot_be_made_changes_nothing(db):
    migrate(db, views=views(spend={}))
    broken = views(spend={"where": {"due_date": "soon"}}, new={})
    with pytest.raises(DatabaseError, match="metrics.yaml: spend: cannot be made into a view"):
        migrate(db, views=broken)
    assert net(db) == [-30, 7, 100]


def test_a_migration_can_change_a_table_under_a_view(db):
    migrate(db, views=views(spend={}))
    change = Migration(f"{len(migrations()) + 1:04}_x.sql",
                       b"ALTER TABLE core.invoices ALTER net TYPE numeric(16,2)")
    assert migrate(db, [*migrations(), change], views(spend={})).applied == [change.name]
    assert net(db) == [-30, 7, 100]


def test_a_view_somebody_built_on_ours_is_named_and_not_dropped(db):
    migrate(db, views=views(spend={}))
    with db.connect() as conn:
        conn.execute("CREATE VIEW public.report AS SELECT net FROM core.v_spend")
    with pytest.raises(DatabaseError, match="core.v_spend cannot be made again"):
        migrate(db, views=views(spend={"sign": {}}))
    assert net(db) == [-30, 7, 100]


def test_only_a_mistake_in_metrics_stops_db_migrate(env):
    (env.root / "connectors/erp.yaml").write_text("name: [")
    tool = env.root / "tools/spend_by_month.yaml"
    tool.write_text(tool.read_text().replace("sum(net)", "sum(netto)"))
    out = env.run("db", "migrate", "--dir", str(env.root))
    assert "view     core.v_supplier_spend" in out.out
    assert ('warning: tools/spend_by_month.yaml: this tool will not work: column "netto" does '
            "not exist") in out.err

    path = env.root / "metrics.yaml"
    path.write_text(path.read_text().replace("invoice_date", "invoice_dt"))
    out = env.run("db", "migrate", "--dir", str(env.root), code=1)
    assert "metrics.yaml: supplier_spend.date" in out.err and "erp.yaml" not in out.err
    assert make_conninfo(**env.db.params) not in out.err


@pytest.mark.parametrize("business", available("business"))
def test_the_tools_of_every_starter_fit_their_metrics(scratch, tmp_path, business):
    init(tmp_path, business, [])
    config, _ = inspect(tmp_path, offline=True)
    db = scratch()
    migrate(db, views=definitions(config.metrics))
    assert config.tools and unusable(db, config.tools.values()) == {}
