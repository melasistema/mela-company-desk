"""Migrations on a real database."""

import dataclasses
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import EXAMPLE
from psycopg.conninfo import make_conninfo

from mela_company_desk.cli import main
from mela_company_desk.db.canonical import ENTITIES, SQL_TYPES, column
from mela_company_desk.db.migrate import Migration, _apply, migrate, migrations
from mela_company_desk.db.settings import ROLES, DatabaseError

ALL = [m.name for m in migrations()]
OWN = {"id", "source", "source_id", "created_at", "updated_at"}


def test_the_command_twice(scratch, monkeypatch, capsys):
    db = scratch()
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**db.params))
    monkeypatch.setenv("MELA_CONFIG_DIR", str(EXAMPLE))
    assert main(["db", "migrate"]) == 0
    first = capsys.readouterr()
    views = ["core.v_supplier_spend", "core.v_customer_revenue", "core.v_open_invoices",
             "core.v_companies", "core.v_orders"]
    assert [line.split()[1] for line in first.out.splitlines()[:-1]] == [*ALL, *views]
    assert first.err == ""  # no declared tool that will not work
    assert main(["db", "migrate"]) == 0
    second = capsys.readouterr()
    assert second.out == f"{db}: up to date\n"
    for secret in (db.params["password"], *db.passwords.values()):
        assert secret not in first.out + first.err + second.out + second.err


def test_two_runs_at_once(scratch):
    db = scratch()
    with ThreadPoolExecutor(2) as pool:
        runs = [f.result() for f in [pool.submit(migrate, db) for _ in range(2)]]
    assert sorted(len(r.applied) for r in runs) == [0, len(ALL)]


def test_an_edited_migration_is_refused(db):
    files = migrations()
    files[0] = Migration(files[0].name, files[0].sql + b"-- edited")
    with pytest.raises(DatabaseError, match=f"{ALL[0]} was edited after it was applied"):
        migrate(db, files)


def test_a_database_from_a_newer_version_is_refused(db):
    with pytest.raises(DatabaseError, match="set up by a newer version"):
        migrate(db, migrations()[:-1])


def test_a_failing_migration_leaves_nothing_behind(db):
    broken = Migration("0099_x.sql", b"CREATE TABLE core.half (id int); SELECT 1 / 0;")
    with pytest.raises(DatabaseError, match="0099_x.sql failed and was undone: division by zero"):
        migrate(db, [*migrations(), broken])
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass('core.half')").fetchone() == (None,)
    assert migrate(db).applied == []


def test_a_role_without_a_password_is_named_and_kept_as_it_is(db):
    fewer = {r: p for r, p in db.passwords.items() if r != "doc_writer"}
    assert migrate(dataclasses.replace(db, passwords=fewer)).without_password == ["doc_writer"]
    db.connect("doc_writer").close()  # the password it had still works


def test_no_role_but_the_owner_has_special_rights(db):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s) AND NOT "
            "(rolsuper OR rolcreatedb OR rolcreaterole OR rolbypassrls OR rolreplication)",
            (list(ROLES),)).fetchall()
    assert {r for (r,) in rows} == set(ROLES)


@pytest.mark.parametrize("entity", ENTITIES)
def test_the_tables_match_the_canonical_model(db, entity):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT attname, format_type(atttypid, atttypmod), attnotnull FROM pg_attribute "
            "WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped",
            (f"core.{entity}",)).fetchall()
        checks = " ".join(d for (d,) in conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = %s::regclass", (f"core.{entity}",)))
    found = {name: (kind, required) for name, kind, required in rows if name not in OWN}
    assert found == {column(name, f): (SQL_TYPES[f.type], f.required)
                     for name, f in ENTITIES[entity].items()}
    for name, f in ENTITIES[entity].items():
        assert all(f"'{choice}'" in checks for choice in f.choices)
        if f.entity:
            assert f"FOREIGN KEY ({name}_id) REFERENCES core.{f.entity}(id)" in checks


def test_invoices_that_were_there_before_0004_keep_their_source(scratch):
    db = scratch()
    with db.connect() as conn:
        _apply(conn, migrations()[:3])
        conn.execute("INSERT INTO core.companies (name) VALUES ('Test Supply S.r.l.')")
        conn.execute(
            "INSERT INTO core.invoices (source, source_id, company_id, direction, doc_type, "
            "number, invoice_date, net, vat, gross, currency) SELECT 'demo', 'F1', id, "
            "'received', 'invoice', '1', '2026-01-01', 1, 0, 1, 'EUR' FROM core.companies")
        assert migrate(db).applied == ALL[3:]
        assert conn.execute("SELECT source, source_id FROM core.invoice_source_ids "
                            "JOIN core.invoices USING (source, source_id) "
                            "WHERE invoice_id = id").fetchall() == [("demo", "F1")]
