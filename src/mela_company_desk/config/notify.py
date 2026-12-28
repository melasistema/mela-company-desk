"""``notify.yaml``: where alerts go."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from .base import Language, Model, Secret, UniqueList

Event = Literal["duplicate_invoice", "shared_iban", "knowledge_overdue"]


class Webhook(Model):
    #: A secret: whoever has the URL can post to the channel.
    url: Secret
    languages: Annotated[UniqueList[Language], Field(min_length=1)] | None = None
    events: Annotated[UniqueList[Event], Field(min_length=1)]


class Notify(Model):
    webhooks: list[Webhook] = []
