"""Where the database is, the migration files, and the canonical description."""

from pathlib import Path
from typing import get_args

import pytest

from mela_company_desk.cli import main
from mela_company_desk.config.base import Entity
from mela_company_desk.db.canonical import ENTITIES
from mela_company_desk.db.migrate import migrations
from mela_company_desk.db.settings import DatabaseError, database


def test_the_url_wins_over_the_variables():
    db = database({"DATABASE_URL": "postgresql://me:p%40ss@db.example:5433/books",
                   "POSTGRES_PASSWORD": "other"})
    assert (db.host, db.port, db.name, db.owner) == ("db.example", "5433", "books", "me")
    assert db.params["password"] == "p@ss"
    assert "p@ss" not in repr(db) + str(db)


def test_the_variables_have_the_defaults_of_compose():
    db = database({"POSTGRES_PASSWORD": "secret"})
    assert (db.host, db.port, db.name, db.owner) == ("127.0.0.1", "5432", "company", "app_owner")


@pytest.mark.parametrize("url", [
    "postgresql://me:hunter2@x@db/books",   # an "@" that was not escaped
    "postgresql://me:hunter2/x@db/books",
    "hunter2",
    "postgresql:///books",
])
def test_a_wrong_url_is_refused_without_repeating_it(url):
    with pytest.raises(DatabaseError) as e:
        database({"DATABASE_URL": url})
    assert "DATABASE_URL should be" in str(e.value)
    assert "hunter2" not in str(e.value)


def test_no_database_and_no_password():
    with pytest.raises(DatabaseError, match="DATABASE_URL or POSTGRES_PASSWORD"):
        database({})
    with pytest.raises(DatabaseError, match="TOOL_READER_PASSWORD is not set"):
        database({"POSTGRES_PASSWORD": "x"}).connect("tool_reader")


def test_an_unreachable_server_exits_1_without_the_password(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://me:hunter2@127.0.0.1:1/books")
    example = Path(__file__).parents[2] / "config.example"
    assert main(["db", "migrate", "--dir", str(example)]) == 1
    err = capsys.readouterr().err
    assert "cannot connect to books at 127.0.0.1:1 as me; check DATABASE_URL" in err
    assert "hunter2" not in err


@pytest.mark.parametrize("names", [
    ["0002_a.sql"], ["0001_a.sql", "0003_b.sql"], ["0001_a.sql", "0001_b.sql"], ["1_a.sql"],
])
def test_migration_files_are_numbered_without_gaps(tmp_path, names):
    for name in names:
        (tmp_path / name).write_text("SELECT 1")
    with pytest.raises(DatabaseError, match="numbered without gaps"):
        migrations(tmp_path)


def test_line_endings_do_not_change_a_checksum(tmp_path):
    path = tmp_path / "0001_a.sql"
    path.write_bytes(b"SELECT 1;\nSELECT 2;\n")
    unix = migrations(tmp_path)[0].checksum
    path.write_bytes(b"SELECT 1;\r\nSELECT 2;\r\n")
    assert migrations(tmp_path)[0].checksum == unix


def test_a_config_can_name_every_canonical_entity():
    assert set(get_args(Entity)) == set(ENTITIES)
