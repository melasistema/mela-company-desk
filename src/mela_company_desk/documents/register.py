"""The register: a spreadsheet at the root of a folder, that lists its reference documents.

People keep it, as a quality manager does for ISO 9001, and it is only read. The headings can be in
any language that ships, in any order; other columns are left alone.
"""

from __future__ import annotations

import io
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..config.knowledge import Knowledge
from ..i18n import LANGUAGES

COLUMNS = ("file", "title", "description", "type", "owner", "version", "status", "valid_from",
           "review_by", "replaces", "used_with")


@dataclass(frozen=True)
class Problem:
    """Something in the register that a person should mend. ``code`` is a text of the language
    files, `register.<code>`."""

    code: str
    file: str = ""
    detail: str = ""
    #: It tells something about another folder, so only whoever may read that one is told.
    about: str | None = None


@dataclass
class Entry:
    file: str
    title: str | None = None
    description: str | None = None
    type: str | None = None
    owner: str | None = None
    version: str | None = None
    draft: bool = False
    valid_from: date | None = None
    review_by: date | None = None
    replaces: list[str] = field(default_factory=list)
    used_with: list[str] = field(default_factory=list)


class Unreadable(Exception):
    """``problem`` says why. What the register said before still holds."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.problem = Problem(code)


def fold(text: str) -> str:
    """'Da rivedere entro:' and 'DA RIVEDERE ENTRO' are the same."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[\W_]+", " ", plain.casefold()).split())


def as_path(text: str) -> str:
    """A path as the index has it. Excel and macOS do not write an accent in the same way."""
    text = unicodedata.normalize("NFC", text.strip().replace("\\", "/"))
    return "/".join(part for part in text.split("/") if part not in ("", "."))


def _said(key: str) -> set[str]:
    return {fold(word) for language in LANGUAGES.values()
            for word in getattr(language.register_words, key)}


_HEADINGS = {key: _said(key) for key in COLUMNS}
_APPROVED, _DRAFT = _said("approved"), _said("draft")


def read(data: bytes, knowledge: Knowledge, tools: Iterable[str]
         ) -> tuple[list[Entry], list[Problem]]:
    """``tools``: the names of tools and buttons, for `used with`."""
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        rows = [list(row) for row in book.worksheets[0].iter_rows(values_only=True)]
    except Exception:  # whatever openpyxl finds in a file that is damaged or half written
        raise Unreadable("unreadable") from None
    places = _places(rows[0] if rows else [])
    if "file" not in places:
        raise Unreadable("no_file_column")

    types = _types(knowledge)
    known = {name.casefold(): name for name in tools}
    entries: dict[str, Entry] = {}
    problems: list[Problem] = []
    for row in rows[1:]:
        given = {key: row[i] for key, i in places.items() if i < len(row)}
        said = {key: _text(value) for key, value in given.items()}
        file = as_path(said.get("file") or "")
        if not file:
            continue
        if file in entries:
            problems.append(Problem("listed_twice", file))
            continue
        entry = entries[file] = Entry(
            file, said.get("title"), said.get("description"), None, said.get("owner"),
            said.get("version"))
        if status := said.get("status"):
            entry.draft = fold(status) not in _APPROVED
            if entry.draft and fold(status) not in _DRAFT:
                problems.append(Problem("unknown_status", file, status))
        if kind := said.get("type"):
            entry.type = types.get(fold(kind))
            if entry.type is None:
                problems.append(Problem("unknown_type", file, kind))
        for key in ("valid_from", "review_by"):
            try:
                setattr(entry, key, _date(given.get(key)))
            except ValueError:
                problems.append(Problem("not_a_date", file, said.get(key) or ""))
        entry.replaces = _several(given.get("replaces"))
        for name in _several(given.get("used_with")):
            if name.casefold() in known:
                entry.used_with.append(known[name.casefold()])
            else:
                problems.append(Problem("unknown_tool", file, name))
    return list(entries.values()), problems


def _places(headings: Sequence[object]) -> dict[str, int]:
    found: dict[str, int] = {}
    for i, heading in enumerate(headings):
        for key, words in _HEADINGS.items():
            if heading is not None and fold(str(heading)) in words:
                found.setdefault(key, i)
    return found


def _types(knowledge: Knowledge) -> Mapping[str, str]:
    """A type by its name in the config, or by its title in any language."""
    return {fold(word): name for name, settings in knowledge.types.items()
            for word in (name, *settings.title.values())}


def _text(value: object) -> str | None:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        value = value.date()
    text = "" if value is None else " ".join(str(value).split()).replace("\0", "")
    return text[:500] or None


def _several(value: object) -> list[str]:
    """Separated by semicolons, or on lines of their own in the cell."""
    parts = re.split(r"[;\n]", "" if value is None else str(value))
    return [part for given in parts if (part := _text(given))]


def _date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    if text is None:
        return None
    for form in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, form).date()
        except ValueError:
            continue
    raise ValueError(text)


# -- a first register ---------------------------------------------------------


def start(files: Sequence[str], entries: Sequence[Entry], knowledge: Knowledge,
          language: str) -> bytes:
    """A register to complete by hand: what is known already, then every other file."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    words = LANGUAGES[language].register_words
    known = {entry.file: entry for entry in entries}
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    rows: list[list[Any]] = [[getattr(words, key)[0] for key in COLUMNS]]
    for file in [*known, *(f for f in files if f not in known)]:
        entry = known.get(file, Entry(file, Path(file).stem))
        kind = knowledge.types.get(entry.type or "")
        rows.append([
            file, entry.title, entry.description, kind.title.get(language) if kind else None,
            entry.owner, entry.version,
            (words.draft if entry.draft else words.approved)[0] if file in known else None,
            entry.valid_from, entry.review_by, "; ".join(entry.replaces),
            "; ".join(entry.used_with)])
    for y, row in enumerate(rows, start=1):
        for x, value in enumerate(row, start=1):
            cell = sheet.cell(y, x, value or None)
            if isinstance(value, str):
                cell.data_type = "s"  # a file called "=SUM(…)" is no formula
            if y == 1:
                cell.font = Font(bold=True)
    for x, key in enumerate(COLUMNS, start=1):
        sheet.column_dimensions[get_column_letter(x)].width = 45 if key == "file" else 20
    sheet.freeze_panes = "B2"
    for key, choices in (
            ("type", [kind.title.get(language, name) for name, kind in knowledge.types.items()]),
            ("status", [words.approved[0], words.draft[0]])):
        listed = ",".join(choices)
        # What a drop-down list can hold.
        if choices and len(listed) <= 255 and not any("," in c or '"' in c for c in choices):
            rule = DataValidation(type="list", formula1=f'"{listed}"', allow_blank=True)
            letter = get_column_letter(COLUMNS.index(key) + 1)
            rule.add(f"{letter}2:{letter}5000")
            sheet.add_data_validation(rule)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
