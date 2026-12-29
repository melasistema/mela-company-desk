"""``kind: rest``: an API that answers with JSON.

Only GET is ever sent, and only to the address in the connector's file: a redirect, or a next page
on another host, would hand the credentials to somebody else.
"""

from __future__ import annotations

import hashlib
import json
import time
from base64 import b64encode
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar, NoReturn

import httpx2

from ..config.connectors import (
    BasicAuth,
    BearerAuth,
    ConnectorBase,
    CursorPagination,
    HeaderAuth,
    LinkPagination,
    NextUrlPagination,
    OAuth2,
    PagePagination,
    RestConnector,
    RestEntity,
)
from .base import NotRead, RawRecord, Setting, SourceError, SourceInfo, Watermark
from .mapped import Incremental, Line, Mark
from .mapping import Cell, CellError, Record

_TIMEOUT = httpx2.Timeout(60, connect=10)
#: One page, unpacked.
_MAX_PAGE = 100 * 1024**2
#: What a busy or restarting server answers. The rest does not get better by waiting.
_BUSY = (429, 502, 503, 504)
#: Seconds before each new try, unless the server says how long.
_WAITS = (2, 10, 30)
_LONGEST_WAIT = 300

_ABSENT = object()


class RestReader(Incremental):
    kind: ClassVar[str] = "rest"
    settings: ClassVar[type[ConnectorBase]] = RestConnector
    unmarked_comes_again: ClassVar[bool] = False

    def __init__(self, settings: RestConnector, setting: Setting) -> None:
        super().__init__(settings.entities, setting)
        self._settings = settings
        self._base = httpx2.URL(settings.base_url.rstrip("/"))
        self._token: str | None = None
        self._next_request = 0.0
        self._waits: tuple[float, ...] = _WAITS

    def discover(self) -> SourceInfo:
        found = []
        self._waits = ()  # somebody is waiting for the answer
        with self._client() as client:
            for entity, mapping in self._settings.entities.items():
                data, response = self._get(client, *self._first(mapping, None))
                items = self._items(entity, mapping, data)
                more = self._after(mapping, 1, items, data, response) is not None
                text = f"{entity}: {len(items)}{' or more' if more else ''}"
                records = [item for item in items if isinstance(item, dict)]
                absent = [c for c in self._columns(entity, mapping)
                          if records and all(_dig(r, c) is _ABSENT for r in records)]
                if absent:
                    text += f" (none of them has: {', '.join(absent)})"
                found.append(text)
        return SourceInfo(found)

    def extract(self, since: Mapping[str, Watermark]) -> Iterator[RawRecord]:
        with self._client() as client:
            for entity, mapping in self._settings.entities.items():
                lines = self._read(client, entity, mapping, self._start(entity, since))
                yield from self._group(self._mappers[entity], lines)

    def _columns(self, entity: str, mapping: RestEntity) -> list[str]:
        return [*self._mappers[entity].columns, *([mapping.watermark] if mapping.watermark else [])]

    # -- records --------------------------------------------------------------

    def _read(self, client: httpx2.Client, entity: str, mapping: RestEntity,
              start: Mark | None) -> Iterator[Line]:
        columns = self._mappers[entity].columns
        number = 0
        for items in self._pages(client, entity, mapping, start):
            for item in items:
                number += 1
                origin = f"{mapping.path} {number}"
                if not isinstance(item, dict):
                    yield Line(origin, NotRead("is not a group of values"))
                    continue
                row: Record = {column: _cell(_dig(item, column)) for column in columns}
                mark = None
                if mapping.watermark is not None:
                    mark = _mark(_dig(item, mapping.watermark))
                    if mark is None:
                        # It would never be asked for again after a change.
                        yield Line(origin, NotRead(
                            f"its {mapping.watermark} is not a time or a whole number, so a "
                            "change to it would not be seen"))
                        continue
                self._saw(entity, mark)
                yield Line(origin, row, mark)

    def _items(self, entity: str, mapping: RestEntity, data: Any) -> list[Any]:
        found = data if mapping.items is None else _dig(data, mapping.items)
        if isinstance(found, list):
            return found
        if mapping.items is None:
            raise SourceError(f"{entity}: the answer is not a list; `items` says where in it the "
                              "list is")
        raise SourceError(f'{entity}: the answer has no list at "{mapping.items}"')

    # -- pages ----------------------------------------------------------------

    def _pages(self, client: httpx2.Client, entity: str, mapping: RestEntity,
               start: Mark | None) -> Iterator[list[Any]]:
        url, params = self._first(mapping, start)
        seen: set[bytes] = set()
        page = 1
        while True:
            # Past the last page, some servers say that it does not exist.
            may_end = page > 1 and isinstance(self._settings.pagination, PagePagination)
            data, response = self._get(client, url, params, may_end=may_end)
            if response.status_code == 404:
                return
            items = self._items(entity, mapping, data)
            # A server that ignores the page it is asked for would answer the same for ever.
            digest = hashlib.sha256(json.dumps(items, default=str).encode()).digest()
            if items and digest in seen:
                raise SourceError(f"{entity}: the server sent the same page twice; check "
                                  "`pagination`")
            seen.add(digest)
            yield items
            following = self._after(mapping, page, items, data, response)
            if following is None:
                return
            url, more = following
            params = params | more if more else {}
            page += 1

    def _first(self, mapping: RestEntity, start: Mark | None) -> tuple[httpx2.URL, dict[str, str]]:
        path = f"{self._base.path.rstrip('/')}/{mapping.path.lstrip('/')}"
        params = dict(mapping.params)
        if mapping.since_param and start is not None:
            params[mapping.since_param] = mapping.since_value.replace("{since}", _ask(start))
        pagination = self._settings.pagination
        if isinstance(pagination, PagePagination):
            params[pagination.param] = str(pagination.first)
            if pagination.size_param:
                params[pagination.size_param] = str(pagination.size)
        return self._base.copy_with(path=path), params

    def _after(self, mapping: RestEntity, page: int, items: list[Any], data: Any,
               response: httpx2.Response) -> tuple[httpx2.URL, dict[str, str]] | None:
        """The page that follows, as an address and what changes in the parameters. An address
        from the server has all of them in it already."""
        pagination = self._settings.pagination
        first = self._first(mapping, None)[0]
        if isinstance(pagination, PagePagination):
            # Not when a page is short: a server may give fewer than it was asked for.
            return (first, {pagination.param: str(pagination.first + page)}) if items else None
        if isinstance(pagination, CursorPagination):
            cursor = _dig(data, pagination.next)
            if cursor in (_ABSENT, None, "", False):
                return None
            if not isinstance(cursor, str | int):
                raise SourceError(f'the answer has no cursor at "{pagination.next}"')
            return first, {pagination.param: str(cursor)}
        link: Any = None
        if isinstance(pagination, LinkPagination):
            link = response.links.get("next", {}).get("url")
        elif isinstance(pagination, NextUrlPagination):
            link = _dig(data, pagination.next)
        if link in (_ABSENT, None, ""):
            return None
        try:
            url = response.url.join(link)
        except (httpx2.InvalidURL, TypeError):
            raise SourceError("the address of the next page is not valid") from None
        if (url.scheme, url.port, self._base.scheme) == ("http", None, "https"):
            # A server behind a proxy often does not know that it is reached over https.
            url = url.copy_with(scheme="https", port=self._base.port)
        if (url.scheme, url.host, url.port) != (self._base.scheme, self._base.host,
                                                self._base.port):
            raise SourceError("the next page is on another server, which is not sent the "
                              "credentials; check `base_url`")
        return url, {}

    # -- requests -------------------------------------------------------------

    def _client(self) -> httpx2.Client:
        return httpx2.Client(timeout=_TIMEOUT, follow_redirects=False, headers={
            "Accept": "application/json", "User-Agent": "mela-company-desk"})

    def _get(self, client: httpx2.Client, url: httpx2.URL, params: Mapping[str, str],
             may_end: bool = False) -> tuple[Any, httpx2.Response]:
        if params:
            url = url.copy_merge_params(params)
        response, content = self._send(client, "GET", url)
        if response.status_code == 401 and isinstance(self._settings.auth, OAuth2):
            self._token = None  # it has run out on the way
            response, content = self._send(client, "GET", url)
        if response.status_code == 404 and may_end:
            return None, response
        if response.status_code != 200:
            self._refused(url, response)
        return _json(url, content), response

    def _refused(self, url: httpx2.URL, response: httpx2.Response) -> NoReturn:
        status, where = response.status_code, f"{url.host}{url.path}"
        if 300 <= status < 400:
            raise SourceError(f"{where} answers with a redirect, which is not followed; use the "
                              "address it points to")
        reason = {401: ": the credentials are not accepted", 403: ": the credentials may not read "
                  "this", 404: ": check `base_url` and `path`", 429: ": too many requests; set "
                  "`requests_per_second`"}.get(status, "")
        raise SourceError(f"{where} answers {status}{reason}")

    def _send(self, client: httpx2.Client, method: str, url: httpx2.URL,
              form: Mapping[str, str] | None = None) -> tuple[httpx2.Response, bytes]:
        """One request, tried again while the server is busy or cannot be reached."""
        for tried in range(len(self._waits) + 1):
            last = tried == len(self._waits)
            wait = 0 if last else self._waits[tried]
            headers = {} if form is not None else self._authorization(client)
            self._pace()
            try:
                with client.stream(method, url, headers=headers, data=form) as response:
                    if response.status_code not in _BUSY or last:
                        content = b""
                        for part in response.iter_bytes():
                            content += part
                            if len(content) > _MAX_PAGE:
                                raise SourceError(f"{url.host}{url.path} sends a page that is too "
                                                  "large; ask for smaller ones in `pagination`")
                        return response, content
                    wait = _retry_after(response) or wait
            except httpx2.HTTPError as e:  # its message can hold the address with its parameters
                if last:
                    raise SourceError(
                        f"{url.host} cannot be reached ({type(e).__name__})") from None
            if wait > _LONGEST_WAIT:
                raise SourceError(f"{url.host} asks to wait {wait:.0f} seconds; ask it for less "
                                  "with `requests_per_second`")
            time.sleep(wait)
        raise AssertionError("unreachable")

    def _pace(self) -> None:
        if self._settings.requests_per_second:
            now = time.monotonic()
            time.sleep(max(0, self._next_request - now))
            self._next_request = (max(now, self._next_request)
                                  + 1 / self._settings.requests_per_second)

    def _authorization(self, client: httpx2.Client) -> dict[str, str]:
        auth = self._settings.auth
        if isinstance(auth, BearerAuth):
            return {"Authorization": f"Bearer {auth.token.get_secret_value()}"}
        if isinstance(auth, HeaderAuth):
            return {auth.header: auth.value.get_secret_value()}
        if isinstance(auth, BasicAuth):
            pair = f"{auth.username}:{auth.password.get_secret_value()}".encode()
            return {"Authorization": f"Basic {b64encode(pair).decode()}"}
        if isinstance(auth, OAuth2):
            self._token = self._token or self._new_token(client, auth)
            return {"Authorization": f"Bearer {self._token}"}
        return {}

    def _new_token(self, client: httpx2.Client, auth: OAuth2) -> str:
        url = httpx2.URL(auth.token_url)
        response, content = self._send(client, "POST", url, {
            "grant_type": "client_credentials", "client_id": auth.client_id,
            "client_secret": auth.client_secret.get_secret_value(),
            **({"scope": auth.scope} if auth.scope else {})})
        if response.status_code != 200:
            raise SourceError(f"{url.host}{url.path} gives no token (it answers "
                              f"{response.status_code}); check `auth`")
        data = _json(url, content)
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise SourceError(f"{url.host}{url.path} gives no token; check `auth`")
        return token


def _json(url: httpx2.URL, content: bytes) -> Any:
    def refuse(constant: str) -> NoReturn:
        raise ValueError(constant)

    try:
        # An amount is never a floating-point number.
        return json.loads(content, parse_float=Decimal, parse_constant=refuse)
    except (ValueError, RecursionError):
        raise SourceError(f"{url.host}{url.path} does not answer with JSON") from None


def _dig(data: Any, path: str) -> Any:
    """What is at a dotted path. A name that has dots itself is found first."""
    if not isinstance(data, dict):
        return _ABSENT
    if path in data:
        return data[path]
    head, dot, rest = path.partition(".")
    while dot:
        if head in data and (found := _dig(data[head], rest)) is not _ABSENT:
            return found
        more, dot, rest = rest.partition(".")
        head = f"{head}.{more}"
    # A group that is null has none of its values.
    return _ABSENT


def _cell(value: Any) -> Cell:
    if value is _ABSENT:
        return None
    if isinstance(value, dict | list):
        return CellError("holds a list or a group, not one value")
    found: Cell = value
    return found


def _mark(value: Any) -> Mark | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
    except ValueError:
        return None


def _ask(start: Mark) -> str:
    """The watermark, as APIs expect it: seconds, and Z for UTC."""
    if isinstance(start, int):
        # Many servers answer with what is after it, and not with what is at it.
        return str(start - 1)
    if not isinstance(start, datetime):
        return start.isoformat()
    if start.tzinfo is None:
        return start.isoformat(timespec="seconds")
    return start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _retry_after(response: httpx2.Response) -> float | None:
    given = response.headers.get("Retry-After", "")
    if given.isdigit():
        return float(given)
    try:
        return max(0.0, (parsedate_to_datetime(given) - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError):
        return None
