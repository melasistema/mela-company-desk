"""The scheduler, on a clock that the test moves. The runs in the audit are moved with it."""

from datetime import UTC, datetime, timedelta

import pytest
import yaml

from mela_company_desk.config import inspect
from mela_company_desk.config.schedules import WEEKDAYS
from mela_company_desk.connectors.sync import Result
from mela_company_desk.identity.load import Loaded
from mela_company_desk.scheduler import Scheduler


class Clock:
    """Real time, moved ahead. Rows of the audit get the time of the database, so they are moved
    into the past instead."""

    def __init__(self, env):
        self.env = env

    def pass_by(self, **time):
        with self.env.db.connect() as conn:
            conn.execute("ALTER TABLE audit.sync_runs DISABLE TRIGGER USER")
            conn.execute("UPDATE audit.sync_runs SET started_at = started_at - %s, "
                         "finished_at = finished_at - %s", (timedelta(**time),) * 2)
            conn.execute("ALTER TABLE audit.sync_runs ENABLE TRIGGER USER")


@pytest.fixture
def clock(env):
    return Clock(env)


def schedule(env, connector, **times):
    path = env.root / f"connectors/{connector}.yaml"
    data = yaml.safe_load(path.read_text())
    for key in ("schedule", "full"):
        data.pop(key, None)
    path.write_text(yaml.safe_dump(data | times))


@pytest.fixture
def scheduler(env):
    def make(**kwargs):
        config, problems = inspect(env.root, offline=True)
        assert not [p for p in problems if p.level == "error"]
        told = []
        found = Scheduler(env.db, config, told.append, **kwargs)
        found.told = told
        return found
    # Three days away, so that the hours that pass in a test do not reach it.
    day = WEEKDAYS[(datetime.now(UTC).weekday() + 3) % 7]
    schedule(env, "erp", schedule="every 2h", full=f"{day} 03:00")
    schedule(env, "sdi", schedule="every 15m")
    return make


def names(told):
    found = [t.connector if isinstance(t, Result) else "load" if isinstance(t, Loaded) else t
             for t in told]
    told.clear()
    return found


def test_what_is_due_runs_and_then_one_load(env, scheduler, clock):
    one = scheduler()
    assert 0 < one.step() <= 30
    assert names(one.told) == ["erp", "sdi", "load"]
    assert env.rows("SELECT DISTINCT connector, full_sync FROM audit.sync_runs ORDER BY 1") == [
        ("erp", True), ("sdi", False)]
    one.step()
    assert names(one.told) == []
    clock.pass_by(minutes=16)
    one.step()
    assert names(one.told) == ["sdi"]  # nothing changed, so there is nothing to load
    env.edit("erp/contatti.csv", "Demo Contact V001", "Somebody Else")
    clock.pass_by(hours=5)
    one.step()
    # The one that waits longest is first. Each runs once, and not once per missed time.
    assert names(one.told) == ["sdi", "erp", "load"]
    assert env.rows("SELECT name FROM core.contacts WHERE source_id = 'P-V001'",
                    "core_writer") == [("Somebody Else",)]
    assert env.rows("SELECT count(DISTINCT run_id) FROM audit.sync_runs "
                    "WHERE connector = 'erp' AND NOT full_sync") == [(1,)]
    clock.pass_by(days=7)
    one.step()
    assert env.last("erp") and env.rows(
        "SELECT full_sync FROM audit.sync_runs WHERE connector = 'erp' ORDER BY id DESC LIMIT 1") \
        == [(True,)]


def test_after_a_restart_and_after_a_sync_by_hand(env, scheduler):
    env.sync("--all", "--full")
    one = scheduler()
    one.step()
    assert names(one.told) == []


def test_a_failure_is_tried_again_and_the_others_go_on(env, scheduler, clock):
    data = env.root / "data/erp"
    data.rename(env.root / "data/away")
    one = scheduler()
    one.step()
    assert names(one.told) == ["erp", "sdi", "load"]
    one.step()
    assert names(one.told) == []
    (env.root / "data/away").rename(data)
    clock.pass_by(minutes=15)
    one.step()
    assert "erp" in names(one.told)
    assert env.last("erp")["invoices"][:2] == ("ok", 540)


def test_somebody_else_syncs_the_same_source(env, scheduler):
    now = [datetime.now(UTC)]
    one = scheduler(clock=lambda: now[0])
    with env.db.connect("staging_writer") as conn:
        conn.execute("SELECT pg_advisory_lock(hashtext('mela sync'), hashtext('erp'))")
        one.step()
        assert names(one.told) == ["erp", "sdi", "load"]
        one.step()
        assert names(one.told) == []  # not again and again
    now[0] += timedelta(seconds=61)
    one.step()
    assert names(one.told) == ["erp", "load"]


def test_trouble_with_the_database_is_told_once(env, scheduler):
    one = scheduler()
    with env.db.connect() as conn:
        conn.execute("ALTER ROLE staging_writer NOLOGIN")
        try:
            assert [one.step(), one.step()] == [60, 60]
        finally:
            conn.execute("ALTER ROLE staging_writer LOGIN")
    (message,) = names(one.told)
    assert "cannot connect" in message
    one.step()
    assert names(one.told) == ["erp", "sdi", "load"]


def test_the_command(env, scheduler):
    out = env.run("schedule", "--list", "--dir", str(env.root)).out
    assert "erp: now, everything\nsdi: now\n" in out
    assert "not run by this version yet: briefing\n" in out
    assert "\nalert: " in out and "alert: now" not in out  # it waits for its time
    env.sync("--all", "--full")
    out = env.run("schedule", "--list", "--dir", str(env.root)).out
    assert "now" not in out and out.startswith("sdi: ")
    for name in ("erp", "sdi"):
        schedule(env, name)
    assert "there is nothing to run" in env.run(
        "schedule", "--list", "--dir", str(env.root)).out
