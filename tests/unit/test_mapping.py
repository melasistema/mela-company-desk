"""From a source's columns to the canonical fields."""

from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from mela_company_desk.config.connectors import EntityMapping
from mela_company_desk.connectors.base import NotRead
from mela_company_desk.connectors.mapping import CellError, Mapper, join_id

NEEDED = {"company": "c", "direction": {"value": "received"}, "doc_type": {"value": "invoice"},
          "number": "n", "invoice_date": "d", "net": "x", "vat": "x", "gross": "x"}
ROW = {"id": "1", "c": "V1", "n": "7", "d": "2026-01-31", "x": "10.00"}


def mapper(entity="invoices", id="id", skip=None, **fields):
    given = {**(NEEDED if entity == "invoices" else {}), **fields}
    return Mapper(entity, EntityMapping.model_validate(
        {"id": id, "skip": skip or {}, "fields": given}))


def read(field, cell, transform=None):
    source = {"from": "it", **({"transform": transform} if transform else {})}
    return mapper(**{field: source}).row([{**ROW, "it": cell}]).values[field]


@pytest.mark.parametrize(("cell", "transform", "expected"), [
    ("1234.56", None, "1234.56"), (" -12 ", None, "-12.00"), ("-0.00", None, "0.00"),
    ("1.005", {"decimal": "."}, "1.01"), ("840.4975", None, "840.50"),
    ("1.234,56", {"decimal": ","}, "1234.56"), ("1.234", {"decimal": ","}, "1234.00"),
    ("1234,5", {"decimal": ","}, "1234.50"), ("150,00-", {"decimal": ","}, "-150.00"),
    ("-1.150,00", {"decimal": ","}, "-1150.00"), ("1 234,56", {"decimal": ","}, "1234.56"),
    ("1,234,567.8", {"decimal": "."}, "1234567.80"), ("1'234.50", {"decimal": "."}, "1234.50"),
    ("", {"default": "0"}, "0.00"),
    # A spreadsheet's own numbers, with the noise of its arithmetic.
    (Decimal("275.00000000000006"), None, "275.00"), (12, {"decimal": ","}, "12.00"),
    (Decimal("1.234"), None, "1.23"),
])
def test_amounts(cell, transform, expected):
    found = read("net", cell, transform)
    assert found == Decimal(expected) and str(found) == expected


@pytest.mark.parametrize(("cell", "transform", "reason"), [
    ("1.234", None, "thousands or decimals"), ("-1.234", None, "thousands or decimals"),
    ("1,5", None, "`decimal` transform"), ("1.23.4", {"decimal": ","}, "in the form"),
    ("12.34", {"decimal": ","}, "in the form"), ("1e5", None, "not a number"),
    ("NaN", None, "not a number"), ("", None, "is empty"), ("  ", None, "is empty"),
    (True, None, "not a number"), (CellError(), None, "spreadsheet error"),
    ("1" + "0" * 12, None, "too large"), ("-", {"decimal": ","}, "in the form"),
    ("1" * 50, {"decimal": ","}, "in the form"),
])
def test_amounts_that_are_refused(cell, transform, reason):
    with pytest.raises(NotRead, match=reason) as e:
        read("net", cell, transform)
    assert e.value.field == "net" and e.value.source_id == "1"


@pytest.mark.parametrize(("cell", "transform"), [
    ("2026-01-31", None), ("2026-01-31T10:00:00", None), ("2026-01-31 10:00:00.0", None),
    ("31/01/2026", {"date": "%d/%m/%Y"}), (date(2026, 1, 31), {"date": "%d/%m/%Y"}),
    (datetime(2026, 1, 31, 9), None),
])
def test_dates(cell, transform):
    assert read("invoice_date", cell, transform) == date(2026, 1, 31)


@pytest.mark.parametrize(("cell", "transform"), [
    ("31/01/2026", None), ("31/02/2026", {"date": "%d/%m/%Y"}), ("46053", None)])
def test_dates_that_are_refused(cell, transform):
    with pytest.raises(NotRead, match="is not a date"):
        read("invoice_date", cell, transform)


@pytest.mark.parametrize(("field", "cell", "transform", "expected"), [
    ("number", " a1 ", ["trim", "upper"], "A1"), ("number", 1001, None, "1001"),
    ("number", Decimal("1001.0"), None, "1001"), ("number", "0012", None, "0012"),
    ("currency", "eur ", None, "EUR"), ("currency", "", None, None),
    ("currency", "", [{"default": "USD"}], "USD"), ("cost_center", " ", None, None),
    ("doc_type", "NC", {"map": {"NC": "credit_note"}}, "credit_note"),
    ("company", " V9 ", None, "V9"), ("company", Decimal("100.0"), None, "100"),
    ("cost_center", "a\x00b", None, "ab"),
])
def test_text(field, cell, transform, expected):
    assert read(field, cell, transform) == expected


@pytest.mark.parametrize(("field", "cell", "transform", "reason"), [
    ("doc_type", "DRAFT", {"map": {"NC": "credit_note"}}, "`map` lacks"),
    ("doc_type", "FT", None, "one of: invoice, credit_note"),
    ("currency", "euro", None, "three letters"), ("company", "", None, "is empty"),
])
def test_text_that_is_refused_without_repeating_it(field, cell, transform, reason):
    with pytest.raises(NotRead, match=reason) as e:
        read(field, cell, transform)
    assert not cell or cell not in e.value.reason


def test_ids_of_several_columns():
    m = mapper(id=["c", "n"], company={"from": ["c", "n"]})
    row = m.row([ROW])
    assert row.source_id == row.values["company"] == "V1|7"
    assert join_id(["a|b", "c"]) != join_id(["a", "b|c"])
    with pytest.raises(NotRead, match="one of its columns is empty"):
        m.source_id({**ROW, "n": ""})
    with pytest.raises(NotRead, match="its id is empty"):
        mapper().source_id({**ROW, "id": " "})


def test_skip():
    m = mapper(skip={"s": ["VOID", "DRAFT"]})
    assert m.skips({**ROW, "s": " VOID "}) and not m.skips({**ROW, "s": "POSTED"})


def test_sum():
    m = mapper(net={"sum": "l", "transform": {"decimal": ","}})
    assert m.sums and m.columns == ["id", "c", "n", "d", "l", "x"]
    rows = [{**ROW, "l": "1.250,00"}, {**ROW, "l": "0,50"}, {**ROW, "l": "-50,00"}]
    row = m.row(rows)
    assert (row.values["net"], row.values["gross"]) == (Decimal("1200.50"), Decimal("10.00"))
    with pytest.raises(NotRead, match="disagree") as e:
        m.row([rows[0], {**rows[1], "x": "11.00"}])
    assert "sum" not in e.value.reason
    with pytest.raises(NotRead, match="not a number"):
        m.row([rows[0], {**rows[1], "l": "?"}])


def test_rows_that_should_have_been_added_up():
    with pytest.raises(NotRead, match="disagree.*add its amounts up with `sum`"):
        mapper().row([ROW, {**ROW, "x": "11.00"}])
    assert mapper().row([ROW, ROW]).values["net"] == Decimal("10.00")


@pytest.mark.parametrize(("cell", "transform", "expected"), [
    # 1 February in Rome, as a program in UTC writes it, and half an hour earlier.
    ("2026-01-31T23:00:00Z", None, "2026-02-01"), ("2026-01-31T22:30:00.000Z", None, "2026-01-31"),
    ("2026-06-30 22:00:00+00:00", None, "2026-07-01"),
    ("2026-01-31T23:00:00+0000", {"date": "%Y-%m-%dT%H:%M:%S%z"}, "2026-02-01"),
    # Midnight was written for a day, wherever it was.
    ("2026-02-01T00:00:00Z", None, "2026-02-01"), ("2026-02-01T00:00:00-08:00", None, "2026-02-01"),
    # Without a zone, the day is the one that is there.
    ("2026-01-31T23:00:00", None, "2026-01-31"), ("2026-01-31 23:59", None, "2026-01-31"),
    (datetime(2026, 1, 31, 23, tzinfo=UTC), None, "2026-02-01"),
    (datetime(2026, 1, 31, 23), None, "2026-01-31"),
])
def test_a_day_in_another_time_zone(cell, transform, expected):
    source = {"from": "it", **({"transform": transform} if transform else {})}
    reader = Mapper("invoices", EntityMapping.model_validate(
        {"id": "id", "fields": {**NEEDED, "invoice_date": source}}), ZoneInfo("Europe/Rome"))
    assert str(reader.row([{**ROW, "it": cell}]).values["invoice_date"]) == expected
