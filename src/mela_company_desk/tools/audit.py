"""One row in ``audit.tool_calls`` per call, and one in ``audit.questions`` per question.

What cannot be recorded gives no result."""

from __future__ import annotations

import json
import math
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from ..db.settings import DatabaseError

_LONGEST = 4_000


def record(
    conn: psycopg.Connection, *, request_id: str, caller: str, provider: str | None,
    model: str | None, tool: str, arguments: object, ok: bool, error: str | None,
    duration_ms: int,
) -> None:
    try:
        conn.execute(
            "INSERT INTO audit.tool_calls (request_id, caller, provider, model, tool_name, "
            "arguments, ok, error, duration_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (request_id, caller, provider, model, _clean(tool)[:200], Jsonb(_shown(arguments)),
             ok, None if error is None else _clean(error)[:1000], duration_ms))
    except psycopg.Error as e:
        raise DatabaseError(
            "the call could not be written to the audit, so its result is withheld: "
            f"{e.diag.message_primary or type(e).__name__}") from None


def record_question(
    conn: psycopg.Connection, *, request_id: str, caller: str, provider: str, model: str,
    steps: int, stop: str, tokens_in: int, tokens_out: int, duration_ms: int, checked: int,
    corrected: int, flagged: int,
) -> None:
    """Without the question and the answer: what people ask can be personal data."""
    try:
        conn.execute(
            "INSERT INTO audit.questions (request_id, caller, provider, model, steps, stop, "
            "tokens_in, tokens_out, duration_ms, checked, corrected, flagged) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (request_id, caller, provider, _clean(model)[:200], steps, stop, tokens_in,
             tokens_out, duration_ms, checked, corrected, flagged))
    except psycopg.Error as e:
        raise DatabaseError(
            "the question could not be written to the audit, so its answer is withheld: "
            f"{e.diag.message_primary or type(e).__name__}") from None


def _shown(arguments: object) -> object:
    found = _plain(arguments)
    text = json.dumps(found, ensure_ascii=False)
    return found if len(text) <= _LONGEST else {"cut": text[:_LONGEST]}


def _plain(value: Any) -> object:
    """What jsonb can hold: a model may send anything."""
    if isinstance(value, dict):
        return {_clean(str(k)): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return _clean(str(value))


def _clean(text: str) -> str:
    return text.encode("utf-8", "replace").decode().replace("\0", "")
