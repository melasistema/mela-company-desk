"""The checks: what they find in the demo, and everything that looks alike and is no mistake."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import asker, sql

from mela_company_desk.db.migrate import migrate
from mela_company_desk.demo.dataset import build
from mela_company_desk.metrics.views import definitions


def of(found, issue):
    return [row for row in found["findings"] if row["issue"] == issue]


class Bills:
    """A company database with only what a test puts in."""

    def __init__(self, db, config, today):
        self.db, self.today, self.ask = db, today, asker(db, config)
        self.n = 0

    def one(self, query, *params):
        with self.db.connect() as conn:
            return conn.execute(f"{query} RETURNING id", params).fetchone()[0]

    def company(self, name, iban=None, source="erp", vat_id=None):
        self.n += 1
        id = self.one("INSERT INTO core.companies (name, vat_id) VALUES (%s, %s)", name, vat_id)
        self.record(id, f"R{self.n}", iban, source)
        return id

    def record(self, company, source_id, iban=None, source="erp"):
        with self.db.connect() as conn:
            conn.execute("INSERT INTO core.company_source_ids (source, entity, source_id, "
                         "company_id, iban) VALUES (%s, 'companies', %s, %s, %s)",
                         (source, source_id, company, iban))

    def order(self, company, net, currency="EUR"):
        self.n += 1
        return self.one(
            "INSERT INTO core.purchase_orders (source, source_id, company_id, number, order_date, "
            "total_net, currency) VALUES ('erp', %s, %s, %s, %s, %s, %s)",
            f"O{self.n}", company, f"OA-{self.n}", self.today, net, currency)

    def bill(self, company, ago, net=100, number=None, order=None, doc_type="invoice",
             source="erp", currency="EUR", direction="received", day=None):
        self.n += 1
        return self.one(
            "INSERT INTO core.invoices (source, source_id, company_id, direction, doc_type, "
            "number, invoice_date, net, vat, gross, currency, purchase_order_id) VALUES "
            "(%s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s)", source, f"I{self.n}", company,
            direction, doc_type, number or f"N{self.n}", day or self.today - timedelta(days=ago),
            net, net, currency, order)

    def pay(self, invoice, amount):
        self.n += 1
        self.one("INSERT INTO core.payments (source, source_id, invoice_id, paid_on, amount, "
                 "currency) VALUES ('erp', %s, %s, %s, %s, 'EUR')",
                 f"P{self.n}", invoice, self.today, amount)

    def waits(self, entity, a, b, *invoices):
        id = self.one("INSERT INTO core.match_suggestions (source_a, entity_a, source_id_a, "
                      "source_b, entity_b, source_id_b, reason) VALUES (%s, %s, %s, %s, %s, %s, "
                      "'iban')", a[0], entity, a[1], b[0], entity, b[1])
        for invoice in invoices:
            with self.db.connect() as conn:
                conn.execute("INSERT INTO core.match_suggestion_invoices VALUES (%s, %s)",
                             (id, invoice))

    def says(self, finding, fine=True):
        self.one("INSERT INTO reports.decisions (finding, fine) VALUES (%s, %s)", finding, fine)

    def found(self, issue, **args):
        tool = "company_checks" if issue in ("shared_iban", "double_record") else "invoice_checks"
        found = self.ask(tool, issue=issue, **args)
        assert found["count"] == len(found["findings"])
        return found["findings"]

    def pairs(self, **args):
        return [row["finding"] for row in self.found("possible_duplicate", **args)]


@pytest.fixture
def bills(scratch, config, today):
    db = scratch()
    migrate(db, views=definitions(config.metrics))
    return Bills(db, config, today)


# -- the demo company ---------------------------------------------------------


def test_the_planted_situations_and_nothing_else(demo, config, today):
    data = {row["source_id"]: row for row in build(today)["invoices"]}
    found = asker(demo, config)("invoice_checks")
    (twice,) = of(found, "possible_duplicate")
    first, again = data["V003-002"], data["V003-again"]
    assert (twice["company"], twice["number"], twice["other_number"], twice["gross"]) == (
        "Utensileria Demo S.p.A.", again["number"], first["number"], str(first["gross"]))
    (above,) = of(found, "above_order")
    assert above["company"] == "Trasporti Demo S.r.l."
    assert above["over_by"] == "185.00" == str(
        Decimal(above["billed_net"]) - Decimal(above["order_net"]))
    (without,) = of(found, "without_order")
    assert (without["company"], without["net"]) == ("Lubrificanti Demo S.r.l.", "740.00")
    assert found["count"] == 3 and found["by_issue"] == {
        "possible_duplicate": 1, "above_order": 1, "without_order": 1}

    (shared,) = asker(demo, config)("company_checks")["findings"]
    assert {shared["company"], shared["other_companies"]} == {
        "Lubrificanti Demo S.r.l.", "Imballaggi Demo S.r.l."}
    assert shared["iban"] == "IT…0008"


def test_through_two_years_only_the_planted_duplicate(demo, config):
    assert len(asker(demo, config)("invoice_checks", issue="possible_duplicate",
                                   months_back=24)["findings"]) == 1


def test_the_same_after_a_sync_from_two_systems(env, config):
    """The e-invoices are there too, and two matches wait for a person."""
    env.sync()
    migrate(env.db, views=definitions(config.metrics))
    ask = asker(env.db, config)
    # The files are of a fixed day, which "today" moves away from.
    found = ask("invoice_checks", months_back=24)
    assert [row["company"] for row in of(found, "possible_duplicate")] == [
        "Utensileria Demo S.p.A."]
    assert [row["over_by"] for row in of(found, "above_order")] == ["185.00"]
    assert [row["company"] for row in of(found, "without_order")] == ["Lubrificanti Demo S.r.l."]
    (shared,) = ask("company_checks")["findings"]
    assert "Pulizie" not in str(shared)


# -- duplicates ---------------------------------------------------------------


def test_close_together_or_under_one_number(bills, today):
    a = bills.company("Test Supply S.r.l.")
    first, second = bills.bill(a, 20), bills.bill(a, 10)
    assert bills.pairs() == [f"invoices:{first}-{second}"]
    b = bills.company("Test Tools S.r.l.")
    bills.bill(b, 21), bills.bill(b, 10)  # eleven days
    other = bills.company("Test Other S.r.l.")
    bills.bill(b, 5, net=70), bills.bill(other, 5, net=70)
    bills.bill(b, 5, net=71), bills.bill(b, 5, net=71, currency="USD")
    bills.bill(b, 5, net=72, direction="issued"), bills.bill(b, 5, net=72, direction="issued")
    assert len(bills.pairs()) == 1


def test_a_number_counts_within_its_year(bills, today):
    a, last = bills.company("Test Supply S.r.l."), today.year - 1
    # Suppliers start again at 1 in January.
    bills.bill(a, 0, number="7/A", day=date(last - 1, 11, 5))
    bills.bill(a, 0, number="7/A", day=date(last, 2, 5))
    assert bills.pairs(months_back=24) == []
    first = bills.bill(a, 0, net=55, number="9-A", day=date(last, 2, 5))
    second = bills.bill(a, 0, net=55, number="9a", day=date(last, 11, 5))
    assert bills.pairs(months_back=24) == [f"invoices:{first}-{second}"]


def test_an_amount_that_comes_every_week_is_no_mistake(bills):
    a = bills.company("Test Transport S.r.l.")
    for ago in (21, 14, 7, 0):
        bills.bill(a, ago)
    assert bills.pairs() == []
    # A monthly fee that came twice is one.
    b = bills.company("Test Cleaning S.r.l.")
    for ago in (60, 30, 3, 0):
        bills.bill(b, ago)
    assert len(bills.pairs()) == 1


def test_a_credit_note_settles_it(bills):
    a = bills.company("Test Supply S.r.l.")
    bills.bill(a, 9), bills.bill(a, 5)
    assert len(bills.pairs()) == 1
    bills.bill(a, 2, doc_type="credit_note", net=99)
    assert len(bills.pairs()) == 1
    bills.bill(a, 2, doc_type="credit_note")
    assert bills.pairs() == []


def test_one_that_waits_for_a_person_is_not_reported_twice(bills):
    a = bills.company("Test Supply S.r.l.")
    one, two = bills.bill(a, 9), bills.bill(a, 5, source="sdi")
    bills.waits("invoices", ("erp", "x"), ("sdi", "y"), two)
    assert bills.pairs() == []
    # Nor does it hide one that did come twice.
    three = bills.bill(a, 6)
    assert bills.pairs() == [f"invoices:{one}-{three}"]


def test_what_to_do_depends_on_what_is_paid(bills):
    a = bills.company("Test Supply S.r.l.")
    one, two = bills.bill(a, 9), bills.bill(a, 5)
    bills.pay(one, 100)
    assert "before you pay" in bills.found("possible_duplicate")[0]["to_do"]
    bills.pay(two, 99)
    assert "before you pay" in bills.found("possible_duplicate")[0]["to_do"]
    bills.pay(two, 1)
    assert "payment back" in bills.found("possible_duplicate")[0]["to_do"].replace("\n", " ")


# -- orders -------------------------------------------------------------------


def test_what_is_billed_above_an_order(bills):
    a = bills.company("Test Supply S.r.l.")
    fine, frame, dollars, high = (bills.order(a, 100), bills.order(a, 0),
                                  bills.order(a, 1, "USD"), bills.order(a, 100))
    bills.bill(a, 60, net=Decimal("100.99"), order=fine)
    bills.bill(a, 50, net=300, order=frame)
    bills.bill(a, 40, net=301, order=dollars)
    bills.bill(a, 30, net=80, order=high)
    bills.bill(a, 15, net=40, order=high)
    (row,) = bills.found("above_order")
    assert (row["order_net"], row["billed_net"], row["over_by"]) == ("100.00", "120.00", "20.00")
    assert row["finding"] == f"order:{high}-2"
    bills.bill(a, 1, net=25, order=high, doc_type="credit_note")
    assert bills.found("above_order") == []


def test_an_order_billed_twice_is_reported_as_the_duplicate(bills):
    a = bills.company("Test Supply S.r.l.")
    order = bills.order(a, 100)
    bills.bill(a, 9, order=order), bills.bill(a, 5, order=order)
    found = bills.ask("invoice_checks")
    assert found["by_issue"] == {"possible_duplicate": 1}
    assert bills.found("above_order") == []
    # Two deliveries, says a person. Then the order is too low.
    bills.says(found["findings"][0]["finding"])
    assert bills.ask("invoice_checks")["by_issue"] == {"above_order": 1}


def test_an_order_is_missed_only_where_one_is_usual(bills):
    a, b = bills.company("Test Supply S.r.l."), bills.company("Test Rent S.r.l.")
    bills.bill(a, 50, order=bills.order(a, 100))
    missing = bills.bill(a, 20, net=5)
    bills.bill(b, 20, net=6)
    bills.bill(a, 20, net=7, source="sdi")  # a channel that never says which order
    assert [r["finding"] for r in bills.found("without_order")] == [f"invoice:{missing}"]


# -- companies ----------------------------------------------------------------

IBAN = "IT00X0000000000000000000099"


def test_a_shared_account_in_any_record(bills):
    a, b = bills.company("Test Supply S.r.l.", IBAN), bills.company("Test Tools S.r.l.")
    assert bills.found("shared_iban") == []
    bills.record(b, "from-an-invoice", IBAN, "sdi")
    bills.record(b, "again", IBAN, "crm")
    (row,) = bills.found("shared_iban")
    assert row["finding"] == f"iban:{a}-{b}" and IBAN not in str(row)


def test_an_account_of_many_says_nothing(bills):
    for n in range(26):
        bills.company(f"Test {n} S.r.l.", IBAN)
    assert bills.found("shared_iban") == []


def test_a_match_that_waits_is_left_out_only_if_the_names_are_alike(bills):
    bills.company("Test Supply S.r.l.", IBAN)
    bills.company("TEST SUPPLY SRL", IBAN)
    bills.waits("companies", ("erp", "R1"), ("erp", "R2"))
    assert bills.found("shared_iban") == []
    bills.company("Quick Money Ltd", IBAN)
    bills.waits("companies", ("erp", "R1"), ("erp", "R3"))
    (row,) = bills.found("shared_iban")
    assert row["other_companies"] == "Quick Money Ltd"


def test_a_company_that_a_system_has_twice(bills):
    a = bills.company("Test Supply S.r.l.")
    bills.record(a, "elsewhere", source="crm")
    assert bills.found("double_record") == []
    bills.record(a, "R9")
    (row,) = bills.found("double_record")
    assert (row["system"], row["records"]) == ("erp", "R1, R9")


# -- what people said ---------------------------------------------------------


def test_what_a_person_checked_is_left_out_and_counted(bills):
    a = bills.company("Test Supply S.r.l.")
    bills.bill(a, 9), bills.bill(a, 5)
    (name,) = bills.pairs()
    bills.says(name)
    found = bills.ask("invoice_checks")
    assert found["findings"] == [] and "1" in found["notes"][1]
    bills.says(name, fine=False)
    assert bills.pairs() == [name]


def test_the_list_says_when_it_is_cut(bills):
    a = bills.company("Test Supply S.r.l.")
    for n in range(4):
        bills.bill(a, 9, net=10 + n), bills.bill(a, 5, net=10 + n)
    found = bills.ask("invoice_checks", limit=3)
    assert (len(found["findings"]), found["count"]) == (3, 4) and "3" in found["notes"][-1]


def test_seventy_thousand_invoices(bills):
    with bills.db.connect() as conn:
        conn.execute("INSERT INTO core.companies (name) SELECT 'Test ' || n "
                     "FROM generate_series(1, 700) n")
        conn.execute("""INSERT INTO core.purchase_orders (source, source_id, company_id,
                order_date, total_net, currency)
            SELECT 'erp', n::text, (SELECT min(id) FROM core.companies) + n % 700,
                CURRENT_DATE - n % 730, 100, 'EUR' FROM generate_series(1, 35000) n""")
        # Few amounts, so that many invoices are alike.
        conn.execute("""INSERT INTO core.invoices (source, source_id, company_id, direction,
                doc_type, number, invoice_date, net, vat, gross, currency, purchase_order_id)
            SELECT 'erp', n::text, (SELECT min(id) FROM core.companies) + n % 700, 'received',
                'invoice', n::text, CURRENT_DATE - (n / 700) * 7, 50 + n % 11, 0, 50 + n % 11,
                'EUR', CASE WHEN n % 2 = 0
                    THEN (SELECT min(id) FROM core.purchase_orders) + n / 2 - 1 END
            FROM generate_series(1, 70000) n""")
        conn.execute("ANALYZE")
    for tool in ("invoice_checks", "company_checks"):
        bills.ask(tool)
    ((slowest,),) = sql(bills.db, "SELECT max(duration_ms) FROM audit.tool_calls")
    assert slowest < 1500
