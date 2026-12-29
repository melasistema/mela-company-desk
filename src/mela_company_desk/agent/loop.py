"""One question, from the words of the user to a checked answer."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from .. import i18n
from ..config.loader import Config
from ..db.settings import Database
from ..providers.base import (
    Conversation,
    Exchange,
    Provider,
    ProviderError,
    ToolCall,
    ToolResult,
    Turn,
)
from ..tools import audit, documents
from ..tools.registry import Caller, Outcome, Registry, Table
from . import calendar, figures, language, prompt

#: More than this in one step is a model that has lost its way.
MAX_CALLS = 10

#: Why it ended. Only `answered` comes with an answer.
Stop = Literal["answered", "no_tools", "max_steps", "no_answer", "cut", "refused", "cancelled"]

#: What is happening now, for somebody who waits: `event` is thinking, tool (with its `name`, a
#: `title` and the `company` it is about, if that is known), checking or correcting. Never a
#: text of the model: that comes only once its figures are checked.
type Progress = Callable[[dict[str, str]], None]


class Cancelled(Exception):
    """Raised by a :data:`Progress` if nobody waits for the answer any more."""


@dataclass(frozen=True)
class Call:
    tool: str
    arguments: object
    ok: bool
    duration_ms: int
    #: JSON, as the model got it.
    result: str
    #: For people: what the tool is called, and the list in its result.
    title: str = ""
    table: Table | None = None

    @property
    def covers(self) -> tuple[str, ...]:
        """The periods of the result, or the day it is about."""
        data = json.loads(self.result)
        periods = data.get("periods") or [data.get("period")]
        found = [f"{p['start_date']} – {p['end_date']}" for p in periods
                 if isinstance(p, dict) and "start_date" in p and "end_date" in p]
        return tuple(found or ([data["as_of"]] if "as_of" in data else []))


@dataclass
class Answer:
    request_id: str
    provider: str
    model: str
    #: Of the answer, and of the fixed texts around it.
    language: str
    stop: Stop = "answered"
    text: str = ""
    calls: list[Call] = field(default_factory=list)
    #: The search for reference documents that came before the first step, if it found any.
    given: list[Call] = field(default_factory=list)
    #: The documents that the answer names, of those the model was shown.
    sources: list[dict[str, Any]] = field(default_factory=list)
    check: figures.Check = figures.Check()
    #: What the first answer had wrong, and this one no longer has.
    corrected: tuple[str, ...] = ()
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: float = 0

    @property
    def ok(self) -> bool:
        return self.stop == "answered"

    def as_dict(self) -> dict[str, Any]:
        found = asdict(self)
        for call in [*found["calls"], *found["given"]]:
            call["result"] = json.loads(call["result"])
        return found


def ask(question: str, *, config: Config, db: Database, registry: Registry, provider: Provider,
        caller: Caller, previous: Sequence[Exchange] = (),
        progress: Progress = lambda event: None) -> Answer:
    """``caller.language`` is used where the question does not show its own. ``previous``: what
    the question follows on. It helps to understand it, and vouches for no figure.

    Raises :class:`ProviderError` if the model cannot be used, :class:`Cancelled` if ``progress``
    did, and
    :class:`~mela_company_desk.db.settings.DatabaseError` if the question cannot be recorded.
    """
    # "And the first one?" does not show its language, but what it follows on does.
    spoken = next(filter(None, map(language.detect, [
        question, *(one.question for one in reversed(previous))])), None)
    caller = replace(caller, language=spoken or caller.language, provider=provider.name,
                     model=provider.model)
    found = Answer(caller.request_id, provider.name, provider.model, caller.language)
    start = time.monotonic()
    failure: ProviderError | Cancelled | None = None
    try:
        _Question(question, spoken, config, registry, provider, caller, found, previous,
                  progress).run()
    except ProviderError as e:
        failure = e
    except Cancelled as e:
        failure, found.stop = e, "cancelled"
    found.seconds = time.monotonic() - start
    with db.connect("audit_writer") as conn:
        audit.record_question(
            conn, request_id=found.request_id, caller=caller.name, provider=found.provider,
            model=found.model, steps=found.steps,
            stop=f"model: {failure.kind}" if isinstance(failure, ProviderError) else found.stop,
            tokens_in=found.tokens_in, tokens_out=found.tokens_out,
            duration_ms=int(found.seconds * 1000), checked=found.check.checked,
            corrected=len(found.corrected), flagged=len(found.check.unknown))
    if failure:
        raise failure
    return found


class _Question:
    def __init__(self, question: str, spoken: str | None, config: Config, registry: Registry,
                 provider: Provider, caller: Caller, found: Answer,
                 previous: Sequence[Exchange], progress: Progress) -> None:
        assert config.company
        self.previous, self.progress = previous, progress
        self.question, self.spoken, self.registry = question, spoken, registry
        self.config = config
        self.caller, self.found, self.provider = caller, found, provider
        self.max_steps = config.limits.max_agent_steps
        self.today = calendar.today(config.company)
        self.tools = registry.tools(caller.roles)
        self.system = prompt.system(
            config, [tool.name for tool in self.tools], self.today, spoken, caller.language,
            bool(previous))
        #: Of the companies that the tools named, by id.
        self.companies: dict[int, str] = {}

    def run(self) -> None:
        if not self.tools:
            return self.stop("no_tools")
        convo = self.provider.start(self.system, self.with_knowledge(), self.tools,
                                    self.previous)
        sent_back = False
        first: figures.Check | None = None  # of the answer that was sent back to be corrected
        while self.found.steps < self.max_steps:
            self.progress({"event": "correcting" if first else "thinking"})
            try:
                turn = self.step(convo)
            except ProviderError:
                if first is None:
                    raise
                return None  # the first answer stands, with what is wrong in it
            if turn.calls:
                convo.results(self.run_tools(turn.calls))
                continue
            if turn.stop == "paused":
                continue
            if turn.stop in ("cut", "refused"):
                return None if first else self.stop("cut" if turn.stop == "cut" else "refused")
            if not turn.text or _is_call(turn.text):
                if first:
                    return None
                if sent_back:
                    return self.stop("no_answer")
                sent_back = True
                convo.say(prompt.MALFORMED)
                continue
            named = self.named(turn.text)
            if not self.found.calls and not named and not sent_back:
                sent_back = True
                convo.say(prompt.NUDGE)
                continue
            self.progress({"event": "checking"})
            check = self.check(turn.text)
            self.found.stop, self.found.text, self.found.check = "answered", turn.text, check
            self.found.sources = named
            if first is not None:
                self.found.corrected = tuple(
                    text for text in first.unknown if text not in check.unknown)
                return None
            wrong = self.wrong_language(turn.text)
            quoted = () if named else self.only_in_documents(turn.text, check)
            if not check.unknown and not wrong and not quoted:
                return None
            first = check
            convo.say(prompt.correction(check.unknown, self.spoken if wrong else None, quoted))
        return None if first else self.stop("max_steps")

    def stop(self, reason: Stop) -> None:
        self.found.stop = reason
        self.found.text = i18n.t(
            self.found.language, f"ask.{reason}",
            **({"steps": self.found.steps} if reason == "max_steps" else {}))

    def step(self, convo: Conversation) -> Turn:
        turn = convo.step()
        self.found.steps += 1
        self.found.tokens_in += turn.tokens_in
        self.found.tokens_out += turn.tokens_out
        self.found.model = turn.model or self.found.model
        return turn

    def run_tools(self, calls: Sequence[ToolCall]) -> list[ToolResult]:
        results = []
        for call in calls[:MAX_CALLS]:
            outcome = self.use(call.name, call.arguments, self.found.calls)
            results.append(ToolResult(call.id, outcome.content, outcome.ok,
                                      outcome.ok and call.name in _DOCUMENT_TOOLS))
        # Every call needs its result, or the conversation is not valid.
        return results + [
            ToolResult(call.id, json.dumps({"error": f"at most {MAX_CALLS} calls at a time"}),
                       False) for call in calls[MAX_CALLS:]]

    def use(self, name: str, arguments: object, kept: list[Call]) -> Outcome:
        tool = next((tool for tool in self.tools if tool.name == name), None)
        title = tool.title(self.caller.language) if tool else ""
        if tool:  # any other name is what the model made up
            about = as_object(arguments).get(tool.company) if tool.company else None
            company = self.companies.get(about) if isinstance(about, int) else None
            self.progress({"event": "tool", "name": name, "title": title,
                           **({"company": company} if company else {})})
        outcome = self.registry.call(self.caller, name, arguments)
        if outcome.ok:
            self.companies |= _companies(json.loads(outcome.content))
        kept.append(Call(name, arguments, outcome.ok, outcome.duration_ms, outcome.content, title,
                         outcome.table))
        return outcome

    def with_knowledge(self) -> str:
        """The question, with the approved passages that fit it. A small model does not always
        search on its own, and this costs no step."""
        said = self.config.knowledge
        if not said or not said.in_advance.passages or not any(
                tool.name == "search_documents" for tool in self.tools):
            return self.question
        # "And for hotels?" says little without the question it follows on.
        asked = " ".join([*(one.question[:240] for one in self.previous[-1:]), self.question])
        arguments = {"query": asked[:500], "curated_only": True,
                     "min_similarity": said.in_advance.min_similarity,
                     "most": said.in_advance.passages}
        given: list[Call] = []
        outcome = self.use("search_documents", arguments, given)
        if not outcome.ok or not json.loads(outcome.content)["passages"]:
            return self.question  # the model can still search, and is then told what is wrong
        self.found.given = given
        return prompt.with_passages(self.question, outcome.content)

    def check(self, text: str, documents: bool = True) -> figures.Check:
        return figures.check(text, figures.known(
            (call.result for call in [*self.found.calls, *self.found.given]
             if call.ok and (documents or call.tool not in _DOCUMENT_TOOLS)),
            # What the user wrote. An earlier answer is not here: it proves nothing.
            "\n".join([*(one.question for one in self.previous), self.question]), self.today))

    def only_in_documents(self, text: str, check: figures.Check) -> tuple[str, ...]:
        """The figures that no other tool vouches for: a reader has to know they are quotes."""
        return tuple(figure for figure in self.check(text, documents=False).unknown
                     if figure not in check.unknown)

    def named(self, text: str) -> list[dict[str, Any]]:
        """The documents that the text names by their title, with the pages that were found."""
        found: dict[int, dict[str, Any]] = {}
        written = f" {_plain(text)} "
        for call in [*self.found.given, *self.found.calls]:
            if not call.ok or call.tool not in _DOCUMENT_TOOLS:
                continue
            data = json.loads(call.result)
            # Those of get_document are pieces of `document`, and have no title.
            rows = [data.get("document"), *data.get("documents", []), *data.get("passages", [])]
            for row in filter(None, rows):
                title = _plain(row.get("title") or "")
                if title and row["document_id"] and f" {title} " in written:
                    known = found.setdefault(row["document_id"], {
                        "document_id": row["document_id"], "title": row["title"], "pages": []})
                    if row.get("page") and row["page"] not in known["pages"]:
                        known["pages"].append(row["page"])
        return list(found.values())

    def wrong_language(self, text: str) -> bool:
        written = language.detect(text)
        return None not in (self.spoken, written) and written != self.spoken


#: What they return are quotes, and not the company's figures.
_DOCUMENT_TOOLS = frozenset(tool.name for tool in documents.TOOLS)


def as_object(arguments: object) -> dict[str, Any]:
    """The arguments of a call, which some models send as text."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {}
    return arguments if isinstance(arguments, dict) else {}


def _companies(result: object) -> dict[int, str]:
    """The names of the companies in a result, wherever they are in it."""
    if isinstance(result, list):
        return {id: name for item in result for id, name in _companies(item).items()}
    if not isinstance(result, dict):
        return {}
    found = _companies(list(result.values()))
    if isinstance(result.get("company_id"), int) and isinstance(result.get("company"), str):
        found[result["company_id"]] = result["company"]
    return found


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


_CALL_MARKS = re.compile(r"<tool_call>|<function=|\[TOOL_CALLS\]|<\|tool")


def _is_call(text: str) -> bool:
    """A tool call that the model wrote into its answer, where nobody runs it."""
    if _CALL_MARKS.search(text):
        return True
    bare = re.sub(r"^```\w*\s*|\s*```$", "", text.strip())
    if not bare.startswith(("{", "[")):
        return False
    try:
        data: Any = json.loads(bare)
    except ValueError:
        return '"arguments"' in bare or '"name"' in bare
    return isinstance(data, dict | list)
