"""platform/ordelo_env_watch.sql and platform/job_env_watch.sql on isolated Postgres.

Covers every action of env_watch_claim (none, alert, repeat, recovered) and the result of env_watch_record, the timing rules
(4 minute gap, alert on the 2nd failed check, repeat after 29 minutes, 4 minute lease), NULL against [], release after nothing
was delivered, recovered only after a delivered alert, the recipients, the race of two real connections, the due rule of
job_env_watch and the grants. Time is never slept: every test runs in a rolled-back transaction where now() is fixed, and
advance() moves the stored timestamps back, as if that much time had passed.
"""
import threading

import psycopg
import pytest

from tests.sql.conftest import _connect, migration_sql

pytestmark = pytest.mark.usefixtures("sql_env")

STATE = "public.ordelo_env_watch_state"
OVERWATCH = "447700900301"
OVERWATCH_B = "447700900302"
OTHER = "447700900303"
CONTROL = "https://control.example.test"


def admin(db, phone, tuid, channels=("whatsapp", "telegram"), name=None):
    db.execute("INSERT INTO restaurant_admin (phone, channels, tuid, tcid, name) VALUES (%s, %s, %s, %s, %s)",
               (phone, list(channels), tuid, tuid + 5000, name))


@pytest.fixture
def w(db):
    """One rolled-back transaction: a clean watch row, one overwatch admin with Telegram, no URLs."""
    with db.transaction(force_rollback=True):
        db.execute(f"DELETE FROM {STATE}")
        db.execute("DELETE FROM ordelo_config WHERE config_key IN ('overwatch_list', 'ORDELO_APP_URL', 'ORDELO_CONTROL_URL')")
        db.execute("DELETE FROM ordelo_env_switch_log")
        db.execute("DELETE FROM net.http_calls")
        db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('overwatch_list', %s)", (f"+{OVERWATCH}, {OVERWATCH_B}",))
        admin(db, OVERWATCH, 9301, name="Olive")
        yield db


def claim(db, down):
    return db.execute("SELECT public.env_watch_claim(%s::text[])", (down,)).fetchone()[0]


def record(db, ok, failed=0):
    return db.execute("SELECT public.env_watch_record(%s, %s)", (ok, failed)).fetchone()[0]


def advance(db, minutes):
    """Time passes: everything the state remembers happened `minutes` earlier."""
    db.execute(f"UPDATE {STATE} SET last_check_at = last_check_at - make_interval(secs => %(s)s), "
               "alerted_at = alerted_at - make_interval(secs => %(s)s), claim_at = claim_at - make_interval(secs => %(s)s)",
               {"s": minutes * 60})


def step(db, down, minutes=5):
    advance(db, minutes)
    return claim(db, down)


def state(db):
    cur = db.execute(f"SELECT failed_checks, alerted_at IS NOT NULL, claim_kind, names, alerted_names, last_ok, last_failed FROM {STATE}")
    row = cur.fetchone()
    return None if row is None else dict(zip(("failed", "alerted", "claim", "names", "alerted_names", "last_ok", "last_failed"), row))


def recover(db):
    """Two all-fine checks in a row; returns the second. The first never says anything."""
    assert step(db, []) == {"action": "none", "names": [], "recipients": []}
    return step(db, [])


def alerted(db, names=("ordelo_api",)):
    """Drive to a delivered alert: two failed checks, then the record. Returns with no claim held."""
    assert claim(db, list(names))["action"] == "none"
    out = step(db, list(names))
    assert out["action"] == "alert"
    assert record(db, 1) == {"result": "recorded", "applied": True, "released": False}
    return out


# ---- alert -----------------------------------------------------------------------------------------------------------------
def test_alert_comes_on_the_second_failed_check_in_a_row_with_names_and_recipients(w):
    first = claim(w, ["telegram_rider", "ordelo_api"])
    assert first == {"action": "none", "names": [], "recipients": []}
    assert state(w)["failed"] == 1
    second = step(w, ["telegram_rider", "ordelo_api"])
    assert second == {"action": "alert", "names": ["ordelo_api", "telegram_rider"],
                      "recipients": [{"name": "Olive", "tuid": 9301, "tcid": 14301}]}
    assert state(w)["claim"] == "alert"


def test_one_fine_check_between_two_failures_does_not_hide_an_outage(w):
    claim(w, ["ordelo_api"])
    assert step(w, [])["action"] == "none"
    assert state(w)["failed"] == 1
    assert step(w, ["ordelo_api"])["action"] == "alert"         # a host that comes and goes still alerts


def test_two_fine_checks_in_a_row_start_the_count_again(w):
    claim(w, ["ordelo_api"])
    assert recover(w)["action"] == "none"
    assert state(w)["failed"] == 0
    assert step(w, ["ordelo_api"])["action"] == "none"
    assert step(w, ["ordelo_api"])["action"] == "alert"


def test_names_are_trimmed_sorted_and_listed_once(w):
    claim(w, [" b ", "a", "b", ""])
    assert step(w, ["b", "a", None, " a"])["names"] == ["a", "b"]


# ---- the gap ---------------------------------------------------------------------------------------------------------------
def test_two_calls_seconds_apart_are_one_check(w):
    claim(w, ["ordelo_api"])
    for minutes in (0, 0.1, 0.9, 2.9):                         # 0, 6 s, 1 minute, 3.9 minutes after the first check
        assert step(w, ["ordelo_api"], minutes) == {"action": "none", "names": [], "recipients": []}
        assert state(w)["failed"] == 1                           # never counted as a second failed check


def test_the_gap_is_four_minutes_exactly(w):
    claim(w, ["ordelo_api"])
    assert step(w, ["ordelo_api"], 3.99)["action"] == "none"
    assert state(w)["failed"] == 1                           # inside the gap: not counted
    assert step(w, ["ordelo_api"], 0.02)["action"] == "alert"   # now past 4 minutes: counts, 2nd failure


def test_a_second_call_in_the_same_moment_does_not_count(w):
    claim(w, ["ordelo_api"])
    advance(w, 5)
    assert claim(w, ["ordelo_api"])["action"] == "alert"
    assert record(w, 1)["applied"] is True
    assert claim(w, ["ordelo_api"])["action"] == "none"       # forged or doubled call right after
    assert claim(w, [])["action"] == "none"                   # not even an all-fine can recover inside the gap
    assert state(w)["alerted"] is True


# ---- NULL against [] -------------------------------------------------------------------------------------------------------
def test_null_is_neither_failed_nor_fine(w):
    claim(w, ["ordelo_api"])
    before = state(w)
    for minutes in (5, 5, 30):
        assert step(w, None, minutes) == {"action": "none", "names": [], "recipients": []}
    assert state(w) == before                                  # counter and everything else untouched
    assert step(w, ["ordelo_api"], 5)["action"] == "alert"     # the null did not break "in a row" and did not count


def test_null_does_not_recover_a_delivered_alert(w):
    alerted(w)
    assert step(w, None)["action"] == "none"
    assert state(w)["alerted"] is True
    assert recover(w)["action"] == "recovered"                 # empty lists do


def test_only_blank_names_count_as_could_not_check(w):
    claim(w, ["ordelo_api"])
    assert step(w, ["", "  "])["action"] == "none"
    assert state(w)["failed"] == 1


# ---- repeat ----------------------------------------------------------------------------------------------------------------
def test_repeat_after_29_minutes_and_not_before(w):
    alerted(w)
    for _ in range(5):                                        # 5, 10, 15, 20, 25 minutes after the alert
        assert step(w, ["ordelo_api"])["action"] == "none"
    assert step(w, ["ordelo_api"], 3.9)["action"] == "none"   # 28.9 minutes: too early
    out = step(w, ["ordelo_api"], 0.2)                        # 29.1 minutes since the alert
    assert out["action"] == "repeat" and out["names"] == ["ordelo_api"] and out["recipients"][0]["tuid"] == 9301
    assert record(w, 1)["released"] is False
    for _ in range(5):                                        # the next repeat is 29 minutes after this one, not sooner
        assert step(w, ["ordelo_api"])["action"] == "none"


def test_repeat_continues_while_the_outage_lasts_and_stops_at_recovery(w):
    alerted(w)
    advance(w, 30)
    assert claim(w, ["ordelo_api"])["action"] == "repeat"
    assert record(w, 1)["applied"] is True
    advance(w, 30)
    assert claim(w, ["ordelo_api"])["action"] == "repeat"
    assert record(w, 2)["applied"] is True
    assert recover(w)["action"] == "recovered"


def test_a_service_that_goes_down_later_waits_for_the_repeat_and_is_named_then(w):
    alerted(w, ["ordelo_api"])
    assert step(w, ["ordelo_api", "telegram_rider"])["action"] == "none"       # no immediate alert
    assert state(w)["names"] == ["ordelo_api", "telegram_rider"]
    advance(w, 25)
    out = claim(w, ["ordelo_api", "telegram_rider"])
    assert out["action"] == "repeat" and out["names"] == ["ordelo_api", "telegram_rider"]


def test_a_repeat_names_only_what_is_down_now(w):
    alerted(w, ["ordelo_api", "telegram_rider"])
    advance(w, 30)
    assert claim(w, ["telegram_rider"])["names"] == ["telegram_rider"]


# ---- recovered -------------------------------------------------------------------------------------------------------------
def test_recovered_comes_once_and_names_what_the_alert_named(w):
    alerted(w, ["ordelo_api", "telegram_rider"])
    out = recover(w)
    assert out["action"] == "recovered" and out["names"] == ["ordelo_api", "telegram_rider"]
    assert out["recipients"] == [{"name": "Olive", "tuid": 9301, "tcid": 14301}]
    assert record(w, 1) == {"result": "recorded", "applied": True, "released": False}
    assert state(w)["alerted"] is False and state(w)["failed"] == 0
    assert step(w, [])["action"] == "none"                    # exactly one
    assert step(w, [])["action"] == "none"


def test_one_fine_check_during_an_outage_is_not_a_recovery(w):
    alerted(w)
    for _ in range(3):                                        # up, down, up, down: never "recovered"
        assert step(w, [])["action"] == "none"
        assert step(w, ["ordelo_api"], 4.1)["action"] == "none"
    assert state(w)["alerted"] is True
    assert step(w, ["ordelo_api"])["action"] == "repeat"      # and the repeat still comes
    record(w, 1)
    assert recover(w)["action"] == "recovered"


def test_a_check_that_could_not_run_does_not_break_two_fine_checks(w):
    alerted(w)
    assert step(w, [])["action"] == "none"
    assert step(w, None)["action"] == "none"
    assert step(w, [])["action"] == "recovered"


def test_no_recovered_when_the_alert_was_never_delivered(w):
    claim(w, ["ordelo_api"])
    assert step(w, ["ordelo_api"])["action"] == "alert"
    assert record(w, 0, 1)["released"] is True                  # nobody could be told
    assert recover(w)["action"] == "none"                       # so there is nothing to take back
    assert state(w)["failed"] == 0


def test_no_recovered_after_one_failed_check_only(w):
    claim(w, ["ordelo_api"])
    assert recover(w)["action"] == "none"


def test_a_new_outage_after_recovery_needs_two_failed_checks_again(w):
    alerted(w)
    assert recover(w)["action"] == "recovered"
    record(w, 1)
    assert step(w, ["ordelo_api"])["action"] == "none"
    assert step(w, ["ordelo_api"])["action"] == "alert"


# ---- record: release, expiry, shapes ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["alert", "repeat", "recovered"])
def test_nothing_delivered_releases_the_claim_and_the_next_run_tries_again(w, kind):
    if kind == "alert":
        claim(w, ["ordelo_api"])
        down = ["ordelo_api"]
        advance(w, 5)
    else:
        alerted(w)
        down = ["ordelo_api"] if kind == "repeat" else []
        if kind == "recovered":
            step(w, [])                                          # the first all-fine check says nothing
        advance(w, 30)
    first = claim(w, down)
    assert first["action"] == kind
    before = state(w)
    assert before["claim"] == kind
    assert record(w, 0, 3) == {"result": "recorded", "applied": True, "released": True}
    after = state(w)
    assert after["claim"] is None and after["last_ok"] == 0 and after["last_failed"] == 3
    assert (after["alerted"], after["failed"]) == (before["alerted"], before["failed"])      # nothing was marked delivered
    assert step(w, down)["action"] == kind                       # the next run (5 minutes later) tries the same thing
    assert record(w, 1)["released"] is False


def test_a_partly_delivered_send_counts_as_delivered(w):
    claim(w, ["ordelo_api"])
    step(w, ["ordelo_api"])
    assert record(w, 1, 2)["released"] is False
    assert state(w)["alerted"] is True and state(w)["last_failed"] == 2


def test_the_claim_expires_when_the_backend_dies_before_recording(w):
    claim(w, ["ordelo_api"])
    assert step(w, ["ordelo_api"])["action"] == "alert"          # claimed, never recorded
    assert state(w)["claim"] == "alert"
    assert step(w, ["ordelo_api"], 4.5)["action"] == "alert"     # past the 4 minute lease: dropped, tried again
    assert record(w, 1)["applied"] is True


def test_a_held_claim_blocks_others_until_its_lease_ends(w):
    claim(w, ["ordelo_api"])
    assert step(w, ["ordelo_api"])["action"] == "alert"
    w.execute(f"UPDATE {STATE} SET last_check_at = now() - interval '10 minutes', claim_at = now() - interval '3 minutes'")
    assert claim(w, ["ordelo_api"]) == {"action": "none", "names": [], "recipients": []}
    assert state(w)["claim"] == "alert"
    w.execute(f"UPDATE {STATE} SET claim_at = now() - interval '4 minutes'")
    assert claim(w, ["ordelo_api"])["action"] == "alert"


def test_record_without_a_claim_changes_nothing(w):
    assert record(w, 1) == {"result": "recorded", "applied": False, "released": False}
    claim(w, ["ordelo_api"])
    before = state(w)
    assert record(w, 5) == {"result": "recorded", "applied": False, "released": False}
    assert state(w) == before


@pytest.mark.parametrize("ok", [None, -3])
def test_a_missing_or_negative_count_is_nothing_delivered(w, ok):
    claim(w, ["ordelo_api"])
    step(w, ["ordelo_api"])
    assert record(w, ok, -1) == {"result": "recorded", "applied": True, "released": True}
    assert state(w)["alerted"] is False and state(w)["last_ok"] == 0 and state(w)["last_failed"] == 0


# ---- recipients ------------------------------------------------------------------------------------------------------------
def test_recipients_follow_the_support_rule_and_carry_the_tuid(w):
    admin(w, OVERWATCH_B, 9302, name=None)                                  # second overwatch admin, no name
    admin(w, OTHER, 9303, name="Not overwatch")                              # not on the overwatch list
    w.execute("UPDATE restaurant_admin SET t_first_name = 'Bea' WHERE phone = %s", (OVERWATCH_B,))
    claim(w, ["x"])
    got = step(w, ["x"])["recipients"]
    assert got == [{"name": "Olive", "tuid": 9301, "tcid": 14301}, {"name": "Bea", "tuid": 9302, "tcid": 14302}]
    support = w.execute("SELECT name, tcid FROM ordelo_wa_support_recipients() ORDER BY tcid").fetchall()
    assert [(g["name"], g["tcid"]) for g in got] == support


def test_an_admin_without_the_telegram_channel_is_not_a_recipient(w):
    w.execute("UPDATE restaurant_admin SET channels = ARRAY['whatsapp'] WHERE phone = %s", (OVERWATCH,))
    assert w.execute("SELECT public.env_watch_recipients()").fetchone()[0] == []


def test_an_empty_recipient_list_is_returned_as_an_empty_array_and_can_be_released(w):
    w.execute("DELETE FROM restaurant_admin WHERE phone = %s", (OVERWATCH,))
    claim(w, ["ordelo_api"])
    out = step(w, ["ordelo_api"])
    assert out["action"] == "alert" and out["recipients"] == []              # visible, not silent
    assert record(w, 0, 0)["released"] is True
    assert step(w, ["ordelo_api"])["action"] == "alert"                      # retried
    admin(w, OVERWATCH, 9301, name="Olive")
    assert record(w, 0)["released"] is True
    assert len(step(w, ["ordelo_api"])["recipients"]) == 1                   # the next run finds the person


def test_one_chat_is_one_recipient(w):
    admin(w, OVERWATCH_B, 9301 + 1, name="Twin")
    w.execute("UPDATE restaurant_admin SET tcid = 14301 WHERE phone = %s", (OVERWATCH_B,))
    got = w.execute("SELECT public.env_watch_recipients()").fetchone()[0]
    assert got == [{"name": "Olive", "tuid": 9301, "tcid": 14301}]            # lowest phone wins, as in the support rule


# ---- two real connections ---------------------------------------------------------------------------------------------------
def test_two_claims_at_the_same_moment_have_one_winner(sql_env):
    a, b = _connect(autocommit=False), _connect()
    try:
        a.execute(f"DELETE FROM {STATE}")
        a.execute(f"INSERT INTO {STATE} (id, failed_checks, last_check_at) VALUES (TRUE, 1, now() - interval '10 minutes')")
        a.commit()
        first = a.execute("SELECT public.env_watch_claim(ARRAY['ordelo_api'])").fetchone()[0]     # holds the row lock
        assert first["action"] == "alert"
        result = {}

        def second():
            result["out"] = b.execute("SELECT public.env_watch_claim(ARRAY['ordelo_api'])").fetchone()[0]

        t = threading.Thread(target=second)
        t.start()
        t.join(timeout=0.5)
        assert t.is_alive(), "the second caller must wait for the row lock"
        a.commit()
        t.join(timeout=10)
        assert not t.is_alive()
        assert result["out"] == {"action": "none", "names": [], "recipients": []}
        assert b.execute(f"SELECT failed_checks, claim_kind FROM {STATE}").fetchone() == (2, "alert")   # counted once
    finally:
        a.rollback()
        b.execute(f"DELETE FROM {STATE}")
        a.close()
        b.close()


def test_the_first_claim_ever_from_two_connections_creates_one_row(sql_env):
    a, b = _connect(autocommit=False), _connect()
    try:
        a.execute(f"DELETE FROM {STATE}")
        a.commit()
        a.execute("SELECT public.env_watch_claim(ARRAY['ordelo_api'])")
        t = threading.Thread(target=lambda: b.execute("SELECT public.env_watch_claim(ARRAY['ordelo_api'])").fetchone())
        t.start()
        t.join(timeout=0.5)
        a.commit()
        t.join(timeout=10)
        assert not t.is_alive()
        assert b.execute(f"SELECT count(*), max(failed_checks) FROM {STATE}").fetchone() == (1, 1)
    finally:
        a.rollback()
        b.execute(f"DELETE FROM {STATE}")
        a.close()
        b.close()


# ---- job_env_watch ---------------------------------------------------------------------------------------------------------
def calls(db):
    # only this job's posts: a restaurant mode change queues its own cache-reset call
    return db.execute("SELECT url, body, headers FROM net.http_calls WHERE url LIKE '%/env-hooks/watch' ORDER BY id").fetchall()


def job(db):
    return db.execute("SELECT public.job_env_watch()").fetchone()[0]


def on_test(db, name="ordelo_api"):
    db.execute("INSERT INTO ordelo_env_switch_log (actor, target_kind, name, from_value, to_value, result) VALUES ('op', 'service', %s, 'prod', 'test', 'ok')", (name,))


@pytest.fixture
def j(w):
    w.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('ORDELO_CONTROL_URL', %s), ('ORDELO_APP_URL', %s)", (CONTROL, CONTROL))
    return w


def test_nothing_on_test_is_not_due(j):
    assert job(j) is False
    assert calls(j) == []


def test_a_service_on_test_is_due_and_posts_to_the_control_host(j):
    on_test(j)
    assert job(j) is True
    [(url, body, headers)] = calls(j)
    assert url == CONTROL + "/env-hooks/watch" and body == {"event_type": "env_watch"}
    assert headers["Content-Type"] == "application/json"


def test_the_control_url_is_used_not_the_app_url_and_a_trailing_slash_is_trimmed(j):
    j.execute("UPDATE ordelo_config SET config_value = 'https://laptop.example.test' WHERE config_key = 'ORDELO_APP_URL'")
    j.execute("UPDATE ordelo_config SET config_value = ' https://control.example.test/ ' WHERE config_key = 'ORDELO_CONTROL_URL'")
    on_test(j)
    assert job(j) is True
    assert calls(j)[0][0] == CONTROL + "/env-hooks/watch"


def test_the_app_url_moved_is_due(j):
    j.execute("UPDATE ordelo_config SET config_value = 'https://laptop.example.test' WHERE config_key = 'ORDELO_APP_URL'")
    assert job(j) is True and len(calls(j)) == 1


def test_an_open_outage_is_due_after_the_service_is_back_on_prod(j):
    assert job(j) is False
    j.execute(f"INSERT INTO {STATE} (id, failed_checks) VALUES (TRUE, 1)")
    assert job(j) is True                                                  # one failed check seen: the fine check must still come
    j.execute(f"UPDATE {STATE} SET failed_checks = 0, alerted_at = now()")
    assert job(j) is True                                                  # alert delivered: recovery must still come
    j.execute(f"UPDATE {STATE} SET alerted_at = NULL")
    assert job(j) is False
    assert len(calls(j)) == 2


def test_a_restaurant_in_test_mode_alone_is_not_due(j):
    j.execute("INSERT INTO restaurant_master (rest_ref, rest_name, mode, mode_since) VALUES ('WCH1', 'Watch one', 'test', now())")
    assert [r["rest_ref"] for r in j.execute("SELECT public.ordelo_env_on_test()").fetchone()[0]["restaurants"]] == ["WCH1"]
    assert job(j) is False
    assert calls(j) == []


def test_no_control_url_warns_and_does_nothing(j):
    j.execute("DELETE FROM ordelo_config WHERE config_key = 'ORDELO_CONTROL_URL'")
    on_test(j)
    notices = []
    j.add_notice_handler(lambda n: notices.append((n.severity, n.message_primary)))
    assert job(j) is False
    assert any(sev == "WARNING" and "ORDELO_CONTROL_URL" in msg for sev, msg in notices)
    assert calls(j) == []


# ---- the schedule is an operator step ---------------------------------------------------------------------------------------
def test_applying_the_job_file_does_not_schedule_it_and_the_marked_statement_does(j):
    assert j.execute("SELECT count(*) FROM cron.job WHERE jobname = 'job_env_watch'").fetchone()[0] == 0
    text = migration_sql("job_env_watch.sql")
    assert "OPERATOR STEP" in text
    stmt = next(ln for ln in text.splitlines() if "SELECT cron.schedule('job_env_watch'" in ln).split("--", 2)[-1].strip()
    j.execute(stmt)
    assert j.execute("SELECT schedule, command FROM cron.job WHERE jobname = 'job_env_watch'").fetchone() == (
        "*/5 * * * *", "SELECT public.job_env_watch()")


# ---- security and re-applying ------------------------------------------------------------------------------------------------
FUNCTIONS = ["public.env_watch_claim(ARRAY['x'])", "public.env_watch_record(1, 0)", "public.env_watch_recipients()", "public.job_env_watch()"]


@pytest.fixture
def applied(db):
    """The shared fixture grants ALL TABLES to service_role after applying files; re-applying restores the file's own ACL."""
    db.execute(migration_sql("ordelo_env_watch.sql"))
    db.execute(migration_sql("job_env_watch.sql"))
    return db


def test_rls_and_no_table_privileges_for_anyone_but_the_owner(applied):
    assert applied.execute("SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass", (STATE,)).fetchone()[0] is True
    for role in ("anon", "authenticated", "service_role"):
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert applied.execute("SELECT has_table_privilege(%s, %s, %s)", (role, STATE, privilege)).fetchone()[0] is False
    assert applied.execute("SELECT EXISTS (SELECT FROM aclexplode(relacl) a WHERE a.grantee = 0) FROM pg_class WHERE oid = %s::regclass", (STATE,)).fetchone()[0] is False


@pytest.mark.parametrize("call", FUNCTIONS)
@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_anon_and_authenticated_are_denied(applied, call, role):
    applied.execute(f"SET ROLE {role}")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            applied.execute(f"SELECT {call}")
    finally:
        applied.execute("RESET ROLE")


def test_anon_cannot_read_the_table(applied):
    applied.execute("SET ROLE anon")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            applied.execute(f"SELECT * FROM {STATE}")
    finally:
        applied.execute("RESET ROLE")


@pytest.mark.parametrize("call", FUNCTIONS)
def test_only_service_role_may_execute(applied, call):
    name = call.split("(")[0]
    for role, ok in (("service_role", True), ("anon", False), ("authenticated", False), ("public", False)):
        got = applied.execute("SELECT has_function_privilege(%s, p.oid, 'EXECUTE') FROM pg_proc p WHERE p.oid::regprocedure::text LIKE %s",
                              (role, name.removeprefix("public.") + "(%")).fetchone()[0]
        assert got is ok, (role, call)


def test_service_role_runs_the_functions_without_table_access(applied):
    with applied.transaction(force_rollback=True):
        applied.execute(f"DELETE FROM {STATE}")
        applied.execute("SET ROLE service_role")
        try:
            assert applied.execute("SELECT public.env_watch_claim(ARRAY['x'])").fetchone()[0]["action"] == "none"
            assert applied.execute("SELECT public.env_watch_record(0, 0)").fetchone()[0]["result"] == "recorded"
        finally:
            applied.execute("RESET ROLE")


def test_applying_the_files_again_keeps_the_state(applied):
    with applied.transaction(force_rollback=True):
        applied.execute(f"DELETE FROM {STATE}")
        claim(applied, ["x"])
        applied.execute(migration_sql("ordelo_env_watch.sql"))
        applied.execute(migration_sql("job_env_watch.sql"))
        assert state(applied)["failed"] == 1


def test_the_table_holds_one_row_only(w):
    claim(w, ["x"])
    with pytest.raises(psycopg.errors.Error):
        w.execute(f"INSERT INTO {STATE} (id) VALUES (FALSE)")
