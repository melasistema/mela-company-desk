"""Where a person says that a finding of the checks is fine."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from ..config.loader import Config
from ..db.settings import Database, DatabaseError
from ..tools.registry import Caller, Registry

_ALL = (("invoice_checks", {"months_back": 12, "limit": 200}), ("company_checks", {"limit": 200}))


@dataclass(frozen=True)
class Checked:
    finding: str
    by: str | None
    when: datetime


def open_findings(db: Database, config: Config, language: str) -> list[dict[str, Any]]:
    """Whatever the checks find now, for somebody at the command line of the server."""
    registry, found = Registry(config, db), []
    for tool, arguments in _ALL:
        outcome = registry.call(Caller("cli", None, language), tool, arguments)
        if not outcome.ok and outcome.code != "missing":
            raise DatabaseError(f"{tool}: {outcome.reason}")
        found += json.loads(outcome.content).get("findings", [])
    return found


def checked(db: Database) -> list[Checked]:
    with db.connect("core_writer") as conn:
        return [Checked(*row) for row in conn.execute(
            "SELECT finding, decided_by, decided_at FROM (SELECT DISTINCT ON (finding) * "
            "FROM reports.decisions ORDER BY finding, id DESC) d WHERE fine ORDER BY decided_at")]


def decide(db: Database, known: Sequence[str], findings: Sequence[str], fine: bool,
           by: str | None) -> None:
    """All of them or none. ``known``: what can be decided about."""
    if missing := [name for name in findings if name not in known]:
        raise DatabaseError(f"there is no {', '.join(missing)}; nothing was changed. "
                            "See: mela-company-desk alert list")
    try:
        with db.connect("core_writer") as conn, conn.transaction(), conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO reports.decisions (finding, fine, decided_by) VALUES (%s, %s, %s)",
                [(name, fine, by) for name in dict.fromkeys(findings)])
    except psycopg.Error as e:
        raise DatabaseError(f"nothing was changed: {e.diag.message_primary}") from None
