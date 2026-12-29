"""What the kinds with a mapping per entity have in common: files, databases and APIs."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from ..config.connectors import EntityMapping
from .base import NotRead, RawRecord, Setting, SourceError, StagingRow, Watermark
from .mapping import Mapper, Record

#: A time, a day, or a number that only grows.
Mark = datetime | date | int

#: How far before the watermark a sync starts. A record is often stamped when its transaction
#: begins, and seen only when that ends, after others with a later time.
_OVERLAP = timedelta(minutes=15)
#: A mark further ahead than this is a mistake, such as the year 2062. Going on from there would
#: read nothing for years.
_AHEAD = timedelta(days=1)


@dataclass(frozen=True)
class Line:
    """One row of a source, by column name."""

    origin: str
    data: Record | NotRead
    mark: Mark | None = None


@dataclass(frozen=True)
class Batch:
    """The rows that share an id."""

    rows: Sequence[Record]
    rank: tuple[object, ...]


class Mapped:
    def __init__(self, mappings: Mapping[Any, EntityMapping], setting: Setting) -> None:
        zone = ZoneInfo(setting.company.timezone)
        self._mappers: dict[str, Mapper] = {
            entity: Mapper(entity, mapping, zone) for entity, mapping in mappings.items()}

    @property
    def entities(self) -> Sequence[str]:
        return list(self._mappers)

    def map(self, record: RawRecord) -> list[StagingRow]:
        if isinstance(record.data, NotRead):
            raise record.data
        batch: Batch = record.data
        return [self._mappers[record.entity].row(batch.rows, batch.rank)]

    def _group(self, mapper: Mapper, lines: Iterable[Line],
               rank: tuple[object, ...] = ()) -> Iterator[RawRecord]:
        entity = mapper.entity
        # An invoice that is there twice has to be seen as a whole: half of it, or the first of
        # two versions, would be a wrong amount.
        together = mapper.sums or entity == "invoices"
        batches: dict[str, list[tuple[Line, Record]]] = {}
        for line in lines:
            row = line.data
            try:
                if isinstance(row, NotRead):
                    raise row
                if mapper.skips(row):
                    raise NotRead("left out by `skip`", skipped=True)
                key = mapper.source_id(row)
            except NotRead as e:
                if mapper.sums and not e.skipped:
                    # It belongs to some invoice, and that invoice's total would be too low.
                    raise SourceError(
                        f"{line.origin}: {e.reason}, so the totals of {entity} cannot be added up"
                    ) from None
                yield RawRecord(entity, line.origin, e, line.mark)
                continue
            if together:
                batches.setdefault(key, []).append((line, row))
            else:
                yield RawRecord(entity, line.origin, Batch([row], rank), line.mark)
        for found in batches.values():
            marks = [line.mark for line, _ in found if line.mark is not None]
            yield RawRecord(entity, found[0][0].origin, Batch([row for _, row in found], rank),
                            min(marks) if marks else None)


class Incremental(Mapped):
    """A source that can be asked for what changed since a watermark.

    The watermark is the highest mark that was seen in the source, and never the time here: two
    clocks are never quite the same.
    """

    #: Whether a record without a mark comes with every sync. If not, a rejected one holds the
    #: watermark where it was.
    unmarked_comes_again: ClassVar[bool]

    def __init__(self, mappings: Mapping[Any, EntityMapping], setting: Setting) -> None:
        super().__init__(mappings, setting)
        self._since: dict[str, Mark] = {}
        self._highest: dict[str, Mark] = {}

    def _start(self, entity: str, since: Mapping[str, Watermark]) -> Mark | None:
        """Where to read from. The mark itself is read again: others may have the same."""
        if entity not in since:
            return None
        mark = self._since[entity] = _parse(since[entity])
        if isinstance(mark, datetime):
            return mark - _OVERLAP
        return mark if isinstance(mark, int) else mark - timedelta(days=1)

    def _saw(self, entity: str, mark: Mark | None) -> None:
        if mark is None or _ahead(mark):
            return
        try:
            self._highest[entity] = max(mark, self._highest.get(entity, mark))
        except TypeError:
            raise SourceError(
                f"{entity}: the times in its watermark are not all of one kind") from None

    def watermarks(self, held: Mapping[str, Sequence[Any]]) -> Mapping[str, Watermark]:
        found = {}
        for entity in self._mappers:
            seen = [m for m in (self._since.get(entity), self._highest.get(entity))
                    if m is not None]
            if not seen:
                continue
            marks = [m for m in held.get(entity, ()) if m is not None]
            if len(marks) < len(held.get(entity, ())) and not self.unmarked_comes_again:
                if entity in self._since:
                    found[entity] = _write(min([self._since[entity], *marks]))
                continue
            try:
                found[entity] = _write(min([max(seen), *marks]))
            except TypeError:
                raise SourceError(f"{entity}: the source writes another kind of time in its "
                                  "watermark than before; run the sync with --full") from None
        return found


def _ahead(mark: Mark) -> bool:
    if isinstance(mark, datetime):
        return mark > datetime.now(mark.tzinfo) + _AHEAD
    return isinstance(mark, date) and mark > date.today() + _AHEAD


def _write(mark: Mark) -> Watermark:
    if isinstance(mark, datetime) and mark.tzinfo:
        mark = mark.astimezone(UTC)
    return str(mark) if isinstance(mark, int) else mark.isoformat()


def _parse(text: Watermark) -> Mark:
    if text.lstrip("-").isdigit():
        return int(text)
    return date.fromisoformat(text) if len(text) == 10 else datetime.fromisoformat(text)
