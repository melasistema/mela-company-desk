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
from mela_company_desk.agent.loop import Cancelled, ask
from mela_company_desk.api.auth import read_keys
from mela_company_desk.config.roles import Roles
from mela_company_desk.i18n import money
from mela_company_desk.providers.base import Turn
from mela_company_desk.tools import desk as desk_module
from mela_company_desk.tools.registry import Caller, Registry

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
    found = client().get("/desk?lang=it").json()
    assert found.pop("alerts") is True and found.pop("briefing") is False  # for the app only
    assert found.pop("briefing_of") is None
    assert found == command("desk", "--json", "--lang", "it")
    found = client().post("/desk/all_customers", json={
        "sort": {"column": "city", "descending": True}})
    assert found.json() == command("desk", "all_customers", "--json", "--sort", "city", "--desc")
    assert client().post("/desk/all_customers").json()["count"] == found.json()["count"]


def test_a_figure_is_the_total_of_its_list(client, demo):
    ask = {"arguments": {"days": 60}}
    whole = client().post("/desk/supplier_invoices_to_pay", json=ask).json()
    found = client().post("/desk/supplier_invoices_to_pay", json={**ask, "summary": True}).json()
    assert "rows" not in found and found == {
        key: whole[key] for key in ("name", "title", "arguments", "columns", "count", "totals")}
    assert sql(demo, "SELECT arguments FROM audit.tool_calls ORDER BY id DESC LIMIT 1")[0][0] == {
        "days": 60, "$desk": {"button": "supplier_invoices_to_pay", "summary": True}}


def test_the_large_panel(client, demo):
    found = client().get("/desk/lead").json()
    calls = sql(demo, "SELECT tool_name, arguments -> '$desk', request_id FROM audit.tool_calls "
                      "ORDER BY id DESC LIMIT 2")
    assert [call[:2] for call in calls] == [
        ("spend_by_whole_month", {"lead": True}), ("spend_trend", {"lead": True})]
    assert calls[0][2] == calls[1][2]
    now = found["trend"]["all_suppliers"][0]
    assert now["currency"] == "EUR" and len([
        s for s in found["trend"]["suppliers"] if s["currency"] == "EUR"]) == 5
    # Its amount is that of the list that a click opens.
    spent = client().post("/desk/spend_by_supplier", json={
        "arguments": {"months_back": found["window_months"]}, "summary": True}).json()
    assert spent["totals"][0]["sums"]["net"] == now["periods"][0]["net"]
    assert len({m["month"] for m in found["months"]}) == 6
    # The assistant and whoever calls a tool by its name do not have the one of the chart.
    assert "spend_by_whole_month" not in client().get("/tools").text
    error(client().post("/tools/spend_by_whole_month/invoke", json={}), 404, "missing")
    error(client(CLERK).get("/desk/lead"), 404, "missing")


def test_a_role_that_may_compare_and_not_more(demo, config):
    changed = dataclasses.replace(config, roles=Roles(tools={"staff": ["spend_trend"]}))
    clerk = client_of(demo, changed, CLERK)
    assert clerk.get("/desk").json()["home"] == {
        "figures": [], "lead": "supplier_spend", "lead_list": None}
    found = clerk.get("/desk/lead").json()
    assert found["trend"]["all_suppliers"] and found["months"] == []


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


def test_what_there_is_to_check(client, demo):
    found = client().get("/alerts?lang=it")
    checks = {check["event"]: check for check in found.json()["checks"]}
    assert checks["duplicate_invoice"]["findings"] and checks["shared_iban"]["findings"]
    twice = checks["duplicate_invoice"]["findings"][0]
    assert twice["title"] == "Possibile fattura doppia"
    # Beside the line that has everything: whom it is about and how much, for a narrow place.
    company, amount = twice["about"].split(", ", 1)
    assert twice["text"].startswith(f"{company}: ") and amount in twice["text"]
    assert client().get("/desk").json()["alerts"] is True
    assert found.json()["lists"] == ["invoice_checks", "company_checks", "knowledge_review"]
    # Whoever may not use a check does not hear that there is one.
    clerk = client(CLERK)
    assert "invoice_checks" not in clerk.get("/alerts").json()["lists"]
    assert "duplicate_invoice" not in clerk.get("/alerts").text


def test_a_page_that_is_not_there(client):
    found = error(client().post("/desk/all_customers?lang=it", json={"page": 99}), 422, "page")
    assert found["message"].startswith("La pagina 99 non esiste.")


def test_a_role_has_only_what_it_may_use(client):
    clerk = client(CLERK)
    assert clerk.get("/me").json()["roles"] == ["staff"]
    assert [tool["name"] for tool in clerk.get("/tools").json()] == [
        "find_company", "list_companies", "latest_invoices", "search_documents", "get_document",
        "list_documents"]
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


def test_who_a_company_is_and_where_it_is_known(client, demo):
    [(id, name, vat)] = sql(demo, """
        SELECT company_id, company, vat_id FROM core.v_companies
        WHERE company_id = (SELECT company_id FROM core.company_source_ids
                            WHERE entity = 'companies' AND source_id = 'V001')""")
    found = client(CLERK).get(f"/companies/{id}")
    card = found.json()
    assert (card["company"], card["vat_id"], card["is_supplier"]) == (name, vat, True)
    known = sql(demo, "SELECT source, array_agg(DISTINCT source_id ORDER BY source_id) "
                      "FROM core.company_source_ids WHERE company_id = %s "
                      "GROUP BY 1 ORDER BY 1", id)
    assert [(s["name"], s["ids"]) for s in card["systems"]] == known
    assert [tuple(c.values()) for c in card["contacts"]] == sql(
        demo, "SELECT name, job_title, email, phone FROM core.contacts WHERE company_id = %s", id)
    assert len(card["contacts"]) == 1
    assert sql(demo, "SELECT tool_name, arguments, ok FROM audit.tool_calls WHERE request_id = %s",
               found.headers["x-request-id"]) == [
        ("find_company", {"$desk": {"company": id}}, True)]


@pytest.mark.parametrize("id", [0, -1, 999_999, 10 ** 30])
def test_a_company_that_is_not_there(client, id):
    found = error(client().get(f"/companies/{id}?lang=it"), 404, "company")
    assert found["message"].startswith("Questa azienda non c'è più.")


def test_company_pages_are_for_whoever_may_find_a_company(demo, config):
    tools = config.roles.tools | {"staff": ["latest_invoices"]}
    roles = config.roles.model_copy(update={"tools": tools})
    clerk = client_of(demo, dataclasses.replace(config, roles=roles), CLERK)
    assert clerk.get("/desk").json()["companies"] is False
    texts = [error(clerk.get(f"/companies/{id}"), 404, "missing")["message"] for id in (1, 999_999)]
    assert texts[0] == texts[1]


def test_how_fresh_the_data_is(own, config):
    def run(connector, status, at, table="sync_runs"):
        columns = "run_id, connector, entity, full_sync, " if connector else ""
        values = "'r', %(connector)s, 'invoices', false, " if connector else ""
        with own.connect() as conn:
            conn.execute(f"INSERT INTO audit.{table} ({columns} status, finished_at) VALUES "
                         f"({values} %(status)s, %(at)s)",
                         {"connector": connector, "status": status, "at": at})

    def sources():
        found = client_of(own, config, CLERK).get("/sources").json()
        return {s.pop("name"): s for s in found["sources"]}, found["load"]
    enabled = [name for name, c in config.connectors.items() if c.enabled]
    never = {"status": "never", "synced_at": None, "stale": False}
    assert sources() == ({name: never for name in enabled}, {"status": "never", "loaded_at": None})

    erp, sdi = enabled[:2]
    run(erp, "ok", "2026-07-01T08:00:00Z")
    run(erp, "failed", "2026-07-02T08:00:00Z")
    run(erp, "running", None)
    run(sdi, "ok", "now")
    run(None, "ok", "2026-07-01T08:01:00Z", "load_runs")
    run(None, "failed", "now", "load_runs")
    found, load = sources()
    # The time is the company's, two hours ahead of UTC in July.
    assert found[erp] == {
        "status": "failed", "synced_at": "2026-07-01T10:00:00+02:00", "stale": True}
    assert (found[sdi]["status"], found[sdi]["stale"]) == ("ok", False)
    assert load == {"status": "failed", "loaded_at": "2026-07-01T10:01:00+02:00"}


def test_a_database_without_the_new_right_is_outdated(own, config):
    with own.connect() as conn:
        conn.execute("REVOKE SELECT (connector) ON audit.sync_runs FROM audit_writer")
    error(client_of(own, config).get("/sources"), 503, "outdated")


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
               answer["request_id"]) == [(f"key:{MANAGER_ID}",)] * 2  # with the search before it


def test_a_figure_that_does_not_match_is_flagged(client):
    wrong = Turn("We spent 12,345.67 EUR with the supplier.")
    answer = client(MANAGER, use("top_suppliers", months_back=3), wrong, wrong).post(
        "/chat", json={"question": "How much did we spend with the supplier?"}).json()
    assert "12,345.67" in answer["check"]["figures"][0]


# -- a question, step by step -------------------------------------------------

LINES = {"accept": "application/x-ndjson"}


def test_the_steps_the_company_and_the_table_behind_an_answer(client, demo):
    acciai = ids(demo)["V001"]
    found = client(
        MANAGER, use("find_company", query="Acciai Demo"),
        use("latest_invoices", company_id=acciai, limit=2),
        use("spend_by_month", months_back=2), Turn("Here are the invoices from the supplier."),
    ).post("/chat", headers=LINES, json={
        "question": "What are the latest invoices from the supplier?"})
    *steps, last = [json.loads(line) for line in found.text.splitlines()]
    tools = [(step["title"], step.get("company")) for step in steps if step["event"] == "tool"]
    assert tools == [("Search in the documents", None), ("Find a company", None),
                     ("Latest invoices", "Acciai Demo S.r.l."), ("Spend by month", None)]
    assert "Here are" not in json.dumps(steps)
    calls = {call["tool"]: call for call in last["answer"]["calls"]}
    assert calls["find_company"]["table"] is None
    table, result = calls["latest_invoices"]["table"], calls["latest_invoices"]["result"]
    assert len(result[table["rows"]]) == 2
    kinds = {column["name"]: column["type"] for column in table["columns"]}
    # A number of digits only would look like an amount in the JSON.
    assert (kinds["number"], kinds["gross"], kinds["invoice_date"]) == ("text", "number", "date")
    assert calls["spend_by_month"]["table"]["rows"] == "rows"


def test_the_table_behind_a_comparison(client, demo):
    said = Turn("The spend is shown here for all of them.")
    answer = client(MANAGER, use("spend_trend"), said).post(
        "/chat", json={"question": "How did the spend change over the months?"}).json()
    [call] = answer["calls"]
    result, rows = call["result"], call["table"]["rows"]
    # The same figures, each with the days of its period.
    assert [row["net"] for row in rows] == [
        period["net"] for of in [*result["suppliers"], *result["all_suppliers"]]
        for period in of["periods"]]
    assert rows[0]["start_date"] == result["periods"][0]["start_date"]
    assert rows[-1]["company"] == "All suppliers" and rows[-1]["company_id"] is None


def test_a_follow_up_is_answered_from_the_data(client, demo):
    before = [{"question": "How much with Meccanica Demo, more than 7,000 EUR?",
               "answer": "Which one do you mean? One has 12,345.67 EUR."}]
    said = Turn("They have 12,345.67 EUR, which is more than 7,000 EUR.")
    answer = client(MANAGER, use("top_suppliers", months_back=3), said, said).post(
        "/chat", json={"question": "The first one", "previous": before}).json()
    assert answer["check"]["figures"] == ["12,345.67"] and answer["language"] == "en"


def test_a_question_that_was_stopped_is_on_record(demo, config):
    def gone(event):
        raise Cancelled
    with pytest.raises(Cancelled):
        ask("How much did we spend?", config=config, db=demo, registry=Registry(config, demo),
            provider=Model([]), caller=Caller("gone", None), progress=gone)
    assert sql(demo, "SELECT stop, steps FROM audit.questions WHERE caller = 'gone'") == [
        ("cancelled", 0)]


def test_the_assistant_is_only_offered_to_whoever_can_use_it(demo, config, client):
    assert client().get("/desk").json()["assistant"] is True
    for changed in (
            dataclasses.replace(config, llm=None),
            dataclasses.replace(config, roles=config.roles.model_copy(update={
                "tools": {"management": []}}))):
        assert client_of(demo, changed).get("/desk").json()["assistant"] is False
