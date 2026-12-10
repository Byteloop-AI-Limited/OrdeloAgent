"""Guided-demo runs on isolated Postgres: telegram/t_surveys.sql (t_survey_run and the six t_survey_run_* RPCs).

Python wrapper: ordelo_surveys/demo/runs.py. Phones are fake (Ofcom drama range). Demo codes are never stored in the database.
"""

import json

import psycopg
import pytest

from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

R1, R2, R3 = "447700900001", "447700900002", "447700900003"
T1, T2, T9 = 990000000101, 990000000102, 990000000999
SLUG = "rider-demo-test"
INVITE = "rider-demo-invite-test"
SHA = "a" * 64

DEMO = {
    "slug": SLUG,
    "kind": "guided_demo",
    "run_ttl_minutes": 30,
    "steps": [{"id": "intro", "text": "Hello"}],
    "question": {"id": "q1", "text": "Understood?", "options": [{"key": "y", "label": "Yes"}, {"key": "n", "label": "No"}]},
}
INVITE_DEF = {"messages": [{"id": "m1", "text": "Try /demo"}]}


@pytest.fixture(autouse=True)
def clean(db):
    db.execute("TRUNCATE public.t_survey, public.t_survey_recipient, public.t_survey_run, public.rider_master RESTART IDENTITY CASCADE")
    for rid, name, tuid in ((R1, "Ann", T1), (R2, "Bob", T2)):
        db.execute("INSERT INTO public.rider_master (rider_id, rider_name, vehicle_type, town, status, tuid, tcid, channel)"
                   " VALUES (%s, %s, 'bike', 'Testtown', 'active', %s, %s, 'telegram')", (rid, name, tuid, tuid + 1))
    db.execute("INSERT INTO public.rider_master (rider_id, rider_name, vehicle_type, town, status) VALUES (%s, 'Cy', 'bike', 'T', 'active')", (R3,))


def rpc(db, sql, args=()):
    return fetch_one(db, sql, args)


def start(db, tuid=T1, definition=DEMO, slug=SLUG, sha=SHA):
    return rpc(db, "SELECT public.t_survey_run_start(%s, %s::jsonb, %s, %s, 'tester')", (slug, json.dumps(definition), sha, tuid))


def started(db, tuid=T1, **kw):
    out = start(db, tuid, **kw)
    assert out["result"] == "started"
    return out["run_id"]


def active(db, tuid=T1, slug=SLUG):
    return rpc(db, "SELECT public.t_survey_run_active(%s, %s)", (slug, tuid))


def advance(db, run, frm, to, ids=None, tuid=T1):
    return rpc(db, "SELECT public.t_survey_run_advance(%s, %s, %s, %s, %s::jsonb)", (run, tuid, frm, to, json.dumps(ids) if ids is not None else None))


def answer(db, run, qid="q1", opt="y", tuid=T1):
    return rpc(db, "SELECT public.t_survey_run_answer(%s, %s, %s, %s)", (run, tuid, qid, opt))


def abandon(db, run, reason="live_job", tuid=T1):
    return rpc(db, "SELECT public.t_survey_run_abandon(%s, %s, %s)", (run, tuid, reason))


def at_question(db, tuid=T1):
    run = started(db, tuid)
    assert advance(db, run, "intro", "question", tuid=tuid)["result"] == "ok"
    return run


def row(db, run):
    return db.execute("SELECT step, state, abandon_reason, message_ids, answers, completed_at, expires_at, definition_sha FROM public.t_survey_run WHERE run_id = %s", (run,)).fetchone()


def expire(db, run):
    db.execute("UPDATE public.t_survey_run SET expires_at = now() - interval '1 minute' WHERE run_id = %s", (run,))


def report(db, invite=None):
    return rpc(db, "SELECT public.t_survey_run_report(%s, %s)", (SLUG, invite))


# ---- start ------------------------------------------------------------------------------------------------------------

def test_start_creates_the_demo_survey_and_the_first_run(db):
    out = start(db)
    assert out["result"] == "started" and out["run_no"] == 1 and out["abandoned_run_id"] is None
    assert (out["rider_id"], out["rider_name"], out["tcid"]) == (R1, "Ann", T1 + 1)
    kind, bot, aud, definition = db.execute("SELECT kind, bot_key, audience, definition FROM public.t_survey WHERE survey_id = %s", (out["survey_id"],)).fetchone()
    assert (kind, bot, aud, definition) == ("guided_demo", "rider", "rider", DEMO)
    step, state, reason, ids, answers, done, expires, sha = row(db, out["run_id"])
    assert (step, state, reason, ids, answers, done, sha) == ("intro", "active", None, {}, {}, None, SHA)
    assert rpc(db, "SELECT expires_at > now() + interval '29 minutes' AND expires_at <= now() + interval '30 minutes' FROM public.t_survey_run") is True


def test_start_uses_run_ttl_minutes_and_defaults_to_30(db):
    start(db, definition={**DEMO, "run_ttl_minutes": 5})
    assert rpc(db, "SELECT expires_at <= now() + interval '5 minutes' FROM public.t_survey_run") is True
    start(db, T2, definition={k: v for k, v in DEMO.items() if k != "run_ttl_minutes"})
    assert rpc(db, "SELECT expires_at > now() + interval '29 minutes' FROM public.t_survey_run WHERE tuid = %s", (T2,)) is True


def test_start_never_locks_and_updates_the_definition_each_time(db):
    first = start(db)
    changed = {**DEMO, "steps": [{"id": "intro", "text": "New wording"}]}
    second = start(db, definition=changed, sha="b" * 64)
    assert second["result"] == "started" and second["survey_id"] == first["survey_id"]
    assert rpc(db, "SELECT definition -> 'steps' -> 0 ->> 'text' FROM public.t_survey") == "New wording"
    assert rpc(db, "SELECT updated_at IS NOT NULL FROM public.t_survey") is True
    assert row(db, first["run_id"])[7] == SHA and row(db, second["run_id"])[7] == "b" * 64   # each run keeps the sha it saw
    assert rpc(db, "SELECT count(*) FROM public.t_survey") == 1


def test_start_restart_abandons_the_active_run_and_run_no_increments(db):
    one = start(db)
    two = start(db)
    assert two["run_no"] == 2 and two["abandoned_run_id"] == one["run_id"]
    assert row(db, one["run_id"])[1:3] == ("abandoned", "restarted")
    assert row(db, two["run_id"])[1] == "active"
    assert rpc(db, "SELECT count(*) FROM public.t_survey_run WHERE state = 'active'") == 1
    other = start(db, T2)
    assert other["run_no"] == 1 and other["abandoned_run_id"] is None      # run_no is per rider
    assert start(db)["run_no"] == 3


def test_start_after_completion_keeps_numbering_and_abandons_nothing(db):
    run = at_question(db)
    assert answer(db, run)["result"] == "recorded"
    nxt = start(db)
    assert nxt["run_no"] == 2 and nxt["abandoned_run_id"] is None
    assert row(db, run)[1] == "completed"


def test_start_not_linked(db):
    assert start(db, T9) == {"result": "not_linked"}
    assert rpc(db, "SELECT count(*) FROM public.t_survey_run") == 0


def test_start_wrong_kind_for_a_plain_survey_slug(db):
    sid = rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, NULL, 'x')", (SLUG, json.dumps(INVITE_DEF)))["survey_id"]
    assert start(db) == {"result": "wrong_kind", "survey_id": sid}
    assert rpc(db, "SELECT count(*) FROM public.t_survey_run") == 0
    assert rpc(db, "SELECT kind FROM public.t_survey") == "survey"


@pytest.mark.parametrize("definition, slug", [
    ([], SLUG),
    ("x", SLUG),
    ({**DEMO, "kind": "survey"}, SLUG),
    ({k: v for k, v in DEMO.items() if k != "kind"}, SLUG),
    ({**DEMO, "steps": []}, SLUG),
    ({**DEMO, "steps": "x"}, SLUG),
    ({k: v for k, v in DEMO.items() if k != "steps"}, SLUG),
    ({**DEMO, "question": "x"}, SLUG),
    ({k: v for k, v in DEMO.items() if k != "question"}, SLUG),
    ({**DEMO, "question": {"id": "q1", "options": []}}, SLUG),
    ({**DEMO, "question": {"id": "q1", "options": "x"}}, SLUG),
    ({**DEMO, "run_ttl_minutes": 0}, SLUG),
    ({**DEMO, "run_ttl_minutes": "30"}, SLUG),
    ({**DEMO, "run_ttl_minutes": 1.5}, SLUG),
    (DEMO, "Bad Slug"),
    (DEMO, "ab"),
])
def test_start_invalid_definition(db, definition, slug):
    out = rpc(db, "SELECT public.t_survey_run_start(%s, %s::jsonb, %s, %s, 'tester')", (slug, json.dumps(definition), SHA, T1))
    assert out["result"] == "invalid_definition" and out["error"]
    assert rpc(db, "SELECT count(*) FROM public.t_survey") == 0


def test_start_null_definition_is_invalid(db):
    out = rpc(db, "SELECT public.t_survey_run_start(%s, NULL, %s, %s, 'tester')", (SLUG, SHA, T1))
    assert out["result"] == "invalid_definition"


def test_partial_unique_index_allows_one_active_run_per_survey_and_tuid(db):
    run = started(db)
    sid, tuid, tcid = db.execute("SELECT survey_id, tuid, tcid FROM public.t_survey_run WHERE run_id = %s", (run,)).fetchone()
    insert = ("INSERT INTO public.t_survey_run (survey_id, recipient_ref, tuid, tcid, run_no, definition_sha, expires_at)"
              " VALUES (%s, %s, %s, %s, %s, 'x', now() + interval '1 hour')")
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(insert, (sid, R1, tuid, tcid, 2))
    abandon(db, run)
    db.execute(insert, (sid, R1, tuid, tcid, 2))           # fine once the first is no longer active
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(insert, (sid, R1, tuid, tcid, 2))       # (survey_id, recipient_ref, run_no) is unique


# ---- active -----------------------------------------------------------------------------------------------------------

def test_active_results(db):
    assert active(db) == {"result": "none"}                 # no survey yet
    run = started(db)
    out = active(db)
    assert out == {"result": "active", "run_id": run, "run_no": 1, "step": "intro", "message_ids": {}, "rider_id": R1,
                   "rider_name": "Ann", "tcid": T1 + 1, "definition_sha": SHA}
    assert active(db, T2) == {"result": "none"}              # another rider has no run
    assert active(db, slug="other-slug") == {"result": "none"}
    expire(db, run)
    assert active(db) == {"result": "expired", "run_id": run}
    assert row(db, run)[1:3] == ("abandoned", "expired")
    assert active(db) == {"result": "none"}


def test_active_is_none_after_completion_abandon_and_for_a_plain_survey(db):
    run = at_question(db)
    answer(db, run)
    assert active(db) == {"result": "none"}
    run2 = started(db)
    abandon(db, run2)
    assert active(db) == {"result": "none"}
    rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, NULL, 'x')", ("plain-survey", json.dumps(INVITE_DEF)))
    assert active(db, slug="plain-survey") == {"result": "none"}


# ---- advance ----------------------------------------------------------------------------------------------------------

def test_advance_ok_merges_message_ids_and_extends_expiry(db):
    run = started(db)
    db.execute("UPDATE public.t_survey_run SET expires_at = now() + interval '1 minute' WHERE run_id = %s", (run,))
    assert advance(db, run, "intro", "offer", {"intro": 11}) == {"result": "ok", "step": "offer"}
    assert advance(db, run, "offer", "card", {"offer": 12, "card": 13}) == {"result": "ok", "step": "card"}
    step, state, _, ids, *_ = row(db, run)
    assert (step, state, ids) == ("card", "active", {"intro": 11, "offer": 12, "card": 13})
    assert rpc(db, "SELECT expires_at > now() + interval '29 minutes' FROM public.t_survey_run") is True


def test_advance_same_step_records_ids_and_null_ids_are_allowed(db):
    run = started(db)
    assert advance(db, run, "intro", "intro", {"intro": 5}) == {"result": "ok", "step": "intro"}
    assert advance(db, run, "intro", "intro") == {"result": "ok", "step": "intro"}
    assert row(db, run)[3] == {"intro": 5}


def test_advance_check_order(db):
    run = started(db)
    assert advance(db, 999999, "intro", "offer") == {"result": "unknown_run"}
    assert advance(db, run, "intro", "offer", tuid=T2) == {"result": "not_owner"}
    assert advance(db, run, "offer", "card") == {"result": "stale", "step": "intro"}
    assert advance(db, run, "intro", "offer")["result"] == "ok"
    assert advance(db, run, "intro", "offer") == {"result": "stale", "step": "offer"}     # a double tap
    expire(db, run)
    assert advance(db, run, "offer", "card") == {"result": "expired", "step": "offer"}      # expired is checked before stale
    assert row(db, run)[1:3] == ("abandoned", "expired")
    assert advance(db, run, "offer", "card")["result"] == "not_active"
    # not_owner beats not_active, and not_active beats stale
    assert advance(db, run, "x", "card", tuid=T2) == {"result": "not_owner"}
    assert advance(db, run, "x", "card")["result"] == "not_active"


@pytest.mark.parametrize("bad", ["intr0", "done", "", "OFFER", None])
def test_advance_bad_step_is_refused_before_anything_changes(db, bad):
    run = started(db)
    before = row(db, run)
    assert advance(db, run, "intro", bad) == {"result": "bad_step"}
    assert advance(db, 999999, "intro", bad) == {"result": "bad_step"}      # even for an unknown run
    assert row(db, run) == before


@pytest.mark.parametrize("step", ["intro", "offer", "card", "pickup", "dropoff", "question"])
def test_advance_accepts_every_demo_step(db, step):
    run = started(db)
    assert advance(db, run, "intro", step) == {"result": "ok", "step": step}


def test_advance_expired_before_stale(db):
    run = started(db)
    expire(db, run)
    assert advance(db, run, "wrong", "offer")["result"] == "expired"


# ---- answer -----------------------------------------------------------------------------------------------------------

def test_answer_recorded_completes_the_run(db):
    run = at_question(db)
    out = answer(db, run, opt="n")
    assert out == {"result": "recorded", "qid": "q1", "opt": "n", "label": "No", "run_no": 1, "rider_id": R1, "rider_name": "Ann"}
    step, state, _, _, answers, done, *_ = row(db, run)
    assert (step, state, done is not None, answers["q1"]["opt"], bool(answers["q1"]["at"])) == ("done", "completed", True, "n", True)


def test_answer_first_tap_is_final_in_any_state(db):
    run = at_question(db)
    answer(db, run, opt="y")
    assert answer(db, run, opt="n") == {"result": "already_answered", "qid": "q1", "opt": "y", "label": "Yes", "run_no": 1, "rider_id": R1, "rider_name": "Ann"}
    expire(db, run)
    assert answer(db, run, opt="n")["result"] == "already_answered"      # completed run, still reports the stored answer


def test_answer_check_order(db):
    run = started(db)
    assert answer(db, 999999) == {"result": "unknown_run"}
    assert answer(db, run, tuid=T2) == {"result": "not_owner"}
    assert answer(db, run) == {"result": "stale", "step": "intro"}                        # active, not at the question yet
    advance(db, run, "intro", "question")
    assert answer(db, run, qid="zz")["result"] == "unknown_question"
    assert answer(db, run, opt="zz") == {"result": "unknown_option", "qid": "q1", "opt": "zz"}
    assert row(db, run)[1] == "active"                                                    # nothing recorded
    expire(db, run)
    assert answer(db, run, qid="zz") == {"result": "expired"}                             # expired before the question checks
    assert row(db, run)[1:3] == ("abandoned", "expired")
    assert answer(db, run)["result"] == "not_active"


def test_answer_not_active_after_abandon_and_stale_before_unknown_question(db):
    run = started(db)
    assert answer(db, run, qid="zz")["result"] == "stale"
    abandon(db, run)
    assert answer(db, run)["result"] == "not_active"


# ---- abandon ----------------------------------------------------------------------------------------------------------

def test_abandon_results(db):
    run = started(db)
    assert abandon(db, 999999) == {"result": "unknown_run"}
    assert abandon(db, run, tuid=T2) == {"result": "not_owner"}
    assert abandon(db, run, "live_job") == {"result": "abandoned"}
    assert row(db, run)[1:3] == ("abandoned", "live_job")
    assert abandon(db, run, "again") == {"result": "not_active"}
    assert row(db, run)[2] == "live_job"
    done = at_question(db)
    answer(db, done)
    assert abandon(db, done)["result"] == "not_active"


# ---- report -----------------------------------------------------------------------------------------------------------

def test_report_unknown_and_wrong_kind(db):
    assert report(db) == {"result": "unknown_survey"}
    rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, NULL, 'x')", (SLUG, json.dumps(INVITE_DEF)))
    assert report(db) == {"result": "wrong_kind"}


def test_report_empty_demo(db):
    start(db)
    abandon(db, rpc(db, "SELECT run_id FROM public.t_survey_run"))
    out = report(db)
    assert out["result"] == "ok" and out["survey"]["slug"] == SLUG and out["survey"]["kind"] == "guided_demo"
    assert out["counts"] == {"riders": 1, "runs": 1, "completed_runs": 0, "in_progress": 0, "latest_yes": 0, "latest_no": 0, "invited": 0, "invited_not_run": 0}
    assert out["riders"][0]["latest_answer"] is None and out["riders"][0]["active"] is False


def test_report_latest_answer_runs_and_active(db):
    r1 = at_question(db)
    answer(db, r1, opt="n")                       # Ann: first run No ...
    r2 = at_question(db)
    answer(db, r2, opt="y")                       # ... latest completed run Yes
    started(db)                                   # run 3 in progress (not completed, ignored for latest_answer)
    b1 = at_question(db, T2)
    answer(db, b1, opt="n", tuid=T2)              # Bob: No
    out = report(db)
    by = {r["rider_id"]: r for r in out["riders"]}
    assert [r["rider_id"] for r in out["riders"]] == [R1, R2]
    assert (by[R1]["name"], by[R1]["runs"], by[R1]["completed_runs"], by[R1]["latest_answer"], by[R1]["active"]) == ("Ann", 3, 2, "y", True)
    assert by[R1]["latest_answer_at"] and by[R1]["last_started_at"]
    assert (by[R2]["runs"], by[R2]["completed_runs"], by[R2]["latest_answer"], by[R2]["active"]) == (1, 1, "n", False)
    assert out["counts"] == {"riders": 2, "runs": 4, "completed_runs": 3, "in_progress": 1, "latest_yes": 1, "latest_no": 1, "invited": 0, "invited_not_run": 0}


def test_report_expired_active_run_is_not_in_progress(db):
    run = started(db)
    expire(db, run)
    out = report(db)
    assert out["counts"]["in_progress"] == 0 and out["riders"][0]["active"] is False


def test_report_joins_the_invite_survey_and_lists_invited_riders_who_never_ran(db):
    sid = rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, NULL, 'x')", (INVITE, json.dumps(INVITE_DEF)))["survey_id"]
    rpc(db, "SELECT public.t_survey_add_recipients(%s, %s)", (sid, [R1, R2]))
    for ref in (R1, R2):
        rpc(db, "SELECT public.t_survey_mark_sent(%s, %s, '{}'::jsonb)", (sid, ref))
    run = at_question(db)
    answer(db, run, opt="y")
    out = report(db, INVITE)
    by = {r["rider_id"]: r for r in out["riders"]}
    assert (by[R1]["invited"], by[R1]["runs"], by[R1]["latest_answer"]) == (True, 1, "y")
    assert (by[R2]["invited"], by[R2]["runs"], by[R2]["latest_answer"], by[R2]["name"], by[R2]["active"]) == (True, 0, None, "Bob", False)
    assert out["counts"]["invited"] == 2 and out["counts"]["invited_not_run"] == 1 and out["counts"]["riders"] == 1
    assert report(db)["counts"]["invited"] == 0 and [r["rider_id"] for r in report(db)["riders"]] == [R1]
    assert report(db, "no-such-invite")["counts"]["invited"] == 0


def test_report_counts_only_sent_invites(db):
    sid = rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, NULL, 'x')", (INVITE, json.dumps(INVITE_DEF)))["survey_id"]
    rpc(db, "SELECT public.t_survey_add_recipients(%s, %s)", (sid, [R1, R2]))
    rpc(db, "SELECT public.t_survey_mark_sent(%s, %s, '{}'::jsonb)", (sid, R1))      # R2 stays pending
    start(db)
    out = report(db, INVITE)
    assert out["counts"]["invited"] == 1 and {r["rider_id"]: r["invited"] for r in out["riders"]} == {R1: True}


# ---- wrong_kind on the plain-survey RPCs ------------------------------------------------------------------------------

def test_plain_survey_rpcs_refuse_a_demo(db):
    sid = start(db)["survey_id"]
    out = rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, NULL, 'x')", (SLUG, json.dumps(INVITE_DEF)))
    assert out == {"result": "wrong_kind", "survey_id": sid}
    assert rpc(db, "SELECT definition ->> 'kind' FROM public.t_survey") == "guided_demo"      # unchanged
    assert rpc(db, "SELECT public.t_survey_add_recipients(%s, %s)", (sid, [R1])) == {"result": "wrong_kind"}
    assert rpc(db, "SELECT public.t_survey_pending(%s)", (sid,)) == {"result": "wrong_kind"}
    assert rpc(db, "SELECT count(*) FROM public.t_survey_recipient") == 0


def test_plain_survey_report_includes_kind(db):
    rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, NULL, 'x')", (INVITE, json.dumps(INVITE_DEF)))
    out = rpc(db, "SELECT public.t_survey_report(%s)", (INVITE,))
    assert out["survey"]["kind"] == "survey"
    start(db)
    assert rpc(db, "SELECT public.t_survey_report(%s)", (SLUG,))["survey"]["kind"] == "guided_demo"


# ---- grants and structure ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sig", [
    "public.t_survey_run_start(text, jsonb, text, bigint, text)",
    "public.t_survey_run_active(text, bigint)",
    "public.t_survey_run_advance(bigint, bigint, text, text, jsonb)",
    "public.t_survey_run_answer(bigint, bigint, text, text)",
    "public.t_survey_run_abandon(bigint, bigint, text)",
    "public.t_survey_run_report(text, text)",
])
def test_run_functions_are_service_role_only(db, sig):
    for role in ("anon", "authenticated"):
        assert rpc(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, sig)) is False
    assert rpc(db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (sig,)) is True


def test_run_table_is_service_role_only_with_rls(db):
    for role in ("anon", "authenticated"):
        assert rpc(db, "SELECT has_table_privilege(%s, 'public.t_survey_run', 'SELECT')", (role,)) is False
    assert rpc(db, "SELECT has_table_privilege('service_role', 'public.t_survey_run', 'SELECT')") is True
    assert rpc(db, "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.t_survey_run'::regclass") is True


def test_deleting_a_survey_cascades_to_runs(db):
    started(db)
    db.execute("DELETE FROM public.t_survey")
    assert rpc(db, "SELECT count(*) FROM public.t_survey_run") == 0


def test_run_state_check_constraint(db):
    run = started(db)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE public.t_survey_run SET state = 'bogus' WHERE run_id = %s", (run,))


def test_kind_check_constraint(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO public.t_survey (slug, bot_key, audience, kind, definition) VALUES ('kind-bad', 'rider', 'rider', 'other', '{}')")


# ---- concurrency: two connections, real locks ---------------------------------------------------------------------------
def _two_connections():
    import os
    import threading

    uri = os.environ["ORDELO_TEST_DB_URI"]
    conns = [psycopg.connect(uri, autocommit=True) for _ in range(2)]
    barrier = threading.Barrier(2)

    def run_both(sqls):
        """Run one statement per connection at the same moment; returns the two jsonb results (or the raised error)."""
        out = [None, None]

        def work(i):
            sql, args = sqls[i]
            barrier.wait()
            try:
                out[i] = conns[i].execute(sql, args).fetchone()[0]
            except Exception as e:  # noqa: BLE001 - reported to the assertion
                out[i] = e

        threads = [threading.Thread(target=work, args=(i,)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        return out

    return conns, run_both


def test_two_concurrent_starts_for_one_rider_leave_exactly_one_active_run(db):
    conns, run_both = _two_connections()
    try:
        sql = "SELECT public.t_survey_run_start(%s, %s::jsonb, %s, %s, 'tester')"
        args = (SLUG, json.dumps(DEMO), SHA, T1)
        for _ in range(5):
            out = run_both([(sql, args), (sql, args)])
            assert [o["result"] for o in out] == ["started", "started"], out
        assert rpc(db, "SELECT count(*) FROM public.t_survey_run WHERE state = 'active' AND tuid = %s", (T1,)) == 1
        assert rpc(db, "SELECT count(*) FROM public.t_survey_run WHERE tuid = %s", (T1,)) == 10
        assert rpc(db, "SELECT count(DISTINCT run_no) FROM public.t_survey_run WHERE tuid = %s", (T1,)) == 10  # no duplicate run_no
        assert rpc(db, "SELECT count(*) FROM public.t_survey") == 1
        assert rpc(db, "SELECT count(*) FROM public.t_survey_run WHERE abandon_reason = 'restarted'") == 9
    finally:
        for c in conns:
            c.close()


def test_two_concurrent_advances_from_the_same_step_let_exactly_one_win(db):
    conns, run_both = _two_connections()
    try:
        sql = "SELECT public.t_survey_run_advance(%s, %s, 'intro', 'offer', %s::jsonb)"
        for tuid in (T1, T2):
            run = started(db, tuid)
            out = run_both([(sql, (run, tuid, json.dumps({"a": 1}))), (sql, (run, tuid, json.dumps({"b": 2})))])
            results = sorted(o["result"] for o in out)
            assert results == ["ok", "stale"], out
            step, _state, _reason, ids, *_ = row(db, run)
            assert step == "offer" and len(ids) == 1         # only the winner's ids were merged
    finally:
        for c in conns:
            c.close()


def test_two_concurrent_answers_record_one_and_the_other_sees_it(db):
    conns, run_both = _two_connections()
    try:
        run = at_question(db)
        sql = "SELECT public.t_survey_run_answer(%s, %s, 'q1', %s)"
        out = run_both([(sql, (run, T1, "y")), (sql, (run, T1, "n"))])
        assert sorted(o["result"] for o in out) == ["already_answered", "recorded"], out
        recorded = next(o for o in out if o["result"] == "recorded")
        assert next(o for o in out if o["result"] == "already_answered")["opt"] == recorded["opt"]
    finally:
        for c in conns:
            c.close()
