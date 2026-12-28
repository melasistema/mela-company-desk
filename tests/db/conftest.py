"""A scratch database for the tests, created and dropped here. The real one is never touched.

Without a configured database these tests are skipped, except in CI, where they must run.
"""

import dataclasses
import json
import os
import shutil
import uuid
from datetime import date
from pathlib import Path

import pytest
from psycopg import sql as compose
from psycopg.conninfo import make_conninfo

from mela_company_desk.cli import main
from mela_company_desk.config import inspect
from mela_company_desk.db.migrate import migrate
from mela_company_desk.db.settings import ROLES, DatabaseError, database
from mela_company_desk.demo.files import write
from mela_company_desk.demo.load import seed
from mela_company_desk.metrics.views import definitions
from mela_company_desk.tools.registry import Caller, Registry

EXAMPLE = Path(__file__).parents[2] / "config.example"
DAY = date(2026, 12, 28)
ALL = Caller("test", None)


@pytest.fixture(scope="session")
def server():
    try:
        db = database()
    except DatabaseError as e:
        if os.environ.get("CI"):
            pytest.fail(str(e))
        pytest.skip(str(e))
    missing = [ROLES[role] for role in ROLES if role not in db.passwords]
    assert not missing, f"the tests log in as every role; set {', '.join(missing)}"
    return db


@pytest.fixture(scope="session")
def scratch(server):
    """Makes empty databases, and drops them at the end."""
    made = []

    def make():
        name = f"mela_test_{uuid.uuid4().hex[:12]}"
        with server.connect() as conn:
            conn.execute(compose.SQL("CREATE DATABASE {}").format(compose.Identifier(name)))
        made.append(name)
        return dataclasses.replace(server, name=name, params={**server.params, "dbname": name})

    yield make
    with server.connect() as conn:
        for name in made:
            conn.execute(compose.SQL("DROP DATABASE {} WITH (FORCE)").format(
                compose.Identifier(name)))


@pytest.fixture(scope="session")
def db(scratch):
    """A migrated database, shared by the tests of a run."""
    made = scratch()
    migrate(made)
    return made


@pytest.fixture(scope="session")
def config():
    return inspect(EXAMPLE, offline=True)[0]


@pytest.fixture(scope="session")
def today(server):
    with server.connect() as conn:
        return conn.execute("SELECT (now() AT TIME ZONE 'Europe/Rome')::date").fetchone()[0]


@pytest.fixture(scope="session")
def demo(scratch, config, today):
    """The demo company, up to today. No test changes it."""
    db = scratch()
    migrate(db, views=definitions(config.metrics))
    seed(db, today)
    return db


@pytest.fixture
def own(scratch, config, today):
    """One that a test may change."""
    db = scratch()
    migrate(db, views=definitions(config.metrics))
    seed(db, today)
    return db


def asker(db, config, caller=ALL):
    registry = Registry(config, db)

    def ask(tool, ok=True, **args):
        outcome = registry.call(caller, tool, args)
        assert outcome.ok == ok, (outcome.content, outcome.reason)
        return json.loads(outcome.content) if ok else json.loads(outcome.content)["error"]
    return ask


def sql(db, query, *params):
    with db.connect() as conn:
        conn.execute("SET TIME ZONE 'Europe/Rome'")
        return conn.execute(query, params).fetchall()


def ids(db):
    return {code: id for code, id in sql(
        db, "SELECT source_id, company_id FROM core.company_source_ids "
            "WHERE entity = 'companies'")}


class Env:
    def __init__(self, db, root, capsys):
        self.db, self.root, self.capsys = db, root, capsys

    def sync(self, *args, code=0):
        return self.run("sync", *(args or ["--all"]), "--dir", str(self.root), code=code)

    def identity(self, action, *args, code=0):
        where = [] if action == "review" else ["--dir", str(self.root)]
        return self.run("identity", action, *map(str, args), *where, code=code)

    def run(self, *args, code=0):
        self.capsys.readouterr()
        found = main(args)
        out = self.capsys.readouterr()
        assert found == code, out
        return out

    def rows(self, query, role="staging_writer"):
        with self.db.connect(role) as conn:
            return conn.execute(query).fetchall()

    def state(self):
        """Everything in staging, except which run it was."""
        tables = [t for (t,) in self.rows(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'staging' ORDER BY 1")]
        return {t: sorted(map(str, self.rows(f"SELECT * FROM staging.{t}"))) for t in tables}

    def last(self, connector="erp"):
        """entity → (status, read, changed, rejected, error) of the latest run."""
        return {entity: tuple(rest) for entity, *rest in self.rows(
            "SELECT entity, status, rows_read, rows_changed, rows_rejected, error "
            "FROM audit.sync_runs WHERE run_id = (SELECT run_id FROM audit.sync_runs "
            f"WHERE connector = '{connector}' ORDER BY id DESC LIMIT 1)")}

    def edit(self, file, old, new, count=1):
        path = self.root / "data" / file
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new, count))


@pytest.fixture
def env(scratch, tmp_path, monkeypatch, capsys):
    db = scratch()
    migrate(db)
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**db.params))
    # Another part of the config needs these, and sync does not.
    for name in ("LOCAL_LLM_KEY", "ANTHROPIC_API_KEY", "ALERT_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    # Files a developer has generated in the example have other dates.
    shutil.copytree(EXAMPLE, tmp_path / "config", ignore=shutil.ignore_patterns("data"))
    write(tmp_path / "config/data", DAY)
    return Env(db, tmp_path / "config", capsys)
