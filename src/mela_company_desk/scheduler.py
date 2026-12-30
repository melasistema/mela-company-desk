"""Runs every connector when it is due, one after the other, and then one load. After that, the
alert and the briefing, so that they see what was just read. A load that failed is tried again
without waiting for the next sync.

It keeps no state of its own: what is due follows from the runs in the audit, those started by
hand included. So it can be stopped and started at any time.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn, cast

import psycopg

from . import alerts, briefing
from .config.connectors import ConnectorBase
from .config.loader import Config
from .connectors.base import Setting
from .connectors.sync import Result, sync
from .db.settings import Database, DatabaseError
from .identity.load import Loaded, check, load
from .jobs import Busy
from .timetable import RETRIES, due, following

#: What it connects as.
ROLES = ("staging_writer", "core_writer", "audit_writer", "tool_reader", "doc_reader")
#: The pause after trouble with our own database, or when somebody else syncs the same source.
_PAUSE = timedelta(minutes=1)
#: The longest sleep, so that a computer that was asleep notices the time again.
_NAP = 30.0
#: More failures in a row than the retries say nothing new.
_TRIES = 10


@dataclass(frozen=True)
class Next:
    connector: str
    when: datetime
    full: bool


@dataclass(frozen=True)
class Job:
    name: str
    when: datetime


@dataclass
class Scheduler:
    db: Database
    config: Config
    #: Called with a finished sync, load, alert or briefing, or a message about trouble.
    report: Callable[[Result | Loaded | alerts.Report | briefing.Report | str], None]
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], None] = time.sleep
    #: Connector or job → not before this time.
    _paused: dict[str, datetime] = field(default_factory=dict)
    #: Something was read that no load has seen. True at first: nobody knows how it was left.
    _to_load: bool = True
    #: No load on its own before this time: one that is refused leaves no run in the audit.
    _load_after: datetime | None = None
    _trouble: str = ""
    _started: datetime | None = None

    @property
    def connectors(self) -> list[ConnectorBase]:
        return [c for c in self.config.connectors.values()
                if c.enabled and (c.schedule or c.full)]

    def upcoming(self, now: datetime) -> list[Next]:
        """The next run of each connector, the earliest first."""
        found = []
        with self.db.connect("staging_writer") as conn:
            for connector in self.connectors:
                times = []
                if connector.full:
                    times.append((due(connector.full, _tries(conn, connector.name, full=True),
                                      self.config.zone, now), 0))
                if connector.schedule:
                    times.append((due(connector.schedule, _tries(conn, connector.name),
                                      self.config.zone, now), 1))
                # Of two at the same time, the full one also does the work of the other.
                when, _ = min(times)
                full = any(at <= max(when, now) and not kind for at, kind in times)
                when = max(when, self._paused.get(connector.name, when))
                found.append(Next(connector.name, when, full))
        return sorted(found, key=lambda n: (n.when, n.connector))

    def jobs(self, now: datetime) -> list[Job]:
        """When each job runs next. One that never ran waits for its time: nobody expects a
        message at the moment the software is installed."""
        self._started = self._started or now
        schedules, wanted = self.config.schedules, {}
        hooks = self.config.notify.webhooks if self.config.notify else []
        if schedules and schedules.alert and any(hook.checks for hook in hooks):
            wanted["alert"] = schedules.alert.when
        if schedules and schedules.briefing:
            wanted["briefing"] = schedules.briefing.when
        if not wanted:
            return []
        found, zone = [], self.config.zone
        with self.db.connect("audit_writer") as conn:
            for name, schedule in wanted.items():
                tries = conn.execute(
                    "SELECT started_at, status = 'ok' FROM audit.job_runs WHERE job = %s "
                    "ORDER BY started_at DESC LIMIT %s", (name, _TRIES)).fetchall()
                when = (due(schedule, tries, zone, now) if tries
                        else following(schedule, self._started, zone))
                found.append(Job(name, max(when, self._paused.get(name, when))))
        return found

    def load_again(self) -> datetime | None:
        """When to load although no sync is due: after a load that failed, or if none followed
        what was read, because this was stopped in between. After the last retry the next sync
        brings it."""
        with self.db.connect("audit_writer") as conn:
            tries = conn.execute("SELECT started_at, status = 'ok' FROM audit.load_runs "
                                 "ORDER BY id DESC LIMIT %s", (_TRIES,)).fetchall()
            loaded = conn.execute("SELECT max(started_at) FROM audit.load_runs "
                                  "WHERE status = 'ok'").fetchone()
        with self.db.connect("staging_writer") as conn:
            read = conn.execute(
                "SELECT max(finished_at), max(finished_at) FILTER (WHERE rows_changed > 0 "
                "AND finished_at > coalesce(%s::timestamptz, '-infinity')) FROM audit.sync_runs "
                "WHERE status = 'ok'", loaded).fetchone()
        assert read is not None
        last, unseen = read
        if last is None or not (unseen or (tries and not tries[0][1])):
            return None
        # Each sync starts the retries again.
        since = [start for start, _ in tries if start > last]
        if not since:
            # A sync by hand is followed by a load of its own.
            return cast(datetime, last + RETRIES[0])
        if len(since) > len(RETRIES):
            return None
        return cast(datetime, since[0] + RETRIES[len(since) - 1])

    def forever(self) -> NoReturn:
        while True:
            self.sleep(self.step())

    def step(self) -> float:
        """Runs what is due. Returns the seconds until there may be something again."""
        try:
            now = self.clock()
            waiting = [n for n in self.upcoming(now) if n.when <= now]
            again = self.load_again()
            if again and max(again, self._load_after or again) <= now:
                self._to_load = True
            else:
                again = None
            if waiting or again:
                check(self.db)
                self._run(waiting)
            for job in self.jobs(now):
                if job.when <= now:
                    self._job(job.name)
            self._trouble = ""
            if self._paused:
                self._paused = {n: t for n, t in self._paused.items() if t > self.clock()}
            now = self.clock()
            times = [item.when for item in self.upcoming(now)]
            times += [job.when for job in self.jobs(now)]
            left = (min(times) - now).total_seconds() if times else _NAP
        except (DatabaseError, psycopg.Error) as e:
            # Such as a database that restarts. The same trouble is told once.
            message = str(e) if isinstance(e, DatabaseError) else (
                f"the database refused ({type(e).__name__})")
            if message != self._trouble:
                self.report(message)
            self._trouble = message
            return _PAUSE.total_seconds()
        return min(max(left, 0), _NAP)

    def _job(self, name: str) -> None:
        try:
            self.report(alerts.run(self.db, self.config, now=self.clock()) if name == "alert"
                        else briefing.run(self.db, self.config, again=True))
        except Busy as e:
            self._paused[name] = self.clock() + _PAUSE
            self.report(str(e))

    def _run(self, waiting: list[Next]) -> None:
        assert self.config.company is not None
        for item in waiting:
            result = sync(self.db, self.config.connectors[item.connector],
                          Setting(self.config.company, self.config.dir), item.full)
            self.report(result)
            if not result.recorded:
                self._paused[item.connector] = self.clock() + _PAUSE
            self._to_load |= any(counts.changed for counts in result.counts.values())
        if self._to_load:
            self._load_after = self.clock() + RETRIES[0]
            loaded = load(self.db, self.config)
            self._load_after = None
            self._to_load = False
            self.report(loaded)


def _tries(conn: psycopg.Connection[Any], connector: str,
           full: bool = False) -> list[tuple[datetime, bool]]:
    """The latest runs. One that says it is running counts as failed: the lock says whether it
    really is."""
    return [(start, ok) for start, ok in conn.execute(
        "SELECT min(started_at), bool_and(status = 'ok') FROM audit.sync_runs "
        "WHERE connector = %s AND (full_sync OR NOT %s) GROUP BY run_id "
        "ORDER BY 1 DESC LIMIT %s", (connector, full, _TRIES))]
