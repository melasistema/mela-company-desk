"""Checks that the figures and dates of an answer come from the data.

A figure has to be in a tool result or in the question, at the precision it is written with.
Anything else was calculated or made up by the model. An amount is only compared with amounts,
so that the id of a company or a number of invoices does not vouch for it.

What this does not see: a right figure given to the wrong company, and numbers in words.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from ..i18n import LANGUAGES

_WORDS: dict[str, int] = {
    word: factor for language in LANGUAGES.values() for word, factor in language.scales.items()}
_SCALES = {"k": 1_000, "m": 1_000_000} | _WORDS
_MONTHS: dict[str, int] = {
    form: number for language in LANGUAGES.values()
    for number, month in enumerate(language.months, 1) for form in (month, month[:3])}

_CURRENCIES = frozenset({"EUR", "USD", "GBP", "CHF"})
_SPACE = r"[ \u00a0\u202f]"
_GROUPED = r"\d{1,3}(?:[ \u00a0\u202f'’]\d{3})+(?:[.,]\d+)?(?!\d)"
_FIGURE = re.compile(
    rf"(?<![\w.,])(?P<number>{_GROUPED}|\d+(?:[.,]\d+)*)"
    rf"(?:{_SPACE}?(?P<scale>[kKM]|(?i:{'|'.join(sorted(_WORDS, key=len, reverse=True))}))\b"
    rf"(?:{_SPACE}(?:di|of)\b)?)?"
    rf"(?P<percent>[*_]*{_SPACE}?%)?")

_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_SHORT = re.compile(r"(?<![\w.,/])(\d{1,2})([./-])(\d{1,2})\2(\d{4})(?![\w/])")
_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DAY_FIRST = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th|°|º)?\s+(?:of\s+)?({_NAMES})\b\.?(?:,?\s+(\d{{4}})\b)?", re.I)
_MONTH_FIRST = re.compile(
    rf"\b({_NAMES})\b\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?!\s*[%€$£]|[.,]\d)"
    rf"(?:,?\s+(\d{{4}})\b)?", re.I)

# Not figures: times, clause numbers, and codes that start with a letter.
_NOISE = re.compile(
    r"\b\d{1,2}:\d{2}\b"
    r"|(?:§|\b(?:art|par|punto|clause)\b\.?)\s*\d+(?:\.\d+)*"
    r"|\bISO\s?\d+(?::\d+)?\b"
    r"|\b[A-Za-z]\w*(?:[-/:.]\w+)*\d\w*(?:[-/:]\w+)*", re.I)
_CODE_KEY = re.compile(r"(?:^|_)(?:number|code|order|id)$")
_ID_KEY = re.compile(r"(?:^|_)id$|^(?:next_)?offset$|^match$")
_SHARE_KEY = re.compile(r"pct|percent|share")


@dataclass(frozen=True)
class Reading:
    value: Decimal
    #: The last digit that was written: 0.01, or 1000 for "73k".
    unit: Decimal

    def fits(self, known: Decimal) -> bool:
        return (known / self.unit).quantize(Decimal(1), ROUND_HALF_UP) * self.unit == self.value


@dataclass(frozen=True)
class Figure:
    #: As it was written.
    text: str
    readings: tuple[Reading, ...]
    money: bool
    percent: bool

    @property
    def amount(self) -> bool:
        return self.money or self.percent or any(r.unit != 1 for r in self.readings)

    @property
    def small(self) -> bool:
        """"The top 5", "3 months", "in 2026": too common to mean anything."""
        return not self.amount and any(
            r.value < 100 or 1990 <= r.value <= 2100 for r in self.readings)


@dataclass
class Known:
    amounts: set[Decimal] = field(default_factory=set)
    shares: set[Decimal] = field(default_factory=set)
    #: Counts, days and ids.
    others: set[Decimal] = field(default_factory=set)
    dates: set[date] = field(default_factory=set)
    #: Names and numbers with digits in them, such as an invoice number.
    names: set[str] = field(default_factory=set)
    currencies: set[str] = field(default_factory=lambda: set(_CURRENCIES))

    def has(self, figure: Figure) -> bool:
        if figure.money:
            pool = self.amounts
        elif figure.amount:
            pool = self.amounts | self.shares
        else:
            pool = self.amounts | self.shares | self.others
        return any(r.fits(value) for r in figure.readings for value in pool)


@dataclass(frozen=True)
class Check:
    checked: int = 0
    #: As written in the answer, each once.
    figures: tuple[str, ...] = ()
    dates: tuple[str, ...] = ()

    @property
    def unknown(self) -> tuple[str, ...]:
        return self.figures + self.dates


def known(results: Iterable[str], question: str, today: date) -> Known:
    """``results``: the JSON of the calls that worked. An error may repeat what the model sent."""
    found = Known(dates={today})
    for content in results:
        for key, value in _leaves(json.loads(content)):
            _add(found, key, value)
    _add_text(found, question)
    return found


def check(answer: str, data: Known) -> Check:
    count, figures, days_wrong = 0, [], []
    text, written = _take_dates(_without_names(answer, data.names))
    for shown, days in written:
        count += 1
        if not days & (data.dates if days and max(days).year > 1 else _yearless(data.dates)):
            days_wrong.append(shown)
    for figure in find(text, data.currencies):
        if figure.small:
            continue
        count += 1
        if not data.has(figure):
            figures.append(figure.text)
    return Check(count, tuple(dict.fromkeys(figures)), tuple(dict.fromkeys(days_wrong)))


# -- what is known ------------------------------------------------------------


def _leaves(value: Any, key: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _leaves(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item, key)
    else:
        yield key, value


def _add(found: Known, key: str, value: Any) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int | float):
        found.others.add(abs(Decimal(str(value))))
        return
    if key == "currency":
        found.currencies.add(value)
        return
    if (number := _decimal(value)) is not None:
        # A tool gives an amount as text, and a count as a number.
        if _ID_KEY.search(key) or _CODE_KEY.search(key):
            found.others.add(abs(number))
        elif _SHARE_KEY.search(key):
            found.shares.add(abs(number))
        else:
            found.amounts.add(abs(number))
    elif _ISO.fullmatch(value):
        found.dates |= _day(*map(int, value.split("-")))
    elif re.search(r"\d", value) and (_CODE_KEY.search(key) or len(value) <= 80):
        found.names.add(value)
        _add_text(found, value)
    else:
        _add_text(found, value)


def _decimal(value: str) -> Decimal | None:
    return Decimal(value) if re.fullmatch(r"-?\d+(?:\.\d+)?", value) else None


def _add_text(found: Known, text: str) -> None:
    """What a question or a note says may be repeated."""
    rest, written = _take_dates(text)
    for _, days in written:
        found.dates |= days
    for figure in find(rest, found.currencies):
        values = {reading.value for reading in figure.readings}
        if figure.percent:
            found.shares |= values
        elif figure.amount:
            found.amounts |= values
        else:
            found.others |= values
            # "Is it more than 5000?" The currency is often left out in a question.
            if not figure.small:
                found.amounts |= values


# -- dates --------------------------------------------------------------------


def _day(year: int, month: int, day: int) -> set[date]:
    try:
        return {date(year, month, day)}
    except ValueError:
        return set()


def _yearless(dates: set[date]) -> set[date]:
    # 29 February has no place in year 1; it is then not found, and flagged.
    return {found for d in dates for found in _day(1, d.month, d.day)}


def _take_dates(text: str) -> tuple[str, list[tuple[str, set[date]]]]:
    """The text without its dates, and what each may mean: 03/04/2026 is two days."""
    found: list[tuple[str, set[date]]] = []

    def take(match: re.Match[str], days: set[date]) -> str:
        found.append((match[0].strip(), days))
        return " ; "

    text = _ISO.sub(lambda m: take(m, _day(int(m[1]), int(m[2]), int(m[3]))), text)
    text = _SHORT.sub(lambda m: take(
        m, _day(int(m[4]), int(m[3]), int(m[1])) | _day(int(m[4]), int(m[1]), int(m[3]))), text)
    text = _DAY_FIRST.sub(lambda m: take(
        m, _day(int(m[3] or 1), _MONTHS[m[2].lower()], int(m[1]))), text)
    text = _MONTH_FIRST.sub(lambda m: take(
        m, _day(int(m[3] or 1), _MONTHS[m[1].lower()], int(m[2]))), text)
    return text, found


def dates(text: str) -> set[date]:
    return {day for _, days in _take_dates(text)[1] for day in days}


# -- figures ------------------------------------------------------------------


def _without_names(text: str, names: set[str]) -> str:
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<![\w.,]){re.escape(name)}(?!\w|[.,]\d)", " ; ", text)
    return text


def find(text: str, currencies: Iterable[str] = _CURRENCIES) -> Iterator[Figure]:
    codes = "|".join(sorted(map(re.escape, currencies)))
    # "EUR1,000" would be taken for a code.
    text = re.sub(rf"\b({codes})(?=\d)", r"\1 ", text)
    text = _NOISE.sub(" ; ", text)
    unit = rf"(?:[€$£¥]|(?:{codes}|[Ee]uros?)\b)"
    # On the same line only: in "96.00 EUR\n- 4 invoices" the 4 is no amount.
    before = re.compile(rf"{unit}(?:{_SPACE}|[\t*_])*[+-]?[*_]*$")
    after = re.compile(rf"[*_]*{_SPACE}?[*_]*{unit}")
    for match in _FIGURE.finditer(text):
        money = bool(after.match(text, match.end())
                     or before.search(text, max(0, match.start() - 12), match.start()))
        percent = match["percent"] is not None
        if readings := tuple(_readings(match["number"], match["scale"], money)):
            yield Figure(match[0].strip(" *_\u00a0\u202f"), readings, money, percent)


def _readings(number: str, scale: str | None, money: bool) -> Iterator[Reading]:
    """1.234 is one thousand in Italian and one and a bit in English."""
    digits = re.sub(r"[ \u00a0\u202f'’]", "", number)
    grouped = digits != number
    factor = Decimal(_SCALES[scale.lower()]) if scale else Decimal(1)
    marks = re.findall(r"[.,]", digits)
    whole = re.sub(r"[.,]", "", digits)
    if not marks:
        yield _reading(whole, factor)
        return
    head, _, tail = re.split(r"([.,])(?=[^.,]*$)", digits, maxsplit=1)
    head = re.sub(r"[.,]", "", head)
    thousands = (len(set(marks)) == 1 and not grouped
                 and re.fullmatch(r"[1-9]\d{0,2}(?:[.,]\d{3})+", digits) is not None)
    if thousands and not scale:
        yield _reading(whole, factor)
    if len(marks) == 1 or len(set(marks)) == 2:
        if not (thousands and money) or scale:
            yield _reading(f"{head}.{tail}", factor)


def _reading(number: str, factor: Decimal) -> Reading:
    try:
        value = Decimal(number)
    except InvalidOperation:  # pragma: no cover - only digits get here
        return Reading(Decimal(0), Decimal(1))
    exponent = value.as_tuple().exponent
    assert isinstance(exponent, int)
    return Reading(value * factor, Decimal(1).scaleb(exponent) * factor)
