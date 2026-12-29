"""``notify.yaml``: what people are told about, on their computer and in a chat."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal, get_args

from pydantic import Field

from .base import Language, Model, Secret, UniqueList
from .roles import RoleList

Event = Literal["duplicate_invoice", "shared_iban", "knowledge_overdue"]
#: What a webhook can also get: the weekly briefing, once it is written.
WebhookEvent = Literal[Event, "briefing"]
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
    events: Annotated[UniqueList[WebhookEvent], Field(min_length=1)]

    @property
    def checks(self) -> list[Event]:
        """What the alert looks for."""
        return [event for event in self.events if event != "briefing"]


class Desktop(Model):
    """The desktop app: a notification of the computer, for what the roles of the key may see."""

    #: Empty switches it off.
    events: UniqueList[Event] = list(get_args(Event))


class Notify(Model):
    desktop: Desktop = Desktop()
    webhooks: list[Webhook] = []
