"""The tools on the demo company: every figure against SQL over the tables themselves."""

import dataclasses
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import ALL, asker, ids, sql

from mela_company_desk.config import inspect
from mela_company_desk.config.roles import Roles
from mela_company_desk.db.migrate import migrate
from mela_company_desk.db.settings import DatabaseError
from mela_company_desk.demo.dataset import build
from mela_company_desk.demo.load import seed
from mela_company_desk.metrics.views import definitions
from mela_company_desk.tools import BUILT_IN
from mela_company_desk.tools import registry as registry_module
from mela_company_desk.tools.documents import TOOLS
from mela_company_desk.tools.registry import Caller, Registry

#: What a model and `call` are offered. The chart of the app has a tool of its own.
NAMES = {tool.name for tool in BUILT_IN if not tool.for_people}


@pytest.fixture
def ask(demo, config):
    return asker(demo, config)


def audit(db):
    return sql(db, "SELECT caller, tool_name, arguments, ok, error FROM audit.tool_calls "
                   "ORDER BY id DESC LIMIT 1")[0]


RAW = """
    SELECT currency, {0} FROM (
        SELECT currency, company_id,
            CASE doc_type WHEN 'credit_note' THEN -net ELSE net END AS net,
            CASE doc_type WHEN 'credit_note' THEN -vat ELSE vat END AS vat,
            CASE doc_type WHEN 'credit_note' THEN -gross ELSE gross END AS gross
        FROM core.invoices WHERE direction = %s AND invoice_date <= current_date
            AND invoice_date >= current_date - make_interval(months => %s)) i
    WHERE company_id = %s OR %s GROUP BY currency ORDER BY currency"""


# -- spend and revenue --------------------------------------------------------


@pytest.mark.parametrize("months", [3, 6, 12])
@pytest.mark.parametrize(("tool", "direction"), [
    ("supplier_spend", "received"), ("customer_revenue", "issued")])
def test_every_company_against_the_table(demo, ask, tool, direction, months):
    query = RAW.format("sum(net)::text, sum(vat)::text, sum(gross)::text")
    seen = 0
    for id in ids(demo).values():
        wanted = sql(demo, query, direction, months, id, False)
        found = ask(tool, company_id=id, months_back=months)["totals"]
        assert [(t["currency"], t["net"], t["vat"], t["gross"]) for t in found] == wanted
        seen += len(wanted)
    assert seen >= 9


@pytest.mark.parametrize("months", [3, 6, 12])
@pytest.mark.parametrize(("tool", "direction"), [
    ("top_suppliers", "received"), ("top_customers", "issued")])
def test_the_ranking_against_the_table(demo, ask, tool, direction, months):
    found = ask(tool, months_back=months, limit=50)
    wanted = sql(demo, RAW.format("sum(net)::text"), direction, months, 0, True)
    assert [(t["currency"], t["net"]) for t in found["totals"]] == wanted
    for currency, total in wanted:
        rows = [c for c in found["companies"] if c["currency"] == currency]
        assert sum(Decimal(c["net"]) for c in rows) == Decimal(total)
        assert [c["rank"] for c in rows] == list(range(1, len(rows) + 1))
        assert rows == sorted(rows, key=lambda c: -Decimal(c["net"]))
        assert abs(sum(Decimal(c["share_pct"]) for c in rows) - 100) < Decimal("0.2")


def test_the_known_top_suppliers(ask):
    for months, name in {3: "Meccanica Demo Alfa S.r.l.", 6: "Acciai Demo S.r.l.",
                         12: "Macchine Utensili Demo S.p.A."}.items():
        found = ask("top_suppliers", months_back=months, limit=1)["companies"]
        assert [(c["company"], c["currency"]) for c in found] == [
            (name, "EUR"), ("Demo Tools Inc.", "USD")]


def test_a_period_by_its_dates(demo, ask, today):
    id = ids(demo)["V001"]
    day = sql(demo, "SELECT invoice_date FROM core.invoices WHERE source_id = 'V001-003'")[0][0]
    found = ask("supplier_spend", company_id=id, start_date=str(day), end_date=str(day))
    assert found["period"] == {"start_date": str(day), "end_date": str(day)}
    assert found["totals"][0]["invoices"] == 1
    found = ask("supplier_spend", company_id=id, start_date="1990-01-01", end_date="1990-12-31")
    assert found["totals"] == [] and found["notes"] == ["There are no invoices in this period."]
    assert ask("supplier_spend", company_id=id, start_date=str(day))["period"]["end_date"] == (
        str(today))


def test_the_trend_agrees_with_spend(demo, ask):
    found = ask("spend_trend", window_months=3, windows=4, limit=50)
    assert [p["label"] for p in found["periods"]] == [
        "current", "previous", "2 before", "3 before"]
    days = [(date.fromisoformat(p["start_date"]), date.fromisoformat(p["end_date"]))
            for p in found["periods"]]
    for (start, _), (_, end) in zip(days, days[1:], strict=False):
        assert end == start - timedelta(days=1)
    for row in found["suppliers"] + found["all_suppliers"]:
        amounts = []
        for period, (start, end) in zip(row["periods"], days, strict=True):
            args = {"start_date": str(start), "end_date": str(end)}
            totals = (ask("supplier_spend", company_id=row["company_id"], **args)
                      if "company_id" in row else ask("top_suppliers", **args))["totals"]
            wanted = [t["net"] for t in totals if t["currency"] == row["currency"]] or ["0"]
            assert Decimal(period["net"]) == Decimal(wanted[0])
            amounts.append(Decimal(period["net"]))
        for period, now, before in zip(row["periods"], amounts, amounts[1:], strict=False):
            assert Decimal(period["change"]) == now - before
            if before:
                assert abs(Decimal(period["change_pct"]) - 100 * (now - before) / abs(before)
                           ) <= Decimal("0.005")
            else:
                assert "change_pct" not in period
        assert "change" not in row["periods"][-1]


def test_the_trend_can_start_with_what_moved_most(ask):
    for by, sign in (("increase", -1), ("decrease", 1)):
        rows = [s for s in ask("spend_trend", rank_by=by, limit=50)["suppliers"]
                if s["currency"] == "EUR"]
        moved = [sign * Decimal(s["periods"][0]["change"]) for s in rows]
        assert moved == sorted(moved) and len(moved) > 5


def test_the_trend_of_one_supplier(demo, ask):
    found = ask("spend_trend", company_id=ids(demo)["V001"])
    assert found["company"]["company"] == "Acciai Demo S.r.l."
    assert len(found["suppliers"]) == 1 and "all_suppliers" not in found


# -- companies ----------------------------------------------------------------


@pytest.mark.parametrize(("name", "direction", "code"), [
    ("spend_by_whole_month", "received", None), ("spend_by_whole_month", "received", "V001"),
    ("revenue_by_whole_month", "issued", None), ("revenue_by_whole_month", "issued", "C003")])
def test_the_months_of_the_chart(demo, config, name, direction, code):
    """With the months in which nothing was bought, in each currency there is."""
    tool = Registry(config, demo).button(name, None)
    company = ids(demo)[code] if code else None
    args = tool.args(months_back=9, company_id=company)
    with Registry(config, demo).reading(tool, ALL, args, person=True) as run:
        rows = tool.run(run, args)["months"]
    wanted = dict(((month, currency), net) for month, currency, net in sql(demo, """
        SELECT date_trunc('month', invoice_date)::date, currency,
            sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END)
        FROM core.invoices WHERE direction = %s AND invoice_date <= current_date
            AND invoice_date >= date_trunc('month', current_date) - interval '8 months'
            AND (%s::bigint IS NULL OR company_id = %s) GROUP BY 1, 2""",
        direction, company, company))
    currencies = {currency for _, currency in wanted}
    assert len(rows) == 9 * len(currencies) and rows[0]["currency"] == "EUR"
    assert {(r["month"], r["currency"]): r["net"] for r in rows if r["net"]} == wanted
    first = [r["month"] for r in rows[:9]]
    assert first == sorted(first) and all(day.day == 1 for day in first)
    assert rows[8]["end_date"] == sql(demo, "SELECT current_date")[0][0]


@pytest.mark.parametrize(("query", "names"), [
    ("acciai", ["Acciai Demo S.r.l."]),
    ("Acciai Demo srl", ["Acciai Demo S.r.l."]),
    ("V001", ["Acciai Demo S.r.l."]),
    ("mecanica demo alfa", ["Meccanica Demo Alfa S.r.l.", "Meccanica Demo Alba S.n.c."]),
    ("nobody at all", []),
    ("100%", []),
])
def test_find_company(ask, query, names):
    found = [c["company"] for c in ask("find_company", query=query)["companies"]]
    assert found[:len(names)] == names and bool(found) == bool(names)


def test_find_company_by_its_vat_number(demo, ask):
    vat, id = sql(demo, "SELECT vat_id, id FROM core.companies WHERE name LIKE 'Acciai%%'")[0]
    for query in (vat, vat[2:], f"{vat[:2]} {vat[2:]}"):
        [found] = ask("find_company", query=query)["companies"]
        assert (found["company_id"], found["match"]) == (id, "1.00")


def test_who_is_a_supplier_and_who_a_customer(demo, ask):
    assert ask("list_companies", kind="supplier")["total"] == 12
    assert ask("list_companies", kind="customer")["total"] == 10
    [both] = ask("find_company", query="Trattamenti Demo", kind="customer")["companies"][:1]
    assert both["is_supplier"] and both["is_customer"]


def test_pages(ask):
    names, offset = [], 0
    while offset is not None:
        page = ask("list_companies", limit=8, offset=offset)
        names += [c["company"] for c in page["companies"]]
        offset = page.get("next_offset")
    assert len(names) == len(set(names)) == page["total"] == 21
    assert names == sorted(names, key=str.lower)


# -- invoices -----------------------------------------------------------------


def test_the_latest_invoice(demo, ask):
    found = ask("latest_invoices", company_id=ids(demo)["V001"], limit=3)["invoices"]
    wanted = sql(demo, "SELECT number, invoice_date::text, gross::text FROM core.invoices "
                       "WHERE company_id = %s ORDER BY invoice_date DESC LIMIT 3",
                 ids(demo)["V001"])
    assert [(i["number"], i["invoice_date"], i["gross"]) for i in found] == wanted
    assert found[0]["purchase_order"].startswith("OA-") and found[0]["paid"] == "0"


def test_overdue_against_the_data(demo, ask, today):
    data = build(today)
    paid = {}
    for p in data["payments"]:
        paid[p["invoice"]] = paid.get(p["invoice"], 0) + p["amount"]
    late = {}
    for i in data["invoices"]:
        left = i["gross"] - paid.get(i["source_id"], 0)
        if i["direction"] == "issued" and i["due_date"] and i["due_date"] < today and left:
            late.setdefault(i["company"], []).append((today - i["due_date"], left))
    found = ask("overdue_receivables")
    names = {c["source_id"]: c["name"] for c in data["companies"]}
    assert {c["company"]: Decimal(c["outstanding"]) for c in found["customers"]} == {
        names[code]: sum(left for _, left in rows) for code, rows in late.items()}
    [total] = found["totals"]
    assert Decimal(total["outstanding"]) == sum(left for r in late.values() for _, left in r)
    ages = ("days_1_30", "days_31_60", "days_61_90", "days_over_90")
    for row in (total, *found["customers"]):
        assert sum(Decimal(row[a]) for a in ages) == Decimal(row["outstanding"])
    assert Decimal(total["days_over_90"]) == sum(
        left for r in late.values() for days, left in r if days.days > 90)


def test_overdue_at_its_edges(own, config, today):
    ask = asker(own, config)
    [(id,)] = sql(own, "INSERT INTO core.companies (name) VALUES ('Test Buyer S.r.l.') "
                       "RETURNING id")
    for n, (kind, due) in enumerate([("invoice", today), ("invoice", today - timedelta(days=1)),
                                     ("invoice", None), ("credit_note", None)]):
        sql(own, "INSERT INTO core.invoices (source, source_id, company_id, direction, doc_type, "
                 "number, invoice_date, due_date, net, vat, gross, currency) VALUES ('t', %s, %s, "
                 "'issued', %s, %s, %s, %s, 100, 22, 122, 'EUR') RETURNING id",
            f"T{n}", id, kind, f"T{n}", today - timedelta(days=30), due)
    sql(own, "INSERT INTO core.payments (source, source_id, invoice_id, paid_on, amount, currency) "
             "SELECT 't', c, i.id, %s, 22, c FROM core.invoices i, unnest(ARRAY['EUR', 'USD']) c "
             "WHERE i.source_id = 'T1' RETURNING id", today)
    found = ask("overdue_receivables", company_id=id)
    [customer] = found["customers"]
    assert (customer["outstanding"], customer["invoices"], customer["most_days_overdue"]) == (
        "100.00", 1, 1)
    assert customer["open_credit_notes"] == "122.00"
    assert [i["number"] for i in customer["oldest_invoices"]] == ["T1"]
    assert found["without_due_date"] == [
        {"currency": "EUR", "invoices": 1, "outstanding": "122.00"}]
    assert len(found["notes"]) == 3
    assert ask("overdue_receivables", company_id=id, min_days_overdue=2)["customers"] == []


def test_without_payments_nothing_is_called_unpaid(own, config):
    ask = asker(own, config)
    sql(own, "DELETE FROM core.payments RETURNING id")
    assert "no payments from customers" in ask("overdue_receivables", ok=False)
    found = ask("latest_invoices", company_id=ids(own)["V001"])
    assert "paid" not in found["invoices"][0] and "outstanding" not in found["invoices"][0]
    assert found["notes"] == [
        "No payments are on record, so whether an invoice is paid is not known."]


def test_today_is_the_company_s(demo, config):
    days = {}
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):  # 25 hours apart
        there = dataclasses.replace(
            config, company=config.company.model_copy(update={"timezone": zone}))
        days[zone] = asker(demo, there)("overdue_receivables")["as_of"]
        assert [(date.fromisoformat(days[zone]),)] == sql(
            demo, "SELECT (now() AT TIME ZONE %s)::date", zone)
    assert len(set(days.values())) == 2


# -- what may be counted twice ------------------------------------------------


def test_the_doubt_reaches_the_answer(env):
    config = inspect(env.root, offline=True)[0]
    migrate(env.db, views=definitions(config.metrics))
    said = env.sync().out
    assert "4 invoices received, net 4370.00 EUR" in said
    ask = asker(env.db, config)
    period = {"start_date": "2020-01-01", "end_date": "2027-12-31"}
    found = ask("top_suppliers", **period)
    [euros] = [t for t in found["totals"] if t["currency"] == "EUR"]
    assert (euros["unconfirmed_invoices"], euros["unconfirmed_net"]) == (4, "4370.00")
    assert "counted twice" in found["notes"][0]
    assert "unconfirmed_net" not in next(t for t in found["totals"] if t["currency"] == "USD")
    counted = Decimal(euros["net"])

    both = ask("find_company", query="Pulizie Demo")
    assert len(both["companies"]) == 2 and "may be one company" in both["notes"][0]
    assert {c["may_be_same_as"][0]["company_id"] for c in both["companies"]} == {
        c["company_id"] for c in both["companies"]}
    one = ask("supplier_spend", company_id=both["companies"][0]["company_id"], **period)
    assert "may_be_same_as" in one["company"]

    italian = asker(env.db, config, Caller("test", None, "it"))
    assert "contata due volte" in italian("top_suppliers", **period)["notes"][0]

    env.identity("accept", 1, 2)
    found = ask("top_suppliers", **period)
    [euros] = [t for t in found["totals"] if t["currency"] == "EUR"]
    assert Decimal(euros["net"]) == counted - 4370
    assert "unconfirmed_net" not in euros and "notes" not in found


# -- the registry -------------------------------------------------------------


@pytest.mark.parametrize(("args", "message"), [
    ({"months_back": 3}, "company_id: Field required"),
    ({"company_id": 1}, "give either months_back or start_date"),
    ({"company_id": 1, "months_back": 3, "start_date": "2026-01-01"}, "give either"),
    ({"company_id": 1, "months_back": 3, "end_date": "2026-01-01"}, "goes with start_date"),
    ({"company_id": 1, "start_date": "2026-02-01", "end_date": "2026-01-01"}, "is after end_date"),
    ({"company_id": 1, "months_back": 0}, "months_back: Input should be greater"),
    ({"company_id": 1, "start_date": "last week"}, "start_date: Input should be a valid date"),
    ({"company_id": 1, "month_back": 3}, 'did you mean "months_back"?'),
    ({"company_id": 999999, "months_back": 3}, "no company with the id 999999"),
    ({"company_id": 10**30, "months_back": 3}, "company_id: Input should be less"),
])
def test_wrong_arguments_say_what_to_change(demo, ask, args, message):
    assert message in ask("supplier_spend", ok=False, **args)
    assert audit(demo)[1:4] == ("supplier_spend", args, False)


@pytest.mark.parametrize(("args", "message"), [
    ("{not json", "not valid JSON"), ("[1]", "should be a JSON object"), ('"x"', "JSON object")])
def test_arguments_as_text(demo, config, args, message):
    registry = Registry(config, demo)
    assert message in registry.call(ALL, "list_companies", args).content
    assert registry.call(ALL, "list_companies", '{"limit": "2", "name": null}').ok
    assert registry.call(ALL, "list_companies", "").ok


def test_every_call_is_on_record(demo, config):
    registry = Registry(config, demo)
    caller = Caller("3f9a1c2b7d4e", None, provider="local", model="m", request_id="q-1")
    assert registry.call(caller, "find_company", {"query": "acciai"}).request_id == "q-1"
    assert sql(demo, "SELECT caller, provider, model, tool_name, arguments, ok, error "
                     "FROM audit.tool_calls WHERE request_id = 'q-1'") == [
        ("3f9a1c2b7d4e", "local", "m", "find_company", {"query": "acciai"}, True, None)]
    # What no database could store as it is.
    odd = {"query": "a\0b\ud800", "n": float("nan"), "long": "x" * 9000}
    assert not registry.call(caller, "find\0_company", odd).ok
    assert audit(demo)[1] == "find_company" and len(str(audit(demo)[2])) < 5000
    assert not registry.call(caller, "find_company", {"query": "a\0b"}).ok


def test_without_the_audit_there_is_no_result(demo, own, config):
    unset = dataclasses.replace(demo, passwords={
        r: p for r, p in demo.passwords.items() if r != "audit_writer"})
    with pytest.raises(DatabaseError, match="AUDIT_WRITER_PASSWORD is not set"):
        Registry(config, unset).call(ALL, "list_companies", {})
    with own.connect() as conn:
        conn.execute("ALTER TABLE audit.tool_calls RENAME TO gone")
    with pytest.raises(DatabaseError, match="its result is withheld"):
        Registry(config, own).call(ALL, "list_companies", {})


def test_a_failure_inside_is_not_told(demo, config, monkeypatch):
    def broken(run, args):
        run.rows("SELECT secret_column FROM core.companies")
    registry = Registry(config, demo)
    tool = dataclasses.replace(registry._tools["list_companies"], run=broken)
    monkeypatch.setitem(registry._tools, "list_companies", tool)
    outcome = registry.call(ALL, "list_companies", {})
    assert json.loads(outcome.content) == {
        "error": f"the tool failed (request {ALL.request_id})"}
    assert 'column "secret_column" does not exist' in audit(demo)[4]
    assert "SELECT" not in audit(demo)[4]


def test_a_tool_cannot_write(demo, config, monkeypatch):
    registry = Registry(config, demo)
    tool = dataclasses.replace(registry._tools["list_companies"],
                               run=lambda run, args: run.rows("DELETE FROM core.payments"))
    monkeypatch.setitem(registry._tools, "list_companies", tool)
    assert not registry.call(ALL, "list_companies", {}).ok
    assert "read-only transaction" in audit(demo)[4]


def test_a_changed_metric_is_noticed(own, config):
    spend = config.metrics.root["supplier_spend"].model_copy(update={"sign": {}})
    changed = dataclasses.replace(config, metrics=type(config.metrics)(
        {**config.metrics.root, "supplier_spend": spend}))
    ask = asker(own, changed)
    assert "no longer fits metrics.yaml" in ask("top_suppliers", ok=False, months_back=3)
    assert "db migrate" in ask("spend_by_month", ok=False)
    assert ask("top_customers", months_back=3)["companies"]
    migrate(own, views=definitions(changed.metrics))
    assert ask("top_suppliers", months_back=3)["companies"]


def test_an_empty_database_names_the_command(scratch, config):
    db = scratch()
    migrate(db)
    assert "db migrate" in asker(db, config)("top_suppliers", ok=False, months_back=3)


def test_a_long_result_is_cut_and_says_so(demo, config, monkeypatch):
    monkeypatch.setattr(registry_module, "MAX_CHARS", 1500)
    ask = asker(demo, config)
    page = ask("list_companies")
    assert 0 < len(page["companies"]) < 21 == page["total"]
    assert page["next_offset"] == len(page["companies"])
    assert f"{len(page['companies'])} of 21 are shown" in page["notes"][-1]
    monkeypatch.setattr(registry_module, "MAX_CHARS", 100)
    assert "too large" in ask("list_companies", ok=False)


# -- who may use what ---------------------------------------------------------


def test_tools_per_role(demo, config):
    registry = Registry(config, demo)

    def names(*roles):
        return {t.name for t in registry.tools(frozenset(roles))}
    everything = {t.name for t in registry.tools(None)}
    assert everything == {*NAMES, "spend_by_month", "supplier_invoices_above"}
    documents = {"search_documents", "get_document", "list_documents"}
    assert names("staff") == {"find_company", "list_companies", "latest_invoices", *documents}
    assert names("finance") == names("staff", "management") == everything
    assert names("hr") == {*documents, "knowledge_review"} and names() == set()

    hidden = registry.call(Caller("k", frozenset({"staff"})), "supplier_spend", {})
    missing = registry.call(Caller("k", frozenset({"staff"})), "supplier_spent", {})
    assert hidden.content.replace("spend", "spent") == missing.content
    assert audit(demo)[4] == "no such tool"
    assert hidden.reason == "not allowed for the roles: staff"


def test_without_tools_in_roles_everybody_has_all(demo, config):
    free = dataclasses.replace(config, roles=Roles())
    # Except for documents, which need a folder that somebody may read.
    assert {t.name for t in Registry(free, demo).tools(frozenset())} == (
        NAMES - {t.name for t in TOOLS}) | {"spend_by_month", "supplier_invoices_above"}


def test_a_tool_that_is_off_and_one_in_other_words(demo, config):
    choices = config.instructions.model_copy(update={"tools": config.instructions.tools.model_copy(
        update={"disabled": ["top_customers"], "descriptions": {"top_suppliers": "Our words."}})})
    registry = Registry(dataclasses.replace(config, instructions=choices), demo)
    offered = {t.name: t.description for t in registry.tools(None)}
    assert "top_customers" not in offered and offered["top_suppliers"] == "Our words."
    assert not registry.call(ALL, "top_customers", {"months_back": 3}).ok


def test_a_tool_without_its_metric_is_not_offered(demo, config):
    less = dataclasses.replace(config, tools={}, metrics=type(config.metrics)(
        {"customer_revenue": config.metrics.root["customer_revenue"]}))
    assert {t.name for t in Registry(less, demo).tools(None)} == NAMES - {
        "supplier_spend", "top_suppliers", "spend_trend"}


# -- the command --------------------------------------------------------------


def test_the_call_command(env, today):
    env.run("db", "migrate", "--dir", str(env.root))
    seed(env.db, today)

    def call(*args, code=0):
        return env.run("call", *args, "--dir", str(env.root), code=code)
    [found] = json.loads(call("find_company", '{"query": "acciai"}').out)["companies"]
    spend = json.loads(call("supplier_spend", json.dumps(
        {"company_id": found["company_id"], "months_back": 3})).out)
    assert spend["company"]["company"] == "Acciai Demo S.r.l."
    assert "Nessuna azienda" in call("find_company", '{"query": "zzz"}', "--lang", "it").out
    listed = call("--list").out
    assert "supplier_spend  (built-in)" in listed
    assert "spend_by_month  (tools/spend_by_month.yaml)" in listed
    assert "months_back: integer 1 to 36, default 12" in listed
    assert "supplier_spend" not in call("--list", "--as", "staff").out
    out = call("supplier_spend", "{}", "--as", "staff", code=1)
    assert "there is no tool" in out.err and "not allowed for the roles: staff" in out.err
    assert 'did you mean "staff"?' in call("--list", "--as", "staf", code=2).err
    assert call("find_company", '{"query": "x"', code=1).out == ""
    call(code=2)
    assert env.rows("SELECT DISTINCT caller FROM audit.tool_calls", None) == [("cli",)]
