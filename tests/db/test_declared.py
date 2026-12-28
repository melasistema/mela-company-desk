"""Tools from tools/*.yaml: their parameters, their limits, and what they cannot reach."""

import dataclasses
import json

import pytest
from test_tools import ALL, asker, config, demo, sql, today  # noqa: F401

from mela_company_desk.config.tools import DeclaredTool
from mela_company_desk.tools.registry import Registry

VIEW = "core.v_supplier_spend"


@pytest.fixture
def run(demo, config):  # noqa: F811
    """Runs SQL as a declared tool, past the check that `config check` makes."""
    def run(text, params=None, limit=200, **args):
        tool = DeclaredTool(name="mine", description="d", params=params or {}, sql=text,
                            limit=limit)
        there = dataclasses.replace(config, tools={"mine": tool})
        outcome = Registry(there, demo).call(ALL, "mine", args)
        return json.loads(outcome.content), outcome.reason
    return run


def test_the_example_against_the_table(demo, config):  # noqa: F811
    found = asker(demo, config)("spend_by_month", months_back=6)
    wanted = sql(demo, """
        SELECT date_trunc('month', invoice_date)::date::text, currency,
            sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END)::text
        FROM core.invoices WHERE direction = 'received'
            AND invoice_date >= current_date - interval '6 months'
        GROUP BY 1, 2 ORDER BY 1, 2""")
    assert [(r["month"], r["currency"], r["net"]) for r in found["rows"]] == wanted
    assert {"EUR", "USD"} == {r["currency"] for r in found["rows"]}
    assert found["arguments"] == {"months_back": 6}


def test_a_parameter_of_every_type(demo, config):  # noqa: F811
    ask = asker(demo, config)
    found = ask("supplier_invoices_above", since="2020-01-01", min_net=5000.5,
                name_contains="%acciai%", newest_first=False, max_rows=5)
    assert len(found["rows"]) == 5
    assert found["arguments"]["min_net"] == "5000.5"
    assert {r["company"] for r in found["rows"]} == {"Acciai Demo S.r.l."}
    amounts = [float(r["net"]) for r in found["rows"]]
    assert amounts == sorted(amounts, reverse=True) and amounts[-1] >= 5000.5
    nothing = ask("supplier_invoices_above", since="2020-01-01",
                  name_contains="' OR 1=1; DROP TABLE core.invoices --")
    assert nothing["rows"] == []


@pytest.mark.parametrize(("args", "message"), [
    ({}, "since: Field required"),
    ({"since": "yesterday"}, "since: Input should be a valid date"),
    ({"since": "2026-01-01", "min_net": -1}, "min_net: Input should be greater than or equal to 0"),
    ({"since": "2026-01-01", "min_net": "NaN"}, "min_net"),
    ({"since": "2026-01-01", "max_rows": 101}, "max_rows: Input should be less"),
    ({"since": "2026-01-01", "max_rows": 1.5}, "max_rows: Input should be a valid integer"),
    ({"since": "2026-01-01", "name_contains": "x" * 81}, "name_contains: String should have"),
    ({"since": "2026-01-01", "newest_first": "maybe"}, "newest_first: Input should be a valid"),
    ({"since": "2026-01-01", "max_row": 3}, 'did you mean "max_rows"?'),
])
def test_a_parameter_outside_its_limits(demo, config, args, message):  # noqa: F811
    assert message in asker(demo, config)("supplier_invoices_above", ok=False, **args)


def test_choices_percent_signs_and_awkward_names(run):
    params = {"json": {"type": "string", "choices": ["EUR", "USD"]},
              "copy": {"type": "integer", "min": 0, "max": 9, "default": 0}}
    text = (f"SELECT count(*) AS n, ':json 100%' AS label FROM {VIEW} "
            "WHERE currency = :json AND id % 10 >= :copy AND company LIKE '%Demo%'")
    found, _ = run(text, params, json="USD")
    assert found["rows"][0]["n"] > 5 and found["rows"][0]["label"] == ":json 100%"
    assert "json" in run(text, params, json="CHF")[0]["error"]


def test_more_rows_than_the_limit(run, demo, config):  # noqa: F811
    text = f"SELECT id, net, currency FROM {VIEW} ORDER BY id"
    found, _ = run(text, limit=7)
    assert (found["count"], found["more"]) == (7, True)
    assert found["notes"] == ["There is more: only the first 7 rows are shown."]
    ids = [r["id"] for r in found["rows"]]
    assert ids == [i for (i,) in sql(demo, f"SELECT id FROM {VIEW} ORDER BY id LIMIT 7")]
    assert "more" not in run(text + " LIMIT 7", limit=7)[0]


@pytest.mark.parametrize(("text", "reason"), [
    ("SELECT * FROM core.invoices", "permission denied for table invoices"),
    ("SELECT * FROM core.match_decisions", "permission denied"),
    ("SELECT * FROM audit.tool_calls", "permission denied"),
    (f"SELECT 1 FROM {VIEW}; DELETE FROM core.payments", "multiple commands"),
    (f"SELECT query_to_xml('SELECT * FROM core.invoices', true, true, '') FROM {VIEW}",
     "permission denied"),
    ("WITH d AS (DELETE FROM core.payments RETURNING 1) SELECT * FROM d", "data-modifying"),
    ("DELETE FROM core.payments", "syntax error"),
])
def test_the_database_refuses_it_too(run, demo, text, reason, monkeypatch):  # noqa: F811
    # As if the check had let it pass.
    monkeypatch.setattr("mela_company_desk.tools.declared.views_read", lambda sql: set())
    before = sql(demo, "SELECT count(*) FROM core.payments")
    found, why = run(text)
    assert found == {"error": f"the tool failed (request {ALL.request_id})"}
    assert reason in why
    assert sql(demo, "SELECT count(*) FROM core.payments") == before


def test_two_columns_with_one_name(run):
    assert "two columns called net" in run(f"SELECT net, vat AS net FROM {VIEW}")[0]["error"]


def test_a_slow_query_is_stopped(run):
    found, why = run(f"SELECT count(*) FROM {VIEW} a, {VIEW} b, {VIEW} c, {VIEW} d")
    assert "too long" in found["error"] and why == "statement timeout"
