"""Which records are one company.

Everything here is worked out from the records, the rules and what people decided, without a
database. The order of the records makes no difference to the result.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations, product
from typing import NamedTuple

from ..config.identity import Identity
from .normalize import TaxNumber

#: A name or an IBAN that more records have than this says nothing about any two of them: a
#: placeholder such as "private customer", or a bank that many are paid through.
COMMON = 25
PERSON = "person"


class Key(NamedTuple):
    """A record of a source system."""

    source: str
    entity: str
    source_id: str


@dataclass(frozen=True)
class Record:
    """A company as one source knows it, normalized."""

    key: Key
    vat_id: TaxNumber | None = None
    tax_id: TaxNumber | None = None
    iban: str | None = None
    name: str | None = None
    #: The company that a CRM itself says an account belongs to.
    belongs_to: Key | None = None


@dataclass(frozen=True)
class Decision:
    """What a person said about two records."""

    a: Key
    b: Key
    same: bool


@dataclass(frozen=True, order=True)
class Match:
    a: Key
    b: Key
    #: The rule: ``vat_id``, ``tax_id``, ``iban``, ``name`` or ``account``. ``_other_tax_id`` or
    #: ``_several`` after it says why the two were not linked all the same.
    reason: str
    confidence: float | None = None


@dataclass
class Resolved:
    groups: list[list[Key]]
    #: Why a record is in its group, for groups of more than one.
    reasons: dict[Key, Match] = field(default_factory=dict)
    suggestions: list[Match] = field(default_factory=list)
    #: Decisions that contradict a later one.
    not_applied: list[Decision] = field(default_factory=list)
    #: A rule, and one of the many records that have the same value.
    common: list[tuple[str, Key]] = field(default_factory=list)


class Groups[K: Hashable]:
    """Sets that grow together. Two that somebody keeps apart are never joined."""

    def __init__(self, keys: Iterable[K]) -> None:
        self.members: dict[K, list[K]] = {key: [key] for key in keys}
        self._root: dict[K, K] = {key: key for key in self.members}
        self._apart: dict[K, set[K]] = defaultdict(set)

    def __contains__(self, key: K) -> bool:
        return key in self._root

    def find(self, key: K) -> K:
        return self._root[key]

    def keep_apart(self, a: K, b: K) -> None:
        self._apart[self._root[a]].add(b)
        self._apart[self._root[b]].add(a)

    def apart(self, a: K, b: K) -> bool:
        """Whether a decision stands between the groups of the two."""
        a, b = self._root[a], self._root[b]
        return any(self._root[other] == b for other in self._apart.get(a, ()))

    def join(self, a: K, b: K) -> tuple[K, K]:
        """The root that stays, and the one that is gone."""
        a, b = self._root[a], self._root[b]
        if len(self.members[a]) < len(self.members[b]):
            a, b = b, a
        for key in self.members.pop(b):
            self._root[key] = a
            self.members[a].append(key)
        self._apart[a] |= self._apart.pop(b, set())
        return a, b

    def decide[D](self, decisions: Sequence[tuple[K, K, bool, D]]) -> list[D]:
        """Applies what people decided, oldest first. The latest on a pair counts. Returns the
        decisions that later ones, or a pair kept apart, leave no room for."""
        latest: dict[frozenset[K], tuple[K, K, bool, D]] = {}
        for decision in decisions:
            a, b = decision[:2]
            if a in self and b in self and a != b:
                latest.pop(frozenset((a, b)), None)
                latest[frozenset((a, b))] = decision
        for a, b, same, _ in latest.values():
            if not same:
                self.keep_apart(a, b)
        refused = []
        for a, b, same, decision_ in reversed(latest.values()):
            if same and self.find(a) != self.find(b):
                if self.apart(a, b):
                    refused.append(decision_)
                else:
                    self.join(a, b)
        return refused


class _Companies(Groups[Key]):
    def __init__(self, records: Mapping[Key, Record]) -> None:
        super().__init__(records)
        self._vat_ids = {k: {r.vat_id} if r.vat_id else set() for k, r in records.items()}
        self._tax_ids = {k: {r.tax_id} if r.tax_id else set() for k, r in records.items()}

    def join(self, a: Key, b: Key) -> tuple[Key, Key]:
        kept, gone = super().join(a, b)
        self._vat_ids[kept] |= self._vat_ids.pop(gone)
        self._tax_ids[kept] |= self._tax_ids.pop(gone)
        return kept, gone

    def other_vat_id(self, a: Key, b: Key) -> bool:
        return _differ(self._vat_ids[self.find(a)], self._vat_ids[self.find(b)])

    def other_tax_id(self, a: Key, b: Key) -> bool:
        return _differ(self._tax_ids[self.find(a)], self._tax_ids[self.find(b)])

    def possible(self, a: Key, b: Key) -> bool:
        return not self.other_vat_id(a, b) and not self.apart(a, b)

    def certain(self, a: Key, b: Key) -> bool:
        return self.possible(a, b) and not self.other_tax_id(a, b)

    def covers(self, a: Key, b: Key, c: Key) -> bool:
        """Whether a person already gave the group of ``a`` the numbers of both others. That they
        differ is then no reason to keep them out."""
        a, b, c = self.find(a), self.find(b), self.find(c)
        return not self.apart(b, c) and all(
            of[b] | of[c] <= of[a] for of in (self._vat_ids, self._tax_ids))


def _differ(a: Collection[TaxNumber], b: Collection[TaxNumber]) -> bool:
    """A company can have several numbers if a person said so. Then all those of one side have to
    be among those of the other."""
    def within(some: Collection[TaxNumber], others: Collection[TaxNumber]) -> bool:
        return all(any(x.fits(y) for y in others) for x in some)
    return bool(a and b) and not within(a, b) and not within(b, a)


def resolve(records: Iterable[Record], identity: Identity,
            similar: Mapping[tuple[str, str], float] | None = None,
            decisions: Sequence[Decision] = ()) -> Resolved:
    """``similar`` holds the pairs of names that are alike enough for the rule on names.
    ``decisions`` are given oldest first."""
    known = {record.key: record for record in records}
    groups = _Companies(known)
    result = Resolved([])
    result.not_applied = groups.decide([(d.a, d.b, d.same, d) for d in decisions])

    matches = _matches(known, identity, similar or {}, result.common)
    certain = [m for m in matches if (m.confidence or 0) >= identity.auto_link_above]
    for confidence in sorted({m.confidence or 0 for m in certain}, reverse=True):
        level = [(m.a, m.b) for m in certain if m.confidence == confidence]
        while _link(groups, level):
            pass

    best: dict[Key, Match] = {}
    for match in certain:
        if groups.find(match.a) == groups.find(match.b):
            best.setdefault(match.a, match)
            best.setdefault(match.b, match)
    for members in groups.members.values():
        result.groups.append(sorted(members))
        if len(members) > 1:
            result.reasons |= {k: best.get(k, Match(k, k, PERSON)) for k in members}
    result.groups.sort()
    result.suggestions = _suggest(groups, matches, identity.auto_link_above)
    return result


def _matches(records: Mapping[Key, Record], identity: Identity,
             similar: Mapping[tuple[str, str], float],
             common: list[tuple[str, Key]]) -> list[Match]:
    """Every pair that some rule finds, with its best rule, the most certain first."""
    found: dict[tuple[Key, Key], tuple[float, str]] = {}

    def add(a: Key, b: Key, reason: str, confidence: float) -> None:
        pair = (a, b) if a < b else (b, a)
        if a != b and found.get(pair, (0.0, ""))[0] < confidence:
            found[pair] = (confidence, reason)

    for record in records.values():
        if record.belongs_to in records:
            assert record.belongs_to is not None
            add(record.key, record.belongs_to, "account", 1.0)
    for rule in identity.match:
        for a, b in _pairs(records, rule.key, similar, common):
            add(a, b, rule.key, rule.confidence)
    return sorted((Match(a, b, reason, confidence)
                   for (a, b), (confidence, reason) in found.items()),
                  key=lambda m: (-(m.confidence or 0), m))


def _pairs(records: Mapping[Key, Record], rule: str, similar: Mapping[tuple[str, str], float],
           common: list[tuple[str, Key]]) -> Iterator[tuple[Key, Key]]:
    same: dict[str, list[Key]] = defaultdict(list)
    for record in records.values():
        value = getattr(record, rule)
        if value is not None:
            same[value.number if isinstance(value, TaxNumber) else value].append(record.key)
    if rule in ("vat_id", "tax_id"):
        for keys in same.values():
            for a, b in combinations(keys, 2):
                if getattr(records[a], rule).fits(getattr(records[b], rule)):
                    yield a, b
        return
    for value, keys in list(same.items()):
        if len(keys) > COMMON:
            common.append((rule, min(keys)))
            del same[value]
        else:
            yield from combinations(keys, 2)
    if rule == "name":
        for one, other in similar:
            yield from product(same.get(one, ()), same.get(other, ()))


def _link(groups: _Companies, pairs: Iterable[tuple[Key, Key]]) -> bool:
    """Joins the groups that are certainly one, and says whether there were any.

    A group that fits two others which cannot be one themselves is joined to neither.
    """
    beside: dict[Key, set[Key]] = defaultdict(set)
    for a, b in pairs:
        a, b = groups.find(a), groups.find(b)
        if a != b and groups.certain(a, b):
            beside[a].add(b)
            beside[b].add(a)
    chains = Groups(beside)
    for a, neighbours in beside.items():
        for b in neighbours:
            if (all(x == b or groups.certain(x, b) or groups.covers(a, x, b) for x in neighbours)
                    and all(x == a or groups.certain(x, a) or groups.covers(b, x, a)
                            for x in beside[b])
                    and chains.find(a) != chains.find(b)):
                chains.join(a, b)
    joined = False
    for members in chains.members.values():
        if len(members) > 1 and all(
                groups.certain(a, b) or any(groups.covers(c, a, b) for c in members)
                for a, b in combinations(members, 2)):
            for member in members[1:]:
                groups.join(members[0], member)
            joined = True
    return joined


def _suggest(groups: _Companies, matches: Iterable[Match], auto: float) -> list[Match]:
    found: dict[frozenset[Key], Match] = {}
    for match in matches:  # the most certain first
        a, b = groups.find(match.a), groups.find(match.b)
        if a == b or frozenset((a, b)) in found or not groups.possible(a, b):
            continue
        why = ("_other_tax_id" if groups.other_tax_id(a, b)
               else "_several" if (match.confidence or 0) >= auto else "")
        found[frozenset((a, b))] = Match(match.a, match.b, match.reason + why, match.confidence)
    return sorted(found.values())


def keep_ids(groups: Sequence[Sequence[Key]], ids: Mapping[Key, int],
             rank: Mapping[Key, object] | None = None) -> list[int | None]:
    """The id each group had, or None for a new one.

    Where two become one, the older id stays. Where one is split, it goes with the record that
    comes first in ``rank``, or else in the order of the keys.
    """
    group_of = {key: n for n, members in enumerate(groups) for key in members}
    had: dict[int, list[Key]] = defaultdict(list)
    for key, id in ids.items():
        if key in group_of:
            had[id].append(key)
    kept: list[int | None] = [None] * len(groups)
    for id in sorted(had):
        for key in sorted(had[id], key=lambda k: (rank[k], k) if rank else k):
            if kept[group_of[key]] is None:
                kept[group_of[key]] = id
                break
    return kept
