"""The register that people keep, the companies a text names, and the embedding server."""

import io
import json
import threading
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from openpyxl import Workbook, load_workbook

from mela_company_desk.config.company import Company
from mela_company_desk.config.knowledge import Knowledge, add_months
from mela_company_desk.config.llm import Embeddings
from mela_company_desk.documents.companies import Companies
from mela_company_desk.documents.embed import EmbedError, Refused, Server
from mela_company_desk.documents.register import Entry, Problem, Unreadable, read, start

KNOWLEDGE = Knowledge.model_validate({"folders": ["know"], "types": {
    "policy": {"title": {"en": "Policy", "it": "Regolamento"}}}})
HEAD = ["File", "Title", "Type", "Status", "Valid from", "Replaces", "Used with"]


def book(*rows):
    made = Workbook()
    for row in rows:
        made.active.append(row)
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def test_the_headings_can_be_in_any_language_and_order():
    data = book(["Note", "TIPO", "File", "Titolo", "Valido dal"],
                ["x", "regolamento", "a\\b.pdf", " Travel  rules ", datetime(2026, 3, 1)])
    [entry], problems = read(data, KNOWLEDGE, [])
    assert entry == Entry("a/b.pdf", "Travel rules", type="policy", valid_from=date(2026, 3, 1))
    assert problems == []


def test_what_is_wrong_is_said_and_the_rest_counts():
    data = book(HEAD, ["a.pdf", "A", "novel", "maybe", "soon", "b.pdf\nc.pdf", "find_company; x"],
                [None, "no file"], ["a.pdf", "again"],
                ["d.pdf", None, "Policy", "Approved", "01/03/2026"])
    [a, d], problems = read(data, KNOWLEDGE, ["find_company"])
    assert (a.draft, a.type, a.valid_from) == (True, None, None)
    assert (a.replaces, a.used_with) == (["b.pdf", "c.pdf"], ["find_company"])
    assert (d.draft, d.type, d.valid_from) == (False, "policy", date(2026, 3, 1))
    assert problems == [
        Problem("unknown_status", "a.pdf", "maybe"), Problem("unknown_type", "a.pdf", "novel"),
        Problem("not_a_date", "a.pdf", "soon"), Problem("unknown_tool", "a.pdf", "x"),
        Problem("listed_twice", "a.pdf")]


@pytest.mark.parametrize(("data", "code"), [
    (b"junk", "unreadable"), (book(["Name"], ["a.pdf"]), "no_file_column"),
    (book(), "no_file_column")])
def test_a_register_that_cannot_be_used(data, code):
    with pytest.raises(Unreadable) as e:
        read(data, KNOWLEDGE, [])
    assert e.value.problem.code == code


@pytest.mark.parametrize("language", ["en", "it"])
def test_a_first_register_is_read_back(language):
    known = Entry("a.pdf", "A", "About A", "policy", "Demo person 1", "2", True,
                  date(2026, 1, 1), date(2027, 1, 1), ["old.pdf"], ["find_company"])
    data = start(["a.pdf", "=1+1.pdf"], [known], KNOWLEDGE, language)
    entries, problems = read(data, KNOWLEDGE, ["find_company"])
    assert entries == [known, Entry("=1+1.pdf", "=1+1")] and problems == []
    sheet = load_workbook(io.BytesIO(data)).active
    assert sheet["A3"].data_type == "s"  # and no formula
    assert len(sheet.data_validations.dataValidation) == 2


def test_months():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 12, 15), 12) == date(2027, 12, 15)


# -- companies ----------------------------------------------------------------

OWN = Company.model_validate({
    "name": "Test Co S.r.l.", "country": "IT", "vat_id": "IT00000000000", "currency": "EUR",
    "timezone": "Europe/Rome", "languages": ["it"]})
ROWS = [(1, "Test Supply S.r.l.", "IT00000010000", None), (2, "Punto S.r.l.", None, None),
        (3, "Test Co S.r.l.", "IT00000000000", None), (4, "Prova GmbH", "DE000000017", None)]


@pytest.mark.parametrize(("text", "wanted"), [
    ("An offer of TEST SUPPLY for us", {1}),
    ("VAT number IT 000.000.100-00", {1}),
    ("P.IVA 00000010000", {1}),
    ("the VAT number DE000000017", {4}),
    ("Il punto è un altro", set()),
    ("Spett.le Punto S.r.l., Milano", {2}),
    ("Test Suppliers", set()),
    ("Test Co S.r.l., IT00000000000", set()),
    ("order 000000100001", set()),
])
def test_the_companies_a_text_names(text, wanted):
    assert Companies(ROWS, OWN).named_in([text]) == wanted


def test_other_companies_have_another_hash():
    assert Companies(ROWS, OWN).hash == Companies(list(ROWS), OWN).hash
    assert Companies(ROWS, OWN).hash != Companies(ROWS[:1], OWN).hash


# -- the embedding server -----------------------------------------------------


class Fake:
    def __init__(self):
        self.asked, self.status, self.dim = [], 200, 2
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                fake.asked.append(body)
                # In the wrong order, as a server may.
                data = [{"index": i, "object": "embedding", "embedding": [3.0 + i] + [4.0] * (
                    fake.dim - 1)} for i in range(len(body["input"]))][::-1]
                answer = json.dumps({"object": "list", "data": data, "model": "m"}).encode()
                self.send_response(fake.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *_):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"


@pytest.fixture
def fake():
    made = Fake()
    yield made
    made.http.shutdown()
    made.http.server_close()


def server(fake, **more):
    return Server(Embeddings.model_validate(
        {"base_url": fake.url, "model": "m", "dim": 2, "query_prefix": "q: "} | more))


def test_vectors_have_length_one_and_the_order_of_the_texts(fake):
    found = server(fake, document_prefix="d: ").documents(["a", "b"])
    assert found[0] == "[0.6,0.8]" and found[1].startswith("[0.707107,")
    server(fake).question("a")
    assert [body["input"] for body in fake.asked] == [["d: a", "d: b"], ["q: a"]]


def test_vectors_of_another_kind_have_another_label(fake):
    labels = [server(fake, **more).label for more in (
        {}, {"model": "n"}, {"dim": 3}, {"document_prefix": "d: "})]
    assert len(set(labels)) == 4
    assert server(fake, query_prefix="").label == labels[0]  # those of the documents stay


def test_what_goes_wrong_is_said_without_the_key(fake):
    for status, kind, words in ((401, EmbedError, "refused the key"),
                                (404, EmbedError, "status 404"), (400, Refused, "refused")):
        fake.status = status
        with pytest.raises(kind, match=words) as e:
            server(fake).question("a")
        assert "none" not in str(e.value)
    fake.status, fake.dim = 200, 5
    with pytest.raises(EmbedError, match="has 5 dimensions"):
        server(fake).question("a")
    with pytest.raises(EmbedError, match="cannot be reached"):
        Server(Embeddings(base_url="http://127.0.0.1:1/v1", model="m", dim=2)).question("a")
