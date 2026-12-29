"""Scans the folders when `documents_scan` in schedules.yaml says so.

Like the scheduler, it keeps no state: what is due follows from the scans in the audit.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import NoReturn

import psycopg

from ..config.loader import Config
from ..db.settings import Database, DatabaseError
from ..timetable import due
from .scan import Busy, Result, scan

_PAUSE = 60.0
#: The longest sleep, so that a computer that was asleep notices the time again.
_NAP = 30.0


class Watch:
    def __init__(self, db: Database, config: Config, report: Callable[[Result | str], None],
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.db, self.config, self.report = db, config, report
        self.clock, self.sleep = clock, sleep
        self._trouble = ""

    def next(self) -> datetime | None:
        """None: there is no schedule."""
        schedule = self.config.schedules.documents_scan if self.config.schedules else None
        if schedule is None:
            return None
        with self.db.connect("audit_writer") as conn:
            tries = conn.execute(
                "SELECT started_at, status = 'ok' FROM audit.scan_runs "
                "ORDER BY started_at DESC LIMIT 10").fetchall()
        return due(schedule, tries, self.config.zone, self.clock())

    def forever(self) -> NoReturn:
        while True:
            self.sleep(self.step())

    def step(self) -> float:
        """Scans if it is due. Returns the seconds until there may be something again."""
        try:
            when = self.next()
            if when is not None and when <= self.clock():
                self.report(scan(self.db, self.config, report=self.report))
                when = self.next()
            self._trouble = ""
        except (DatabaseError, Busy, psycopg.Error) as e:
            message = (f"the database refused ({type(e).__name__})"
                       if isinstance(e, psycopg.Error) else str(e))
            if message != self._trouble:
                self.report(message)
            self._trouble = message
            return _PAUSE
        if when is None:
            return _NAP
        return min(max((when - self.clock()).total_seconds(), 0), _NAP)
