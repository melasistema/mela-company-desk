"""The scheduler, on a clock that the test moves. The runs in the audit are moved with it."""

from datetime import UTC, datetime, timedelta

import pytest
import yaml

from mela_company_desk.config import inspect
from mela_company_desk.config.schedules import WEEKDAYS
from mela_company_desk.connectors.sync import Result
from mela_company_desk.db.settings import DatabaseError
from mela_company_desk.identity.load import Loaded
from mela_company_desk.scheduler import Scheduler


class Clock:
    """Real time, moved ahead. Rows of the audit get the time of the database, so they are moved
    into the past instead."""

    def __init__(self, env):
        self.env = env

    def pass_by(self, **time):
        with self.env.db.connect() as conn:
            for table in ("sync_runs", "load_runs"):
                conn.execute(f"ALTER TABLE audit.{table} DISABLE TRIGGER USER")
                conn.execute(f"UPDATE audit.{table} SET started_at = started_at - %s, "
                             "finished_at = finished_at - %s", (timedelta(**time),) * 2)
                conn.execute(f"ALTER TABLE audit.{table} ENABLE TRIGGER USER")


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


@pytest.fixture
def broken(env):
    """A load that fails, until it is mended."""
    def mend():
        with env.db.connect() as conn:
            conn.execute("DROP TRIGGER IF EXISTS broken ON core.contacts")
            conn.execute("DROP FUNCTION IF EXISTS core.broken()")
    with env.db.connect() as conn:
        conn.execute("CREATE FUNCTION core.broken() RETURNS trigger LANGUAGE plpgsql AS "
                     "$$ BEGIN RAISE EXCEPTION 'broken'; END $$")
        conn.execute("CREATE TRIGGER broken BEFORE INSERT ON core.contacts "
                     "EXECUTE FUNCTION core.broken()")
    yield mend
    mend()


def daily(env):
    """The next sync is hours away, so only a retry can bring the load."""
    at = f"{(datetime.now(UTC) + timedelta(hours=12)).hour:02}:00"
    for connector in ("erp", "sdi"):
        schedule(env, connector, schedule=f"daily {at}")


def test_a_load_that_failed_is_tried_again(env, scheduler, clock, broken):
    scheduler()
    daily(env)
    config, _ = inspect(env.root, offline=True)
    told = []

    def step(**kwargs):
        # A new one each time: a restart forgets nothing.
        Scheduler(env.db, config, told.append, **kwargs).step()
        return names(told)
    assert step() == ["erp", "sdi", "core was not changed: broken"]
    assert step() == []
    clock.pass_by(minutes=14)
    assert step() == []
    clock.pass_by(minutes=2)
    assert step() == ["core was not changed: broken"]
    clock.pass_by(minutes=16)
    assert step() == []  # the second time after half an hour
    broken()
    clock.pass_by(minutes=15)
    assert step() == ["load"]
    assert env.rows("SELECT count(*) > 0 FROM core.contacts", "core_writer") == [(True,)]
    clock.pass_by(hours=2)
    assert step() == []


def test_a_load_is_not_tried_for_ever(env, scheduler, clock, broken):
    scheduler()
    daily(env)
    config, _ = inspect(env.root, offline=True)
    told = []
    one = Scheduler(env.db, config, told.append)
    for _ in range(12):
        one._load_after = None  # the clock of the test moves the audit, and not this
        one.step()
        clock.pass_by(minutes=20)
    assert env.rows("SELECT count(id) FROM audit.load_runs WHERE status = 'failed'",
                    "audit_writer") == [(4,)]


def test_what_was_read_before_a_stop_is_loaded(env, scheduler, clock):
    scheduler()
    daily(env)
    config, _ = inspect(env.root, offline=True)
    told = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("mela_company_desk.scheduler.load",
                      lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            Scheduler(env.db, config, told.append).step()
    assert names(told) == ["erp", "sdi"]
    one = Scheduler(env.db, config, told.append)
    one.step()
    assert names(told) == []  # a sync by hand would load on its own now
    clock.pass_by(minutes=16)
    one.step()
    assert names(told) == ["load"]


def test_a_load_that_is_refused_holds_up_nothing(env, scheduler, clock, monkeypatch):
    """It leaves no run in the audit, so the scheduler itself has to wait."""
    scheduler()
    daily(env)
    config, _ = inspect(env.root, offline=True)
    told, tried = [], []

    def refuse(*_):
        tried.append(1)
        raise DatabaseError("refused")
    monkeypatch.setattr("mela_company_desk.scheduler.load", refuse)
    one = Scheduler(env.db, config, told.append)
    one.step()
    clock.pass_by(minutes=16)
    one._load_after = None
    for _ in range(3):
        one.step()
    assert len(tried) == 2
    assert names(told) == ["erp", "sdi", "refused"]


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
    assert "briefing: Mon " in out  # it waits for its time
    assert "alert" not in out  # no webhook: the app asks on its own
    env.sync("--all", "--full")
    out = env.run("schedule", "--list", "--dir", str(env.root)).out
    assert "now" not in out and "sdi: " in out
    for name in ("erp", "sdi"):
        schedule(env, name)
    assert "there is nothing to run" in env.run(
        "schedule", "--list", "--dir", str(env.root)).out
