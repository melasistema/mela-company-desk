"""The figure check: what is found in the data, and what is not."""

import json
from datetime import date

import pytest

from mela_company_desk.agent.figures import check, known

TODAY = date(2026, 12, 28)
RESULT = {
    "company": {"company_id": 4820, "company": "Test 3000 S.r.l.", "vat_id": "IT00000010000"},
    "period": {"start_date": "2026-09-28", "end_date": "2026-12-28"},
    "totals": [
        {"currency": "EUR", "net": "16736.30", "vat": "3681.99", "gross": "20418.29",
         "invoices": 7, "share_pct": "38.41", "change": "-500.00"},
        {"currency": "SEK", "net": "1234.00"}],
    "invoices": [{"number": "26/1068"}, {"number": "4711"}],
    "notes": ["2 invoices, net 4370.00 EUR, may be counted twice."],
}
DATA = known([json.dumps(RESULT)], "", TODAY)


@pytest.mark.parametrize("text", [
    "Net 16,736.30 EUR", "Netto 16.736,30 EUR", "€16,736.30", "EUR16,736.30", "16.736,30€",
    "**16.736,30** EUR", "| 16736.30 |", "16'736.30 EUR", "16’736.30 EUR", "16 736,30 EUR",
    "16\u00a0736,30 EUR", "16\u202f736,30 €", "16.736 EUR", "16,736 euros", "16,736.3 EUR",
    "Circa 16,7 mila euro", "about 16.7 thousand EUR", "17k EUR", "0,02 milioni di euro",
    "0.02 million EUR", "1.234,00 SEK", "38.41%", "38,4 %", "38%", "**38,41** %",
    "It fell by 500 EUR", "-500,00 EUR", "7 fatture", "Test 3000 S.r.l.", "invoice 26/1068",
    "fattura 4711", "VAT IT00000010000", "4,370.00 EUR may be counted twice",
    "the top 5, over 3 months, in 2026", "1. first\n2. second", "at 14:30", "ISO 9001",
    "from 2026-09-28 to 2026-12-28", "dal 28 settembre al 28 dicembre 2026", "28/09/2026",
    "09/28/2026", "28.12.2026", "September 28, 2026", "28th of September 2026", "Dec 28",
    "nothing at all", "",
])
def test_in_the_data(text):
    assert check(text, DATA).unknown == ()


@pytest.mark.parametrize(("text", "unknown"), [
    ("Net 16,736.31 EUR", "16,736.31"),
    ("16.73630 EUR", "16.73630"),
    ("Net 4,820.00 EUR", "4,820.00"),       # the id of the company
    ("Net 4820 EUR", "4820"),
    ("7 EUR", "7"),                          # the number of invoices
    ("50 EUR", "50"), ("€ 50", "50"), ("2026 EUR", "2026"), ("12%", "12%"),
    ("18k EUR", "18k"), ("16,8 mila euro", "16,8 mila"), ("2 million EUR", "2 million"),
    ("20.418,29 : 3 = 6.806,10", "6.806,10"),
    ("150 invoices", "150"),
    ("from 2026-01-01", "2026-01-01"), ("dal 1 gennaio 2026", "1 gennaio 2026"),
    ("January 1, 2026", "January 1, 2026"), ("on 3 May", "3 May"), ("2026-02-30", "2026-02-30"),
])
def test_not_in_the_data(text, unknown):
    assert check(text, DATA).unknown == (unknown,)


def test_each_is_named_once_and_everything_is_counted():
    found = check("99 EUR, 99 EUR and 16,736.30 EUR since 2020-01-01", DATA)
    assert (found.checked, found.figures, found.dates) == (4, ("99",), ("2020-01-01",))


def test_the_question_may_be_repeated():
    data = known([], "Did we spend more than 5000 since 2024-03-01?", TODAY)
    assert check("Not more than 5,000.00 EUR since 2024-03-01.", data).unknown == ()
    assert check("Today is 2026-12-28", known([], "", TODAY)).unknown == ()


def test_without_results_every_amount_is_unknown():
    assert check("16,736.30 EUR", known([], "", TODAY)).figures == ("16,736.30",)


@pytest.mark.parametrize("text", [
    "- Gross: 96,853.36 EUR\n- 4 invoices", "96,853.36 EUR\n\n4 invoices",
    "96,853.36 EUR - 4 invoices", "Gross in **EUR**\n* 4 invoices"])
def test_the_currency_of_one_figure_is_not_that_of_the_next(text):
    data = known([json.dumps({"gross": "96853.36", "invoices": 4})], "", TODAY)
    assert check(text, data).unknown == ()


@pytest.mark.parametrize("text", ["EUR 4", "EUR -4", "EUR **4**", "**EUR** 4", "€4", "- EUR\t4"])
def test_a_currency_before_a_figure_makes_it_an_amount(text):
    data = known([json.dumps({"gross": "96853.36", "invoices": 4})], "", TODAY)
    assert check(text, data).figures == ("4",)


def test_zero_is_a_figure_like_any_other():
    paid = known([json.dumps({"paid": "0", "outstanding": "7327.32"})], "", TODAY)
    assert check("0.00 EUR paid, 0 EUR, 0,00 €", paid).unknown == ()
    assert check("0.00 EUR paid", known(['{"outstanding": "7327.32"}'], "", TODAY)).unknown == (
        "0.00",)
