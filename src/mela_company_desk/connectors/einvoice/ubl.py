"""UBL 2.1, as Peppol BIS Billing and XRechnung use it."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from xml.etree.ElementTree import Element

from ..base import NotRead, Value
from .document import Document, Party, amount, day, iban, required, tax_number, text, value

#: UNTDID 1001 codes that mean a credit note, also where the document is an ``Invoice``.
CREDIT_CODES = frozenset(
    {"81", "83", "261", "262", "296", "308", "381", "396", "420", "458", "532"})


class Ubl:
    suffixes = (".xml",)

    def documents(self, root: Element) -> Iterator[Document | NotRead]:
        if root.tag == "CrossIndustryInvoice":
            yield NotRead("is in the CII form, which this version cannot read; ask for UBL")
        elif root.tag not in ("Invoice", "CreditNote"):
            yield NotRead("not a UBL invoice", skipped=True)
        else:
            try:
                yield _document(root)
            except NotRead as e:
                yield e


def _document(root: Element) -> Document:
    credit = root.tag == "CreditNote" or text(root, "InvoiceTypeCode") in CREDIT_CODES
    currency = value("invoices", "currency", required(root, "DocumentCurrencyCode", "currency"))
    total = root.find("LegalMonetaryTotal")
    issued = day(root, "IssueDate", "invoice_date")
    means = root.findall("PaymentMeans")
    dues = [due for m in means if (due := day(m, "PaymentDueDate", "due_date"))]
    name = "CreditNoteLine" if root.tag == "CreditNote" else "InvoiceLine"
    return Document(
        seller=_party(root.find("AccountingSupplierParty/Party"), "the seller"),
        buyer=_party(root.find("AccountingCustomerParty/Party"), "the buyer"),
        invoice={
            "doc_type": "credit_note" if credit else "invoice",
            "number": required(root, "ID", "number"),
            "invoice_date": issued or value("invoices", "invoice_date", None),
            "due_date": day(root, "DueDate", "due_date") or max(dues, default=None),
            "net": amount(total, "TaxExclusiveAmount", "net"),
            "vat": _vat(root, str(currency)),
            "gross": amount(total, "TaxInclusiveAmount", "gross"),
            "currency": currency,
            "cost_center": text(root, "AccountingCost"),
            "purchase_order": text(root, "OrderReference/ID"),
        },
        lines=[_line(n, line, name) for n, line in enumerate(root.findall(name), start=1)],
        iban=next((found for m in means
                   if (found := iban(text(m, "PayeeFinancialAccount/ID")))), None),
    )


def _vat(root: Element, currency: str) -> Decimal:
    """The VAT in the invoice's currency. It can be there again in the seller's own."""
    amounts = [a for a in root.findall("TaxTotal/TaxAmount")
               if a.get("currencyID", currency) == currency]
    if len(amounts) != 1:
        raise NotRead("needs one VAT total in the currency of the invoice", "vat")
    return amount(amounts[0], ".", "vat")


def _party(party: Element | None, who: str) -> Party:
    schemes = party.findall("PartyTaxScheme") if party is not None else []
    vat = next((text(s, "CompanyID") for s in schemes if text(s, "TaxScheme/ID") == "VAT"), None)
    other = next((text(s, "CompanyID") for s in schemes if text(s, "TaxScheme/ID") != "VAT"), None)
    name = text(party, "PartyLegalEntity/RegistrationName") or text(party, "PartyName/Name")
    if not name:
        raise NotRead(f"has no name for {who}", "company")
    return Party(
        name=name,
        vat_id=tax_number(vat),
        tax_id=tax_number(text(party, "PartyLegalEntity/CompanyID") or other),
        country=text(party, "PostalAddress/Country/IdentificationCode"),
        city=text(party, "PostalAddress/CityName"),
        email=text(party, "Contact/ElectronicMail"),
        phone=text(party, "Contact/Telephone"),
    )


def _line(position: int, line: Element, name: str) -> dict[str, Value]:
    quantity = "CreditedQuantity" if name == "CreditNoteLine" else "InvoicedQuantity"
    price = value("invoice_lines", "unit_price", text(line, "Price/PriceAmount"))
    per = value("invoice_lines", "quantity", text(line, "Price/BaseQuantity"))
    if isinstance(price, Decimal) and isinstance(per, Decimal) and per:
        price = value("invoice_lines", "unit_price", price / per)
    number = text(line, "ID") or ""
    return {
        "line_no": int(number) if number.isdecimal() and len(number) <= 6 else position,
        "description": text(line, "Item/Description") or text(line, "Item/Name"),
        "quantity": value("invoice_lines", "quantity", text(line, quantity)),
        "unit_price": price,
        "net": value("invoice_lines", "net", text(line, "LineExtensionAmount")),
        "vat_rate": value("invoice_lines", "vat_rate",
                          text(line, "Item/ClassifiedTaxCategory/Percent")),
        "cost_center": text(line, "AccountingCost"),
    }
