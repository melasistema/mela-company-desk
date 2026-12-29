"""``connectors/<name>.yaml``: one source system each.

These models describe a source; the code that reads it is the connector of that kind.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, Discriminator, Field, Tag, model_validator

from .base import (
    Entity,
    Model,
    Name,
    Raw,
    Secret,
    Text,
    UniqueList,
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


type Columns = Annotated[
    Annotated[Raw, Tag("<text>")] | Annotated[list[Raw], Tag("<list>"), Field(min_length=1)],
    Discriminator(_shape),
]


class FieldSource(Model):
    """Where a field comes from: a column, a fixed value, or a column added up."""

    #: Several columns together are the id of the record a reference points to.
    from_: Columns | None = Field(None, alias="from")
    #: The same for every record.
    value: Raw | None = None
    #: An amount added up over the rows with the same id, for a file with a row per line.
    sum: Raw | None = None
    transform: Annotated[
        Annotated[Literal["trim", "upper"], Tag("<text>")]
        | Annotated[TransformStep, Tag("<mapping>")]
        | Annotated[list[Transform], Tag("<list>")],
        Discriminator(_shape),
    ] | None = None

    @model_validator(mode="after")
    def _one_origin(self) -> Self:
        if sum(given is not None for given in (self.from_, self.value, self.sum)) != 1:
            fail("needs exactly one of: from, value, sum")
        if self.value is not None and self.transform is not None:
            fail("a fixed `value` has no `transform`; write it as it should be")
        return self


type FieldMapping = Annotated[
    Annotated[Raw, Tag("<text>")] | Annotated[FieldSource, Tag("<mapping>")],
    Discriminator(lambda v: "<mapping>" if isinstance(v, dict | Model) else "<text>"),
]


class EntityMapping(Model):
    #: The column that holds the record's id in the source, or the columns that make it up.
    id: Columns
    #: Column → values. A record with one of these values is left out, and counted.
    skip: dict[str, Annotated[list[str], Field(min_length=1)]] = {}
    fields: Annotated[dict[Name, FieldMapping], Field(min_length=1)]


class IncrementalMapping(EntityMapping):
    #: The column a sync continues from: when a record was last changed. Without it, every sync
    #: reads everything.
    watermark: Raw | None = None

    @model_validator(mode="after")
    def _whole_sums(self) -> Self:
        if self.watermark is not None and any(
                isinstance(source, FieldSource) and source.sum for source in self.fields.values()):
            fail("`sum` and `watermark` do not go together: a sync that reads only what changed "
                 "would add up a part of the rows. Add them up in the query, or leave out "
                 "`watermark`")
        return self


# -- kinds --------------------------------------------------------------------


class ConnectorBase(Model):
    name: Name
    #: A disabled connector is validated but never run.
    enabled: bool = True
    schedule: Schedule | None = None
    #: When to read everything again. Only that finds what was deleted in the source.
    full: Schedule | None = None


class MappedConnector(ConnectorBase):
    """A kind whose file says what it provides, entity by entity."""

    #: The connector whose ids this one uses for what it does not provide itself, such as an
    #: accounting package that has payments and the invoice numbers of the ERP.
    refers_to: Name | None = None
    #: What happens in ``core`` to a record that a full sync no longer finds.
    missing: Literal["keep", "remove"] = "keep"


class SqlEntity(IncrementalMapping):
    table: Raw | None = None
    query: Raw | None = None

    @model_validator(mode="after")
    def _table_or_query(self) -> Self:
        if (self.table is None) == (self.query is None):
            fail("needs a `table` or a `query`, and not both")
        return self


class SqlConnector(MappedConnector):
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


class OAuth2(Model):
    """A token for this software itself, from an id and a secret ("client credentials")."""

    type: Literal["oauth2"]
    token_url: Url
    client_id: Text
    client_secret: Secret
    scope: Text | None = None


class CursorPagination(Model):
    type: Literal["cursor"]
    param: Raw
    #: Where the response holds the next cursor, as a dotted path.
    next: Raw


class NextUrlPagination(Model):
    """The response holds the address of the next page, as in OData."""

    type: Literal["next_url"]
    #: Where, as a dotted path or a name with dots in it.
    next: Raw = "@odata.nextLink"


class LinkPagination(Model):
    """The HTTP ``Link`` header, with rel="next"."""

    type: Literal["link"]


class RestEntity(IncrementalMapping):
    path: Raw
    #: Where the response holds the list, as a dotted path. Unset: the response is the list.
    items: Raw | None = None
    #: Sent with every request, such as a filter or an order.
    params: dict[str, Raw] = {}
    #: The query parameter that asks for records changed since the watermark.
    since_param: Raw | None = None
    #: What it is set to. ``{since}`` stands for the time.
    since_value: Raw = "{since}"

    @model_validator(mode="after")
    def _since(self) -> Self:
        if (self.watermark is None) != (self.since_param is None):
            fail("`watermark` and `since_param` go together: one says where a sync continues, and "
                 "the other asks for it")
        if "{since}" not in self.since_value:
            fail("`since_value` should have {since} in it, where the time goes")
        if self.since_param in self.params:
            fail("`since_param` is in `params` too, and only one of them can be sent")
        return self


class RestConnector(MappedConnector):
    kind: Literal["rest"]
    base_url: Url
    auth: Annotated[
        Annotated[BearerAuth, Tag("<bearer>")]
        | Annotated[HeaderAuth, Tag("<header>")]
        | Annotated[BasicAuth, Tag("<basic>")]
        | Annotated[OAuth2, Tag("<oauth2>")],
        Discriminator(tag_by("type")),
        one_of("type", ("bearer", "header", "basic", "oauth2")),
    ] | None = None
    pagination: Annotated[
        Annotated[PagePagination, Tag("<page>")]
        | Annotated[CursorPagination, Tag("<cursor>")]
        | Annotated[LinkPagination, Tag("<link>")]
        | Annotated[NextUrlPagination, Tag("<next_url>")],
        Discriminator(tag_by("type")),
        one_of("type", ("page", "cursor", "link", "next_url")),
    ] | None = None
    requests_per_second: float | None = Field(None, gt=0)
    entities: Annotated[dict[Entity, RestEntity], Field(min_length=1)]


def _file_name(value: str) -> str:
    if "/" in value or "\\" in value:
        fail("should be a file name or a pattern, not a path; `path` is the folder")
    return value


class FileEntity(EntityMapping):
    """Every matching file is read on every sync, so there is no watermark to set."""

    #: A file name in the connector's folder, or a pattern such as ``orders-*.csv``.
    file: Annotated[Raw, AfterValidator(_file_name)]
    #: XLSX only. Unset: the first sheet.
    sheet: Raw | None = None


class FileConnector(MappedConnector):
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
    #: FatturaPA document types to read although they are left out by default, because an ERP
    #: usually holds the same invoice already.
    include_types: UniqueList[Literal[
        "TD16", "TD17", "TD18", "TD19", "TD20", "TD21", "TD22", "TD23", "TD27", "TD28", "TD29",
    ]] = []

    @model_validator(mode="after")
    def _types_of_fatturapa(self) -> Self:
        if self.include_types and self.format != "fatturapa":
            fail("`include_types` is for the fatturapa format only")
        return self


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
