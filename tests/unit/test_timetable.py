"""When a scheduled sync is due."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from mela_company_desk.config.schedules import AtTime, Every
from mela_company_desk.timetable import due, expected_by, following

ROME = ZoneInfo("Europe/Rome")
NIGHT, SUNDAY, QUARTER = AtTime(None, 2, 0), AtTime(6, 3, 0), Every(15)


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=ROME).astimezone(UTC)


@pytest.mark.parametrize(("schedule", "after", "expected"), [
    (NIGHT, "2026-06-01 01:59", "2026-06-01 02:00"),
    (NIGHT, "2026-06-01 02:00", "2026-06-02 02:00"),
    (SUNDAY, "2026-12-29 10:00", "2027-01-03 03:00"),  # a Tuesday
    (SUNDAY, "2027-01-03 03:00", "2027-01-10 03:00"),
    (QUARTER, "2026-06-01 01:59", "2026-06-01 02:14"),
    # 29 March 2026: 02:00 does not exist. 25 October: it comes twice, and one run is enough.
    (NIGHT, "2026-03-28 12:00", "2026-03-29 03:00"),
    (NIGHT, "2026-03-29 03:00", "2026-03-30 02:00"),
    (NIGHT, "2026-10-24 12:00", "2026-10-25 02:00"),
    (NIGHT, "2026-10-25 02:00", "2026-10-26 02:00"),
])
def test_following(schedule, after, expected):
    assert following(schedule, at(after), ROME) == at(expected)


NOW = at("2026-06-10 10:00")


def test_due():
    assert due(NIGHT, [], ROME, NOW) == NOW  # it never ran
    # Three nights were missed, and it is due once.
    assert due(NIGHT, [(at("2026-06-07 02:00"), True)], ROME, NOW) == at("2026-06-08 02:00")
    assert due(NIGHT, [(NOW, True)], ROME, NOW) == at("2026-06-11 02:00")
    # A run by hand before the time does not take its place, and one of `every` does.
    assert due(NIGHT, [(at("2026-06-10 01:00"), True)], ROME, NOW) == at("2026-06-10 02:00")
    assert due(QUARTER, [(at("2026-06-10 09:55"), True)], ROME, NOW) == at("2026-06-10 10:10")


def test_a_run_that_failed_is_tried_again():
    tries = [(at("2026-06-09 02:00"), True)]
    start = at("2026-06-10 02:00")
    for minutes in (15, 30, 60):
        tries.insert(0, (start, False))
        following_try = due(NIGHT, tries, ROME, NOW)
        assert following_try == start + timedelta(minutes=minutes)
        start = following_try
    tries.insert(0, (start, False))
    assert due(NIGHT, tries, ROME, NOW) == at("2026-06-11 02:00")
    # The next night it gets its tries again.
    tries.insert(0, (at("2026-06-11 02:00"), False))
    assert due(NIGHT, tries, ROME, NOW) == at("2026-06-11 02:15")
    assert due(Every(5), [(NOW, False)], ROME, NOW) == at("2026-06-10 10:05")


def test_expected_by():
    last = at("2026-06-09 02:01")
    assert expected_by(NIGHT, last, ROME) == at("2026-06-10 05:00")
    assert expected_by(SUNDAY, last, ROME) == at("2026-06-14 06:00")
    assert expected_by(QUARTER, last, ROME) == at("2026-06-09 03:01")
    assert expected_by(Every(120), last, ROME) == at("2026-06-09 08:01")
    assert expected_by(None, last, ROME) == at("2026-06-10 02:01")
