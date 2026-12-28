"""An e-invoice, whatever its format, and the XML it is read from."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol
from xml.etree.ElementTree import Element, ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from ...db.canonical import ENTITIES
from ..base import NotRead, Value
from ..mapping import Cell, convert


@dataclass(frozen=True)
class Party:
    name: str
    vat_id: str | None = None
    tax_id: str | None = None
    country: str | None = None
    city: str | None = None
    email: str | None = None
    phone: str | None = None

    @property
    def key(self) -> str:
        """Its id in this source."""
        found = self.vat_id or self.tax_id
        if not found:
            raise NotRead("a party has neither a VAT number nor a tax code")
        return found


@dataclass(frozen=True)
class Document:
    seller: Party
    buyer: Party
    #: An invoice's fields in the canonical model, except the company and the direction.
    invoice: Mapping[str, Value]
    lines: Sequence[Mapping[str, Value]] = field(default_factory=list)
    #: Where the seller wants the money.
    iban: str | None = None


class Format(Protocol):
    @property
    def suffixes(self) -> tuple[str, ...]: ...

    def documents(self, root: Element) -> Iterator[Document | NotRead]:
        """Each invoice in a file. One that cannot be read does not stop the others."""
        ...


def parse(data: bytes) -> Element:
    """The XML, with its namespaces taken off: only their prefixes differ in practice."""
    try:
        root: Element = fromstring(data, forbid_dtd=True)
    except DefusedXmlException:
        raise NotRead("XML with a DTD or entities is refused") from None
    except (ParseError, ValueError, LookupError):
        raise NotRead("is not valid XML") from None
    for element in root.iter():
        element.tag = local(element.tag)
    return root


def local(tag: str) -> str:
    return tag.rpartition("}")[2]


def text(element: Element | None, path: str) -> str | None:
    found = element.findtext(path) if element is not None else None
    return (" ".join(found.split()) or None) if found else None


def value(entity: str, name: str, cell: Cell) -> Value:
    """A value as the canonical model holds it. XML amounts always have a decimal point."""
    try:
        if isinstance(cell, str) and ENTITIES[entity][name].type in (
                "money", "quantity", "unit_price", "rate"):
            if not re.fullmatch(r"[+-]?(\d{1,30}(\.\d{0,30})?|\.\d{1,30})", cell):
                raise NotRead("is not a number")
            cell = Decimal(cell)
        return convert(ENTITIES[entity][name], cell)
    except NotRead as e:
        e.field = name
        raise


def required(element: Element | None, path: str, name: str) -> str:
    return text(element, path) or _missing(name)


def _missing(name: str) -> str:
    raise NotRead("is missing", name)


def amount(element: Element | None, path: str, name: str) -> Decimal:
    found = value("invoices", name, required(element, path, name))
    assert isinstance(found, Decimal)
    return found


def day(element: Element | None, path: str, name: str) -> date | None:
    found = value("invoices", name, text(element, path)) if text(element, path) else None
    return found if isinstance(found, date) else None


def tax_number(raw: str | None) -> str | None:
    """IT 0123-456 789.01 as IT012345678901."""
    return re.sub(r"[^0-9A-Z]", "", raw.upper()) or None if raw else None


def iban(raw: str | None) -> str | None:
    found = tax_number(raw)
    return found if found and re.fullmatch(r"[A-Z]{2}\d\d[0-9A-Z]{8,30}", found) else None
