"""The briefing: its figures, what to do, the text of a model, who may read it, and the chats."""

import json
import re
import shutil
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from importlib import import_module

import pytest
import yaml
from conftest import EXAMPLE, asker, sql
from psycopg.conninfo import make_conninfo
from test_alerts import Chat, Desk
from test_ask import Model
from test_checks import IBAN, Bills
from test_http import CLERK, client_of, error

from mela_company_desk import briefing
from mela_company_desk.briefing import summary
from mela_company_desk.cli import main
from mela_company_desk.config import inspect
from mela_company_desk.db.migrate import migrate
from mela_company_desk.db.settings import DatabaseError
from mela_company_desk.i18n import LANGUAGES, money, t
from mela_company_desk.identity.load import Loaded
from mela_company_desk.jobs import Busy
from mela_company_desk.metrics.views import definitions
from mela_company_desk.providers.base import ProviderError, Turn
from mela_company_desk.scheduler import Scheduler
from mela_company_desk.tools.registry import Caller, Registry

# The package has the function under this name.
run_module = import_module("mela_company_desk.briefing.run")
SECTIONS = ["spend", "trend", "receivables", "invoices", "companies"]
MONEY = {"roles": ["finance"], "languages": ["en"], "events": ["briefing"]}


def folder(tmp_path, **schedules):
    for file in EXAMPLE.glob("*.yaml"):
        if file.name not in ("notify.yaml", "desk.yaml", "instructions.yaml"):
            (tmp_path / file.name).write_text(file.read_text())
    shutil.copytree(EXAMPLE / "tools", tmp_path / "tools", dirs_exist_ok=True)
    (tmp_path / "identity.yaml").write_text(yaml.safe_dump({
        key: value for key, value in yaml.safe_load(
            (EXAMPLE / "identity.yaml").read_text()).items() if key != "prefer_source"}))
    (tmp_path / "schedules.yaml").write_text(json.dumps(
        {"briefing": {"when": "mon 07:00", "languages": ["en", "it"], **schedules}}))
    return tmp_path


@pytest.fixture
def desk(own, tmp_path, monkeypatch):
    """The demo company in a database that a test may change."""
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**own.params))
    return Desk(None, own, folder(tmp_path), monkeypatch)


@pytest.fixture
def empty(scratch, config, today, tmp_path, monkeypatch):
    db = scratch()
    migrate(db, views=definitions(config.metrics))
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**db.params))
    return Desk(Bills(db, config, today), db, folder(tmp_path), monkeypatch)


def write(desk, **kwargs):
    return briefing.run(desk.db, desk.config, **kwargs)


def by_name(edition):
    return {section["name"]: section for section in edition.content["sections"]}


# -- without a model ----------------------------------------------------------


def test_the_figures_are_those_of_the_database(desk):
    report = write(desk, keep=False)
    assert [e.language for e in report.editions] == ["en", "it"]
    found = by_name(report.editions[0])
    assert list(found) == SECTIONS
    ((net, suppliers),) = sql(desk.db, """
        SELECT sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END),
            count(DISTINCT company_id) FROM core.invoices
        WHERE direction = 'received' AND currency = 'EUR'
          AND invoice_date BETWEEN current_date - interval '12 months' AND current_date""")
    assert f"we spent {money(net, 'en')} EUR net with {suppliers} suppliers" in found[
        "spend"]["text"]
    ((late, long),) = sql(desk.db, """
        SELECT sum(outstanding), sum(outstanding) FILTER (WHERE days_overdue > 90)
        FROM core.v_open_invoices WHERE direction = 'issued' AND doc_type = 'invoice'
          AND days_overdue > 0 AND currency = 'EUR'""")
    assert f"owed us {money(late, 'en')} EUR past the due date" in found["receivables"]["text"]
    of_this = f"Of this, {money(long, 'en')} EUR is more" if long else "The largest: "
    assert of_this in found["receivables"]["text"]
    assert ("Of this" in found["receivables"]["text"]) == bool(long)
    # The same figures in the other language, written its way.
    assert f"abbiamo speso {money(net, 'it')} EUR netti" in by_name(
        report.editions[1])["spend"]["text"]


def test_the_figures_above_the_text(desk):
    """The same as in the text, as fields: whoever draws them works out nothing."""
    content = write(desk, keep=False).editions[0].content
    found = {one["name"]: one for one in content["figures"]}
    assert list(found) == ["spend", "trend", "receivables"]
    assert (found["spend"]["months"], found["trend"]["months"]) == (12, 3)
    for name, months in (("spend", 12), ("trend", 3)):
        net = dict(sql(desk.db, f"""
            SELECT currency, sum(CASE doc_type WHEN 'credit_note' THEN -net ELSE net END)
            FROM core.invoices WHERE direction = 'received' AND invoice_date
                BETWEEN current_date - interval '{months} months' AND current_date
            GROUP BY currency"""))
        assert {one["currency"]: Decimal(one["amount"]) for one in found[name]["totals"]} == net
        assert found[name]["totals"][0]["currency"] == "EUR"
    late = sql(desk.db, """
        SELECT currency, sum(outstanding), count(DISTINCT company_id), max(days_overdue)
        FROM core.v_open_invoices WHERE direction = 'issued' AND doc_type = 'invoice'
          AND days_overdue > 0 GROUP BY currency ORDER BY currency <> 'EUR', currency""")
    assert [(one["currency"], Decimal(one["amount"]), one["companies"], one["oldest"])
            for one in found["receivables"]["totals"]] == late


def test_its_own_text_passes_the_check_it_has_for_a_model(desk):
    config = desk.config
    from mela_company_desk.briefing import facts, template
    for language in LANGUAGES:
        sections = facts.collect(Registry(config, desk.db), Caller("test", None, language))
        drafts = {s.name: template.paragraph(s, language) for s in sections}
        text = "\n\n".join(f"**{template.title(s, language)}** {drafts[s.name]}" for s in sections)
        found = summary.check(text, sections, dict.fromkeys(drafts, ""),
                              write(desk, keep=False).as_of, language)
        assert found.problems == [] and found.count > 15


def test_what_to_do_is_ranked(desk):
    (report, _) = write(desk, keep=False).editions
    actions = report.content["actions"]
    ranks = ["critical", "high", "medium", "low"]
    order = [ranks.index(one["severity"]) for one in actions]
    assert order == sorted(order) and order[:2] == [0, 0]
    assert {one["title"].split(":")[0] for one in actions[:2]} == {
        "Possible duplicate", "Shared bank account"}
    above = next(one for one in actions if one["title"].startswith("Above the order"))
    assert above["severity"] == "high" and "185.00 too much" in above["text"]
    days = [int(re.search(r"(\d+) days? late", one["text"])[1]) for one in actions
            if one["title"].startswith("Overdue")]
    assert days and min(days) > 30
    assert all((one["severity"] == "high") == (days[i] > 90) for i, one in enumerate(
        one for one in actions if one["title"].startswith("Overdue")))


def test_nothing_is_there_to_tell(empty):
    a = empty.bills.company("Test Customer S.r.l.")
    paid = empty.bills.bill(a, 60, direction="issued")
    empty.bills.pay(paid, 100)
    (en, it) = write(empty, keep=False).editions
    found = by_name(en)
    assert "There are no supplier invoices" in found["spend"]["text"]
    assert "no customer owed us" in found["receivables"]["text"]
    assert found["invoices"]["text"] == "The checks found nothing."
    assert en.content["actions"] == [] and not en.content["more"]
    assert [one["totals"] for one in en.content["figures"]] == [[], [], []]
    assert all(section["table"] is None or section["name"] == "x" for section in found.values())
    assert "Al momento non c'è nulla" in write(empty, keep=False).text(it)


def test_a_part_that_the_company_cannot_have_is_left_out(empty):
    """No payment on record: whether something is overdue cannot be told."""
    a = empty.bills.company("Test Supply S.r.l.")
    empty.bills.bill(a, 5)
    (one, _) = write(empty, keep=False).editions
    assert list(by_name(one)) == ["spend", "trend", "invoices", "companies"]
    assert "overdue_receivables" not in one.tools
    assert [figure["name"] for figure in one.content["figures"]] == ["spend", "trend"]
    metrics = yaml.safe_load((empty.root / "metrics.yaml").read_text())
    del metrics["supplier_spend"]
    (empty.root / "metrics.yaml").write_text(yaml.safe_dump(metrics))
    for path in (empty.root / "tools").glob("*.yaml"):
        if "supplier_spend" in path.read_text():
            path.unlink()
    assert list(by_name(write(empty, keep=False).editions[0])) == ["invoices", "companies"]


def test_several_currencies_are_never_added(empty):
    a, b = empty.bills.company("Test One"), empty.bills.company("Test Two")
    empty.bills.bill(a, 5, net=100)
    empty.bills.bill(b, 5, net=9000, currency="USD")
    empty.bills.bill(b, 100, net=4500, currency="USD")
    found = by_name(write(empty, keep=False).editions[0])
    assert "100.00 EUR net with 1 supplier." in found["spend"]["text"]
    assert "13,500.00 USD net with 1 supplier." in found["spend"]["text"]
    assert "100.00% more than in the 3 months before (4,500.00 USD)" in found["trend"]["text"]
    spend, trend, *_ = write(empty, keep=False).editions[0].content["figures"]
    assert [(one["currency"], one["amount"]) for one in spend["totals"]] == [
        ("EUR", "100.00"), ("USD", "13500.00")]
    assert [one["change_pct"] for one in trend["totals"]] == [None, "100.00"]
    # Nothing before: no percentage is made up.
    assert "In the 3 months before it was 0.00 EUR." in found["trend"]["text"]


def test_a_tool_that_fails_gives_no_briefing(desk):
    with desk.db.connect() as conn:
        conn.execute("ALTER TABLE core.payments RENAME TO away")
    with pytest.raises(DatabaseError, match="invoice_checks|overdue_receivables"):
        write(desk)
    assert desk.rows("SELECT count(*) FROM reports.briefings") == [(0,)]
    ((status, why),) = desk.rows("SELECT status, error FROM audit.job_runs")
    assert status == "failed" and why


def test_more_than_fits_is_said(empty):
    for n in range(12):
        a = empty.bills.company(f"Test Supply {n}")
        empty.bills.bill(a, 9, net=100 + n), empty.bills.bill(a, 5, net=100 + n)
    (one, _) = write(empty, keep=False).editions
    assert len(one.content["actions"]) == 10 and one.content["more"]
    assert "111.00" in one.content["actions"][0]["text"]  # the largest first
    assert by_name(one)["invoices"]["notes"] == [t("en", "note.leads")]
    for n in range(12):
        a = empty.bills.company(f"Test Other {n}")
        empty.bills.bill(a, 9, net=300 + n), empty.bills.bill(a, 5, net=300 + n)
    found = by_name(write(empty, keep=False).editions[0])["invoices"]
    assert len(found["table"]["rows"]) == 20 and "to_do" not in str(found["table"]["columns"])
    assert found["notes"][0] == t("en", "note.more_rows", shown=20)


def test_old_data_is_said(desk):
    connectors = desk.root / "connectors"
    connectors.mkdir()
    (connectors / "erp.yaml").write_text(
        (EXAMPLE / "connectors/erp.yaml").read_text())
    with desk.db.connect() as conn:
        conn.execute("INSERT INTO audit.sync_runs (run_id, connector, entity, full_sync, "
                     "status, finished_at) VALUES (gen_random_uuid(), 'erp', 'companies', true, "
                     "'ok', now() - interval '20 days')")
    assert any(note.startswith("erp: a sync was missed")
               for note in write(desk, keep=False).editions[0].content["notes"])


# -- with a model -------------------------------------------------------------


@pytest.fixture
def scripted(desk, monkeypatch):
    """Runs it in English with a model that writes what `edit` makes of the right text."""
    folder(desk.root, languages=["en"], provider="local")

    def scripted(*edits, **kwargs):
        config = desk.config
        plain = run_module.run(desk.db, config, keep=False, use_model=False).editions[0]
        right = {s["name"]: s["text"] for s in plain.content["sections"]}

        def turn(edit):
            if isinstance(edit, ProviderError):
                def fail(_):
                    raise edit
                return fail
            if isinstance(edit, Turn):
                return edit
            texts = edit(dict(right))
            return Turn("Here it is:\n\n" + "\n\n".join(
                f"**{t('en', f'briefing.{name}')}:** {text}" for name, text in texts.items()),
                (), "end", 100, 20, "m-1")
        scripted.model = Model([turn(edit) for edit in edits])
        scripted.said = []
        scripted.model.say = scripted.said.append
        monkeypatch.setattr(run_module, "provider", lambda *_: scripted.model)
        report = run_module.run(desk.db, config, **kwargs)
        return report, report.editions[0], right
    return scripted


def same(texts):
    return texts


def better(texts):
    return {**texts, "invoices": "Two **bills** need a look. " + texts["invoices"]}


def last_question(desk):
    return desk.rows("SELECT caller, stop, steps, flagged, corrected FROM audit.questions "
                     "ORDER BY id DESC LIMIT 1")[0]


def test_a_model_may_write_it(desk, scripted):
    report, one, right = scripted(better)
    assert one.model == "m-1" and one.why == "" and report.counts["at_once"] == 1
    found = by_name(one)
    assert found["invoices"]["text"] == "Two bills need a look. " + right["invoices"]
    assert one.content["notes"] == [] and scripted.model.tools == []
    assert last_question(desk) == ("briefing", "answered", 1, 0, 0)
    assert desk.rows("SELECT model FROM reports.briefings") == [("m-1",)]


def wrong_sum(texts):
    return {**texts, "spend": texts["spend"] + " Together that is 20,495.54 EUR."}


def wrong_place(texts):
    amount = re.search(r"we spent ([\d,.]+) EUR", texts["spend"])[1]
    return {**texts, "receivables": f"Customers owe us {amount} EUR."}


def wrong_language(texts):
    return dict.fromkeys(texts, "Questa settimana non ci sono fatture da pagare per la nostra "
                                "azienda, e i fornitori sono gli stessi.")


def wrong_script(texts):
    return {**texts, "trend": texts["trend"] + " It is 稳定."}


def one_missing(texts):
    return {name: text for name, text in texts.items() if name != "companies"}


@pytest.mark.parametrize(("edit", "said"), [
    (wrong_sum, "20,495.54"), (wrong_place, "**Receivables**"), (wrong_language, "English"),
    (wrong_script, "cjk"), (one_missing, "**Companies to check** is missing"),
])
def test_what_does_not_match_is_never_shown(desk, scripted, edit, said):
    report, one, right = scripted(edit, edit)
    assert one.model is None and said in one.why and said in scripted.said[0]
    assert {name: s["text"] for name, s in by_name(one).items()} == right
    assert one.content["notes"] == [t("en", "briefing.rejected")]
    assert last_question(desk)[1:3] == ("rejected", 2)
    # It is a briefing like any other, and no failed job.
    assert desk.rows("SELECT status FROM audit.job_runs") == [("ok",)]
    assert report.counts["fixed_text"] == 1


def test_it_may_correct_itself_once(desk, scripted):
    report, one, _ = scripted(wrong_sum, same)
    assert one.model == "m-1" and one.corrected and report.counts["corrected"] == 1
    assert last_question(desk) == ("briefing", "answered", 2, 0, 1)


@pytest.mark.parametrize("edits", [
    (ProviderError("unreachable", "local cannot be reached"),),
    (wrong_sum, ProviderError("slow", "local did not answer in time")),
    (Turn("**Suppliers** We", (), "cut"),), (Turn("", ()), Turn("", ())),
])
def test_a_model_that_does_not_work_stops_nothing(desk, scripted, edits):
    _, one, right = scripted(*edits)
    assert one.model is None and one.why
    assert {name: s["text"] for name, s in by_name(one).items()} == right


def test_each_step_of_a_model_is_told(scripted):
    said = []
    scripted(wrong_sum, same, keep=False, progress=said.append)
    assert [step.split(";")[0] for step in said] == [
        "en (1 of 1): m is writing it", "en (1 of 1): checking its figures",
        "en (1 of 1): m-1 is correcting it", "en (1 of 1): checking its figures"]


def test_the_command_says_what_it_does_and_that_it_was_stopped(desk, scripted, capsys):
    scripted(same, keep=False)
    scripted.model = Model([])

    def stopped(*_):
        raise KeyboardInterrupt
    scripted.model.step = stopped
    capsys.readouterr()
    assert main(["briefing", "--dir", str(desk.root)]) == 130
    found = capsys.readouterr()
    assert "briefing: en (1 of 1): " in found.err and "stopped before it was finished" in found.err
    assert found.out == ""
    assert desk.rows("SELECT count(*) FROM reports.briefings") == [(0,)]


def test_no_provider_means_no_model(desk, monkeypatch):
    monkeypatch.setattr(run_module, "provider", lambda *_: pytest.fail("it was asked for"))
    assert write(desk, keep=False).editions[0].model is None
    folder(desk.root, provider="local")
    assert write(desk, keep=False, use_model=False).editions[0].content["notes"] == []


def test_a_name_in_another_script_is_no_mistake(empty):
    from mela_company_desk.briefing import facts, template
    a = empty.bills.company("Δοκιμή Test")
    empty.bills.bill(a, 5)
    sections = facts.collect(Registry(empty.config, empty.db), Caller("test", None, "en"))
    drafts = {s.name: template.paragraph(s, "en") for s in sections}
    text = "\n".join(f"**{template.title(s, 'en')}** {drafts[s.name]}" for s in sections)
    assert "Δοκιμή" in text
    assert summary.check(text, sections, drafts, empty.bills.today, "en").problems == []


# -- who may read it ----------------------------------------------------------


def test_the_api_gives_it_to_whoever_may_use_all_of_it(desk, config):
    client = client_of(desk.db, config)
    clerk = client_of(desk.db, config, CLERK)
    assert client.get("/desk").json()["briefing"] is False
    nothing = error(client.get("/briefing"), 404, "briefing")
    write(desk), write(desk)
    assert client.get("/desk").json()["briefing"] is True
    found = client.get("/briefing?lang=it").json()
    assert found["language"] == "it" and [s["name"] for s in found["sections"]] == SECTIONS
    assert found["sections"][0]["title"] == "Fornitori" and len(found["all"]) == 2
    top = asker(desk.db, config)("top_suppliers", months_back=12, limit=5)["companies"]
    rows = found["sections"][0]["table"]["rows"]
    assert [row["net"] for row in rows] == [row["net"] for row in top]
    earlier = client.get(f"/briefing/{found['all'][1]['id']}?lang=it").json()
    assert earlier["id"] == found["all"][1]["id"] != found["id"]
    # For anybody else there is none, whatever is asked.
    assert clerk.get("/desk").json()["briefing"] is False
    for path in ("/briefing", f"/briefing/{found['id']}", "/briefing/9999"):
        refused = error(clerk.get(path), 404, "briefing")
        assert {**refused, "request_id": ""} == {**nothing, "request_id": ""}
    ((caller, tool, ok),) = sql(desk.db, "SELECT caller, tool_name, ok FROM audit.tool_calls "
                                         "WHERE tool_name = 'briefing' ORDER BY id DESC LIMIT 1")
    assert caller.startswith("key:") and not ok


def test_one_tool_less_is_enough_to_hide_it(desk):
    write(desk)
    tools = ["top_suppliers", "spend_trend", "overdue_receivables", "invoice_checks"]
    for given, there in ((tools, False), ([*tools, "company_checks"], True)):
        roles = yaml.safe_load((EXAMPLE / "roles.yaml").read_text())
        roles["tools"]["hr"] = given
        (desk.root / "roles.yaml").write_text(yaml.safe_dump(roles))
        config = desk.config
        registry, caller = Registry(config, desk.db), Caller("key:test", frozenset({"hr"}))
        assert (briefing.latest(desk.db, registry, caller) is not None) is there
        assert briefing.read(desk.db, config, registry, caller).ok is there


def test_the_latest_that_a_caller_may_read(desk):
    """An earlier one with less in it says nothing of the newer one."""
    write(desk, languages=["en"]), write(desk, languages=["en"])
    with desk.db.connect() as conn:
        conn.execute("UPDATE reports.briefings SET tools = '{find_company}' "
                     "WHERE run_id = (SELECT min(run_id) FROM reports.briefings)")
    ((older,), (_,)) = desk.rows("SELECT id FROM reports.briefings ORDER BY id")
    config = desk.config
    registry = Registry(config, desk.db)
    found = json.loads(briefing.read(desk.db, config, registry, Caller(
        "key:test", frozenset({"staff"}))).content)
    assert found["id"] == older and [one["id"] for one in found["all"]] == [older]


def test_before_the_migration_the_buttons_still_work(desk, config):
    with desk.db.connect() as conn:
        conn.execute("DROP TABLE reports.briefings")
    client = client_of(desk.db, config)
    assert client.get("/desk").json()["briefing"] is False
    error(client.get("/briefing"), 503, "outdated")
    with pytest.raises(DatabaseError, match="db migrate"):
        write(desk)


def test_another_language_than_it_was_written_in(desk):
    folder(desk.root, languages=["en"])
    write(desk)
    config = desk.config
    found = briefing.read(desk.db, config, Registry(config, desk.db), Caller("x", None, "it"))
    assert json.loads(found.content)["language"] == "en"


# -- the chats and the schedule -----------------------------------------------


@pytest.fixture
def chat():
    found = Chat()
    yield found
    found.server.shutdown()


def test_a_chat_that_wants_it(desk, chat):
    clerks = Chat()
    desk.hooks((chat.url, {**MONEY, "languages": ["it"]}), (clerks.url, {**MONEY, "roles": [
        "staff"]}), (clerks.url, {**MONEY, "events": ["shared_iban"]}))
    report = write(desk)
    (text,) = chat.texts()
    assert text.startswith("Officina Demo S.r.l.: briefing del ") and "[Critico]" in text
    assert clerks.got == [] and "webhooks[1]: its roles may not use " in report.left_out[0]
    assert desk.rows("SELECT event, finding, what FROM audit.notices") == [
        ("briefing", desk.rows("SELECT 'briefing:' || max(run_id) FROM reports.briefings")[0][0],
         "new")]
    warnings = [str(p) for p in inspect(desk.root, offline=True)[1]]
    assert sum("briefing is never sent" in text for text in warnings) == 1
    clerks.server.shutdown()


def test_a_name_does_nothing_in_a_chat(empty, chat):
    empty.hooks((chat.url, MONEY))
    empty.bills.company("Test <!channel> @all", IBAN), empty.bills.company("Test Two", IBAN)
    write(empty)
    (text,) = chat.texts()
    assert "‹!channel›" in text and "<" not in text and "@" not in text


def test_what_could_not_be_sent_is_sent_later_and_not_written_again(desk, chat):
    other = Chat()
    desk.hooks((chat.url, MONEY), (other.url, MONEY))
    chat.status = 500
    assert write(desk, again=True).problems == ["webhooks[0]: it answered 500"]
    first = chat.texts()
    assert len(other.texts()) == 1
    assert write(desk, again=True).problems != [] and len(chat.texts()) == 1
    chat.status = 200
    assert write(desk, again=True).problems == []
    assert chat.texts() == first and other.texts() == []
    assert desk.rows("SELECT count(DISTINCT run_id) FROM reports.briefings") == [(1,)]
    # After one that went well, the next is a new one.
    write(desk, again=True)
    assert len(chat.texts()) == len(other.texts()) == 1
    other.server.shutdown()


def test_a_webhook_for_the_briefing_only_starts_no_alert(desk, chat):
    desk.hooks((chat.url, MONEY))
    schedules = json.loads((desk.root / "schedules.yaml").read_text())
    (desk.root / "schedules.yaml").write_text(json.dumps(
        {**schedules, "alert": {"when": "daily 06:30"}}))
    one = Scheduler(desk.db, desk.config, print)
    assert [job.name for job in one.jobs(datetime.now(UTC))] == ["briefing"]


def test_the_schedule(desk):
    folder(desk.root, when="daily 07:00")
    now = [datetime.now(UTC)]
    told = []
    one = Scheduler(desk.db, desk.config, told.append, clock=lambda: now[0])

    def step(**time):
        now[0] += timedelta(**time)
        one.step()
        found = [what for what in told if not isinstance(what, Loaded)]
        told.clear()
        return found
    assert step() == []  # installed today, so nothing today
    (report,) = step(days=1)
    assert isinstance(report, briefing.Report) and len(report.editions) == 2
    with desk.db.connect() as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext('mela job'), hashtext('briefing'))")
        with pytest.raises(Busy):
            write(desk)
        assert step(days=3) == ["another run of the briefing is still going"]


def test_the_command(desk, capsys):
    def command(*args, code=0):
        capsys.readouterr()
        assert main(["briefing", *args, "--dir", str(desk.root)]) == code
        return capsys.readouterr()
    out = command("--dry-run", "--lang", "it").out
    assert "briefing del " in out and "briefing of" not in out and "Cosa fare:" in out
    assert desk.rows("SELECT count(*) FROM audit.job_runs") == [(0,)]
    out = command("--no-model").out
    assert "briefing: en: the fixed text\nbriefing: it: the fixed text\n" in out
    assert desk.rows("SELECT language FROM reports.briefings ORDER BY id") == [("en",), ("it",)]
    assert "--lang should be one of" in command("--lang", "xx", code=2).err
    assert Decimal(desk.rows("SELECT counts->>'languages' FROM audit.job_runs")[0][0]) == 2
