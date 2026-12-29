"""``kind: rest``: from a server on this machine that misbehaves in every way a real one does."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import TypeAdapter
from test_file import COMPANY, run

from mela_company_desk.config.base import Context
from mela_company_desk.config.connectors import Connector
from mela_company_desk.connectors import rest
from mela_company_desk.connectors.base import Setting, SourceError
from mela_company_desk.connectors.registry import connector

ENV = {"KEY": "sk-very-secret-value"}
ROWS = [{"id": n, "name": f"Test {n}", "at": f"2026-01-0{n}T10:00:00Z"} for n in range(1, 6)]


class Server:
    """Answers with what the test's function gives: (status, body) or (status, body, headers)."""

    def __init__(self):
        self.asked = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                form = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                outer.asked.append((self.command, parts.path, query, dict(self.headers), form))
                status, body, *headers = outer.give(parts.path, query, self.headers)
                content = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                for name, value in (headers[0] if headers else {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(content)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}/api"
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()

    def give(self, path, query, headers):
        return 200, ROWS

    def queries(self):
        return [query for _, _, query, _, _ in self.asked]


@contextmanager
def serving():
    server = Server()
    try:
        yield server
    finally:
        server.http.shutdown()
        server.http.server_close()


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(rest, "_WAITS", (0, 0, 0))
    with serving() as server:
        yield server


def make(server, entity=None, **settings):
    data = {"name": "crm", "kind": "rest", "base_url": server.url, "entities": {"accounts": {
        "path": "/accounts", "id": "id", "fields": {"name": "name"}, **(entity or {})}}} | settings
    return connector(TypeAdapter(Connector).validate_python(data, context=Context(ENV)),
                     Setting(COMPANY))


def ids(server, **settings):
    rows, refused = run(make(server, **settings))
    assert not refused
    return [row.source_id for row in rows]


ALL = ["1", "2", "3", "4", "5"]


# -- pages --------------------------------------------------------------------


def test_one_answer(server):
    assert ids(server) == ALL
    assert server.asked[0][1] == "/api/accounts"
    assert server.asked[0][3]["User-Agent"] == "mela-company-desk"


@pytest.mark.parametrize("past_the_end", [(200, []), (404, {})])
def test_pages_are_read_until_an_empty_one(server, past_the_end):
    # It gives two where three are asked for, so a short page is not the last.
    def give(path, query, headers):
        page = int(query["page"]) - 1
        return (200, ROWS[page * 2:page * 2 + 2]) if page < 3 else past_the_end

    server.give = give
    assert ids(server, pagination={"type": "page", "size_param": "n", "size": 3}) == ALL
    assert server.queries()[-1] == {"page": "4", "n": "3"}


def test_a_missing_first_page_is_an_error(server):
    server.give = lambda *_: (404, {})
    with pytest.raises(SourceError, match="answers 404: check `base_url` and `path`"):
        ids(server, pagination={"type": "page"})


def test_a_server_that_ignores_the_page(server):
    with pytest.raises(SourceError, match="the same page twice"):
        ids(server, pagination={"type": "page"})


def test_a_cursor(server):
    def give(path, query, headers):
        at = int(query.get("after", 0))
        return 200, {"data": {"list": ROWS[at:at + 2]},
                     "meta": {"next": at + 2 if at + 2 < 5 else None}}

    server.give = give
    assert ids(server, entity={"items": "data.list"},
               pagination={"type": "cursor", "param": "after", "next": "meta.next"}) == ALL


@pytest.mark.parametrize("kind", ["link", "next_url"])
def test_an_address_from_the_server(server, kind):
    def give(path, query, headers):
        at = int(query.get("skip", 0))
        more = f"/api/accounts?skip={at + 2}&%24filter=x" if at + 2 < 5 else None
        body = {"value": ROWS[at:at + 2]}
        if kind == "next_url":
            return 200, body | ({"@odata.nextLink": server.url[:-4] + more} if more else {})
        return 200, body, {"Link": f'<{more}>; rel="next"'} if more else {}

    server.give = give
    assert ids(server, entity={"items": "value", "params": {"$filter": "x"}},
               pagination={"type": kind}) == ALL
    assert server.queries() == [{"$filter": "x"}, {"skip": "2", "$filter": "x"},
                                {"skip": "4", "$filter": "x"}]


def test_the_credentials_stay_with_the_server(server):
    auth = {"type": "bearer", "token": "${KEY}"}
    with serving() as other:
        server.give = lambda *_: (200, {"value": ROWS, "@odata.nextLink": other.url + "/x"})
        with pytest.raises(SourceError, match="the next page is on another server"):
            ids(server, entity={"items": "value"}, pagination={"type": "next_url"}, auth=auth)
        server.give = lambda *_: (302, {}, {"Location": other.url})
        with pytest.raises(SourceError, match="a redirect, which is not followed"):
            ids(server, auth=auth)
        assert other.asked == []


# -- credentials --------------------------------------------------------------


@pytest.mark.parametrize(("auth", "header", "value"), [
    ({"type": "bearer", "token": "${KEY}"}, "Authorization", "Bearer sk-very-secret-value"),
    ({"type": "header", "header": "X-Key", "value": "${KEY}"}, "X-Key", "sk-very-secret-value"),
    ({"type": "basic", "username": "me", "password": "${KEY}"}, "Authorization",
     "Basic bWU6c2stdmVyeS1zZWNyZXQtdmFsdWU="),
])
def test_credentials(server, auth, header, value):
    ids(server, auth=auth)
    assert server.asked[0][3][header] == value


def test_oauth2_and_a_token_that_runs_out(server):
    tokens = []

    def give(path, query, headers):
        if path == "/token":
            tokens.append(f"token-{len(tokens)}")
            return 200, {"access_token": tokens[-1]}
        page = int(query["page"])
        if headers["Authorization"] != f"Bearer token-{min(page, 2) - 1}":
            return 401, {}
        return 200, ROWS[page - 1:page]

    server.give = give
    auth = {"type": "oauth2", "token_url": server.url[:-4] + "/token", "client_id": "me",
            "client_secret": "${KEY}", "scope": "read"}
    assert ids(server, auth=auth, pagination={"type": "page"}) == ALL
    assert len(tokens) == 2
    method, _, _, headers, form = server.asked[0]
    assert method == "POST" and "Authorization" not in headers
    assert form == ("grant_type=client_credentials&client_id=me&"
                    "client_secret=sk-very-secret-value&scope=read")
    server.give = lambda *_: (400, {"error": "sk-very-secret-value"})
    with pytest.raises(SourceError, match="gives no token") as e:
        ids(server, auth=auth)
    assert "secret-value" not in str(e.value)


# -- trouble ------------------------------------------------------------------


def test_a_busy_server_is_asked_again(server, monkeypatch):
    slept = []
    monkeypatch.setattr(rest.time, "sleep", slept.append)
    answers = [(429, {}, {"Retry-After": "7"}), (503, {}), (200, ROWS)]
    server.give = lambda *_: answers.pop(0)
    assert ids(server) == ALL
    assert slept == [7, 0]
    server.give = lambda *_: (429, {}, {"Retry-After": "9000"})
    with pytest.raises(SourceError, match="asks to wait 9000 seconds"):
        ids(server)


@pytest.mark.parametrize(("answer", "message", "times"), [
    ((503, {}), "answers 503", 4),
    ((500, {"trace": "Test Supply"}), "answers 500", 1),
    ((401, {}), "the credentials are not accepted", 1),
    ((200, b"<html>Test Supply</html>"), "does not answer with JSON", 1),
    ((200, b'[{"id": NaN}]'), "does not answer with JSON", 1),
    ((200, {"data": []}), "`items` says where", 1),
])
def test_an_answer_that_is_an_error(server, answer, message, times):
    server.give = lambda *_: answer
    with pytest.raises(SourceError, match=message) as e:
        ids(server)
    assert "Test Supply" not in str(e.value)
    assert len(server.asked) == times


def test_a_connection_that_breaks_halfway(server):
    def give(path, query, headers):
        if query["page"] == "2":
            return 200, b"[", {"Content-Length": "500"}
        return 200, ROWS[:2]

    server.give = give
    with pytest.raises(SourceError, match="127.0.0.1 cannot be reached"):
        ids(server, pagination={"type": "page"})


def test_the_pace(server, monkeypatch):
    slept = []
    monkeypatch.setattr(rest.time, "sleep", slept.append)
    monkeypatch.setattr(rest.time, "monotonic", lambda: 100.0)
    server.give = lambda path, query, headers: (200, ROWS[int(query["page"]) - 1:][:1])
    ids(server, requests_per_second=4, pagination={"type": "page"})
    assert slept == [0, 0.25, 0.5, 0.75, 1.0, 1.25]


# -- records ------------------------------------------------------------------


def test_values(server):
    server.give = lambda *_: (200, (
        b'[{"id": 1001, "who": {"vat": "IT1", "vat.id": "IT2"}, "a.b": {"c": "x"}, "net": 0.1},'
        b'{"id": "b", "who": null, "a.b": {"c": [1]}}, 7, {"who": {}}]'))
    source = make(server, entities={"companies": {"path": "/companies", "id": "id", "fields": {
        "name": "a.b.c", "vat_id": "who.vat.id", "tax_id": "who.vat", "city": "net"}}})
    rows, refused = run(source)
    assert [(r.source_id, r.values) for r in rows] == [
        ("1001", {"name": "x", "vat_id": "IT2", "tax_id": "IT1", "city": "0.1"})]
    assert [r[1:4] for r in refused] == [
        ("/companies 2", "name", "holds a list or a group, not one value"),
        ("/companies 3", "", "is not a group of values"),
        ("/companies 4", "id", "its id is empty")]


SINCE = {"watermark": "at", "since_param": "since"}


@pytest.mark.parametrize(("value", "watermark", "asked"), [
    ("2026-01-05T10:00:00.123Z", "2026-01-05T10:00:00.123000+00:00", "2026-01-05T09:45:00Z"),
    ("2026-01-05T10:00:00+02:00", "2026-01-05T08:00:00+00:00", "2026-01-05T07:45:00Z"),
    ("2026-01-05T10:00:00", "2026-01-05T10:00:00", "2026-01-05T09:45:00"),
    ("2026-01-05", "2026-01-05", "2026-01-04"), (77, "77", "76"),
])
def test_where_the_next_sync_starts(server, value, watermark, asked):
    server.give = lambda *_: (200, [{"id": 1, "name": "x", "at": value}])
    source = make(server, entity=SINCE)
    run(source)
    assert server.queries() == [{}]
    assert source.watermarks({}) == {"accounts": watermark}
    server.give = lambda *_: (200, [])
    source = make(server, entity=SINCE | {"since_value": "changed ge {since}"})
    assert list(source.extract({"accounts": watermark})) == []
    assert server.queries()[-1] == {"since": f"changed ge {asked}"}
    assert source.watermarks({}) == {"accounts": watermark}


def test_a_record_without_a_time_holds_the_watermark(server):
    server.give = lambda *_: (200, [ROWS[4], {"id": 9, "name": "x", "at": None}])
    source = make(server, entity=SINCE)
    held = [r.mark for r in source.extract({"accounts": "2026-01-01T00:00:00+00:00"})
            if r.origin == "/accounts 2"]
    assert held == [None]
    assert source.watermarks({"accounts": held}) == {"accounts": "2026-01-01T00:00:00+00:00"}
    first = make(server, entity=SINCE)
    list(first.extract({}))
    assert first.watermarks({"accounts": held}) == {}  # so the next one reads everything


def test_times_of_two_kinds(server):
    server.give = lambda *_: (200, [ROWS[0], ROWS[1] | {"at": 5}])
    with pytest.raises(SourceError, match="are not all of one kind"):
        run(make(server, entity=SINCE))


def test_config_check(server):
    server.give = lambda path, query, headers: (200, {"value": ROWS, "@odata.nextLink": "/x"})
    source = make(server, entity={"items": "value", "fields": {"name": "name", "city": "town"}},
                  pagination={"type": "next_url"})
    assert source.discover().found == ["accounts: 5 or more (none of them has: town)"]
    assert len(server.asked) == 1
