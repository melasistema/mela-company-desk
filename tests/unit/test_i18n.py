"""The languages: complete files, number formats, and a new one added as a single file."""

import os
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from mela_company_desk import i18n
from mela_company_desk.config import yaml_source
from mela_company_desk.tools import NAMES

FOLDER = Path(i18n.__file__).parent


def write(folder, code, **changes):
    """A language file: the English one, changed."""
    data = yaml.safe_load((FOLDER / "en.yaml").read_text(encoding="utf-8"))
    (folder / f"{code}.yaml").write_text(
        yaml.safe_dump({**data, **changes}, allow_unicode=True), encoding="utf-8")


def test_english_comes_first_and_italian_ships():
    assert list(i18n.LANGUAGES) == ["en", "it"]


@pytest.mark.parametrize("path", sorted(FOLDER.glob("*.yaml")), ids=lambda p: p.stem)
def test_no_key_is_written_twice(path):
    # YAML would keep the last one without a word.
    assert yaml_source.read(path, path.name)[1] == []


@pytest.mark.parametrize(("change", "message"), [
    ({"texts": {}}, "xx.yaml: texts: a is missing"),
    ({"nouns": {}}, "xx.yaml: nouns: invoice is missing"),
    ({"columns": {}}, "xx.yaml: columns: net is missing"),
    ({"texts": {"a": "{n} x", "b": "y"}}, "texts: b is not in en.yaml"),
    ({"texts": {"a": "{m} x"}}, "texts: a has other placeholders"),
    ({"texts": {"a": "{n x"}}, "texts: a has an unbalanced"),
    ({"texts": {"a": ""}}, "texts.a"),
    ({"numbers": {"decimal": ",", "thousands": ","}}, "marks are the same"),
    ({"nouns": {"invoice": ["x"]}}, "nouns.invoice"),
    ({"nmae": "x"}, "nmae"),
    ({"scales": {"Mille": 1000}}, "scales"),
    ({"scales": {"one": 1}}, "scales.one"),
    ({"months": ["january"]}, "months"),
    ({"common_words": ["the"]}, "common_words"),
])
def test_an_incomplete_language_is_refused(tmp_path, change, message):
    base = {"texts": {"a": "{n} rows"}, "columns": {"net": "Net"},
            "nouns": {"invoice": ["invoice", "invoices"]}}
    write(tmp_path, "en", **base)
    write(tmp_path, "xx", **base)
    assert list(i18n.load(tmp_path)) == ["en", "xx"]
    write(tmp_path, "xx", **{**base, **change})
    with pytest.raises(i18n.LanguageError) as e:
        i18n.load(tmp_path)
    assert message in str(e.value)


def test_english_is_required(tmp_path):
    write(tmp_path, "it")
    with pytest.raises(i18n.LanguageError, match="en.yaml is missing"):
        i18n.load(tmp_path)


@pytest.mark.parametrize(("wanted", "expected"), [
    ("it", "it"), ("it-IT", "it"), ("it_IT.UTF-8", "it"), ("IT", "it"),
    ("fr-FR,it;q=0.5", "it"), ("it;q=0.3, en;q=0.8", "en"), ("it,en", "it"),
    ("it;q=0", "en"), ("it;q=x", "en"), ("fr", "en"), ("*", "en"), ("C", "en"),
    ("", "en"), (None, "en"),
])
def test_negotiate(wanted, expected):
    assert i18n.negotiate(wanted, ["en", "it"]) == expected


def test_negotiate_keeps_to_what_the_company_offers():
    assert i18n.negotiate("en", ["it"]) == "it"
    assert i18n.negotiate("fr", ["it", "en"]) == "it"


def test_numbers():
    value = Decimal("7938.54")
    assert i18n.money(value, "en") == "7,938.54"
    assert i18n.money(value, "it") == "7.938,54"
    assert i18n.money(Decimal("-1234567.5"), "it") == "-1.234.567,50"
    assert i18n.number(Decimal("31.40"), "it") == "31,40"
    assert i18n.number(Decimal("1E+3"), "en") == "1,000"


def test_words():
    assert i18n.count("en", 1, "invoice") == "1 invoice"
    assert i18n.count("it", 1, "invoice") == "1 fattura"
    assert i18n.count("it", 1200, "invoice") == "1.200 fatture"
    assert i18n.count("it", 0, "supplier") == "0 fornitori"
    assert i18n.join("it", ["a", "b", "c"]) == "a, b e c"
    assert i18n.join("en", ["a", "b"]) == "a and b"
    assert i18n.join("en", ["a"]) == "a"
    assert i18n.join("en", []) == ""


def test_a_new_language_is_one_file(tmp_path_factory, folder):
    """A copy of the package with one file more, and no other change."""
    package = tmp_path_factory.mktemp("copy") / "mela_company_desk"
    shutil.copytree(FOLDER.parent, package, ignore=shutil.ignore_patterns("__pycache__"))
    write(package / "i18n", "xx", numbers={"decimal": ",", "thousands": "\u00a0"},
          nouns={"invoice": ["one", "many"], **{
              noun: ["one", "more"] for noun in (
                  "supplier", "customer", "day", "row", "company", "order")}})
    (folder.root / "desk.yaml").unlink()  # its titles would need the new language too
    folder.set("company.yaml", "languages", ["xx", "it"])
    assert "one of: en, it" in folder.errors()[0]

    script = f"""
import json
from decimal import Decimal
from pathlib import Path
import mela_company_desk
from mela_company_desk import i18n
from mela_company_desk.config import inspect
from mela_company_desk.config.schema import schemas
assert Path(mela_company_desk.__file__).parent == Path({str(package)!r})
config, problems = inspect(Path({str(folder.root)!r}), {{}}, True)
assert not [p for p in problems if p.level == "error"], problems
assert config.company.languages == ["xx", "it"]
schema = json.loads(schemas()["company.schema.json"])
assert [d["items"]["enum"] for d in schema["$defs"].values()] == [["en", "it", "xx"]]
assert i18n.negotiate("xx-XX", config.company.languages) == "xx"
assert i18n.count("xx", 2, "invoice") == "2 many"
assert i18n.money(Decimal("7938.54"), "xx") == "7\\u00a0938,54"
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(package.parent)}, check=False)
    assert result.returncode == 0, result.stderr


def test_every_tool_that_comes_with_the_software_has_a_title():
    texts = {key.removeprefix("tool.") for key in i18n.LANGUAGES["en"].texts
             if key.startswith("tool.")}
    assert texts == NAMES
