"""Which records are one invoice. Pure, like :mod:`.resolve`."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .resolve import PERSON, Decision, Groups, Key, Match

#: How far the day of an invoice and the day an ERP registered it may be apart.
DAYS = 31


@dataclass(frozen=True)
class Invoice:
    key: Key
    #: Whatever stands for the company, as long as it is the same for all its records.
    company: int
    direction: str
    doc_type: str
    #: As :func:`.normalize.document_number` gives it.
    number: tuple[str, ...]
    date: date
    #: Net, VAT, gross and currency.
    amounts: tuple[Decimal, Decimal, Decimal, str]


@dataclass
class Paired:
    groups: list[list[Key]] = field(default_factory=list)
    reasons: dict[Key, str] = field(default_factory=dict)
    suggestions: list[Match] = field(default_factory=list)
    not_applied: list[Decision] = field(default_factory=list)


def pair(invoices: Iterable[Invoice], decisions: Sequence[Decision] = ()) -> Paired:
    """Joins the records that have the same company, direction, type, number and date in
    different sources. Two records of one source are never joined, except by a person."""
    known = {invoice.key: invoice for invoice in sorted(invoices, key=lambda i: i.key)}
    groups = Groups(known)
    result = Paired()
    result.not_applied = groups.decide([(d.a, d.b, d.same, d) for d in decisions])

    linked: set[Key] = set()
    alike: dict[object, list[Invoice]] = defaultdict(list)
    for i in known.values():
        if i.number:
            alike[i.company, i.direction, i.doc_type, i.number, i.date].append(i)
    for found in alike.values():
        # If a source has the number twice, the amounts have to tell which one it is.
        if len({i.key.source for i in found}) < len(found):
            by_amounts = defaultdict(list)
            for i in found:
                by_amounts[i.amounts].append(i)
            sets = list(by_amounts.values())
        else:
            sets = [found]
        for one in sets:
            if len(one) < 2 or len({i.key.source for i in one}) < len(one):
                continue
            for other in one[1:]:
                a, b = one[0].key, other.key
                if _disjoint(groups, a, b) and not groups.apart(a, b):
                    groups.join(a, b)
                    linked |= {a, b}

    result.suggestions = _suggest(known, groups)
    for members in groups.members.values():
        result.groups.append(sorted(members))
        if len(members) > 1:
            result.reasons |= {k: "number" if k in linked else PERSON for k in members}
    result.groups.sort()
    return result


def _disjoint(groups: Groups[Key], a: Key, b: Key) -> bool:
    def sources(key: Key) -> set[str]:
        return {member.source for member in groups.members[groups.find(key)]}
    return groups.find(a) != groups.find(b) and not sources(a) & sources(b)


def _suggest(known: dict[Key, Invoice], groups: Groups[Key]) -> list[Match]:
    """The nearest partner for each invoice that has none. If a person rejects it, the next
    nearest is suggested by the load that follows."""
    found = {}
    for a, b in _near(known.values()):
        if _disjoint(groups, a.key, b.key) and not groups.apart(a.key, b.key):
            # The same number is a better sign than a day that is close.
            found[a.key, b.key] = (a.number != b.number, abs((a.date - b.date).days),
                                   a.key, b.key)
    taken: set[tuple[Key, str]] = set()
    result = []
    for (a_key, b_key), (other_number, *_) in sorted(found.items(), key=lambda item: item[1]):
        a_root, b_root = groups.find(a_key), groups.find(b_key)
        a_sources = {(a_root, k.source) for k in groups.members[b_root]}
        b_sources = {(b_root, k.source) for k in groups.members[a_root]}
        if not taken & (a_sources | b_sources):
            taken |= a_sources | b_sources
            result.append(Match(a_key, b_key, "amounts" if other_number else "number"))
    return sorted(result)


def _near(invoices: Iterable[Invoice]) -> Iterator[tuple[Invoice, Invoice]]:
    """Pairs with the same amounts, or the same number, at most :data:`DAYS` apart."""
    alike: dict[object, list[Invoice]] = defaultdict(list)
    for i in invoices:
        what = (i.company, i.direction, i.doc_type)
        alike["amounts", what, i.amounts].append(i)
        if i.number:
            alike["number", what, i.number].append(i)
    for found in alike.values():
        found.sort(key=lambda i: (i.date, i.key))
        for n, a in enumerate(found):
            for b in found[n + 1:]:
                if (b.date - a.date).days > DAYS:
                    break
                if a.key.source != b.key.source:
                    yield (a, b) if a.key < b.key else (b, a)
