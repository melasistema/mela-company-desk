"""Keeps the index in step with the folders. The folders are only read.

A scan compares every file with what is indexed: a new or changed one is read, a moved one keeps its
id, one that is gone goes from the index. One with the same size and time is not even opened. Each
document is a transaction of its own, so a scan that is stopped goes on where it was.

The words of a document can be searched at once. Its embeddings follow, and so does the text of
scanned pages, which takes the longest.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from ..config.knowledge import add_months
from ..config.loader import Config
from ..db.settings import Database, DatabaseError
from ..i18n import LANGUAGES
from ..tools import NAMES
from . import register as registers
from .companies import Companies
from .embed import BATCH, Embedder, EmbedError, Refused, Server
from .extract import VERSION, Content, NotRead, programs
from .passages import Passage, passages
from .worker import Worker

#: What it connects as.
ROLES = ("doc_writer", "audit_writer")
# Any number does, as long as every scan asks for the same one.
_LOCK = 7_305_112_027
#: Problems kept with a run.
_KEPT = 200
_SYSTEM = frozenset({"thumbs.db", "desktop.ini", "system volume information"})
#: A document of these was not read to the end, and is read again where the program is.
_NEEDS = ("needs_ocr", "needs_converter")

#: The words of a passage in every language that ships, and as they are written.
_SEARCHED = " || ".join(
    f"to_tsvector('{name}', concat_ws(E'\\n', %(title)s::text, heading, text))"
    for name in dict.fromkeys(["simple", *(language.search for language in LANGUAGES.values())]))
#: A document is read again when any of this changes.
READER = f"{VERSION}/{hashlib.sha256(_SEARCHED.encode()).hexdigest()[:8]}"
_OCR = tuple(language.ocr for language in LANGUAGES.values())


class Busy(Exception):
    """Another scan is running."""


@dataclass
class Counts:
    files: int = 0
    new: int = 0
    changed: int = 0
    moved: int = 0
    deleted: int = 0


@dataclass
class Result:
    folders: dict[str, Counts] = field(default_factory=dict)
    #: Folder, path (empty: the folder itself) and what is wrong.
    problems: list[tuple[str, str, str]] = field(default_factory=list)
    embedded: int = 0
    #: Passages without an embedding, and why.
    waiting: int = 0
    embedding_problem: str | None = None

    @property
    def failed(self) -> bool:
        return any(not path for _, path, _ in self.problems)


@dataclass(frozen=True)
class _File:
    path: Path
    stat: os.stat_result

    @property
    def modified(self) -> datetime:
        return datetime.fromtimestamp(self.stat.st_mtime, UTC)


def files_in(folder: Path, leave_out: str | None = None) -> tuple[dict[str, _File], list[str]]:
    """Every file below a folder by its path, and the paths that could not be looked at.
    ``leave_out``: the register. Raises OSError if the folder itself cannot be read."""
    found: dict[str, _File] = {}
    closed: list[str] = []
    if not folder.is_dir():
        raise FileNotFoundError

    def note(error: OSError) -> None:
        where = Path(error.filename)
        if where == folder:
            raise error
        closed.append(_shown(where.relative_to(folder)))

    for parent, folders, names in os.walk(folder, onerror=note):
        folders[:] = sorted(name for name in folders if _ours(name))
        for name in sorted(names):
            path = Path(parent, name)
            if not _ours(name) or (leave_out and path == folder / leave_out):
                continue
            shown = _shown(path.relative_to(folder))
            try:
                # A link could lead out of the folder, into one with other readers.
                if path.is_symlink() or not path.is_file():
                    continue
                found[shown] = _File(path, path.stat())
            except OSError:
                closed.append(shown)
    return found, closed


def _ours(name: str) -> bool:
    # Hidden ones, those Office makes while a file is open, and those of a NAS or of Windows.
    return not name.startswith((".", "~$", "@", "#recycle", "$")) and name.lower() not in _SYSTEM


def _shown(path: Path) -> str:
    text = path.as_posix().encode("utf-8", "replace").decode()
    return unicodedata.normalize("NFC", text)


def scan(db: Database, config: Config, embedder: Embedder | None = None,
         report: Callable[[str], None] = lambda _: None) -> Result:
    """Raises :class:`Busy` and :class:`DatabaseError`."""
    if embedder is None and config.llm and config.llm.embeddings:
        embedder = Server(config.llm.embeddings)
    result = Result()
    with db.connect("doc_writer") as conn, db.connect("audit_writer") as audit:
        if conn.execute("SELECT pg_try_advisory_lock(%s)", (_LOCK,)).fetchone() != (True,):
            raise Busy("another scan is running")
        try:
            audit.execute("UPDATE audit.scan_runs SET status = 'failed', finished_at = now(), "
                          "error = 'the scan was interrupted' WHERE status = 'running'")
            row = audit.execute(
                "INSERT INTO audit.scan_runs DEFAULT VALUES RETURNING id").fetchone()
            assert row
        except (psycopg.errors.UndefinedTable, psycopg.errors.InsufficientPrivilege):
            raise DatabaseError("the database has no tables for documents yet; run "
                                "mela-company-desk db migrate") from None
        error = "stopped"
        try:
            _Scan(conn, config, embedder, result, report).run()
            error = ""
        except BaseException as e:
            error = f"stopped by {type(e).__name__}"
            raise
        finally:
            _finish(audit, row[0], result, error)
    return result


def _finish(audit: psycopg.Connection, run: int, result: Result, error: str) -> None:
    audit.execute(
        "UPDATE audit.scan_runs SET status = %s, finished_at = now(), counts = %s, problems = %s, "
        "error = %s WHERE id = %s",
        ("failed" if error or result.failed else "ok",
         Jsonb({"folders": {name: asdict(c) for name, c in result.folders.items()},
                "embedded": result.embedded, "waiting": result.waiting}),
         Jsonb([list(problem) for problem in result.problems[:_KEPT]]),
         error or result.embedding_problem, run))


class _Scan:
    def __init__(self, conn: psycopg.Connection, config: Config, embedder: Embedder | None,
                 result: Result, report: Callable[[str], None]) -> None:
        assert config.roles and config.roles.documents and config.company
        self.conn, self.config, self.embedder = conn, config, embedder
        self.result, self.report = result, report
        self.documents = config.roles.documents
        self.root = config.resolve(self.documents.path)
        self.programs = programs()
        #: As they were when this scan looked.
        self.files: dict[tuple[str, str], _File] = {}
        rows = conn.execute("SELECT id, name, vat_id, tax_id FROM core.companies ORDER BY id")
        self.companies = Companies(rows.fetchall(), config.company)

    def run(self) -> None:
        names = list(self.documents.folders)
        # One that is no longer in the config, which nobody can read since then.
        self.conn.execute("DELETE FROM docs.folders WHERE NOT name = ANY(%s)", (names,))
        for name in names:
            self.conn.execute("INSERT INTO docs.folders (name) VALUES (%s) ON CONFLICT DO NOTHING",
                              (name,))
        with Worker() as worker:
            for name in names:
                self.folder(name, worker)
            # After all folders: a register can replace a document in another one.
            self.apply_registers()
            self.name_companies()
            self.embed()
            if "needs_ocr" in self.programs and self.scanned_pages(worker):
                self.name_companies()
                self.embed()

    # -- the files ------------------------------------------------------------

    def folder(self, name: str, worker: Worker) -> None:
        counts = self.result.folders[name] = Counts()
        known = {row[1]: row for row in self.conn.execute(
            "SELECT id, path, size_bytes, modified_at, sha256, reader, status, problem "
            "FROM docs.documents WHERE folder = %s", (name,))}
        try:
            files, closed = files_in(self.root / name, self.register_of(name))
        except OSError:
            self.problem(name, "", "the folder cannot be read; nothing was changed")
            return
        if not files and known:
            # A share that is not mounted looks just like this.
            self.problem(name, "", "the folder is empty; nothing was deleted")
            return
        counts.files = len(files)
        self.files |= {(name, path): file for path, file in files.items()}
        for path in closed:
            self.problem(name, path, "cannot be opened")

        new: list[tuple[str, _File, bytes, str]] = []
        for path, file in files.items():
            row = known.get(path)
            if row and row[2:4] == (file.stat.st_size, file.modified) and not self.stale(row):
                continue
            try:
                sha = _hash(file.path)
            except OSError:
                self.problem(name, path, "cannot be opened")
                closed.append(path)
                continue
            if row is None:
                new.append((path, file, b"", sha))
            elif row[4] == sha and not self.stale(row):
                self.conn.execute("UPDATE docs.documents SET size_bytes = %s, modified_at = %s "
                                  "WHERE id = %s", (file.stat.st_size, file.modified, row[0]))
            else:
                self.index(name, path, file, sha, worker, row[0])
                counts.changed += 1

        gone = {path: row for path, row in known.items() if path not in files and not any(
            path == c or path.startswith(f"{c}/") for c in closed)}
        by_content: dict[str, list[str]] = {}
        for path, row in gone.items():
            if not self.stale(row):
                by_content.setdefault(row[4], []).append(path)
        for path, file, _, sha in new:
            if before := by_content.get(sha):
                old = before.pop()
                self.move(gone.pop(old)[0], old, path, file)
                counts.moved += 1
            else:
                self.index(name, path, file, sha, worker)
                counts.new += 1
        self.conn.execute("DELETE FROM docs.documents WHERE id = ANY(%s)",
                          ([row[0] for row in gone.values()],))
        counts.deleted = len(gone)

    def stale(self, row: Sequence[Any]) -> bool:
        """Read by an older version, or without a program that is here now."""
        *_, reader, status, problem = row
        return reader != READER or (
            status == "waiting" and problem == "needs_converter" and problem in self.programs)

    def move(self, id: int, before: str, path: str, file: _File) -> None:
        # The title follows if it was the name of the file. Without that, nothing is embedded again.
        with self.conn.transaction():
            self.conn.execute(
                "UPDATE docs.documents SET path = %(path)s, extension = %(extension)s, "
                "own_title = CASE WHEN own_title = %(before)s THEN %(title)s ELSE own_title END, "
                "size_bytes = %(size)s, modified_at = %(modified)s WHERE id = %(id)s", {
                    "path": path, "extension": _extension(path), "title": _title(path), "id": id,
                    "before": _title(before), "size": file.stat.st_size, "modified": file.modified})
            self.conn.execute("UPDATE docs.documents SET title = own_title WHERE id = %s "
                              "AND NOT curated", (id,))
            title = self.one("SELECT own_title FROM docs.documents WHERE id = %s", id)
            if title == _title(path) != _title(before):
                # It is part of what each passage is found by.
                self.conn.execute(
                    f"UPDATE docs.passages SET words = {_SEARCHED}, embedded_with = NULL "
                    "WHERE document_id = %(id)s AND ordinal > 0", {"id": id, "title": title})
            self.cards(id)

    def index(self, folder: str, path: str, file: _File, sha: str, worker: Worker,
              id: int | None = None, languages: Sequence[str] = ()) -> None:
        status, problem, content = "read", None, Content()
        try:
            if file.stat.st_size > self.documents.max_mb * 1024**2:
                raise NotRead("too_large")
            content = worker.read(file.path, languages)
            problem = content.problem
        except NotRead as e:
            problem = e.code
            status = ("name_only" if e.code == "name_only" else "no_text" if e.code == "no_text"
                      else "waiting" if e.code in _NEEDS else "unreadable")
            if status == "unreadable" and languages:  # what is not in pictures can still be read
                with contextlib.suppress(NotRead):
                    content = worker.read(file.path)
                    status, problem = "read", "no_ocr"
        found = passages(content.blocks)
        values = {
            "folder": folder, "path": path, "title": content.title or _title(path),
            "extension": _extension(path), "size": file.stat.st_size, "modified": file.modified,
            "sha": sha, "status": status, "problem": None if status == "name_only" else problem,
            "image": any(p.from_image for p in found), "pages": content.pages, "reader": READER,
            "id": id}
        with self.conn.transaction():
            if id is None:
                row = self.conn.execute(
                    "INSERT INTO docs.documents (folder, path, title, own_title, extension, "
                    "size_bytes, modified_at, sha256, status, problem, from_image, pages, reader) "
                    "VALUES (%(folder)s, %(path)s, %(title)s, %(title)s, %(extension)s, %(size)s, "
                    "%(modified)s, %(sha)s, %(status)s, %(problem)s, %(image)s, %(pages)s, "
                    "%(reader)s) RETURNING id", values).fetchone()
                assert row
                id = row[0]
            else:
                self.conn.execute(
                    "UPDATE docs.documents SET own_title = %(title)s, size_bytes = %(size)s, "
                    "title = CASE WHEN curated THEN title ELSE %(title)s END, "
                    "modified_at = %(modified)s, sha256 = %(sha)s, status = %(status)s, "
                    "problem = %(problem)s, from_image = %(image)s, pages = %(pages)s, "
                    "reader = %(reader)s, read_at = now() WHERE id = %(id)s", values)
                self.conn.execute("DELETE FROM docs.passages WHERE document_id = %s", (id,))
            for ordinal, passage in enumerate(found, start=1):
                self.passage(id, ordinal, passage, content.title or _title(path))
            self.cards(id)
            self.link(id)
        if status in ("unreadable", "waiting") or problem in ("cut", "no_ocr"):
            self.problem(folder, path, _PROBLEMS[problem or "damaged"])

    def passage(self, id: int, ordinal: int, passage: Passage, title: str) -> None:
        self.conn.execute(
            "INSERT INTO docs.passages (document_id, ordinal, page, heading, text, from_image, "
            f"words) SELECT %(id)s, %(ordinal)s, %(page)s, heading, text, %(image)s, {_SEARCHED} "
            "FROM (SELECT %(heading)s::text, %(text)s::text) p (heading, text)", {
                "id": id, "ordinal": ordinal, "page": passage.page, "heading": passage.heading,
                "text": passage.text, "image": passage.from_image, "title": title or None})

    def cards(self, id: int | None = None) -> None:
        """Passage 0, for a file that has no text to be found by, and for what a register says of
        one. The other passages have the file's own title, so a new register embeds only cards."""
        for id_, title, folder, path, description, status, curated, before in self.conn.execute(
                "SELECT d.id, d.title, d.folder, d.path, d.description, d.status, d.curated, "
                "p.text "
                "FROM docs.documents d LEFT JOIN docs.passages p "
                "ON p.document_id = d.id AND p.ordinal = 0 "
                "WHERE %(id)s::bigint IS NULL OR d.id = %(id)s", {"id": id}).fetchall():
            wanted = None
            if status != "read" or curated:
                name = path.replace("/", " / ").replace("_", " ")
                wanted = "\n".join(filter(None, (title, f"{folder} / {name}", description)))
            if wanted == before:
                continue
            self.conn.execute(
                "DELETE FROM docs.passages WHERE document_id = %s AND ordinal = 0", (id_,))
            if wanted:
                self.passage(id_, 0, Passage(wanted), "")

    def scanned_pages(self, worker: Worker) -> bool:
        waiting = self.conn.execute(
            "SELECT id, folder, path, sha256 FROM docs.documents WHERE problem = 'needs_ocr' "
            "ORDER BY curated DESC, modified_at DESC").fetchall()
        # The problem they had was noted before.
        noted = {(folder, path) for _, folder, path, _ in waiting}
        self.result.problems = [p for p in self.result.problems if p[:2] not in noted]
        for number, (id, folder, path, sha) in enumerate(waiting, start=1):
            self.report(f"recognizing the text of {folder}/{path} ({number} of {len(waiting)})")
            file = self.files.get((folder, path))
            try:
                # One that changed meanwhile waits for the next scan.
                if file and _hash(file.path) == sha:
                    self.index(folder, path, file, sha, worker, id, _OCR)
            except OSError:
                self.problem(folder, path, "cannot be opened")
        return bool(waiting)

    # -- the register ---------------------------------------------------------

    def register_of(self, folder: str) -> str | None:
        knowledge = self.config.knowledge
        return knowledge.register_file if knowledge and folder in knowledge.folders else None

    def apply_registers(self) -> None:
        """What the registers say, written onto the documents. Worked out in full every time."""
        said: dict[str, tuple[list[registers.Entry], list[registers.Problem]] | None] = {}
        for folder in self.documents.folders:
            said[folder] = [], []
            if name := self.register_of(folder):
                if folder not in self.result.folders or any(
                        f == folder and not path for f, path, _ in self.result.problems):
                    said[folder] = None  # the folder cannot be reached: nothing changes
                    continue
                said[folder] = self.read_register(folder, self.root / folder / name)
        with self.conn.transaction():
            kept = [folder for folder, found in said.items() if found is None]
            self.conn.execute(
                "UPDATE docs.documents SET curated = false, title = own_title, description = NULL, "
                "type = NULL, owner = NULL, version = NULL, draft = false, valid_from = NULL, "
                "review_by = NULL, used_with = '{}' WHERE curated AND NOT folder = ANY(%s)",
                (kept,))
            self.conn.execute(
                "UPDATE docs.documents d SET replaced_by = NULL FROM docs.documents n "
                "WHERE n.id = d.replaced_by AND NOT n.folder = ANY(%s)", (kept,))
            ids = {(folder, path): id for id, folder, path in self.conn.execute(
                "SELECT id, folder, path FROM docs.documents")}
            for folder, found in said.items():
                if found is not None:
                    self.apply(folder, *found, ids)
            self.cards()

    def read_register(self, folder: str, path: Path
                 ) -> tuple[list[registers.Entry], list[registers.Problem]] | None:
        assert self.config.knowledge
        if not path.exists():
            return [], [registers.Problem("no_register")]
        buttons = [a.id for _, _, a in self.config.desk.actions()] if self.config.desk else []
        try:
            return registers.read(path.read_bytes(), self.config.knowledge,
                                 [*NAMES, *self.config.tools, *buttons])
        except (registers.Unreadable, OSError) as e:
            problem = e.problem if isinstance(e, registers.Unreadable) else registers.Problem(
                "unreadable")
        self.problem(folder, path.name, "the register cannot be read; what it said before holds")
        self.conn.execute(
            "UPDATE docs.folders SET register_problems = %s WHERE name = %s",
            (Jsonb([asdict(problem)]), folder))
        return None

    def apply(self, folder: str, entries: Sequence[registers.Entry],
              problems: list[registers.Problem], ids: dict[tuple[str, str], int]) -> None:
        types = self.config.knowledge.types if self.config.knowledge else {}
        listed = []
        for entry in entries:
            id = ids.get((folder, entry.file))
            if id is None:
                problems.append(registers.Problem("not_there", entry.file))
                continue
            listed.append((id, entry))
            kind = types.get(entry.type or "")
            review = entry.review_by
            if review is None and entry.valid_from and kind and kind.review_every:
                review = add_months(entry.valid_from, kind.review_every)
            self.conn.execute(
                "UPDATE docs.documents SET curated = true, title = coalesce(%s, own_title), "
                "description = %s, type = %s, owner = %s, version = %s, draft = %s, "
                "valid_from = %s, review_by = %s, used_with = %s WHERE id = %s",
                (entry.title, entry.description, entry.type, entry.owner, entry.version,
                 entry.draft, entry.valid_from, review, entry.used_with, id))
        for id, entry in listed:
            for name in entry.replaces:
                problems += self.replace(folder, entry, id, name, ids)
        if self.register_of(folder):
            there = {id for id, _ in listed}
            problems += [registers.Problem("not_listed", path) for (f, path), id in ids.items()
                         if f == folder and id not in there] if entries else []
        self.conn.execute("UPDATE docs.folders SET register_problems = %s WHERE name = %s",
                          (Jsonb([asdict(p) for p in problems]), folder))

    def replace(self, folder: str, entry: registers.Entry, id: int, name: str,
                ids: dict[tuple[str, str], int]) -> Iterable[registers.Problem]:
        """A path in this folder, `folder/path` for another one, or a title in this folder."""
        path = registers.as_path(name)
        other, _, rest = path.partition("/")
        about = None
        if (folder, path) in ids:
            found = [ids[folder, path]]
        elif other in self.documents.folders and other != folder:
            about = other
            found = [ids[other, rest]] if (other, rest) in ids else []
        else:
            found = [row[0] for row in self.conn.execute(
                "SELECT id FROM docs.documents WHERE folder = %s AND id <> %s "
                "AND lower(%s) IN (lower(title), lower(own_title))", (folder, id, name))]
        if len(found) != 1:
            code = "replaces_several" if found else "replaces_nothing"
            yield registers.Problem(code, entry.file, name, about)
            return
        # A replaces B and B replaces A: both would be hidden.
        after: int | None = id
        while after is not None:
            if after == found[0]:
                yield registers.Problem("replaces_itself", entry.file, name, about)
                return
            after = self.one("SELECT replaced_by FROM docs.documents WHERE id = %s", after)
        self.conn.execute("UPDATE docs.documents SET replaced_by = %s WHERE id = %s",
                          (id, found[0]))

    # -- companies and embeddings ---------------------------------------------

    def name_companies(self) -> None:
        """Again for every document, if the companies are others than last time."""
        for (folder,) in self.conn.execute(
                "SELECT name FROM docs.folders WHERE companies_hash IS DISTINCT FROM %s",
                (self.companies.hash,)).fetchall():
            for (id,) in self.conn.execute("SELECT id FROM docs.documents WHERE folder = %s",
                                           (folder,)).fetchall():
                with self.conn.transaction():
                    self.link(id)
            self.conn.execute("UPDATE docs.folders SET companies_hash = %s WHERE name = %s",
                              (self.companies.hash, folder))

    def link(self, id: int) -> None:
        texts = [text for row in self.conn.execute(
            "SELECT path || E'\\n' || title FROM docs.documents WHERE id = %(id)s UNION ALL "
            "SELECT text FROM docs.passages WHERE document_id = %(id)s", {"id": id})
            for text in row]
        self.conn.execute("DELETE FROM docs.document_companies WHERE document_id = %s", (id,))
        self.conn.execute(
            "INSERT INTO docs.document_companies SELECT %s, unnest(%s::bigint[])",
            (id, sorted(self.companies.named_in(texts))))

    def embed(self) -> None:
        if self.embedder is None:
            return
        self.result.embedding_problem = None
        label, noted = self.embedder.label, time.monotonic()
        while True:
            rows = self.conn.execute(
                "SELECT p.id, concat_ws(E'\\n', CASE WHEN p.ordinal > 0 "
                "THEN d.own_title END, nullif(p.heading, d.own_title), p.text) "
                "FROM docs.passages p JOIN docs.documents d ON d.id = p.document_id "
                "WHERE p.embedded_with IS DISTINCT FROM %s ORDER BY d.curated DESC, p.id LIMIT %s",
                (label, BATCH)).fetchall()
            if not rows:
                break
            try:
                self.store([id for id, _ in rows], self.embedder.documents([t for _, t in rows]))
            except Refused as e:
                if not self.one_by_one(rows):
                    self.result.embedding_problem = str(e)
                    break
            except EmbedError as e:
                self.result.embedding_problem = str(e)
                break
            if time.monotonic() - noted > 30:
                noted = time.monotonic()
                self.report(f"{self.result.embedded} passages embedded")
        self.result.waiting = self.one(
            "SELECT count(*) FROM docs.passages WHERE embedded_with IS DISTINCT FROM %s", label)

    def one_by_one(self, rows: Sequence[tuple[int, str]]) -> bool:
        """Leaves out the texts that the model does not take. False: it takes none of them, so it
        is not about the texts."""
        assert self.embedder
        refused = []
        for id, text in rows:
            try:
                self.store([id], self.embedder.documents([text]))
            except Refused:
                refused.append(id)
        if len(refused) == len(rows) and len(rows) > 1:
            return False
        self.conn.execute("UPDATE docs.passages SET embedding = NULL, embedded_with = %s "
                          "WHERE id = ANY(%s)", (self.embedder.label, refused))
        return True

    def store(self, ids: Sequence[int], vectors: Sequence[str]) -> None:
        assert self.embedder
        with self.conn.transaction(), self.conn.cursor() as cur:
            cur.executemany(
                "UPDATE docs.passages SET embedding = %s::halfvec, embedded_with = %s "
                "WHERE id = %s",
                [(vector, self.embedder.label, id) for id, vector in zip(ids, vectors,
                                                                        strict=True)])
        self.result.embedded += len(ids)

    # -------------------------------------------------------------------------

    def one(self, query: Any, *params: object) -> Any:
        row = self.conn.execute(query, params).fetchone()
        assert row
        return row[0]

    def problem(self, folder: str, path: str, message: str) -> None:
        self.result.problems.append((folder, path, message))


#: For whoever runs the indexer. People find a text of the language files, `document.<problem>`.
_PROBLEMS = {
    "damaged": "cannot be read: it is damaged, or takes too much time or memory",
    "protected": "is protected with a password",
    "too_large": "is too large, so it is found by its name only",
    "cut": "is too long: only the first part can be searched",
    "no_ocr": "has scanned pages that could not be recognized",
    "needs_ocr": "has scanned pages, which only the indexer service can read",
    "needs_converter": "is in an old format, which only the indexer service can read",
}


def _hash(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _title(path: str) -> str:
    name = path.rpartition("/")[2]
    while name.lower().endswith(".p7m"):
        name = name[:-4]
    return Path(name).stem.replace("_", " ").strip() or name


def _extension(path: str) -> str:
    name = path.lower().removesuffix(".p7m")
    return Path(name).suffix.removeprefix(".")[:20]
