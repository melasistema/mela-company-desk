"""The text of a file, in blocks that know their page and heading.

It runs in a process of its own (``worker.py``), because the files come from anywhere. A file is
never changed: the programs that need one on disk get a copy.
"""

from __future__ import annotations

import csv
import email
import email.policy
import io
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from ..connectors.base import NotRead as BadSignature
from ..connectors.einvoice.p7m import signed_content

#: Raise it when this file or passages.py gives another result: every document is then read again.
VERSION = 1

#: Of all files packed in one document. An honest one stays far below.
_MAX_UNPACKED = 1024**3
#: Characters of one document, about 1,500 pages. The rest is left out, and that is said.
_MAX_TEXT = 4_000_000
#: A page with less is taken for a picture, if it has one.
_FEW = 20
_MAX_SIGNATURES = 4
_MAX_OCR_PAGES = 300


class NotRead(Exception):
    """``code``: `no_text`, `protected`, `damaged`, `too_large`, `name_only`, or the program that is
    missing: `needs_ocr`, `needs_converter`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Block:
    text: str
    page: int | None = None
    heading: str | None = None
    #: Recognized in a picture, where a digit can be read wrongly.
    from_image: bool = False


@dataclass
class Content:
    blocks: list[Block] = field(default_factory=list)
    #: Only a title that somebody wrote for people: the subject of an e-mail, the first heading.
    title: str | None = None
    pages: int | None = None
    #: `needs_ocr`: some pages are pictures and could not be read here. `cut`: it is too long.
    problem: str | None = None


def extract(data: bytes, name: str, languages: Sequence[str] = ()) -> Content:
    """``languages``: Tesseract's names of those to recognize in pictures. None: leave them."""
    data, name = _without_signature(data, name)
    extension = Path(name).suffix.lower()
    reader = _READERS.get(extension)
    if reader:
        if extension in _ZIPPED:
            _check_unpacked(data)
        found = reader(data)
    elif extension in _CONVERTED:
        converted = _converted(data, extension, _CONVERTED[extension])
        found = _READERS[f".{_CONVERTED[extension]}"](converted)
    elif extension in _IMAGES:
        found = Content(_recognized([data], languages), pages=1)
    else:
        raise NotRead("name_only")
    if extension == ".pdf":
        found = _with_scanned_pages(data, found, languages)
    return _tidy(found)


def programs() -> frozenset[str]:
    """What this machine can do besides: `needs_ocr`, `needs_converter`."""
    found = set()
    if shutil.which("tesseract") and shutil.which("pdftoppm"):
        found.add("needs_ocr")
    if shutil.which("soffice"):
        found.add("needs_converter")
    return frozenset(found)


def _without_signature(data: bytes, name: str) -> tuple[bytes, str]:
    for _ in range(_MAX_SIGNATURES):
        if not name.lower().endswith(".p7m"):
            return data, name
        try:
            data, name = signed_content(data), name[:-4]
        except BadSignature:
            raise NotRead("damaged") from None
    raise NotRead("damaged")


def _check_unpacked(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as found:
            if sum(item.file_size for item in found.infolist()) > _MAX_UNPACKED:
                raise NotRead("too_large")
    except zipfile.BadZipFile:
        # Word and Excel keep a file with a password in the old format.
        raise NotRead("protected" if data.startswith(b"\xd0\xcf\x11\xe0") else "damaged") from None


def _tidy(found: Content) -> Content:
    blocks, size = [], 0
    for block in found.blocks:
        text = _clean(block.text)
        if not text:
            continue
        if size + len(text) > _MAX_TEXT:
            found.problem = "cut"
            break
        size += len(text)
        heading = " ".join(_clean(block.heading or "").split())[:200] or None
        blocks.append(replace(block, text=text, heading=heading))
    found.blocks = blocks
    if not any(char.isalnum() for block in blocks for char in block.text):
        raise NotRead(found.problem or "no_text")
    found.title = " ".join(_clean(found.title or "").split())[:300] or None
    return found


def _clean(text: str) -> str:
    text = text.encode("utf-8", "replace").decode()
    text = text.replace("\0", "").replace("\u00ad", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?<=[^\W\d_])-\n(?=[^\W\d_A-Z])", "", text)  # a word cut in two
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


# -- plain text ---------------------------------------------------------------


def _decoded(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def _paragraphs(text: str, page: int | None = None, heading: str | None = None,
                from_image: bool = False) -> list[Block]:
    parts = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
    return [Block(part, page, heading, from_image) for part in parts if part.strip()]


def _text(data: bytes) -> Content:
    blocks: list[Block] = []
    heading = title = None
    for block in _paragraphs(_decoded(data)):
        if marked := re.match(r"\s*#{1,6} +(.+)", block.text):  # Markdown
            heading = marked[1].strip()
            title = title or (heading if not blocks else None)
        blocks.append(replace(block, heading=heading))
    return Content(blocks, title)


def _table(rows: Iterable[Sequence[Any]], page: int | None = None,
           heading: str | None = None) -> list[Block]:
    """Each row as "Heading: value; …", so that a passage does not lose the names of the columns."""
    filled = [[_cell(value) for value in row] for row in rows]
    filled = [row for row in filled if any(row)]
    if not filled:
        return []
    # A title above the table has one cell, and the headings are the first row with more.
    start = next((i for i, row in enumerate(filled) if sum(map(bool, row)) > 1), 0)
    names = filled[start]
    blocks = [Block("; ".join(filter(None, row)), page, heading) for row in filled[:start]]
    for row in filled[start + 1:]:
        cells = [f"{names[i]}: {value}" if i < len(names) and names[i] else value
                 for i, value in enumerate(row) if value]
        blocks.append(Block("; ".join(cells), page, heading))
    return blocks if len(filled) > start + 1 else [
        *blocks, Block("; ".join(filter(None, names)), page, heading)]


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if hasattr(value, "hour") and hasattr(value, "date") and not (
            value.hour or value.minute or value.second):
        value = value.date()
    return " ".join(str(value).split())


def _csv(data: bytes) -> Content:
    text = _decoded(data)
    try:
        dialect: Any = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return Content(_table(csv.reader(io.StringIO(text), dialect)))


class _Html(HTMLParser):
    _HIDDEN = frozenset({"script", "style", "head", "template"})
    _NEW_LINE = frozenset({"p", "div", "br", "li", "tr", "table", "section", "article",
                           "h1", "h2", "h3", "h4", "h5", "h6"})

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title = ""
        self._hidden = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: object) -> None:
        self._in_title = tag == "title"
        # <head> is often not closed, and <body> ends it.
        self._hidden = 0 if tag == "body" else self._hidden + (tag in self._HIDDEN)
        if tag in self._NEW_LINE:
            self.parts.append("\n" if tag == "br" else "\n\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        self._in_title = False
        if tag in self._HIDDEN and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._hidden:
            self.parts.append(data)


def _from_html(text: str) -> tuple[str, str | None]:
    parser = _Html()
    parser.feed(text)
    parser.close()
    return "".join(parser.parts), parser.title.strip() or None


def _html(data: bytes) -> Content:
    text, title = _from_html(_decoded(data))
    return Content(_paragraphs(text), title)


# -- e-mail -------------------------------------------------------------------


def _mail(headers: Sequence[tuple[str, str]], body: str, attached: Sequence[str]) -> Content:
    subject = dict(headers).get("Subject") or None
    top = "\n".join(f"{name}: {value}" for name, value in headers if value)
    blocks = [Block(top, None, subject), *_paragraphs(body, None, subject)]
    if attached:
        blocks.append(Block(f"Attachments: {', '.join(attached)}", None, subject))
    return Content(blocks, subject)


def _eml(data: bytes) -> Content:
    message = email.message_from_bytes(data, policy=email.policy.default)
    body = message.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        try:
            text = body.get_content()
        except (LookupError, UnicodeError):  # a character set that nobody knows
            raw = body.get_payload(decode=True)
            text = _decoded(raw) if isinstance(raw, bytes) else ""
        if body.get_content_type() == "text/html":
            text = _from_html(text)[0]
    return _mail([(name, str(message.get(name, "") or "")) for name in
                  ("From", "To", "Cc", "Date", "Subject")], text,
                 [name for part in message.iter_attachments() if (name := part.get_filename())])


def _msg(data: bytes) -> Content:
    """A message saved by Outlook. The numbers are those of its properties in [MS-OXPROPS]."""
    import olefile  # type: ignore[import-untyped]

    with olefile.OleFileIO(io.BytesIO(data)) as file:
        def text(number: str, storage: str = "") -> str:
            for kind, encoding in (("001F", "utf-16-le"), ("001E", "cp1252")):
                path = f"{storage}__substg1.0_{number}{kind}"
                if file.exists(path):
                    raw: bytes = file.openstream(path).read()
                    return raw.decode(encoding, "replace").rstrip("\0")
            return ""

        body = text("1000")
        if not body.strip() and file.exists("__substg1.0_10130102"):
            body = _from_html(_decoded(file.openstream("__substg1.0_10130102").read()))[0]
        attached = [text("3707", f"{entry[0]}/") or text("3001", f"{entry[0]}/")
                    for entry in file.listdir(streams=False, storages=True)
                    if len(entry) == 1 and entry[0].startswith("__attach_version1.0_")]
        return _mail([("From", " ".join(filter(None, (text("0C1A"), text("5D01"))))),
                      ("To", text("0E04")), ("Cc", text("0E03")), ("Date", _sent(file)),
                      ("Subject", text("0037"))], body, [name for name in attached if name])


def _sent(file: Any) -> str:
    from datetime import UTC, datetime, timedelta

    raw = file.openstream("__properties_version1.0").read() if file.exists(
        "__properties_version1.0") else b""
    for i in range(32, len(raw) - 15, 16):
        # When it was sent, as a number of 100 nanoseconds since 1601.
        if int.from_bytes(raw[i:i + 4], "little") == 0x00390040:
            ticks = int.from_bytes(raw[i + 8:i + 16], "little")
            try:
                sent = datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=ticks // 10)
            except OverflowError:
                return ""
            return f"{sent:%Y-%m-%d %H:%M} UTC"
    return ""


# -- office -------------------------------------------------------------------


def _docx(data: bytes) -> Content:
    import docx
    from docx.table import Table

    document = docx.Document(io.BytesIO(data))
    blocks: list[Block] = []
    heading = None
    for item in document.iter_inner_content():  # paragraphs and tables, as they come
        if isinstance(item, Table):
            blocks += _table(([cell.text for cell in _once(row.cells)] for row in item.rows),
                             None, heading)
            continue
        text = item.text.strip()
        if not text:
            continue
        style = (item.style.name or "").lower() if item.style is not None else ""
        if style.startswith("heading") or style == "title":
            heading = text
        blocks.append(Block(text, None, heading))
    return Content(blocks)


def _once(cells: Iterable[Any]) -> list[Any]:
    """A merged cell comes once for each column it covers."""
    found: list[Any] = []
    for cell in cells:
        if not found or cell._tc is not found[-1]._tc:
            found.append(cell)
    return found


def _xlsx(data: bytes) -> Content:
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    blocks: list[Block] = []
    for number, sheet in enumerate(book.worksheets, start=1):
        blocks += _table(sheet.iter_rows(values_only=True), number, sheet.title)
    return Content(blocks, pages=len(book.worksheets))


def _pptx(data: bytes) -> Content:
    from pptx import Presentation

    show = Presentation(io.BytesIO(data))
    blocks = []
    for number, slide in enumerate(show.slides, start=1):
        title = slide.shapes.title
        heading = title.text_frame.text if title is not None else None
        texts = list(_shapes(slide.shapes))
        if slide.has_notes_slide and (notes := slide.notes_slide.notes_text_frame) is not None:
            texts.append(notes.text)
        blocks += [Block(text, number, heading) for text in texts if text.strip()]
    return Content(blocks, pages=len(show.slides))


def _shapes(shapes: Iterable[Any]) -> Iterable[str]:
    for shape in shapes:
        if hasattr(shape, "shapes"):  # a group
            yield from _shapes(shape.shapes)
        elif shape.has_text_frame:
            yield shape.text_frame.text
        elif getattr(shape, "has_table", False):
            rows = ([cell.text for cell in row.cells] for row in shape.table.rows)
            yield from (block.text for block in _table(rows))


def _converted(data: bytes, extension: str, target: str) -> bytes:
    """A copy in a newer format, made by LibreOffice. It does not run macros."""
    if not shutil.which("soffice"):
        raise NotRead("needs_converter")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder, f"file{extension}")
        source.write_bytes(data)
        # With a profile of its own: two that share one do not run at the same time.
        subprocess.run(
            ["soffice", f"-env:UserInstallation=file://{folder}/profile", "--headless",
             "--norestore", "--convert-to", target, "--outdir", f"{folder}/out", str(source)],
            check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        made = Path(folder, "out", f"file.{target}")
        if not made.is_file():
            raise NotRead("damaged")
        return made.read_bytes()


# -- PDF and pictures ---------------------------------------------------------


def _pdf(data: bytes) -> Content:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise NotRead("protected")
    pages = [(page.extract_text() or "").split("\n") for page in reader.pages]
    repeated = _running_lines(pages)
    blocks = []
    for number, lines in enumerate(pages, start=1):
        edge = _edge(lines)
        kept = [line for i, line in enumerate(lines)
                if i not in edge or _shape(line, number, len(pages)) not in repeated]
        blocks += _paragraphs("\n".join(kept), number)
    return Content(blocks, pages=len(pages))


def _edge(lines: Sequence[str]) -> set[int]:
    filled = [i for i, line in enumerate(lines) if line.strip()]
    return {*filled[:2], *filled[-2:]}


def _shape(line: str, page: int, pages: int) -> str:
    """The same for "Page 3 of 7" and "Page 4 of 7". Other numbers stay: a row of a table that
    differs only in its figures is no footer."""
    return re.sub(rf"\b(?:{page}|{pages})\b", "#", line.strip().lower())


def _running_lines(pages: Sequence[Sequence[str]]) -> set[str]:
    """Headers and footers: the same line at the edge of most pages. In a passage they are
    noise."""
    numbers = {"#", "#/#", "# / #"}
    if len(pages) < 3:
        return numbers
    seen: dict[str, int] = {}
    for number, lines in enumerate(pages, start=1):
        for shape in {_shape(lines[i], number, len(pages)) for i in _edge(lines)}:
            seen[shape] = seen.get(shape, 0) + 1
    return numbers | {
        shape for shape, count in seen.items() if count >= max(3, len(pages) * 0.6)}


def _with_scanned_pages(data: bytes, found: Content, languages: Sequence[str]) -> Content:
    scanned = _pages_without_text(data, found)
    if not scanned:
        return found
    if not languages or "needs_ocr" not in programs():
        found.problem = "needs_ocr"
        return found
    read = _recognized((_picture(data, page) for page in scanned[:_MAX_OCR_PAGES]), languages,
                       scanned)
    # In the order of the pages.
    found.blocks = sorted([*found.blocks, *read], key=lambda block: block.page or 0)
    if len(scanned) > _MAX_OCR_PAGES:
        found.problem = "cut"
    return found


def _pages_without_text(data: bytes, found: Content) -> list[int]:
    from pypdf import PdfReader

    length: dict[int, int] = {}
    for block in found.blocks:
        length[block.page or 0] = length.get(block.page or 0, 0) + len(block.text.strip())
    empty = [n for n in range(1, (found.pages or 0) + 1) if length.get(n, 0) < _FEW]
    if not empty:
        return []
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        reader.decrypt("")
    return [n for n in empty if _has_picture(reader.pages[n - 1].get("/Resources"))]


def _has_picture(resources: Any, depth: int = 0) -> bool:
    resources = resources.get_object() if resources is not None else {}
    objects = resources.get("/XObject")
    for item in (objects.get_object() if objects is not None else {}).values():
        item = item.get_object()
        if item.get("/Subtype") == "/Image":
            return True
        # A scanner may put the picture into a form.
        if depth < 3 and item.get("/Subtype") == "/Form" and _has_picture(
                item.get("/Resources"), depth + 1):
            return True
    return False


def _picture(data: bytes, page: int) -> bytes:
    return subprocess.run(
        ["pdftoppm", "-f", str(page), "-l", str(page), "-r", "200", "-gray", "-png", "-"],
        input=data, check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def _recognized(pictures: Iterable[bytes], languages: Sequence[str],
                pages: Sequence[int] = ()) -> list[Block]:
    if not languages or "needs_ocr" not in programs():
        raise NotRead("needs_ocr")
    blocks = []
    for i, picture in enumerate(pictures):
        text = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "+".join(languages)], input=picture,
            check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
        blocks += _paragraphs(text.decode("utf-8", "replace"), pages[i] if pages else 1,
                              from_image=True)
    return blocks


_READERS: dict[str, Callable[[bytes], Content]] = {
    ".txt": _text, ".md": _text, ".csv": _csv, ".tsv": _csv, ".html": _html, ".htm": _html,
    ".eml": _eml, ".msg": _msg, ".docx": _docx, ".docm": _docx, ".xlsx": _xlsx, ".xlsm": _xlsx,
    ".pptx": _pptx, ".pdf": _pdf,
}
_ZIPPED = frozenset({".docx", ".docm", ".xlsx", ".xlsm", ".pptx"})
#: What LibreOffice makes of an older or another format.
_CONVERTED = {".doc": "docx", ".odt": "docx", ".rtf": "docx", ".xls": "xlsx", ".ods": "xlsx",
              ".ppt": "pptx", ".odp": "pptx"}
_IMAGES = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff"})
