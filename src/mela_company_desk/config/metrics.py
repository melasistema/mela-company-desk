"""``metrics.yaml``: one definition per metric, compiled into one view."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, RootModel, WithJsonSchema

from .base import Entity, Model, Name, Raw, UniqueList, fail


def _filter_value(value: Any) -> Any:
    values = value if isinstance(value, list) else [value]
    if not values or not all(isinstance(v, str | int | bool) for v in values):
        fail("should be a text, a whole number, true/false, or a list of them")
    if any(isinstance(v, str) and "${" in v for v in values):
        fail("${ENV_VAR} is not allowed here")
    return value


_SCALAR = {"type": ["string", "integer", "boolean"]}

FilterValue = Annotated[
    Any,
    AfterValidator(_filter_value),
    WithJsonSchema({"anyOf": [_SCALAR, {"type": "array", "items": _SCALAR, "minItems": 1}]}),
]


class Metric(Model):
    description: Raw
    from_: Entity = Field(alias="from")
    where: dict[Name, FilterValue] = {}
    #: By document type; a credit note usually counts as -1.
    sign: dict[Literal["invoice", "credit_note"], Literal[1, -1]] = {}
    date: Name
    measures: Annotated[UniqueList[Name], Field(min_length=1)]
    group_by: UniqueList[Name] = []


class Metrics(RootModel[dict[Name, Metric]]):
    pass
