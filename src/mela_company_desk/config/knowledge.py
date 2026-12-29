"""``knowledge.yaml``: the company's reference documents, and which types of them there are.

The documents themselves are listed in a register, a spreadsheet that people keep in the folder.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, Field, WithJsonSchema

from .base import Model, Name, Titles, UniqueList, fail, matching
from .roles import FolderName

#: What a register can say about a document, and a type can ask for.
Needed = Literal["description", "owner", "version", "valid_from", "review_by"]

_MONTHS = r"([1-9]\d{0,2}) months?"


def _months(value: Any) -> Any:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    found = re.fullmatch(_MONTHS, value) if isinstance(value, str) else None
    return int(found[1]) if found else fail('should look like "12 months"')


Months = Annotated[
    int, BeforeValidator(_months),
    WithJsonSchema({"type": "string", "pattern": f"^{_MONTHS}$"})]


class DocumentType(Model):
    title: Titles
    #: What the register has to say about such a document. What is missing is on the list to do.
    needs: UniqueList[Needed] = []
    #: For one whose row has no date for the review: so long after it became valid.
    review_every: Months | None = None


class InAdvance(Model):
    """Passages that the assistant gets with the question, before it calls any tool."""

    #: 0: none. The assistant can still search.
    passages: int = Field(3, ge=0, le=5)
    #: How close in meaning a passage has to be, from 0 to 1. It depends on the embedding model.
    min_similarity: float = Field(0.55, ge=0, le=1)


class Knowledge(Model):
    #: Folders of roles.yaml that hold reference documents.
    folders: Annotated[UniqueList[FolderName], Field(min_length=1)]
    #: The spreadsheet at the root of each.
    register_file: Annotated[
        str, *matching(r"[^/\\${}]+\.xlsx", "should be the name of an .xlsx file")
    ] = Field("_register.xlsx", alias="register")
    types: dict[Name, DocumentType] = {}
    in_advance: InAdvance = Field(default_factory=InAdvance)


def add_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    for last in (day.day, 30, 29, 28):
        try:
            return date(year, month + 1, last)
        except ValueError:
            continue
    raise AssertionError("every month has 28 days")
