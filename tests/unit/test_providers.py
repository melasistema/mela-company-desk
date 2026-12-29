"""Both providers, through their real SDKs, against a small server here."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from mela_company_desk import providers
from mela_company_desk.config.base import Context
from mela_company_desk.config.llm import Llm
from mela_company_desk.providers import ProviderError, openai_compat, provider
from mela_company_desk.providers.base import Exchange, ToolResult

KEY = "sk-very-secret-value"
TOOL = SimpleNamespace(name="find_company", description="Finds.", schema={"type": "object"})


class Server:
    """Answers with what is in ``replies``, one after the other, and keeps the requests."""

    def __init__(self):
        self.replies, self.requests = [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.requests.append(SimpleNamespace(
                    path=self.path, body=body, headers=dict(self.headers.items())))
                self.answer(*outer.replies.pop(0))

            def do_GET(self):
                outer.requests.append(SimpleNamespace(path=self.path))
                self.answer(*outer.replies.pop(0))

            def answer(self, status, data, delay=0):
                threading.Event().wait(delay)  # time.sleep does nothing here
                content = json.dumps(data).encode()
                try:
                    self.send_response(status)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                except OSError:  # the client has given up
                    pass

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()


@pytest.fixture
def server(monkeypatch):
    made = Server()
    monkeypatch.setattr(openai_compat.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", made.url)
    yield made
    made.http.shutdown()
    made.http.server_close()


def settings(server, env=None, **changes):
    return Llm.model_validate({"default": "local", "providers": {
        "local": {"kind": "openai_compat", "base_url": f"{server.url}/v1",
                  "api_key": "${K}", "model": "m", **changes},
        "claude": {"kind": "anthropic", "api_key": "${K}", "model": "claude-x"}}},
        context=Context(
            {"K": KEY} if env is None else env))


def local(server, **changes):
    return provider(settings(server, **changes))


def claude(server):
    return provider(settings(server), "claude")


def chat(content=None, calls=(), finish="stop", **message):
    return 200, {"id": "1", "object": "chat.completion", "created": 1, "model": "m-served",
                 "choices": [{"index": 0, "finish_reason": finish, "message": {
                     "role": "assistant", "content": content, **message,
                     **({"tool_calls": [
                         {"id": id, "type": "function",
                          "function": {"name": name, "arguments": arguments}}
                         for id, name, arguments in calls]} if calls else {})}}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}}


def message(*content, stop="end_turn", **more):
    return 200, {"id": "msg", "type": "message", "role": "assistant", "model": "claude-served",
                 "content": list(content), "stop_reason": stop, "stop_sequence": None,
                 "usage": {"input_tokens": 10, "output_tokens": 3,
                           "cache_read_input_tokens": 100}, **more}


def error(status, text):
    return status, {"error": {"message": text, "type": "invalid_request_error"},
                    "type": "error"}


# -- a server with the OpenAI API ---------------------------------------------


def test_calls_and_results(server):
    server.replies = [
        chat(None, [("a", "find_company", '{"query": "x"}'), ("b", "nope", "{broken")],
             finish="tool_calls", reasoning_content="hmm"),
        chat("Done.")]
    convo = local(server, thinking="auto").start("Rules.", "Who?", [TOOL])
    turn = convo.step()
    assert [(c.id, c.name, c.arguments) for c in turn.calls] == [
        ("a", "find_company", '{"query": "x"}'), ("b", "nope", "{broken")]
    assert (turn.stop, turn.tokens_in, turn.tokens_out, turn.model) == ("calls", 10, 3, "m-served")
    convo.results([ToolResult("a", "{}"), ToolResult("b", '{"error": "no"}', False)])
    assert convo.step().text == "Done."
    first, second = (r.body for r in server.requests)
    assert first["chat_template_kwargs"] == {"enable_thinking": False}
    assert first["tools"][0]["function"]["name"] == "find_company"
    assert [m["role"] for m in second["messages"]] == [
        "system", "user", "assistant", "tool", "tool"]
    assert second["messages"][:2] == first["messages"]
    assert "reasoning_content" not in second["messages"][2]


@pytest.mark.parametrize(("changes", "thinking", "sent"), [
    ({}, None, {}),
    ({"thinking": "off"}, None, {"chat_template_kwargs": {"enable_thinking": False}}),
    ({"thinking": "off"}, "on", {"chat_template_kwargs": {"enable_thinking": True}}),
    ({"thinking": "on", "thinking_param": "reasoning_effort"}, None,
     {"reasoning_effort": "medium"}),
    ({"thinking": "auto", "thinking_param": "reasoning_effort"}, None,
     {"reasoning_effort": "low"}),
])
def test_the_thinking_switch(server, changes, thinking, sent):
    server.replies = [chat("x")]
    provider(settings(server, **changes), thinking=thinking).start("", "q", []).step()
    body = server.requests[0].body
    assert {k: body[k] for k in ("chat_template_kwargs", "reasoning_effort") if k in body} == sent
    assert "tools" not in body


def test_what_a_server_refuses_is_left_out(server):
    server.replies = [error(400, "unknown field chat_template_kwargs"),
                      error(400, "System role not supported"), chat("x"), chat("y")]
    convo = local(server, thinking="off").start("Rules.", "Who?", [])
    assert convo.step().text == "x"
    convo.say("Again.")
    assert convo.step().text == "y"
    body = server.requests[-1].body
    assert "chat_template_kwargs" not in body
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert body["messages"][0]["content"] == "Rules.\n\nWho?"


@pytest.mark.parametrize(("content", "text"), [
    ("<think>so 1+1</think>Two.", "Two."), ("so 1+1</think>\nTwo.", "Two."),
    ("<think>never ends", ""), (None, ""), ("Two.", "Two."),
])
def test_thoughts_are_not_the_answer(server, content, text):
    server.replies = [chat(content)]
    assert local(server).start("", "q", []).step().text == text


def test_an_answer_that_is_cut(server):
    server.replies = [chat("The figure is 12", finish="length")]
    assert local(server).start("", "q", []).step().stop == "cut"


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_busy_server_is_asked_again(server, status):
    server.replies = [error(status, "busy")] * 2 + [chat("x")]
    assert local(server).start("", "q", []).step().text == "x"
    server.replies = [error(status, f"busy, {KEY}")] * 3
    with pytest.raises(ProviderError) as e:
        local(server).start("", "q", []).step()
    assert e.value.kind == "failed" and KEY not in str(e.value)


def test_a_slow_server_is_not_asked_again(server):
    server.replies = [(*chat("x"), 0.6)]
    with pytest.raises(ProviderError, match="timeout") as e:
        local(server, timeout=0.2).start("", "q", []).step()
    assert e.value.kind == "slow" and len(server.requests) == 1


@pytest.mark.parametrize("which", [local, claude])
@pytest.mark.parametrize(("status", "kind"), [
    (401, "key"), (403, "key"), (404, "model"), (400, "failed")])
def test_errors_never_hold_the_key(server, which, status, kind):
    server.replies = [error(status, f"wrong: {KEY}")]
    with pytest.raises(ProviderError) as e:
        which(server).start("", "q", []).step()
    assert e.value.kind == kind and KEY not in str(e.value)


@pytest.mark.parametrize("which", [local, claude])
def test_nobody_there(server, which, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")
    server.url = "http://127.0.0.1:9"
    with pytest.raises(ProviderError) as e:
        which(server).start("", "q", []).step()
    assert e.value.kind == "unreachable"


def test_no_choices(server):
    status, body = chat("x")
    server.replies = [(status, {**body, "choices": []})]
    with pytest.raises(ProviderError, match="no answer"):
        local(server).start("", "q", []).step()


def test_the_models_it_has(server):
    server.replies = [(200, {"object": "list", "data": [
        {"id": "m", "object": "model", "created": 1, "owned_by": "x"}]})] * 2
    assert local(server).missing() is None
    assert "(it has: m)" in local(server, model="other").missing()
    server.replies = [error(401, KEY)]
    assert "refused the key" in local(server).missing()


def test_an_unset_variable(server):
    with pytest.raises(ProviderError, match="K, which is not set") as e:
        provider(settings(server, env={}))
    assert e.value.kind == "unset"
    assert providers.provider(settings(server), model="other").model == "other"


# -- Claude -------------------------------------------------------------------

THOUGHT = {"type": "thinking", "thinking": "", "signature": "sig"}


def use(id, name="find_company"):
    return {"type": "tool_use", "id": id, "name": name, "input": {"query": "x"}}


def test_claude_calls_and_results(server):
    server.replies = [message(THOUGHT, use("a"), use("b"), stop="tool_use"),
                      message({"type": "text", "text": "Done."})]
    convo = claude(server).start("Rules.", "Who?", [TOOL])
    turn = convo.step()
    assert [(c.id, c.arguments) for c in turn.calls] == [("a", {"query": "x"}),
                                                         ("b", {"query": "x"})]
    assert (turn.tokens_in, turn.model) == (110, "claude-served")
    convo.results([ToolResult("a", "{}"), ToolResult("b", '{"error": "no"}', False)])
    assert convo.step().text == "Done."
    first, second = (r.body for r in server.requests)
    assert first["output_config"] == {"effort": "medium"} and first["fallbacks"] == "default"
    assert not {"temperature", "thinking", "tool_choice", "top_p"} & set(first)
    assert "server-side-fallback" in server.requests[0].headers["anthropic-beta"]
    # Only added to, and all results in one message.
    assert second["messages"][0] == first["messages"][0]
    assert second["messages"][1]["content"][0] == THOUGHT
    assert [(b["tool_use_id"], b["is_error"]) for b in second["messages"][2]["content"]] == [
        ("a", False), ("b", True)]
    assert {**first, "messages": 0} == {**second, "messages": 0}


@pytest.mark.parametrize(("stop", "expected"), [
    ("refusal", "refused"), ("max_tokens", "cut"), ("pause_turn", "paused"), ("end_turn", "end")])
def test_claude_stops(server, stop, expected):
    server.replies = [message({"type": "text", "text": "x"}, use("a"), stop=stop)
                      if stop != "end_turn" else message({"type": "text", "text": "x"})]
    turn = claude(server).start("", "q", []).step()
    assert (turn.stop, turn.calls) == (expected, ())


def test_claude_without_what_a_model_refuses(server):
    server.replies = [error(400, "fallbacks: not supported by this model"),
                      error(400, "This model does not support the effort parameter."),
                      message({"type": "text", "text": "x"})]
    assert claude(server).start("", "q", []).step().text == "x"
    body = server.requests[-1].body
    assert "fallbacks" not in body and "output_config" not in body


def test_claude_is_there(server):
    server.replies = [(200, {"type": "model", "id": "claude-x", "display_name": "X",
                             "created_at": "2026-01-01T00:00:00Z"}), error(404, "no such model")]
    assert claude(server).missing() is None
    assert "no model" in claude(server).missing()


def test_thinking_starts_with_passages_to_read(server):
    for passages in (False, True):
        server.replies = [chat("x")]
        convo = local(server, thinking="auto").start("", "q", [])
        convo.results([ToolResult("a", "{}", passages=passages)])
        convo.step()
        assert server.requests[-1].body["chat_template_kwargs"] == {"enable_thinking": passages}


# -- a question that follows on others -----------------------------------------


@pytest.mark.parametrize("which", [local, claude])
def test_earlier_exchanges_come_before_the_question(server, which):
    server.replies = [chat("x") if which is local else message({"type": "text", "text": "x"})]
    which(server).start("Rules.", "And hotels?", [], [Exchange("Meals?", "35 EUR.")]).step()
    messages = [m for m in server.requests[0].body["messages"] if m["role"] != "system"]
    assert messages == [
        {"role": "user", "content": "Meals?"}, {"role": "assistant", "content": "35 EUR."},
        {"role": "user", "content": "And hotels?"}]
