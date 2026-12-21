"""ordelo_wa_support_case.sql (phase 3, Ordelo WhatsApp overwatch escalation) on isolated Postgres.

Covers every result of ordelo_wa_support_raise / claim / record / close, the purge, the partial unique index, the 5-minute
reminder boundary (4:59 vs 5:00, set inside one transaction so now() is fixed), two concurrent raises in two sessions,
the one-time claim, the recipient filter, the access check and the grants. The alert POST is the conftest net.http_post
stand-in (net.http_calls): one call per raised/reminded, with header X-Ordelo-Support and an empty body.
"""
import threading
import time

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one
from tests.sql.test_ordelo_wa_sql import CHAT, ORDER, order  # noqa: F401

pytestmark = pytest.mark.usefixtures("sql_env")

OVERWATCH = "447700900101"
OVERWATCH_B = "447700900102"
OTHER = "447700900103"
BASE = "https://support.example.test"
URL = BASE + "/customer-support/overwatch-alert"
CATEGORIES = ["human_request", "cancellation_request", "missing_delivery", "late_delivery", "wrong_or_missing_items",
              "food_quality", "address_change", "refund_request", "payment_issue", "restaurant_unreachable", "refused_delivery", "other"]


def admin(db, phone, tuid, channels=("whatsapp", "telegram"), tcid="same", name=None):
    tcid = tuid + 5000 if tcid == "same" else tcid
    tuid = tuid if tcid is not None else None  # the link is both ids or neither
    db.execute("INSERT INTO restaurant_admin (phone, channels, tuid, tcid, name) VALUES (%s, %s, %s, %s, %s)",
               (phone, list(channels), tuid, tcid, name))


@pytest.fixture(autouse=True)
def clean(db):
    def wipe():
        db.execute("DELETE FROM ordelo_wa_support_case")
        db.execute("DELETE FROM restaurant_admin WHERE phone IN (%s, %s, %s)", (OVERWATCH, OVERWATCH_B, OTHER))
        db.execute("DELETE FROM ordelo_config WHERE config_key IN ('overwatch_list', 'ORDELO_APP_URL')")
        db.execute("DELETE FROM net.http_calls WHERE url LIKE %s", (BASE + "%",))
    wipe()
    db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('overwatch_list', %s), ('ORDELO_APP_URL', %s)",
               (f"+{OVERWATCH}, {OVERWATCH_B}", BASE))
    admin(db, OVERWATCH, 9101, name="Olive Overwatch")
    yield
    wipe()


def raise_(db, sender=CHAT, order_number=None, category="late_delivery", summary=None):
    return fetch_one(db, "SELECT ordelo_wa_support_raise(%s, %s, %s, %s)", (sender, order_number, category, summary))


def posts(db):
    return db.execute("SELECT url, body, headers FROM net.http_calls WHERE url LIKE %s ORDER BY id", (BASE + "%",)).fetchall()


def row(db, case_id):
    cur = db.execute("SELECT status, alert_ticket, alert_kind, last_reminder_at, closed_at, recipients_ok, recipients_failed, "
                     "case_key, summary FROM ordelo_wa_support_case WHERE case_id = %s", (case_id,))
    return dict(zip([c.name for c in cur.description], cur.fetchone()))


def subscribe(db, order_number=ORDER, destination=CHAT, expires="now() + interval '1 hour'", stopped="NULL"):
    db.execute(f"INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at, stopped_at) "
               f"VALUES (%s, %s, {expires}, {stopped})", (order_number, destination))


# ---- raise -------------------------------------------------------------------------------------------------------

def test_raise_inserts_a_case_and_queues_one_alert(db):
    out = raise_(db, category="human_request", summary="  I want a person  ")
    assert out["result"] == "raised" and out["recipients"] == 1
    r = row(db, out["case_id"])
    assert r["status"] == "open" and r["alert_kind"] == "raise" and r["alert_ticket"] is not None
    assert r["case_key"] == f"chat:{CHAT}:human_request" and r["summary"] == "I want a person"
    [(url, body, headers)] = posts(db)
    assert url == URL and body in ({}, "{}")
    assert headers["X-Ordelo-Support"] == str(r["alert_ticket"])


def test_raise_with_a_subscribed_order_uses_the_order_in_the_key(order):  # noqa: F811
    subscribe(order)
    out = raise_(order, order_number=ORDER, category="missing_delivery")
    assert out["result"] == "raised"
    assert row(order, out["case_id"])["case_key"] == f"{ORDER}:missing_delivery"


@pytest.mark.parametrize("category", [None, "", "nonsense", "OTHER"])
def test_invalid_category_writes_nothing(db, category):
    assert raise_(db, category=category) == {"result": "invalid"}
    assert fetch_one(db, "SELECT count(*) FROM ordelo_wa_support_case") == 0 and posts(db) == []


def test_invalid_for_empty_sender(db):
    assert raise_(db, sender="  ") == {"result": "invalid"}


@pytest.mark.parametrize("category", CATEGORIES)
def test_every_category_is_accepted(db, category):
    assert raise_(db, category=category)["result"] == "raised"


def test_summary_is_trimmed_to_300_and_blank_is_null(db):
    out = raise_(db, summary="x" * 500)
    assert len(row(db, out["case_id"])["summary"]) == 300
    out2 = raise_(db, category="other", summary="   ")
    assert row(db, out2["case_id"])["summary"] is None


def test_no_access_without_a_subscription(order):  # noqa: F811
    assert raise_(order, order_number=ORDER) == {"result": "no_access"}
    assert fetch_one(order, "SELECT count(*) FROM ordelo_wa_support_case") == 0


@pytest.mark.parametrize("kwargs", [
    {"destination": "447700900999"},  # someone else's order
    {"stopped": "now()"},  # stopped
    {"expires": "now() - interval '1 minute'"},  # expired
])
def test_no_access_for_other_sender_stopped_or_expired(order, kwargs):  # noqa: F811
    subscribe(order, **kwargs)
    assert raise_(order, order_number=ORDER) == {"result": "no_access"}


def test_unavailable_without_an_eligible_recipient_writes_no_row(db):
    db.execute("DELETE FROM restaurant_admin WHERE phone = %s", (OVERWATCH,))
    assert raise_(db) == {"result": "unavailable"}
    assert fetch_one(db, "SELECT count(*) FROM ordelo_wa_support_case") == 0 and posts(db) == []


# ---- recipients --------------------------------------------------------------------------------------------------

def test_recipient_filter_is_overwatch_tcid_and_telegram_channel(db):
    admin(db, OVERWATCH_B, 9102, channels=("whatsapp",), tcid=None, name="WA only")  # overwatch, whatsapp only, no chat
    admin(db, OTHER, 9103, name="Not overwatch")  # linked telegram but not overwatch
    out = raise_(db)
    assert out["recipients"] == 1
    ticket = fetch_one(db, "SELECT alert_ticket FROM ordelo_wa_support_case WHERE case_id = %s", (out["case_id"],))
    claimed = fetch_one(db, "SELECT ordelo_wa_support_claim(%s)", (ticket,))
    assert claimed["recipients"] == [{"name": "Olive Overwatch", "tcid": 9101 + 5000}]


def test_whatsapp_channel_only_overwatch_is_excluded_even_with_a_chat(db):
    db.execute("UPDATE restaurant_admin SET channels = ARRAY['whatsapp'] WHERE phone = %s", (OVERWATCH,))
    assert raise_(db) == {"result": "unavailable"}


def test_recipients_are_read_fresh_every_time(db):
    first = raise_(db)
    admin(db, OVERWATCH_B, 9102, name="Second")
    ticket = fetch_one(db, "SELECT alert_ticket FROM ordelo_wa_support_case WHERE case_id = %s", (first["case_id"],))
    claimed = fetch_one(db, "SELECT ordelo_wa_support_claim(%s)", (ticket,))
    assert [r["name"] for r in claimed["recipients"]] == ["Olive Overwatch", "Second"]
    db.execute("UPDATE ordelo_config SET config_value = %s WHERE config_key = 'overwatch_list'", (OVERWATCH_B,))
    assert raise_(db, category="other")["recipients"] == 1  # only the second remains overwatch


# ---- reminder window ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("age, expected", [("4 minutes 59 seconds", "recent"), ("5 minutes", "reminded")])
def test_reminder_boundary_from_raised_at(db, age, expected):
    first = raise_(db)
    with db.transaction():  # one transaction: now() is the same for the UPDATE and the raise
        db.execute(f"UPDATE ordelo_wa_support_case SET raised_at = now() - interval '{age}', recipients_ok = 1 WHERE case_id = %s", (first["case_id"],))
        out = raise_(db)
    assert out["result"] == expected and out["case_id"] == first["case_id"]


@pytest.mark.parametrize("age, expected", [("4 minutes 59 seconds", "recent"), ("5 minutes", "reminded")])
def test_reminder_boundary_counts_from_last_reminder(db, age, expected):
    first = raise_(db)
    with db.transaction():
        db.execute(f"UPDATE ordelo_wa_support_case SET raised_at = now() - interval '2 hours', recipients_ok = 1, "
                   f"last_reminder_at = now() - interval '{age}' WHERE case_id = %s", (first["case_id"],))
        out = raise_(db)
    assert out["result"] == expected


def test_reminded_queues_a_fresh_ticket_and_sets_the_clock(db):
    first = raise_(db)
    old = row(db, first["case_id"])["alert_ticket"]
    db.execute("UPDATE ordelo_wa_support_case SET raised_at = now() - interval '10 minutes'")
    out = raise_(db, summary="ignored on reminder")
    assert out["result"] == "reminded" and out["recipients"] == 1 and out["case_id"] == first["case_id"]
    r = row(db, first["case_id"])
    assert r["alert_kind"] == "reminder" and r["last_reminder_at"] is not None and r["alert_ticket"] != old
    assert r["summary"] is None
    assert len(posts(db)) == 2 and posts(db)[1][2]["X-Ordelo-Support"] == str(r["alert_ticket"])


def test_recent_returns_times_and_sends_nothing(db):
    first = raise_(db)
    out = raise_(db)
    assert out["result"] == "recent" and out["case_id"] == first["case_id"]
    assert out["raised_at"] == first["raised_at"] and out["last_reminder_at"] is None
    assert len(posts(db)) == 1


def test_recent_after_a_reminder_reports_the_reminder_time(db):
    raise_(db)
    db.execute("UPDATE ordelo_wa_support_case SET raised_at = now() - interval '10 minutes'")
    assert raise_(db)["result"] == "reminded"
    out = raise_(db)
    assert out["result"] == "recent" and out["last_reminder_at"] is not None


def test_different_category_or_chat_is_a_different_case(db):
    assert raise_(db, category="late_delivery")["result"] == "raised"
    assert raise_(db, category="food_quality")["result"] == "raised"
    assert raise_(db, sender="447700900777", category="late_delivery")["result"] == "raised"


# ---- partial unique index and close ------------------------------------------------------------------------------

def test_one_open_case_per_key_but_a_closed_case_allows_a_new_one(db):
    first = raise_(db)
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO ordelo_wa_support_case (case_key, destination, category) VALUES (%s, %s, 'late_delivery')",
                   (row(db, first["case_id"])["case_key"], CHAT))
    assert fetch_one(db, "SELECT ordelo_wa_support_close(%s)", (first["case_id"],)) == {"result": "closed"}
    second = raise_(db)
    assert second["result"] == "raised" and second["case_id"] != first["case_id"]


def test_close_results_and_effects(db):
    first = raise_(db)
    assert fetch_one(db, "SELECT ordelo_wa_support_close(%s)", (first["case_id"],)) == {"result": "closed"}
    r = row(db, first["case_id"])
    assert r["status"] == "closed" and r["closed_at"] is not None and r["alert_ticket"] is None
    assert fetch_one(db, "SELECT ordelo_wa_support_close(%s)", (first["case_id"],)) == {"result": "not_open"}
    assert fetch_one(db, "SELECT ordelo_wa_support_close(gen_random_uuid())") == {"result": "not_open"}


def test_status_and_kind_and_category_checks(db):
    for bad in ("status = 'weird'", "alert_kind = 'x'", "category = 'bogus'"):
        first = raise_(db, category="other")
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(f"UPDATE ordelo_wa_support_case SET {bad} WHERE case_id = %s", (first["case_id"],))
        db.execute("DELETE FROM ordelo_wa_support_case")


# ---- claim and record --------------------------------------------------------------------------------------------

def ticket_of(db, case_id):
    return fetch_one(db, "SELECT alert_ticket FROM ordelo_wa_support_case WHERE case_id = %s", (case_id,))


def test_claim_is_one_time_and_returns_the_case(db):
    out = raise_(db, category="human_request", summary="please call")
    t = ticket_of(db, out["case_id"])
    claimed = fetch_one(db, "SELECT ordelo_wa_support_claim(%s)", (t,))
    assert claimed["result"] == "claimed"
    case = claimed["case"]
    assert case["case_id"] == str(out["case_id"]) and case["category"] == "human_request"
    assert case["summary"] == "please call" and case["kind"] == "raise" and case["order_number"] is None
    assert case["stage"] is None and case["restaurant"] is None and case["last_reminder_at"] is None
    assert "destination" not in case
    assert fetch_one(db, "SELECT ordelo_wa_support_claim(%s)", (t,)) == {"result": "not_found"}
    assert row(db, out["case_id"])["alert_ticket"] is None


def test_claim_unknown_null_and_closed_ticket_are_not_found(db):
    assert fetch_one(db, "SELECT ordelo_wa_support_claim(gen_random_uuid())") == {"result": "not_found"}
    assert fetch_one(db, "SELECT ordelo_wa_support_claim(NULL)") == {"result": "not_found"}
    out = raise_(db)
    t = ticket_of(db, out["case_id"])
    db.execute("SELECT ordelo_wa_support_close(%s)", (out["case_id"],))
    assert fetch_one(db, "SELECT ordelo_wa_support_claim(%s)", (t,)) == {"result": "not_found"}


def test_claim_of_a_reminder_has_kind_reminder_and_the_clock(db):
    out = raise_(db)
    db.execute("UPDATE ordelo_wa_support_case SET raised_at = now() - interval '10 minutes', alert_ticket = NULL")
    out2 = raise_(db)
    claimed = fetch_one(db, "SELECT ordelo_wa_support_claim(%s)", (ticket_of(db, out2["case_id"]),))
    assert claimed["case"]["kind"] == "reminder" and claimed["case"]["last_reminder_at"] is not None
    assert out["case_id"] == out2["case_id"]


def test_claim_names_the_restaurant_and_stage_for_an_order(order):  # noqa: F811
    subscribe(order)
    out = raise_(order, order_number=ORDER, category="food_quality")
    claimed = fetch_one(order, "SELECT ordelo_wa_support_claim(%s)", (ticket_of(order, out["case_id"]),))
    assert claimed["case"]["order_number"] == ORDER
    expected = fetch_one(order, "SELECT order_progress(%s)->>'display_status'", (ORDER,))
    assert expected is not None and claimed["case"]["stage"] == expected
    assert claimed["case"]["restaurant"] is None  # no STRK row yet
    order.execute("INSERT INTO restaurant_master (rest_ref, rest_name) VALUES ('STRK', 'Strikers Test') ON CONFLICT DO NOTHING")
    out2 = raise_(order, order_number=ORDER, category="other")
    again = fetch_one(order, "SELECT ordelo_wa_support_claim(%s)", (ticket_of(order, out2["case_id"]),))
    assert again["case"]["restaurant"] == fetch_one(order, "SELECT rest_name FROM restaurant_master WHERE rest_ref = 'STRK'")


def test_claim_with_no_recipients_left_returns_an_empty_list(db):
    out = raise_(db)
    db.execute("DELETE FROM restaurant_admin WHERE phone = %s", (OVERWATCH,))
    claimed = fetch_one(db, "SELECT ordelo_wa_support_claim(%s)", (ticket_of(db, out["case_id"]),))
    assert claimed["result"] == "claimed" and claimed["recipients"] == []


def test_record_adds_to_the_counters(db):
    out = raise_(db)
    assert fetch_one(db, "SELECT ordelo_wa_support_record(%s, 2, 1)", (out["case_id"],)) == {"result": "recorded"}
    assert fetch_one(db, "SELECT ordelo_wa_support_record(%s, 1, 0)", (out["case_id"],)) == {"result": "recorded"}
    assert fetch_one(db, "SELECT ordelo_wa_support_record(%s, -5, NULL)", (out["case_id"],)) == {"result": "recorded"}
    r = row(db, out["case_id"])
    assert (r["recipients_ok"], r["recipients_failed"]) == (3, 1)
    assert fetch_one(db, "SELECT ordelo_wa_support_record(gen_random_uuid(), 1, 1)") == {"result": "not_found"}


# ---- purge -------------------------------------------------------------------------------------------------------

def test_purge_deletes_only_cases_older_than_30_days(db):
    old = raise_(db, category="other")
    new = raise_(db, category="late_delivery")
    db.execute("UPDATE ordelo_wa_support_case SET raised_at = now() - interval '31 days' WHERE case_id = %s", (old["case_id"],))
    assert fetch_one(db, "SELECT ordelo_wa_support_purge()") == 1
    ids = [r[0] for r in db.execute("SELECT case_id FROM ordelo_wa_support_case")]
    assert [str(i) for i in ids] == [str(new["case_id"])]
    assert fetch_one(db, "SELECT ordelo_wa_support_purge()") == 0


# ---- the alert URL -----------------------------------------------------------------------------------------------

def test_alert_url_defaults_when_the_base_is_unset(db):
    db.execute("DELETE FROM ordelo_config WHERE config_key = 'ORDELO_APP_URL'")
    db.execute("DELETE FROM net.http_calls WHERE url = 'https://agent.ordelo.app/customer-support/overwatch-alert'")
    raise_(db)
    assert fetch_one(db, "SELECT count(*) FROM net.http_calls WHERE url = 'https://agent.ordelo.app/customer-support/overwatch-alert'") == 1
    db.execute("DELETE FROM net.http_calls WHERE url LIKE 'https://agent.ordelo.app/customer-support%'")


# ---- concurrency -------------------------------------------------------------------------------------------------

def test_two_concurrent_raises_give_one_raised_and_one_recent(db):
    """Session A inserts and holds its transaction open; session B's raise waits on the unique index, then sees the case."""
    a = psycopg.connect(URI, autocommit=False)
    b = psycopg.connect(URI, autocommit=True)
    results = {}
    try:
        results["a"] = a.execute("SELECT ordelo_wa_support_raise(%s, NULL, 'late_delivery', NULL)", (CHAT,)).fetchone()[0]

        def second():
            results["b"] = b.execute("SELECT ordelo_wa_support_raise(%s, NULL, 'late_delivery', NULL)", (CHAT,)).fetchone()[0]

        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.7)
        assert t.is_alive(), "B must wait for A's uncommitted insert"
        a.commit()
        t.join(10)
        assert not t.is_alive()
    finally:
        a.close()
        b.close()
    assert results["a"]["result"] == "raised"
    assert results["b"]["result"] == "recent"
    assert results["b"]["case_id"] == results["a"]["case_id"]
    assert fetch_one(db, "SELECT count(*) FROM ordelo_wa_support_case WHERE case_key = %s", (f"chat:{CHAT}:late_delivery",)) == 1
    assert len(posts(db)) == 1


def test_two_concurrent_reminders_give_one_reminded_and_one_recent(db):
    first = raise_(db)
    db.execute("UPDATE ordelo_wa_support_case SET raised_at = now() - interval '10 minutes' WHERE case_id = %s", (first["case_id"],))
    a = psycopg.connect(URI, autocommit=False)
    b = psycopg.connect(URI, autocommit=True)
    results = {}
    try:
        results["a"] = a.execute("SELECT ordelo_wa_support_raise(%s, NULL, 'late_delivery', NULL)", (CHAT,)).fetchone()[0]

        def second():
            results["b"] = b.execute("SELECT ordelo_wa_support_raise(%s, NULL, 'late_delivery', NULL)", (CHAT,)).fetchone()[0]

        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.7)
        assert t.is_alive(), "B must wait for A's row lock"
        a.commit()
        t.join(10)
    finally:
        a.close()
        b.close()
    assert results["a"]["result"] == "reminded" and results["b"]["result"] == "recent"
    assert len(posts(db)) == 2  # the first raise and one reminder


# ---- grants ------------------------------------------------------------------------------------------------------

FUNCS = [
    "ordelo_wa_support_raise(text, text, text, text)",
    "ordelo_wa_support_claim(uuid)",
    "ordelo_wa_support_record(uuid, integer, integer)",
    "ordelo_wa_support_close(uuid)",
    "ordelo_wa_support_purge()",
]


@pytest.mark.parametrize("sig", FUNCS)
def test_function_grants_are_service_role_only(db, sig):
    for role in ("anon", "authenticated", "public"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, f"public.{sig}")) is False, role
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s::regprocedure, 'EXECUTE')", (f"public.{sig}",)) is True
    assert fetch_one(db, "SELECT prosecdef FROM pg_proc WHERE oid = %s::regprocedure", (f"public.{sig}",)) is True


def test_recipients_function_is_not_callable_by_any_api_role(db):
    for role in ("anon", "authenticated", "public", "service_role"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, 'public.ordelo_wa_support_recipients()'::regprocedure, 'EXECUTE')", (role,)) is False


def test_table_is_closed_to_api_roles_and_rls_is_on(db):
    for role in ("anon", "authenticated"):
        assert fetch_one(db, "SELECT has_table_privilege(%s, 'public.ordelo_wa_support_case', 'SELECT')", (role,)) is False
    assert fetch_one(db, "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.ordelo_wa_support_case'::regclass") is True
    assert fetch_one(db, "SELECT count(*) FROM pg_policies WHERE tablename = 'ordelo_wa_support_case'") == 0


def test_anon_cannot_execute_raise(db):
    with db.transaction(force_rollback=True):
        db.execute("SET LOCAL ROLE anon")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("SELECT ordelo_wa_support_raise(%s, NULL, 'other', NULL)", (CHAT,))



@pytest.mark.parametrize("ok, age, expected", [
    (0, "59 seconds", "recent"), (0, "1 minute", "reminded"),  # nobody alerted yet: re-alert after 1 minute
    (1, "1 minute", "recent"),                                # someone has it: the 5-minute rule applies
])
def test_unalerted_case_is_re_alerted_after_one_minute(db, ok, age, expected):
    first = raise_(db)
    with db.transaction():
        db.execute(f"UPDATE ordelo_wa_support_case SET raised_at = now() - interval '{age}', recipients_ok = %s "
                   "WHERE case_id = %s", (ok, first["case_id"]))
        out = raise_(db)
    assert out["result"] == expected and out["case_id"] == first["case_id"]


def test_a_failed_alert_post_keeps_the_case(db):
    """Review M2: a pg_net error must not roll back the case; a repeat re-alerts after 1 minute (recipients_ok = 0)."""
    with db.transaction(force_rollback=True):  # the failing stub must not leak into other tests
        db.execute("""CREATE OR REPLACE FUNCTION net.http_post(url text, body jsonb DEFAULT '{}'::jsonb, params jsonb DEFAULT '{}'::jsonb,
                      headers jsonb DEFAULT '{}'::jsonb, timeout_milliseconds integer DEFAULT 5000) RETURNS bigint
                      LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'pg_net down'; END $$""")
        out = raise_(db)
        assert out["result"] == "raised"
        assert row(db, out["case_id"])["status"] == "open"
