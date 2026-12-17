"""Telegram surveys on isolated Postgres: telegram/t_surveys.sql (two tables and eleven RPCs).

Python wrapper: ordelo_surveys/storage.py. Phones are fake (Ofcom drama range).
"""

import json

import pytest

from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

R1, R2, R3, R4 = "447700900001", "447700900002", "447700900003", "447700900004"
T1, T2 = 990000000101, 990000000102
SLUG = "golive-readiness-test"

DEFINITION = {
    "messages": [
        {"id": "m1", "text": "<b>We go live</b>"},
        {"id": "q1", "text": "Clear sound?", "options": [{"key": "y", "label": "Yes"}, {"key": "n", "label": "No"}]},
        {"id": "q2", "text": "Ready?", "options": [{"key": "y", "label": "Ready"}]},
    ],
    "reminder_text": "Please tap a button.",
}


@pytest.fixture(autouse=True)
def clean(db):
    db.execute("TRUNCATE public.t_survey, public.t_survey_recipient, public.rider_master RESTART IDENTITY CASCADE")
    for rid, name, tuid in ((R1, "Ann", T1), (R2, "Bob", T2)):
        db.execute("INSERT INTO public.rider_master (rider_id, rider_name, vehicle_type, town, status, tuid, tcid, channel)"
                   " VALUES (%s, %s, 'bike', 'Testtown', 'active', %s, %s, 'telegram')", (rid, name, tuid, tuid))
    db.execute("INSERT INTO public.rider_master (rider_id, rider_name, vehicle_type, town, status) VALUES (%s, 'Cy', 'bike', 'T', 'active')", (R3,))


def rpc(db, sql, args=()):
    return fetch_one(db, sql, args)


def upsert(db, definition=DEFINITION, slug=SLUG, bot="rider", aud="rider", closes=None):
    return rpc(db, "SELECT public.t_survey_upsert(%s, %s, %s, %s::jsonb, %s, 'tester')", (slug, bot, aud, json.dumps(definition), closes))


def survey(db, definition=DEFINITION, **kw):
    out = upsert(db, definition, **kw)
    assert out["result"] in ("created", "updated", "unchanged")
    return out["survey_id"]


def add(db, sid, refs):
    return rpc(db, "SELECT public.t_survey_add_recipients(%s, %s)", (sid, refs))


def respond(db, sid, tuid, qid, opt):
    return rpc(db, "SELECT public.t_survey_respond(%s, %s, %s, %s)", (sid, tuid, qid, opt))


def ready(db, refs=(R1, R2)):
    sid = survey(db)
    add(db, sid, list(refs))
    return sid


def recipient(db, sid, ref):
    return db.execute("SELECT send_state, send_error, message_ids, answers, reminder_count FROM public.t_survey_recipient"
                      " WHERE survey_id = %s AND recipient_ref = %s", (sid, ref)).fetchone()


# ---- upsert -----------------------------------------------------------------------------------------------------------

def test_upsert_creates_then_is_unchanged_then_updates_deadline(db):
    first = upsert(db)
    assert first["result"] == "created" and isinstance(first["survey_id"], int)
    assert upsert(db) == {"result": "unchanged", "survey_id": first["survey_id"]}
    assert upsert(db, closes="2099-01-01T00:00:00Z")["result"] == "updated"
    assert rpc(db, "SELECT created_by FROM public.t_survey") == "tester"


def test_upsert_updates_definition_while_everyone_is_pending(db):
    sid = ready(db)
    changed = {**DEFINITION, "reminder_text": "New wording"}
    assert upsert(db, changed) == {"result": "updated", "survey_id": sid}
    assert rpc(db, "SELECT definition ->> 'reminder_text' FROM public.t_survey") == "New wording"


def test_upsert_locks_the_definition_once_anything_was_sent(db):
    sid = ready(db)
    assert rpc(db, "SELECT public.t_survey_mark_sent(%s, %s, '{}'::jsonb)", (sid, R1))["result"] == "ok"
    changed = {**DEFINITION, "reminder_text": "New wording"}
    out = rpc(db, "SELECT public.t_survey_upsert(%s, 'rider', 'rider', %s::jsonb, '2099-01-01T00:00:00Z', 'x')", (SLUG, json.dumps(changed)))
    assert out == {"result": "definition_locked", "survey_id": sid}
    assert rpc(db, "SELECT definition ->> 'reminder_text' FROM public.t_survey") == "Please tap a button."
    assert rpc(db, "SELECT closes_at IS NOT NULL FROM public.t_survey") is True   # the deadline may still change


@pytest.mark.parametrize("bot, aud", [("rest_admin", "restaurant_admin"), ("rider", "restaurant_admin"), ("other", "rider")])
def test_upsert_unsupported_audience(db, bot, aud):
    assert upsert(db, bot=bot, aud=aud) == {"result": "unsupported_audience"}


def test_restaurant_bot_survey_cannot_be_answered_on_rider_bot(db):
    sid = survey(db, bot="rest_admin")
    assert upsert(db, bot="rider")["result"] == "definition_locked"
    add(db, sid, [R1])
    assert respond(db, sid, T1, "q1", "y")["result"] == "unknown_survey"
    assert recipient(db, sid, R1)[3] == {}
    sql = "SELECT public.t_survey_respond(%s, %s, %s, %s, 'rest_admin')"
    assert rpc(db, sql, (sid, T1, "q1", "n"))["result"] == "recorded"
    assert rpc(db, sql, (sid, T1, "q1", "y"))["opt"] == "n"
    assert recipient(db, sid, R1)[3]["q1"]["opt"] == "n"


def _msgs(*msgs, **extra):
    return {"messages": list(msgs), **extra}


Q = {"id": "q1", "text": "T", "options": [{"key": "y", "label": "Yes"}]}


def test_demo_button_is_stored_with_the_question(db):
    button = {"label": "Try the demo now", "target": "rider_demo"}
    survey(db, _msgs({**Q, "demo_button": button}), bot="rest_admin")
    assert rpc(db, "SELECT definition -> 'messages' -> 0 -> 'demo_button' FROM public.t_survey") == button


@pytest.mark.parametrize("definition", [
    {},                                                                  # no messages
    _msgs(),                                                             # empty
    {"messages": "x"},
    _msgs({"id": "M1", "text": "T"}),                                    # uppercase id
    _msgs({"id": "toolongid1", "text": "T"}),                            # 9 chars
    _msgs({"id": "a-b", "text": "T"}),
    _msgs({"text": "T"}),                                                # no id
    _msgs({"id": "m1", "text": "T"}, {"id": "m1", "text": "U"}),         # duplicate id
    _msgs({"id": "m1", "text": "  "}),                                   # blank text
    _msgs({"id": "m1"}),                                                 # no text
    _msgs({"id": "q1", "text": "T", "options": []}),                     # no options
    _msgs({"id": "q1", "text": "T", "options": [{"key": str(i), "label": "L"} for i in range(7)]}),   # 7 options
    _msgs({"id": "q1", "text": "T", "options": [{"key": "Y", "label": "L"}]}),                         # bad key
    _msgs({"id": "q1", "text": "T", "options": [{"key": "y", "label": "A"}, {"key": "y", "label": "B"}]}),   # dup key
    _msgs({"id": "q1", "text": "T", "options": [{"key": "y", "label": ""}]}),                          # empty label
    _msgs(Q, reminder_text=5),
    _msgs({**Q, "demo_button": {"label": "Try it", "target": "restaurant_demo"}}),
    _msgs({**Q, "demo_button": {"label": " ", "target": "rider_demo"}}),
    _msgs(Q, reminder_text=""),                                          # empty reminder
    _msgs(Q, reminder_text="  \t\n"),                                   # whitespace-only reminder
    _msgs({"id": "q1\n", "text": "T"}),                                  # id with a trailing newline (fullmatch)
    _msgs({"id": "m1", "text": "\t\n "}),                               # tab/newline-only text
    _msgs({"id": "q1", "text": "T", "options": [{"key": "y\n", "label": "L"}]}),       # key with a trailing newline
    _msgs({"id": "q1", "text": "T", "options": [{"key": "y", "label": "\t"}]}),        # tab-only label
])
def test_upsert_rejects_invalid_definitions_with_an_error(db, definition):
    out = upsert(db, definition)
    assert out["result"] == "invalid_definition" and out["error"]
    assert rpc(db, "SELECT count(*) FROM public.t_survey") == 0


def test_reminder_text_may_be_absent_or_json_null(db):
    assert upsert(db, _msgs(Q), slug="rem-absent")["result"] == "created"
    assert upsert(db, _msgs(Q, reminder_text=None), slug="rem-null")["result"] == "created"
    assert upsert(db, _msgs(Q, reminder_text="Hi"), slug="rem-text")["result"] == "created"


def test_upsert_rejects_a_bad_slug(db):
    assert upsert(db, slug="Bad Slug")["result"] == "invalid_definition"


def test_six_options_are_accepted(db):
    q = {"id": "q1", "text": "T", "options": [{"key": f"k{i}", "label": "L"} for i in range(6)]}
    assert upsert(db, _msgs(q))["result"] == "created"


# ---- add_recipients ---------------------------------------------------------------------------------------------------

def test_add_recipients_classifies_every_ref(db):
    sid = survey(db)
    assert add(db, sid, [R1, R3, "447700900999", R1]) == {
        "result": "ok", "added": [R1], "existing": [], "not_linked": [R3], "unknown": ["447700900999"], "duplicate_tuid": []}
    again = add(db, sid, [R1, R2])
    assert again["added"] == [R2] and again["existing"] == [R1]
    row = db.execute("SELECT tuid, tcid, send_state FROM public.t_survey_recipient WHERE recipient_ref = %s", (R1,)).fetchone()
    assert row == (T1, T1, "pending")


def test_add_recipients_reports_a_tuid_held_by_another_recipient(db):
    # rider_master.tuid is unique today, so the clash is built from a recipient registered earlier under another ref
    sid = survey(db)
    db.execute("INSERT INTO public.t_survey_recipient (survey_id, recipient_ref, tuid, tcid) VALUES (%s, %s, %s, %s)", (sid, R4, T1, T1))
    out = add(db, sid, [R1, R2])  # R1's tuid is held by R4
    assert out["added"] == [R2] and out["duplicate_tuid"] == [R1] and out["existing"] == []
    assert rpc(db, "SELECT count(*) FROM public.t_survey_recipient") == 2
    again = add(db, sid, [R1, R2])  # R2 is a true re-registration, R1 still a duplicate
    assert again["existing"] == [R2] and again["duplicate_tuid"] == [R1] and again["added"] == []


def test_add_recipients_never_updates_an_existing_row(db):
    sid = ready(db, [R1])
    db.execute("UPDATE public.t_survey_recipient SET send_state = 'sent' WHERE recipient_ref = %s", (R1,))
    db.execute("UPDATE public.rider_master SET tuid = 5, tcid = 5 WHERE rider_id = %s", (R1,))
    add(db, sid, [R1])
    assert db.execute("SELECT tuid, send_state FROM public.t_survey_recipient").fetchone() == (T1, "sent")


def test_add_recipients_unknown_survey_and_closed(db):
    assert rpc(db, "SELECT public.t_survey_add_recipients(999, %s)", ([R1],)) == {"result": "unknown_survey"}
    sid = survey(db)
    rpc(db, "SELECT public.t_survey_close(%s)", (sid,))
    assert add(db, sid, [R1]) == {"result": "closed", "added": [], "existing": [], "not_linked": [], "unknown": [], "duplicate_tuid": []}
    assert rpc(db, "SELECT count(*) FROM public.t_survey_recipient") == 0


# ---- pending / mark_sent / mark_failed / retry ------------------------------------------------------------------------

def test_pending_lists_only_pending_recipients_in_order(db):
    sid = ready(db, [R2, R1])
    out = rpc(db, "SELECT public.t_survey_pending(%s)", (sid,))
    assert out["result"] == "ok" and out["survey_id"] == sid and out["definition"] == DEFINITION
    assert out["recipients"] == [{"recipient_ref": R1, "tuid": T1, "tcid": T1}, {"recipient_ref": R2, "tuid": T2, "tcid": T2}]
    rpc(db, "SELECT public.t_survey_mark_sent(%s, %s, '{}'::jsonb)", (sid, R1))
    assert [r["recipient_ref"] for r in rpc(db, "SELECT public.t_survey_pending(%s)", (sid,))["recipients"]] == [R2]


def test_pending_unknown_and_closed(db):
    assert rpc(db, "SELECT public.t_survey_pending(999)") == {"result": "unknown_survey"}
    sid = survey(db)
    rpc(db, "SELECT public.t_survey_close(%s)", (sid,))
    assert rpc(db, "SELECT public.t_survey_pending(%s)", (sid,))["result"] == "closed"


def test_mark_sent_results_and_message_ids(db):
    sid = ready(db, [R1])
    sql = "SELECT public.t_survey_mark_sent(%s, %s, %s::jsonb)"
    assert rpc(db, sql, (sid, "nobody", "{}"))["result"] == "unknown_recipient"
    assert rpc(db, sql, (sid, R1, json.dumps({"m1": 101, "q1": 102})))["result"] == "ok"
    state, err, ids, _, _ = recipient(db, sid, R1)
    assert (state, err, ids) == ("sent", None, {"m1": 101, "q1": 102})
    assert rpc(db, "SELECT sent_at IS NOT NULL FROM public.t_survey_recipient") is True
    assert rpc(db, sql, (sid, R1, "{}"))["result"] == "not_pending"


def test_mark_failed_results_truncation_and_retry(db):
    sid = ready(db, [R1, R2])
    sql = "SELECT public.t_survey_mark_failed(%s, %s, %s, %s::jsonb)"
    assert rpc(db, sql, (sid, "nobody", "e", "{}"))["result"] == "unknown_recipient"
    assert rpc(db, sql, (sid, R1, "x" * 900, json.dumps({"m1": 7})))["result"] == "ok"
    state, err, ids, _, _ = recipient(db, sid, R1)
    assert state == "failed" and len(err) == 500 and ids == {"m1": 7}
    assert rpc(db, sql, (sid, R1, "again", "{}"))["result"] == "not_pending"
    assert rpc(db, "SELECT public.t_survey_pending(%s)", (sid,))["recipients"] == [{"recipient_ref": R2, "tuid": T2, "tcid": T2}]
    assert rpc(db, "SELECT public.t_survey_retry_failed(%s)", (sid,)) == {"result": "ok", "reset": 1}
    state, err, ids, _, _ = recipient(db, sid, R1)
    assert (state, err, ids) == ("pending", None, {"m1": 7})
    assert rpc(db, "SELECT public.t_survey_retry_failed(%s)", (sid,)) == {"result": "ok", "reset": 0}
    assert rpc(db, "SELECT public.t_survey_retry_failed(999)") == {"result": "unknown_survey"}


# ---- respond ----------------------------------------------------------------------------------------------------------

def test_respond_records_and_the_first_tap_is_final(db):
    sid = ready(db)
    assert respond(db, sid, T1, "q1", "y") == {"result": "recorded", "qid": "q1", "opt": "y", "label": "Yes"}
    assert respond(db, sid, T1, "q1", "n") == {"result": "already_answered", "qid": "q1", "opt": "y", "label": "Yes"}
    assert recipient(db, sid, R1)[3]["q1"]["opt"] == "y"
    assert rpc(db, "SELECT first_responded_at IS NOT NULL FROM public.t_survey_recipient WHERE recipient_ref = %s", (R1,)) is True
    assert rpc(db, "SELECT first_responded_at IS NULL FROM public.t_survey_recipient WHERE recipient_ref = %s", (R2,)) is True
    assert respond(db, sid, T1, "q2", "y")["result"] == "recorded"   # questions are independent


def test_respond_validation_results(db):
    sid = ready(db)
    assert respond(db, 999, T1, "q1", "y") == {"result": "unknown_survey"}
    assert respond(db, sid, 12345, "q1", "y") == {"result": "not_recipient"}
    assert respond(db, sid, T1, "zz", "y")["result"] == "unknown_question"
    assert respond(db, sid, T1, "m1", "y")["result"] == "unknown_question"   # a plain message is not a question
    assert respond(db, sid, T1, "q1", "zz")["result"] == "unknown_option"
    assert recipient(db, sid, R1)[3] == {}


def test_respond_not_recipient_for_another_surveys_rider(db):
    other = survey(db, slug="other-survey")
    sid = ready(db, [R1])
    add(db, other, [R2])
    assert respond(db, sid, T2, "q1", "y") == {"result": "not_recipient"}


def test_respond_closed_via_closed_at_records_nothing(db):
    sid = ready(db)
    assert rpc(db, "SELECT public.t_survey_close(%s)", (sid,)) == {"result": "closed"}
    assert respond(db, sid, T1, "q1", "y") == {"result": "closed"}
    assert recipient(db, sid, R1)[3] == {}


def test_respond_closed_via_closes_at_in_the_past(db):
    sid = ready(db)
    db.execute("UPDATE public.t_survey SET closes_at = now() - interval '1 minute'")
    assert respond(db, sid, T1, "q1", "y") == {"result": "closed"}
    assert recipient(db, sid, R1)[3] == {}


def test_respond_future_deadline_is_open(db):
    sid = ready(db)
    db.execute("UPDATE public.t_survey SET closes_at = now() + interval '1 day'")
    assert respond(db, sid, T1, "q1", "y")["result"] == "recorded"


def test_already_answered_still_reports_after_close_and_closed_check_runs_before_question_checks(db):
    sid = ready(db)
    respond(db, sid, T1, "q1", "n")
    rpc(db, "SELECT public.t_survey_close(%s)", (sid,))
    assert respond(db, sid, T1, "q1", "y") == {"result": "already_answered", "qid": "q1", "opt": "n", "label": "No"}
    assert respond(db, sid, T1, "zz", "y") == {"result": "closed"}


def test_respond_accepted_from_a_failed_or_pending_row(db):
    sid = ready(db, [R1, R2])
    rpc(db, "SELECT public.t_survey_mark_failed(%s, %s, 'e', '{}'::jsonb)", (sid, R1))
    assert respond(db, sid, T1, "q1", "y")["result"] == "recorded"
    assert respond(db, sid, T2, "q1", "y")["result"] == "recorded"


# ---- remind -----------------------------------------------------------------------------------------------------------

def test_remind_targets_and_mark_reminded(db):
    sid = ready(db, [R1, R2])
    assert rpc(db, "SELECT public.t_survey_remind_targets(%s)", (sid,))["recipients"] == []   # nothing sent yet
    for ref in (R1, R2):
        rpc(db, "SELECT public.t_survey_mark_sent(%s, %s, '{}'::jsonb)", (sid, ref))
    respond(db, sid, T1, "q1", "y")
    out = rpc(db, "SELECT public.t_survey_remind_targets(%s)", (sid,))
    assert out["result"] == "ok" and out["definition"] == DEFINITION
    assert out["recipients"] == [{"recipient_ref": R1, "tuid": T1, "tcid": T1, "unanswered": ["q2"]},
                                 {"recipient_ref": R2, "tuid": T2, "tcid": T2, "unanswered": ["q1", "q2"]}]
    respond(db, sid, T1, "q2", "y")
    assert [r["recipient_ref"] for r in rpc(db, "SELECT public.t_survey_remind_targets(%s)", (sid,))["recipients"]] == [R2]

    sql = "SELECT public.t_survey_mark_reminded(%s, %s, %s::jsonb)"
    assert rpc(db, sql, (sid, R2, json.dumps({"r1": 150, "q1#2": 151})))["result"] == "ok"
    assert rpc(db, sql, (sid, R2, json.dumps({"r2": 160})))["result"] == "ok"
    assert rpc(db, sql, (sid, "nobody", "{}"))["result"] == "unknown_recipient"
    _, _, ids, _, count = recipient(db, sid, R2)
    assert count == 2 and ids == {"r1": 150, "q1#2": 151, "r2": 160}
    assert rpc(db, "SELECT reminded_at IS NOT NULL FROM public.t_survey_recipient WHERE recipient_ref = %s", (R2,)) is True


def test_remind_targets_unknown_and_closed(db):
    assert rpc(db, "SELECT public.t_survey_remind_targets(999)") == {"result": "unknown_survey"}
    sid = survey(db)
    rpc(db, "SELECT public.t_survey_close(%s)", (sid,))
    assert rpc(db, "SELECT public.t_survey_remind_targets(%s)", (sid,))["result"] == "closed"


# ---- close ------------------------------------------------------------------------------------------------------------

def test_close_results(db):
    sid = survey(db)
    assert rpc(db, "SELECT public.t_survey_close(%s)", (sid,)) == {"result": "closed"}
    assert rpc(db, "SELECT public.t_survey_close(%s)", (sid,)) == {"result": "already_closed"}
    assert rpc(db, "SELECT public.t_survey_close(999)") == {"result": "unknown_survey"}


# ---- report -----------------------------------------------------------------------------------------------------------

def test_report_counts_and_rows(db):
    sid = survey(db)
    db.execute("INSERT INTO public.rider_master (rider_id, rider_name, vehicle_type, town, status, tuid, tcid) VALUES (%s, 'Di', 'bike', 'T', 'active', 3, 3)", (R4,))
    add(db, sid, [R1, R2, R4])
    rpc(db, "SELECT public.t_survey_mark_sent(%s, %s, '{}'::jsonb)", (sid, R1))
    rpc(db, "SELECT public.t_survey_mark_sent(%s, %s, '{}'::jsonb)", (sid, R2))
    rpc(db, "SELECT public.t_survey_mark_failed(%s, %s, 'blocked', '{}'::jsonb)", (sid, R4))
    respond(db, sid, T1, "q1", "y")
    out = rpc(db, "SELECT public.t_survey_report(%s)", (SLUG,))
    assert out["result"] == "ok"
    assert out["counts"] == {"recipients": 3, "pending": 0, "sent": 2, "failed": 1, "responded": 1, "no_response": 1}
    assert out["survey"]["is_open"] is True and out["survey"]["slug"] == SLUG and out["survey"]["definition"] == DEFINITION
    assert out["survey"]["survey_id"] == sid and out["survey"]["closed_at"] is None
    by = {r["recipient_ref"]: r for r in out["recipients"]}
    assert [r["recipient_ref"] for r in out["recipients"]] == [R1, R2, R4]
    assert by[R1]["name"] == "Ann" and by[R1]["answers"]["q1"]["opt"] == "y" and by[R1]["first_responded_at"]
    assert by[R4]["send_error"] == "blocked" and by[R4]["send_state"] == "failed"
    assert by[R1]["tcid"] == T1 and by[R1]["message_ids"] == {} and by[R4]["message_ids"] is not None
    rpc(db, "SELECT public.t_survey_close(%s)", (sid,))
    assert rpc(db, "SELECT public.t_survey_report(%s)", (SLUG,))["survey"]["is_open"] is False


def test_report_unknown_and_empty(db):
    assert rpc(db, "SELECT public.t_survey_report('nope-nope')") == {"result": "unknown_survey"}
    survey(db)
    out = rpc(db, "SELECT public.t_survey_report(%s)", (SLUG,))
    assert out["recipients"] == [] and out["counts"]["recipients"] == 0


def test_report_name_is_null_when_the_rider_row_is_gone(db):
    sid = ready(db, [R1])
    db.execute("DELETE FROM public.rider_master WHERE rider_id = %s", (R1,))
    assert rpc(db, "SELECT public.t_survey_report(%s)", (SLUG,))["recipients"][0]["name"] is None
    assert sid


# ---- grants -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sig", [
    "public.t_survey_upsert(text, text, text, jsonb, timestamptz, text)",
    "public.t_survey_add_recipients(integer, text[])",
    "public.t_survey_pending(integer)",
    "public.t_survey_mark_sent(integer, text, jsonb)",
    "public.t_survey_mark_failed(integer, text, text, jsonb)",
    "public.t_survey_retry_failed(integer)",
    "public.t_survey_respond(integer, bigint, text, text)",
    "public.t_survey_remind_targets(integer)",
    "public.t_survey_mark_reminded(integer, text, jsonb)",
    "public.t_survey_close(integer)",
    "public.t_survey_report(text)",
])
def test_functions_are_service_role_only(db, sig):
    for role in ("anon", "authenticated"):
        assert rpc(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, sig)) is False
    assert rpc(db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (sig,)) is True


@pytest.mark.parametrize("table", ["public.t_survey", "public.t_survey_recipient"])
def test_tables_are_service_role_only_with_rls(db, table):
    for role in ("anon", "authenticated"):
        assert rpc(db, "SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)) is False
    assert rpc(db, "SELECT has_table_privilege('service_role', %s, 'SELECT')", (table,)) is True
    assert rpc(db, "SELECT relrowsecurity FROM pg_class WHERE oid = %s::regclass", (table,)) is True


def test_deleting_a_survey_cascades_to_recipients(db):
    ready(db)
    db.execute("DELETE FROM public.t_survey")
    assert rpc(db, "SELECT count(*) FROM public.t_survey_recipient") == 0


# ---- guided demos (kind) ----------------------------------------------------------------------------------------------

def test_new_surveys_default_to_kind_survey(db):
    upsert(db)
    assert rpc(db, "SELECT kind FROM public.t_survey") == "survey"
    assert rpc(db, "SELECT public.t_survey_report(%s)", (SLUG,))["survey"]["kind"] == "survey"


def test_survey_rpcs_return_wrong_kind_for_a_guided_demo_slug(db):
    sid = survey(db)
    db.execute("UPDATE public.t_survey SET kind = 'guided_demo'")
    assert upsert(db) == {"result": "wrong_kind", "survey_id": sid}
    assert add(db, sid, [R1]) == {"result": "wrong_kind"}
    assert rpc(db, "SELECT public.t_survey_pending(%s)", (sid,)) == {"result": "wrong_kind"}
    assert rpc(db, "SELECT public.t_survey_report(%s)", (SLUG,))["survey"]["kind"] == "guided_demo"
