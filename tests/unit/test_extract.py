"""The text of every kind of file, and the passages made of it. No file is in the repository: each
is made here."""

import io
import struct
import time
import zipfile
from datetime import UTC, datetime

import pytest

from mela_company_desk.demo.documents import _docx, _pdf, _pptx, _scan, _xlsx
from mela_company_desk.documents import extract as module
from mela_company_desk.documents.extract import Block, NotRead, extract
from mela_company_desk.documents.passages import passages
from mela_company_desk.documents.worker import Worker


def text(data, name):
    return "\n".join(block.text for block in extract(data, name).blocks)


def compound(entries):
    """An Outlook message as [MS-CFB] has it, with nothing but what is needed. A path with a "/" is
    in a storage. Every stream is padded, so that there is no second table for the small ones."""
    storages = sorted({path.split("/")[0] for path in entries if "/" in path})
    names = [*storages, *entries]
    fat, body = [], b""

    def put(data):
        nonlocal body
        start, count = len(fat), -(-len(data) // 512)
        fat.extend([*range(start + 1, start + count), 0xFFFFFFFE])
        body += data.ljust(count * 512, b"\0")
        return start

    places = {path: put(data.ljust(4096, b"\0")) for path, data in entries.items()}
    top = [n for n in names if "/" not in n]
    rows = [("Root Entry", 5, 0xFFFFFFFF, names.index(top[0]) + 1, 0xFFFFFFFE, 0)]
    for name in names:
        parent, _, own = name.rpartition("/")
        siblings = [n for n in names if n.rpartition("/")[0] == parent]
        after = siblings[siblings.index(name) + 1:]
        inside = [n for n in names if n.startswith(f"{name}/")]
        rows.append((own, 1 if name in storages else 2,
                     names.index(after[0]) + 1 if after else 0xFFFFFFFF,
                     names.index(inside[0]) + 1 if inside else 0xFFFFFFFF,
                     places.get(name, 0), max(4096, len(entries.get(name, b"")))
                     if name in entries else 0))
    directory = b"".join(
        own.encode("utf-16-le").ljust(64, b"\0")
        + struct.pack("<HBBIII", 2 * len(own) + 2, kind, 1, 0xFFFFFFFF, right, child)
        + bytes(36) + struct.pack("<IQ", start, size)
        for own, kind, right, child, start, size in rows)
    first = put(directory.ljust(-(-len(directory) // 512) * 512, b"\0"))
    table = len(fat)
    fat.append(0xFFFFFFFD)
    assert len(fat) <= 128
    head = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16)
            + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(6)
            + struct.pack("<IIIIIIIII", 0, 1, first, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0)
            + struct.pack("<I", table) + b"\xff" * 432)
    return head + body + struct.pack(f"<{len(fat)}I", *fat).ljust(512, b"\xff")


def outlook():
    def words(value):
        return value.encode("utf-16-le")

    sent = int((datetime(2026, 3, 2, 8, 30, tzinfo=UTC) - datetime(1601, 1, 1, tzinfo=UTC)
                ).total_seconds()) * 10_000_000
    return compound({
        "__substg1.0_0037001F": words("Offer for steel"),
        "__substg1.0_0C1A001F": words("Demo person 1"),
        "__substg1.0_0E04001F": words("Purchasing"),
        "__substg1.0_1000001F": words("The price is 640 euro per tonne."),
        "__properties_version1.0": bytes(32) + struct.pack("<IIQ", 0x00390040, 6, sent),
        "__attach_version1.0_#00000000/__substg1.0_3707001F": words("prices.pdf")})


MAIL = b"""From: Demo person 1 <one@test.example>
Subject: =?utf-8?q?Consegna_di_marted=C3=AC?=
Content-Type: multipart/mixed; boundary=x

--x
Content-Type: text/html; charset=utf-8

<head><style>p { color: red }</style></head><body><p>We deliver on <b>Tuesday</b>.</p></body>
--x
Content-Type: application/pdf
Content-Disposition: attachment; filename="note.pdf"

--x--
"""

PARTS = [("Payment", "Within 60 days (net). 100% by transfer."), (None, "Più tardi, no.")]


@pytest.mark.parametrize(("name", "data", "wanted"), [
    ("a.txt", "Perché no".encode("cp1252"), ["Perché no"]),
    ("a.txt", "Perché no".encode("utf-16"), ["Perché no"]),
    ("a.csv", b"Item;Price\nBolt;2,50\n", ["Item: Bolt; Price: 2,50"]),
    ("a.html", b"<title>T</title><p>One<script>no()</script><p>Two", ["One", "Two"]),
    ("a.eml", MAIL, ["Consegna di martedì", "We deliver on Tuesday", "Attachments: note.pdf"]),
    ("a.msg", outlook(), ["Subject: Offer for steel", "From: Demo person 1", "To: Purchasing",
                          "Date: 2026-03-02 08:30 UTC", "640 euro", "Attachments: prices.pdf"]),
    ("a.docx", _docx("Terms", PARTS), ["Terms", "Payment", "Within 60 days", "Più tardi"]),
    ("a.pdf", _pdf("Terms", PARTS), ["Payment", "Within 60 days (net). 100%", "Più tardi"]),
    ("a.xlsx", _xlsx("S", [("Prices of 2026",), ("Item", "Price"), ("Bolt", 2.5)]),
     ["Prices of 2026", "Item: Bolt; Price: 2.5"]),
    ("a.pptx", _pptx([("Plant", "24 machines")]), ["Plant", "24 machines"]),
])
def test_the_text_of(name, data, wanted):
    found = text(data, name)
    for words in wanted:
        assert words in found
    assert "no()" not in found and "color" not in found


def test_blocks_know_their_page_and_heading():
    [first, second] = extract(_pptx([("One", ""), ("Two", "")]), "a.pptx").blocks
    assert (first.page, first.heading, second.page) == (1, "One", 2)
    found = extract(b"# Rules\n\nAll of them.\n\n## Pets\n\nNo pets.", "a.md")
    assert found.title == "Rules"
    assert [b.heading for b in found.blocks] == ["Rules", "Rules", "Pets", "Pets"]


def test_a_table_in_word_keeps_its_headings():
    import docx

    document = docx.Document()
    table = document.add_table(2, 2)
    for cell, value in zip([c for row in table.rows for c in row.cells],
                           ["Work", "Price", "Milling", "78"], strict=True):
        cell.text = value
    out = io.BytesIO()
    document.save(out)
    assert text(out.getvalue(), "a.docx") == "Work: Milling; Price: 78"


def test_only_headers_and_footers_are_left_out():
    rows = [(f"Part {n}", " ".join(f"bolt{i:03} {n}{i:03},50 EUR" for i in range(100)))
            for n in range(4)]
    found = extract(_pdf("The footer", rows), "a.pdf")
    read = "\n".join(block.text for block in found.blocks)
    assert found.pages >= 3 and "footer" not in read
    # Rows that differ in their figures only are what somebody looks for.
    words = " ".join(read.split())
    assert all(figure in words for _, row in rows for figure in row.split())


def locked():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(PdfReader(io.BytesIO(_pdf("x", PARTS))))
    writer.encrypt("secret", algorithm="AES-256")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def bomb():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
        made.writestr("word/document.xml", bytes(3 * 1024**2))
    return out.getvalue()


@pytest.mark.parametrize(("name", "data", "code"), [
    ("a.txt", b" \n\n", "no_text"),
    ("a.dwg", b"AC1032", "name_only"),
    ("a.pdf", locked(), "protected"),
    ("a.docx", outlook(), "protected"),  # Office keeps a file with a password like this
    ("a.docx", b"junk", "damaged"),
    ("a.pdf.p7m", b"junk", "damaged"),
    ("a.docx", bomb(), "too_large"),
    ("a.pdf", _scan(["Some words"]), "needs_ocr"),
    ("a.png", b"", "needs_ocr"),
    ("a.doc", b"", "needs_converter"),
])
def test_what_cannot_be_read_says_why(name, data, code, monkeypatch):
    monkeypatch.setattr(module, "_MAX_UNPACKED", 2 * 1024**2)
    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    with pytest.raises(NotRead) as e:
        extract(data, name)
    assert e.value.code == code


def test_a_very_long_file_is_cut_and_says_so(monkeypatch):
    monkeypatch.setattr(module, "_MAX_TEXT", 100)
    found = extract(b"\n\n".join([b"word " * 10] * 5), "a.txt")
    assert found.problem == "cut" and len(found.blocks) == 2


@pytest.mark.skipif("needs_ocr" not in module.programs(), reason="only in the indexer image")
def test_a_scan_is_recognized():
    found = extract(_scan(["Canone mensile 640 euro"]), "a.pdf", ["eng", "ita"])
    assert "640 euro" in found.blocks[0].text and found.blocks[0].from_image


@pytest.mark.skipif("needs_converter" not in module.programs(), reason="only in the indexer image")
def test_an_old_format_is_converted():
    assert "Hello there" in text(rb"{\rtf1\ansi Hello there}", "a.rtf")


# -- the process that reads them ----------------------------------------------


def test_a_file_that_takes_everything_does_not_stop_the_others(tmp_path, monkeypatch):
    (tmp_path / "good.txt").write_text("Good words")
    (tmp_path / "bad.docx").write_bytes(b"junk")
    with Worker(seconds=20) as worker:
        assert worker.read(tmp_path / "good.txt").blocks == [Block("Good words")]
        first = worker._process.pid
        with pytest.raises(NotRead, match="damaged"):
            worker.read(tmp_path / "bad.docx")
        assert worker._process.pid == first  # it survived that one
        worker._seconds = 0
        with pytest.raises(NotRead, match="damaged"):
            worker.read(tmp_path / "good.txt")
        assert worker._process is None
        worker._seconds = 20
        assert worker.read(tmp_path / "good.txt").blocks


def test_the_process_gets_no_secret(tmp_path, monkeypatch):
    seen = {}
    real = module.subprocess.Popen
    monkeypatch.setenv("DOC_WRITER_PASSWORD", "hunter2")
    monkeypatch.setattr("mela_company_desk.documents.worker.subprocess.Popen",
                        lambda *a, **k: seen.update(k["env"]) or real(*a, **k))
    (tmp_path / "a.txt").write_text("x")
    with Worker() as worker:
        worker.read(tmp_path / "a.txt")
    assert "hunter2" not in seen.values() and "PATH" in seen


# -- passages -----------------------------------------------------------------


def test_a_passage_stays_on_its_page_and_under_its_heading():
    found = passages([Block("a", 1, "H"), Block("b", 1, "H"), Block("c", 2, "H"),
                      Block("d", 2, "I"), Block("e", 2, "I", True)])
    assert [(p.text, p.page, p.heading) for p in found] == [
        ("a\nb", 1, "H"), ("c", 2, "H"), ("d", 2, "I"), ("e", 2, "I")]
    assert found[-1].from_image


def test_nothing_is_lost_where_a_long_text_is_cut():
    words = [f"word{n}" for n in range(900)]
    text = " ".join(word + ("." if n % 40 == 39 else "") for n, word in enumerate(words))
    for given in (text, text.replace(".", ""), "x" * 5000):
        found = passages([Block(given)])
        assert all(0 < len(p.text) <= 1200 for p in found)
        assert "".join(p.text for p in found).replace(" ", "") == given.replace(" ", "")


def test_a_long_text_is_cut_in_little_time():
    start = time.monotonic()
    passages([Block("word " * 400_000)])
    assert time.monotonic() - start < 5
