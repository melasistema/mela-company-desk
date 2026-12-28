"""FatturaPA, the Italian format that goes through SDI."""

from __future__ import annotations

from collections.abc import Collection, Iterator
from datetime import date, timedelta
from decimal import Decimal
from xml.etree.ElementTree import Element

from ..base import NotRead, Value
from .document import Document, Party, amount, day, iban, required, tax_number, text, value

INVOICES = frozenset({"TD01", "TD02", "TD03", "TD05", "TD06", "TD24", "TD25", "TD26"})
CREDIT_NOTES = frozenset({"TD04"})
#: Integrations and self-invoices for the reverse charge, the VAT warehouse and similar. They
#: repeat an invoice the company already has, so they would count twice.
LEFT_OUT = frozenset({"TD16", "TD17", "TD18", "TD19", "TD20", "TD21", "TD22", "TD23",
                      "TD27", "TD28", "TD29"})


class FatturaPA:
    suffixes = (".xml", ".p7m")

    def __init__(self, include_types: Collection[str] = ()) -> None:
        self._invoices = INVOICES | set(include_types)

    def documents(self, root: Element) -> Iterator[Document | NotRead]:
        if root.tag == "FatturaElettronicaSemplificata":
            yield NotRead("simplified invoices (TD07 to TD09) are not read", skipped=True)
            return
        if root.tag != "FatturaElettronica":
            yield NotRead("not a FatturaPA invoice, such as an SDI receipt", skipped=True)
            return
        header = root.find("FatturaElettronicaHeader")
        bodies = root.findall("FatturaElettronicaBody")
        if not bodies:
            yield NotRead("holds no invoice")
        for body in bodies:  # one file can hold several
            try:
                yield self._document(header, body)
            except NotRead as e:
                yield e

    def _document(self, header: Element | None, body: Element) -> Document:
        general = body.find("DatiGenerali/DatiGeneraliDocumento")
        kind = required(general, "TipoDocumento", "doc_type")
        if kind in LEFT_OUT and kind not in self._invoices:
            raise NotRead(f"document type {kind} is left out; `include_types` reads it",
                          skipped=True)
        if kind not in self._invoices | CREDIT_NOTES:
            raise NotRead("a document type this version does not know", "doc_type")

        summary = body.findall("DatiBeniServizi/DatiRiepilogo")
        if not summary:
            raise NotRead("has no summary by VAT rate (DatiRiepilogo)", "net")
        net = sum((amount(s, "ImponibileImporto", "net") for s in summary), Decimal(0))
        vat = sum((amount(s, "Imposta", "vat") for s in summary), Decimal(0))
        gross = (amount(general, "ImportoTotaleDocumento", "gross")
                 if text(general, "ImportoTotaleDocumento") else net + vat)
        issued = day(general, "Data", "invoice_date")
        orders = {number for element in body.findall("DatiGenerali/DatiOrdineAcquisto")
                  if (number := text(element, "IdDocumento"))}
        payments = body.findall("DatiPagamento/DettaglioPagamento")
        return Document(
            seller=_party(header, "CedentePrestatore"),
            buyer=_party(header, "CessionarioCommittente"),
            invoice={
                "doc_type": "credit_note" if kind in CREDIT_NOTES else "invoice",
                "number": required(general, "Numero", "number"),
                "invoice_date": issued or value("invoices", "invoice_date", None),
                "due_date": _due(payments),
                "net": net, "vat": vat, "gross": gross,
                "currency": value("invoices", "currency", required(general, "Divisa", "currency")),
                "cost_center": None,
                # The model holds one order. With several, none would be the right one.
                "purchase_order": orders.pop() if len(orders) == 1 else None,
            },
            lines=[_line(n, line) for n, line in enumerate(
                body.findall("DatiBeniServizi/DettaglioLinee"), start=1)],
            iban=next((found for p in payments if (found := iban(text(p, "IBAN")))), None),
        )


def _party(header: Element | None, path: str) -> Party:
    party = header.find(path) if header is not None else None
    who = party.find("DatiAnagrafici") if party is not None else None
    country, code = (text(who, f"IdFiscaleIVA/{name}") for name in ("IdPaese", "IdCodice"))
    person = " ".join(filter(None, (text(who, f"Anagrafica/{n}") for n in ("Nome", "Cognome"))))
    name = text(who, "Anagrafica/Denominazione") or person
    if not name:
        raise NotRead(f"has no name for {path}", "company")
    return Party(
        name=name,
        # Some programs repeat the country in the number.
        vat_id=tax_number(f"{country or ''}{code.upper().removeprefix((country or '').upper())}")
        if code else None,
        tax_id=tax_number(text(who, "CodiceFiscale")),
        country=text(party, "Sede/Nazione") or country,
        city=text(party, "Sede/Comune"),
        email=text(party, "Contatti/Email"),
        phone=text(party, "Contatti/Telefono"),
    )


def _due(payments: list[Element]) -> date | None:
    """The last instalment: an invoice is not overdue while a part of it is not due yet."""
    days = []
    for payment in payments:
        due = day(payment, "DataScadenzaPagamento", "due_date")
        start = day(payment, "DataRiferimentoTerminiPagamento", "due_date")
        after = text(payment, "GiorniTerminiPagamento") or ""
        if due is None and start and after.isdecimal() and len(after) <= 3:
            due = start + timedelta(days=int(after))
        if due:
            days.append(due)
    return max(days, default=None)


def _line(position: int, line: Element) -> dict[str, Value]:
    def read(name: str, path: str) -> Value:
        return value("invoice_lines", name, text(line, path))

    number = text(line, "NumeroLinea") or ""
    return {
        "line_no": int(number) if number.isdecimal() and len(number) <= 6 else position,
        "description": read("description", "Descrizione"),
        "quantity": read("quantity", "Quantita"),
        "unit_price": read("unit_price", "PrezzoUnitario"),
        "net": read("net", "PrezzoTotale"),
        "vat_rate": read("vat_rate", "AliquotaIVA"),
        "cost_center": None,
    }
