"""When something with a schedule is due. Pure: what ran, and what time it is, are given."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .config.schedules import AtTime, Every

#: How long after a failed run it is tried again, the first times.
RETRIES = (timedelta(minutes=15), timedelta(minutes=30), timedelta(minutes=60))
#: Without a schedule, somebody syncs by hand.
_BY_HAND = timedelta(hours=24)
#: Time for the retries, and for the run itself.
_GRACE = timedelta(hours=3)


def following(schedule: AtTime | Every, after: datetime, zone: ZoneInfo) -> datetime:
    """The first time of the schedule after a moment."""
    if isinstance(schedule, Every):
        return after + timedelta(minutes=schedule.minutes)
    local = after.astimezone(zone)
    for days in range(9):
        day = local.date() + timedelta(days=days)
        if schedule.weekday is not None and day.weekday() != schedule.weekday:
            continue
        # A time that the clocks skip in spring is read as if they had not changed, so the run
        # comes an hour later by the new time. One that comes twice in autumn is the first.
        found = datetime(day.year, day.month, day.day, schedule.hour, schedule.minute,
                         tzinfo=zone).astimezone(UTC)
        if found > after:
            return found
    raise AssertionError("every weekday comes within eight days")


def due(schedule: AtTime | Every, tries: Sequence[tuple[datetime, bool]], zone: ZoneInfo,
        now: datetime) -> datetime:
    """When to run next: now or earlier means at once. ``tries`` are the starts of the earlier
    runs and whether each worked, the latest first. Runs that were missed while nothing was
    running are made up for once."""
    if not tries:
        return now
    last, worked = tries[0]
    regular = following(schedule, last, zone)
    if worked:
        return regular
    failed = 0
    for start, ok in tries:
        # For a daily run, those of today.
        if ok or (isinstance(schedule, AtTime) and following(schedule, start, zone) != regular):
            break
        failed += 1
    return min(regular, last + RETRIES[failed - 1]) if failed <= len(RETRIES) else regular


def expected_by(schedule: AtTime | Every | None, last: datetime, zone: ZoneInfo) -> datetime:
    """When data last read at ``last`` starts to be old, because a run was missed."""
    if schedule is None:
        return last + _BY_HAND
    if isinstance(schedule, Every):
        # One that takes long, or fails once, is no reason for a warning.
        return last + max(timedelta(minutes=3 * schedule.minutes), timedelta(hours=1))
    return following(schedule, last, zone) + _GRACE
