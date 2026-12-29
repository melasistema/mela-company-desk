"""Every role logs in and is tried on what it may do, and on what it may not."""

import psycopg
import pytest
from conftest import EXAMPLE
from psycopg.errors import InsufficientPrivilege, QueryCanceled, ReadOnlySqlTransaction

from mela_company_desk.config import inspect
from mela_company_desk.db.migrate import migrate
from mela_company_desk.metrics.views import definitions

RUN = "INSERT INTO audit.sync_runs (run_id, connector, entity, full_sync) " \
      "VALUES ('r', 'erp', 'x', true)"
QUESTION = "INSERT INTO audit.questions (request_id, provider, model, steps, stop, tokens_in, " \
           "tokens_out, duration_ms, checked, corrected, flagged) " \
           "VALUES ('r', 'p', 'm', 1, 'answered', 1, 1, 1, 1, 0, 0)"
CALL = "INSERT INTO audit.tool_calls (request_id, tool_name, arguments, ok, duration_ms) " \
       "VALUES ('q', 't', '{}', true, 1)"
COMPANY = "INSERT INTO core.companies (name) VALUES ('Role Test')"


@pytest.fixture(scope="module", autouse=True)
def rows(db):
    """Something in every schema, so that a refusal is about rights and not a missing table."""
    with db.connect("staging_writer") as conn:
        conn.execute("CREATE TABLE staging.erp_companies (source_id text, name text)")
        conn.execute("INSERT INTO staging.erp_companies VALUES ('1', 'Role Test')")
    with db.connect() as conn:
        conn.execute("CREATE TABLE docs.sample (id int)")


@pytest.mark.parametrize(("role", "statement"), [
    ("staging_writer", "UPDATE staging.erp_companies SET name = 'x'"),
    ("staging_writer", "SELECT watermark FROM audit.sync_runs"),
    ("core_writer", "SELECT * FROM staging.erp_companies"),
    ("core_writer", COMPANY),
    ("core_writer", "DELETE FROM core.payments"),
    ("tool_reader", "SELECT * FROM core.companies"),
    ("audit_writer", CALL),
    ("audit_writer", QUESTION),
    ("audit_writer", RUN),
    ("audit_writer", "SELECT connector, status, finished_at FROM audit.sync_runs"),
    ("audit_writer", "SELECT status, finished_at FROM audit.load_runs"),
    ("audit_writer", "INSERT INTO audit.job_runs (job) VALUES ('alert')"),
    ("audit_writer", "SELECT finding, what FROM audit.notices"),
    ("core_writer", "INSERT INTO reports.decisions (finding, fine) VALUES ('iban:1-2', false)"),
    ("tool_reader", "SELECT * FROM reports.decisions"),
    ("tool_reader", "SELECT * FROM reports.briefings"),
])
def test_may(db, role, statement):
    with db.connect(role) as conn:
        conn.execute(statement)


@pytest.mark.parametrize(("role", "statement"), [
    ("staging_writer", "SELECT * FROM core.companies"),
    ("staging_writer", COMPANY),
    ("staging_writer", "SELECT * FROM audit.tool_calls"),
    ("staging_writer", RUN),
    ("staging_writer", "SELECT * FROM docs.sample"),
    ("core_writer", "UPDATE staging.erp_companies SET name = 'x'"),
    ("core_writer", "DROP TABLE core.payments"),
    ("core_writer", "CREATE TABLE core.mine (id int)"),
    ("core_writer", "SELECT * FROM audit.tool_calls"),
    ("tool_reader", "SELECT * FROM staging.erp_companies"),
    ("tool_reader", "SELECT * FROM docs.sample"),
    ("tool_reader", "SELECT * FROM audit.tool_calls"),
    ("tool_reader", "SELECT * FROM public.schema_migrations"),
    ("audit_writer", "SELECT arguments FROM audit.tool_calls"),
    ("audit_writer", "UPDATE audit.tool_calls SET ok = false"),
    ("audit_writer", "DELETE FROM audit.tool_calls"),
    ("audit_writer", "SELECT * FROM audit.questions"),
    ("tool_reader", "SELECT * FROM audit.questions"),
    ("audit_writer", "SELECT error FROM audit.sync_runs"),
    ("audit_writer", "SELECT problems FROM audit.load_runs"),
    ("audit_writer", "DELETE FROM audit.sync_runs"),
    ("audit_writer", "UPDATE audit.sync_runs SET connector = 'other'"),
    ("audit_writer", "SELECT * FROM core.companies"),
    ("doc_reader", "SELECT * FROM core.invoices"),
    # What was sent, and what people said, is only added to.
    ("audit_writer", "DELETE FROM audit.notices"),
    ("audit_writer", "UPDATE audit.notices SET what = 'gone'"),
    ("audit_writer", "SELECT error FROM audit.job_runs"),
    ("core_writer", "DELETE FROM reports.decisions"),
    ("core_writer", "UPDATE reports.decisions SET fine = true"),
    ("tool_reader", "SELECT * FROM audit.notices"),
    ("doc_writer", COMPANY),
])
def test_may_not(db, role, statement):
    with db.connect(role) as conn, pytest.raises(InsufficientPrivilege):
        conn.execute(statement)


@pytest.mark.parametrize("statement", [
    COMPANY,
    "UPDATE core.companies SET name = 'x'",
    "TRUNCATE core.payments",
    "INSERT INTO reports.decisions (finding, fine) VALUES ('iban:1-2', true)",
    "CREATE TABLE core.mine (id int)",
    "CREATE TABLE public.mine (id int)",
    "CREATE TEMP TABLE mine (id int)",
])
def test_a_tool_cannot_write_even_with_read_only_turned_off(db, statement):
    with db.connect("tool_reader") as conn:
        with pytest.raises((ReadOnlySqlTransaction, InsufficientPrivilege)):
            conn.execute(statement)
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(InsufficientPrivilege):
            conn.execute(statement)


def test_a_slow_tool_query_is_stopped(db):
    with db.connect("tool_reader") as conn:
        assert conn.execute("SHOW statement_timeout").fetchone() == ("5s",)
        assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        conn.execute("SET statement_timeout = '50ms'")
        with pytest.raises(QueryCanceled):
            conn.execute("SELECT pg_sleep(2)")


def test_later_tables_and_views_get_the_same_grants(db):
    with db.connect() as conn:
        conn.execute("CREATE VIEW core.v_later AS SELECT name FROM core.companies")
    with db.connect("tool_reader") as conn:
        conn.execute("SELECT * FROM core.v_later")


def test_a_sync_run_is_completed_once(db):
    with db.connect("audit_writer") as conn:
        (run,) = conn.execute(f"{RUN} RETURNING id").fetchone()
        finish = ("UPDATE audit.sync_runs SET status = %s, finished_at = now(), rows_read = 3 "
                  "WHERE id = %s")
        assert conn.execute(finish, ("ok", run)).rowcount == 1
        with pytest.raises(psycopg.errors.RaiseException, match="cannot be changed"):
            conn.execute(finish, ("failed", run))


def test_what_declared_tools_run_as_reads_the_views_and_nothing_else(db):
    with db.connect() as conn:
        assert conn.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'view_reader'"
                            ).fetchone() == (False,)
    migrate(db, views=definitions(load_metrics()))
    with db.connect("tool_reader") as conn:
        conn.execute("SET ROLE view_reader")
        conn.execute("SELECT * FROM core.v_supplier_spend")
        conn.execute("SELECT * FROM core.v_open_invoices")
        for table in ("core.invoices", "core.companies", "staging.erp_companies",
                      "audit.tool_calls", "docs.sample"):
            with pytest.raises(InsufficientPrivilege):
                conn.execute(f"SELECT * FROM {table}")


def load_metrics():
    return inspect(EXAMPLE, offline=True)[0].metrics
