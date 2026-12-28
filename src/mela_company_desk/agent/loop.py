"""One question, from the words of the user to a checked answer."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from .. import i18n
from ..config.loader import Config
from ..db.settings import Database
from ..providers.base import Conversation, Provider, ProviderError, ToolCall, ToolResult, Turn
from ..tools import audit
from ..tools.registry import Caller, Registry
from . import calendar, figures, language, prompt

#: More than this in one step is a model that has lost its way.
MAX_CALLS = 10

#: Why it ended. Only `answered` comes with an answer.
Stop = Literal["answered", "no_tools", "max_steps", "no_answer", "cut", "refused"]


@dataclass(frozen=True)
class Call:
    tool: str
    arguments: object
    ok: bool
    duration_ms: int
    #: JSON, as the model got it.
    result: str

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
        for call in found["calls"]:
            call["result"] = json.loads(call["result"])
        return found


def ask(question: str, *, config: Config, db: Database, registry: Registry, provider: Provider,
        caller: Caller) -> Answer:
    """``caller.language`` is used where the question does not show its own.

    Raises :class:`ProviderError` if the model cannot be used, and
    :class:`~mela_company_desk.db.settings.DatabaseError` if the question cannot be recorded.
    """
    spoken = language.detect(question)
    caller = replace(caller, language=spoken or caller.language, provider=provider.name,
                     model=provider.model)
    found = Answer(caller.request_id, provider.name, provider.model, caller.language)
    start = time.monotonic()
    failure: ProviderError | None = None
    try:
        _Question(question, spoken, config, registry, provider, caller, found).run()
    except ProviderError as e:
        failure = e
    found.seconds = time.monotonic() - start
    with db.connect("audit_writer") as conn:
        audit.record_question(
            conn, request_id=found.request_id, caller=caller.name, provider=found.provider,
            model=found.model, steps=found.steps,
            stop=f"model: {failure.kind}" if failure else found.stop,
            tokens_in=found.tokens_in, tokens_out=found.tokens_out,
            duration_ms=int(found.seconds * 1000), checked=found.check.checked,
            corrected=len(found.corrected), flagged=len(found.check.unknown))
    if failure:
        raise failure
    return found


class _Question:
    def __init__(self, question: str, spoken: str | None, config: Config, registry: Registry,
                 provider: Provider, caller: Caller, found: Answer) -> None:
        assert config.company and config.llm
        self.question, self.spoken, self.registry = question, spoken, registry
        self.caller, self.found, self.provider = caller, found, provider
        self.max_steps = config.llm.limits.max_agent_steps
        self.today = calendar.today(config.company)
        self.tools = registry.tools(caller.roles)
        self.system = prompt.system(
            config, [tool.name for tool in self.tools], self.today, spoken, caller.language)

    def run(self) -> None:
        if not self.tools:
            return self.stop("no_tools")
        convo = self.provider.start(self.system, self.question, self.tools)
        sent_back = False
        first: figures.Check | None = None  # of the answer that was sent back to be corrected
        while self.found.steps < self.max_steps:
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
            if not self.found.calls and not sent_back:
                sent_back = True
                convo.say(prompt.NUDGE)
                continue
            check = self.check(turn.text)
            self.found.stop, self.found.text, self.found.check = "answered", turn.text, check
            if first is not None:
                self.found.corrected = tuple(
                    text for text in first.unknown if text not in check.unknown)
                return None
            wrong = self.wrong_language(turn.text)
            if not check.unknown and not wrong:
                return None
            first = check
            convo.say(prompt.correction(check.unknown, self.spoken if wrong else None))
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
            outcome = self.registry.call(self.caller, call.name, call.arguments)
            self.found.calls.append(Call(
                call.name, call.arguments, outcome.ok, outcome.duration_ms, outcome.content))
            results.append(ToolResult(call.id, outcome.content, outcome.ok))
        # Every call needs its result, or the conversation is not valid.
        return results + [
            ToolResult(call.id, json.dumps({"error": f"at most {MAX_CALLS} calls at a time"}),
                       False) for call in calls[MAX_CALLS:]]

    def check(self, text: str) -> figures.Check:
        return figures.check(text, figures.known(
            (call.result for call in self.found.calls if call.ok), self.question, self.today))

    def wrong_language(self, text: str) -> bool:
        written = language.detect(text)
        return None not in (self.spoken, written) and written != self.spoken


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
