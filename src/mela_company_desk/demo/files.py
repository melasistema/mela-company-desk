"""The demo company as the files its systems would write, for the connectors to read.

    mela-company-desk config demo-files [--as-of 2026-12-28]

They are generated on each machine and never committed, so that no invoice is in the repository.
An ERP exports everything it knows as CSV, and the suppliers' invoices of the last three months
are there a second time, as FatturaPA files. That is how it is in a real company, and the two
have to end up as one invoice. Its documents are in `documents.py`.

Two of them cannot be paired without a person, so that there is something to review: the ERP
lacks the VAT number of Pulizie Demo, and has one invoice of Trasporti Demo under the day it was
registered.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from .dataset import Dataset, Row, Value, build

#: Lists what was written, so that a later run replaces those files and no others.
MANIFEST = ".demo-files"
EINVOICE_DAYS = 92
#: The company in ``config.example/company.yaml``.
BUYER = ("Officina Demo S.r.l.", "00000000000")

_NAMESPACE = "http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2"
_CODES: Mapping[str, Mapping[Value, str]] = {
    "status": {"open": "A", "closed": "C"},
    "direction": {"received": "ACQ", "issued": "VEN"},
    "doc_type": {"invoice": "FT", "credit_note": "NC"},
    "method": {"bank transfer": "BB", "set-off": "CO"},
}
#: File → its entity, and its columns with the field each one holds.
EXPORTS: Mapping[str, tuple[str, Mapping[str, str]]] = {
    "anagrafica.csv": ("companies", {
        "codice": "source_id", "ragione_sociale": "name", "piva": "vat_id",
        "codice_fiscale": "tax_id", "iban": "iban", "nazione": "country", "citta": "city",
        "email": "email", "telefono": "phone"}),
    "contatti.csv": ("contacts", {
        "id": "source_id", "azienda": "company", "nome": "name", "email": "email",
        "telefono": "phone", "ruolo": "job_title"}),
    "ordini_acquisto.csv": ("purchase_orders", {
        "id": "source_id", "numero": "number", "fornitore": "company", "data": "order_date",
        "totale": "total_net", "valuta": "currency", "stato": "status"}),
    "ordini_vendita.csv": ("sales_orders", {
        "id": "source_id", "numero": "number", "cliente": "company", "data": "order_date",
        "totale": "total_net", "valuta": "currency", "stato": "status"}),
    "fatture.csv": ("invoices", {
        "id": "source_id", "registro": "direction", "tipo": "doc_type", "numero": "number",
        "soggetto": "company", "data": "invoice_date", "scadenza": "due_date",
        "imponibile": "net", "iva": "vat", "totale": "gross", "valuta": "currency",
        "centro_costo": "cost_center", "ordine": "purchase_order"}),
    "righe_fatture.csv": ("invoice_lines", {
        "fattura": "invoice", "riga": "line_no", "descrizione": "description",
        "quantita": "quantity", "prezzo": "unit_price", "importo": "net",
        "aliquota": "vat_rate", "centro_costo": "cost_center"}),
    "pagamenti.csv": ("payments", {
        "id": "source_id", "fattura": "invoice", "data": "paid_on", "importo": "amount",
        "valuta": "currency", "metodo": "method"}),
}


NO_VAT_ID = "V012"
REGISTERED_LATER = "V004-003"


class NotOurs(Exception):
    """The folder holds files that this generator did not write."""


@dataclass(frozen=True)
class Written:
    files: int
    #: Whether e-invoices of an earlier run are gone. A sync would keep them beside the new ones.
    replaced: bool


def write(folder: Path, as_of: date, documents: Mapping[str, bytes] | None = None) -> Written:
    """Writes ``erp/``, ``einvoices/`` and ``documents/`` into the folder.

    The files of an earlier run are replaced. If there are any others, nothing is written: they
    may be a company's own, and invented invoices must not end up among them.
    """
    data = build(as_of)
    known = in_erp(data)
    files = {f"erp/{name}": _export(known[entity], columns)
             for name, (entity, columns) in EXPORTS.items()}
    files |= {f"einvoices/{name}": xml for name, xml in einvoices(data, as_of).items()}
    files |= {f"documents/{name}": content for name, content in (documents or {}).items()}

    manifest = folder / MANIFEST
    earlier = set(manifest.read_text("utf-8").splitlines()) if manifest.is_file() else set()
    present = {path.relative_to(folder).as_posix()
               for part in ("erp", "einvoices", "documents") for path in (folder / part).rglob("*")
               if not path.is_dir() and not path.name.startswith(".")}
    if others := sorted(present - earlier):
        raise NotOurs(f"{folder} holds files that are not demo files, such as {others[0]}; "
                      "nothing was written")

    replaced = any((folder / name).read_bytes() not in files.values()
                   for name in present if name.startswith("einvoices/"))
    folder.mkdir(parents=True, exist_ok=True)
    # Before the files, so that a run that stops halfway can be repeated.
    _list(manifest, present | set(files))
    for name in present - set(files):
        (folder / name).unlink()
    for name, content in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(content)
    _list(manifest, set(files))
    return Written(len(files), replaced)


def in_erp(data: Dataset) -> Dataset:
    """The data as the ERP has it."""
    def changed(row: Row) -> Row:
        if row["source_id"] == NO_VAT_ID:
            return row | {"vat_id": None}
        if row["source_id"] == REGISTERED_LATER and isinstance(row["invoice_date"], date):
            return row | {"invoice_date": row["invoice_date"] + timedelta(days=4)}
        return row
    return data | {entity: [changed(row) for row in data[entity]]
                   for entity in ("companies", "invoices")}


def _list(manifest: Path, names: set[str]) -> None:
    manifest.write_text("".join(f"{name}\n" for name in sorted(names)), "utf-8")


def _export(rows: list[Row], columns: Mapping[str, str]) -> bytes:
    text = io.StringIO()
    out = csv.writer(text, delimiter=";", lineterminator="\n")
    out.writerow(columns)
    for row in rows:
        out.writerow([_cell(field, row[field]) for field in columns.values()])
    return text.getvalue().encode()


def _cell(field: str, value: Value) -> str:
    if value is None:
        return ""
    if field in _CODES:
        return _CODES[field][value]
    if isinstance(value, date):
        return f"{value:%d/%m/%Y}"
    if isinstance(value, Decimal):
        # 1.234,56
        return f"{value:,}".translate(str.maketrans(",.", ".,"))
    return str(value)


def with_einvoice(data: Dataset, as_of: date) -> list[Row]:
    """The invoices that come through SDI as well: recent ones, from Italian suppliers."""
    italian = {row["source_id"] for row in data["companies"] if row["country"] == "IT"}
    return [row for row in data["invoices"]
            if row["direction"] == "received" and row["company"] in italian
            and str(row["invoice_date"]) >= str(as_of - timedelta(days=EINVOICE_DAYS))]


def einvoices(data: Dataset, as_of: date) -> dict[str, bytes]:
    companies = {row["source_id"]: row for row in data["companies"]}
    orders = {row["source_id"]: row["number"] for row in data["purchase_orders"]}
    files = {}
    for n, invoice in enumerate(with_einvoice(data, as_of), start=1):
        seller = companies[invoice["company"]]
        lines = [row for row in data["invoice_lines"] if row["invoice"] == invoice["source_id"]]
        files[f"{seller['vat_id']}_{n:05}.xml"] = _fatturapa(
            n, invoice, seller, lines, orders.get(invoice["purchase_order"]))
    return files


def _fatturapa(n: int, invoice: Row, seller: Row, lines: list[Row], order: Value) -> bytes:
    ET.register_namespace("p", _NAMESPACE)
    root = ET.Element(f"{{{_NAMESPACE}}}FatturaElettronica", versione="FPR12")
    add = _adder(root)
    vat = str(seller["vat_id"]).removeprefix("IT")

    sent = "FatturaElettronicaHeader/DatiTrasmissione"
    add(f"{sent}/IdTrasmittente/IdPaese", "IT")
    add(f"{sent}/IdTrasmittente/IdCodice", vat)
    add(f"{sent}/ProgressivoInvio", f"{n:05}")
    add(f"{sent}/FormatoTrasmissione", "FPR12")
    add(f"{sent}/CodiceDestinatario", "0000000")
    for party, number, name, city in (
            ("CedentePrestatore", vat, seller["name"], seller["city"]),
            ("CessionarioCommittente", BUYER[1], BUYER[0], "Brescia")):
        path = f"FatturaElettronicaHeader/{party}"
        add(f"{path}/DatiAnagrafici/IdFiscaleIVA/IdPaese", "IT")
        add(f"{path}/DatiAnagrafici/IdFiscaleIVA/IdCodice", number)
        add(f"{path}/DatiAnagrafici/Anagrafica/Denominazione", name)
        if party == "CedentePrestatore":
            add(f"{path}/DatiAnagrafici/RegimeFiscale", "RF01")
        add(f"{path}/Sede/Indirizzo", "Via Demo 1")
        add(f"{path}/Sede/CAP", "00000")
        add(f"{path}/Sede/Comune", city)
        add(f"{path}/Sede/Nazione", "IT")

    general = "FatturaElettronicaBody/DatiGenerali"
    credit = invoice["doc_type"] == "credit_note"
    add(f"{general}/DatiGeneraliDocumento/TipoDocumento", "TD04" if credit else "TD01")
    add(f"{general}/DatiGeneraliDocumento/Divisa", invoice["currency"])
    add(f"{general}/DatiGeneraliDocumento/Data", invoice["invoice_date"])
    add(f"{general}/DatiGeneraliDocumento/Numero", invoice["number"])
    add(f"{general}/DatiGeneraliDocumento/ImportoTotaleDocumento", invoice["gross"])
    if order:
        add(f"{general}/DatiOrdineAcquisto/IdDocumento", order)

    goods = "FatturaElettronicaBody/DatiBeniServizi"
    for line in lines:
        add(f"{goods}/+DettaglioLinee/NumeroLinea", line["line_no"])
        add(f"{goods}/DettaglioLinee/Descrizione", line["description"])
        add(f"{goods}/DettaglioLinee/Quantita", _decimals(line["quantity"], 2))
        add(f"{goods}/DettaglioLinee/PrezzoUnitario", _decimals(line["unit_price"], 4))
        add(f"{goods}/DettaglioLinee/PrezzoTotale", line["net"])
        add(f"{goods}/DettaglioLinee/AliquotaIVA", _decimals(line["vat_rate"], 2))
    add(f"{goods}/DatiRiepilogo/AliquotaIVA", _decimals(lines[0]["vat_rate"], 2))
    add(f"{goods}/DatiRiepilogo/ImponibileImporto", invoice["net"])
    add(f"{goods}/DatiRiepilogo/Imposta", invoice["vat"])

    if invoice["due_date"]:
        payment = "FatturaElettronicaBody/DatiPagamento"
        add(f"{payment}/CondizioniPagamento", "TP02")
        add(f"{payment}/DettaglioPagamento/ModalitaPagamento", "MP05")
        add(f"{payment}/DettaglioPagamento/DataScadenzaPagamento", invoice["due_date"])
        add(f"{payment}/DettaglioPagamento/ImportoPagamento", invoice["gross"])
        add(f"{payment}/DettaglioPagamento/IBAN", seller["iban"])
    ET.indent(root)
    xml: bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return xml + b"\n"


def _adder(root: ET.Element) -> Callable[[str, Value], None]:
    def add(path: str, value: Value) -> None:
        """Sets the text at a path, and makes what is missing. ``+`` starts a new element."""
        element = root
        for tag in path.split("/"):
            found = None if tag.startswith("+") else element.findall(tag)
            element = found[-1] if found else ET.SubElement(element, tag.removeprefix("+"))
        element.text = str(value)
    return add


def _decimals(value: Value, digits: int) -> str:
    return f"{value:.{digits}f}" if isinstance(value, Decimal) else str(value)
