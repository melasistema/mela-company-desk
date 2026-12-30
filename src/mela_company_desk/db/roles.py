"""The database roles: what each part of the software may do.

Applied on every migration run, so that a changed password takes effect. The grants are the
guarantee. The read-only default and the timeouts are a second barrier: a session can change
them, but not its grants.
"""

from __future__ import annotations

import psycopg
from psycopg import sql

from ..metrics.views import current
from .settings import ROLES, Database

#: What a tool declared in config runs as: tool_reader switches to it. It has no login, and may
#: read the metric views and nothing else.
VIEW_READER = "view_reader"

_GRANTS = """
REVOKE ALL ON DATABASE {database} FROM PUBLIC;
GRANT CONNECT ON DATABASE {database}
    TO staging_writer, core_writer, tool_reader, audit_writer, doc_writer, doc_reader;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Connectors: their own tables in staging, and past runs, to know where to continue.
GRANT USAGE, CREATE ON SCHEMA staging TO staging_writer;
GRANT USAGE ON SCHEMA audit TO staging_writer;
GRANT SELECT ON audit.sync_runs TO staging_writer;

-- Identity resolution and the loader: from staging into core.
GRANT USAGE ON SCHEMA staging, core TO core_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA staging TO core_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE staging_writer IN SCHEMA staging
    GRANT SELECT ON TABLES TO core_writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA core TO core_writer;
ALTER DEFAULT PRIVILEGES IN SCHEMA core
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO core_writer;
-- What a person decided is only added to. No sync could bring it back.
REVOKE UPDATE, DELETE ON core.match_decisions FROM core_writer;
-- For the names it compares while loading.
GRANT TEMPORARY ON DATABASE {database} TO core_writer;

-- Tools.
GRANT USAGE ON SCHEMA core TO tool_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA core TO tool_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA core GRANT SELECT ON TABLES TO tool_reader;
GRANT USAGE ON SCHEMA core TO view_reader;
GRANT view_reader TO tool_reader;
ALTER ROLE tool_reader SET default_transaction_read_only = on;
ALTER ROLE tool_reader SET statement_timeout = '5s';
ALTER ROLE tool_reader SET idle_in_transaction_session_timeout = '10s';

-- The audit: append. A run is also completed; a trigger keeps finished ones as they are. When
-- a run ended, and whether it worked, can be read, to say how fresh the data is.
GRANT USAGE ON SCHEMA audit TO audit_writer;
GRANT INSERT ON audit.tool_calls, audit.questions, audit.sync_runs, audit.load_runs TO audit_writer;
GRANT SELECT (id, connector, status, finished_at),
      UPDATE (finished_at, status, rows_read, rows_changed, rows_rejected, watermark, error)
    ON audit.sync_runs TO audit_writer;
GRANT SELECT (id, status, started_at, finished_at),
      UPDATE (finished_at, status, counts, problems, error)
    ON audit.load_runs TO audit_writer;

GRANT INSERT, SELECT (id, status, started_at, finished_at),
      UPDATE (finished_at, status, counts, problems, error)
    ON audit.scan_runs TO audit_writer;

-- The scheduled jobs: when they ran, and what was sent, so that nothing is sent twice.
GRANT INSERT, SELECT (id, job, status, started_at, finished_at),
      UPDATE (finished_at, status, counts, error)
    ON audit.job_runs TO audit_writer;
GRANT INSERT, SELECT ON audit.notices TO audit_writer;

-- What people said about the findings of the checks. It is only added to.
GRANT USAGE ON SCHEMA reports TO core_writer, tool_reader;
GRANT SELECT, INSERT ON reports.decisions TO core_writer;
GRANT SELECT ON reports.decisions TO tool_reader;
-- The briefings that were written. Who may read one is in the query, by the tools it is made of.
GRANT SELECT, INSERT ON reports.briefings TO core_writer;
GRANT SELECT ON reports.briefings TO tool_reader;

-- Documents. The indexer writes them and the document tools read them. Of the data both see only
-- which companies there are: to find them in a text, and to name them.
GRANT USAGE ON SCHEMA docs, core TO doc_writer, doc_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA docs TO doc_writer;
GRANT SELECT ON ALL TABLES IN SCHEMA docs TO doc_reader;
GRANT SELECT (id, name, vat_id, tax_id) ON core.companies TO doc_writer;
GRANT SELECT (id, name) ON core.companies TO doc_reader;
ALTER ROLE doc_writer SET statement_timeout = '60s';
ALTER ROLE doc_reader SET default_transaction_read_only = on;
ALTER ROLE doc_reader SET statement_timeout = '5s';
ALTER ROLE doc_reader SET idle_in_transaction_session_timeout = '10s';
"""


def apply_roles(conn: psycopg.Connection, db: Database) -> list[str]:
    """Creates and updates the roles. Returns those with no password in the environment."""
    with conn.transaction():
        existing = {name for (name,) in conn.execute("SELECT rolname FROM pg_roles")}
        for role in ROLES:
            if role not in existing:
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
            if password := db.passwords.get(role):
                # Hashed here, so that the password itself never reaches the server's log.
                hashed = conn.pgconn.encrypt_password(
                    password.encode(), role.encode(), b"scram-sha-256").decode()
                conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(hashed)))
        if VIEW_READER not in existing:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(VIEW_READER)))
        # A superuser can set another role's default privileges; an ordinary owner, as on a
        # managed server, has to be a member of it.
        member = conn.execute(
            "SELECT pg_has_role(current_user, 'staging_writer', 'USAGE')").fetchone()
        if member != (True,):
            conn.execute("GRANT staging_writer TO CURRENT_USER")
        conn.execute(sql.SQL(_GRANTS).format(database=sql.Identifier(db.name)))
        for name in current(conn):
            conn.execute(sql.SQL("GRANT SELECT ON core.{} TO {}").format(
                sql.Identifier(name), sql.Identifier(VIEW_READER)))
    return [role for role in ROLES if role not in db.passwords]
