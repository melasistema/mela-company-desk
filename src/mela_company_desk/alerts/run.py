"""One run of the alert: what is new, what is still there after a while, and what is gone."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .. import i18n
from ..agent import calendar
from ..config.loader import Config
from ..config.notify import CHECKS, Event, Webhook
from ..config.schedules import AlertSchedule
from ..connectors.status import status
from ..db.settings import Database, DatabaseError
from ..tools.registry import Caller, Registry
from . import message, webhook
from .findings import Finding, Found, find

#: A nightly run is never at the very same second, so a reminder may be this much early.
_EARLY = timedelta(hours=12)
_BETWEEN = "\n\n————————\n\n"


class Busy(Exception):
    """Another run is still going."""


@dataclass(frozen=True)
class Message:
    #: As in notify.yaml: webhooks[0].
    to: str
    #: Empty: nothing was new.
    text: str = ""
    sent: bool = False
    #: Why it was not sent, or what could not be looked at.
    problems: tuple[str, ...] = ()
    #: What the roles of the webhook leave out.
    left_out: tuple[str, ...] = ()


@dataclass
class Report:
    messages: list[Message] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)

    @property
    def problems(self) -> list[str]:
        return [f"{one.to}: {problem}" for one in self.messages for problem in one.problems]


@dataclass(frozen=True)
class _Told:
    event: Event
    when: datetime


def run(db: Database, config: Config, send: bool = True,
        now: datetime | None = None) -> Report:
    """``send`` False: only shows what it would send, and keeps no record of a run."""
    if not send:
        with db.connect("audit_writer") as conn:
            return _Alert(db, config, conn, None, now or datetime.now(UTC)).run()
    with recorded(db, "alert") as (conn, id, done):
        report = _Alert(db, config, conn, id, now or datetime.now(UTC)).run()
        done(dict(report.counts), "; ".join(report.problems) or None)
        return report


@contextmanager
def recorded(db: Database, job: str) -> Iterator[tuple[psycopg.Connection, int, Any]]:
    """The row of a scheduled job in the audit, and the lock that keeps a second one away."""
    with db.connect("audit_writer") as conn:
        found = conn.execute("SELECT pg_try_advisory_lock(hashtext('mela job'), hashtext(%s))",
                             (job,)).fetchone()
        if found != (True,):
            raise Busy(f"another run of the {job} is still going")
        try:
            conn.execute("UPDATE audit.job_runs SET status = 'failed', finished_at = now(), "
                         "error = 'the run was interrupted' WHERE job = %s AND status = 'running'",
                         (job,))
            row = conn.execute("INSERT INTO audit.job_runs (job) VALUES (%s) RETURNING id",
                               (job,)).fetchone()
        except (psycopg.errors.UndefinedTable, psycopg.errors.InsufficientPrivilege):
            raise DatabaseError(
                f"{db} is not up to date; run: mela-company-desk db migrate") from None
        assert row is not None
        id: int = row[0]

        def done(counts: Mapping[str, Any], error: str | None) -> None:
            conn.execute(
                "UPDATE audit.job_runs SET status = %s, finished_at = now(), counts = %s, "
                "error = %s WHERE id = %s",
                ("failed" if error else "ok", Jsonb(counts), error and error[:1000], id))
        try:
            yield conn, id, done
        except BaseException as e:
            if not conn.broken:
                done({}, str(e) if isinstance(e, DatabaseError) else type(e).__name__)
            raise


class _Alert:
    def __init__(self, db: Database, config: Config, conn: psycopg.Connection,
                 run: int | None, now: datetime) -> None:
        assert config.company
        self.config, self.conn, self.id, self.now = config, conn, run, now
        self.company = config.company
        # Without a schedule somebody runs it by hand, and its usual limits hold.
        self.settings = (config.schedules and config.schedules.alert) or (
            AlertSchedule.model_validate({"when": "daily 06:30"}))
        self.registry = Registry(config, db)
        self.today: date = calendar.today(config.company)
        self.data = status(db, [c for c in config.connectors.values() if c.enabled],
                           config.company.timezone, config.zone)
        self.found: dict[tuple[frozenset[str], str, Event], Found] = {}
        self.report = Report()

    def run(self) -> Report:
        hooks = self.config.notify.webhooks if self.config.notify else []
        for i, hook in enumerate(hooks):
            self.report.messages.append(self.one(f"webhooks[{i}]", hook))
        return self.report

    def one(self, to: str, hook: Webhook) -> Message:
        try:
            name = webhook.name(hook)
        except webhook.NotSent as e:
            if self.id is not None:
                return Message(to, problems=(str(e),))
            name = ""  # to show what it would send, the address is not needed
        languages = hook.languages or [self.company.languages[0]]
        roles = frozenset(hook.roles)
        checked = [self.check(roles, languages[0], event) for event in hook.events]
        problems = [f"{found.event}: {found.error}" for found in checked
                    if found.error and not found.not_there]
        left_out = tuple(f"{found.event}: its roles may not use {CHECKS[found.event]}"
                         for found in checked if found.not_there)

        told = self.told(name)
        news = [(finding, finding.name in told) for found in checked for finding in found.findings
                if self.is_due(finding, told)]
        gone = self.gone(checked, told)
        if not news and not gone:
            return Message(to, problems=tuple(problems), left_out=left_out)

        text = _BETWEEN.join(self.write(roles, language, hook.events, news, gone)
                             for language in languages)
        if self.id is None:
            return Message(to, text, False, tuple(problems), left_out)
        try:
            webhook.post(hook, text)
        except webhook.NotSent as e:
            return Message(to, text, False, (*problems, str(e)), left_out)
        self.keep(name, news, gone)
        return Message(to, text, True, tuple(problems), left_out)

    def check(self, roles: frozenset[str], language: str, event: Event) -> Found:
        key = roles, language, event
        if key not in self.found:
            self.found[key] = find(
                self.registry, Caller("alert", roles, language), event, self.today,
                min(self.settings.knowledge_days, 365))
        return self.found[key]

    def is_due(self, finding: Finding, told: Mapping[str, _Told]) -> bool:
        before = told.get(finding.name)
        if before is None:
            return not finding.old
        return self.now - before.when >= timedelta(days=self.settings.remind_days) - _EARLY

    def gone(self, checked: Sequence[Found], told: Mapping[str, _Told]) -> dict[str, Event]:
        """What was sent and is no longer found. After a load that failed, or a check that did
        not show everything, nobody knows."""
        if self.data["load"]["status"] == "failed":
            return {}
        sure = {found.event for found in checked if found.complete}
        there = {finding.name for found in checked for finding in found.findings}
        return {name: before.event for name, before in told.items()
                if before.event in sure and name not in there}

    def write(self, roles: frozenset[str], language: str, events: Sequence[Event],
              news: Sequence[tuple[Finding, bool]], gone: Mapping[str, Event]) -> str:
        # The same findings, in the words of this language.
        said = {finding.name: finding for event in events
                for finding in self.check(roles, language, event).findings}
        kinds: Counter[Event] = Counter(gone.values())
        old = [i18n.t(language, "alert.stale", source=source["name"],
                      time=f"{source['synced_at']:%Y-%m-%d %H:%M}")
               for source in self.data["sources"] if source["stale"]]
        return message.text(
            language, self.company.name, self.today.isoformat(),
            [(said.get(finding.name, finding), again) for finding, again in news], kinds, old)

    # -- what was sent before -------------------------------------------------

    def told(self, name: str) -> dict[str, _Told]:
        return {finding: _Told(event, when) for finding, event, what, when in self.conn.execute(
            "SELECT DISTINCT ON (finding) finding, event, what, created_at FROM audit.notices "
            "WHERE webhook = %s ORDER BY finding, id DESC", (name,)) if what != "gone"}

    def keep(self, name: str, news: Sequence[tuple[Finding, bool]],
             gone: Mapping[str, Event]) -> None:
        rows = [(finding.event, finding.name, "reminder" if again else "new")
                for finding, again in news]
        rows += [(event, finding, "gone") for finding, event in gone.items()]
        with self.conn.cursor() as cur, self.conn.transaction():
            cur.executemany(
                "INSERT INTO audit.notices (run_id, webhook, event, finding, what, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [(self.id, name, *row, self.now) for row in rows])
        self.report.counts.update(what for _, _, what in rows)
