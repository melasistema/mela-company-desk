"""What two records are compared by. The stored values stay as the source writes them."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: As one word, without dots: S.r.l., S. r. l. and SRL are the same here.
_LEGAL_FORMS = frozenset("""
    srl srls spa snc sas sapa scarl scrl scpa unipersonale
    gmbh ag kg kgaa ohg ug gbr mbh ev
    inc incorporated corp corporation co company llc llp lp ltd limited plc
    sa sarl sasu eurl sl slu slne lda
    bv nv vof bvba ab as asa aps oy oyj
    spzoo doo sro kft
""".split())
#: Codes that another authority writes for the same country.
_COUNTRIES = {"EL": "GR"}


@dataclass(frozen=True)
class TaxNumber:
    """A VAT number or tax code. The country is empty where the source leaves it out."""

    country: str
    number: str

    def fits(self, other: TaxNumber) -> bool:
        return self.number == other.number and (
            self.country == other.country or not (self.country and other.country))


def vat_id(text: str | None) -> TaxNumber | None:
    """None if there is no number in it, or only a placeholder such as 00000000000."""
    bare = _bare(text)
    country, number = (bare[:2], bare[2:]) if bare[:2].isalpha() else ("", bare)
    # A word such as PRIVATO is no number, and would join everybody who has it.
    if sum(c.isdigit() for c in number) < 5 or len(set(number)) == 1:
        return None
    return TaxNumber(_COUNTRIES.get(country, country), number)


def tax_id(text: str | None) -> TaxNumber | None:
    bare = _bare(text)
    if sum(c.isdigit() for c in bare) < 5 or len(set(re.sub("^[A-Z]{2}", "", bare))) == 1:
        return None
    # The tax code of a person starts with letters too, and they are part of it.
    country = bare[:2] if re.fullmatch(r"[A-Z]{2}\d+", bare) else ""
    return TaxNumber(country, bare.removeprefix(country))


def iban(text: str | None) -> str | None:
    bare = _bare(text)
    return bare if len(bare) >= 15 and len(set(bare[4:])) > 1 else None


def name(text: str | None) -> str | None:
    """Lower case, without accents, punctuation and the legal form."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text or "")
                    if not unicodedata.combining(c)).casefold()
    words = re.sub(r"[\W_]+", " ", re.sub(r"[.'’]", "", plain)).split()
    while (rest := _without_form(words)) != words:
        words = rest
    return " ".join(words) or None


def _without_form(words: list[str]) -> list[str]:
    for length in (4, 3, 2, 1):
        last = words[-length:]
        if len(words) > length and "".join(last) in _LEGAL_FORMS and (
                length == 1 or all(len(word) <= 2 for word in last)):
            return words[:-length]
    return words


def document_number(text: str | None) -> tuple[str, ...]:
    """The parts of an invoice or order number: FV26-00012 and FV 26/12 have the same, and 12/1
    has others than 121."""
    parts = re.findall(r"\d+|[^\W\d_]+", unicodedata.normalize("NFKC", text or "").upper())
    return tuple(part.lstrip("0") or "0" if part.isdigit() else part for part in parts)


def _bare(text: str | None) -> str:
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())
