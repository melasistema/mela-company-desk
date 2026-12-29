"""Which companies of the master record a text names.

It is there to narrow a list down, and never a reason to match two records.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence

from ..config.company import Company
from ..identity import normalize

type Known = tuple[int, str | None, str | None, str | None]


class Companies:
    def __init__(self, rows: Sequence[Known], own: Company) -> None:
        """``rows``: id, name, VAT number and tax code. The company itself is left out, because
        nearly every document names it."""
        self.hash = hashlib.sha256(json.dumps([rows, own.name, own.vat_id]).encode()).hexdigest()
        ours = {n.number for n in (normalize.vat_id(own.vat_id), normalize.tax_id(own.tax_id)) if n}
        self._numbers: dict[str, list[tuple[normalize.TaxNumber, int]]] = {}
        #: First word → the words of a name, and whose it is.
        self._names: dict[str, list[tuple[list[str], int]]] = {}
        for id, name, vat_id, tax_id in rows:
            numbers = [n for n in (normalize.vat_id(vat_id), normalize.tax_id(tax_id)) if n]
            if any(n.number in ours for n in numbers) or (
                    normalize.name(name) == normalize.name(own.name)):
                continue
            for number in numbers:
                self._numbers.setdefault(number.number, []).append((number, id))
            if words := _name(name or ""):
                self._names.setdefault(words[0], []).append((words, id))

    def named_in(self, texts: Iterable[str]) -> set[int]:
        found: set[int] = set()
        for text in texts:
            # IT 012.345.678-90 is written without the marks somewhere else.
            for token in set(re.findall(
                    r"[0-9A-Z]{5,}", re.sub(r"(?<=[0-9A-Z])[.\-/ ](?=\d)", "", text.upper()))):
                for number in filter(None, (normalize.vat_id(token), normalize.tax_id(token))):
                    found.update(id for known, id in self._numbers.get(number.number, ())
                                 if known.fits(number))
            for token in set(re.findall(r"[0-9A-Z]{5,}", text.upper())):
                found.update(id for _, id in self._numbers.get(token, ()))
            words = _words(text)
            for i, word in enumerate(words):
                for name, id in self._names.get(word, ()):
                    if words[i:i + len(name)] == name:
                        found.add(id)
        return found


def _name(name: str) -> list[str] | None:
    """What of a name has to be in the text. "Punto" alone is an ordinary word, and so is needed
    with its legal form: "Punto S.r.l."."""
    bare = (normalize.name(name) or "").split()
    words = bare if len(bare) > 1 else _words(name)
    return words if len(words) > 1 else None


def _words(text: str) -> list[str]:
    """The same words that `normalize.name` makes, with the legal form."""
    # The marker keeps normalize.name from taking a form off the end.
    folded = normalize.name(f"{text} \u0394\u0394") or ""
    return folded.split()[:-1]
