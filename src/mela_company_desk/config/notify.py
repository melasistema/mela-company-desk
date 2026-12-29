"""``notify.yaml``: where alerts go."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import Field

from .base import Language, Model, Secret, UniqueList
from .roles import RoleList

Event = Literal["duplicate_invoice", "shared_iban", "knowledge_overdue"]
#: The tool behind each event.
CHECKS: Mapping[Event, str] = {
    "duplicate_invoice": "invoice_checks",
    "shared_iban": "company_checks",
    "knowledge_overdue": "knowledge_review",
}


class Webhook(Model):
    #: A secret: whoever has the URL can post to the channel.
    url: Secret
    #: Of roles.yaml: the message has only what somebody with these roles may see.
    roles: RoleList
    languages: Annotated[UniqueList[Language], Field(min_length=1)] | None = None
    events: Annotated[UniqueList[Event], Field(min_length=1)]


class Notify(Model):
    webhooks: list[Webhook] = []
