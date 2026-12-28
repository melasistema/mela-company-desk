"""``kind: einvoice``: from XML files to rows. Every invoice here is invented."""

import base64
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import TypeAdapter
from test_file import COMPANY, flat, run

from mela_company_desk.config.company import Company
from mela_company_desk.config.connectors import Connector
from mela_company_desk.connectors.base import NotRead, Setting, SourceError
from mela_company_desk.connectors.einvoice import _MAX_FILE
from mela_company_desk.connectors.einvoice.p7m import unwrap
from mela_company_desk.connectors.registry import connector

FIXTURES = Path(__file__).parents[1] / "fixtures"
US = "<IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>00000000000</IdCodice></IdFiscaleIVA>"
US_BY_TAX_CODE = "<CodiceFiscale>00000000000</CodiceFiscale>"
THEM = "<IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>00000000001</IdCodice></IdFiscaleIVA>"
LINE = ("<DettaglioLinee><NumeroLinea>1</NumeroLinea><Descrizione>Bolt</Descrizione>"
        "<Quantita>100.00</Quantita><PrezzoUnitario>12.50</PrezzoUnitario>"
        "<PrezzoTotale>1250.00</PrezzoTotale><AliquotaIVA>22.00</AliquotaIVA></DettaglioLinee>")
TWO_DUES = ("<DettaglioPagamento><DataScadenzaPagamento>2027-01-31</DataScadenzaPagamento>"
            "<IBAN>IT00 X000 0000 0000 0000 0000 001</IBAN></DettaglioPagamento>"
            "<DettaglioPagamento><DataScadenzaPagamento>2027-02-28</DataScadenzaPagamento>"
            "</DettaglioPagamento>")


def body(kind="TD01", number="1/26", day="2026-12-01", total="1525.00", net="1250.00",
         vat="275.00", lines=LINE, orders=("OA-1",), payments=TWO_DUES):
    total = f"<ImportoTotaleDocumento>{total}</ImportoTotaleDocumento>" if total else ""
    orders = "".join(f"<DatiOrdineAcquisto><IdDocumento>{o}</IdDocumento></DatiOrdineAcquisto>"
                     for o in orders)
    return f"""<FatturaElettronicaBody><DatiGenerali><DatiGeneraliDocumento>
      <TipoDocumento>{kind}</TipoDocumento><Divisa>EUR</Divisa><Data>{day}</Data>
      <Numero>{number}</Numero>{total}</DatiGeneraliDocumento>{orders}</DatiGenerali>
      <DatiBeniServizi>{lines}<DatiRiepilogo><AliquotaIVA>22.00</AliquotaIVA>
      <ImponibileImporto>{net}</ImponibileImporto><Imposta>{vat}</Imposta></DatiRiepilogo>
      </DatiBeniServizi><DatiPagamento>{payments}</DatiPagamento></FatturaElettronicaBody>"""


def fattura(*bodies, seller=THEM, buyer=US, root="p:FatturaElettronica",
            who="<Denominazione>Test Supply S.r.l.</Denominazione>"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<{root} versione="FPR12" xmlns:p="urn:x"><FatturaElettronicaHeader>
<CedentePrestatore><DatiAnagrafici>{seller}<Anagrafica>{who}</Anagrafica></DatiAnagrafici>
<Sede><Comune>Laives</Comune><Nazione>IT</Nazione></Sede></CedentePrestatore>
<CessionarioCommittente><DatiAnagrafici>{buyer}<Anagrafica>
<Denominazione>Test Buyer S.r.l.</Denominazione></Anagrafica></DatiAnagrafici>
<Sede><Comune>Bolzano</Comune><Nazione>IT</Nazione></Sede></CessionarioCommittente>
</FatturaElettronicaHeader>{"".join(bodies or [body()])}</{root}>"""


def make(folder, files, company=COMPANY, **settings):
    for name, content in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(content if isinstance(content, bytes) else content.encode())
    data = {"name": "sdi", "kind": "einvoice", "format": "fatturapa", "path": ".",
            "direction": "received", **settings}
    return connector(TypeAdapter(Connector).validate_python(data), Setting(company, folder))


def one(folder, xml, **settings):
    """The rows of a single invoice, by entity, or the reason it was not read."""
    source = make(folder, {"a.xml": xml}, **settings)
    (record,) = source.extract({})
    rows = source.map(record)
    return {entity: [r for r in rows if r.entity == entity] for entity in source.entities}


def test_fatturapa(tmp_path):
    rows = one(tmp_path, fattura())
    (company,), (invoice,), (line,) = rows.values()
    assert company.source_id == "IT00000000001"
    assert dict(company.values) == {
        "name": "Test Supply S.r.l.", "vat_id": "IT00000000001", "tax_id": None,
        "iban": "IT00X0000000000000000000001", "country": "IT", "city": "Laives",
        "email": None, "phone": None}
    assert invoice.source_id == "IT00000000001|1/26|2026-12-01"
    assert dict(invoice.values) == {
        "company": "IT00000000001", "direction": "received", "doc_type": "invoice",
        "number": "1/26", "invoice_date": date(2026, 12, 1), "due_date": date(2027, 2, 28),
        "net": Decimal("1250.00"), "vat": Decimal("275.00"), "gross": Decimal("1525.00"),
        "currency": "EUR", "cost_center": None, "purchase_order": "OA-1"}
    assert dict(line.values) == {
        "invoice": invoice.source_id, "line_no": 1, "description": "Bolt",
        "quantity": Decimal("100.000"), "unit_price": Decimal("12.5000"),
        "net": Decimal("1250.00"), "vat_rate": Decimal("22.00"), "cost_center": None}


def test_the_same_invoice_as_xml_and_as_a_flat_row(tmp_path):
    header = ("tipo_doc,numero,data,cedente_piva,cliente_piva,linea,descrizione,qta,prezzo_unit,"
              "imponibile,aliquota_iva,imposta,totale_doc,scadenza\n")
    row = ("TD01,1/26,2026-12-01,IT00000000000,IT00000000001,1,Bolt,100.00,12.50,1250.00,22.00,"
           "275.00,1525.00,2027-02-28\n")
    csv_rows = {r.entity: r for r in run(flat(tmp_path, header + row))[0]}
    xml_rows = one(tmp_path / "x", fattura(body(orders=()), seller=US, buyer=THEM),
                   direction="issued")
    for entity in ("invoices", "invoice_lines"):
        (xml,) = xml_rows[entity]
        # The file has no currency column: it is the company's own.
        known = {k: v for k, v in xml.values.items() if v is not None and k != "currency"}
        assert (csv_rows[entity].source_id, csv_rows[entity].values) == (xml.source_id, known)
    assert xml_rows["companies"][0].source_id == csv_rows["companies"].source_id
    assert xml_rows["companies"][0].values["iban"] is None  # it would be our own


@pytest.mark.parametrize(("given", "expected"), [
    ({"total": ""}, {"gross": Decimal("1525.00")}),
    ({"total": "1527.00"}, {"gross": Decimal("1527.00")}),  # with stamp duty
    ({"kind": "TD04"}, {"doc_type": "credit_note"}),
    ({"kind": "TD24"}, {"doc_type": "invoice"}),
    ({"orders": ("1", "2")}, {"purchase_order": None}),
    ({"orders": ("1", "1")}, {"purchase_order": "1"}),
    ({"payments": ""}, {"due_date": None}),
    ({"payments": "<DettaglioPagamento><DataRiferimentoTerminiPagamento>2026-12-01"
                  "</DataRiferimentoTerminiPagamento><GiorniTerminiPagamento>30"
                  "</GiorniTerminiPagamento></DettaglioPagamento>"},
     {"due_date": date(2026, 12, 31)}),
    ({"net": "800.00", "vat": "0.00", "total": "800.00"}, {"vat": Decimal("0.00")}),
])
def test_what_an_invoice_can_look_like(tmp_path, given, expected):
    (invoice,) = one(tmp_path, fattura(body(**given)))["invoices"]
    assert {name: invoice.values[name] for name in expected} == expected


@pytest.mark.parametrize(("xml", "reason", "skipped"), [
    (fattura(body(kind="TD17")), "TD17 is left out", True),
    (fattura(root="p:FatturaElettronicaSemplificata"), "simplified", True),
    ("<RicevutaConsegna/>", "not a FatturaPA invoice", True),
    (fattura(body(kind="TD99")), "does not know", False),
    (fattura(body(net="12,5")), "is not a number", False),
    (fattura(body(day="2026-13-01")), "is not a date", False),
    (fattura(body(number="")), "is missing", False),
    (fattura(buyer=THEM), "the buyer is not the company", False),
    (fattura(seller=""), "neither a VAT number nor a tax code", False),
    (fattura(who=""), "has no name", False),
    ("<a>", "not valid XML", False),
    ('<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>', "DTD or entities", False),
    ('<!DOCTYPE a SYSTEM "http://example.com/x.dtd"><a/>', "DTD or entities", False),
])
def test_what_is_not_read(tmp_path, xml, reason, skipped):
    source = make(tmp_path, {"a.xml": xml, "b.xml": fattura()})
    rows, refused = run(source)
    assert len(rows) == 3
    ((_, origin, _, why, left_out),) = refused
    assert origin == "a.xml" and reason in why and left_out is skipped


def test_types_left_out_can_be_included(tmp_path):
    rows = one(tmp_path, fattura(body(kind="TD17")), include_types=["TD17"])
    assert rows["invoices"][0].values["doc_type"] == "invoice"


@pytest.mark.parametrize(("ours", "buyer"), [
    ({"vat_id": "IT00000000000"}, US_BY_TAX_CODE), ({"vat_id": "00000000000"}, US),
    ({"vat_id": "IT99999999999", "tax_id": "00000000000"}, US_BY_TAX_CODE),
    ({}, THEM),  # nothing to compare with: config check warns about it
])
def test_the_company_is_known_by_either_number(tmp_path, ours, buyer):
    company = Company.model_validate({
        "name": "T", "country": "IT", "currency": "EUR", "timezone": "Europe/Rome", **ours})
    assert one(tmp_path, fattura(buyer=buyer), company=company)["invoices"]


def test_several_invoices_in_a_file_and_one_of_them_bad(tmp_path):
    xml = fattura(body(), body(number="2/26", net="?"), body(number="3/26"))
    rows, refused = run(make(tmp_path, {"sub/lot.XML": xml, ".hidden/x.xml": "<a>"}))
    assert [r.values["number"] for r in rows if r.entity == "invoices"] == ["1/26", "3/26"]
    assert [r[1] for r in refused] == ["sub/lot.XML"]


@pytest.mark.parametrize("files", [{}, {"a.pdf": "x"}, {"a.xml": "<RicevutaConsegna/>"}])
def test_a_folder_without_invoices_is_an_error(tmp_path, files):
    with pytest.raises(SourceError, match="no "):
        run(make(tmp_path, files))


def test_an_oversized_file(tmp_path):
    source = make(tmp_path, {"b.xml": fattura()})
    with (tmp_path / "a.xml").open("wb") as f:
        f.truncate(_MAX_FILE + 1)
    assert [r[3] for r in run(source)[1]] == ["is too large for an e-invoice"]


# -- signed files -------------------------------------------------------------

SIGNED = b'<?xml version="1.0"?>\n<Signed>in four forms</Signed>\n'


@pytest.mark.parametrize("name", ["der", "ber", "double"])
@pytest.mark.parametrize("wrap", [
    lambda b: b, base64.encodebytes,
    lambda b: b"-----BEGIN PKCS7-----\n" + base64.encodebytes(b) + b"-----END PKCS7-----\n"])
def test_p7m(name, wrap):
    assert unwrap(wrap((FIXTURES / f"{name}.p7m").read_bytes())) == SIGNED


def test_a_p7m_that_is_not_signed_after_all():
    assert unwrap(b"\xef\xbb\xbf" + SIGNED).endswith(SIGNED)


@pytest.mark.parametrize("data", [
    b"", b"junk", b"\x30\x82junk", (FIXTURES / "detached.p7m").read_bytes(),
    (FIXTURES / "der.p7m").read_bytes()[:200]])
def test_a_broken_p7m(data):
    with pytest.raises(NotRead, match="not a readable .p7m"):
        unwrap(data)


# -- UBL ----------------------------------------------------------------------


def party(number, name):
    return f"""<cac:Party><cac:PostalAddress><cbc:CityName>Ulm</cbc:CityName>
      <cac:Country><cbc:IdentificationCode>DE</cbc:IdentificationCode></cac:Country>
      </cac:PostalAddress><cac:PartyTaxScheme><cbc:CompanyID>{number}</cbc:CompanyID>
      <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme></cac:PartyTaxScheme>
      <cac:PartyLegalEntity><cbc:RegistrationName>{name}</cbc:RegistrationName>
      </cac:PartyLegalEntity></cac:Party>"""


def ubl(root="Invoice", code="<cbc:InvoiceTypeCode>380</cbc:InvoiceTypeCode>", tax="", due=True):
    count = "InvoicedQuantity" if root == "Invoice" else "CreditedQuantity"
    return f"""<{root} xmlns="urn:oasis:names:specification:ubl:schema:xsd:{root}-2"
      xmlns:cac="urn:cac" xmlns:cbc="urn:cbc"><cbc:ID>R-7</cbc:ID>
      <cbc:IssueDate>2026-12-01</cbc:IssueDate>
      {"<cbc:DueDate>2026-12-31</cbc:DueDate>" if due else ""}{code}
      <cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode>
      <cbc:AccountingCost>CC-1</cbc:AccountingCost>
      <cac:OrderReference><cbc:ID>OA-9</cbc:ID></cac:OrderReference>
      <cac:AccountingSupplierParty>{party("DE000000001", "Test GmbH")}</cac:AccountingSupplierParty>
      <cac:AccountingCustomerParty>{party("IT00000000000", "Us")}</cac:AccountingCustomerParty>
      <cac:PaymentMeans><cbc:PaymentDueDate>2027-01-15</cbc:PaymentDueDate>
      <cac:PayeeFinancialAccount><cbc:ID>DE00000000000000000001</cbc:ID>
      </cac:PayeeFinancialAccount></cac:PaymentMeans>
      <cac:TaxTotal><cbc:TaxAmount currencyID="EUR">19.00</cbc:TaxAmount></cac:TaxTotal>{tax}
      <cac:LegalMonetaryTotal><cbc:TaxExclusiveAmount>100.00</cbc:TaxExclusiveAmount>
      <cbc:TaxInclusiveAmount>119.00</cbc:TaxInclusiveAmount>
      <cbc:PayableAmount>19.00</cbc:PayableAmount></cac:LegalMonetaryTotal>
      <cac:{root}Line><cbc:ID>A1</cbc:ID><cbc:{count}>200</cbc:{count}>
      <cbc:LineExtensionAmount>100.00</cbc:LineExtensionAmount><cac:Item><cbc:Name>Nut</cbc:Name>
      <cac:ClassifiedTaxCategory><cbc:Percent>19</cbc:Percent></cac:ClassifiedTaxCategory>
      </cac:Item><cac:Price><cbc:PriceAmount>50.00</cbc:PriceAmount>
      <cbc:BaseQuantity>100</cbc:BaseQuantity></cac:Price></cac:{root}Line></{root}>"""


OTHER_CURRENCY = ('<cac:TaxTotal><cbc:TaxAmount currencyID="PLN">80.00</cbc:TaxAmount>'
                  '</cac:TaxTotal>')


@pytest.mark.parametrize("format", ["peppol_ubl", "xrechnung"])
def test_ubl(tmp_path, format):
    (company,), (invoice,), (line,) = one(
        tmp_path, ubl(tax=OTHER_CURRENCY), format=format).values()
    assert (company.source_id, company.values["name"], company.values["iban"]) == (
        "DE000000001", "Test GmbH", "DE00000000000000000001")
    assert dict(invoice.values) == {
        "company": "DE000000001", "direction": "received", "doc_type": "invoice",
        "number": "R-7", "invoice_date": date(2026, 12, 1), "due_date": date(2026, 12, 31),
        "net": Decimal("100.00"), "vat": Decimal("19.00"), "gross": Decimal("119.00"),
        "currency": "EUR", "cost_center": "CC-1", "purchase_order": "OA-9"}
    assert (line.values["line_no"], line.values["quantity"], line.values["unit_price"]) == (
        1, Decimal("200.000"), Decimal("0.5000"))


@pytest.mark.parametrize("xml", [
    ubl("CreditNote", "<cbc:CreditNoteTypeCode>381</cbc:CreditNoteTypeCode>", due=False),
    ubl(code="<cbc:InvoiceTypeCode>381</cbc:InvoiceTypeCode>", due=False)])
def test_ubl_credit_notes(tmp_path, xml):
    rows = one(tmp_path, xml, format="peppol_ubl")
    assert rows["invoices"][0].values["doc_type"] == "credit_note"
    assert rows["invoices"][0].values["due_date"] == date(2027, 1, 15)
    assert rows["invoice_lines"][0].values["quantity"] == Decimal("200.000")


def test_the_cii_form_is_named(tmp_path):
    source = make(tmp_path, {"a.xml": "<CrossIndustryInvoice/>"}, format="xrechnung")
    assert "CII" in run(source)[1][0][3]


def test_zugferd_is_not_read_yet(tmp_path):
    with pytest.raises(SourceError, match="zugferd yet"):
        make(tmp_path, {}, format="zugferd")
