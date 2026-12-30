"""The buttons: whole lists against SQL over the tables, their pages, and who has which."""

import csv
import dataclasses
import io
import json
from decimal import Decimal

import pytest
from conftest import ALL, ids, sql

from mela_company_desk.config.desk import Desk as Buttons
from mela_company_desk.config.notify import Notify
from mela_company_desk.config.roles import Roles
from mela_company_desk.config.tools import DeclaredTool
from mela_company_desk.db.migrate import migrate
from mela_company_desk.db.settings import DatabaseError
from mela_company_desk.metrics.views import definitions
from mela_company_desk.tools import desk as desk_module
from mela_company_desk.tools.declared import unusable
from mela_company_desk.tools.desk import Desk, Order
from mela_company_desk.tools.registry import Caller, Registry

VIEW = "core.v_supplier_spend"
IT = Caller("test", None, "it")


def pusher(db, config, caller=ALL):
    desk = Desk(config, Registry(config, db))

    def push(button, page=1, order=None, ok=True, **args):
        outcome = desk.run(caller, button, args, page, order)
        assert outcome.ok == ok, (outcome.content, outcome.reason)
        return json.loads(outcome.content) if ok else json.loads(outcome.content)["error"]
    push.desk = desk
    return push


@pytest.fixture
def push(demo, config):
    return pusher(demo, config)


def own_button(config, text, **settings):
    """The example with one button, for a query of the test."""
    tool = DeclaredTool.model_validate({
        "name": "mine", "title": {"en": "Mine", "it": "Mio"}, "for": "desk", "description": "d",
        "sql": text, **settings})
    buttons = Buttons.model_validate({
        "sections": [{"title": {"en": "All", "it": "Tutto"}, "actions": ["mine"]}]})
    return dataclasses.replace(config, tools={"mine": tool}, desk=buttons)


def everything(push, button, order=None, **args):
    first = push(button, order=order, **args)
    rows = first["rows"]
    for page in range(2, first["pages"] + 1):
        rows += push(button, page, order, **args)["rows"]
    assert len(rows) == first["count"]
    return rows


def audit(db):
    return sql(db, "SELECT tool_name, arguments, ok, error FROM audit.tool_calls "
                   "ORDER BY id DESC LIMIT 1")[0]


# -- the ready-made buttons ---------------------------------------------------


@pytest.mark.parametrize(("button", "direction", "table"), [
    ("all_customers", "issued", "sales_orders"),
    ("all_suppliers", "received", "purchase_orders")])
def test_all_companies_of_a_kind(demo, push, button, direction, table):
    wanted = sql(demo, f"""
        SELECT id FROM core.companies WHERE id IN (
            SELECT company_id FROM core.invoices WHERE direction = %s
            UNION SELECT company_id FROM core.{table}) ORDER BY lower(name)""", direction)
    rows = everything(push, button)
    assert [r["company_id"] for r in rows] == [id for (id,) in wanted] and len(rows) >= 9
    assert {tuple(r["systems"]) for r in rows} == {("demo",)}


OPEN = """
    SELECT i.id, i.number, i.currency, i.due_date, i.gross - coalesce(p.paid, 0) AS outstanding
    FROM core.invoices i LEFT JOIN (
        SELECT invoice_id, sum(amount) AS paid FROM core.payments GROUP BY 1) p
        ON p.invoice_id = i.id
    WHERE i.direction = %s AND i.doc_type = 'invoice' AND i.gross > coalesce(p.paid, 0)"""


@pytest.mark.parametrize(("button", "args", "direction", "which"), [
    ("unpaid_customer_invoices", {}, "issued", "due_date < current_date"),
    ("unpaid_customer_invoices", {"overdue_only": False}, "issued", "true"),
    ("supplier_invoices_to_pay", {}, "received", "due_date <= current_date + 30"),
    ("supplier_invoices_to_pay", {"days": 60}, "received", "due_date <= current_date + 60"),
])
def test_unpaid_invoices(demo, push, button, args, direction, which):
    wanted = sql(demo, f"SELECT number, outstanding::text FROM ({OPEN}) o WHERE {which}", direction)
    found = push(button, **args)
    assert sorted((r["number"], r["outstanding"]) for r in found["rows"]) == sorted(wanted)
    sums = sql(demo, f"SELECT currency, count(*), sum(outstanding)::text FROM ({OPEN}) o "
                     f"WHERE {which} GROUP BY 1 ORDER BY currency <> 'EUR', 1", direction)
    assert sums and [(t["currency"], t["count"], t["sums"]["outstanding"])
                     for t in found["totals"]] == sums


@pytest.mark.parametrize(("button", "direction", "args"), [
    ("unpaid_customer_invoices", "issued", {"overdue_only": False}),
    ("supplier_invoices_to_pay", "received", {"days": 365})])
def test_how_late_a_list_is(own, config, button, direction, args):
    with own.connect() as conn:  # one without a due date, and two at an edge
        conn.execute("SET TIME ZONE 'Europe/Rome'")
        some = [id for (id,) in conn.execute(
            f"SELECT id FROM ({OPEN}) o WHERE currency = 'EUR' ORDER BY id LIMIT 3", (direction,))]
        for id, days in zip(some, (None, 30, 31), strict=True):
            conn.execute("UPDATE core.invoices SET due_date = current_date - %s::integer "
                         "WHERE id = %s", (days, id))
    push = pusher(own, config)
    late = "current_date - due_date"
    parts = [(None, 0, f"{late} <= 0"), (1, 30, f"{late} BETWEEN 1 AND 30"),
             (31, 60, f"{late} BETWEEN 31 AND 60"), (61, None, f"{late} > 60"),
             (None, None, "due_date IS NULL")]
    totals = push(button, **args)["totals"]
    assert [t["currency"] for t in totals][0] == "EUR"
    for total in totals:
        open_ = f"({OPEN} AND i.currency = %s) o"
        companies, oldest = sql(own, f"""
            SELECT count(DISTINCT i.company_id), max(current_date - o.due_date)
            FROM {open_} JOIN core.invoices i USING (id)""", direction, total["currency"])[0]
        assert (total["companies"], total["oldest"]) == (companies, oldest)
        wanted = [{"from": first, "to": last, "count": n, "sum": amount}
                  for first, last, when in parts
                  for n, amount in sql(own, "SELECT count(*), coalesce(sum(outstanding), 0)::text "
                                            f"FROM {open_} WHERE {when}",
                                       direction, total["currency"])
                  if n or (first, last) != (None, None)]
        assert [{**age, "sum": f"{Decimal(age['sum']):f}"} for age in total["by_age"]] == wanted
        assert sum(Decimal(age["sum"]) for age in total["by_age"]) == Decimal(
            total["sums"]["outstanding"])


def test_a_list_without_such_columns_says_no_more(demo, config, push):
    months = own_button(config, f"SELECT invoice_date, currency, net FROM {VIEW}", totals=["net"])
    assert set(pusher(demo, months)("mine")["totals"][0]) == {
        "currency", "count", "amount", "sums"}
    assert set(push("open_sales_orders")["totals"][0]) == {
        "currency", "count", "amount", "sums", "companies"}


def test_the_questions_to_start_from(demo, config, push):
    def asked(config, caller):
        return [one["question"] for one in Desk(config, Registry(config, demo)
                                                ).layout(caller)["examples"]]

    overdue, top, dinner = asked(config, ALL)
    assert overdue == "Which customers owe us money past the due date?"
    assert push.desk.layout(ALL)["examples"][0]["icon"] == "invoice"
    # What these roles may not ask is not suggested, and one without a tool is for everybody.
    staff = Caller("k", frozenset({"staff"}), "it")
    assert asked(config, staff) == ["Quanto posso spendere per la cena quando viaggio per lavoro?"]
    first = config.desk.examples[0].model_copy(update={"tool": None})
    changed = dataclasses.replace(
        config, desk=config.desk.model_copy(update={"examples": [first]}))
    assert len(asked(changed, staff)) == 1
    assert asked(dataclasses.replace(config, llm=None), ALL) == []


def test_what_is_above_the_buttons(demo, config, push):
    desk = push.desk
    assert desk.layout(ALL)["home"] == {
        "figures": ["unpaid_customer_invoices", "supplier_invoices_to_pay", "open_sales_orders"],
        "lead": "supplier_spend", "lead_list": "spend_by_supplier"}
    staff = Caller("k", frozenset({"staff"}))
    assert desk.layout(staff)["home"] == {
        "figures": ["open_sales_orders"], "lead": None, "lead_list": None}
    plain = dataclasses.replace(config, desk=config.desk.model_copy(update={"home": None}))
    without = Desk(plain, Registry(plain, demo))
    assert without.layout(ALL)["home"] is None
    assert not without.lead(ALL).ok and audit(demo)[3] == "no `lead` in desk.yaml"


def test_unpaid_invoices_of_one_company(demo, push):
    all_of_them = push("unpaid_by_customer")["rows"]
    company = all_of_them[0]["company_id"]
    rows = push("unpaid_by_customer", company=company)["rows"]
    assert rows == [r for r in all_of_them if r["company_id"] == company]
    assert 0 < len(rows) < len(all_of_them)


def figure(push, button, **args):
    outcome = push.desk.run(ALL, button, args, summary=True)
    assert outcome.ok, outcome.reason
    return json.loads(outcome.content)


def between(db, company, direction, first, last):
    """Net, in the months from `first` to `last` before today; the last day is not in the next."""
    return sql(db, """
        SELECT coalesce(sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END), 0)
        FROM core.invoices WHERE company_id = %s AND direction = %s
            AND invoice_date >= (current_date - make_interval(months => %s))::date
            AND (invoice_date < (current_date - make_interval(months => %s))::date OR %s = 0)
            AND invoice_date <= current_date""", company, direction, first, last, last)[0][0]


@pytest.mark.parametrize(("button", "direction", "code", "compares"), [
    ("supplier_spend", "received", "V001", "spend_trend"),
    ("supplier_spend", "received", "V011", "spend_trend"),
    ("customer_revenue", "issued", "C003", "revenue_trend")])
def test_the_figure_of_a_company_against_the_months_before(
        demo, push, button, direction, code, compares):
    company = ids(demo)[code]
    found = figure(push, button, company_id=company)
    total, = found["totals"]
    now, before = (between(demo, company, direction, *w) for w in ((12, 0), (24, 12)))
    assert (Decimal(total["sums"]["net"]), Decimal(total["before"])) == (now, before)
    assert Decimal(total["change_pct"]) == round(100 * (now - before) / before, 2)
    assert "lines" not in found
    # The figure equals the list that it opens, and both tools are in the audit.
    assert push(button, company_id=company)["rows"][0]["net"] == total["sums"]["net"]
    asked = sql(demo, "SELECT tool_name, arguments -> '$desk' ->> 'button' FROM audit.tool_calls "
                      "ORDER BY id DESC LIMIT 3")
    assert asked[1:] == [(compares, button), (button, button)]


def test_a_company_that_is_only_in_the_months_before(own, config):
    push, company = pusher(own, config), ids(own)["V001"]
    with own.connect() as conn:
        conn.execute("DELETE FROM core.payments")
        conn.execute("DELETE FROM core.invoice_lines")
        conn.execute("UPDATE core.invoices SET invoice_date = invoice_date - 366 "
                     "WHERE company_id = %s AND invoice_date > current_date - 370", (company,))
    total, = figure(push, "supplier_spend", company_id=company)["totals"]
    assert (total["count"], Decimal(total["sums"]["net"]), total["change_pct"]) == (0, 0, "-100.00")
    assert Decimal(total["before"]) > 0


def test_whoever_may_not_compare_has_the_total(demo, config):
    changed = dataclasses.replace(config, roles=Roles(tools={"clerk": ["supplier_spend"]}))
    clerk = Caller("k", frozenset({"clerk"}))
    desk = Desk(changed, Registry(changed, demo))
    outcome = desk.run(clerk, "supplier_spend", {"company_id": ids(demo)["V001"]}, summary=True)
    total, = json.loads(outcome.content)["totals"]
    assert outcome.ok and total["count"] > 0 and "before" not in total


def test_what_is_on_the_page_of_a_company(push):
    entries = {b["name"]: (b["side"], b["as"]) for b in push.desk.layout(ALL)["company_page"]}
    assert entries["to_pay_to_supplier"] == ("supplier", "figure")
    assert entries["latest_to_customer"] == ("customer", "table")
    assert entries["revenue_of_company"] == ("customer", "chart")
    assert entries["documents_of_company"] == (None, "documents")
    assert "side" not in push.desk.layout(ALL)["sections"][0]["buttons"][0]


@pytest.mark.parametrize(("button", "code", "direction"), [
    ("latest_from_supplier", "V001", "received"), ("latest_to_customer", "C003", "issued")])
def test_how_it_stands_with_an_invoice(demo, config, push, button, code, direction):
    company = ids(demo)[code]
    rows = push(button, company_id=company)["rows"]
    wanted = {number: (credit, left, late) for number, credit, left, late in sql(demo, """
        SELECT number, doc_type = 'credit_note', gross - coalesce((SELECT sum(amount)
            FROM core.payments p WHERE p.invoice_id = i.id), 0), current_date - due_date
        FROM core.invoices i WHERE company_id = %s""", company)}
    for row in rows:
        credit, left, late = wanted[row["number"]]
        status = "credit_note" if credit else "unpaid" if left > 0 else "paid"
        assert (row["payment"], row["days_overdue"]) == (
            status, late if status == "unpaid" else None), row
        assert row["outstanding"] is None if credit else Decimal(row["outstanding"]) == left
    assert len({row["payment"] for row in rows}) > 1
    # A model gets what it always got.
    outcome = Registry(config, demo).call(ALL, "latest_invoices", {
        "company_id": company, "direction": direction})
    assert not {"payment", "days_overdue"} & json.loads(outcome.content)["invoices"][0].keys()


def test_without_payments_nothing_is_said_to_be_unpaid(own, config):
    with own.connect() as conn:
        conn.execute("DELETE FROM core.payments")
    found = pusher(own, config)("latest_from_supplier", company_id=ids(own)["V001"])
    named = {row.get("payment") for row in found["rows"] if row["doc_type"] == "invoice"}
    assert named == {None} and all(row.get("days_overdue") is None for row in found["rows"])


@pytest.mark.parametrize(("button", "table"), [
    ("open_sales_orders", "sales_orders"), ("open_purchase_orders", "purchase_orders")])
def test_open_orders(demo, push, button, table):
    found = push(button)
    assert [r["number"] for r in found["rows"]] == [n for (n,) in sql(
        demo, f"SELECT number FROM core.{table} WHERE status = 'open' ORDER BY order_date, id")]
    assert [t["sums"]["total_net"] for t in found["totals"]] == [t for (t,) in sql(
        demo, f"SELECT sum(total_net)::text FROM core.{table} WHERE status = 'open' "
              "GROUP BY currency ORDER BY currency <> 'EUR', currency")]


def test_spend_by_supplier_agrees_with_the_tool(demo, config, push):
    outcome = Registry(config, demo).call(ALL, "top_suppliers", {"months_back": 6, "limit": 50})
    top = json.loads(outcome.content)
    found = push("spend_by_supplier", months_back=6)
    assert {(r["company_id"], r["currency"], r["net"]) for r in found["rows"]} == {
        (c["company_id"], c["currency"], c["net"]) for c in top["companies"]}
    assert [(t["currency"], t["sums"]["net"], t["sums"]["gross"]) for t in found["totals"]] == [
        (t["currency"], t["net"], t["gross"]) for t in top["totals"]]
    assert {t["currency"] for t in found["totals"]} == {"EUR", "USD"}


def test_a_customer_that_only_the_crm_knows(own, config):
    push = pusher(own, config)
    assert push("crm_only_customers")["rows"] == []
    with own.connect() as conn:
        id = conn.execute("INSERT INTO core.companies (name) VALUES ('Test Lead S.r.l.') "
                          "RETURNING id").fetchone()[0]
        conn.execute("INSERT INTO core.accounts (source, source_id, company_id, name, owner) "
                     "VALUES ('crm', 'A1', %s, 'Test Lead', 'Person 1')", (id,))
        conn.execute("INSERT INTO core.company_source_ids (source, entity, source_id, company_id) "
                     "VALUES ('crm', 'accounts', 'A1', %s)", (id,))
    row, = push("crm_only_customers")["rows"]
    assert (row["company_id"], row["crm_owner"]) == (id, "Person 1")
    with own.connect() as conn:
        conn.execute("INSERT INTO core.company_source_ids (source, entity, source_id, company_id) "
                     "VALUES ('erp', 'companies', 'C1', %s)", (id,))
    assert push("crm_only_customers")["rows"] == []
    assert sql(own, "SELECT systems FROM core.v_companies WHERE company_id = %s", id) == [
        (["crm", "erp"],)]


def test_every_button_works_in_every_language(demo, config):
    company = ids(demo)["V001"]
    for caller in (ALL, IT):
        push = pusher(demo, config, caller)
        layout = push.desk.layout(caller)
        groups = [*(s["buttons"] for s in layout["sections"]), layout["company_page"]]
        for button in (b for group in groups for b in group):
            asked = {p["name"]: company for p in button["params"] if p["type"] == "company"}
            if button["name"] == "search_documents":
                asked = {"query": "steel"}
            found = push(button["name"], **asked)
            assert found["title"] == button["title"]
            assert [c["name"] for c in found["columns"]] == list(
                found["rows"][0] if found["rows"] else map(lambda c: c["name"], found["columns"]))
    assert [(s["title"], s["short"], s["icon"]) for s in layout["sections"]][:2] == [
        ("Amministrazione", "Ammin.", "invoice"), ("Acquisti", "Acquisti", "cart")]
    assert layout["sections"][0]["buttons"][1]["params"][1] == {
        "name": "days", "type": "integer", "title": "In scadenza entro (giorni)",
        "required": False, "default": 30, "min": 0, "max": 365}


# -- whole lists --------------------------------------------------------------


MANY = f"SELECT id, company, invoice_date, net, currency FROM {VIEW} ORDER BY invoice_date DESC"


@pytest.mark.parametrize("order", [
    None, Order("company"), Order("company", True), Order("net", True), Order("currency")])
def test_the_pages_are_the_whole_list(demo, config, order):
    # Many invoices share a day, a company and a currency.
    push = pusher(demo, own_button(config, MANY, totals=["net"]))
    rows = everything(push, "mine", order)
    assert len(rows) > 200
    assert sorted(r["id"] for r in rows) == [
        i for (i,) in sql(demo, f"SELECT id FROM {VIEW} ORDER BY id")]
    last = push("mine", 3, order)
    assert {(t["currency"], t["sums"]["net"]) for t in last["totals"]} == set(sql(
        demo, f"SELECT currency, sum(net)::text FROM {VIEW} GROUP BY 1"))
    if order is None:
        days = [r["invoice_date"] for r in rows]
        assert days == sorted(days, reverse=True)
    if order == Order("net", True):
        amounts = [Decimal(r["net"]) for r in rows]
        assert amounts == sorted(amounts, reverse=True)


def test_empty_values_come_last(push):
    for descending in (False, True):
        found = push("all_suppliers", order=Order("vat_id", descending))
        assert found["rows"][-1]["vat_id"] is None
        assert found["sort"] == {"column": "vat_id", "descending": descending}


def test_a_page_that_is_not_there(push):
    assert push("all_customers", 2, ok=False) == "there is no page 2; the last one is 1"
    assert push("all_customers", 0, ok=False) == "the first page is 1"
    empty = push("spend_by_supplier", order=None, months_back=1)
    assert empty["pages"] == 1


@pytest.mark.parametrize("button", ["all_customers", "top_suppliers"])
def test_only_a_column_can_be_sorted_by(push, demo, button):
    message = push(button, order=Order('net"; DROP TABLE core.payments --'), ok=False)
    assert message.startswith('there is no column "net"; DROP') and "company" in message
    assert 'did you mean "company"?' in push(button, order=Order("compny"), ok=False)


def test_a_query_of_any_shape(demo, config):
    """A comment or a semicolon at its end, percent signs, braces, and odd column names."""
    text = (f"SELECT net AS \"100% {{net}}\", ':x; {{}}' AS label, currency FROM {VIEW} "
            "WHERE company LIKE '%Demo%'; -- all of them")
    push = pusher(demo, own_button(config, text))
    found = push("mine", order=Order("100% {net}", True))
    assert found["rows"][0]["label"] == ":x; {}" and found["totals"] == []
    highest = sql(demo, f"SELECT max(net) FROM {VIEW}")[0][0]
    assert Decimal(found["rows"][0]["100% {net}"]) == highest


def test_columns_that_do_not_fit(demo, config):
    for text, totals, message in (
            (f"SELECT net, vat AS net FROM {VIEW}", [], "two columns called net"),
            (f"SELECT * FROM {VIEW}", ["nett"], "nett, which the SQL does not return"),
            (f"SELECT * FROM {VIEW}", ["company"], "company, which is not a number")):
        changed = own_button(config, text, totals=totals)
        assert message in pusher(demo, changed)("mine", ok=False)
        assert message in unusable(demo, changed.tools.values())["mine"]


def test_the_database_refuses_what_a_view_does_not_show(demo, config, monkeypatch):
    monkeypatch.setattr("mela_company_desk.tools.declared.views_read", lambda sql: set())
    for text in ("SELECT * FROM core.payments", "SELECT * FROM audit.tool_calls",
                 "DELETE FROM core.payments RETURNING *"):
        push = pusher(demo, own_button(config, text))
        assert "the tool failed" in push("mine", ok=False)
    assert sql(demo, "SELECT count(*) FROM core.payments")[0][0] > 0


def test_a_built_in_tool_is_as_long_as_it_makes_itself(push):
    found = push("top_suppliers")
    assert [c["type"] for c in found["columns"]][:4] == ["integer", "company", "text", "text"]
    assert (found["count"], found["totals"]) == (len(found["rows"]), [])
    by_name = push("top_suppliers", order=Order("company", True))["rows"]
    assert [r["company"] for r in by_name] == sorted(
        (r["company"] for r in found["rows"]), reverse=True)


# -- what a list must say -----------------------------------------------------


def test_what_may_count_twice_is_said(env, config):
    migrate(env.db, views=definitions(config.metrics))
    env.sync()
    push = pusher(env.db, config)
    found = push("spend_by_supplier")
    assert any(r["unconfirmed"] for r in found["rows"])
    assert found["notes"] == [
        "Part of this may be counted twice: some of these invoices wait for somebody to confirm "
        "whether they are the same."]
    suppliers = push("all_suppliers")
    assert [r["company"] for r in suppliers["rows"] if r["may_be_double"]] == [
        "Pulizie Demo S.r.l."] * 2
    assert "may be one company" in suppliers["notes"][0]
    assert {s for r in suppliers["rows"] for s in r["systems"]} == {"erp", "sdi"}
    env.identity("accept", 1, 2)
    for button in ("spend_by_supplier", "all_suppliers"):
        after = push(button)
        assert "notes" not in after
        assert not {"unconfirmed", "may_be_double"} & after["rows"][0].keys()


def test_unpaid_without_any_payment_is_said(own, config):
    push = pusher(own, config)
    assert "notes" not in push("unpaid_customer_invoices")
    with own.connect() as conn:
        conn.execute("DELETE FROM core.payments p USING core.invoices i "
                     "WHERE i.id = p.invoice_id AND i.direction = 'issued'")
    assert push("unpaid_customer_invoices")["notes"] == [
        "No payments are on record, so whether an invoice is paid is not known."]
    assert "notes" not in push("supplier_invoices_to_pay")


# -- who has which ------------------------------------------------------------


def test_buttons_per_role(demo, config):
    staff = Caller("k", frozenset({"staff"}))
    push = pusher(demo, config, staff)
    layout = push.desk.layout(staff)
    assert [(s["title"], [b["name"] for b in s["buttons"]]) for s in layout["sections"]] == [
        ("Administration", ["all_suppliers"]),
        ("Purchasing", ["open_purchase_orders"]),
        ("Sales", ["all_customers", "open_sales_orders"]),
        ("Documents", ["search_documents", "templates", "all_documents"])]
    push("all_suppliers")
    # Only names of buttons they have are suggested.
    withheld = push("spend_by_supplier", ok=False)
    assert withheld == 'there is no button "spend_by_supplier"; did you mean "all_suppliers"?'
    assert audit(demo)[3] == "not allowed for the roles: staff"
    assert push("spend_by_suppliers", ok=False) == withheld.replace("by_supplier", "by_suppliers")
    nobody = Caller("k", frozenset())
    assert pusher(demo, config, nobody).desk.layout(nobody) == {
        "sections": [], "company_page": [],
        "home": {"figures": [], "lead": None, "lead_list": None},
        "companies": False, "documents": False, "assistant": False, "examples": []}
    changed = dataclasses.replace(config, roles=Roles(tools={"staff": ["open_orders"]}))
    assert "there is no button" in pusher(demo, changed, staff)("all_suppliers", ok=False)


def test_the_page_of_a_department(demo, config):
    def pages(config, caller):
        layout = Desk(config, Registry(config, demo)).layout(caller)
        return {s["title"]: s["page"] for s in layout["sections"]}

    def short(page):
        return [(part.get("show"), part["as"]) for part in page]

    every = pages(config, ALL)
    assert short(every["Administration"]) == [
        ("unpaid_customer_invoices", "figure"), ("supplier_invoices_to_pay", "figure"),
        (None, "findings"), ("unpaid_customer_invoices", "table"),
        ("supplier_invoices_to_pay", "table")]
    # Only the findings whose list is a button of this department.
    assert every["Administration"][2]["events"] == ["duplicate_invoice", "shared_iban"]
    assert every["Administration"][4]["title"] == "Next to pay"
    # Without a title it has that of the button.
    assert every["Purchasing"][1] == {"show": "open_purchase_orders", "as": "figure",
                                      "title": "Open purchase orders", "beside": False}
    assert short(every["Documents"]) == [
        ("search_documents", "search"), ("knowledge_review", "documents"),
        ("templates", "documents"), ("all_documents", "documents")]

    # A panel of a button that somebody may not use is not there.
    staff = {title: short(page) for title, page in pages(
        config, Caller("k", frozenset({"staff"}))).items()}
    assert staff == {
        "Administration": [],
        "Purchasing": [("open_purchase_orders", "figure"), ("open_purchase_orders", "table")],
        "Sales": [("open_sales_orders", "figure"), ("open_sales_orders", "table")],
        "Documents": [("search_documents", "search"), ("templates", "documents"),
                      ("all_documents", "documents")]}

    quiet = dataclasses.replace(config, notify=Notify.model_validate({"desktop": {"events": []}}))
    assert (None, "findings") not in short(pages(quiet, ALL)["Administration"])
    # A desk.yaml from before has none.
    plain = [section.model_copy(update={"page": []}) for section in config.desk.sections]
    older = dataclasses.replace(config, desk=config.desk.model_copy(update={"sections": plain}))
    assert not any(pages(older, ALL).values())


def test_each_panel_of_a_department_has_its_list(demo, config, push):
    for section in push.desk.layout(ALL)["sections"]:
        for part in section["page"]:
            if part["as"] in ("search", "findings"):
                continue
            outcome = push.desk.run(ALL, part["show"], {}, summary=part["as"] == "figure")
            assert outcome.ok, part
            found = json.loads(outcome.content)
            if part["as"] == "figure":
                assert found["totals"] == push(part["show"])["totals"] != []
            if part["as"] == "chart":
                assert [row["month"] for row in found["rows"]
                        if row["currency"] == "EUR"] == sorted(
                            {row["month"] for row in found["rows"]})
            if part["as"] == "ranking":
                nets = [Decimal(r["net"]) for r in found["rows"] if r["currency"] == "EUR"]
                assert nets == sorted(nets, reverse=True) and len(nets) >= 5


def test_a_button_is_not_offered_to_a_model(demo, config):
    registry = Registry(config, demo)
    names = {tool.name for tool in registry.tools(None)}
    assert "spend_by_month" in names
    assert not names & {name for name, tool in config.tools.items() if tool.for_ == "desk"}
    outcome = registry.call(ALL, "all_customers", {})
    assert 'there is no tool "all_customers"' in json.loads(outcome.content)["error"]
    assert outcome.reason == "only a button: mela-company-desk desk"


def test_what_a_button_fills_in_stays(push, demo):
    assert push("open_sales_orders", direction="purchase", ok=False) == (
        "direction is set by this button and cannot be changed")
    assert "days: Input should be less" in push("supplier_invoices_to_pay", days=999, ok=False)
    assert "company_id: Field required" in push("supplier_spend", ok=False)
    push("open_sales_orders", order=Order("number"), company=3)
    assert audit(demo)[:3] == ("open_orders", {
        "company": 3, "direction": "sales", "$desk": {
            "button": "open_sales_orders", "page": 1, "sort": "number", "descending": False}}, True)


def test_no_list_without_the_audit(demo, config):
    broken = dataclasses.replace(demo, passwords={
        r: p for r, p in demo.passwords.items() if r != "audit_writer"})
    with pytest.raises(DatabaseError):
        pusher(broken, config)("all_customers")


# -- the export ---------------------------------------------------------------


def exported(db, config, button, caller=ALL, delimiter=","):
    outcome = Desk(config, Registry(config, db)).export(caller, button)
    assert outcome.ok, (outcome.content, outcome.reason)
    assert outcome.content.startswith("\ufeff")
    return list(csv.reader(io.StringIO(outcome.content[1:], newline=""), delimiter=delimiter))


def test_the_export_is_the_whole_list(demo, config):
    changed = own_button(config, MANY)
    head, *rows = exported(demo, changed, "mine")
    assert head == ["Id", "Company", "Invoice date", "Net", "Currency"]
    assert [tuple(r) for r in sorted(rows)] == sorted(sql(
        demo, f"SELECT id::text, company, invoice_date::text, net::text, currency FROM {VIEW}"))
    assert audit(demo)[1] == {"$desk": {"button": "mine", "export": True}}
    italian = exported(demo, changed, "mine", IT, ";")
    assert italian[0][3] == "Imponibile"
    assert [r[3].replace(",", ".") for r in italian[1:]] == [r[3] for r in rows]
    assert "Company number" not in exported(demo, config, "all_customers")[0]


def test_a_spreadsheet_runs_nothing(demo, config):
    text = f"""
        SELECT * FROM (VALUES ('=HYPERLINK("http://x")'), ('+1'), ('-1'), ('@a'), (E'\\t=1'),
            ('a=1'), ('one, "two"')) t (name) WHERE EXISTS (SELECT FROM {VIEW})"""
    rows = exported(demo, own_button(config, text), "mine")
    assert [r[0] for r in rows[1:]] == [
        "'=HYPERLINK(\"http://x\")", "'+1", "'-1", "'@a", "'\t=1", "a=1", 'one, "two"']
    negative = own_button(config, f"SELECT -1.5 AS net, true AS yes FROM {VIEW} LIMIT 1")
    assert exported(demo, negative, "mine", IT, ";")[1] == ["-1,5", "sì"]


def test_too_long_an_export_is_refused(demo, config, monkeypatch):
    monkeypatch.setattr(desk_module, "MOST", 50)
    outcome = Desk(config, Registry(own_button(config, MANY), demo)).export(ALL, "mine")
    assert not outcome.ok
    changed = own_button(config, MANY)
    outcome = Desk(changed, Registry(changed, demo)).export(ALL, "mine")
    assert "rows, and an export at most 50; narrow it down" in outcome.content


# -- the command --------------------------------------------------------------


def test_the_desk_command(env, config, today, tmp_path):
    folder = ["--dir", str(env.root)]
    migrate(env.db, views=definitions(config.metrics))
    assert "Purchasing\n  open_purchase_orders  Open purchase orders  (company?)" in env.run(
        "desk", *folder).out
    assert "Amministrazione" in env.run("desk", *folder, "--lang", "it", "--json").out
    env.run("db", "seed")
    out = env.run("desk", "unpaid_customer_invoices", *folder, "--lang", "it").out
    assert "Fatture clienti insolute\n" in out and "\nTotale EUR: Da saldare " in out
    out = env.run("desk", "supplier_invoices_to_pay", '{"days": 0}', "--json", *folder).out
    assert json.loads(out)["arguments"] == {"days": 0}
    file = tmp_path / "list.csv"
    env.run("desk", "all_customers", "--sort", "city", "--desc", "--csv", str(file), *folder)
    assert file.read_bytes().startswith(b"\xef\xbb\xbfCompany,VAT number")
    assert "already there" in env.run(
        "desk", "all_customers", "--csv", str(file), *folder, code=1).err
    for args, code, message in (
            (["all_customer"], 1, 'did you mean "all_customers"?'),
            (["all_customers", "--page", "9"], 1, "there is no page 9"),
            (["all_customers", "[1]"], 2, "a JSON object"),
            (["all_customers", "--desc"], 2, "goes with --sort"),
            (["spend_by_supplier", "--as", "staff"], 1, "not allowed for the roles: staff")):
        assert message in env.run("desk", *args, *folder, code=code).err
    (env.root / "desk.yaml").unlink()
    assert "no desk.yaml" in env.run("desk", *folder, code=1).err
