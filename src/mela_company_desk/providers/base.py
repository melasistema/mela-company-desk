"""What the agent sees of a model, whoever serves it."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from ..tools.registry import Tool

#: unreachable: no answer at the address. slow: longer than `timeout`. key: refused. model: not
#: there. failed: anything else. unset: a variable of the setting has no value.
Kind = Literal["unreachable", "slow", "key", "model", "failed", "unset"]


class ProviderError(Exception):
    """A model that did not answer. The message never holds a key."""

    def __init__(self, kind: Kind, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    #: Text where the model writes JSON itself; the registry reads both.
    arguments: object


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    ok: bool = True
    #: It holds passages of documents to read. With `thinking: auto` that is when it starts.
    passages: bool = False


@dataclass(frozen=True)
class Turn:
    text: str
    calls: tuple[ToolCall, ...] = ()
    #: cut: at the length limit. paused: ask again as it is.
    stop: Literal["end", "calls", "cut", "refused", "paused"] = "end"
    tokens_in: int = 0
    tokens_out: int = 0
    #: The model that answered, where the server says so.
    model: str | None = None


@dataclass(frozen=True)
class Exchange:
    """An earlier question of the same person, and what it was answered."""

    question: str
    answer: str


class Conversation(Protocol):
    """One question, kept in the provider's own format. It is only ever added to."""

    def step(self) -> Turn: ...
    def results(self, results: Sequence[ToolResult]) -> None: ...
    def say(self, text: str) -> None: ...


class Provider(Protocol):
    name: str
    model: str

    def start(self, system: str, question: str, tools: Sequence[Tool[Any]],
              previous: Sequence[Exchange] = ()) -> Conversation: ...

    def missing(self) -> str | None:
        """Why the model cannot be used, or None. For `config check`."""


def shown(text: object, key: str) -> str:
    """What a server said, short and without the key."""
    words = " ".join(str(text).split())
    if key:
        words = words.replace(key, "***")
    return words[:300]
