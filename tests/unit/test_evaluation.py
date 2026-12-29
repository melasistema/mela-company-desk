import json
from pathlib import Path

import pytest

from mela_company_desk.agent.figures import Check
from mela_company_desk.agent.loop import Answer, Call
from mela_company_desk.config import inspect
from mela_company_desk.evaluation import Case, CasesError, line, mentions, read, run, save, summary
from mela_company_desk.i18n import LANGUAGES
from mela_company_desk.providers.base import Exchange, ProviderError
from mela_company_desk.tools import NAMES

ROOT = Path(__file__).parents[2]
RESULT = {"period": {"start_date": "2026-09-28"},
          "companies": [{"company": "Acciai Demo S.r.l.", "net": "1000.00"}]}
TEXT = "Our top supplier is Acciai Demo, with 1,000.00 EUR net since 2026-09-28."


def answer(text=TEXT, **more):
    return Answer("id", "p", "m", "en", text=text, calls=[
        Call("top", '{"months_back": 3}', True, 1, json.dumps(RESULT))], steps=2, **more)


def case(**needs):
    return Case.model_validate({"id": "a", "question": "q", **needs})


@pytest.mark.parametrize(("needs", "wrong"), [
    ({"tools": ["top"]}, None),
    ({"tools": ["other"]}, "other was not called"),
    ({"args": {"top": {"months_back": 3}}}, None),
    ({"args": {"top": {"months_back": 6}}}, "not called with"),
    ({"reports": [{"tool": "top", "path": p} for p in (
        "companies.0.company", "companies.0.net", "period.start_date")]}, None),
    ({"reports": [{"tool": "top", "path": "companies.1.net"}]}, "returned no companies.1.net"),
    ({"words": [["acciai", "other"]]}, None),
    ({"words": [["other", "another"]]}, "does not say other or another"),
    ({"forbid_words": ["Acciai"]}, "says Acciai"),
    ({"amounts": 1}, None),
    ({"amounts": 2}, "has 1 amounts"),
    ({"lang": "en"}, None),
    ({"lang": "it"}, "is in en, not it"),
])
def test_each_check(needs, wrong):
    found = run(case(**needs), lambda _: answer()).failed
    assert found == () if wrong is None else wrong in found[0]


def test_an_answer_that_lacks_a_value():
    found = run(case(reports=[{"tool": "top", "path": "companies.0.net"}]),
                lambda _: answer("It is Acciai."))
    assert found.failed == ("does not say companies.0.net: 1000.00",)


def test_flagged_and_unanswered_questions_fail():
    assert "flagged: 5" in run(case(), lambda _: answer(check=Check(1, ("5",)))).failed
    assert run(case(), lambda _: answer(stop="max_steps")).failed == ("no answer: max_steps",)


def test_what_a_question_follows_on():
    [one] = case(previous=[{"question": "q", "answer": "a"}]).previous
    assert one.exchange == Exchange("q", "a")


def test_a_slow_model_fails_the_case_and_an_unreachable_one_ends_the_run():
    def fail(kind):
        def ask(case):
            raise ProviderError(kind, "what happened")
        return ask
    assert run(case(), fail("slow")).failed == ("what happened",)
    with pytest.raises(ProviderError):
        run(case(), fail("unreachable"))


@pytest.mark.parametrize(("text", "value", "expected"), [
    ("1.000,00 EUR", "1000.00", True), ("about 1.23k", "1234.00", True), ("2", "2.06", False),
    ("il 28/09/2026", "2026-09-28", True), ("2026-09-27", "2026-09-28", False),
    ("ACCIAI DEMO", "Acciai Demo S.r.l.", True), ("Demo Tools", "Demo Tools Inc.", True),
])
def test_mentions(text, value, expected):
    assert mentions(text, value) == expected


def test_the_report(tmp_path):
    runs = [run(case(), lambda _: answer()), run(case(lang="it"), lambda _: answer())]
    assert line(runs[0]).startswith("pass  a") and "FAIL" in line(runs[1])
    assert "1 of 2" in summary(runs)
    saved = json.loads(save(tmp_path / "new", runs, {"model": "a/b"}).read_text())
    assert (saved["passed"], saved["of"]) == (1, 2)


def test_our_own_cases():
    cases = read(ROOT / "eval/cases.json")
    config = inspect(ROOT / "config.example", offline=True)[0]
    tools = {*NAMES, *config.tools}
    for c in cases:
        assert {*c.tools, *c.args, *(v.tool for v in c.reports)} <= tools, c.id
        assert c.lang in LANGUAGES and set(c.roles) <= config.roles.names(), c.id
    assert len(read(ROOT / "eval/cases.json", ["overdue-it"])) == 1


@pytest.mark.parametrize(("text", "only", "message"), [
    (None, None, "--cases"),
    ('{"cases": [{"id": "a", "question": "q", "tool": []}]}', None, "cases.0.tool"),
    ('{"cases": [{"id": "a", "question": "q"}, {"id": "a", "question": "r"}]}', None, "two cases"),
    ('{"cases": [{"id": "a", "question": "q"}]}', ["b"], "has no case b"),
])
def test_a_wrong_file(tmp_path, text, only, message):
    if text:
        (tmp_path / "c.json").write_text(text)
    with pytest.raises(CasesError, match=message):
        read(tmp_path / "c.json", only)
