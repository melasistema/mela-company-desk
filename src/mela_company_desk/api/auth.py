"""Who is calling: the key, its roles and the language, before anything else is looked at."""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import quote

from starlette.datastructures import Headers, MutableHeaders, QueryParams
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..config.roles import Roles
from ..i18n import negotiate
from ..tools.registry import Caller
from . import errors

log = logging.getLogger(__name__)

SHORTEST = 32
#: Bytes of one request. A question of 4,000 characters fits, however it is written.
MAX_BODY = 64 * 1024
#: The only path that needs no key.
HEALTH = "/health"


class KeyProblem(Exception):
    """API_KEYS cannot be used. The message never holds a key."""


@dataclass(frozen=True)
class Key:
    #: What roles.yaml and the audit call it.
    id: str
    roles: frozenset[str]


def read_keys(text: str | None, roles: Roles) -> dict[str, Key]:
    """The keys of ``API_KEYS``, by their hash: the keys themselves are not kept."""
    found = {}
    given = [key.strip() for key in (text or "").split(",") if key.strip()]
    if not given:
        raise KeyProblem("API_KEYS is not set, and nobody may call without a key; "
                         "make one with: openssl rand -hex 32")
    for number, key in enumerate(given, 1):
        if len(key) < SHORTEST:
            raise KeyProblem(f"key {number} of API_KEYS has fewer than {SHORTEST} characters; "
                             "make one with: openssl rand -hex 32")
        if not key.isascii() or not key.isprintable():
            raise KeyProblem(f"key {number} of API_KEYS has characters that a header cannot hold")
        digest = _hash(key)
        id = digest[:12]
        found[digest] = Key(id, frozenset(roles.api_keys.get(id, roles.default_roles)))
    return found


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class Door:
    """Around the whole app, so that no path, and no body, is read for somebody without a key."""

    def __init__(self, app: ASGIApp, keys: Mapping[str, Key], languages: Sequence[str]) -> None:
        self.app, self.keys, self.languages = app, keys, languages

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start = time.monotonic()
        headers = Headers(scope=scope)
        # By its hash, so that how long this takes says nothing about the keys there are.
        key = self.keys.get(_hash(headers.get("x-api-key", "")))
        wanted = (QueryParams(scope["query_string"]).get("lang"), headers.get("accept-language"))
        caller = Caller(
            f"key:{key.id}" if key else "nobody", key.roles if key else frozenset(),
            negotiate(",".join(filter(None, wanted)), self.languages), request_id=uuid.uuid4().hex)
        scope.setdefault("state", {})["caller"] = caller
        status = 0

        async def answer(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                sent = MutableHeaders(scope=message)
                sent["X-Request-ID"] = caller.request_id
                # A company's figures: nobody on the way keeps a copy.
                sent["Cache-Control"] = "no-store"
            await send(message)

        app = self.app
        length = headers.get("content-length", "")
        if not key and scope["path"] != HEALTH:
            app = errors.response(caller, "key")
        elif length.isdecimal() and int(length) > MAX_BODY:
            # A body that does not say its length is counted by the framework as it arrives.
            app = errors.response(caller, "too_large")
        try:
            await app(scope, receive, answer)
        finally:
            if scope["path"] != HEALTH or status != 200:
                log.info("%s %s %s %s %s %d ms", caller.request_id, caller.name, scope["method"],
                         quote(scope["path"]), status or "-", (time.monotonic() - start) * 1000)
        return None
