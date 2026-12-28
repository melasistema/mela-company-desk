"""``kind: file``: CSV and XLSX exports in a folder.

Every matching file is read on every sync. A file's date cannot tell what is new, because a
file is often copied in with an older one.
"""

from __future__ import annotations

import csv
import warnings
import zipfile
from collections.abc import Generator, Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

from openpyxl import load_workbook

from ..config.connectors import ConnectorBase, FileConnector, FileEntity
from ..config.errors import suggestion
from .base import NotRead, RawRecord, Setting, SourceError, SourceInfo, StagingRow, Watermark
from .mapping import Cell, CellError, Mapper, Record

#: Unpacked. A small XLSX can be made to unpack to far more than the memory.
_MAX_XLSX = 1024**3


@dataclass(frozen=True)
class _Batch:
    """The rows of one file that share an id."""

    rows: Sequence[Record]
    rank: tuple[object, ...]


class FileReader:
    kind: ClassVar[str] = "file"
    settings: ClassVar[type[ConnectorBase]] = FileConnector

    def __init__(self, settings: FileConnector, setting: Setting) -> None:
        self._settings = settings
        self._folder = setting.folder / settings.path
        self._mappers: dict[str, Mapper] = {entity: Mapper(entity, mapping)
                         for entity, mapping in settings.entities.items()}

    @property
    def entities(self) -> Sequence[str]:
        return list(self._mappers)

    def discover(self) -> SourceInfo:
        found = []
        for entity, mapping in self._settings.entities.items():
            files = self._files(mapping)
            for path in files:
                with closing(self._read(path, mapping, self._mappers[entity].columns)) as rows:
                    next(rows, None)
            found.append(f"{entity}: {len(files)} file{'s' if len(files) > 1 else ''}")
        return SourceInfo(found)

    def extract(self, since: Mapping[str, Watermark]) -> Iterator[RawRecord]:
        for entity, mapping in self._settings.entities.items():
            mapper = self._mappers[entity]
            files = self._files(mapping)
            empty = True
            for path in files:
                for record in self._records(path, mapping, mapper):
                    empty = False
                    yield record
            if empty:
                raise SourceError(f"{entity}: no rows in {_names(files)}")

    def map(self, record: RawRecord) -> list[StagingRow]:
        if isinstance(record.data, NotRead):
            raise record.data
        batch: _Batch = record.data
        return [self._mappers[record.entity].row(batch.rows, batch.rank)]

    def watermarks(self) -> Mapping[str, Watermark]:
        return {}

    def _records(self, path: Path, mapping: FileEntity, mapper: Mapper) -> Iterator[RawRecord]:
        entity = mapper.entity
        stat = path.stat()
        rank = (stat.st_mtime_ns, path.name)
        # An invoice that is there twice has to be seen as a whole: half of it, or the first of
        # two versions, would be a wrong amount.
        together = mapper.sums or entity == "invoices"
        batches: dict[str, tuple[str, list[Record]]] = {}
        for line, row in self._read(path, mapping, mapper.columns):
            origin = f"{path.name}:{line}"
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
                        f"{origin}: {e.reason}, so the totals of {entity} cannot be added up"
                    ) from None
                yield RawRecord(entity, origin, e)
                continue
            if together:
                batches.setdefault(key, (origin, []))[1].append(row)
            else:
                yield RawRecord(entity, origin, _Batch([row], rank))
        for origin, rows in batches.values():
            yield RawRecord(entity, origin, _Batch(rows, rank))

    # -- files ----------------------------------------------------------------

    def _files(self, mapping: FileEntity) -> list[Path]:
        folder = self._settings.path
        try:
            if not self._folder.is_dir():
                raise SourceError(f"the folder {folder} does not exist")
            # Hidden files, and the ones a spreadsheet program makes while a file is open.
            files = [p for p in self._folder.glob(mapping.file)
                     if p.is_file() and not p.name.startswith((".", "~$"))]
        except OSError as e:
            raise SourceError(f"the folder {folder} cannot be read ({e.strerror})") from None
        if not files:
            raise SourceError(f"no file in {folder} matches {mapping.file}")
        return sorted(files, key=lambda p: p.name)

    def _read(self, path: Path, mapping: FileEntity,
              needed: Sequence[str]) -> Generator[tuple[int, Record | NotRead]]:
        """Each row with its line, by column name."""
        read = self._csv(path) if self._settings.format == "csv" else self._xlsx(path, mapping)
        with closing(read) as lines:
            _, header = next(lines, (0, []))
            names = [_name(cell) for cell in header]
            for column in needed:
                if names.count(column) != 1:
                    raise SourceError(self._column_problem(path, column, names))
            places = {column: names.index(column) for column in needed}
            for line, cells in lines:
                if not any(cell not in (None, "") for cell in cells):
                    continue
                if len(cells) != len(names):
                    yield line, NotRead(
                        f"the row has {len(cells)} values for {len(names)} columns")
                    continue
                yield line, {column: cells[place] for column, place in places.items()}

    def _column_problem(self, path: Path, column: str, names: Sequence[str]) -> str:
        if column in names:
            return f'{path.name} has more than one column "{column}"'
        message = f'{path.name} has no column "{column}"{suggestion(column, names)}'
        if self._settings.format == "csv" and len(names) == 1:
            return f"{message}. It has a single column, so `delimiter` may be another one"
        return f"{message}. Its columns: {', '.join(n for n in names if n)[:300] or 'none'}"

    def _csv(self, path: Path) -> Generator[tuple[int, list[Cell]]]:
        encoding = self._settings.encoding
        try:
            # -sig: a mark that Excel puts first would become part of the first column's name.
            with path.open(encoding="utf-8-sig" if encoding == "utf-8" else encoding,
                           newline="") as f:
                # strict: a quote that is never closed would swallow the rest of the file.
                reader = csv.reader(f, delimiter=self._settings.delimiter, strict=True)
                line = 1
                for cells in reader:
                    yield line, list(cells)
                    line = reader.line_num + 1
        except UnicodeError:
            raise SourceError(f"{path.name} is not {encoding} text; set `encoding`") from None
        except csv.Error as e:
            raise SourceError(f"{path.name}, line {line}: not valid CSV ({e})") from None
        except OSError as e:
            raise SourceError(f"{path.name} cannot be read ({e.strerror})") from None

    def _xlsx(self, path: Path, mapping: FileEntity) -> Generator[tuple[int, list[Cell]]]:
        try:
            with zipfile.ZipFile(path) as archive:
                if sum(part.file_size for part in archive.infolist()) > _MAX_XLSX:
                    raise SourceError(f"{path.name} is too large")
            with warnings.catch_warnings():  # about styles, which are not read
                warnings.simplefilter("ignore")
                book = load_workbook(path, read_only=True, data_only=True)
        except SourceError:
            raise
        except Exception as e:  # a damaged file fails in many ways
            raise SourceError(f"{path.name} is not a readable XLSX file "
                              f"({type(e).__name__})") from None
        with closing(book):
            names = [sheet.title for sheet in book.worksheets]
            if mapping.sheet is not None and mapping.sheet not in names:
                raise SourceError(f'{path.name} has no sheet "{mapping.sheet}"'
                                  f"{suggestion(mapping.sheet, names)}")
            if not names:
                raise SourceError(f"{path.name} has no sheet")
            sheet = book[mapping.sheet or names[0]]
            # Some programs write a wrong size, and rows beyond it would be lost.
            sheet.reset_dimensions()
            width = 0
            try:
                for line, row in enumerate(sheet.iter_rows(), start=1):
                    cells = [_cell(cell.value, cell.data_type) for cell in row]
                    while cells and cells[-1] is None:
                        cells.pop()
                    width = width or len(cells)
                    yield line, cells + [None] * (width - len(cells))
            except (zipfile.BadZipFile, ValueError, KeyError, SyntaxError) as e:
                raise SourceError(f"{path.name} is damaged ({type(e).__name__})") from None


def _cell(value: object, kind: str) -> Cell:
    if kind == "e":
        return CellError()
    if isinstance(value, float):
        return Decimal(repr(value))
    if value is None or isinstance(value, str | bool | int | date):
        return value
    return str(value)


def _name(cell: Cell) -> str:
    return "" if cell is None or isinstance(cell, CellError) else str(cell).strip()


def _names(files: Sequence[Path]) -> str:
    return ", ".join(p.name for p in files[:3]) + (" and others" if len(files) > 3 else "")
