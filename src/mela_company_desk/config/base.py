"""What every config model shares: strictness, and the types a setting can have.

The type of a setting says how ``${ENV_VAR}`` is treated in it:

- :data:`Text` and :data:`Url` expand it;
- :data:`Secret` must be exactly one reference, and never shows its value;
- :data:`Raw` refuses it (SQL, where it would go around bound parameters, and text that is
  sent to the model).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, NoReturn
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    WithJsonSchema,
    model_validator,
)
from pydantic_core import PydanticCustomError

from ..i18n import LANGUAGES
from . import env as env_refs
from .errors import suggestion
from .yaml_source import SECRET_MESSAGE

Entity = Literal[
    "companies", "accounts", "contacts", "purchase_orders", "sales_orders",
    "invoices", "invoice_lines", "payments",
]


@dataclass
class Context:
    """Passed to pydantic as the validation context."""

    env: Mapping[str, str] = field(default_factory=dict)
    #: The keys each mapping may have, by the id of the mapping, for the suggestion that
    #: goes with an unknown one.
    known_keys: dict[int, list[str]] = field(default_factory=dict)


def fail(message: str) -> NoReturn:
    raise PydanticCustomError("config", message)


class Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, hide_input_in_errors=True
    )

    @model_validator(mode="before")
    @classmethod
    def _remember_keys(cls, data: Any, info: ValidationInfo) -> Any:
        if isinstance(info.context, Context) and isinstance(data, dict):
            info.context.known_keys[id(data)] = [
                f.alias or name for name, f in cls.model_fields.items()
            ]
        return data


# -- text ---------------------------------------------------------------------


def _expand(value: Any, info: ValidationInfo) -> Any:
    if not isinstance(value, str):
        return value
    if env_refs.has_malformed_reference(value):
        fail("a reference is written ${NAME}, with letters, digits and _ only")
    if isinstance(info.context, Context):
        return env_refs.expand(value, info.context.env)
    return value


def _refuse_reference(value: str) -> str:
    if "${" in value:
        fail("${ENV_VAR} is not allowed here")
    return value


def _url(value: str) -> str:
    if env_refs.references(value):  # an unset variable, reported by the loader
        return value
    try:
        parts = urlsplit(value)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        valid = False
    if not valid:
        fail("should be a URL starting with http:// or https://")
    if parts.password:
        fail(SECRET_MESSAGE)
    return value


def _secret(value: Any, info: ValidationInfo) -> Any:
    if isinstance(value, SecretStr):
        return value
    if not isinstance(value, str) or not env_refs.is_single_reference(value):
        fail(SECRET_MESSAGE)
    return SecretStr(_expand(value, info))


Text = Annotated[str, BeforeValidator(_expand), Field(min_length=1)]
Url = Annotated[str, BeforeValidator(_expand), AfterValidator(_url)]
Raw = Annotated[str, Field(min_length=1), AfterValidator(_refuse_reference)]
Secret = Annotated[
    SecretStr,
    BeforeValidator(_secret),
    WithJsonSchema({"type": "string", "pattern": f"^{env_refs.REFERENCE.pattern}$"}),
]


def matching(pattern: str, message: str) -> tuple[AfterValidator, WithJsonSchema]:
    """A string of a given shape, refused in words rather than with the pattern."""
    compiled = re.compile(pattern)

    def check(value: str) -> str:
        if not compiled.fullmatch(value):
            fail(message)
        return value

    return AfterValidator(check), WithJsonSchema({"type": "string", "pattern": f"^{pattern}$"})


# A name becomes part of a table, view or tool name. PostgreSQL cuts identifiers at 63
# characters, so 40 leaves room for a prefix and a suffix.
Name = Annotated[
    str,
    *matching(
        r"[a-z][a-z0-9_]{0,39}",
        "a name has lower-case letters, digits and _ only, starts with a letter "
        "and has at most 40 characters",
    ),
]


def _language(value: str) -> str:
    if value not in LANGUAGES:
        fail(f"is not a language that ships{suggestion(value, LANGUAGES)} "
             f"(one of: {', '.join(LANGUAGES)})")
    return value


Language = Annotated[
    str,
    AfterValidator(_language),
    WithJsonSchema({"type": "string", "enum": list(LANGUAGES)}),
]


#: A text for people, in every language of the company.
type Titles = Annotated[dict[Language, Raw], Field(min_length=1)]


# -- lists and unions ---------------------------------------------------------


def _unique[T](values: list[T]) -> list[T]:
    if len({repr(v) for v in values}) != len(values):
        fail("the same entry is listed twice")
    return values


type UniqueList[T] = Annotated[list[T], AfterValidator(_unique)]


def tag_by(key: str) -> Callable[[Any], str | None]:
    """The union member a mapping belongs to, from the value of ``key``."""

    def tag(value: Any) -> str | None:
        found = value.get(key) if isinstance(value, dict) else getattr(value, key, None)
        return f"<{found}>"

    return tag


def one_of(
    key: str, allowed: Sequence[str], notes: Mapping[str, str] | None = None
) -> BeforeValidator:
    """Checks ``key`` before the union does, to say what was wrong with it in words."""

    def check(value: Any) -> Any:
        if not isinstance(value, dict):
            fail(f"should be a group of settings with a `{key}`")
        found = value.get(key)
        if found is None:
            fail(f"`{key}` is required: {', '.join(allowed)}")
        if found not in allowed:
            note = (notes or {}).get(str(found))
            fail(note or f"unknown `{key}`{suggestion(found, allowed)} "
                         f"(one of: {', '.join(allowed)})")
        return value

    return BeforeValidator(check)
