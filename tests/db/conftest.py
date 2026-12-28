"""A scratch database for the tests, created and dropped here. The real one is never touched.

Without a configured database these tests are skipped, except in CI, where they must run.
"""

import dataclasses
import os
import uuid

import pytest
from psycopg import sql

from mela_company_desk.db.migrate import migrate
from mela_company_desk.db.settings import ROLES, DatabaseError, database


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
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        made.append(name)
        return dataclasses.replace(server, name=name, params={**server.params, "dbname": name})

    yield make
    with server.connect() as conn:
        for name in made:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="session")
def db(scratch):
    """A migrated database, shared by the tests of a run."""
    made = scratch()
    migrate(made)
    return made
