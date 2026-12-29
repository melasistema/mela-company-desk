"""The loop, with a scripted model and invented tools. The database tests use the real ones."""

import contextlib
import json
from types import SimpleNamespace

import pytest

from mela_company_desk.agent import loop
from mela_company_desk.agent.loop import MAX_CALLS, Cancelled, ask
from mela_company_desk.db.settings import DatabaseError
from mela_company_desk.providers.base import Exchange, ProviderError, ToolCall, Turn
from mela_company_desk.tools.registry import Caller, Outcome

SPEND = {"period": {"start_date": "2026-09-28", "end_date": "2026-12-28"},
         "totals": [{"currency": "EUR", "net": "1000.00"}]}
CALL = Turn("", (ToolCall("a", "spend", "{}"),), "calls", 10, 2)
GOOD = Turn("We spent 1,000.00 EUR on this supplier, net.", tokens_in=5, tokens_out=5)
WRONG = Turn("We spent 1,000.00 EUR, which is 333.33 EUR on average for the three months.")


class Model:
    name, model = "scripted", "m"

    def __init__(self, *turns):
        self.turns, self.said, self.got, self.system = list(turns), [], [], None

    def start(self, system, question, tools, previous=()):
        self.system, self.question, self.previous = system, question, list(previous)
        return self

    def step(self):
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn

    def results(self, results):
        self.got.append(results)

    def say(self, text):
        self.said.append(text)


class Tools:
    def __init__(self, names=("spend",)):
        self.names, self.callers = names, []

    def tools(self, roles):
        return [SimpleNamespace(name=n, description="", schema={}, company="company_id",
                                title=lambda language, n=n: f"{n} ({language})")
                for n in self.names]

    def call(self, caller, name, arguments):
        self.callers.append(caller)
        ok = name in self.names
        content = json.dumps(SPEND if ok else {"error": f"there is no tool {name}, not 77 EUR"})
        return Outcome(ok, content, caller.request_id, 1, None)


@pytest.fixture
def put(folder, monkeypatch):
    config = folder.check(offline=True)[0]
    rows = []
    monkeypatch.setattr(loop.audit, "record_question", lambda conn, **row: rows.append(row))
    db = SimpleNamespace(connect=lambda role: contextlib.nullcontext())

    def put(*turns, question="How much did we spend with the supplier?", tools=None, **more):
        put.model, put.tools = Model(*turns), tools or Tools()
        return ask(question, config=config, db=db, registry=put.tools, provider=put.model,
                   caller=Caller("test", language="it"), **more)
    put.rows = rows
    return put


def test_a_checked_answer(put):
    found = put(CALL, GOOD)
    assert found.ok and found.text == GOOD.text and found.check.checked == 1
    assert found.calls[0].covers == ("2026-09-28 – 2026-12-28",)
    assert put.model.said == [] and "Answer in English" in put.model.system
    [row] = put.rows
    assert row == {
        "request_id": found.request_id, "caller": "test", "provider": "scripted", "model": "m",
        "steps": 2, "stop": "answered", "tokens_in": 15, "tokens_out": 7,
        "duration_ms": row["duration_ms"], "checked": 1, "corrected": 0, "flagged": 0}
    assert put.tools.callers[0].request_id == found.request_id
    assert put.tools.callers[0].provider == "scripted"
    assert json.dumps(found.as_dict()) and found.as_dict()["calls"][0]["result"] == SPEND


def test_a_wrong_figure_is_corrected(put):
    found = put(CALL, WRONG, GOOD)
    assert (found.text, found.corrected, found.check.unknown) == (GOOD.text, ("333.33",), ())
    assert "333.33" in put.model.said[0] and put.rows[0]["corrected"] == 1


def test_a_wrong_figure_that_stays_is_flagged_and_the_text_is_not_changed(put):
    found = put(CALL, WRONG, WRONG)
    assert found.ok and found.text == WRONG.text
    assert (found.corrected, found.check.figures) == ((), ("333.33",))
    assert len(put.model.said) == 1 and put.rows[0]["flagged"] == 1


def test_it_may_call_a_tool_for_the_correction(put):
    found = put(CALL, WRONG, CALL, GOOD)
    assert found.corrected == ("333.33",) and len(found.calls) == 2


@pytest.mark.parametrize("after", [
    ProviderError("slow", "x"), Turn(""), Turn("The", stop="cut"), Turn("", stop="refused")])
def test_the_first_answer_stands_if_no_second_comes(put, after):
    found = put(CALL, WRONG, after)
    assert found.ok and found.text == WRONG.text and found.check.figures == ("333.33",)


def test_a_figure_in_an_error_vouches_for_nothing(put):
    bad = Turn("", (ToolCall("a", "nope", "{}"),), "calls")
    assert put(bad, Turn("It was 77 EUR for the year."),
               Turn("It was 77 EUR for the year.")).check.figures == ("77",)


def test_the_wrong_language_is_sent_back(put):
    found = put(CALL, GOOD, Turn("Abbiamo speso 1.000,00 EUR netti con il fornitore."),
                question="Quanto abbiamo speso con il fornitore?")
    assert "Italian" in put.model.said[0] and found.text.startswith("Abbiamo")
    assert found.language == "it"


@pytest.mark.parametrize("text", [
    "", '{"name": "spend", "arguments": {}}', '```json\n{"name": "spend"}\n```',
    "<tool_call>spend</tool_call>", '[{"name": "spend", "arguments": '])
def test_no_answer_is_sent_back_once(put, text):
    assert put(Turn(text), CALL, GOOD).ok
    found = put(Turn(text), Turn(text))
    assert (found.ok, found.stop) == (False, "no_answer") and "no usable answer" in found.text


def test_an_answer_without_a_tool_is_sent_back_once(put):
    found = put(Turn("I have to search for the supplier."), CALL, GOOD)
    assert found.text == GOOD.text and "no tool was called" in put.model.said[0]
    assert put(Turn("I cannot know the weather."), Turn("I cannot know the weather.")).ok


def test_it_stops_at_the_limit(put):
    found = put(*[CALL] * 9)
    assert (found.stop, found.steps) == ("max_steps", 8) and "8 steps" in found.text


def test_too_many_calls_in_one_step(put):
    many = Turn("", tuple(ToolCall(str(n), "spend", "{}") for n in range(MAX_CALLS + 3)), "calls")
    assert len(put(many, GOOD).calls) == MAX_CALLS
    results = put.model.got[0]
    assert len(results) == MAX_CALLS + 3 and [r.ok for r in results[-3:]] == [False] * 3


@pytest.mark.parametrize(("turn", "stop"), [
    (Turn("The fig", stop="cut"), "cut"), (Turn("", stop="refused"), "refused")])
def test_a_stopped_answer_is_not_shown(put, turn, stop):
    found = put(turn)
    assert (found.ok, found.stop) == (False, stop) and "The fig" not in found.text


def test_a_paused_answer_goes_on(put):
    assert put(CALL, Turn("", stop="paused"), GOOD).ok


def test_without_tools_no_model_is_called(put):
    found = put(tools=Tools(()), question="Che cosa abbiamo speso?")
    assert found.stop == "no_tools" and "ruolo" in found.text and put.model.system is None
    assert put.rows[0]["steps"] == 0


def test_a_failed_model_is_on_record(put):
    with pytest.raises(ProviderError):
        put(CALL, ProviderError("slow", "too slow"))
    assert (put.rows[0]["stop"], put.rows[0]["steps"]) == ("model: slow", 1)


def test_no_record_no_answer(put, monkeypatch):
    def fail(conn, **row):
        raise DatabaseError("withheld")
    monkeypatch.setattr(loop.audit, "record_question", fail)
    with pytest.raises(DatabaseError):
        put(CALL, GOOD)


# -- what somebody who waits is told -------------------------------------------


def test_the_steps_in_order_and_no_text_before_the_check(put):
    told = []
    named = Tools(("find", "spend"))
    named.call = lambda caller, name, arguments: Outcome(True, json.dumps(
        {"companies": [{"company_id": 7, "company": "Test Supply"}]} if name == "find" else SPEND),
        caller.request_id, 1)
    find = Turn("", (ToolCall("a", "find", "{}"), ToolCall("b", "made up by me", "{}")), "calls")
    spend = Turn("", (ToolCall("a", "spend", '{"company_id": 7}'),), "calls")
    put(find, spend, WRONG, GOOD, tools=named, progress=told.append)
    assert told == [
        {"event": "thinking"}, {"event": "tool", "name": "find", "title": "find (en)"},
        {"event": "thinking"},
        {"event": "tool", "name": "spend", "title": "spend (en)", "company": "Test Supply"},
        {"event": "thinking"}, {"event": "checking"}, {"event": "correcting"},
        {"event": "checking"}]


@pytest.mark.parametrize("at", range(5))
def test_nobody_waits_any_more(put, at):
    told = []

    def progress(event):
        told.append(event)
        if len(told) > at:
            raise Cancelled
    with pytest.raises(Cancelled):
        put(CALL, WRONG, GOOD, progress=progress)
    [row] = put.rows
    assert row["stop"] == "cancelled" and len(told) == at + 1
    assert row["steps"] == [0, 1, 1, 2, 2][at]


# -- a question that follows on others -----------------------------------------

BEFORE = [Exchange("Did we spend more than 5000 EUR with the supplier?",
                   "We spent 333.33 EUR with them on 2025-01-31.")]


def test_what_it_follows_on_reaches_the_model(put):
    put(CALL, GOOD, question="And 2025?", previous=BEFORE)
    assert put.model.previous == BEFORE and "follows on" in put.model.system
    assert "Answer in English" in put.model.system  # which the question alone does not show
    put(CALL, GOOD)
    assert "follows on" not in put.model.system


def test_an_earlier_answer_vouches_for_nothing(put):
    said = Turn("It was 333.33 EUR on 2025-01-31, which is not more than 5,000 EUR.")
    found = put(CALL, said, said, previous=BEFORE)
    assert (found.check.figures, found.check.dates) == (("333.33",), ("2025-01-31",))
