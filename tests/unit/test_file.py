"""``kind: file``: from files in a folder to rows."""

import os
from datetime import date, datetime
from decimal import Decimal

import openpyxl
import pytest
import yaml
from pydantic import TypeAdapter

from mela_company_desk.config.company import Company
from mela_company_desk.config.connectors import Connector
from mela_company_desk.config.init import STARTERS
from mela_company_desk.connectors.base import NotRead, Setting, SourceError
from mela_company_desk.connectors.registry import connector

COMPANY = Company.model_validate({
    "name": "Test Co", "country": "IT", "vat_id": "IT00000000000", "currency": "EUR",
    "timezone": "Europe/Rome", "languages": ["en"]})
ORDERS = {"file": "o*", "id": "id", "fields": {
    "company": "supplier", "order_date": "day", "total_net": "total"}}


def make(folder, entities=None, **settings):
    data = {"name": "erp", "kind": "file", "format": "csv", "path": ".",
            "entities": entities or {"purchase_orders": ORDERS}, **settings}
    return connector(TypeAdapter(Connector).validate_python(data), Setting(COMPANY, folder))


def run(source):
    rows, refused = [], []
    for record in source.extract({}):
        try:
            rows += source.map(record)
        except NotRead as e:
            refused.append((record.entity, record.origin, e.field, e.reason, e.skipped))
    return rows, refused


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
@pytest.mark.parametrize(("encoding", "written"), [
    ("utf-8", "utf-8"), ("utf-8", "utf-8-sig"), ("utf-16", "utf-16"), ("cp1252", "cp1252"),
    ("latin-1", "latin-1")])
def test_csv(tmp_path, delimiter, encoding, written):
    lines = [["id", "supplier", "day", "total", "note"],
             ["1", '"Società\nGrün"', "2026-01-02", "10.50", ""], [], ["2", "V2", "2026-01-03", "7",
                                                                      "x"]]
    text = "\r\n".join(delimiter.join(cells) for cells in lines)
    (tmp_path / "o.csv").write_bytes(text.encode(written))
    rows, refused = run(make(tmp_path, delimiter=delimiter, encoding=encoding))
    assert refused == []
    assert [(r.source_id, dict(r.values)) for r in rows] == [
        ("1", {"company": "Società\nGrün", "order_date": date(2026, 1, 2),
               "total_net": Decimal("10.50")}),
        ("2", {"company": "V2", "order_date": date(2026, 1, 3), "total_net": Decimal("7.00")})]


def xlsx(path, *rows, title="Sheet"):
    book = openpyxl.Workbook()
    book.active.title = title
    for row in rows:
        book.active.append(row)
    book.create_sheet("Other").append(["nothing"])
    book.save(path)


def test_xlsx(tmp_path):
    xlsx(tmp_path / "o.xlsx", ["id", "supplier", "day", "total", None],
         [1001, "V1", datetime(2026, 1, 2), 0.1 + 0.2], [None], ["1002", 7, "2026-01-03", 5],
         ["1003", "V1", datetime(2026, 1, 2), "#REF!"], title="Ordini")
    rows, refused = run(make(tmp_path, format="xlsx"))
    assert [(r.source_id, *r.values.values()) for r in rows] == [
        ("1001", "V1", date(2026, 1, 2), Decimal("0.30")),
        ("1002", "7", date(2026, 1, 3), Decimal("5.00"))]
    assert refused == [("purchase_orders", "o.xlsx:5", "total_net",
                        "the cell holds a spreadsheet error", False)]
    with pytest.raises(SourceError, match='no sheet "Ordin"; did you mean "Ordini"'):
        run(make(tmp_path, {"purchase_orders": {**ORDERS, "sheet": "Ordin"}}, format="xlsx"))
    (tmp_path / "o.xlsx").write_text("not a spreadsheet")
    with pytest.raises(SourceError, match="not a readable XLSX"):
        run(make(tmp_path, format="xlsx"))


HEADER = "id,supplier,day,total\n"


@pytest.mark.parametrize(("files", "message"), [
    ({}, "no file in . matches o*"),
    ({"o.csv": ""}, 'o.csv has no column "id"'),
    ({"o.csv": HEADER}, "purchase_orders: no rows in o.csv"),
    ({"o.csv": "id,suplier,day,total\n1,2,3,4"}, 'no column "supplier"; did you mean "suplier"'),
    ({"o.csv": HEADER.replace(",", ";")}, "`delimiter` may be another one"),
    ({"o.csv": "id,supplier,day,day,total\n"}, 'more than one column "day"'),
    ({"o.csv": HEADER + '1,"V1,2026-01-01,5\n2,V2,2026-01-01,6\n'}, "line 2: not valid CSV"),
    ({"o.csv": HEADER.encode() + b"1,\xff,2026-01-01,5\n"}, "not utf-8 text"),
    # A file that cannot be used is never passed over because another one can.
    ({"o1.csv": HEADER + "1,V1,2026-01-01,5\n", "o2.csv": "x\n"}, "o2.csv has no column"),
])
def test_a_source_that_cannot_be_read(tmp_path, files, message):
    for name, text in files.items():
        (tmp_path / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    with pytest.raises(SourceError) as e:
        run(make(tmp_path))
    assert message in str(e.value)


def test_a_missing_folder(tmp_path):
    with pytest.raises(SourceError, match="the folder nope does not exist"):
        make(tmp_path, path="nope").discover()


def test_a_bad_row_is_named_and_the_others_are_read(tmp_path):
    (tmp_path / "o.csv").write_text(
        HEADER + "1,V1,2026-01-01,5\n2,V1,2026-01-01,12.x\n3,V1\n,V1,2026-01-01,5\n")
    (tmp_path / "~$o.csv").write_text("a lock file")
    rows, refused = run(make(tmp_path))
    assert [r.source_id for r in rows] == ["1"]
    assert [r[1:3] for r in refused] == [("o.csv:3", "total_net"), ("o.csv:4", ""),
                                         ("o.csv:5", "id")]
    assert refused[1][3] == "the row has 2 values for 4 columns"
    assert not any("12.x" in r[3] for r in refused)


# -- a vendor invoice export: no vendor file, negative credit memos, a status -----------------

VENDOR = """invoice_id,vendor_code,vendor_name,invoice_date,due_date,currency,net_amount,tax_rate,\
tax_amount,gross_amount,cost_center,status
INV-1,V-1,"Test Supply GmbH",2026-12-03,2027-01-02,EUR,1250.00,0.22,275.00,1525.00,CC-1,POSTED
INV-2,V-2,"Test Logistics S.r.l.",2026-12-10,2027-01-09,EUR,840.50,0.22,184.91,1025.41,CC-2,PENDING
INV-3,V-1,"Test Supply GmbH",2026-12-18,2027-01-17,EUR,-150.00,0.22,-33.00,-183.00,CC-1,CREDIT_MEMO
INV-4,V-2,"Test Logistics S.r.l.",2026-12-19,2027-01-17,EUR,10.00,0.22,2.20,12.20,CC-2,VOID
INV-5,V-2,"Test Logistics S.r.l.",2026-12-20,2027-01-17,EUR,10.00,0.22,2.20,12.20,CC-2,ON_HOLD
"""
VENDOR_ENTITIES = {
    "companies": {"file": "i.csv", "id": "vendor_code", "fields": {"name": "vendor_name"}},
    "invoices": {"file": "i.csv", "id": "invoice_id", "skip": {"status": ["VOID"]}, "fields": {
        "company": "vendor_code", "direction": {"value": "received"},
        "doc_type": {"from": "status", "transform": {"map": {
            "POSTED": "invoice", "PENDING": "invoice", "CREDIT_MEMO": "credit_note"}}},
        "number": "invoice_id", "invoice_date": "invoice_date", "due_date": "due_date",
        "net": "net_amount", "vat": "tax_amount", "gross": "gross_amount",
        "currency": "currency", "cost_center": "cost_center"}},
}


def test_vendor_invoice_export(tmp_path):
    (tmp_path / "i.csv").write_text(VENDOR)
    rows, refused = run(make(tmp_path, VENDOR_ENTITIES))
    assert {r.source_id: r.values["name"] for r in rows if r.entity == "companies"} == {
        "V-1": "Test Supply GmbH", "V-2": "Test Logistics S.r.l."}
    invoices = {r.source_id: r.values for r in rows if r.entity == "invoices"}
    assert list(invoices) == ["INV-1", "INV-2", "INV-3"]
    assert invoices["INV-3"]["doc_type"] == "credit_note"
    assert [(r[1], r[2], r[4]) for r in refused] == [
        ("i.csv:5", "", True), ("i.csv:6", "doc_type", False)]


# -- a flat FatturaPA export: one row per line --------------------------------

FLAT = """formato,tipo_doc,numero,data,regime_fiscale,cedente_piva,cliente_piva,\
codice_destinatario,pec_destinatario,linea,descrizione,qta,prezzo_unit,imponibile,aliquota_iva,natura_iva,imposta,\
totale_doc,modalita_pag,scadenza,iban
FPR12,TD01,1/26,2026-12-01,RF01,IT00000000000,IT00000000001,X,,1,"Bolt",100.00,12.50,1250.00,22.00,,\
275.00,1647.00,MP05,2027-01-27,IT00X
FPR12,TD01,1/26,2026-12-01,RF01,IT00000000000,IT00000000001,X,,2,"Nut",10.00,10.00,100.00,22.00,,\
22.00,1647.00,MP05,2027-01-27,IT00X
FPR12,TD01,2/26,2026-12-02,RF19,IT00000000000,IT00000000002,0,a@example.com,1,"Advice",1.00,800.00,\
800.00,0.00,N2.2,0.00,800.00,MP05,2027-01-27,IT00X
FPR12,TD04,3/26,2026-12-03,RF01,IT00000000000,IT00000000001,X,,1,"Bolt",1.00,12.50,12.50,22.00,,\
2.75,15.25,MP05,,IT00X
FPR12,TD01,4/26,2026-12-04,RF01,IT00000000000,IT00000000001,X,,1,"Bolt",1.00,12.50,12.50,22.00,,\
2.75,30.50,MP05,,IT00X
FPR12,TD01,4/26,2026-12-04,RF01,IT00000000000,IT00000000001,X,,2,"Bolt",1.00,12.50,oops,22.00,,\
2.75,30.50,MP05,,IT00X
FPR12,TD17,5/26,2026-12-05,RF01,IT00000000000,IT00000000001,X,,1,"Bolt",1.00,12.50,12.50,22.00,,\
2.75,15.25,MP05,,IT00X
"""


def flat(folder, text=FLAT):
    (folder / "fatture.csv").write_text(text)
    path = STARTERS / "system" / "fatturapa-csv" / "connectors" / "fatture.yaml"
    settings = {**yaml.safe_load(path.read_text()), "path": "."}
    return connector(TypeAdapter(Connector).validate_python(settings), Setting(COMPANY, folder))


def test_the_flat_fatturapa_starter(tmp_path):
    rows, refused = run(flat(tmp_path))
    invoices = {r.values["number"]: r.values for r in rows if r.entity == "invoices"}
    assert {n: (str(v["net"]), str(v["vat"]), str(v["gross"]), v["doc_type"])
            for n, v in invoices.items()} == {
        "1/26": ("1350.00", "297.00", "1647.00", "invoice"),
        "2/26": ("800.00", "0.00", "800.00", "invoice"),
        "3/26": ("12.50", "2.75", "15.25", "credit_note")}
    lines = [r for r in rows if r.entity == "invoice_lines"]
    ids = {r.source_id for r in rows if r.entity == "invoices"}
    assert lines[0].values["invoice"] in ids and lines[1].source_id.endswith("|2")
    assert [(r[0], r[1], r[2]) for r in refused if not r[4]] == [
        ("invoices", "fatture.csv:6", "net"), ("invoice_lines", "fatture.csv:7", "net")]
    assert sum(r[4] for r in refused) == 2


def test_a_row_of_no_known_invoice_stops_a_file_that_is_added_up(tmp_path):
    with pytest.raises(SourceError, match="fatture.csv:9.*totals of invoices cannot be added up"):
        run(flat(tmp_path, FLAT + "FPR12,TD01,1/26\n"))


def test_newer_files_rank_higher(tmp_path):
    for name, age in (("o1.csv", 100), ("o2.csv", 200)):
        (tmp_path / name).write_text(HEADER + "1,V1,2026-01-01,5\n")
        os.utime(tmp_path / name, (1e9 - age, 1e9 - age))
    rows, _ = run(make(tmp_path))
    assert rows[0].rank > rows[1].rank
