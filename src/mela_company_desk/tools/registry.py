"""The one way to run a tool, for the command line, the agent, the API and the briefing.

It says which tools a caller has, checks the arguments, runs the tool as a role that can only
read, keeps the result to a size a model can take, and writes the audit row before anybody sees
the result.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, ValidationError

from .. import i18n
from ..config.errors import format_path, suggestion
from ..config.loader import Config
from ..config.tools import DeclaredTool
from ..db.settings import Database, DatabaseError
from ..metrics import views as metric_views
from . import audit, columns

#: About 5,000 words. A local model has little room, and reads a long result badly.
MAX_CHARS = 20_000

type Params = Mapping[str, object]
type Result = dict[str, Any]


class ToolError(Exception):
    """A failure that the caller can do something about. The message goes back to the model.

    ``code`` and ``values`` are for people: `error.<code>` in the language files says it to them.
    """

    def __init__(self, message: str, code: str = "invalid", **values: object) -> None:
        super().__init__(message)
        self.code, self.values = code, values


class Args(BaseModel):
    """What a tool can be asked. A model that sends "3" for a number is understood."""

    model_config = ConfigDict(extra="forbid")


class NotThere(Exception):
    """The caller has no such tool; the reason is only for the audit."""


@dataclass(frozen=True)
class Caller:
    #: For the audit: an API key's id, or which part of the software asks.
    name: str
    #: None: every tool, for somebody at the command line of the server.
    roles: frozenset[str] | None = frozenset()
    language: str = i18n.REFERENCE
    provider: str | None = None
    model: str | None = None
    #: Shared by all calls for one question.
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass
class Run:
    """What a tool gets: a read-only connection, and the limits to keep to."""

    conn: psycopg.Connection
    config: Config
    language: str
    max_rows: int
    #: Those whose documents the caller may read.
    folders: list[str] = field(default_factory=list)
    #: For somebody at a list, who wants all of it and short; not for a model.
    person: bool = False
    #: What the `prepare` of the tool returned.
    prepared: Any = None

    def rows(self, query: str | sql.Composed, params: Params | None = None) -> list[Result]:
        """``query`` is always text from the code of a tool; values go into ``params``."""
        with self.conn.cursor(row_factory=dict_row) as cur:
            return cur.execute(query, params or {}).fetchall()

    def row(self, query: str | sql.Composed, params: Params | None = None) -> Result:
        return self.rows(query, params)[0]

    def text(self, key: str, **values: object) -> str:
        return i18n.t(self.language, key, **values)


@dataclass(frozen=True)
class Tool[A: Args]:
    name: str
    #: For the model: what the tool answers, and when to use it.
    description: str
    args: type[A]
    run: Callable[[Run, A], Result]
    #: The metrics it reads. It is not offered without them.
    metrics: tuple[str, ...] = ()
    #: Views it reads that are not from metrics.yaml.
    views: tuple[str, ...] = ()
    origin: str = "built-in"
    #: The list in its result that a button shows. Without one it cannot be a button.
    table: str | None = None
    #: Where the result has no list that could be shown as it is: the same figures as one.
    flat: Callable[[Result, str], list[Result]] | None = None
    #: The argument that is the id of a company.
    company: str | None = None
    #: The tool that compares its `net` with the same number of months before.
    before: str | None = None
    #: `docs`: the documents, as doc_reader. The rest of the data is then out of reach.
    reads: Literal["core", "docs"] = "core"
    #: Runs before there is a connection to the database, for what may take long.
    prepare: Callable[[Config, A], object] | None = None
    #: Arguments that can be a question in somebody's own words. The audit gets their length.
    private: tuple[str, ...] = ()
    #: What the config has to have, or it is not there.
    needs: Callable[[Config], bool] | None = None
    #: The fields of its button, besides the company: from the config, the language and the folders.
    fields: Callable[[Config, str, Sequence[str]], list[Result]] | None = None
    #: Only for people: what a list or a panel needs, and no question does.
    for_people: bool = False
    #: What it was made from, if a company declared it.
    declared: DeclaredTool | None = None

    @property
    def only_a_button(self) -> bool:
        return self.for_people or (self.declared is not None and self.declared.for_ == "desk")

    def title(self, language: str) -> str:
        """For a person who waits for it, or sees what it returned."""
        if self.declared is None:
            return i18n.t(language, f"tool.{self.name}")
        if titles := self.declared.title:
            return columns.said(titles, language)
        return self.name.replace("_", " ").capitalize()

    @property
    def schema(self) -> dict[str, Any]:
        found = self.args.model_json_schema()
        found.pop("title", None)
        found.pop("description", None)
        found["properties"] = {name: value for name, value in found.get("properties", {}).items()
                               if not value.get("internal")}
        return found


@dataclass(frozen=True)
class Table:
    """The list in a result, for whoever shows it to a person."""

    #: Its key in the result, or the rows themselves where the result has no such list.
    rows: str | list[Result]
    #: `name`, `type` and `title` of each, as the list of a button has them.
    columns: list[Result]


@dataclass(frozen=True)
class Outcome:
    ok: bool
    #: JSON: the result, or {"error": ...}.
    content: str
    request_id: str
    duration_ms: int
    #: Why it failed, for the audit and the log and not for the caller.
    reason: str | None = None
    #: What kind of failure, and what its text for people needs; see :class:`ToolError`. Besides
    #: those: missing, slow and failed.
    code: str | None = None
    values: Mapping[str, object] = field(default_factory=dict)
    table: Table | None = None


class Registry:
    def __init__(self, config: Config, db: Database) -> None:
        # Imported here: every tool is built on this module.
        from . import BUILT_IN, declared

        assert config.metrics and config.company and config.roles
        self._config, self._db = config, db
        self._company, self._roles = config.company, config.roles
        self._limits = config.limits
        self._views = metric_views.definitions(config.metrics)
        choices = config.instructions.tools if config.instructions else None
        self._disabled = frozenset(choices.disabled if choices else ())
        self._tools: dict[str, Tool[Any]] = {}
        for tool in (*BUILT_IN, *map(declared.tool, config.tools.values())):
            if all(name in config.metrics.root for name in tool.metrics) and (
                    tool.reads == "core" or self._roles.documents) and (
                    tool.needs is None or tool.needs(config)):
                self._tools[tool.name] = tool
        self._descriptions = dict(choices.descriptions if choices else {})

    def tools(self, roles: frozenset[str] | None) -> list[Tool[Any]]:
        """The tools somebody with these roles may use, as they are offered to a model."""
        return [self._described(t) for t in self._tools.values() if self._why_not(t, roles) is None]

    def _described(self, tool: Tool[Any]) -> Tool[Any]:
        text = self._descriptions.get(tool.name, tool.description)
        return replace(tool, description=" ".join(text.split()))

    def button(self, name: str, roles: frozenset[str] | None) -> Tool[Any] | str:
        """The tool behind a button, or why somebody with these roles has no such button."""
        tool = self._tools.get(name)
        return "no such tool" if tool is None else self._withheld(tool, roles) or tool

    def _why_not(self, tool: Tool[Any], roles: frozenset[str] | None) -> str | None:
        if tool.only_a_button:
            return "only a button: mela-company-desk desk"
        return self._withheld(tool, roles)

    def _withheld(self, tool: Tool[Any], roles: frozenset[str] | None) -> str | None:
        if tool.name in self._disabled:
            return "disabled in instructions.yaml"
        if roles is not None and not self._roles.may_use(tool.name, roles):
            return f"not allowed for the roles: {', '.join(sorted(roles)) or 'none'}"
        if tool.reads == "docs" and not self._roles.may_read(roles):
            return "no folder of documents for these roles"
        return None

    def call(self, caller: Caller, name: str, arguments: object) -> Outcome:
        """Runs one tool. Raises :class:`DatabaseError` if the call cannot be recorded."""
        shown = self.for_audit(name, arguments)
        table: Table | None = None

        def work() -> str:
            nonlocal table
            content, table = self._run(caller, name, arguments, shown)
            return content

        outcome = self.recorded(
            caller, name, shown, work,
            lambda: f'there is no tool "{name[:80]}"'
                    + suggestion(name, [tool.name for tool in self.tools(caller.roles)]))
        return replace(outcome, table=table)

    def recorded(self, caller: Caller, name: str, arguments: object, work: Callable[[], str],
                 not_there: Callable[[], str]) -> Outcome:
        """``work``, with its row in the audit written before its result is given to anybody.

        ``not_there`` is what a caller reads on :class:`NotThere`: the same words whether it does
        not exist or is not for this caller."""
        # First, so that nothing is read that could not be put on record.
        with self._db.connect("audit_writer") as record:
            start = time.monotonic()
            reason: str | None = None
            code: str | None = None
            values: Mapping[str, object] = {}
            try:
                content = work()
            except NotThere as e:
                content = _error(not_there())
                reason, code = str(e), "missing"
            except ToolError as e:
                content, reason = _error(str(e)), str(e)
                code, values = e.code, e.values
            except psycopg.errors.QueryCanceled:
                content = _error("this took too long; ask for a shorter period or fewer rows")
                reason, code = "statement timeout", "slow"
            except Exception as e:
                # What went wrong inside is not for a model, nor for whoever talks to it.
                content = _error(f"the tool failed (request {caller.request_id})")
                reason, code = _inner(e), "failed"
            duration = int((time.monotonic() - start) * 1000)
            audit.record(
                record, request_id=caller.request_id, caller=caller.name,
                provider=caller.provider, model=caller.model, tool=name, arguments=arguments,
                ok=reason is None, error=reason, duration_ms=duration)
        return Outcome(
            reason is None, content, caller.request_id, duration, reason, code, values)

    def _run(self, caller: Caller, name: str, arguments: object,
             shown: object) -> tuple[str, Table | None]:
        tool = self._tools.get(name)
        if tool is None:
            raise NotThere("no such tool")
        if why := self._why_not(tool, caller.roles):
            raise NotThere(why)
        args = arguments_of(tool, arguments)
        with self.reading(tool, caller, args) as run:
            result = tool.run(run, args)
        note_documents(tool, result, shown)
        if about := self.references(caller, name):
            result["reference_documents"] = about
        return _fitted(result, caller.language), _table(tool, result, caller.language)

    def folders(self, caller: Caller) -> list[str]:
        return self._roles.may_read(caller.roles)

    def for_audit(self, name: str, arguments: object) -> object:
        """The arguments as the audit keeps them."""
        tool = self._tools.get(name)
        if tool is None or tool.reads == "core":
            return arguments
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                arguments = None
        if not isinstance(arguments, dict):
            return {"$unreadable": True}
        # Of a name that the tool does not know, the value could be the question as well.
        return {key: value if key not in tool.private and (
                    key in tool.args.model_fields or key.startswith("$"))
                else {"characters": len(str(value))} for key, value in arguments.items()}

    def references(self, caller: Caller, *names: str) -> list[Result]:
        """The documents that a register ties to a tool or a button, such as the procedure for
        reminders to the unpaid invoices."""
        from .documents import references

        reader = self._tools.get("get_document")
        if self._config.knowledge is None or reader is None or self._withheld(reader, caller.roles):
            return []
        if any(name in self._tools and self._tools[name].reads == "docs" for name in names):
            return []
        with self.reading(reader, caller) as run:
            return references(run, names)

    @contextmanager
    def reading(self, tool: Tool[Any], caller: Caller, args: Args | None = None,
                person: bool = False) -> Iterator[Run]:
        """What a tool runs with, until the block ends."""
        prepared = tool.prepare(self._config, args) if tool.prepare and args else None
        docs = tool.reads == "docs"
        with self._db.connect("doc_reader" if docs else "tool_reader") as conn:
            # "Today" is the company's, wherever the server is.
            conn.execute("SELECT set_config('TimeZone', %s, false)", (self._company.timezone,))
            with conn.transaction():
                # Every query of a tool sees the same data, also while a sync is loading.
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                if not docs:
                    self._check_views(conn, tool)
                try:
                    yield Run(conn, self._config, caller.language, self._limits.max_tool_rows,
                              self._roles.may_read(caller.roles) if docs else [], person, prepared)
                except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
                    raise ToolError(
                        _MIGRATE.format("the database has no tables yet"), "outdated") from None

    def _check_views(self, conn: psycopg.Connection, tool: Tool[Any]) -> None:
        names = {*map(metric_views.view, tool.metrics), *tool.views}
        if old := metric_views.outdated(conn, names, self._views):
            raise ToolError(_MIGRATE.format(
                f"core.{old[0]} is not there or no longer fits metrics.yaml"), "outdated")


def note_documents(tool: Tool[Any], result: Result, shown: object) -> None:
    """Which documents somebody was shown, for the audit."""
    if tool.reads == "docs" and isinstance(shown, dict):
        rows = [result.get("document"), *result.get("passages", []), *result.get("documents", [])]
        ids = [row["document_id"] for row in rows if row and row.get("document_id")]
        shown["$documents"] = list(dict.fromkeys(ids))[:200]


def _table(tool: Tool[Any], result: Result, language: str) -> Table | None:
    # Worked out from what the tool returned: as JSON, an amount and a tax code look the same.
    key = "rows" if tool.declared else tool.table
    rows = result.get(key) if key else tool.flat(result, language) if tool.flat else None
    if not rows:
        return None
    kinds = columns.kinds_of(rows)
    silent = columns.silent(kinds, rows)
    return Table(key or json.loads(as_json(rows)), columns.headings(
        {name: kind for name, kind in kinds.items() if name not in silent}, tool.declared,
        language))


_MIGRATE = "{}; somebody has to run: mela-company-desk db migrate"


def _inner(error: Exception) -> str:
    if isinstance(error, DatabaseError):
        return str(error)
    primary = error.diag.message_primary if isinstance(error, psycopg.Error) else None
    return f"{type(error).__name__}: {primary}" if primary else type(error).__name__


def arguments_of(tool: Tool[Any], given: object) -> Args:
    if isinstance(given, str):
        try:
            given = json.loads(given or "{}")
        except ValueError:
            raise ToolError("the arguments are not valid JSON") from None
    if given is None:
        given = {}
    if not isinstance(given, dict):
        raise ToolError("the arguments should be a JSON object")
    # Some models write null for what they leave out.
    given = {key: value for key, value in given.items() if value is not None}
    try:
        args: Args = tool.args.model_validate(given)
        return args
    except ValidationError as e:
        raise ToolError("invalid arguments: " + "; ".join(
            _problem(error["loc"], error["msg"], error["type"], tool)
            for error in e.errors(include_url=False))) from None


def _problem(loc: tuple[int | str, ...], message: str, kind: str, tool: Tool[Any]) -> str:
    where = format_path(loc)
    if kind == "extra_forbidden":
        known = [f.alias or name for name, f in tool.args.model_fields.items()]
        return f"{where[:80]}: there is no such argument{suggestion(where, known)}"
    message = message.removeprefix("Value error, ")
    return f"{where}: {message}" if where else message


# -- the result as text -------------------------------------------------------


def as_json(value: object) -> str:
    return json.dumps(value, default=_plain, ensure_ascii=False, allow_nan=False)


def _plain(value: object) -> object:
    # An amount goes out as text, so that nothing on the way makes a float of it.
    return value.isoformat() if isinstance(value, date | datetime) else str(value)


def _error(message: str) -> str:
    return as_json({"error": message})


def _fitted(result: Result, language: str) -> str:
    text = as_json(result)
    if len(text) <= MAX_CHARS:
        return text
    if shorter := _shortened(result, language):
        return shorter
    raise ToolError("the result is too large; ask for a shorter period or fewer rows")


def _shortened(result: Result, language: str) -> str | None:
    """The longest list, cut from its end. Lists come ranked, so what matters most stays, and
    totals were worked out before."""
    lists = [key for key, value in result.items() if isinstance(value, list) and len(value) > 1]
    if not lists:
        return None
    key = max(lists, key=lambda k: len(as_json(result[k])))
    items: Sequence[object] = result[key]

    def build(count: int) -> str:
        found = {**result, key: items[:count]}
        if "offset" in found:  # a page: the next one starts where this was cut
            found["next_offset"] = result["offset"] + count
        note = i18n.t(language, "note.shortened", shown=count, total=len(items))
        return as_json(found | {"notes": [*result.get("notes", []), note]})

    low, high, best = 1, len(items) - 1, None
    while low <= high:
        middle = (low + high) // 2
        if len(text := build(middle)) <= MAX_CHARS:
            best, low = text, middle + 1
        else:
            high = middle - 1
    return best


def exact(value: float | Decimal) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))
