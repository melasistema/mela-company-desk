"""``connectors/<name>.yaml``: one source system each.

These models describe a source; the code that reads it is the connector of that kind.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import Discriminator, Field, Tag, model_validator

from .base import (
    Entity,
    Model,
    Name,
    Raw,
    Secret,
    Text,
    Url,
    fail,
    matching,
    one_of,
    tag_by,
)
from .schedules import Schedule

# -- mapping ------------------------------------------------------------------


class TransformStep(Model):
    """One transform that takes a setting. The set is closed: none is evaluated as code."""

    date: Raw | None = None
    decimal: Literal[",", "."] | None = None
    map: dict[str, str] | None = None
    default: Raw | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if len(self.model_fields_set) != 1:
            fail("a transform has exactly one of: date, decimal, map, default "
                 "(use a list for several)")
        return self


def _shape(value: Any) -> str:
    if isinstance(value, list):
        return "<list>"
    return "<mapping>" if isinstance(value, dict | Model) else "<text>"


type Transform = Annotated[
    Annotated[Literal["trim", "upper"], Tag("<text>")] | Annotated[TransformStep, Tag("<mapping>")],
    Discriminator(lambda v: "<mapping>" if isinstance(v, dict | Model) else "<text>"),
]


class FieldSource(Model):
    from_: Raw = Field(alias="from")
    transform: Annotated[
        Annotated[Literal["trim", "upper"], Tag("<text>")]
        | Annotated[TransformStep, Tag("<mapping>")]
        | Annotated[list[Transform], Tag("<list>")],
        Discriminator(_shape),
    ] | None = None


type FieldMapping = Annotated[
    Annotated[Raw, Tag("<text>")] | Annotated[FieldSource, Tag("<mapping>")],
    Discriminator(lambda v: "<mapping>" if isinstance(v, dict | Model) else "<text>"),
]


class EntityMapping(Model):
    #: The column that holds the record's id in the source.
    id: Raw
    #: The column a sync continues from. Without it, every sync reads everything.
    watermark: Raw | None = None
    fields: Annotated[dict[Name, FieldMapping], Field(min_length=1)]


# -- kinds --------------------------------------------------------------------


class ConnectorBase(Model):
    name: Name
    #: A disabled connector is validated but never run.
    enabled: bool = True
    schedule: Schedule | None = None


class SqlEntity(EntityMapping):
    table: Raw | None = None
    query: Raw | None = None

    @model_validator(mode="after")
    def _table_or_query(self) -> Self:
        if (self.table is None) == (self.query is None):
            fail("needs a `table` or a `query`, and not both")
        return self


class SqlConnector(ConnectorBase):
    kind: Literal["sql"]
    connection: Secret
    entities: Annotated[dict[Entity, SqlEntity], Field(min_length=1)]


class BearerAuth(Model):
    type: Literal["bearer"]
    token: Secret


class HeaderAuth(Model):
    type: Literal["header"]
    header: Annotated[str, *matching(r"[A-Za-z0-9-]+", "should be the name of an HTTP header")]
    value: Secret


class BasicAuth(Model):
    type: Literal["basic"]
    username: Text
    password: Secret


class PagePagination(Model):
    type: Literal["page"]
    param: Raw = "page"
    first: int = Field(1, ge=0)
    size_param: Raw | None = None
    size: int | None = Field(None, ge=1)

    @model_validator(mode="after")
    def _size_needs_both(self) -> Self:
        if (self.size_param is None) != (self.size is None):
            fail("`size_param` and `size` go together")
        return self


class CursorPagination(Model):
    type: Literal["cursor"]
    param: Raw
    #: Where the response holds the next cursor, as a dotted path.
    next: Raw


class LinkPagination(Model):
    """The HTTP ``Link`` header, with rel="next"."""

    type: Literal["link"]


class RestEntity(EntityMapping):
    path: Raw
    #: Where the response holds the list, as a dotted path. Unset: the response is the list.
    items: Raw | None = None
    #: The query parameter that asks for records changed since the watermark.
    since_param: Raw | None = None


class RestConnector(ConnectorBase):
    kind: Literal["rest"]
    base_url: Url
    auth: Annotated[
        Annotated[BearerAuth, Tag("<bearer>")]
        | Annotated[HeaderAuth, Tag("<header>")]
        | Annotated[BasicAuth, Tag("<basic>")],
        Discriminator(tag_by("type")),
        one_of("type", ("bearer", "header", "basic")),
    ] | None = None
    pagination: Annotated[
        Annotated[PagePagination, Tag("<page>")]
        | Annotated[CursorPagination, Tag("<cursor>")]
        | Annotated[LinkPagination, Tag("<link>")],
        Discriminator(tag_by("type")),
        one_of("type", ("page", "cursor", "link")),
    ] | None = None
    requests_per_second: float | None = Field(None, gt=0)
    entities: Annotated[dict[Entity, RestEntity], Field(min_length=1)]


class FileEntity(EntityMapping):
    #: A file name in the connector's folder, or a pattern such as ``orders-*.csv``.
    file: Raw
    #: XLSX only. Unset: the first sheet.
    sheet: Raw | None = None


class FileConnector(ConnectorBase):
    kind: Literal["file"]
    format: Literal["csv", "xlsx"]
    #: A folder. A relative path starts at the config folder.
    path: Text
    delimiter: Literal[",", ";", "\t", "|"] = ","
    encoding: Literal["utf-8", "utf-16", "cp1252", "latin-1"] = "utf-8"
    entities: Annotated[dict[Entity, FileEntity], Field(min_length=1)]


class EinvoiceConnector(ConnectorBase):
    kind: Literal["einvoice"]
    format: Literal["fatturapa", "peppol_ubl", "xrechnung", "zugferd"]
    #: A folder. A relative path starts at the config folder.
    path: Text
    direction: Literal["received", "issued"]


KINDS = ("sql", "rest", "file", "einvoice")

Connector = Annotated[
    Annotated[SqlConnector, Tag("<sql>")]
    | Annotated[RestConnector, Tag("<rest>")]
    | Annotated[FileConnector, Tag("<file>")]
    | Annotated[EinvoiceConnector, Tag("<einvoice>")],
    Discriminator(tag_by("kind")),
    one_of("kind", KINDS, {
        "documents": "document folders are set in roles.yaml, under `documents`, "
                     "not as a connector",
    }),
]
