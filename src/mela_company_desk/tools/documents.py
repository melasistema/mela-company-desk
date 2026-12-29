"""The company's documents: found by words and by meaning, read, listed, and what needs doing.

Every query has the folders that the caller may read in its WHERE clause. A document in another
one is never returned, counted or hinted at, not by a register either.

A figure from a document is a quote with its source. What was spent or is owed comes from the other
tools.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from datetime import date
from typing import Any

from pydantic import Field

from ..config.llm import Embeddings
from ..config.loader import Config
from ..documents.embed import Embedder, EmbedError, Refused, Server
from ..i18n import LANGUAGES
from .common import with_notes
from .registry import MAX_CHARS, Args, Result, Run, Tool, ToolError

#: Passages for a model. It reads them again at every later step, so more make it slow.
_MOST = 5
#: Hits for a person, one per document.
_HITS = 30
#: Of each of the two searches, before they are put together.
_CANDIDATES = 40
#: An approved reference document counts this much more, but only where it fits about as well as
#: the best one. Given to all, it put the company profile before the contract that was asked for.
_CURATED = 1.5
_AS_WELL = 0.03
#: Passages so much farther in meaning than the best one are noise, unless they have all the words
#: or the code that was looked for.
_FAR = 0.2
#: Characters of a passage that a person sees in a list.
_EXCERPT = 240

# n is a document that replaces d, and does so today.
_IN_FORCE = "(NOT n.draft AND (n.valid_from IS NULL OR n.valid_from <= CURRENT_DATE))"
_REPLACED = f"""EXISTS (SELECT FROM docs.documents n
    WHERE n.id = d.replaced_by AND {_IN_FORCE})"""
#: Hidden only if the caller may read the one that is in force now.
_SUPERSEDED = f"""EXISTS (SELECT FROM docs.documents n WHERE n.id = d.replaced_by
    AND n.folder = ANY(%(folders)s) AND {_IN_FORCE})"""
#: What somebody has to know about a document before relying on it.
_ABOUT = f"""d.id AS document_id, d.title, d.folder, d.path, d.curated, d.type, d.version, d.owner,
    d.draft, d.valid_from, d.review_by, d.from_image, d.status, d.problem,
    (d.modified_at)::date AS modified, {_REPLACED} AS no_longer_current,
    d.review_by < CURRENT_DATE AS review_overdue, d.valid_from > CURRENT_DATE AS not_yet_valid,
    (SELECT json_build_object('document_id', n.id, 'title', n.title, 'version', n.version)
     FROM docs.documents n WHERE n.id = d.replaced_by AND n.folder = ANY(%(folders)s)
         AND {_IN_FORCE}) AS replaced_by"""
_CHOSEN = """d.folder = ANY(%(folders)s)
    AND (%(folder)s::text IS NULL OR d.folder = %(folder)s::text)
    AND (%(type)s::text IS NULL OR d.type = %(type)s::text)
    AND (%(company_id)s::bigint IS NULL OR EXISTS (SELECT FROM docs.document_companies k
        WHERE k.document_id = d.id AND k.company_id = %(company_id)s::bigint))"""
_WORDS, _ALL_WORDS = (" || ".join(
    f"to_tsquery('{name}', %({words})s)"
    for name in dict.fromkeys(["simple", *(language.search for language in LANGUAGES.values())]))
    for words in ("words", "all_words"))
_DICTIONARIES = [language.search for language in LANGUAGES.values() if language.search != "simple"]


class _Which(Args):
    folder: str | None = Field(None, max_length=200, description="Only this folder.")
    type: str | None = Field(None, max_length=40, description="Only this type of document.")
    company_id: int | None = Field(None, ge=1, lt=2**63, description=(
        "Only documents that name this company; the id is from find_company."))


# -- the search ---------------------------------------------------------------


class SearchDocuments(_Which):
    query: str = Field(min_length=2, max_length=500, description=(
        "What to look for, in the words of the user and in any language."))
    include_replaced: bool = Field(False, description=(
        "Also documents that a newer version has replaced. Only for a question about the past."))
    curated_only: bool = Field(False, description="Only the company's reference documents.")
    #: For the passages that the assistant gets in advance; no model is told of these two.
    min_similarity: float | None = Field(
        None, ge=0, le=1, json_schema_extra={"internal": True})
    most: int = Field(_MOST, ge=1, le=_MOST, json_schema_extra={"internal": True})


@functools.lru_cache(maxsize=2)
def _server(settings: Embeddings) -> Embedder:
    return Server(settings)


def embedder(config: Config) -> Embedder | None:
    return _server(config.llm.embeddings) if config.llm and config.llm.embeddings else None


def _vector(config: Config, args: SearchDocuments) -> tuple[str, str] | None:
    """The question as a vector, and what it was made with. Asked for before there is a connection
    to the database, which would wait for the server and run out of time."""
    found = embedder(config)
    if found is None:
        return None
    try:
        return found.label, found.question(args.query)
    except (EmbedError, Refused):
        return None


#: Letters with digits (FV-65), numbers with marks (65/2026) and long ones: these are looked for as
#: they are, so words count as much as the meaning.
_CODE = re.compile(r"[^\W\d_]+[-/]?\d|\d+[/.-]\d+|\d{5,}")


def _search(run: Run, args: SearchDocuments) -> Result:
    label, vector = run.prepared or (None, None)
    words, code = _telling_words(run, args.query), bool(_CODE.search(args.query))
    params = _params(run, args) | {
        "words": " | ".join(words), "all_words": " & ".join(words), "vector": vector,
        "label": label, "code": code,
        # A number has no meaning to come close to: whoever types only that wants that.
        "only_code": code and all(re.search(r"\d", word) for word in words),
        "weight": 1.0 if code else 0.5, "boost": _CURATED,
        "as_well": _AS_WELL, "far": _FAR,
        "replaced": args.include_replaced, "curated": args.curated_only,
        "similar": args.min_similarity, "candidates": _CANDIDATES,
        "each": 1 if run.person else _MOST, "limit": _HITS if run.person else args.most}
    chosen = f"""{_CHOSEN} AND (%(replaced)s OR NOT {_SUPERSEDED})
        AND (NOT %(curated)s OR (d.curated AND NOT d.draft))"""
    rows = run.rows(f"""
        WITH near AS MATERIALIZED (
            SELECT p.id, p.embedding <=> %(vector)s::halfvec AS distance
            FROM docs.passages p JOIN docs.documents d ON d.id = p.document_id
            WHERE %(vector)s::text IS NOT NULL AND p.embedded_with = %(label)s::text
              AND p.embedding IS NOT NULL AND {chosen}
            ORDER BY distance LIMIT %(candidates)s),
        worded AS (
            SELECT p.id, ts_rank_cd(p.words, q) AS rank
            FROM docs.passages p JOIN docs.documents d ON d.id = p.document_id,
                 LATERAL (SELECT {_WORDS}) w (q)
            WHERE %(words)s <> '' AND p.words @@ q AND {chosen}
            ORDER BY rank DESC, p.id LIMIT %(candidates)s),
        -- Reciprocal rank fusion: the places in both lists are compared, not the scores.
        both_lists AS (
            SELECT id, 1.0 / (60 + row_number() OVER (ORDER BY distance, id)) AS score FROM near
            UNION ALL
            SELECT id, %(weight)s / (60 + row_number() OVER (ORDER BY rank DESC, id)) FROM worded),
        fitting AS (
            SELECT p.id, p.document_id, sum(b.score) AS score,
                p.words @@ (SELECT CASE WHEN %(words)s <> '' THEN CASE WHEN %(code)s
                    THEN {_WORDS} ELSE {_ALL_WORDS} END END) AS worded,
                CASE WHEN p.embedded_with = %(label)s::text
                    THEN p.embedding <=> %(vector)s::halfvec END AS distance
            FROM both_lists b JOIN docs.passages p ON p.id = b.id GROUP BY p.id),
        scored AS (
            SELECT f.id, f.document_id, f.score * CASE
                WHEN f.distance <= best.distance + %(as_well)s AND d.curated AND NOT d.draft
                    AND NOT {_REPLACED} THEN %(boost)s ELSE 1 END AS score
            FROM fitting f JOIN docs.documents d ON d.id = f.document_id,
                 (SELECT min(distance) AS distance FROM near) best
            WHERE (f.distance <= best.distance + %(far)s OR f.distance IS NULL
                   OR f.worded)
              AND (f.worded OR NOT %(only_code)s OR NOT EXISTS (SELECT FROM worded))
              AND (%(similar)s::float8 IS NULL OR f.distance <= 1 - %(similar)s::float8)),
        placed AS (
            SELECT *, row_number() OVER (PARTITION BY document_id ORDER BY score DESC, id) AS place
            FROM scored)
        SELECT {_ABOUT}, p.page, p.heading, p.text, p.from_image AS passage_from_image, p.ordinal,
            (SELECT count(*) FROM docs.passages a WHERE a.document_id = d.id AND a.ordinal > 0)
                AS passages
        FROM placed s JOIN docs.passages p ON p.id = s.id
             JOIN docs.documents d ON d.id = p.document_id
        WHERE s.place <= %(each)s
        ORDER BY s.score DESC, p.id LIMIT %(limit)s""", params)

    shown: dict[int, int] = {}
    for row in rows:
        shown[row["document_id"]] = shown.get(row["document_id"], 0) + (row["ordinal"] > 0)
    found = []
    for row in rows:
        rest = row["passages"] - shown[row["document_id"]]
        found.append(_hit(run, row, args.query) if run.person else {
            **_about(run, row), "page": row["page"], "heading": row["heading"],
            "text": row["text"],
            **({"read_from_a_scan": True} if row["passage_from_image"] else {}),
            **({"more_passages_in_document": rest} if rest else {})})
    notes = [run.text("note.words_only") if embedder(run.config) and vector is None else None,
             None if rows else run.text("note.no_passages"),
             *_warnings(run, rows),
             run.text("note.from_scan") if any(r["passage_from_image"] for r in rows) else None]
    return with_notes({"passages": found, "count": len(found)}, *notes)


def _telling_words(run: Run, query: str) -> list[str]:
    """Without "the" and "della", which are in every document. Any of the others counts."""
    words = list(dict.fromkeys(re.findall(r"\w+", query.lower())))[:40]
    return [row["word"] for row in run.rows(
        "SELECT word FROM unnest(%(words)s::text[]) WITH ORDINALITY w (word, place) "
        "WHERE (length(word) > 1 OR word ~ '[0-9]') AND NOT EXISTS ("
        "    SELECT FROM unnest(%(dictionaries)s::text[]) c (name) "
        "    WHERE to_tsvector(c.name::regconfig, word) = '') ORDER BY place",
        {"words": words, "dictionaries": _DICTIONARIES})]


def _hit(run: Run, row: Result, query: str) -> Result:
    """One line for a person. The id opens the document."""
    return {"document_id": row["document_id"], "title": row["title"], "page": row["page"],
            "excerpt": excerpt(row["text"], query), "type": _type(run, row["type"]),
            "folder": row["folder"], "state": _state(run, row), "modified": row["modified"]}


def excerpt(text: str, query: str) -> str:
    """The sentences that have most of the words, or the start."""
    # The first letters: "fatture" is found for "fattura".
    stems = {word[:max(4, len(word) - 2)] for word in re.findall(r"\w{3,}", query.lower())}
    parts = [" ".join(part.split()) for part in re.split(r"(?<=[.!?;])\s+|\n", text)]
    parts = [part for part in parts if part]

    def fits(part: str) -> int:
        return sum(stem in part.lower() for stem in stems)

    best = max(range(len(parts)), key=lambda i: (fits(parts[i]), -i), default=None)
    if best is None:
        return ""
    found = " ".join(parts[best:])
    if len(found) > _EXCERPT:
        found = found[:_EXCERPT].rsplit(" ", 1)[0] + " …"
    return f"… {found}" if best else found


# -- one document -------------------------------------------------------------


class GetDocument(Args):
    document_id: int = Field(ge=1, lt=2**63, description="From search_documents or list_documents.")
    part: int = Field(1, ge=1, description="A long document comes in parts.")
    #: For the app, which opens a document where the search found something.
    with_page: int | None = Field(None, ge=1, json_schema_extra={"internal": True})


def _get(run: Run, args: GetDocument) -> Result:
    params = {"id": args.document_id, "folders": run.folders}
    rows = run.rows(f"""SELECT {_ABOUT}, d.description, d.pages,
            coalesce((SELECT json_agg(json_build_object('company_id', c.id, 'company', c.name)
                ORDER BY c.name) FROM docs.document_companies k
                JOIN core.companies c ON c.id = k.company_id WHERE k.document_id = d.id), '[]')
                AS companies
        FROM docs.documents d WHERE d.id = %(id)s AND d.folder = ANY(%(folders)s)""", params)
    if not rows:  # not there, or not for this caller: the same words
        raise ToolError(f"there is no document with the id {args.document_id}", "document")
    [row] = rows
    passages = run.rows("""SELECT p.page, p.heading, p.text, p.from_image
        FROM docs.passages p JOIN docs.documents d ON d.id = p.document_id
        WHERE d.id = %(id)s AND d.folder = ANY(%(folders)s) AND p.ordinal > 0
        ORDER BY p.ordinal""", params)
    parts: list[list[Result]] = [[]]
    size = 0
    for passage in passages:
        length = len(passage["text"]) + 80
        if size + length > MAX_CHARS * 0.6:
            parts.append([])
            size = 0
        size += length
        if not passage.pop("from_image"):
            parts[-1].append(passage)
        else:
            parts[-1].append(passage | {"read_from_a_scan": True})
    part = args.part
    if args.with_page:
        part = next((i for i, passages in enumerate(parts, 1)
                     if any(passage["page"] == args.with_page for passage in passages)), part)
    if part > len(parts):
        raise ToolError(f"the document has {len(parts)} parts", "page", page=part,
                        pages=len(parts))
    about = _about(run, row) | {
        "description": row["description"], "pages": row["pages"], "companies": row["companies"]}
    if run.person:
        about |= {"type": _type(run, row["type"]), "state": _state(run, row)}
    problem = row["problem"] or (row["status"] if row["status"] != "read" else None)
    return with_notes(
        {"document": about, "part": part, "parts": len(parts),
         "passages": parts[part - 1]},
        run.text(f"document.{problem}") if problem else None, *_warnings(run, [row]),
        run.text("note.from_scan") if row["from_image"] else None)


# -- the list -----------------------------------------------------------------


class ListDocuments(_Which):
    title: str | None = Field(None, min_length=2, max_length=200,
                              description="Only titles or file names that contain this.")
    changed_since: date | None = Field(None, description="Only files changed on or after this day.")
    not_searchable: bool = Field(False, description=(
        "Only files whose text could not be read, which a search finds by name at most."))
    limit: int = Field(30, ge=1, le=100)


def _list(run: Run, args: ListDocuments) -> Result:
    params = _params(run, args) | {
        "title": args.title, "since": args.changed_since, "unread": args.not_searchable,
        "limit": None if run.person else min(args.limit, run.max_rows)}
    chosen = f"""FROM docs.documents d WHERE {_CHOSEN}
        AND (%(title)s::text IS NULL OR strpos(lower(d.title || ' ' || d.path),
                                               lower(%(title)s::text)) > 0)
        AND (%(since)s::date IS NULL OR (d.modified_at)::date >= %(since)s::date)
        AND (NOT %(unread)s OR d.status <> 'read')"""
    total = run.row(f"SELECT count(*) AS n {chosen}", params)["n"]
    rows = run.rows(f"SELECT {_ABOUT} {chosen} ORDER BY d.curated DESC, lower(d.title), d.id "
                    "LIMIT %(limit)s", params)
    if run.person:
        found = [{"document_id": row["document_id"], "title": row["title"],
                  "type": _type(run, row["type"]), "folder": row["folder"], "path": row["path"],
                  "version": row["version"], "owner": row["owner"], "review_by": row["review_by"],
                  "state": _state(run, row), "modified": row["modified"]} for row in rows]
    else:
        found = [_about(run, row) for row in rows]
    return with_notes(
        {"documents": found, "count": len(rows), "total": total},
        None if rows else run.text("note.no_documents"),
        run.text("note.more_rows", shown=len(rows)) if len(rows) < total else None)


# -- what needs doing ---------------------------------------------------------


class KnowledgeReview(Args):
    folder: str | None = Field(None, max_length=200, description="Only this folder.")
    within_days: int = Field(30, ge=0, le=365, description=(
        "Also reviews that are due within so many days."))


def _review(run: Run, args: KnowledgeReview) -> Result:
    params = {"folders": run.folders, "folder": args.folder, "days": args.within_days}
    rows = run.rows(f"""
        SELECT {_ABOUT}, d.description, CURRENT_DATE - d.review_by AS days_overdue,
               d.review_by <= CURRENT_DATE + %(days)s::integer AS due
        FROM docs.documents d
        WHERE d.curated AND d.folder = ANY(%(folders)s) AND NOT {_REPLACED}
          AND (%(folder)s::text IS NULL OR d.folder = %(folder)s::text)
        ORDER BY d.review_by NULLS LAST, lower(d.title), d.id""", params)
    todo, fine = [], 0
    for row in rows:
        what = _missing(run, row)
        if what:
            todo.append({
                "document_id": row["document_id"], "title": row["title"], "folder": row["folder"],
                "path": row["path"], "owner": row["owner"], "review_by": row["review_by"],
                "to_do": "; ".join(what)})
        else:
            fine += 1
    for row in run.rows("""SELECT name, register_problems AS problems FROM docs.folders
            WHERE name = ANY(%(folders)s) AND (%(folder)s::text IS NULL OR name = %(folder)s::text)
            ORDER BY name""", params):
        for problem in row["problems"]:
            # It would tell whether something is there in a folder that is not for the caller.
            if problem["about"] is not None and problem["about"] not in run.folders:
                continue
            todo.append({
                "document_id": None, "title": problem["file"], "folder": row["name"],
                "path": problem["file"], "owner": None, "review_by": None,
                "to_do": run.text(f"register.{problem['code']}", detail=problem["detail"])})
    return with_notes({"documents": todo[:run.max_rows], "count": len(todo), "in_order": fine},
                      None if todo or fine else run.text("note.no_knowledge"),
                      run.text("note.nothing_to_review") if fine and not todo else None,
                      run.text("note.more_rows", shown=run.max_rows)
                      if len(todo) > run.max_rows else None)


def _missing(run: Run, row: Result) -> list[str]:
    found = []
    if row["status"] != "read":
        found.append(run.text(f"document.{row['problem'] or row['status']}"))
    if row["review_overdue"]:
        found.append(run.text("review.overdue", days=row["days_overdue"]))
    elif row["due"]:
        found.append(run.text("review.due", date=row["review_by"]))
    if row["draft"]:
        found.append(run.text("review.draft"))
    knowledge = run.config.knowledge
    assert knowledge
    kind = knowledge.types.get(row["type"] or "")
    if kind is None and knowledge.types:
        found.append(run.text("review.no_type"))
    found += [run.text(f"review.no_{name}") for name in (kind.needs if kind else ())
              if row[name] is None]
    return found


# -- what they share ----------------------------------------------------------


def _params(run: Run, args: _Which) -> dict[str, Any]:
    types = run.config.knowledge.types if run.config.knowledge else {}
    if args.folder is not None and args.folder not in run.folders:
        raise ToolError(f'there is no folder "{args.folder}" (one of: {", ".join(run.folders)})')
    if args.type is not None and args.type not in types:
        raise ToolError(f'there is no type "{args.type}" (one of: {", ".join(types) or "none"})')
    return {"folders": run.folders, "folder": args.folder, "type": args.type,
            "company_id": args.company_id}


#: Left out of a result where they are empty or false: a model reads every word of it.
_IF_ANY = ("type", "version", "owner", "review_by", "review_overdue", "not_yet_valid", "draft",
           "no_longer_current", "replaced_by")


def _about(run: Run, row: Result) -> Result:
    found = {key: row[key] for key in ("document_id", "title", "folder", "path", "modified")}
    if row["curated"]:
        found["reference_document"] = True
    found |= {key: row[key] for key in _IF_ANY if row[key]}
    if row["status"] != "read":
        found["not_searchable"] = run.text(f"document.{row['problem'] or row['status']}")
    return found


def _state(run: Run, row: Result) -> str | None:
    """In a word or two, for a list."""
    said = [name for name, is_so in (
        ("replaced", row["no_longer_current"]), ("draft", row["draft"]),
        ("not_yet_valid", row["not_yet_valid"]), ("overdue", row["review_overdue"]),
        ("not_searchable", row["status"] != "read")) if is_so]
    if not said and row["curated"]:
        said = ["approved"]
    return ", ".join(run.text(f"state.{name}") for name in said) or None


def _warnings(run: Run, rows: Sequence[Result]) -> list[str | None]:
    return [run.text(f"note.{note}") if any(row[key] for row in rows) else None
            for key, note in (("no_longer_current", "replaced_document"),
                              ("review_overdue", "review_overdue"),
                              ("draft", "draft_document"), ("not_yet_valid", "not_yet_valid"))]


def _type(run: Run, name: str | None) -> str | None:
    kinds = run.config.knowledge.types if run.config.knowledge else {}
    return kinds[name].title.get(run.language, name) if name in kinds else name


def references(run: Run, names: Sequence[str]) -> list[Result]:
    """The approved documents that a register ties to one of these tools or buttons."""
    return run.rows(f"""
        SELECT d.id AS document_id, d.title, d.version FROM docs.documents d
        WHERE d.used_with && %(names)s::text[] AND d.curated AND NOT d.draft
          AND d.folder = ANY(%(folders)s) AND NOT {_REPLACED}
          AND (d.valid_from IS NULL OR d.valid_from <= CURRENT_DATE)
        ORDER BY lower(d.title), d.id LIMIT 5""", {"names": list(names), "folders": run.folders})


# -- as buttons ---------------------------------------------------------------


def _fields(*names: str) -> Any:
    """What the app asks for, of what these tools can be asked."""
    def fields(config: Config, language: str, folders: Sequence[str]) -> list[Result]:
        types = config.knowledge.types if config.knowledge else {}
        said = LANGUAGES[language]
        every: dict[str, Result] = {
            "query": {"type": "string", "title": said.texts["desk.search_for"], "required": True,
                      "max_length": 500},
            "title": {"type": "string", "title": said.columns["title"], "required": False,
                      "max_length": 200},
            "folder": {"type": "string", "title": said.columns["folder"], "required": False,
                       "choices": list(folders), "choice_titles": {f: f for f in folders}},
            "type": {"type": "string", "title": said.columns["type"], "required": False,
                     "choices": list(types), "choice_titles": {
                         name: kind.title.get(language, name) for name, kind in types.items()}},
            "within_days": {"type": "integer", "title": said.texts["desk.within_days"],
                            "required": False, "default": 30, "min": 0, "max": 365}}
        return [{"name": name, **every[name]} for name in names
                # A choice of one is none.
                if len(every[name].get("choices", "ab")) > 1]
    return fields


def _has_knowledge(config: Config) -> bool:
    return config.knowledge is not None


TOOLS: tuple[Tool[Any], ...] = (
    Tool("search_documents", """
        Searches the company's documents (contracts, offers, policies, procedures, templates, price
        lists, minutes, e-mails) and returns the passages that fit best, with title, folder and
        page. Use it for what a document says: terms, conditions, deadlines, rules, who agreed to
        what. Usually the passages are enough to answer. If more_passages_in_document is there and
        the question is about the whole document, call get_document. reference_document marks the
        company's approved knowledge; rely on it before an e-mail or a note. For what was really
        spent, invoiced or paid use the other tools.""",
         SearchDocuments, _search, reads="docs", table="passages", company="company_id",
         prepare=_vector, private=("query",), fields=_fields("query", "type", "folder")),
    Tool("get_document", """
        Reads one whole document, in parts if it is long. Use it if the passages of
        search_documents do not hold the answer, for a summary, or for a document that another
        tool names under reference_documents.""",
         GetDocument, _get, reads="docs"),
    Tool("list_documents", """
        Lists the documents: title, folder, type, version, owner, date of the review and when the
        file was changed. Use it for which documents there are, who looks after one, or what
        changed. For what a document says use search_documents.""",
         ListDocuments, _list, reads="docs", table="documents", company="company_id",
         private=("title",), fields=_fields("title", "type", "folder")),
    Tool("knowledge_review", """
        What needs doing on the company's reference documents: a review that is overdue or due soon,
        no owner, a draft, a file that is missing or not in the register. in_order is how many need
        nothing. For what a document says use search_documents.""",
         KnowledgeReview, _review, reads="docs", table="documents", needs=_has_knowledge,
         fields=_fields("within_days", "folder")),
)
