"""From the columns of a source to the fields of the canonical model, as the YAML file says.

The transforms are a closed set, and none is evaluated as code. A value that does not fit its
field rejects the record: a figure is never guessed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal, NoReturn
from zoneinfo import ZoneInfo

from ..config.connectors import EntityMapping, FieldSource, TransformStep
from ..db.canonical import ENTITIES, Field, FieldType
from .base import NotRead, StagingRow, Value


@dataclass(frozen=True)
class CellError:
    """A value that no field can take, such as a spreadsheet's #REF!."""

    reason: str = "the cell holds a spreadsheet error"


#: What a source can hold. A spreadsheet has real dates and numbers; text files have text.
Cell = str | bool | int | Decimal | date | CellError | None
Record = Mapping[str, Cell]
Step = Literal["trim", "upper"] | TransformStep

#: Digits before and after the decimal point, as in ``canonical.SQL_TYPES``.
_SIZES: Mapping[FieldType, tuple[int, int]] = {
    "money": (12, 2), "quantity": (11, 3), "unit_price": (10, 4), "rate": (3, 2)}
#: A time that says its zone.
_MOMENT = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d.*(Z|[+-]\d\d(:?\d\d)?)", re.IGNORECASE)
_PLAIN = re.compile(r"[+-]?\d+(\.\d+)?")
_GROUPED = {
    ",": re.compile(r"(\d{1,3}(\.\d{3})+|\d+)(,\d+)?"),
    ".": re.compile(r"(\d{1,3}(,\d{3})+|\d+)(\.\d+)?"),
}


def join_id(parts: Iterable[str]) -> str:
    """One id from several columns. Two different lists never give the same one."""
    return "|".join(p.replace("\\", "\\\\").replace("|", "\\|") for p in parts)


class Mapper:
    """The mapping of one entity."""

    def __init__(self, entity: str, mapping: EntityMapping, zone: ZoneInfo | None = None) -> None:
        self.entity = entity
        #: The company's, for a date that comes as a moment in another time zone.
        self._zone = zone
        self._model = ENTITIES[entity]
        self._id = _as_list(mapping.id)
        self._skip = mapping.skip
        self._fields = {name: FieldSource.model_validate({"from": source})
                        if isinstance(source, str) else source
                        for name, source in mapping.fields.items()}
        #: Rows with the same id are one record that is added up.
        self.sums = any(source.sum for source in self._fields.values())

    @property
    def id_columns(self) -> list[str]:
        return self._id

    @property
    def columns(self) -> list[str]:
        """Every column it needs, in the order they are named."""
        named = [*self._id, *self._skip]
        for source in self._fields.values():
            named += [*_as_list(source.from_), *_as_list(source.sum)]
        return list(dict.fromkeys(named))

    def skips(self, record: Record) -> bool:
        return any(_text(record[column]).strip() in values
                   for column, values in self._skip.items())

    def source_id(self, record: Record) -> str:
        return self._join(record, self._id, "id") or _refuse("its id is empty", "id")

    def row(self, records: Sequence[Record], rank: tuple[object, ...] = ()) -> StagingRow:
        """One row from the records that share an id. There is more than one only where the
        source writes the same thing again, or a line per row."""
        source_id = self.source_id(records[0])
        try:
            values = self._values(records[0])
            for record in records[1:]:
                for name, value in self._values(record).items():
                    if self._fields[name].sum:
                        values[name] = _add(values[name], value)
                    elif value != values[name]:
                        _refuse("rows with the same id disagree" + (
                            "" if self.sums else
                            "; if the file has a row per line, add its amounts up with `sum`"),
                            name)
        except NotRead as e:
            e.source_id = source_id
            raise
        return StagingRow(self.entity, source_id, values, rank)

    def _values(self, record: Record) -> dict[str, Value]:
        return {name: self._value(name, source, record) for name, source in self._fields.items()}

    def _value(self, name: str, source: FieldSource, record: Record) -> Value:
        field = self._model[name]
        steps: list[Step] = []
        if source.transform is not None:
            steps = source.transform if isinstance(source.transform, list) else [source.transform]
        try:
            if field.type == "reference" and source.value is None:
                found = self._join(record, _as_list(source.from_), name, steps)
                return convert(field, found, self._zone)
            cell: Cell = source.value
            if source.value is None:
                cell = record[source.sum or _as_list(source.from_)[0]]
            return convert(field, _transform(cell, steps), self._zone)
        except NotRead as e:
            e.field = e.field or name
            raise

    def _join(self, record: Record, columns: Sequence[str], name: str,
              steps: Sequence[Step] = ()) -> str | None:
        parts = [_text(_transform(record[column], steps)).strip() for column in columns]
        if not any(parts):
            return None
        if not all(parts):
            _refuse("one of its columns is empty", name)
        return parts[0] if len(parts) == 1 else join_id(parts)


def convert(field: Field, cell: Cell, zone: ZoneInfo | None = None) -> Value:
    """The value as the field's type, or :class:`NotRead`."""
    if isinstance(cell, CellError):
        _refuse(cell.reason)
    if cell is None or (isinstance(cell, str) and not cell.strip()):
        return _refuse("is empty") if field.must_be_mapped else None
    if field.type == "date":
        return _date(cell, zone)
    if field.type == "integer":
        number = _number(cell)
        if number != number.to_integral_value() or abs(number) >= 2**31:
            _refuse("is not a whole number")
        return int(number)
    if field.type in _SIZES:
        return _amount(field.type, cell)
    # PostgreSQL has no way to store the zero byte.
    text = _text(cell).replace("\x00", "")
    if field.type == "currency":
        text = text.strip().upper()
        if not re.fullmatch("[A-Z]{3}", text):
            _refuse("is not a currency code of three letters")
    if field.choices and text not in field.choices:
        _refuse(f"should be one of: {', '.join(field.choices)}")
    return text


def _amount(kind: FieldType, cell: Cell) -> Decimal:
    # 1.234 is one thousand and more in half of Europe. Reading it as 1.23 would be a wrong
    # figure that nobody notices.
    if kind == "money" and isinstance(cell, str) and re.fullmatch(r"[+-]?\d{1,3}\.\d{3}",
                                                                  cell.strip()):
        _refuse('could be thousands or decimals; say which with a `decimal: ","` or '
                '`decimal: "."` transform')
    whole, decimals = _SIZES[kind]
    number = _number(cell)
    if abs(number) >= 10**whole:
        _refuse("is too large")
    # Adding 0 turns -0.00 into 0.00.
    return number.quantize(Decimal(1).scaleb(-decimals), ROUND_HALF_UP) + 0


def _number(cell: Cell) -> Decimal:
    if isinstance(cell, bool) or not isinstance(cell, int | Decimal | str):
        _refuse("is not a number")
    if isinstance(cell, str):
        cell = cell.strip()
        if not _PLAIN.fullmatch(cell) or len(cell) > 40:
            _refuse("is not a number like 1234.56; a `decimal` transform reads other forms")
    try:
        number = Decimal(cell)
    except InvalidOperation:
        _refuse("is not a number")
    return number if number.is_finite() else _refuse("is not a number")


def _date(cell: Cell, zone: ZoneInfo | None) -> date:
    if isinstance(cell, datetime):
        return _day(cell, zone)
    if isinstance(cell, date):
        return cell
    text = _text(cell).strip()
    try:
        if _MOMENT.fullmatch(text):
            return _day(datetime.fromisoformat(text), zone)
        # A time after the date is common in exports, and adds nothing.
        return date.fromisoformat(re.sub(r"[T ]\d\d:\d\d.*$", "", text))
    except ValueError:
        return _refuse("is not a date like 2026-01-31; a `date` transform reads other forms")


def _day(moment: datetime, zone: ZoneInfo | None) -> date:
    """The day it was in the company. Many programs write 1 February in Rome as 23:00 of 31
    January in UTC, which would move an invoice into another month. Midnight is different: it
    was written for a day, in whatever zone."""
    if moment.tzinfo is None or zone is None or moment.time() == time.min:
        return moment.date()
    return moment.astimezone(zone).date()


def _transform(cell: Cell, steps: Sequence[Step]) -> Cell:
    for step in steps:
        empty = cell is None or (isinstance(cell, str) and not cell.strip())
        if isinstance(step, TransformStep) and step.default is not None:
            cell = step.default if empty else cell
        elif empty or isinstance(cell, CellError):
            continue
        elif step == "trim":
            cell = _text(cell).strip()
        elif step == "upper":
            cell = _text(cell).upper()
        elif isinstance(step, TransformStep):
            cell = _step(cell, step)
    return cell


def _step(cell: Cell, step: TransformStep) -> Cell:
    if step.map is not None:
        text = _text(cell).strip()
        return step.map[text] if text in step.map else _refuse("holds a value that `map` lacks")
    if step.date is not None:
        if isinstance(cell, date):  # a spreadsheet's own date
            return cell
        try:
            found = datetime.strptime(_text(cell).strip(), step.date)
            return found if found.tzinfo else found.date()
        except ValueError:
            return _refuse("is not a date in the form its transform gives")
    if step.decimal is not None and isinstance(cell, str):
        return _grouped(cell, step.decimal)
    return cell


def _grouped(text: str, decimal: Literal[",", "."]) -> Decimal:
    """1.234,56 or 1,234.56, with a sign on either side."""
    text = re.sub(r"[\s']", "", text)
    negative = text.startswith("-") or text.endswith("-")
    text = text.removeprefix("-").removeprefix("+") if text[:1] in "+-" else text.removesuffix("-")
    if not _GROUPED[decimal].fullmatch(text) or len(text) > 40:
        _refuse("is not a number in the form its transform gives")
    text = text.replace("." if decimal == "," else ",", "").replace(",", ".")
    return -Decimal(text) if negative else Decimal(text)


def _text(cell: Cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, bool):
        return "true" if cell else "false"
    if isinstance(cell, datetime):
        return cell.date().isoformat() if cell.time() == datetime.min.time() else str(cell)
    if isinstance(cell, Decimal):  # a spreadsheet holds the code 1001 as 1001.0
        return f"{cell.to_integral_value() if cell == cell.to_integral_value() else cell:f}"
    if isinstance(cell, CellError):
        _refuse(cell.reason)
    return str(cell)


def _add(total: Value, value: Value) -> Value:
    if isinstance(total, Decimal) and isinstance(value, Decimal):
        return total + value
    return _refuse("cannot be added up, because a row has no value")


def _as_list(columns: str | list[str] | None) -> list[str]:
    return [] if columns is None else [columns] if isinstance(columns, str) else columns


def _refuse(reason: str, field: str = "") -> NoReturn:
    raise NotRead(reason, field)
