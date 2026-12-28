"""Which records are one company, and which are one invoice. No database."""

import random
from datetime import date, timedelta
from decimal import Decimal

import pytest

from mela_company_desk.config.identity import Identity
from mela_company_desk.identity import normalize
from mela_company_desk.identity.invoices import Invoice, pair
from mela_company_desk.identity.resolve import COMMON, Decision, Key, Record, keep_ids, resolve

RULES = Identity.model_validate({
    "match": [{"key": "vat_id", "confidence": 1.0}, {"key": "tax_id", "confidence": 1.0},
              {"key": "iban", "confidence": 0.9},
              {"key": "name", "min_similarity": 0.85, "confidence": 0.7}]})
IBAN = "IT00X0000000000000000000001"


def key(text, entity="companies"):
    source, _, id = text.partition(":")
    return Key(source, entity, id)


def record(text, vat=None, tax=None, iban=None, name=None, **more):
    return Record(key(text), normalize.vat_id(vat), normalize.tax_id(tax), iban, name, **more)


def said(*pairs):
    return [Decision(key(a), key(b), same) for a, b, same in pairs]


def run(*records, similar=None, decisions=()):
    """The groups and suggestions as text. In every order, the result has to be the same."""
    results = []
    for n in range(6):
        shuffled = random.Random(n).sample(records, len(records))
        results.append(resolve(shuffled, RULES, similar, decisions))
    assert all(r.groups == results[0].groups for r in results)
    assert all(r.suggestions == results[0].suggestions for r in results)
    found = results[0]
    return ([" ".join(f"{k.source}:{k.source_id}" for k in g) for g in found.groups],
            [(f"{m.a.source}:{m.a.source_id} {m.b.source}:{m.b.source_id}", m.reason)
             for m in found.suggestions])


A, B = "IT00000010009", "IT00000020008"


@pytest.mark.parametrize(("one", "other", "linked", "suggested"), [
    ({"vat": A}, {"vat": A[2:]}, True, None),
    ({"tax": "TSTDMO00A01X000Y"}, {"tax": "tstdmo00a01x000y"}, True, None),
    ({"iban": IBAN}, {"iban": IBAN}, False, "iban"),
    ({"name": "test"}, {"name": "test"}, False, "name"),
    ({"iban": IBAN, "name": "test"}, {"iban": IBAN, "name": "test"}, False, "iban"),
    ({"vat": A}, {"vat": B}, False, None),
    # Suppliers who sold their invoices to the same factoring company.
    ({"vat": A, "iban": IBAN, "name": "test"}, {"vat": B, "iban": IBAN, "name": "test"},
     False, None),
    # An Italian VAT group.
    ({"vat": A, "tax": "00000030007"}, {"vat": A, "tax": "00000040006"}, False,
     "vat_id_other_tax_id"),
    ({"vat": "00000000000"}, {"vat": "00000000000"}, False, None),
])
def test_each_rule(one, other, linked, suggested):
    groups, suggestions = run(record("erp:1", **one), record("sdi:1", **other))
    assert groups == (["erp:1 sdi:1"] if linked else ["erp:1", "sdi:1"])
    assert suggestions == ([("erp:1 sdi:1", suggested)] if suggested else [])


def test_similar_names():
    records = [record("erp:1", name="testt"), record("sdi:1", name="test")]
    assert run(*records)[1] == []
    assert run(*records, similar={("test", "testt"): 0.9})[1] == [("erp:1 sdi:1", "name")]


def test_a_record_that_fits_two_companies_is_linked_to_neither():
    groups, suggestions = run(record("a:1", vat=A), record("a:2", vat="DE" + A[2:]),
                              record("a:3", vat=A), record("b:1", vat=A[2:]))
    assert groups == ["a:1 a:3", "a:2", "b:1"]
    assert suggestions == [("a:1 b:1", "vat_id_several"), ("a:2 b:1", "vat_id_several")]


def test_two_vat_numbers_never_end_up_in_one_company():
    # Through a chain of tax codes and with nobody deciding it.
    groups, _ = run(record("a:1", vat=A, tax="00000030007"), record("a:2", tax="00000030007"),
                    record("a:3", vat=B, tax="00000030007"))
    assert groups == ["a:1", "a:2", "a:3"]


def test_an_account_belongs_to_the_company_its_crm_says():
    groups, _ = run(record("crm:1", name="x"), record("crm:2", belongs_to=key("crm:1")))
    assert groups == ["crm:1 crm:2"]


def test_a_decision_is_stronger_than_a_rule():
    one, other = record("erp:1", vat=A), record("sdi:1", vat=A)
    assert run(one, other, decisions=said(("sdi:1", "erp:1", False))) == (["erp:1", "sdi:1"], [])
    abroad = record("sdi:1", vat="DE000000009")
    more = record("crm:1", vat="DE000000009")
    assert run(one, abroad, more, decisions=said(("erp:1", "sdi:1", True)))[0] == [
        "crm:1 erp:1 sdi:1"]


def test_records_of_a_company_with_two_vat_numbers():
    records = [record("erp:1", vat=A), record("erp:2", vat=B), record("sdi:1", vat=A),
               record("sdi:2", vat=B), record("crm:1", vat=B[2:])]
    joined = said(("erp:1", "erp:2", True))
    assert run(*records, decisions=joined) == (["crm:1 erp:1 erp:2 sdi:1 sdi:2"], [])
    apart = said(("erp:1", "erp:2", True), ("sdi:1", "sdi:2", False))
    # The two that a person keeps apart cannot both join, and nothing says which one should.
    assert run(*records, decisions=apart) == (
        ["crm:1 sdi:2", "erp:1 erp:2", "sdi:1"],
        [("crm:1 erp:2", "vat_id_several"), ("erp:1 sdi:1", "vat_id_several")])


def test_the_latest_decision_counts():
    one, other = record("erp:1", iban=IBAN), record("sdi:1", iban=IBAN)
    yes, no = ("erp:1", "sdi:1", True), ("sdi:1", "erp:1", False)
    assert run(one, other, decisions=said(no, yes)) == (["erp:1 sdi:1"], [])
    assert run(one, other, decisions=said(yes, no)) == (["erp:1", "sdi:1"], [])
    assert run(one, other, decisions=said(yes, no, yes)) == (["erp:1 sdi:1"], [])


def test_decisions_that_contradict_each_other():
    records = [record("a:1"), record("a:2"), record("a:3")]
    decisions = said(("a:1", "a:2", True), ("a:2", "a:3", True), ("a:1", "a:3", False))
    found = resolve(records, RULES, None, decisions)
    assert found.not_applied == decisions[:1]
    assert run(*records, decisions=decisions)[0] == ["a:1", "a:2 a:3"]


def test_a_decision_about_a_record_that_is_not_there():
    assert run(record("a:1"), decisions=said(("a:1", "a:9", True)))[0] == ["a:1"]


def test_a_name_that_many_have_says_nothing():
    records = [record(f"erp:{n}", name="private customer") for n in range(COMMON + 1)]
    found = resolve(records, RULES)
    assert found.suggestions == [] and found.common == [("name", key("erp:0"))]


def test_the_reason_is_kept():
    found = resolve([record("a:1", vat=A), record("a:2", vat=A), record("a:3")], RULES, None,
                    said(("a:1", "a:3", True)))
    assert {k.source_id: m.reason for k, m in found.reasons.items()} == {
        "1": "vat_id", "2": "vat_id", "3": "person"}


def test_ids_stay():
    a, b, c = (key(f"a:{n}") for n in "123")
    assert keep_ids([[a], [b]], {a: 7}) == [7, None]
    assert keep_ids([[a, b]], {a: 7, b: 3}) == [3]            # the older one
    assert keep_ids([[a], [b, c]], {a: 7, b: 7, c: 7}) == [7, None]
    assert keep_ids([[a], [b]], {a: 7, b: 7}, {a: 2, b: 1}) == [None, 7]
    assert keep_ids([[a, b], [c]], {a: 1, b: 2, c: 2}) == [1, 2]


# -- invoices -----------------------------------------------------------------

DAY = date(2026, 6, 10)


def invoice(text, number="FV26/12", day=0, net=100, **more):
    given = {"company": 1, "direction": "received", "doc_type": "invoice", **more}
    amounts = (Decimal(net), Decimal(0), Decimal(net), given.pop("currency", "EUR"))
    return Invoice(key(text, "invoices"), given["company"], given["direction"],
                   given["doc_type"], normalize.document_number(number),
                   DAY + timedelta(days=day), amounts)


def pairs(*invoices, decisions=()):
    decisions = [Decision(key(a, "invoices"), key(b, "invoices"), same)
                 for a, b, same in decisions]
    results = [pair(random.Random(n).sample(invoices, len(invoices)), decisions)
               for n in range(6)]
    assert all(r == results[0] for r in results)
    return ([" ".join(f"{k.source}:{k.source_id}" for k in g) for g in results[0].groups
             if len(g) > 1],
            [(f"{m.a.source}:{m.a.source_id} {m.b.source}:{m.b.source_id}", m.reason)
             for m in results[0].suggestions])


@pytest.mark.parametrize(("other", "linked", "suggested"), [
    ({"number": "FV 26-00012"}, True, None),
    ({"net": 90}, True, None),  # reported by the load
    ({"company": 2}, False, None),
    ({"direction": "issued"}, False, None),
    ({"doc_type": "credit_note"}, False, None),
    ({"number": "4711"}, False, "amounts"),
    ({"number": ""}, False, "amounts"),
    ({"day": 31}, False, "number"),
    ({"day": 32}, False, None),
    ({"day": -5, "number": "4711"}, False, "amounts"),
    ({"day": 5, "net": 99}, False, "number"),
    ({"number": "4711", "net": 99}, False, None),
    ({"number": "4711", "currency": "USD"}, False, None),
])
def test_an_invoice_in_two_sources(other, linked, suggested):
    groups, suggestions = pairs(invoice("erp:1"), invoice("sdi:1", **other))
    assert groups == (["erp:1 sdi:1"] if linked else [])
    assert suggestions == ([("erp:1 sdi:1", suggested)] if suggested else [])


def test_two_invoices_of_one_source_are_never_joined():
    assert pairs(invoice("erp:1"), invoice("erp:2")) == ([], [])
    # Sent twice under two numbers, and both came through the other channel too.
    assert pairs(invoice("erp:1"), invoice("erp:2", "13"), invoice("sdi:1"),
                 invoice("sdi:2", "13")) == (["erp:1 sdi:1", "erp:2 sdi:2"], [])


def test_a_number_that_one_source_has_twice():
    assert pairs(invoice("erp:1"), invoice("erp:2", net=50), invoice("sdi:1", net=50)) == (
        ["erp:2 sdi:1"], [])
    # Nothing tells which one it is, so a person has to.
    assert pairs(invoice("erp:1"), invoice("erp:2"), invoice("sdi:1")) == (
        [], [("erp:1 sdi:1", "number")])


def test_equal_monthly_invoices():
    months = [(-60, "A"), (-30, "B"), (0, "C")]
    erp = [invoice(f"erp:{n}", n, day) for day, n in months]
    assert pairs(*erp, *(invoice(f"sdi:{n}", n, day) for day, n in months)) == (
        ["erp:A sdi:A", "erp:B sdi:B", "erp:C sdi:C"], [])
    # With numbers of its own, and the day of registration: each has one partner, the nearest.
    late = [invoice(f"sdi:{n}", f"9{n}", day - 3) for day, n in months]
    assert pairs(*erp, *late)[1] == [
        ("erp:A sdi:A", "amounts"), ("erp:B sdi:B", "amounts"), ("erp:C sdi:C", "amounts")]


def test_a_rejected_partner_makes_room_for_the_next():
    records = [invoice("erp:1", "1", 0), invoice("erp:2", "2", 20), invoice("sdi:1", "9", 3)]
    assert pairs(*records)[1] == [("erp:1 sdi:1", "amounts")]
    assert pairs(*records, decisions=[("erp:1", "sdi:1", False)])[1] == [
        ("erp:2 sdi:1", "amounts")]


def test_three_sources():
    assert pairs(invoice("a:1"), invoice("b:1"), invoice("c:1")) == (["a:1 b:1 c:1"], [])
    assert pairs(invoice("a:1"), invoice("b:1"), invoice("c:1", "9")) == (
        ["a:1 b:1"], [("a:1 c:1", "amounts")])


def test_a_person_decides_about_invoices():
    one, other = invoice("erp:1"), invoice("sdi:1", "9", 90, net=80)
    assert pairs(one, other, decisions=[("erp:1", "sdi:1", True)])[0] == ["erp:1 sdi:1"]
    assert pairs(one, invoice("sdi:1"), decisions=[("erp:1", "sdi:1", False)]) == ([], [])
