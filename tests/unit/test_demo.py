"""The demo company, without a database."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import VALID

from mela_company_desk.cli import main
from mela_company_desk.db.canonical import ENTITIES
from mela_company_desk.demo.dataset import build

# The day must not matter: a leap day, both ends of a year, every day of a week.
DAYS = [date(2024, 2, 29), date(2026, 1, 1), date(2026, 12, 31),
        *(date(2026, 6, 1) + timedelta(days=n) for n in range(7))]
TYPES = {"text": str, "currency": str, "date": date, "integer": int, "reference": str}


@pytest.fixture(params=DAYS, ids=str)
def as_of(request):
    return request.param


@pytest.fixture
def data(as_of):
    return build(as_of)


def test_the_same_day_gives_the_same_rows(as_of, data):
    assert build(as_of) == data


def test_every_row_fits_the_canonical_model(data):
    assert data.keys() == ENTITIES.keys()
    for entity, rows in data.items():
        keys = {row["source_id"] for row in rows}
        assert rows and len(keys) == len(rows), entity
        for row in rows:
            assert row.keys() == {"source_id", *ENTITIES[entity]}, entity
            for name, field in ENTITIES[entity].items():
                value = row[name]
                if value is None:
                    assert not field.required, (entity, name)
                    continue
                assert isinstance(value, TYPES.get(field.type, Decimal)), (entity, name)
                assert not field.choices or value in field.choices
                if field.entity:
                    assert any(r["source_id"] == value for r in data[field.entity])


def test_the_amounts_add_up(data):
    lines = defaultdict(Decimal)
    for line in data["invoice_lines"]:
        lines[line["invoice"]] += line["net"]
    for invoice in data["invoices"]:
        assert invoice["net"] == lines[invoice["source_id"]] > 0
        assert invoice["gross"] == invoice["net"] + invoice["vat"]


def test_nothing_happens_after_the_reference_day(as_of, data):
    for entity, name in [("purchase_orders", "order_date"), ("sales_orders", "order_date"),
                         ("invoices", "invoice_date"), ("payments", "paid_on")]:
        days = [row[name] for row in data[entity]]
        assert max(days) <= as_of
        assert min(days) < as_of - timedelta(days=600)


def test_an_invoice_number_is_used_once(data):
    seen = [(i["direction"] == "issued" or i["company"], i["number"], i["invoice_date"].year)
            for i in data["invoices"]]
    assert len(set(seen)) == len(seen)


def test_no_identifier_can_be_real(data):
    for company in data["companies"]:
        assert company["email"].endswith(".example.com")
        assert company["iban"] is None or company["iban"][2:4] == "00"
        if company["country"] == "IT":
            digits = [int(d) for d in company["vat_id"][2:]]
            assert len(digits) == 11
            doubled = [sum(divmod(2 * d, 10)) for d in digits[1::2]]
            assert (sum(digits[::2]) + sum(doubled)) % 10 != 0
    vat_ids = [c["vat_id"] for c in data["companies"] if c["vat_id"]]
    assert len(set(vat_ids)) == len(vat_ids)


def test_a_connector_cannot_be_called_demo(folder):
    erp = VALID["connectors/erp.yaml"]
    folder.files["connectors/demo.yaml"] = {**erp, "name": "demo"}
    folder.save("connectors/demo.yaml")
    assert [e for e in folder.errors() if "connectors/demo.yaml" in e and "demo data" in e]


@pytest.mark.parametrize("args", [
    ["--as-of", "yesterday"], ["--replace", "--remove"],
])
def test_wrong_usage(args):
    with pytest.raises(SystemExit) as e:
        main(["db", "seed", *args])
    assert e.value.code == 2


def test_removing_takes_no_day(capsys):
    assert main(["db", "seed", "--remove", "--as-of", "2026-01-01"]) == 2
    assert "--as-of" in capsys.readouterr().err
