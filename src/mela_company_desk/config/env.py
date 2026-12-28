"""``${ENV_VAR}`` references."""

from __future__ import annotations

import re
from collections.abc import Mapping

REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def references(text: str) -> list[str]:
    return REFERENCE.findall(text)


def is_single_reference(text: str) -> bool:
    return REFERENCE.fullmatch(text) is not None


def has_malformed_reference(text: str) -> bool:
    return "${" in REFERENCE.sub("", text)


def expand(text: str, env: Mapping[str, str]) -> str:
    """Fill in the variables that are set. One that is unset or empty stays as written, and
    the loader reports it with the setting that needs it."""
    return REFERENCE.sub(lambda m: env.get(m[1]) or m[0], text)
