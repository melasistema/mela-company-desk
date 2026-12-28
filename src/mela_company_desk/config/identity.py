"""``identity.yaml``: how records from several systems become one company."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Discriminator, Field, Tag

from .base import Model, Name, UniqueList, fail, one_of, tag_by

Share = Annotated[float, Field(gt=0, le=1)]


class ExactRule(Model):
    """Equal after normalizing."""

    key: Literal["vat_id", "tax_id", "iban"]
    confidence: Share


class SimilarNameRule(Model):
    key: Literal["name"]
    min_similarity: Share
    confidence: Share


type MatchRule = Annotated[
    Annotated[ExactRule, Tag("<vat_id>")]
    | Annotated[ExactRule, Tag("<tax_id>")]
    | Annotated[ExactRule, Tag("<iban>")]
    | Annotated[SimilarNameRule, Tag("<name>")],
    Discriminator(tag_by("key")),
    one_of("key", ("vat_id", "tax_id", "iban", "name")),
]


def _one_rule_per_key(rules: list[MatchRule]) -> list[MatchRule]:
    if len({r.key for r in rules}) != len(rules):
        fail("each key has one rule only")
    return rules


class Invoices(Model):
    """Which connectors' invoices count. The others only complete them. Unset: all of them."""

    count_received_from: Annotated[UniqueList[Name], Field(min_length=1)] | None = None
    count_issued_from: Annotated[UniqueList[Name], Field(min_length=1)] | None = None

    def counted(self, direction: str) -> list[str] | None:
        return self.count_received_from if direction == "received" else self.count_issued_from


class Identity(Model):
    match: Annotated[list[MatchRule], Field(min_length=1), AfterValidator(_one_rule_per_key)]
    #: A match below this is a suggestion for a person to confirm.
    auto_link_above: Share = 0.95
    #: Whose name and address win on the master record, first to last.
    prefer_source: UniqueList[Name] = []
    invoices: Invoices = Invoices()
