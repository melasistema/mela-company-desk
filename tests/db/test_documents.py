"""The documents from the folder to the answer: kept in step, and never shown to a wrong role."""

import dataclasses
import json
import os
import re
import shutil
import zlib
from datetime import timedelta

import pytest
import yaml
from conftest import EXAMPLE, ids, sql
from psycopg.conninfo import make_conninfo
from test_ask import Model, use
from test_http import CLERK, MANAGER, client_of

from mela_company_desk.agent.loop import ask
from mela_company_desk.config import inspect
from mela_company_desk.config.schedules import Schedules
from mela_company_desk.documents import scan as module
from mela_company_desk.documents.embed import EmbedError, Refused, as_vector
from mela_company_desk.documents.register import start
from mela_company_desk.documents.scan import Busy, scan
from mela_company_desk.documents.watch import Watch
from mela_company_desk.providers.base import Turn
from mela_company_desk.tools import documents as tools
from mela_company_desk.tools.desk import Desk, Order
from mela_company_desk.tools.registry import Caller, Registry

HEAD = "File;Title;Description;Type;Owner;Version;Status;Valid from;Review by;Replaces;Used with"


class Words:
    """Texts with the same words are close. As a model would, it knows two that mean the same."""

    def __init__(self, label="words"):
        self.label, self.asked, self.error = label, [], None

    def documents(self, texts):
        if self.error:
            raise self.error
        if refused := [t for t in texts if "unspeakable" in t]:
            raise Refused(refused[0])
        self.asked += texts
        return [self._vector(text) for text in texts]

    def question(self, text):
        if self.error:
            raise self.error
        return self._vector(text)

    def _vector(self, text):
        found = [0.0] * 256
        for word in re.findall(r"\w{3,}", text.lower().replace("holiday", "vacation")):
            found[zlib.crc32(word[:6].encode()) % 256] += 1
        return as_vector(found)


class Share:
    """A company with a few documents."""

    def __init__(self, db, root, embedder):
        self.db, self.root, self.embedder = db, root, embedder
        self.files = root / "data/documents"
        self.reload()

    def reload(self):
        self.config, problems = inspect(self.root, offline=True)
        assert not [p for p in problems if p.level == "error"]
        self.registry = Registry(self.config, self.db)

    def edit(self, file, change):
        path = self.root / file
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data))
        self.reload()

    def write(self, path, text):
        file = self.files / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def register(self, *rows, folder="knowledge"):
        from openpyxl import Workbook

        book = Workbook()
        for row in [HEAD, *rows]:
            book.active.append([cell or None for cell in row.split(";")])
        book.save(self.files / folder / "_register.xlsx")

    def scan(self):
        return scan(self.db, self.config, self.embedder)

    def call(self, tool, role="management", ok=True, **args):
        outcome = self.registry.call(
            Caller("test", frozenset([role]) if role else None), tool, args)
        assert outcome.ok == ok, (outcome.content, outcome.reason)
        return json.loads(outcome.content)

    def titles(self, query, role="management", **args):
        found = self.call("search_documents", role, query=query, **args)
        return list(dict.fromkeys(p["title"] for p in found["passages"]))

    def state(self):
        """The whole index, without what differs from one scan to the next."""
        documents = sql(self.db, """
            SELECT d.folder, d.path, d.title, d.own_title, d.extension, d.sha256, d.status,
                d.problem, d.curated, d.description, d.type, d.owner, d.version, d.draft,
                d.valid_from, d.review_by, d.used_with, n.folder || '/' || n.path
            FROM docs.documents d LEFT JOIN docs.documents n ON n.id = d.replaced_by
            ORDER BY 1, 2""")
        passages = sql(self.db, """
            SELECT d.folder, d.path, p.ordinal, p.page, p.heading, p.text, p.words::text,
                p.embedding::text, p.embedded_with
            FROM docs.passages p JOIN docs.documents d ON d.id = p.document_id ORDER BY 1, 2, 3""")
        companies = sql(self.db, """
            SELECT d.folder, d.path, k.company_id FROM docs.document_companies k
            JOIN docs.documents d ON d.id = k.document_id ORDER BY 1, 2, 3""")
        return documents, passages, companies, sql(
            self.db, "SELECT name, companies_hash, register_problems FROM docs.folders ORDER BY 1")


def fill(share):
    share.write("knowledge/holidays.md", "# Holidays\n\nEverybody has 26 vacation days a year.")
    share.write("knowledge/reminders.md", "# Reminders\n\nThe first reminder: after 10 days.")
    share.write("knowledge/old/reminders.md", "# Old\n\nThe first reminder: after 30 days.")
    share.write("finance/steel.txt", "Contract with Acciai Demo S.r.l.\n\nThe notice period for "
                                     "the contract is 90 days. See offer FV-65/2026.")
    share.write("finance/drawing.dwg", "x")
    share.write("hr/salaries.txt", "A shift leader earns 33400 euro.")
    share.register(
        "holidays.md;Holiday rules;Days off;policy;Demo person 1;2;;2026-01-01;;;",
        "reminders.md;Reminder procedure;;procedure;Demo person 2;3;;;2099-01-01;old/reminders.md;"
        "unpaid_customer_invoices\noverdue_receivables",
        "old/reminders.md;Old reminder procedure;;procedure;Demo person 2;2;;;;;")


@pytest.fixture
def share(own, tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**own.params))
    root = tmp_path / "config"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns("data"))
    embedder = Words()
    monkeypatch.setattr(tools, "embedder", lambda config: embedder)
    monkeypatch.setattr(module, "programs", lambda: frozenset())
    made = Share(own, root, embedder)
    fill(made)
    assert not made.scan().problems
    return made


# -- in step with the folders -------------------------------------------------


def test_a_second_scan_opens_and_embeds_nothing(share, monkeypatch):
    before = share.state()
    share.embedder.asked.clear()
    monkeypatch.setattr(module, "_hash", lambda path: pytest.fail(f"{path} was opened"))
    result = share.scan()
    assert share.state() == before and share.embedder.asked == []
    assert {n: (c.files, c.new, c.changed) for n, c in result.folders.items()} == {
        "knowledge": (3, 0, 0), "finance": (2, 0, 0), "hr": (1, 0, 0)}
    assert sql(share.db, "SELECT DISTINCT status FROM audit.scan_runs") == [("ok",)]


def test_after_any_changes_the_index_is_that_of_a_first_scan(share, scratch, monkeypatch):
    share.write("finance/new.txt", "A new offer from Energia Demo S.p.A.")
    share.write("knowledge/holidays.md", "# Holidays\n\nEverybody has 27 vacation days a year.")
    (share.files / "finance/contracts").mkdir()
    (share.files / "finance/steel.txt").rename(share.files / "finance/contracts/steel.txt")
    (share.files / "hr/salaries.txt").rename(share.files / "hr/pay.md")
    (share.files / "finance/drawing.dwg").unlink()
    share.register("holidays.md;;Days off;policy;;;draft;;;;", "gone.pdf;;;;;;;;;;",
                   "old/reminders.md;Reminders again;;procedure;;;;;;reminders.md;")
    [moved] = sql(share.db, "SELECT id FROM docs.documents WHERE path = 'steel.txt'")
    share.embedder.asked.clear()
    result = share.scan()
    finance = result.folders["finance"]
    assert (finance.new, finance.moved, finance.deleted) == (1, 1, 1)
    assert result.folders["knowledge"].changed == 1
    assert not any("notice period" in text for text in share.embedder.asked)
    assert sql(share.db, "SELECT id FROM docs.documents WHERE path = 'contracts/steel.txt'"
               ) == [moved]
    after = share.state()

    with share.db.connect() as conn:
        conn.execute("TRUNCATE docs.folders CASCADE")
    share.scan()
    assert share.state() == after


@pytest.mark.parametrize("how", ["missing", "empty"])
def test_a_folder_that_is_not_there_deletes_nothing(share, how):
    before = share.state()
    shutil.move(share.files / "finance", share.root / "elsewhere")
    if how == "empty":
        (share.files / "finance").mkdir()
    result = share.scan()
    assert share.state() == before
    [(folder, path, message)] = result.problems
    assert (folder, path) == ("finance", "") and "nothing was" in message
    assert sql(share.db, "SELECT status FROM audit.scan_runs ORDER BY id DESC LIMIT 1") == [
        ("failed",)]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open everything")
def test_what_cannot_be_opened_is_kept(share):
    share.write("finance/sub/a.txt", "Words")
    share.scan()
    (share.files / "finance/sub").chmod(0)
    try:
        assert share.scan().problems == [("finance", "sub", "cannot be opened")]
    finally:
        (share.files / "finance/sub").chmod(0o755)
    assert sql(share.db, "SELECT count(*) FROM docs.documents WHERE path = 'sub/a.txt'") == [(1,)]


def test_links_and_system_files_are_left_out(share):
    (share.files / "knowledge/link.txt").symlink_to(share.files / "hr/salaries.txt")
    for name in ("~$a.docx", ".hidden", "Thumbs.db", "@eaDir/x.txt"):
        share.write(f"knowledge/{name}", "x")
    assert share.scan().folders["knowledge"].files == 3
    assert share.titles("shift leader 33400", "staff", folder="knowledge") == [] or (
        "33400" not in json.dumps(share.call("search_documents", "staff", query="shift leader")))


def test_a_folder_that_leaves_the_config_leaves_the_index(share):
    share.edit("roles.yaml", lambda data: data["documents"]["folders"].pop("hr"))
    share.scan()
    assert sql(share.db, "SELECT DISTINCT folder FROM docs.documents ORDER BY 1") == [
        ("finance",), ("knowledge",)]


def test_one_scan_at_a_time(share):
    with share.db.connect("doc_writer") as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (module._LOCK,))
        with pytest.raises(Busy):
            share.scan()


def test_new_companies_are_looked_for_in_old_documents(share):
    [(steel,)] = sql(share.db, "SELECT id FROM docs.documents WHERE path = 'steel.txt'")
    named = "SELECT company_id FROM docs.document_companies WHERE document_id = %s"
    acciai = ids(share.db)["V001"]
    assert sql(share.db, named, steel) == [(acciai,)]
    with share.db.connect() as conn:
        conn.execute("UPDATE core.companies SET name = 'Somebody else' WHERE id = %s", (acciai,))
    share.scan()
    assert sql(share.db, named, steel) == []


# -- the register -------------------------------------------------------------


def test_a_register_that_cannot_be_read_changes_nothing(share):
    before = share.state()[0]
    (share.files / "knowledge/_register.xlsx").write_bytes(b"half written")
    assert "what it said before holds" in share.scan().problems[0][2]
    assert share.state()[0] == before
    todo = share.call("knowledge_review", "hr")["documents"]
    assert any("cannot be opened" in row["to_do"] for row in todo)


def test_a_title_from_the_register_goes_with_it(share):
    assert "Holiday rules" in share.titles("vacation")
    (share.files / "knowledge/_register.xlsx").unlink()
    share.scan()
    assert "Holidays" in share.titles("vacation")
    assert sql(share.db, "SELECT count(*) FROM docs.documents WHERE curated") == [(0,)]


def test_a_circle_of_replacements_is_refused(share):
    share.register("holidays.md;;;;;;;;;reminders.md;", "reminders.md;;;;;;;;;holidays.md;",
                   "old/reminders.md;;;;;;;;;old/reminders.md;")
    share.scan()
    [(problems,)] = sql(
        share.db, "SELECT register_problems FROM docs.folders WHERE name = 'knowledge'")
    assert [p["code"] for p in problems] == ["replaces_itself"] * 2
    assert "Reminders" not in share.titles("first reminder")  # the first row that names it counts
    assert "Holidays" in share.titles("vacation")


def test_what_is_to_do(share, today):
    share.write("knowledge/extra.txt", "Nobody listed this")
    share.register(f"holidays.md;Holiday rules;;policy;Demo person 1;2;;2026-01-01;"
                   f"{today - timedelta(days=5)};;",
                   "reminders.md;Reminders;;procedure;;3;;2026-01-01;"
                   f"{today + timedelta(days=9)};;",
                   "old/reminders.md;Old;;reference;;;;;;hr/salaries.txt;",
                   "gone.pdf;;;;;;;;;;")
    share.scan()
    found = share.call("knowledge_review")
    said = {row["title"]: row["to_do"] for row in found["documents"]}
    assert "5 days overdue" in said["Holiday rules"] and "no owner" in said["Reminders"]
    assert f"due by {today + timedelta(days=9)}" in said["Reminders"]
    assert "not there" in said["gone.pdf"] and "not in the register" in said["extra.txt"]
    assert found["in_order"] == 1


# -- who may read what --------------------------------------------------------


def test_no_tool_shows_or_hints_at_a_document_of_another_folder(share):
    """Everything that can be asked, as every role, against what the role may read."""
    share.register("holidays.md;Holiday rules;;policy;;;;;;hr/salaries.txt;",
                   "reminders.md;;;;;;;;;hr/not there.txt;")
    share.scan()
    folders = share.config.roles.documents.folders
    everything = sql(share.db, "SELECT id, folder, title FROM docs.documents")
    for role in ("staff", "finance", "hr", "management"):
        mine = {f for f, roles in folders.items() if role in roles}
        for id, folder, title in everything:
            assert bool(share.titles(title, role, include_replaced=True).count(title)) == (
                folder in mine), (role, title)
            found = share.call("get_document", role, folder in mine, document_id=id)
            if folder not in mine:
                nothing = share.call("get_document", role, False, document_id=999_999)
                assert found["error"].replace(str(id), "999999") == nothing["error"]
        listed = share.call("list_documents", role)
        assert listed["total"] == sum(folder in mine for _, folder, _ in everything)
        if "hr" not in mine:
            shown = json.dumps([listed, share.call("search_documents", role, query="salaries"),
                                share.call("search_documents", role, query="33400")])
            assert "33400" not in shown and "alaries" not in shown
            assert "hr" not in share.call("search_documents", role, False, query="xx",
                                          folder="hr")["error"].split("(")[1]
    # The register names documents of hr, there or not. Only who may read hr is told.
    for role, told in (("finance", False), ("hr", True)):
        assert ("hr/not there" in json.dumps(share.call("knowledge_review", role))) == told


def test_curated_documents_of_another_folder_are_not_hinted_at_either(share):
    """What the register of hr says is for hr: in the review, and next to the other tools."""
    share.edit("knowledge.yaml", lambda data: data["folders"].append("hr"))
    share.write("hr/loose.txt", "Nobody listed this")
    share.register("salaries.txt;Salaries;;;;;;;2020-01-01;;overdue_receivables",
                   "gone.pdf;Secret plan;;;;;;;;;", folder="hr")
    share.scan()
    desk = Desk(share.config, share.registry)
    for role, may in (("finance", False), ("management", True)):
        review = json.dumps(share.call("knowledge_review", role))
        for name in ("Salaries", "gone.pdf", "loose.txt"):
            assert (name in review) == may, (role, name)
        beside = [share.call("overdue_receivables", role)]
        beside += [json.loads(desk.run(Caller("test", frozenset([role])),
                                       "unpaid_customer_invoices").content)]
        assert ("Salaries" in json.dumps(beside)) == may
        assert "Reminder procedure" in json.dumps(beside)


def test_a_role_without_folders_has_no_document_tools(share):
    share.edit("roles.yaml", lambda data: data["tools"].update(guest="all"))
    names = {tool.name for tool in share.registry.tools(frozenset(["guest"]))}
    assert "find_company" in names and not names & {tool.name for tool in tools.TOOLS}
    unknown = share.call("no_such_tool", "guest", False)["error"]
    assert share.call("search_documents", "guest", False, query="xx")["error"] == unknown.replace(
        "no_such_tool", "search_documents")


def test_the_database_keeps_the_roles_apart(share):
    def refused(role, query):
        with share.db.connect(role) as conn, pytest.raises(Exception, match="denied|read-only"):
            conn.execute(query)

    refused("tool_reader", "SELECT 1 FROM docs.documents")
    refused("doc_reader", "DELETE FROM docs.documents")
    refused("doc_reader", "SELECT 1 FROM core.invoices")
    refused("doc_reader", "SELECT vat_id FROM core.companies")
    refused("doc_writer", "UPDATE core.companies SET name = 'x'")
    refused("doc_writer", "SELECT 1 FROM audit.questions")


# -- the search ---------------------------------------------------------------


def test_by_meaning_by_words_and_by_a_code(share):
    assert share.titles("holiday")[0] == "Holiday rules"
    assert share.titles("FV-65/2026") == ["steel"]
    [hit, *_] = share.call("search_documents", query="notice period")["passages"]
    assert (hit["title"], "90 days" in hit["text"], hit["folder"]) == ("steel", True, "finance")
    assert "reference_document" not in hit
    assert share.titles("drawing", "finance") == ["drawing"]  # by its name


def test_without_the_embedding_server_words_still_find(share):
    share.embedder.error = EmbedError("off")
    found = share.call("search_documents", query="notice periods for the contracts")
    assert found["passages"][0]["title"] == "steel" and "words only" in found["notes"][0]
    share.write("finance/later.txt", "A later agreement about gears")
    result = share.scan()
    assert (result.embedding_problem, result.waiting, result.failed) == ("off", 1, False)
    assert share.titles("gears") == ["later"]
    share.embedder.error = None
    assert share.scan().waiting == 0


def test_another_model_embeds_everything_again(share):
    before = len(share.embedder.asked)
    share.embedder.label = "other"
    found = share.call("search_documents", query="vacation")
    assert found["passages"]  # by words, since vectors of two models cannot be compared
    result = share.scan()
    assert result.embedded == before and result.waiting == 0


def test_a_text_that_the_model_refuses_does_not_stop_the_others(share):
    share.write("finance/bad.txt", "unspeakable gears")
    share.write("finance/good.txt", "ordinary gears")
    result = share.scan()
    assert (result.embedded, result.waiting, result.embedding_problem) == (1, 0, None)
    assert set(share.titles("gears")) == {"bad", "good"}


def test_a_replaced_document_is_hidden_from_those_who_may_read_the_new_one(share):
    assert "Old reminder procedure" not in share.titles("first reminder")
    assert "Old reminder procedure" in share.titles("first reminder", include_replaced=True)
    # A document of hr replaces it: somebody who may not read that one gets the old one, marked.
    share.write("hr/newest.txt", "The first reminder goes out after 5 days.")
    share.edit("knowledge.yaml", lambda data: data["folders"].append("hr"))
    share.register("newest.txt;Newest;;;;;;;;knowledge/reminders.md;", folder="hr")
    share.scan()
    assert "Reminder procedure" not in share.titles("first reminder", "hr")
    found = share.call("search_documents", "staff", query="first reminder")
    [row] = [p for p in found["passages"] if p["title"] == "Reminder procedure"]
    assert row["no_longer_current"] is True and "replaced_by" not in row
    assert "ewest" not in json.dumps(found) and "no longer current" in " ".join(found["notes"])


def test_a_new_version_counts_from_its_first_day(share, today):
    for days, shown in ((1, True), (0, False)):
        share.register(
            f"reminders.md;New;;;;;;{today + timedelta(days=days)};;old/reminders.md;",
            "old/reminders.md;Old;;;;;;;;;")
        share.scan()
        assert ("Old" in share.titles("first reminder")) == shown


def test_documents_of_a_company(share):
    acciai = ids(share.db)["V001"]
    found = share.call("list_documents", company_id=acciai)
    assert [d["title"] for d in found["documents"]] == ["steel"]
    assert share.call("list_documents", "staff", company_id=acciai)["total"] == 0
    [(steel,)] = sql(share.db, "SELECT id FROM docs.documents WHERE path = 'steel.txt'")
    about = share.call("get_document", document_id=steel)["document"]
    assert about["companies"] == [{"company_id": acciai, "company": "Acciai Demo S.r.l."}]


def test_a_long_document_comes_in_parts(share):
    lines = [f"Line {n} of a long text about gears and bolts." for n in range(3000)]
    share.write("finance/long.txt", "\n\n".join(lines))
    share.scan()
    [(id,)] = sql(share.db, "SELECT id FROM docs.documents WHERE path = 'long.txt'")
    parts = share.call("get_document", document_id=id)["parts"]
    read = "\n".join(p["text"] for part in range(1, parts + 1)
                     for p in share.call("get_document", document_id=id, part=part)["passages"])
    assert parts > 1 and read.split("\n") == lines
    assert "parts" in share.call("get_document", ok=False, document_id=id, part=parts + 1)["error"]


# -- the desk, the API and the audit ------------------------------------------


def test_a_search_is_a_button(share):
    desk = Desk(share.config, share.registry)
    caller = Caller("test", frozenset(["staff"]))
    [button] = [b for s in desk.layout(caller)["sections"] for b in s["buttons"]
                if b["name"] == "search_documents"]
    assert [(p["name"], p["required"]) for p in button["params"]] == [
        ("query", True), ("type", False), ("company_id", False)]  # one folder is no choice
    found = json.loads(desk.run(caller, "search_documents", {"query": "first reminder"}).content)
    assert found["rows"][0]["title"] == "Reminder procedure"
    assert found["columns"][0] == {"name": "document_id", "title": "Document id",
                                   "type": "document"}
    assert not desk.run(caller, "search_documents", {}).ok
    csv = desk.export(caller, "all_documents", {}, Order("title", False)).content
    assert "Document id" not in csv and "Holiday rules" in csv


def test_a_list_names_the_documents_that_belong_to_it(share):
    desk = Desk(share.config, share.registry)
    caller = Caller("test", frozenset(["management"]))
    found = json.loads(desk.run(caller, "unpaid_customer_invoices").content)
    assert [d["title"] for d in found["reference_documents"]] == ["Reminder procedure"]
    assert "reference_documents" not in json.loads(desk.run(caller, "all_customers").content)
    assert [d["title"] for d in share.call("overdue_receivables")["reference_documents"]] == [
        "Reminder procedure"]


def test_the_audit_has_which_documents_and_not_the_words(share):
    share.call("search_documents", query="vacation of a secret person")
    share.call("search_documents", ok=False, question="secret person")
    Desk(share.config, share.registry).run(
        Caller("test", None), "search_documents", {"query": "secret person"})
    rows = [row for (row,) in sql(
        share.db, "SELECT arguments FROM audit.tool_calls WHERE tool_name = 'search_documents' "
                  "ORDER BY id")]
    assert "secret" not in json.dumps(rows)
    assert rows[0]["query"] == {"characters": 27} and rows[0]["$documents"]
    assert rows[1]["question"] == {"characters": 13} and "$desk" in rows[2]


def test_a_document_over_http(share):
    [(salaries,)] = sql(share.db, "SELECT id FROM docs.documents WHERE folder = 'hr'")
    manager = client_of(share.db, share.config, MANAGER)
    found = manager.get(f"/documents/{salaries}")
    assert found.status_code == 200 and "33400" in found.json()["passages"][0]["text"]
    # The part that a page is in, and the first one if there is no such page.
    for page in (1, 999):
        assert manager.get(f"/documents/{salaries}?with_page={page}").json()["part"] == 1
    clerk = client_of(share.db, share.config, CLERK)
    refused, nothing = clerk.get(f"/documents/{salaries}"), clerk.get("/documents/999999")
    assert refused.status_code == nothing.status_code == 404
    assert refused.json()["error"]["message"] == nothing.json()["error"]["message"]


# -- the assistant ------------------------------------------------------------


def answer(share, *turns, question, role="management"):
    model = Model(turns)
    model.said = []
    model.say = model.said.append
    share.edit("knowledge.yaml", lambda data: data["in_advance"].update(min_similarity=0.2))
    found = ask(question, config=share.config, db=share.db, registry=share.registry,
                provider=model, caller=Caller("test", frozenset([role])))
    return found, model


def test_a_reference_document_comes_with_the_question(share):
    found, model = answer(
        share, Turn("Everybody has 26 days, says Holiday rules."),
        question="How many vacation days does everybody have a year?")
    assert found.ok and found.calls == [] and model.said == []
    assert [s["title"] for s in found.sources] == ["Holiday rules"]
    assert found.as_dict()["given"][0]["result"]["passages"]


def test_only_reference_documents_come_with_the_question(share):
    found, _ = answer(share, Turn("I do not know."), Turn("I do not know."),
                      question="What is the notice period of the contract with Acciai Demo?")
    assert "steel" not in json.dumps(found.as_dict()["given"])
    assert "steel" in share.titles("notice period of the contract with Acciai Demo")


def test_a_figure_from_a_document_needs_its_title(share):
    found, model = answer(
        share, use("search_documents", query="notice period contract"),
        Turn("The notice period is 90,000.00 EUR."), Turn("In steel, it is 90 days."),
        question="What is the notice period?")
    assert len(model.said) == 1  # a figure that is nowhere
    share.write("finance/gears 2026.txt", "The yearly fee for gears is 1,250.00 EUR.")
    share.scan()
    found, model = answer(
        share, use("search_documents", query="yearly fee gears"),
        Turn("The fee is 1,250.00 EUR."), Turn("The fee is 1,250.00 EUR, says Gears 2026."),
        question="What is the yearly fee for the gears?")
    assert "from a document: 1,250.00 EUR" in model.said[0].replace("1,250.00.", "1,250.00 EUR.")
    assert [s["title"] for s in found.sources] == ["gears 2026"]


def test_what_a_role_may_not_read_does_not_come_with_the_question(share):
    share.register("salaries.txt;Salaries;;;;;;;;;", folder="hr")
    share.edit("knowledge.yaml", lambda data: data["folders"].append("hr"))
    share.scan()
    for role, given in (("staff", False), ("hr", True)):
        found, _ = answer(share, Turn("I do not know."), Turn("I do not know."),
                          question="How much does a shift leader earn, 33400 euro?", role=role)
        assert ("earns" in json.dumps(found.as_dict()["given"])) == given


# -- the commands -------------------------------------------------------------


@pytest.fixture
def cli(share, monkeypatch, capsys):
    from mela_company_desk.cli import main

    monkeypatch.setattr(module, "Server", lambda settings: share.embedder)

    def cli(*args, code=0):
        capsys.readouterr()
        assert main([*args, "--dir", str(share.root)]) == code
        return capsys.readouterr()
    return cli


def test_the_commands(share, cli, tmp_path, monkeypatch):
    share.write("finance/another.txt", "More words")
    assert "finance: 3 files: 1 new, 0 changed" in cli("docs", "scan").out
    shutil.move(share.files / "hr", tmp_path / "hr")
    assert "hr: the folder cannot be read; nothing was changed" in cli("docs", "scan", code=1).err

    monkeypatch.chdir(tmp_path)
    cli("docs", "register", "knowledge")
    assert (tmp_path / "_register.xlsx").exists()
    assert "already there" in cli("docs", "register", "knowledge", code=1).err
    inside = share.files / "knowledge/x.xlsx"
    assert "only read" in cli("docs", "register", "knowledge", "--out", str(inside), code=2).err
    assert not inside.exists()
    assert "has no folder" in cli("docs", "register", "nolwedge", code=2).err


def test_a_register_made_from_the_last_one_changes_nothing(share, cli, tmp_path):
    before = share.state()
    cli("docs", "register", "knowledge", "--out", str(tmp_path / "again.xlsx"))
    shutil.copy(tmp_path / "again.xlsx", share.files / "knowledge/_register.xlsx")
    share.scan()
    assert share.state() == before


def test_it_scans_when_it_is_due(share):
    told, now = [], [sql(share.db, "SELECT now()")[0][0]]
    share.config = dataclasses.replace(
        share.config, schedules=Schedules.model_validate({"documents_scan": "every 5m"}))
    watch = Watch(share.db, share.config, told.append, lambda: now[0])
    assert 0 < watch.step() <= 30 and told == []
    now[0] += timedelta(minutes=6)
    watch.step()
    assert len(told) == 1 and not told[0].failed


def test_watching_says_what_is_new_and_waits_without_documents(share, cli, monkeypatch):
    from mela_company_desk.cli import documents

    def one_step(watch):
        watch.step()
        raise KeyboardInterrupt
    monkeypatch.setattr(documents.signal, "signal", lambda *_: None)
    monkeypatch.setattr(documents.Watch, "forever", one_step)
    share.write("hr/new.txt", "A new shift plan")
    sql(share.db, "DELETE FROM audit.scan_runs RETURNING id")  # so that one is due
    assert "hr: 2 files: 1 new" in cli("docs", "watch").out

    waited = []
    monkeypatch.setattr(documents.signal, "pause", lambda: waited.append(True))
    share.edit("roles.yaml", lambda data: data.pop("documents"))
    assert "nothing to do" in cli("docs", "watch").out and waited


def test_a_starting_register_lists_each_file(share):
    assert start(["a.pdf"], [], share.config.knowledge, "it")[:2] == b"PK"
