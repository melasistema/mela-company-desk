"""The HTTP API without a database: keys, languages, errors, and a model that is not there."""

import hashlib
import json
import logging
import socket
import threading
import time
from types import SimpleNamespace

import pytest
import uvicorn
from conftest import DELETE
from starlette.testclient import TestClient

from mela_company_desk import __version__, api
from mela_company_desk.agent.loop import Answer, Cancelled
from mela_company_desk.api import chat, routes
from mela_company_desk.api.auth import KeyProblem, read_keys
from mela_company_desk.api.errors import STATUS
from mela_company_desk.cli import main
from mela_company_desk.config.roles import Roles
from mela_company_desk.db.settings import DatabaseError, database
from mela_company_desk.i18n import LANGUAGES
from mela_company_desk.providers import ProviderError

KEY = "k" * 40
ID = hashlib.sha256(KEY.encode()).hexdigest()[:12]
ROLES = Roles(api_keys={ID: ["management"]}, default_roles=["staff"])
# Nothing listens there.
NOWHERE = {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": "1", "TOOL_READER_PASSWORD": "hunter2",
           "AUDIT_WRITER_PASSWORD": "hunter2", "POSTGRES_PASSWORD": "hunter2"}


@pytest.fixture
def client(folder):
    def client(key=KEY, model=None, **headers):
        config, _ = folder.check()
        config.company.languages[:] = ["it", "en"]
        app = api.create(config, database(NOWHERE, only=api.ROLES), read_keys(KEY, ROLES),
                         model or (lambda llm: SimpleNamespace(name="p", model="m")))
        return TestClient(app, raise_server_exceptions=False,
                          headers={**({"x-api-key": key} if key else {}), **headers})
    return client


def error(response, status, code):
    assert response.status_code == status, response.text
    found = response.json()["error"]
    assert found["code"] == code and found["message"]
    assert found["request_id"] == response.headers["x-request-id"]
    assert "hunter2" not in response.text and KEY not in response.text
    return found


# -- keys ---------------------------------------------------------------------


def test_keys_have_the_roles_of_their_id():
    other = "o" * 32
    keys = read_keys(f" {KEY} ,, {other}", ROLES)
    assert [key.roles for key in keys.values()] == [{"management"}, {"staff"}]
    assert next(iter(keys.values())).id == ID
    assert KEY not in repr(keys)


@pytest.mark.parametrize(("text", "message"), [
    (None, "API_KEYS is not set"), ("", "API_KEYS is not set"), (" , ", "API_KEYS is not set"),
    (f"{KEY},short", "key 2 of API_KEYS has fewer than 32"),
    ("é" * 32, "characters that a header cannot hold"),
])
def test_keys_that_are_refused(text, message):
    with pytest.raises(KeyProblem, match=message) as e:
        read_keys(text, ROLES)
    assert "short" not in str(e.value) and KEY not in str(e.value)


@pytest.mark.parametrize("key", [None, "", KEY[:-1], KEY + "x", "ü" * 40])
@pytest.mark.parametrize("path", ["/me", "/tools", "/desk", "/info", "/openapi.json", "/nowhere"])
def test_without_a_right_key_nothing_is_said(client, key, path):
    headers = {} if key is None else {"x-api-key": key.encode()}
    error(client(None).get(path, headers=headers), 401, "key")


def test_a_body_is_not_read_without_a_key(client):
    def body():
        raise AssertionError("it was read")
        yield b""
    app = client(None).app
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        body()
        raise AssertionError("it was read")
    import asyncio
    asyncio.run(app({"type": "http", "method": "POST", "path": "/chat", "query_string": b"",
                     "headers": []}, receive, send))
    assert sent[0]["status"] == 401


def test_me_and_info(client):
    assert client().get("/me").json() == {"key_id": ID, "roles": ["management"]}
    assert client().get("/info").json() == {
        "version": __version__, "company": "Test Co", "currency": "EUR",
        "languages": ["it", "en"], "assistant": True}


def test_no_other_site_can_use_it(client):
    found = client().options("/me", headers={
        "origin": "https://elsewhere.example", "access-control-request-method": "GET"})
    assert not [name for name in found.headers if name.startswith("access-control")]
    assert client().get("/me").headers["cache-control"] == "no-store"


# -- languages and errors -----------------------------------------------------


@pytest.mark.parametrize(("query", "header", "language"), [
    ("", None, "it"), ("?lang=en", None, "en"), ("?lang=en", "it", "en"),
    ("", "en-GB,it;q=0.5", "en"), ("?lang=xx", "en", "en"), ("?lang=xx", "fr", "it"),
])
def test_the_language_of_an_error(client, query, header, language):
    headers = {"accept-language": header} if header else {"accept-language": ""}
    found = error(client().get(f"/nowhere{query}", headers=headers), 404, "path")
    assert found["message"] == LANGUAGES[language].texts["error.path"]


def test_every_error_has_its_text():
    texts = {key.removeprefix("error.") for key in LANGUAGES["en"].texts
             if key.startswith("error.")}
    assert texts == set(STATUS)


@pytest.mark.parametrize(("path", "body", "detail"), [
    ("/chat", {}, "question: Field required"),
    ("/chat", {"question": "   "}, "question: String should have at least 1 character"),
    ("/chat", {"question": "x" * 4001}, "question: String should have at most 4000 characters"),
    ("/chat", {"question": "q", "modle": "secret-value"}, "modle: Extra inputs"),
    ("/chat", {"question": "q", "previous": [{"question": "q", "answer": "a"}] * 4},
     "previous: List should have at most 3 items"),
    ("/chat", {"question": "q", "previous": [{"question": "q", "answer": "x" * 4001}]},
     "previous[0].answer: String should have at most 4000 characters"),
    ("/desk/by_month", {"page": 0}, "page: Input should be greater than or equal to 1"),
    ("/desk/by_month", {"sort": {}}, "sort.column: Field required"),
    ("/tools/x/invoke", [1], "body: Input should be a valid dictionary"),
])
def test_a_wrong_body_says_where(client, path, body, detail):
    found = error(client().post(path, json=body), 422, "invalid")
    assert detail in found["detail"] and "secret-value" not in found["detail"]


def test_a_body_that_is_not_json(client):
    json_ = {"content-type": "application/json"}
    assert error(client().post("/chat", content="{no", headers=json_), 422, "invalid")[
        "detail"] == "the body is not valid JSON"
    error(client().post("/chat", content="[" * 60_000, headers=json_), 422, "invalid")
    error(client().post("/chat", content=b" " * (api.MAX_BODY + 1), headers=json_),
          413, "too_large")
    error(client().post("/chat", content=(b" " * 1000 for _ in range(100)), headers=json_),
          413, "too_large")


def test_a_wrong_method_says_which_is_right(client):
    found = client().get("/chat")
    error(found, 405, "method")
    assert found.headers["allow"] == "POST"


def test_a_database_that_is_down(client, caplog):
    error(client(None).get("/health"), 503, "database")
    error(client().post("/tools/find_company/invoke", json={"query": "x"}), 503, "database")
    assert "cannot connect to company at 127.0.0.1:1" in caplog.text
    assert "hunter2" not in caplog.text


def test_what_fails_inside_stays_inside(client, monkeypatch, caplog):
    def broken(*_, **__):
        raise RuntimeError("hunter2 in core.secret")
    monkeypatch.setattr(routes, "ask", broken)
    found = error(client().post("/chat", json={"question": "q"}), 500, "failed")
    assert f"{found['request_id']} failed: RuntimeError" in caplog.text
    assert "core.secret" not in json.dumps(found)


def test_the_log_names_the_caller_and_not_the_key(client, caplog):
    caplog.set_level(logging.INFO, "mela_company_desk.api")
    request = client().get("/no%0Awhere").headers["x-request-id"]
    [line] = [r.getMessage() for r in caplog.records if r.name.startswith("mela_company_desk")]
    assert line.startswith(f"{request} key:{ID} GET /no%0Awhere 404 ") and KEY not in line


# -- the model ----------------------------------------------------------------


@pytest.mark.parametrize(("kind", "status", "code"), [
    ("slow", 504, "model_slow"), ("unreachable", 502, "model"), ("key", 502, "model"),
    ("unset", 502, "model"),
])
def test_a_model_that_does_not_answer(client, monkeypatch, caplog, kind, status, code):
    def ask(*_, **__):
        raise ProviderError(kind, "at http://llm.internal:8000")
    monkeypatch.setattr(routes, "ask", ask)
    found = client().post("/chat", json={"question": "q"})
    error(found, status, code)
    assert "llm.internal" not in found.text and "llm.internal" in caplog.text


def test_one_question_too_many(folder, client, monkeypatch):
    folder.set("llm.yaml", "limits", {"max_concurrent_chats": 1})
    codes = []

    def ask(question, **_):
        if question == "first":
            codes.append(app.post("/chat", json={"question": "second"}).status_code)
        if question == "fails":
            raise ProviderError("failed", "x")
        return Answer("r", "p", "m", "it", text="ok")
    monkeypatch.setattr(routes, "ask", ask)
    app = client()
    assert app.post("/chat", json={"question": "fails"}).status_code == 502
    assert app.post("/chat", json={"question": "first"}).json()["stop"] == "answered"
    assert codes == [429]
    assert app.post("/chat", json={"question": "third"}).status_code == 200


LINES = {"accept": "application/x-ndjson"}


def lines(response):
    return [json.loads(line) for line in response.text.splitlines()]


def test_the_steps_come_as_lines_and_the_answer_last(client, monkeypatch):
    asked = []

    def ask(question, *, previous, progress, **_):
        asked.append([(one.question, one.answer) for one in previous])
        progress({"event": "thinking"})
        progress({"event": "tool", "name": "x", "title": "Ricerca"})
        return Answer("r", "p", "m", "it", text="ok")
    monkeypatch.setattr(routes, "ask", ask)
    body = {"question": "q", "previous": [{"question": "a", "answer": "b"}]}
    found = client().post("/chat", json=body, headers=LINES)
    assert found.headers["content-type"].startswith("application/x-ndjson")
    assert [line["event"] for line in lines(found)] == ["thinking", "tool", "answer"]
    assert lines(found)[-1]["answer"] == client().post("/chat", json=body).json()
    assert asked == [[("a", "b")]] * 2


def test_a_slow_step_is_not_silent(client, monkeypatch):
    monkeypatch.setattr(chat, "ALIVE", 0.05)

    def ask(*_, **__):
        threading.Event().wait(0.3)
        return Answer("r", "p", "m", "it", text="ok")
    monkeypatch.setattr(routes, "ask", ask)
    events = [line["event"] for line in lines(
        client().post("/chat", json={"question": "q"}, headers=LINES))]
    assert set(events[:-1]) == {"alive"} and events[-1] == "answer"


@pytest.mark.parametrize(("problem", "code"), [
    (ProviderError("slow", "at http://llm.internal"), "model_slow"),
    (DatabaseError("hunter2"), "database"), (RuntimeError("hunter2"), "failed")])
def test_an_error_after_the_first_line_is_the_last_one(client, monkeypatch, caplog, problem, code):
    def ask(*_, progress, **__):
        progress({"event": "thinking"})
        raise problem
    monkeypatch.setattr(routes, "ask", ask)
    found = client().post("/chat", json={"question": "q"}, headers=LINES)
    assert found.status_code == 200
    first, last = lines(found)
    assert first == {"event": "thinking"} and last["event"] == "error"
    assert last["error"] == {"code": code, "message": LANGUAGES["it"].texts[f"error.{code}"],
                             "request_id": found.headers["x-request-id"]}
    assert last["error"]["request_id"] in caplog.text


def test_an_error_before_the_first_line_has_its_status(folder, client):
    (folder.root / "llm.yaml").unlink()
    folder.set("schedules.yaml", "briefing", "provider", DELETE)
    error(client().post("/chat", json={"question": "q"}, headers=LINES), 404, "no_model")


@pytest.mark.parametrize("accept", ["application/x-ndjson", "application/json"])
def test_whoever_hangs_up_stops_the_question(folder, client, monkeypatch, accept):
    """Over a real connection, since a test client never hangs up."""
    folder.set("llm.yaml", "limits", {"max_concurrent_chats": 1})
    working, stopped = threading.Event(), threading.Event()

    def ask(question, *, progress, **_):
        if question == "next":
            return Answer("r", "p", "m", "it", text="ok")
        try:
            for _ in range(400):
                progress({"event": "thinking"})
                working.set()
                threading.Event().wait(0.02)
        except Cancelled:
            # The step at work ends, and only then is there a place for somebody else.
            assert app.post("/chat", json={"question": "next"}).status_code == 429
            stopped.set()
            raise
        raise AssertionError("it went on")
    monkeypatch.setattr(routes, "ask", ask)
    app = client()
    server = uvicorn.Server(uvicorn.Config(app.app, port=0, log_level="error", lifespan="off"))
    runner = threading.Thread(target=server.run, daemon=True)
    runner.start()
    while not server.started:
        threading.Event().wait(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    body = b'{"question": "q"}'
    with socket.create_connection(("127.0.0.1", port)) as line:
        line.sendall(f"POST /chat HTTP/1.1\r\nhost: x\r\nx-api-key: {KEY}\r\naccept: {accept}\r\n"
                     f"content-type: application/json\r\ncontent-length: {len(body)}\r\n\r\n"
                     .encode() + body)
        assert working.wait(5)
        assert not stopped.is_set()
    assert stopped.wait(5)
    until = time.monotonic() + 5
    while app.post("/chat", json={"question": "next"}).status_code == 429:
        assert time.monotonic() < until
    server.should_exit = True
    runner.join(5)


def test_without_a_model(folder, client):
    (folder.root / "llm.yaml").unlink()
    folder.set("schedules.yaml", "briefing", "provider", DELETE)
    assert folder.errors() == []
    assert client().get("/info").json()["assistant"] is False
    error(client().post("/chat", json={"question": "q"}), 404, "no_model")
    assert client().get("/desk").json()["sections"]
    assert client().get("/desk").json()["assistant"] is False


# -- the command --------------------------------------------------------------


@pytest.fixture
def serve(folder, monkeypatch, capsys):
    started = []
    monkeypatch.setattr(api, "serve", lambda *args: started.append(args))
    for name in ("DATABASE_URL", "API_KEYS", "LLM_KEY", *NOWHERE):
        monkeypatch.delenv(name, raising=False)

    def serve(code=0, **env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        assert main(["serve", "--dir", str(folder.root)]) == code
        assert len(started) == (code == 0)
        out, err = capsys.readouterr()
        assert "hunter2" not in out + err and KEY not in out + err
        return out, err
    serve.started = started
    return serve


def test_serve_shows_the_ids_and_holds_no_password_it_does_not_need(folder, serve):
    folder.set("roles.yaml", "api_keys", {ID: ["management"], "0" * 12: ["finance"]})
    out, err = serve(API_KEYS=KEY, STAGING_WRITER_PASSWORD="hunter2",
                     CORE_WRITER_PASSWORD="hunter2", **NOWHERE)
    assert out == f"key {ID}: management\n"
    assert f"roles.yaml: api_keys.{'0' * 12}: no key" in err
    assert "llm.yaml: providers.local.api_key: the environment variable LLM_KEY" in err
    assert "ERP_URL" not in err
    [(_, host, port)] = serve.started
    assert (host, port) == ("127.0.0.1", 8080)


def test_serve_refuses_to_start(folder, serve):
    assert "API_KEYS is not set" in serve(1, **NOWHERE)[1]
    assert "fewer than 32" in serve(1, API_KEYS="hunter2")[1]
    assert "TOOL_READER_PASSWORD should be set" in serve(
        1, API_KEYS=KEY, TOOL_READER_PASSWORD="")[1]
    folder.set("company.yaml", "curency", "EUR")
    assert 'did you mean "currency"?' in serve(1)[1]


@pytest.mark.parametrize("env", [
    {**NOWHERE, "CORE_WRITER_PASSWORD": "w"},
    {"DATABASE_URL": "postgresql://me:hunter2@db/books", "CORE_WRITER_PASSWORD": "w",
     "TOOL_READER_PASSWORD": "t"},
    {"TOOL_READER_PASSWORD": "t"},
])
def test_a_database_for_some_roles_only(env):
    db = database(env, only=api.ROLES)
    assert "password" not in db.params and "user" not in db.params
    assert set(db.passwords) <= set(api.ROLES)
    with pytest.raises(DatabaseError, match="not connect as the owner"):
        db.connect()
    with pytest.raises(DatabaseError, match="CORE_WRITER_PASSWORD"):
        db.connect("core_writer")
