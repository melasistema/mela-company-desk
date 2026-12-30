"""The alert, sent to a small server in the test."""

import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from psycopg.conninfo import make_conninfo
from test_checks import IBAN, Bills

from mela_company_desk import alerts
from mela_company_desk.alerts import desktop
from mela_company_desk.alerts.findings import Finding
from mela_company_desk.alerts.message import plain
from mela_company_desk.alerts.webhook import name
from mela_company_desk.cli import main
from mela_company_desk.config import inspect
from mela_company_desk.db.migrate import migrate
from mela_company_desk.identity.load import Loaded
from mela_company_desk.metrics.views import definitions
from mela_company_desk.scheduler import Scheduler
from mela_company_desk.tools import documents
from mela_company_desk.tools.registry import Caller, Registry

EXAMPLE = Path(__file__).parents[2] / "config.example"
MONEY = {"roles": ["finance"], "languages": ["en"], "events": ["duplicate_invoice", "shared_iban"]}


class Chat:
    def __init__(self):
        self.got, self.status, self.headers = [], 200, {}
        chat = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                chat.got.append((self.path, json.loads(body)["text"]))
                self.send_response(chat.status)
                for key, value in chat.headers.items():
                    self.send_header(key, value)
                self.end_headers()

            def log_message(self, *args):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def texts(self):
        found = [text for _, text in self.got]
        self.got.clear()
        return found


@pytest.fixture
def chat():
    found = Chat()
    yield found
    found.server.shutdown()


class Desk:
    """The example company, with no data but what a test puts in."""

    def __init__(self, bills, db, root, monkeypatch):
        self.bills, self.db, self.root, self.env = bills, db, root, monkeypatch
        self.now = datetime.now(UTC)

    def hooks(self, *hooks):
        for n, (url, _) in enumerate(hooks):
            self.env.setenv(f"HOOK_{n}", url)
        (self.root / "notify.yaml").write_text(json.dumps({"webhooks": [
            {"url": f"${{HOOK_{n}}}", **settings} for n, (_, settings) in enumerate(hooks)]}))

    @property
    def config(self):
        config, problems = inspect(self.root, offline=True)
        assert not [p for p in problems if p.level == "error"], problems
        return config

    def run(self, days=0, **kwargs):
        self.now += timedelta(days=days)
        return alerts.run(self.db, self.config, now=self.now, **kwargs)

    def rows(self, query):
        with self.db.connect() as conn:
            return conn.execute(query).fetchall()


@pytest.fixture
def desk(scratch, config, today, tmp_path, monkeypatch):
    db = scratch()
    migrate(db, views=definitions(config.metrics))
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**db.params))
    identity = yaml.safe_load((EXAMPLE / "identity.yaml").read_text())
    del identity["prefer_source"]
    (tmp_path / "identity.yaml").write_text(yaml.safe_dump(identity))
    for file in ("company", "metrics", "roles", "knowledge", "schedules"):
        (tmp_path / f"{file}.yaml").write_text((EXAMPLE / f"{file}.yaml").read_text())
    schedules = yaml.safe_load((EXAMPLE / "schedules.yaml").read_text())
    del schedules["briefing"]
    (tmp_path / "schedules.yaml").write_text(yaml.safe_dump(schedules))
    roles = yaml.safe_load((EXAMPLE / "roles.yaml").read_text())
    known = {"find_company", "list_companies", "latest_invoices", "search_documents",
             "get_document", "list_documents"}
    roles["tools"]["staff"] = sorted(known)
    (tmp_path / "roles.yaml").write_text(yaml.safe_dump(roles))
    return Desk(Bills(db, config, today), db, tmp_path, monkeypatch)


def twice(desk, name="Test Supply S.r.l.", net=100):
    a = desk.bills.company(name)
    return desk.bills.bill(a, 9, net=net), desk.bills.bill(a, 5, net=net)


def test_new_then_quiet_then_a_reminder_then_gone(desk, chat):
    desk.hooks((chat.url, MONEY))
    a, b = twice(desk)
    assert desk.run().counts == {"new": 1}
    (text,) = chat.texts()
    assert "Possible duplicate invoices: 1" in text and "[new] Test Supply S.r.l.: " in text
    assert "100.00 EUR gross each" in text and "before you pay" in text and "no proof" in text
    assert desk.run(days=6).counts == {} and chat.texts() == []
    # A nightly run that is a minute early is still a week later.
    desk.now -= timedelta(minutes=1)
    assert desk.run(days=1).counts == {"reminder": 1}
    assert "[still open]" in chat.texts()[0]
    assert desk.run(days=1).counts == {}
    desk.bills.says(f"invoices:{a}-{b}")
    assert desk.run(days=1).counts == {"gone": 1}
    assert "No longer found: Possible duplicate invoices (1)." in chat.texts()[0]
    assert desk.run(days=30).counts == {} and chat.texts() == []
    # It is back, and so it is new.
    desk.bills.says(f"invoices:{a}-{b}", fine=False)
    assert desk.run(days=1).counts == {"new": 1}


def test_the_audit_has_ids_and_neither_names_nor_the_address(desk, chat):
    desk.hooks((f"{chat.url}/secret-path", MONEY))
    a, b = twice(desk)
    desk.run()
    ((hook, event, finding, what),) = desk.rows(
        "SELECT webhook, event, finding, what FROM audit.notices")
    assert (event, finding, what) == ("duplicate_invoice", f"invoices:{a}-{b}", "new")
    kept = str(desk.rows("SELECT * FROM audit.notices") + desk.rows("SELECT * FROM audit.job_runs"))
    assert "secret" not in kept and "Supply" not in kept and len(hook) == 12


def test_one_that_is_down_does_not_hold_up_the_other(desk, chat):
    other = Chat()
    desk.hooks((chat.url, MONEY), (other.url, MONEY))
    twice(desk)
    chat.status = 500
    report = desk.run()
    assert report.problems == ["webhooks[0]: it answered 500"]
    assert len(other.texts()) == 1 and len(chat.texts()) == 1
    assert desk.rows("SELECT status, error FROM audit.job_runs") == [
        ("failed", "webhooks[0]: it answered 500")]
    chat.status = 200
    assert desk.run().problems == []
    assert "[new]" in chat.texts()[0] and other.texts() == []
    other.server.shutdown()


def test_the_address_is_in_no_message(desk, chat):
    elsewhere = Chat()
    chat.status, chat.headers = 307, {"Location": f"{elsewhere.url}/token"}
    unset = {**MONEY}
    desk.hooks((f"{chat.url}/T0/secret", MONEY), ("http://127.0.0.1:1/secret", unset),
               ("ftp://secret", unset), ("https://exa mple/secret", unset))
    twice(desk)
    problems = desk.run().problems
    assert len(problems) == 4 and "secret" not in str(problems) and "127" not in str(problems)
    assert elsewhere.got == []  # a redirect is not followed
    desk.env.delenv("HOOK_0")
    assert "HOOK_0 is not set" in desk.run().problems[0]
    elsewhere.server.shutdown()


def test_a_check_that_fails_settles_nothing(desk, chat):
    desk.hooks((chat.url, MONEY))
    twice(desk)
    desk.run()
    chat.texts()
    with desk.db.connect() as conn:
        conn.execute("ALTER TABLE core.payments RENAME TO away")
    report = desk.run(days=1)
    assert chat.texts() == [] and "duplicate_invoice" in report.problems[0]
    with desk.db.connect() as conn:
        conn.execute("ALTER TABLE core.away RENAME TO payments")
        # Nor does a load that failed.
        conn.execute("DELETE FROM core.invoices")
        conn.execute("INSERT INTO audit.load_runs (status, finished_at) VALUES ('failed', now())")
    assert desk.run(days=1).counts == {}
    with desk.db.connect() as conn:
        conn.execute("INSERT INTO audit.load_runs (status, finished_at) VALUES ('ok', now())")
    assert desk.run(days=1).counts == {"gone": 1}


def test_a_list_that_was_cut_settles_nothing(desk, chat):
    """The tools keep a result to a size that a model can take."""
    desk.hooks((chat.url, MONEY))
    for n in range(80):
        twice(desk, f"Test Supply {n} S.r.l.", 1000 + n)
    first = desk.run().counts["new"]
    assert 10 < first < 80
    assert "and " in chat.texts()[0]
    with desk.db.connect() as conn:
        for name_ in [r[0] for r in desk.rows("SELECT finding FROM audit.notices LIMIT 5")]:
            conn.execute("INSERT INTO reports.decisions (finding, fine) VALUES (%s, true)",
                         (name_,))
    counts = desk.run(days=1).counts
    assert "gone" not in counts and counts["new"] == 5  # those that moved up


def test_old_invoices_are_no_news(desk, chat):
    desk.hooks((chat.url, MONEY))
    a = desk.bills.company("Test Supply S.r.l.")
    desk.bills.bill(a, 128), desk.bills.bill(a, 125)
    assert desk.run().counts == {}


def test_only_what_the_roles_may_see(desk, chat):
    desk.hooks((chat.url, {**MONEY, "roles": ["staff"]}))
    twice(desk)
    (message,) = desk.run().messages
    assert chat.got == [] and message.problems == ()
    assert message.left_out[0] == "duplicate_invoice: its roles may not use invoice_checks"
    warnings = [str(p) for p in inspect(desk.root, offline=True)[1]]
    assert any("duplicate_invoice is never sent" in text for text in warnings)


def document(desk, folder, title, due, path=None):
    """``due``: in so many days."""
    with desk.db.connect() as conn:
        conn.execute("INSERT INTO docs.folders (name) VALUES (%s) ON CONFLICT DO NOTHING",
                     (folder,))
        return conn.execute(
            "INSERT INTO docs.documents (folder, path, title, own_title, extension, size_bytes, "
            "modified_at, sha256, status, reader, curated, review_by) VALUES (%s, %s, %s, %s, "
            "'txt', 1, now(), %s, 'read', '1', true, current_date + %s::int) RETURNING id",
            (folder, path or f"{title}.txt", title, title, title, due)).fetchone()[0]


def test_documents_due_for_review_by_folder(desk, chat):
    papers = {"languages": ["en"], "events": ["knowledge_overdue"]}
    hr = Chat()
    desk.hooks((chat.url, {**papers, "roles": ["finance"]}), (hr.url, {**papers, "roles": ["hr"]}))
    document(desk, "knowledge", "Travel policy", -3)
    id = document(desk, "hr", "Warning letters", 10)
    document(desk, "knowledge", "Price list", 60)
    desk.run()
    (ours,), (theirs,) = chat.texts(), hr.texts()
    assert "Travel policy" in ours and "Travel policy" in theirs
    assert "Warning letters" in theirs and "Warning" not in ours and "hr" not in ours
    assert "Price list" not in ours + theirs
    # Reviewed: the old one is gone, and there is no new one.
    with desk.db.connect() as conn:
        conn.execute("UPDATE docs.documents SET review_by = current_date + 365 WHERE id = %s",
                     (id,))
    assert desk.run(days=1).counts == {"gone": 1}
    hr.server.shutdown()


def test_a_problem_of_a_register_is_kept_without_the_name_of_the_file(desk, chat):
    desk.hooks((chat.url, {"roles": ["hr"], "events": ["knowledge_overdue"]}))
    document(desk, "hr", "Fine", 200)
    with desk.db.connect() as conn:
        conn.execute("UPDATE docs.folders SET register_problems = %s", (json.dumps(
            [{"file": "secret.docx", "code": "not_there", "detail": None, "about": None}]),))
    desk.run()
    assert "secret.docx" in chat.texts()[0]
    assert "secret" not in str(desk.rows("SELECT * FROM audit.notices"))


def test_every_language_of_the_webhook_in_one_message(desk, chat):
    desk.hooks((chat.url, {**MONEY, "languages": ["en", "it"]}))
    twice(desk, net=1234)
    assert desk.run().counts == {"new": 1}
    (text,) = chat.texts()
    assert "1,234.00 EUR gross each" in text and "1.234,00 EUR lordi ciascuna" in text
    assert "Confrontate" in text


@pytest.mark.parametrize(("given", "wanted"), [
    ("A <!channel> & B", "A ‹!channel› & B"), ("@all @here", "＠all ＠here"),
    ("[pay](http://x.test)", "[pay] (http: / /x.test)"), ("a\nb\x00\u202ec", "a bc"),
    ("Officina Demo S.r.l.", "Officina Demo S.r.l."),
])
def test_a_name_does_nothing_in_a_chat(given, wanted):
    assert plain(given) == wanted


def test_a_mention_in_the_data(desk, chat):
    desk.hooks((chat.url, MONEY))
    twice(desk, "Test <!channel> @all S.r.l.")
    desk.bills.company("[Click](https://x.test)", IBAN)
    desk.bills.company("Test Two", IBAN)
    desk.run()
    (text,) = chat.texts()
    assert "<" not in text and "@" not in text and "](" not in text and "://" not in text


# -- the command and the schedule ---------------------------------------------


def command(desk, capsys, *args, code=0):
    capsys.readouterr()
    found = main(["alert", *args, "--dir", str(desk.root)])
    out = capsys.readouterr()
    assert found == code, out
    return out


def test_the_command(desk, chat, capsys):
    desk.hooks((chat.url, MONEY))
    a, b = twice(desk)
    out = command(desk, capsys, "--dry-run").out
    assert "Test Supply" in out and chat.got == []
    assert desk.rows("SELECT count(*) FROM audit.job_runs") == [(0,)]
    out = command(desk, capsys).out
    assert out == "alert: sent: 1 new\n" and len(chat.texts()) == 1
    ref = f"invoices:{a}-{b}"
    assert f"{ref}  Possible duplicate: Test Supply S.r.l." in command(desk, capsys, "list").out
    assert "there is no invoices:1-9999" in command(
        desk, capsys, "checked", ref, "invoices:1-9999", code=1).err
    command(desk, capsys, "checked", ref, "--by", "Demo Person 1")
    assert f"{ref}  checked by Demo Person 1 on" in command(desk, capsys, "list").out
    command(desk, capsys, "reopen", ref)
    assert "Possible duplicate" in command(desk, capsys, "list").out
    assert desk.rows("SELECT finding, fine, decided_by FROM reports.decisions ORDER BY id") == [
        (ref, True, "Demo Person 1"), (ref, False, None)]
    (desk.root / "notify.yaml").unlink()
    assert "no webhook" in command(desk, capsys, code=1).err


def test_two_runs_at_once(desk, chat):
    desk.hooks((chat.url, MONEY))
    with desk.db.connect("audit_writer") as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext('mela job'), hashtext('alert'))")
        with pytest.raises(alerts.Busy):
            desk.run()


def test_the_schedule(desk, chat):
    desk.hooks((chat.url, MONEY))
    twice(desk)
    # 12:00 in Rome, today. The alert is at 06:30.
    now = [desk.now.replace(hour=11, minute=0, second=0, microsecond=0)]
    told = []
    one = Scheduler(desk.db, desk.config, told.append, clock=lambda: now[0])

    def step(**time):
        now[0] += timedelta(**time)
        one.step()
        with desk.db.connect() as conn:  # the audit has the time of the database
            conn.execute("ALTER TABLE audit.job_runs DISABLE TRIGGER USER")
            conn.execute("UPDATE audit.job_runs SET started_at = %s WHERE started_at > "
                         "clock_timestamp() - interval '20 seconds' AND counts IS NOT NULL "
                         "AND NOT counts ? 'moved'", (now[0],))
            conn.execute("UPDATE audit.job_runs SET counts = counts || '{\"moved\": 1}'")
            conn.execute("ALTER TABLE audit.job_runs ENABLE TRIGGER USER")
        found = [type(what).__name__ for what in told if not isinstance(what, Loaded)]
        told.clear()
        return found
    assert step() == []  # installed today, so nothing today
    assert step(hours=12) == []
    chat.status = 503
    assert step(hours=8) == ["Report"]
    assert step(minutes=1) == []
    chat.status = 200
    assert step(minutes=15) == ["Report"] and len(chat.texts()) == 2
    assert step(hours=1) == []
    # Three days off: once, and not three times.
    assert step(days=3) == ["Report"]
    assert step(minutes=1) == []


def test_every_check_is_a_tool(config, db):
    from mela_company_desk.config.notify import CHECKS

    names = {tool.name for tool in Registry(config, db).tools(None)}
    assert set(CHECKS.values()) <= names and documents.TOOLS
    assert len(name(type("Hook", (), {"url": type("S", (), {
        "get_secret_value": lambda self: "https://x.test"})()})())) == 12


# -- the desktop app ----------------------------------------------------------


def to_check(desk, *roles, language="en"):
    config = desk.config
    found = alerts.to_check(config, Registry(config, desk.db),
                            Caller("key:test", frozenset(roles), language))
    return {check["event"]: check for check in found["checks"]}


def test_what_the_app_is_told(desk):
    a, b = twice(desk, "Test <Supply> S.r.l.", net=1234)
    found = to_check(desk, "management", language="it")
    assert set(found) == {"duplicate_invoice", "shared_iban", "knowledge_overdue"}
    check = found["duplicate_invoice"]
    assert (check["ok"], check["complete"]) == (True, True)
    (one,) = check["findings"]
    assert one["finding"] == f"invoices:{a}-{b}" and "1.234,00 EUR" in one["text"]
    # The app shows it as text, so a name is as it is.
    assert one["text"].startswith("Test <Supply> S.r.l.: ") and one["to_do"]
    assert desk.rows(f"SELECT company_id FROM core.invoices WHERE id = {a}") == [
        (one["company_id"],)]
    assert found["shared_iban"]["findings"] == []
    assert desk.rows("SELECT DISTINCT caller FROM audit.tool_calls") == [("key:test",)]
    desk.bills.says(f"invoices:{a}-{b}")
    assert to_check(desk, "management")["duplicate_invoice"]["findings"] == []


def test_the_app_is_told_it_in_fields_too(desk):
    a, b = twice(desk)
    (one,) = to_check(desk, "management")["duplicate_invoice"]["findings"]
    bills = dict((id, (number, day.isoformat())) for id, number, day in desk.rows(
        "SELECT id, number, invoice_date FROM core.invoices"))
    facts = one["facts"]
    # The earlier one is the first.
    assert [(bill["number"], bill["date"]) for bill in facts["invoices"]] == [bills[a], bills[b]]
    ((apart, gross),) = desk.rows(f"SELECT b.invoice_date - a.invoice_date, b.gross "
                                  f"FROM core.invoices a, core.invoices b "
                                  f"WHERE a.id = {a} AND b.id = {b}")
    assert (facts["days_apart"], facts["gross"], facts["currency"], facts["same_number"]) == (
        apart, str(gross), "EUR", False)
    with desk.db.connect() as conn:
        for id, number in ((a, "FT-12/a"), (b, "FT 12 A")):
            conn.execute("UPDATE core.invoices SET number = %s WHERE id = %s", (number, id))
    (one,) = to_check(desk, "management")["duplicate_invoice"]["findings"]
    assert one["facts"]["same_number"]
    document(desk, "knowledge", "Travel policy", 3)
    (one,) = to_check(desk, "finance")["knowledge_overdue"]["findings"]
    assert one["facts"]["title"] == "Travel policy" and one["facts"]["folder"] == "knowledge"
    assert one["facts"]["what"] in one["text"]


@pytest.mark.parametrize(("ids", "others", "wanted"), [
    ("5-9", "Test B", [(9, "Test B")]), ("5-9", "Test, B & Co.", [(9, "Test, B & Co.")]),
    ("5-9-12", "Test B, Test C", [(9, "Test B"), (12, "Test C")]),
    # Where one name ends cannot be told, so neither has a link that could be the wrong one.
    ("5-9-12", "Test, B, Test C", [(None, "Test, B, Test C")]),
])
def test_who_shares_an_account(ids, others, wanted):
    row = {"iban": "IT…0008", "company": "Test, A", "other_companies": others}
    facts = desktop._facts(Finding("shared_iban", f"iban:{ids}", row))
    assert [(one["company_id"], one["company"]) for one in facts["companies"]] == [
        (5, "Test, A"), *wanted]


def test_the_app_is_told_what_the_roles_may_see(desk):
    twice(desk)
    document(desk, "hr", "Warning letters", 3)
    policy = document(desk, "knowledge", "Travel policy", 3)
    assert set(to_check(desk, "staff")) <= {"knowledge_overdue"}
    (one,) = to_check(desk, "finance")["knowledge_overdue"]["findings"]
    assert one["document_id"] == policy and "Travel policy" in one["text"]
    assert to_check(desk) == {}


def test_the_company_chooses_what_the_app_tells(desk):
    (desk.root / "notify.yaml").write_text("desktop: { events: [shared_iban] }")
    assert set(to_check(desk, "management")) == {"shared_iban"}
    (desk.root / "notify.yaml").write_text("desktop: { events: [] }")
    assert to_check(desk, "management") == {}


def test_a_check_that_fails_is_named_to_the_app(desk):
    with desk.db.connect() as conn:
        conn.execute("ALTER TABLE core.payments RENAME TO away")
    found = to_check(desk, "management")
    assert (found["duplicate_invoice"]["ok"], found["duplicate_invoice"]["complete"]) == (
        False, False)
    assert found["shared_iban"]["ok"]
