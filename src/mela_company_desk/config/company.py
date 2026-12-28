"""``company.yaml``: who the company is."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from pydantic import AfterValidator, Field, WithJsonSchema

from ..i18n import REFERENCE
from .base import Language, Model, Text, UniqueList, fail, matching
from .schedules import Timezone


def _month_day(value: str) -> str:
    try:
        # 2001 is not a leap year: a fiscal year cannot start on 29 February.
        if len(value) != 5:
            raise ValueError
        date.fromisoformat(f"2001-{value}")
    except ValueError:
        fail('should be a month and a day, MM-DD, such as "01-01"')
    return value


MonthDay = Annotated[
    str,
    AfterValidator(_month_day),
    WithJsonSchema({"type": "string", "pattern": r"^\d\d-\d\d$"}),
]


class Company(Model):
    name: Text
    country: Annotated[str, *matching(r"[A-Z]{2}", "should be two capital letters, such as IT")]
    vat_id: Text | None = None
    #: Where it differs from the VAT number, such as the Italian codice fiscale. An e-invoice
    #: may name the company by either.
    tax_id: Text | None = None
    currency: Annotated[str, *matching(r"[A-Z]{3}", "should be three capital letters, such as EUR")]
    timezone: Timezone
    fiscal_year_start: MonthDay = "01-01"
    #: The first one is the default.
    languages: Annotated[UniqueList[Language], Field(min_length=1)] = [REFERENCE]
