"""The demo company, without a database."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import VALID

from mela_company_desk.cli import main
from mela_company_desk.db.canonical import ENTITIES
from mela_company_desk.demo.dataset import VAT_IDS, build
from mela_company_desk.demo.files import MANIFEST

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


def test_nobody_can_be_real(data):
    for contact in data["contacts"]:
        assert contact["name"].startswith("Demo ")
        assert contact["email"].endswith(".example.com")
    for account in data["accounts"]:
        assert account["owner"].startswith("Demo ")
    for company in data["companies"]:
        assert "Demo" in company["name"].split()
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


# -- the same company as files ------------------------------------------------


def generate(root, *args, code=0):
    assert main(["config", "demo-files", "--dir", str(root), *args]) == code


def contents(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def root(tmp_path):
    (tmp_path / "company.yaml").touch()
    return tmp_path


def test_the_files_of_an_earlier_run_are_replaced(root, capsys):
    generate(root, "--as-of", "2026-12-28")
    assert "48 demo files, up to 2026-12-28" in capsys.readouterr().out
    first = contents(root)
    # A supplier that the demo company had in an earlier version.
    (root / "data/einvoices/old.xml").write_text("old")
    with (root / "data" / MANIFEST).open("a") as f:
        f.write("einvoices/old.xml\n")
    generate(root, "--as-of", "2026-06-01")
    second = contents(root)
    assert second.keys() == first.keys()
    assert all(second[name] != first[name] for name in first if name.endswith(".xml"))
    generate(root, "--as-of", "2026-12-28")
    assert contents(root) == first


@pytest.mark.parametrize("name", ["erp/fatture.csv", "einvoices/2026/real.xml"])
def test_files_of_somebody_else_are_left_alone(root, name, capsys):
    path = root / "data" / name
    path.parent.mkdir(parents=True)
    path.write_text("real")
    before = contents(root)
    generate(root, code=1)
    assert contents(root) == before
    assert f"not demo files, such as {name}" in capsys.readouterr().err

    path.unlink()
    generate(root)
    path.parent.mkdir(exist_ok=True)
    path.write_text("real")
    extra = root / "data/erp/more.csv"
    extra.write_text("real")
    before = contents(root)
    generate(root, code=1)  # also beside files of an earlier run
    assert contents(root) == before


def test_a_run_that_stopped_halfway_can_be_repeated(root):
    generate(root)
    full = contents(root)
    (root / "data/erp/fatture.csv").unlink()
    generate(root)
    assert contents(root) == full
    assert len((root / "data" / MANIFEST).read_text().splitlines()) == 48


def test_it_says_when_the_old_einvoices_have_to_go(root, capsys):
    def hint(day):
        generate(root, "--as-of", day)
        return "sync --all --renew-demo" in capsys.readouterr().out

    assert not hint("2026-12-28")  # the first run
    assert not hint("2026-12-28")
    assert hint("2026-12-29")
    assert not hint("2026-12-29")


def test_the_vat_numbers_of_the_demo(data):
    found = {row["vat_id"] for row in data["companies"]} - {None}
    assert found == VAT_IDS
    for number in found:
        if number.startswith("IT"):
            digits = [int(d) for d in number[2:]]
            total = sum(digits[::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2])
            assert total % 10 != 0, number  # so it can be nobody's


def test_demo_files_need_a_config_folder(tmp_path, capsys):
    generate(tmp_path, code=2)
    assert not list(tmp_path.iterdir())
    assert "company.yaml" in capsys.readouterr().err
