"""``schedules.yaml``: what runs on its own. Also the schedule type connectors use."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BeforeValidator, Field, WithJsonSchema

from .base import Language, Model, Name, UniqueList, fail

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_CLOCK = rf"(daily|{'|'.join(WEEKDAYS)}) ([01]\d|2[0-3]):([0-5]\d)"
_EVERY = r"every ([1-9]\d{0,3})(m|h)"


@dataclass(frozen=True)
class AtTime:
    """Every day, or on one weekday (0 = Monday), at a time of day."""

    weekday: int | None
    hour: int
    minute: int


@dataclass(frozen=True)
class Every:
    minutes: int


def _at_time(value: Any) -> AtTime | None:
    m = re.fullmatch(_CLOCK, value) if isinstance(value, str) else None
    if not m:
        return None
    return AtTime(None if m[1] == "daily" else WEEKDAYS.index(m[1]), int(m[2]), int(m[3]))


def _parse_at_time(value: Any) -> Any:
    if isinstance(value, AtTime):
        return value
    return _at_time(value) or fail('should look like "mon 07:00" or "daily 06:30"')


def _parse_schedule(value: Any) -> Any:
    if isinstance(value, AtTime | Every):
        return value
    if at := _at_time(value):
        return at
    m = re.fullmatch(_EVERY, value) if isinstance(value, str) else None
    if not m:
        fail('should look like "every 15m", "every 2h", "daily 06:30" or "mon 07:00"')
    return Every(int(m[1]) * (60 if m[2] == "h" else 1))


def _timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (KeyError, ValueError, OSError):
        fail('unknown timezone; use an IANA name such as "Europe/Rome"')
    return value


When = Annotated[
    AtTime,
    BeforeValidator(_parse_at_time),
    WithJsonSchema({"type": "string", "pattern": f"^{_CLOCK}$"}),
]
Schedule = Annotated[
    AtTime | Every,
    BeforeValidator(_parse_schedule),
    WithJsonSchema({"type": "string", "pattern": f"^({_CLOCK}|{_EVERY})$"}),
]
Timezone = Annotated[str, AfterValidator(_timezone)]


class BriefingSchedule(Model):
    when: When
    languages: Annotated[UniqueList[Language], Field(min_length=1)] | None = None
    #: Who writes the summary. Without it no model is asked, not even the default one.
    provider: Name | None = None


class AlertSchedule(Model):
    when: When
    remind_days: int = Field(7, ge=1)
    knowledge_days: int = Field(30, ge=0)


class Schedules(Model):
    timezone: Timezone | None = None
    briefing: BriefingSchedule | None = None
    alert: AlertSchedule | None = None
    documents_scan: Schedule | None = None
