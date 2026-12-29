"""A question from the command line to the audit, with the real tools and a scripted model."""

import dataclasses
import json
import re
from decimal import Decimal

import pytest
from conftest import EXAMPLE, asker, ids, sql
from psycopg.conninfo import make_conninfo

from mela_company_desk import cli
from mela_company_desk.agent import figures
from mela_company_desk.config import inspect
from mela_company_desk.i18n import money
from mela_company_desk.providers.base import ToolCall, Turn


class Model:
    name, model = "scripted", "m"

    def __init__(self, turns):
        self.turns, self.tools, self.got = list(turns), None, []

    def start(self, system, question, tools, previous=()):
        self.system, self.tools = system, [tool.name for tool in tools]
        return self

    def step(self):
        turn = self.turns.pop(0)
        return turn(self.got) if callable(turn) else turn

    def results(self, results):
        self.got += [json.loads(r.content) for r in results]

    def say(self, text):
        pass


def use(tool, **arguments):
    return Turn("", (ToolCall("a", tool, json.dumps(arguments)),), "calls", 10, 2)


@pytest.fixture
def run(monkeypatch, capsys):
    def run(db, *turns, args=(), code=0, question="How much did we spend with the supplier?"):
        run.model = Model(turns)
        monkeypatch.setenv("DATABASE_URL", make_conninfo(**db.params))
        monkeypatch.setattr(cli, "provider", lambda *_: run.model)
        assert cli.main(["ask", question, "--dir", str(EXAMPLE), *args]) == code
        return capsys.readouterr()
    return run


def spent(got):
    [total] = got[-1]["totals"]
    return Turn(f"We spent {money(Decimal(total['net']), 'en')} EUR net with them.")


def test_from_the_question_to_the_record(demo, run):
    acciai = ids(demo)["V001"]
    out = run(demo, use("supplier_spend", company_id=acciai, months_back=3), spent).out
    assert re.match(r"We spent [\d,]+\.\d\d EUR net with them\.\n\nFrom: supplier_spend "
                    r"\(\d{4}-\d\d-\d\d – \d{4}-\d\d-\d\d\)\n.*: 1\n$", out)
    question = sql(demo, "SELECT request_id, caller, provider, model, steps, stop, checked, "
                         "flagged FROM audit.questions ORDER BY id DESC LIMIT 1")[0]
    assert question[1:] == ("cli", "scripted", "m", 2, "answered", 1, 0)
    assert sql(demo, "SELECT tool_name, provider FROM audit.tool_calls WHERE request_id = %s",
               question[0]) == [("search_documents", "scripted"), ("supplier_spend", "scripted")]


def test_a_flagged_answer_says_so(demo, run):
    wrong = Turn("Abbiamo speso 12.345,67 EUR con il fornitore.")
    out = run(demo, use("top_suppliers", months_back=3), wrong, wrong,
              question="Quanto abbiamo speso con il fornitore?").out
    assert "Da: top_suppliers" in out
    assert "NON trovate nei dati, da verificare: 12.345,67" in out


def test_everything_as_json(demo, run):
    found = json.loads(run(demo, use("list_companies", kind="supplier"),
                           Turn("There are 12 suppliers in the list."), args=["--json"]).out)
    assert found["calls"][0]["result"]["total"] == 12 and found["check"]["figures"] == []


def test_a_role_only_gets_its_tools(demo, run, monkeypatch):
    config = inspect(EXAMPLE, offline=True)[0]
    roles = config.roles.model_copy(update={"tools": {**config.roles.tools, "guest": []}})
    monkeypatch.setattr(cli, "inspect", lambda *_, **__: (
        dataclasses.replace(config, roles=roles), []))
    refused = Turn("That is not available to you, and the figures are not here.")
    run(demo, use("top_suppliers", months_back=3), refused, args=["--as", "staff"])
    assert run.model.tools == ["find_company", "list_companies", "latest_invoices",
                               "search_documents", "get_document", "list_documents"]
    assert "error" in run.model.got[0] and "spend_by_month" not in run.model.system
    assert "may not use any tool" in run(demo, args=["--as", "guest"], code=1).err
    assert run.model.tools is None


def test_no_record_no_answer(own, run):
    with own.connect() as conn:
        conn.execute("DROP TABLE audit.questions")
    out = run(own, use("list_companies"), Turn("There are 21 companies in the list."), code=1)
    assert out.out == "" and "withheld" in out.err


# -- the check, on what the tools really return -------------------------------


def written(value, language, unit="EUR"):
    """Every amount and share of a result, as an answer in this language would write it."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in ("vat_id", "company", "number", "match", "purchase_order"):
                yield from written(item, language, "%" if "pct" in key else "EUR")
    elif isinstance(value, list):
        for item in value:
            yield from written(item, language, unit)
    elif isinstance(value, str) and re.fullmatch(r"-?\d+\.\d\d", value):
        yield money(abs(Decimal(value)), language), unit


@pytest.mark.parametrize("language", ["en", "it"])
@pytest.mark.parametrize(("tool", "arguments"), [
    ("supplier_spend", {"months_back": 6}), ("top_suppliers", {"months_back": 12}),
    ("customer_revenue", {"months_back": 6}), ("top_customers", {"months_back": 12}),
    ("spend_trend", {}), ("latest_invoices", {}), ("overdue_receivables", {}),
    ("spend_by_month", {}),
])
def test_every_amount_passes_and_none_with_a_digit_changed(demo, config, today, tool, arguments,
                                                           language):
    company = {"supplier_spend": "V001", "latest_invoices": "V001", "customer_revenue": "C002"}
    if tool in company:
        arguments = {**arguments, "company_id": ids(demo)[company[tool]]}
    result = asker(demo, config)(tool, **arguments)
    data = figures.known([json.dumps(result)], "", today)
    amounts = sorted(set(written(result, language)))
    assert amounts
    assert figures.check("; ".join(map(" ".join, amounts)), data).unknown == ()
    for amount, unit in amounts:
        # The last digit: 1.00 more or less can be another amount of the same result.
        changed = amount[:-1] + str((int(amount[-1]) + 1) % 10)
        if not {(changed, "EUR"), (changed, "%")} & set(amounts):
            [found] = figures.check(f"{changed} {unit}", data).figures
            assert found.startswith(changed)
