"""Reading one YAML file, and refusing what YAML would otherwise change without a word."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from .errors import Problem, format_path

Loc = tuple[str | int, ...]

#: ``scheme://user:password@host``, in any setting.
_URL_PASSWORD = re.compile(r"://[^/\s:@]*:[^/\s@]+@")
#: Tokens whose shape gives them away.
_TOKEN = re.compile(
    r"\b(sk-[\w-]{16,}|xox[abeoprs]-[\w-]{10,}|gh[opsu]_\w{20,}|AKIA[0-9A-Z]{16})"
    r"|hooks\.slack\.com/services/\w"
)

SECRET_MESSAGE = "a secret must be written as ${ENV_VAR}, never in the file itself"


def read(path: Path, name: str) -> tuple[Any, list[Problem]]:
    """The file's data, or the reasons it cannot be used. An empty file is an empty mapping."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None, [Problem(name, "", "is not UTF-8 text")]
    except OSError as e:
        return None, [Problem(name, "", f"cannot be read ({e.strerror})")]

    try:
        if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(text, yaml.SafeLoader)):
            return None, [Problem(name, "", "YAML aliases (*name) are not supported")]
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        problems = [Problem(name, format_path(loc), msg) for loc, msg in _key_problems(root)]
        if problems:
            return None, problems
        data = yaml.safe_load(text)
    except yaml.MarkedYAMLError as e:
        # `str(e)` would quote the line, and the line may hold a secret.
        line = f"line {e.problem_mark.line + 1}" if e.problem_mark else ""
        return None, [Problem(name, line, f"not valid YAML: {e.problem}")]
    except (yaml.YAMLError, ValueError):
        return None, [Problem(name, "", "not valid YAML")]

    data = {} if data is None else data
    if not isinstance(data, dict):
        return None, [Problem(name, "", "should be a group of settings (key: value)")]
    return data, []


def _key_problems(node: yaml.Node | None, loc: Loc = ()) -> Iterator[tuple[Loc, str]]:
    if isinstance(node, yaml.SequenceNode):
        for i, item in enumerate(node.value):
            yield from _key_problems(item, (*loc, i))
    elif isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode):
                yield loc, "a key should be plain text"
                continue
            here = (*loc, key.value)
            if key.tag != "tag:yaml.org,2002:str":
                yield here, "YAML does not read this key as text; write it in quotes"
            if key.value in seen:
                yield here, "this key is written twice"
            seen.add(key.value)
            yield from _key_problems(value, here)


def strings(data: Any, loc: Loc = ()) -> Iterator[tuple[Loc, str]]:
    """Every text value in the file, with where it is."""
    if isinstance(data, str):
        yield loc, data
    elif isinstance(data, dict):
        for key, value in data.items():
            yield from strings(value, (*loc, key))
    elif isinstance(data, list):
        for i, value in enumerate(data):
            yield from strings(value, (*loc, i))


def literal_secrets(data: Any, name: str) -> list[Problem]:
    """Passwords in URLs and recognizable tokens, wherever they were written.

    Settings that are secrets by definition are checked by their own type
    (:data:`.base.Secret`); this catches one that ended up somewhere else.
    """
    return [
        Problem(name, format_path(loc), SECRET_MESSAGE)
        for loc, text in strings(data)
        if _URL_PASSWORD.search(text) or _TOKEN.search(text)
    ]
