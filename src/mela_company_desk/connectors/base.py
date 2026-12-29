"""What a connector is.

A connector reads one source system and hands over rows shaped like the canonical model. It
never gets a database connection: :mod:`.sync` writes the rows to ``staging``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Protocol

from ..config.company import Company
from ..config.connectors import ConnectorBase

#: Where a sync continues from, as text. Only the connector knows what it means.
Watermark = str
Value = str | int | Decimal | date | None


class SourceError(Exception):
    """The source cannot be read at all. The message is for a person, and holds no secret."""


class NotRead(Exception):
    """One record that is left out. The reason never repeats a value from the source."""

    def __init__(self, reason: str, field: str = "", *, skipped: bool = False,
                 source_id: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.field = field
        #: Left out on purpose, so there is nothing to repair.
        self.skipped = skipped
        self.source_id = source_id


@dataclass(frozen=True)
class SourceInfo:
    """What a source holds right now, one line each."""

    found: Sequence[str]


@dataclass(frozen=True)
class RawRecord:
    entity: str
    #: Where it is in the source, such as a file and a line.
    origin: str
    data: Any
    #: When it was last changed, for a source that is read from a watermark: a time, a day or a
    #: number that only grows. A rejected record holds the watermark back to it.
    mark: Any = None


@dataclass(frozen=True)
class StagingRow:
    entity: str
    source_id: str
    #: By the field names of the canonical model. A reference holds the source's own id.
    values: Mapping[str, Value]
    #: Of two rows with the same id, the one with the higher rank counts. If they have the same
    #: rank and differ, the second is rejected.
    rank: tuple[Any, ...] = ()
    #: Values it lacks are taken from a row with a lower rank: not every invoice, for example,
    #: says everything about its supplier.
    partial: bool = False


@dataclass(frozen=True)
class Setting:
    """What a connector knows of the company it reads for."""

    company: Company
    #: The config folder. A relative path in a connector's file starts here.
    folder: Path = field(default_factory=Path)


class Connector(Protocol):
    kind: ClassVar[str]
    #: The model its YAML file is validated with.
    settings: ClassVar[type[ConnectorBase]]

    def __init__(self, settings: Any, setting: Setting) -> None: ...

    @property
    def entities(self) -> Sequence[str]:
        """The entities it provides."""
        ...

    def discover(self) -> SourceInfo:
        """What it can read, or :class:`SourceError`. Used by ``config check``."""
        ...

    def extract(self, since: Mapping[str, Watermark]) -> Iterator[RawRecord]:
        """The records changed since the watermark of each entity, or all of them for an entity
        that has none."""
        ...

    def map(self, record: RawRecord) -> list[StagingRow]:
        """The rows of a record, or :class:`NotRead`."""
        ...

    def watermarks(self, held: Mapping[str, Sequence[Any]]) -> Mapping[str, Watermark]:
        """Where the next sync continues, asked once ``extract`` is finished. ``held`` are the
        marks of the rejected records of each entity. The next sync has to read those again."""
        ...
