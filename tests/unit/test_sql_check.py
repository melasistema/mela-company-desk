"""What the SQL of a declared tool may and may not do."""

import pytest

from mela_company_desk.config.tools import replace_params, sql_params
from mela_company_desk.tools.sql_check import problems, views_read

VIEWS = {"v_supplier_spend", "v_customer_revenue", "v_open_invoices"}


def check(sql):
    return list(problems(sql, VIEWS, {"net", "vat"}))


@pytest.mark.parametrize("sql", [
    "SELECT currency, sum(net) FROM core.v_supplier_spend GROUP BY 1",
    "SELECT * FROM core.v_supplier_spend;",
    "SELECT count(*) FROM core.v_supplier_spend WHERE invoice_date >= :since",
    "WITH x AS (SELECT currency, net FROM core.v_supplier_spend) SELECT currency, net FROM x",
    "SELECT currency, net FROM core.v_supplier_spend UNION ALL "
    "SELECT currency, net FROM core.v_customer_revenue",
    "SELECT s.currency, s.net, k FROM core.v_supplier_spend s, generate_series(1, 3) k",
    "SELECT currency, sum(net) FILTER (WHERE vat > 0), percentile_cont(0.5) WITHIN GROUP "
    "(ORDER BY net) FROM core.v_supplier_spend GROUP BY ROLLUP (currency)",
    "SELECT company, 'DROP TABLE x; DELETE' FROM core.v_supplier_spend -- INTO",
])
def test_allowed(sql):
    assert check(sql) == []


@pytest.mark.parametrize(("sql", "message"), [
    ("SELECT 1; SELECT 2", "one SELECT"),
    ("DROP TABLE core.invoices", "one SELECT"),
    ("SET ROLE tool_reader", "one SELECT"),
    ("DELETE FROM core.v_supplier_spend", "one SELECT"),
    ("SELEC net FROM core.v_supplier_spend", "not SQL"),
    ("WITH d AS (DELETE FROM core.invoices RETURNING *) SELECT * FROM d", "may only read"),
    ("SELECT * INTO x FROM core.v_supplier_spend", "may only read"),
    ("SELECT * FROM core.v_supplier_spend FOR UPDATE", "may only read"),
    ("SELECT 1", "one of the views"),
    ("SELECT * FROM core.invoices", "names core.invoices"),
    ("SELECT * FROM v_supplier_spend", "names v_supplier_spend"),
    ("SELECT (SELECT count(*) FROM audit.tool_calls) FROM core.v_supplier_spend",
     "names audit.tool_calls"),
    ("SELECT * FROM core.v_supplier_spent", 'did you mean "v_supplier_spend"?'),
    ("SELECT set_config('role', 'tool_reader', false) FROM core.v_supplier_spend",
     "set_config()"),
    ("SELECT pg_catalog.PG_SLEEP(9) FROM core.v_supplier_spend", "pg_sleep()"),
    ("SELECT query_to_xml('SELECT 1', true, true, '') FROM core.v_supplier_spend",
     "query_to_xml()"),
])
def test_refused(sql, message):
    found = check(sql)
    assert [level for level, _ in found] == ["error"], found
    assert message in found[0][1]


def test_amounts_without_their_currency_are_a_warning():
    [(level, message)] = check("SELECT company, sum(net) FROM core.v_supplier_spend GROUP BY 1")
    assert level == "warning" and "currency" in message


def test_without_metrics_a_view_is_not_said_to_be_missing():
    assert list(problems("SELECT * FROM core.v_other", None, set())) == []


def test_the_views_it_reads():
    assert views_read("WITH a AS (SELECT * FROM core.v_a) SELECT * FROM a, core.v_b") == {
        "v_a", "v_b"}


def test_parameters_are_found_only_in_the_code():
    sql = """SELECT ':no' AS "a:no", x::date, y % 2 /* :no */ FROM t -- :no
             WHERE a = :a AND b LIKE '%:no%' AND c = :a"""
    assert sql_params(sql) == {"a"}
    found = replace_params(sql, lambda name: f"<{name}>", lambda text: text.replace("%", "%%"))
    assert found == sql.replace("%", "%%").replace("= :a", "= <a>")
