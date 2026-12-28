"""``tools/<name>.yaml``: a tool declared as a fixed SQL template.

Checked here: the shape, and that the SQL and the declared parameters agree. That the SQL is
one SELECT over ``core`` views is checked where tools are loaded to be run.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from typing import Annotated, Literal, Self

from pydantic import Discriminator, Field, Tag, model_validator

from .base import Model, Name, Raw, Titles, UniqueList, fail, one_of, tag_by


class IntegerParam(Model):
    type: Literal["integer"]
    description: Raw | None = None
    title: Titles | None = None
    min: int
    max: int
    default: int | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        _check_bounds(self.min, self.max, self.default)
        return self


class DecimalParam(Model):
    type: Literal["decimal"]
    description: Raw | None = None
    title: Titles | None = None
    min: float
    max: float
    default: float | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        _check_bounds(self.min, self.max, self.default)
        return self


class StringParam(Model):
    type: Literal["string"]
    description: Raw | None = None
    title: Titles | None = None
    choices: Annotated[UniqueList[Raw], Field(min_length=1)] | None = None
    max_length: int = Field(200, ge=1, le=2000)
    default: Raw | None = None

    @model_validator(mode="after")
    def _default_is_allowed(self) -> Self:
        if self.default is not None:
            if self.choices is not None and self.default not in self.choices:
                fail("`default` is not one of the `choices`")
            if len(self.default) > self.max_length:
                fail("`default` is longer than `max_length`")
        return self


class DateParam(Model):
    type: Literal["date"]
    description: Raw | None = None
    title: Titles | None = None
    default: date | None = None


class BooleanParam(Model):
    type: Literal["boolean"]
    description: Raw | None = None
    #: The label of its field on a button.
    title: Titles | None = None
    default: bool | None = None


class CompanyParam(Model):
    """The id of a company. A person picks it by name, and a model gets it from find_company."""

    type: Literal["company"]
    description: Raw | None = None
    title: Titles | None = None
    #: Left out, it is NULL in the SQL: `(:company IS NULL OR company_id = :company)`.
    optional: bool = False

    @property
    def default(self) -> None:
        return None


def _check_bounds(low: float, high: float, default: float | None) -> None:
    if low > high:
        fail("`min` is greater than `max`")
    if default is not None and not low <= default <= high:
        fail("`default` is outside `min` and `max`")


type Param = Annotated[
    Annotated[IntegerParam, Tag("<integer>")]
    | Annotated[DecimalParam, Tag("<decimal>")]
    | Annotated[StringParam, Tag("<string>")]
    | Annotated[DateParam, Tag("<date>")]
    | Annotated[BooleanParam, Tag("<boolean>")]
    | Annotated[CompanyParam, Tag("<company>")],
    Discriminator(tag_by("type")),
    one_of("type", ("integer", "decimal", "string", "date", "boolean", "company")),
]

# Quoted text, quoted names and comments, where a colon is not a parameter.
_NOT_CODE = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|--[^\n]*|/\*.*?\*/", re.DOTALL)
# `:name`, but not the cast in `x::date`.
_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")
_TOKEN = re.compile(f"{_NOT_CODE.pattern}|{_PARAM.pattern}", re.DOTALL)


def sql_params(sql: str) -> set[str]:
    return set(_PARAM.findall(_NOT_CODE.sub(" ", sql)))


def replace_params(sql: str, param: Callable[[str], str], rest: Callable[[str], str]) -> str:
    """The SQL with each ``:name`` in its code replaced, and everything else through ``rest``."""
    out, at = [], 0
    for match in _TOKEN.finditer(sql):
        if match[1] is None:
            continue
        out += [rest(sql[at:match.start()]), param(match[1])]
        at = match.end()
    return "".join([*out, rest(sql[at:])])


def subquery(sql: str) -> str:
    """The SQL without the semicolon it may end in, to be put in brackets."""
    return re.sub(f"({_NOT_CODE.pattern})|;", lambda m: m[1] or "", sql, flags=re.DOTALL)


class DeclaredTool(Model):
    name: Name
    #: What a button for it is called, unless desk.yaml says otherwise.
    title: Titles | None = None
    #: desk: a button, which no model sees. assistant: for the model only.
    for_: Literal["desk", "assistant", "both"] = Field("both", alias="for")
    #: What the model reads to decide when to use it.
    description: Raw
    params: dict[Name, Param] = {}
    sql: Raw
    #: How many rows a model gets. A button shows the whole list.
    limit: int = Field(200, ge=1, le=1000)
    #: Columns that a button adds up over the whole list, for each currency.
    totals: UniqueList[Name] = []
    #: What the columns are called, where the usual name does not fit.
    columns: dict[Name, Titles] = {}

    @model_validator(mode="after")
    def _params_match_sql(self) -> Self:
        used = sql_params(self.sql)
        if undeclared := sorted(used - self.params.keys()):
            fail(f"the SQL uses parameters that are not declared: {', '.join(undeclared)}")
        if unused := sorted(self.params.keys() - used):
            fail(f"parameters declared but not used in the SQL: {', '.join(unused)}")
        return self
