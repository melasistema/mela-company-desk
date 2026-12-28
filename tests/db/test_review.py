"""What a person decides, and that it stays decided."""

import pytest

SDI = "sdi:IT00000120007"


@pytest.fixture
def synced(env):
    env.sync()
    return env


def companies(env):
    return env.rows("SELECT count(*) FROM core.companies", "tool_reader")[0][0]


def invoices(env):
    return env.rows("SELECT count(*) FROM core.invoices", "tool_reader")[0][0]


def test_review_shows_both_records_and_what_is_at_stake(synced):
    out = synced.identity("review").out
    assert "   1  the same IBAN (confidence 0.9)\n" in out
    assert "erp:V012  Pulizie Demo S.r.l., Brescia, no VAT number" in out
    assert f"{SDI}  Pulizie Demo S.r.l., Brescia, VAT IT00000120007" in out
    assert "counted twice if they are the same: 3 invoices received, net 2670.00 EUR" in out
    assert "   2  the same number, with another date or other amounts\n" in out


def test_accepting_one_and_then_the_other(synced):
    out = synced.identity("accept", 1).out
    assert "1 match to confirm" in out and "twice: 1 invoice received" in out
    assert (companies(synced), invoices(synced)) == (21, 541)
    synced.identity("accept", 2)
    assert (companies(synced), invoices(synced)) == (21, 540)
    assert synced.identity("review").out == "no match is waiting\n"


def test_an_answer_survives_a_sync_and_can_be_undone(synced):
    synced.identity("accept", 1, "--by", "Demo Person 1")
    synced.identity("reject", 2)
    assert "to confirm" not in synced.sync("--all", "--full").out
    assert (companies(synced), invoices(synced)) == (21, 541)
    synced.identity("separate", "erp:V012", SDI)
    assert "to confirm" not in synced.sync().out
    assert (companies(synced), invoices(synced)) == (22, 544)
    synced.identity("link", SDI, "erp:V012")
    assert companies(synced) == 21
    assert synced.rows("SELECT same, decided_by FROM core.match_decisions ORDER BY id",
                       "core_writer") == [
        (True, "Demo Person 1"), (False, None), (False, None), (True, None)]


def test_a_number_stays_the_same_while_it_waits(synced):
    synced.identity("reject", 1)
    synced.sync()
    assert "   2  the same number" in synced.identity("review").out


@pytest.mark.parametrize(("args", "message"), [
    (("accept", 1, 99), "no match is waiting under 99"),
    (("link", "erp:V001", "erp:V999"), "there is no company or invoice erp:V999"),
    (("link", "V001", "erp:V002"), "should be a record like erp:V001"),
    (("link", "erp:V001", "erp:V001"), "are the same record"),
    (("link", "erp:V001", "erp:V001-001"), "are a company and an invoice"),
    (("link", "erp:V001-001", "erp:C001-S001"), "cannot be one invoice"),
])
def test_what_cannot_be_decided(synced, args, message):
    assert message in synced.identity(*args, code=1).err
    assert synced.rows("SELECT count(*) FROM core.match_decisions", "core_writer") == [(0,)]
    assert (companies(synced), invoices(synced)) == (22, 544)


def test_two_companies_that_only_a_person_knows_are_one(synced):
    synced.identity("link", "erp:V005", "erp:V006")
    assert companies(synced) == 21
    synced.sync()
    assert companies(synced) == 21
    # The latest decision wins, and the one that it leaves no room for is reported.
    synced.identity("separate", "erp:V006", "erp:V007")
    synced.identity("link", "erp:V005", "erp:V007")
    err = synced.identity("link", "erp:V005", "erp:V006").err
    assert "erp: companies V005: was said to be the same as erp:V007" in err


def test_a_record_id_that_two_kinds_have(synced):
    with synced.db.connect("staging_writer") as conn:
        conn.execute("INSERT INTO staging.erp_invoices SELECT * FROM staging.erp_invoices "
                     "WHERE false")
        conn.execute("UPDATE staging.erp_invoices SET source_id = 'V001' "
                     "WHERE source_id = 'V001-credit'")
    # The other side says which kind is meant.
    synced.identity("link", "erp:V001", "erp:V002")
    assert "no company or invoice erp.accounts:V001" in synced.identity(
        "link", "erp.accounts:V001", "erp:V002", code=1).err


def test_review_needs_a_migrated_database(scratch, env, monkeypatch):
    from psycopg.conninfo import make_conninfo
    monkeypatch.setenv("DATABASE_URL", make_conninfo(**scratch().params))
    assert "db migrate" in env.identity("review", code=1).err
