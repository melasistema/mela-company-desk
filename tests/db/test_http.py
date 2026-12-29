"""The HTTP API on the demo company: the same answers as the command line, and the same record."""

import csv
import dataclasses
import hashlib
import io
import json
from decimal import Decimal

import pytest
from conftest import EXAMPLE, ids, sql
from psycopg.conninfo import make_conninfo
from starlette.testclient import TestClient
from test_ask import Model, use

from mela_company_desk import api, cli
from mela_company_desk.api.auth import read_keys
from mela_company_desk.config.roles import Roles
from mela_company_desk.i18n import money
from mela_company_desk.providers.base import Turn
from mela_company_desk.tools import desk as desk_module

MANAGER, CLERK = "m" * 32, "c" * 32
MANAGER_ID = hashlib.sha256(MANAGER.encode()).hexdigest()[:12]


def client_of(db, config, key=MANAGER, *turns):
    """As `serve` makes it: with the passwords of the roles it may be, and no other."""
    only = dataclasses.replace(
        db, source="", params={k: v for k, v in db.params.items() if k not in ("user", "password")},
        passwords={role: db.passwords[role] for role in api.ROLES})
    roles = Roles(tools=config.roles.tools, api_keys={MANAGER_ID: ["management"]},
                  default_roles=["staff"])
    app = api.create(config, only, read_keys(f"{MANAGER},{CLERK}", roles),
                     lambda llm: Model(turns))
    return TestClient(app, raise_server_exceptions=False, headers={"x-api-key": key})


@pytest.fixture
def client(demo, config):
    return lambda key=MANAGER, *turns: client_of(demo, config, key, *turns)


@pytest.fixture
def command(demo, monkeypatch, capsys):
    def command(*args):
        monkeypatch.setenv("DATABASE_URL", make_conninfo(**demo.params))
        assert cli.main([*args, "--dir", str(EXAMPLE)]) == 0
        return json.loads(capsys.readouterr().out)
    return command


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    return response.json()["error"]


def test_health_needs_no_key_and_says_nothing(client):
    found = client().get("/health", headers={"x-api-key": ""})
    assert (found.status_code, found.json()) == (200, {"status": "ok"})


def test_a_tool_is_the_one_of_the_command_line(client, command, demo):
    given = {"months_back": 6, "limit": 3}
    found = client().post("/tools/top_suppliers/invoke", json=given)
    assert found.json() == command("call", "top_suppliers", json.dumps(given))
    rows = sql(demo, "SELECT request_id, caller, tool_name, arguments, ok FROM audit.tool_calls "
                     "ORDER BY id DESC LIMIT 2")
    assert rows[1] == (found.headers["x-request-id"], f"key:{MANAGER_ID}", "top_suppliers",
                       given, True)
    # The command line gets its arguments as text, and that is what is on record.
    assert rows[0][1:] == ("cli", "top_suppliers", json.dumps(given), True)


def test_the_buttons_are_those_of_the_command_line(client, command):
    assert client().get("/desk?lang=it").json() == command("desk", "--json", "--lang", "it")
    found = client().post("/desk/all_customers", json={
        "sort": {"column": "city", "descending": True}})
    assert found.json() == command("desk", "all_customers", "--json", "--sort", "city", "--desc")
    assert client().post("/desk/all_customers").json()["count"] == found.json()["count"]


def test_an_amount_never_becomes_a_float(client, demo):
    found = client().post("/desk/unpaid_customer_invoices", json={
        "arguments": {"overdue_only": False}})
    [total] = [t for t in found.json()["totals"] if t["currency"] == "EUR"]
    expected = sql(demo, "SELECT sum(outstanding) FROM core.v_open_invoices "
                         "WHERE direction = 'issued' AND currency = 'EUR'")[0][0]
    assert isinstance(total["sums"]["outstanding"], str)
    assert Decimal(total["sums"]["outstanding"]) == expected


def test_the_export_is_the_whole_list(client):
    found = client().post("/desk/all_customers/export?lang=it", json={
        "sort": {"column": "company"}})
    assert found.headers["content-type"].startswith("text/csv")
    assert found.headers["content-disposition"] == 'attachment; filename="all_customers.csv"'
    rows = list(csv.reader(io.StringIO(found.content.decode("utf-8-sig")), delimiter=";"))
    assert len(rows) - 1 == client().post("/desk/all_customers").json()["count"]
    assert "Azienda" in rows[0]


def test_an_export_that_is_too_long_is_refused_in_the_callers_language(client, monkeypatch):
    monkeypatch.setattr(desk_module, "MOST", 3)
    found = error(client().post("/desk/all_customers/export?lang=it"), 422, "too_long")
    assert "al massimo 3" in found["message"]


def test_a_page_that_is_not_there(client):
    found = error(client().post("/desk/all_customers?lang=it", json={"page": 99}), 422, "page")
    assert found["message"].startswith("La pagina 99 non esiste.")


def test_a_role_has_only_what_it_may_use(client):
    clerk = client(CLERK)
    assert clerk.get("/me").json()["roles"] == ["staff"]
    assert [tool["name"] for tool in clerk.get("/tools").json()] == [
        "find_company", "list_companies", "latest_invoices"]
    buttons = [b["name"] for s in clerk.get("/desk").json()["sections"] for b in s["buttons"]]
    assert "all_customers" in buttons and "unpaid_customer_invoices" not in buttons


@pytest.mark.parametrize(("path", "real", "invented"), [
    ("/desk/{}", "unpaid_customer_invoices", "zzzz"),
    ("/desk/{}/export", "unpaid_customer_invoices", "zzzz"),
    ("/tools/{}/invoke", "top_suppliers", "zzzz"),
])
def test_not_allowed_looks_like_not_there(client, path, real, invented):
    texts = []
    for name in (real, invented):
        found = error(client(CLERK).post(path.format(name)), 404, "missing")
        texts.append((found["message"], found["detail"].replace(name, "")))
    assert texts[0] == texts[1]


@pytest.mark.parametrize(("path", "body", "detail"), [
    ("/desk/supplier_invoices_to_pay", {"arguments": {"days": 9999}}, "days"),
    ("/desk/all_customers", {"sort": {"column": "nope"}}, 'no column "nope"'),
    ("/tools/top_suppliers/invoke", {"months": 3}, "months: there is no such argument"),
])
def test_what_the_caller_can_mend_is_said(client, path, body, detail):
    assert detail in error(client().post(path, json=body), 422, "invalid")["detail"]


def test_views_that_are_out_of_date(own, config, caplog):
    with own.connect() as conn:
        conn.execute("COMMENT ON VIEW core.v_companies IS 'old'")
    found = error(client_of(own, config).post("/desk/all_customers"), 503, "outdated")
    assert "core." not in json.dumps(found) and "core.v_companies" in caplog.text


def test_no_record_no_result(own, config):
    with own.connect() as conn:
        conn.execute("DROP TABLE audit.tool_calls")
    error(client_of(own, config).post("/desk/all_customers"), 503, "database")


def test_a_question(client, demo):
    acciai = ids(demo)["V001"]

    def spent(got):
        return Turn(f"We spent {money(Decimal(got[-1]['totals'][0]['net']), 'en')} EUR with them.")
    found = client(MANAGER, use("supplier_spend", company_id=acciai, months_back=3), spent).post(
        "/chat", json={"question": "How much did we spend with the supplier?"})
    answer = found.json()
    assert (answer["stop"], answer["check"]["figures"]) == ("answered", [])
    assert answer["calls"][0]["result"]["totals"]
    assert answer["request_id"] == found.headers["x-request-id"]
    assert sql(demo, "SELECT caller, flagged FROM audit.questions WHERE request_id = %s",
               answer["request_id"]) == [(f"key:{MANAGER_ID}", 0)]
    assert sql(demo, "SELECT caller FROM audit.tool_calls WHERE request_id = %s",
               answer["request_id"]) == [(f"key:{MANAGER_ID}",)]


def test_a_figure_that_does_not_match_is_flagged(client):
    wrong = Turn("We spent 12,345.67 EUR with the supplier.")
    answer = client(MANAGER, use("top_suppliers", months_back=3), wrong, wrong).post(
        "/chat", json={"question": "How much did we spend with the supplier?"}).json()
    assert "12,345.67" in answer["check"]["figures"][0]
