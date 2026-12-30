"""One run: the facts, the text, the row in the database, and the chats that want it."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import psycopg

from .. import i18n
from ..agent import calendar
from ..alerts import webhook
from ..config.loader import Config
from ..config.notify import Webhook
from ..connectors.status import status
from ..db.settings import Database, DatabaseError
from ..jobs import recorded
from ..providers import Provider, ProviderError, provider
from ..tools.registry import Caller, Registry, as_json
from . import actions, facts, summary, template


@dataclass(frozen=True)
class Edition:
    """The briefing in one language."""

    language: str
    tools: tuple[str, ...]
    content: Mapping[str, Any]
    #: Who wrote the summary. None: the fixed text.
    model: str | None = None
    #: Why the text of the model was not used.
    why: str = ""
    corrected: bool = False


@dataclass
class Report:
    as_of: date
    company: str
    editions: list[Edition] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    #: What the roles of a webhook do not allow.
    left_out: list[str] = field(default_factory=list)
    #: The webhooks that did not get it. They get it at the next try.
    problems: list[str] = field(default_factory=list)

    def text(self, edition: Edition) -> str:
        return template.message(edition.content, self.company, self.as_of.isoformat(),
                                edition.language)


def run(db: Database, config: Config, *, keep: bool = True, use_model: bool = True,
        languages: Sequence[str] = (), again: bool = False,
        progress: Callable[[str], None] = lambda step: None) -> Report:
    """``keep`` False: only writes it, and neither stores nor sends it. ``again``: if today's was
    written and could not be sent, it is only sent. ``progress`` is told each step of a model."""
    job = _Briefing(db, config, use_model, languages, progress)
    if not keep:
        job.write()
        return job.report
    with recorded(db, "briefing") as (conn, id, done):
        written = _unsent(db, conn, id, job.report.as_of) if again else None
        if written:
            edition, job.report.editions = written
        else:
            job.write()
            edition = id
            _store(db, id, job.report)
        job.send(conn, id, edition)
        done(dict(job.report.counts), "; ".join(job.report.problems) or None)
    return job.report


class _Briefing:
    def __init__(self, db: Database, config: Config, use_model: bool,
                 languages: Sequence[str], progress: Callable[[str], None]) -> None:
        assert config.company
        self.db, self.config, self.company = db, config, config.company
        self.progress = progress
        settings = config.schedules.briefing if config.schedules else None
        self.languages = languages or (settings and settings.languages) or self.company.languages
        self.provider = settings.provider if settings and use_model else None
        self.registry = Registry(config, db)
        self.report = Report(calendar.today(self.company), self.company.name)

    # -- writing it -----------------------------------------------------------

    def write(self) -> None:
        model, trouble = self.model()
        data = status(self.db, [c for c in self.config.connectors.values() if c.enabled],
                      self.company.timezone, self.config.zone)
        for language in self.languages:
            self.report.editions.append(self.edition(language, model, trouble, data))
            self.report.counts["languages"] += 1

    def model(self) -> tuple[Provider | None, str]:
        """None and no trouble: this company wants no model here."""
        if self.provider is None or self.config.llm is None:
            return None, ""
        try:
            return provider(self.config.llm, self.provider), ""
        except ProviderError as e:
            return None, str(e)

    def edition(self, language: str, model: Provider | None, trouble: str,
                data: Mapping[str, Any]) -> Edition:
        caller = Caller("briefing", None, language)
        sections = facts.collect(self.registry, caller)
        texts = {section.name: template.paragraph(section, language) for section in sections}
        to_do, more = actions.build(sections, language, self.company.currency)
        wrote = None
        if model:
            place = f"{len(self.report.editions) + 1} of {len(self.languages)}"
            wrote = summary.write(model, sections, texts, self.company.name, self.report.as_of,
                                  caller, self.db,
                                  lambda step: self.progress(f"{language} ({place}): {step}"))
            trouble = wrote.why
        used = wrote if wrote and wrote.texts else None
        if used and used.texts:
            texts = used.texts
            self.report.counts["corrected" if used.corrected else "at_once"] += 1
        elif trouble:
            self.report.counts["fixed_text"] += 1
        notes = [i18n.t(language, "briefing.rejected")] if trouble else []
        content = {
            "figures": facts.figures(sections),
            "sections": [{
                "name": section.name, "title": template.title(section, language),
                "text": texts[section.name], "table": section.table,
                "notes": section.notes}
                for section in sections],
            "actions": to_do, "more": more, "notes": [*notes, *_age(data, language)]}
        return Edition(language, tuple(section.tool for section in sections), content,
                       used.model if used else None, trouble, bool(used and used.corrected))

    # -- sending it -----------------------------------------------------------

    def send(self, conn: psycopg.Connection, id: int, edition: int) -> None:
        """``edition``: the run that wrote it. Each webhook gets it once."""
        hooks = self.config.notify.webhooks if self.config.notify else []
        for i, hook in enumerate(hooks):
            if "briefing" not in hook.events:
                continue
            may = {tool.name for tool in self.registry.tools(frozenset(hook.roles))}
            if missing := sorted({*self.report.editions[0].tools} - may):
                self.report.left_out.append(
                    f"webhooks[{i}]: its roles may not use {', '.join(missing)}")
                continue
            try:
                name, finding = webhook.name(hook), f"briefing:{edition}"
                if conn.execute("SELECT FROM audit.notices WHERE webhook = %s AND finding = %s",
                                (name, finding)).fetchone() is not None:
                    continue
                webhook.post(hook, self.text(hook))
            except webhook.NotSent as e:
                self.report.problems.append(f"webhooks[{i}]: {e}")
                continue
            conn.execute("INSERT INTO audit.notices (run_id, webhook, event, finding, what) "
                         "VALUES (%s, %s, 'briefing', %s, 'new')", (id, name, finding))
            self.report.counts["sent"] += 1

    def text(self, hook: Webhook) -> str:
        """In the languages of the webhook, of those it was written in."""
        wanted = hook.languages or [self.company.languages[0]]
        found = [e for e in self.report.editions if e.language in wanted]
        return "\n\n————————\n\n".join(
            map(self.report.text, found or self.report.editions[:1]))


def _age(data: Mapping[str, Any], language: str) -> list[str]:
    """Said only of a source that is behind."""
    found = []
    for source in data["sources"]:
        if source["status"] == "failed":
            found.append(i18n.t(language, "briefing.failed_source", source=source["name"]))
        elif source["stale"]:
            found.append(i18n.t(language, "alert.stale", source=source["name"],
                                time=f"{source['synced_at']:%Y-%m-%d %H:%M}"))
    return found


def _store(db: Database, id: int, report: Report) -> None:
    try:
        with db.connect("core_writer") as conn, conn.transaction():
            for one in report.editions:
                conn.execute(
                    "INSERT INTO reports.briefings (run_id, as_of, language, tools, model, "
                    "content) VALUES (%s, %s, %s, %s, %s, %s::jsonb)",
                    (id, report.as_of, one.language, list(one.tools), one.model,
                     as_json(one.content)))
    except (psycopg.errors.UndefinedTable, psycopg.errors.InsufficientPrivilege):
        raise DatabaseError(f"{db} is not up to date; run: mela-company-desk db migrate") from None


def _unsent(db: Database, conn: psycopg.Connection, id: int,
            today: date) -> tuple[int, list[Edition]] | None:
    """Today's, if the last run could not send it to everybody."""
    last = conn.execute("SELECT status FROM audit.job_runs WHERE job = 'briefing' AND id < %s "
                        "ORDER BY id DESC LIMIT 1", (id,)).fetchone()
    if last != ("failed",):
        return None
    with db.connect("tool_reader") as reader:
        rows = reader.execute(
            "SELECT run_id, language, tools, model, content::text FROM reports.briefings "
            "WHERE run_id = (SELECT max(run_id) FROM reports.briefings WHERE as_of = %s) "
            "ORDER BY id", (today,)).fetchall()
    return (rows[0][0], [Edition(language, tuple(tools), json.loads(content), model)
                         for _, language, tools, model, content in rows]) if rows else None
