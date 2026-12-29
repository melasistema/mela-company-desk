"""Languages: one file each, ``<code>.yaml`` in this folder.

The languages that ship are the files found here; there is no other list of them. English
is the reference: a file that lacks one of its texts is refused, so a language is either
complete or absent.

    t("it", "common.and")                 -> " e "
    count("it", 3, "invoice")             -> "3 fatture"
    money(Decimal("7938.54"), "it")       -> "7.938,54"
    negotiate("it-IT,en;q=0.5", ["en", "it"]) -> "it"

A figure is the same in every language; only its marks change. Dates stay ISO.
"""

from __future__ import annotations

import string
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

REFERENCE = "en"

_Text = Annotated[str, Field(min_length=1)]
_Word = Annotated[str, Field(pattern=r"^[^\W\d_A-Z]+$")]
_Words = Annotated[list[_Text], Field(min_length=1)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Numbers(_Model):
    decimal: Literal[".", ","]
    thousands: Annotated[str, Field(max_length=1)]

    @model_validator(mode="after")
    def _marks_differ(self) -> Self:
        if self.decimal == self.thousands:
            raise ValueError("the decimal and thousands marks are the same")
        return self


class Register(_Model):
    """How people head the columns of a register of documents, and what they write as its status.
    Compared without case, accents and punctuation. The first one is written to a new register."""

    file: _Words
    title: _Words
    description: _Words
    type: _Words
    owner: _Words
    version: _Words
    status: _Words
    valid_from: _Words
    review_by: _Words
    replaces: _Words
    used_with: _Words
    approved: _Words
    draft: _Words


class Language(_Model):
    name: _Text
    english_name: _Text
    locale: Annotated[str, Field(pattern=r"^[a-z]{2,3}-[A-Z]{2}$")]
    numbers: Numbers
    #: Words that multiply the figure before them: "2 million".
    scales: dict[_Word, Annotated[int, Field(gt=1)]]
    #: January to December. The first three letters are understood too.
    months: Annotated[list[_Word], Field(min_length=12, max_length=12)]
    #: Frequent words, to tell which language a text is in. One that several languages have
    #: counts for none of them.
    common_words: Annotated[list[_Word], Field(min_length=20)]
    #: PostgreSQL's text search configuration for it, which knows the forms of a word: a search for
    #: "fattura" also finds "fatture". `simple` if there is none.
    search: Annotated[str, Field(pattern=r"^[a-z_]+$")]
    #: Tesseract's name for it, to read scanned pages. Debian packages it as tesseract-ocr-<name>.
    ocr: Annotated[str, Field(pattern=r"^[a-z]{3}(-[a-z]+)?$")]
    register_words: Annotated[Register, Field(alias="register")]
    #: One and many. A language with more plural forms needs a change here.
    nouns: dict[str, Annotated[list[_Text], Field(min_length=2, max_length=2)]]
    #: Headings of the columns that the built-in views and tools have.
    columns: dict[str, _Text]
    texts: dict[str, _Text]


class LanguageError(Exception):
    """A language file that cannot be used."""


def load(folder: Path) -> dict[str, Language]:
    """Every language in the folder, the reference first."""
    found: dict[str, Language] = {}
    for path in sorted(folder.glob("*.yaml"), key=lambda p: (p.stem != REFERENCE, p.stem)):
        try:
            found[path.stem] = Language.model_validate(
                yaml.safe_load(path.read_text(encoding="utf-8")))
        except (yaml.YAMLError, ValidationError, UnicodeDecodeError) as e:
            raise LanguageError(f"{path.name}: {e}") from e
    if REFERENCE not in found:
        raise LanguageError(f"{REFERENCE}.yaml is missing")
    problems = [
        f"{code}.yaml: {problem}"
        for code, language in found.items()
        for problem in _differences(found[REFERENCE], language)
    ]
    if problems:
        raise LanguageError("\n".join(problems))
    return found


def _differences(reference: Language, language: Language) -> list[str]:
    groups: list[tuple[str, Mapping[str, object], Mapping[str, object]]] = [
        ("nouns", reference.nouns, language.nouns),
        ("columns", reference.columns, language.columns),
        ("texts", reference.texts, language.texts)]
    out = []
    for group, wanted, given in groups:
        out += [f"{group}: {key} is missing" for key in wanted if key not in given]
        out += [f"{group}: {key} is not in {REFERENCE}.yaml" for key in given if key not in wanted]
    for key, text in language.texts.items():
        try:
            same = _placeholders(text) == _placeholders(reference.texts.get(key, text))
        except ValueError:
            out.append(f"texts: {key} has an unbalanced {{ or }}")
            continue
        if not same:
            out.append(f"texts: {key} has other placeholders than in {REFERENCE}.yaml")
    return out


def _placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


LANGUAGES: Mapping[str, Language] = load(Path(__file__).parent)


def negotiate(wanted: str | None, offered: Sequence[str]) -> str:
    """The language to answer in: the best match, or else the first one offered.

    ``wanted`` is a code, a system locale (``it_IT.UTF-8``) or an Accept-Language header.
    ``offered`` is the ``languages`` of company.yaml.
    """
    ranked: list[tuple[float, str]] = []
    for part in (wanted or "").split(","):
        tag, *parameters = (p.strip() for p in part.split(";"))
        quality = 1.0
        for parameter in parameters:
            if parameter.startswith("q="):
                try:
                    quality = float(parameter[2:])
                except ValueError:
                    quality = 0.0
        code = tag.replace("_", "-").split(".")[0].split("-")[0].lower()
        if quality > 0 and code in offered:
            ranked.append((quality, code))
    # max() keeps the first of equals: the order in the header.
    return max(ranked, key=lambda r: r[0])[1] if ranked else offered[0]


def t(language: str, key: str, **values: object) -> str:
    """The text for ``key``, with its ``{placeholders}`` filled in."""
    return LANGUAGES[language].texts[key].format(**values)


def column(language: str, name: str) -> str:
    """The heading of a column. One that nobody has named is shown by its own name."""
    return LANGUAGES[language].columns.get(name) or name.replace("_", " ").capitalize()


def count(language: str, n: int, noun: str) -> str:
    one, many = LANGUAGES[language].nouns[noun]
    return f"{number(n, language)} {one if n == 1 else many}"


def join(language: str, items: Sequence[str]) -> str:
    """``a, b and c``."""
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + t(language, "common.and") + items[-1]


def money(value: Decimal | int, language: str) -> str:
    """Two decimals. The currency is written by the caller."""
    return _marks(f"{Decimal(value):,.2f}", language)


def number(value: Decimal | int, language: str) -> str:
    """As many decimals as the data has: 31.40 stays 31.40."""
    return _marks(f"{Decimal(value):,f}", language)


def _marks(text: str, language: str) -> str:
    marks = LANGUAGES[language].numbers
    return text.translate({ord(","): marks.thousands, ord("."): marks.decimal})
