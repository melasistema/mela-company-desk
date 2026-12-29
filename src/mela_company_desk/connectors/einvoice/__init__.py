"""``kind: einvoice``: e-invoices as files in a folder.

The format says where everything is, so there is no mapping to write. Every file is read on
every sync, and an invoice is known by its seller, number and date, not by its file name.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import ClassVar

from ...config.connectors import ConnectorBase, EinvoiceConnector
from ..base import NotRead, RawRecord, Setting, SourceError, SourceInfo, StagingRow, Watermark
from ..mapping import join_id
from .document import Document, Format, Party, parse
from .fatturapa import FatturaPA
from .p7m import unwrap
from .ubl import Ubl

#: SDI takes 5 MB at most, attachments included.
_MAX_FILE = 50 * 1024**2


class EinvoiceReader:
    kind: ClassVar[str] = "einvoice"
    settings: ClassVar[type[ConnectorBase]] = EinvoiceConnector
    entities: Sequence[str] = ("companies", "invoices", "invoice_lines")

    def __init__(self, settings: EinvoiceConnector, setting: Setting) -> None:
        self._settings = settings
        self._folder = setting.folder / settings.path
        company = setting.company
        self._own = {_bare(n) for n in (company.vat_id, company.tax_id) if n}
        if settings.format == "zugferd":
            raise SourceError("this version cannot read zugferd yet; "
                              "set `enabled: false` until it can")
        self._format: Format = (FatturaPA(settings.include_types)
                                if settings.format == "fatturapa" else Ubl())

    def discover(self) -> SourceInfo:
        return SourceInfo([f"files: {len(self._files())}"])

    def extract(self, since: Mapping[str, Watermark]) -> Iterator[RawRecord]:
        found = False
        for path in self._files():
            origin = path.relative_to(self._folder).as_posix()
            for document in self._read(path):
                found = found or not (isinstance(document, NotRead) and document.skipped)
                yield RawRecord("invoices", origin, document)
        if not found:
            raise SourceError(f"no {self._settings.format} invoice to read "
                              f"in {self._settings.path}")

    def map(self, record: RawRecord) -> list[StagingRow]:
        if isinstance(record.data, NotRead):
            raise record.data
        document: Document = record.data
        received = self._settings.direction == "received"
        us, other = ((document.buyer, document.seller) if received
                     else (document.seller, document.buyer))
        invoice = document.invoice
        parts = [document.seller.key, str(invoice["number"]), str(invoice["invoice_date"])]
        key = join_id(parts)
        if self._own and not self._is_own(us):
            role = "buyer" if received else "seller"
            raise NotRead(f"the {role} is not the company in company.yaml, so it is not "
                          f"{'a received' if received else 'an issued'} invoice", source_id=key)
        return [
            StagingRow("companies", other.key, {
                "name": other.name, "vat_id": other.vat_id, "tax_id": other.tax_id,
                # On an issued invoice the IBAN is the company's own.
                "iban": document.iban if received else None,
                "country": other.country, "city": other.city, "email": other.email,
                "phone": other.phone,
            }, rank=(str(invoice["invoice_date"]), str(invoice["number"]), record.origin),
                partial=True),
            StagingRow("invoices", key, {
                **invoice, "company": other.key, "direction": self._settings.direction}),
            *(StagingRow("invoice_lines", join_id([*parts, str(n)]), {**line, "invoice": key})
              for n, line in enumerate(document.lines, start=1)),
        ]

    def watermarks(self, held: Mapping[str, Sequence[object]]) -> Mapping[str, Watermark]:
        return {}

    def _is_own(self, party: Party) -> bool:
        return any(_bare(n) in self._own for n in (party.vat_id, party.tax_id) if n)

    def _files(self) -> list[Path]:
        folder = self._settings.path
        if not self._folder.is_dir():
            raise SourceError(f"the folder {folder} does not exist")

        def fail(error: OSError) -> None:
            raise SourceError(f"a folder in {folder} cannot be read ({error.strerror})")

        # A subfolder that cannot be opened is an error: its invoices would be missing.
        found = []
        for parent, folders, names in os.walk(self._folder, onerror=fail):
            folders[:] = [name for name in folders if not name.startswith(".")]
            found += [Path(parent, name) for name in names if not name.startswith(".")
                      and name.lower().endswith(self._format.suffixes)]
        if not found:
            raise SourceError(f"no {' or '.join(self._format.suffixes)} file in {folder}")
        return sorted(found)

    def _read(self, path: Path) -> Iterator[Document | NotRead]:
        try:
            if path.stat().st_size > _MAX_FILE:
                raise NotRead("is too large for an e-invoice")
            root = parse(unwrap(path.read_bytes()))
        except OSError as e:
            yield NotRead(f"cannot be read ({e.strerror})")
        except NotRead as e:
            yield e
        else:
            yield from self._format.documents(root)


def _bare(number: str) -> str:
    """A tax number without spaces and country, so that IT01234567890 equals 01234567890."""
    return re.sub(r"^[A-Z]{2}(?=[0-9A-Z]{2})", "", re.sub(r"[^0-9A-Z]", "", number.upper()))
