"""Problems in a config folder, and how they are worded.

A message names the file and the setting, and says what to write instead. It never repeats
the value it found: the value may be a secret somebody pasted into the wrong place.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from pydantic_core import ErrorDetails

Level = Literal["error", "warning"]


@dataclass(frozen=True)
class Problem:
    file: str
    path: str
    message: str
    level: Level = "error"
    #: The environment variable that is not set, when that is the problem.
    variable: str = ""

    def __str__(self) -> str:
        where = f"{self.file}: {self.path}" if self.path else self.file
        return f"{where}: {self.message}"


class ConfigError(Exception):
    """A config folder that cannot be used."""

    def __init__(self, problems: Iterable[Problem]) -> None:
        self.problems = list(problems)
        super().__init__("\n".join(str(p) for p in self.problems))


def suggestion(word: object, known: Iterable[str]) -> str:
    """``; did you mean "x"?``, or nothing when no known word is close."""
    close = difflib.get_close_matches(str(word).lower(), list(known), n=1, cutoff=0.6)
    return f'; did you mean "{close[0]}"?' if close else ""


def format_path(loc: Iterable[str | int]) -> str:
    """``("match", 0, "key")`` as ``match[0].key``."""
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += f".{part}" if out else part
    return out


def _is_marker(part: str | int) -> bool:
    # Union tags are written "<...>" throughout the models, so that they can be told apart
    # from a key somebody wrote; "[key]" is pydantic's own mark for a dict key.
    return isinstance(part, str) and (part.startswith("<") or part == "[key]")


def _parent(data: Any, loc: list[str | int]) -> Any:
    for part in loc[:-1]:
        try:
            data = data[part]
        except (KeyError, IndexError, TypeError):
            return None
    return data


def _wrong_type(value: object, wanted: str) -> str:
    """YAML silently turns some plain words into other types; say which, and the way out."""
    if isinstance(value, bool):
        return (
            f"should be {wanted}, but YAML read true/false "
            "(it reads NO, no, on and off that way); write it in quotes"
        )
    if isinstance(value, date):
        return f"should be {wanted}, but YAML read a date; write it in quotes"
    if isinstance(value, int | float):
        return f"should be {wanted}, but YAML read a number; write it in quotes"
    if value is None:
        return f"is empty; it should be {wanted}"
    return f"should be {wanted}"


def from_pydantic(
    file: str, error: ErrorDetails, data: Any, known_keys: Mapping[int, list[str]]
) -> Problem:
    loc = [part for part in error["loc"] if not _is_marker(part)]
    kind, value, ctx = error["type"], error["input"], error.get("ctx", {})

    if kind == "extra_forbidden":
        known = known_keys.get(id(_parent(data, loc)), [])
        message = f"unknown key{suggestion(loc[-1], known)}"
    elif kind == "missing":
        message = "this setting is required"
    elif kind == "string_type":
        message = _wrong_type(value, "text")
    elif kind in ("string_too_short", "too_short"):
        message = "is empty" if isinstance(value, str) else "needs at least 1 entry"
    elif kind == "literal_error":
        expected = str(ctx.get("expected", ""))
        message = f"should be {expected}"
        if isinstance(value, str):
            message += suggestion(value, [w.strip("' ") for w in expected.replace(" or ", ",")
                                          .split(",")])
        elif isinstance(value, bool):
            message = _wrong_type(value, expected)
    elif kind in ("model_type", "model_attributes_type", "dict_type"):
        message = "should be a group of settings (key: value)"
    elif kind == "list_type":
        message = "should be a list"
    elif kind in ("int_type", "float_type", "int_from_float"):
        message = (
            "should be a number, written without quotes; "
            "a number cannot come from an ${ENV_VAR}"
        )
    else:
        # Our own messages, and pydantic's for bounds. Neither quotes the value.
        message = error["msg"].replace("Input should be", "should be")
    return Problem(file, format_path(loc), message)
