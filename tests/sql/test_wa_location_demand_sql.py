"""wa_location.sql wa_location_demand (plans/ordelo-wa-rider-location) on isolated Postgres.

The one rider-location decision shared by WaLocation.request (customer, restaurant_admin) and the chat RPC (ordelo_wa):
every result, the requester rules (unchanged for customer and restaurant_admin), the 5-minute fresh reuse from any source,
the 5-minute cooldown, idempotent replay, the advisory lock (two concurrent asks prompt once), and the ordelo_wa cap of 2
sent prompts per dispatch (counting every requester; failed or unsent prompts do not count; customer and restaurant_admin
are never capped).
"""
import threading
import time

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

ORDER = "STRK-WLD-1"
CUSTOMER = "447700900301"
ADMIN = "447700900302"
CHAT = "447700900303"
RIDER = "R9"
DISPATCH = 9101
CB = "https://cb.example.test/hook"


def wipe(db):
    db.execute("DELETE FROM wa_location_request WHERE order_number LIKE 'STRK-WLD-%'")
    db.execute("DELETE FROM wa_location_observation WHERE order_number LIKE 'STRK-WLD-%'")
    for t in ("delivery_inflight", "delivery_detail", "delivery_dispatch", "delivery_summary"):
        db.execute(f"DELETE FROM {t} WHERE order_number LIKE 'STRK-WLD-%'")


@pytest.fixture(autouse=True)
def order(db):
    wipe(db)
    db.execute("INSERT INTO restaurant_master (rest_ref, rest_name) VALUES ('STRK', 'Strikers') ON CONFLICT DO NOTHING")
    if not fetch_one(db, "SELECT %s = ANY (admins) FROM restaurant_master WHERE rest_ref = 'STRK'", (ADMIN,)):
        fetch_one(db, "SELECT public.admin_membership_add('STRK', %s, NULL, 'test')", (ADMIN,))
    db.execute("INSERT INTO delivery_summary (order_number, customer_id) VALUES (%s, %s)", (ORDER, CUSTOMER))
    db.execute("INSERT INTO delivery_dispatch (dispatch_id, order_number, rider_id, status) VALUES (%s, %s, %s, 'pickedup')",
               (DISPATCH, ORDER, RIDER))
    db.execute("INSERT INTO delivery_detail (order_number, customer_id, vehicle_type, town, rider_payout, distance, status, "
               "dispatch_id, rider_id) VALUES (%s, 'C1', 'bike', 'Town', 3.25, 1.5, 'assigned', %s, %s)", (ORDER, DISPATCH, RIDER))
    db.execute("INSERT INTO delivery_inflight (dispatch_id, order_number, rider_id) VALUES (%s, %s, %s)", (DISPATCH, ORDER, RIDER))
    yield
    wipe(db)


def demand(db, by="customer", who=CUSTOMER, key=None, order=ORDER, cb=CB):
    return fetch_one(db, "SELECT wa_location_demand(%s, %s, %s, %s, %s)", (by, who, order, key, cb))


def row(db, request_id):
    cur = db.execute("SELECT * FROM wa_location_request WHERE request_id = %s", (request_id,))
    return dict(zip([c.name for c in cur.description], cur.fetchone()))


def observe(db, minutes_ago=0, source="telegram_current"):
    return fetch_one(db, "INSERT INTO wa_location_observation (order_number, dispatch_id, rider_id, latitude, longitude, source, "
                     "observed_at) VALUES (%s, %s, %s, 51.5, -0.1, %s, now() - make_interval(mins => %s)) RETURNING observation_id",
                     (ORDER, DISPATCH, RIDER, source, minutes_ago))


def sent_prompt(db, by="customer", minutes_ago=10, message="m1", status="pending"):
    """A prompt actually sent (message id set) `minutes_ago`; status pending (no share yet) or expired."""
    db.execute("INSERT INTO wa_location_request (order_number, dispatch_id, rider_id, location_requested_by, requester_id, "
               "status, wa_location_prompt_time, wa_request_message_id) VALUES (%s, %s, %s, %s, 'x', %s, "
               "now() - make_interval(mins => %s), %s)", (ORDER, DISPATCH, RIDER, by, status, minutes_ago, message))


def count(db):
    return fetch_one(db, "SELECT count(*) FROM wa_location_request WHERE order_number = %s", (ORDER,))


# ---- context and requester rules (unchanged for customer and restaurant_admin) ----------------------------------

def test_unknown_order_is_not_found(db):
    assert demand(db, order="STRK-WLD-404") == {"result": "not_found"}


def test_order_without_dispatch_is_not_found(db):
    db.execute("UPDATE delivery_detail SET dispatch_id = NULL WHERE order_number = %s", (ORDER,))
    assert demand(db) == {"result": "not_found"} and count(db) == 0


@pytest.mark.parametrize("by,who,code", [
    ("customer", "447700900999", "customer_order_mismatch"),
    ("restaurant_admin", "447700900999", "restaurant_admin_not_authorized"),
    ("someone", CUSTOMER, "unsupported_requester"),
])
def test_requester_is_checked_before_inflight(db, by, who, code):
    db.execute("DELETE FROM delivery_inflight")
    assert demand(db, by, who) == {"result": "forbidden", "code": code} and count(db) == 0


def test_not_inflight_is_a_conflict(db):
    db.execute("DELETE FROM delivery_inflight")
    assert demand(db) == {"result": "conflict", "code": "delivery_not_inflight"}


def test_inflight_for_another_rider_is_not_inflight(db):
    db.execute("UPDATE delivery_inflight SET rider_id = 'R0'")
    assert demand(db)["code"] == "delivery_not_inflight"


@pytest.mark.parametrize("by,who", [("customer", CUSTOMER), ("ordelo_wa", CHAT)])
def test_customer_and_chat_need_pickedup(db, by, who):
    db.execute("UPDATE delivery_dispatch SET status = 'assigned'")
    assert demand(db, by, who) == {"result": "conflict", "code": "food_not_picked_up"} and count(db) == 0


def test_admin_may_ask_when_assigned_but_not_after(db):
    db.execute("UPDATE delivery_dispatch SET status = 'assigned'")
    assert demand(db, "restaurant_admin", ADMIN)["result"] == "prompt"
    db.execute("UPDATE delivery_dispatch SET status = 'completed'")
    assert demand(db, "restaurant_admin", ADMIN) == {"result": "conflict", "code": "delivery_not_active"}


# ---- decisions ---------------------------------------------------------------------------------------------------

def test_first_ask_prompts_and_sets_prompt_time(db):
    out = demand(db, key="k1")
    assert out["result"] == "prompt" and out["dispatch_id"] == DISPATCH and out["rider_id"] == RIDER
    r = row(db, out["request_id"])
    assert r["status"] == "pending" and r["wa_location_prompt_time"] is not None
    assert r["location_requested_by"] == "customer" and r["callback_url"] == CB and r["idempotency_key"] == "k1"


@pytest.mark.parametrize("source", ["telegram_current", "whatsapp_current", "restaurant_confirmation"])
def test_fresh_observation_from_any_source_is_reused(db, source):
    obs = observe(db, minutes_ago=4, source=source)
    out = demand(db)
    assert out["result"] == "pin" and out["source"] == source and out["observation_id"] == str(obs)
    r = row(db, out["request_id"])
    assert r["status"] == "fulfilled" and r["wa_location_prompt_time"] is None and r["wa_location_res_time"] is not None


def test_observation_older_than_five_minutes_is_not_reused(db):
    observe(db, minutes_ago=6)
    assert demand(db)["result"] == "prompt"


def test_newest_fresh_observation_wins(db):
    observe(db, minutes_ago=4, source="restaurant_confirmation")
    newest = observe(db, minutes_ago=1)
    assert demand(db)["observation_id"] == str(newest)


def test_second_ask_within_cooldown_waits_without_prompt(db):
    first = demand(db)
    out = demand(db, "restaurant_admin", ADMIN)
    assert out["result"] == "waiting" and out["request_id"] != first["request_id"]
    assert row(db, out["request_id"])["wa_location_prompt_time"] is None and row(db, out["request_id"])["status"] == "pending"


def test_prompt_older_than_cooldown_prompts_again(db):
    sent_prompt(db, minutes_ago=6)
    assert demand(db)["result"] == "prompt"


def test_failed_prompt_frees_the_cooldown(db):
    first = demand(db)
    db.execute("UPDATE wa_location_request SET status = 'failed', wa_location_prompt_time = NULL WHERE request_id = %s",
               (first["request_id"],))
    assert demand(db)["result"] == "prompt"


def test_idempotent_replay_returns_the_earlier_row(db):
    first = demand(db, key="same")
    again = demand(db, key="same")
    assert again == {"result": "replay", "request_id": first["request_id"], "status": "pending"} and count(db) == 1


# ---- the ordelo_wa cap ---------------------------------------------------------------------------------------------

def test_chat_asks_prompt_until_two_prompts_were_sent(db):
    sent_prompt(db, by="customer", message="m1", status="expired")
    out = demand(db, "ordelo_wa", CHAT)
    assert out["result"] == "prompt"
    assert row(db, out["request_id"])["location_requested_by"] == "ordelo_wa"


def test_cap_counts_sent_prompts_from_every_requester(db):
    sent_prompt(db, by="customer", minutes_ago=20, message="m1", status="expired")
    sent_prompt(db, by="ordelo_wa", minutes_ago=10, message="m2", status="expired")
    out = demand(db, "ordelo_wa", CHAT)
    assert out == {"result": "limit_reached", "request_id": out["request_id"]}
    r = row(db, out["request_id"])
    assert r["status"] == "expired" and r["route_error"] == "limit_reached" and r["wa_location_prompt_time"] is None


def test_limit_reached_carries_the_latest_observation_of_any_age(db):
    sent_prompt(db, minutes_ago=30, message="m1", status="expired")
    sent_prompt(db, minutes_ago=20, message="m2", status="expired")
    observe(db, minutes_ago=40)
    latest = observe(db, minutes_ago=15)
    out = demand(db, "ordelo_wa", CHAT)
    assert out["result"] == "limit_reached" and out["observation_id"] == str(latest) and out["source"] == "telegram_current"
    assert row(db, out["request_id"])["status"] == "fulfilled"


def test_customer_and_admin_are_never_capped(db):
    sent_prompt(db, minutes_ago=30, message="m1", status="expired")
    sent_prompt(db, minutes_ago=20, message="m2", status="expired")
    assert demand(db)["result"] == "prompt"
    db.execute("UPDATE wa_location_request SET wa_location_prompt_time = now() - interval '6 minutes' WHERE status = 'pending'")
    assert demand(db, "restaurant_admin", ADMIN)["result"] == "prompt"


def test_failed_or_unsent_prompts_do_not_count(db):
    sent_prompt(db, minutes_ago=30, message="m1", status="expired")
    db.execute("INSERT INTO wa_location_request (order_number, dispatch_id, rider_id, location_requested_by, requester_id, "
               "status, route_error) VALUES (%s, %s, %s, 'ordelo_wa', %s, 'failed', 'prompt_not_sent')", (ORDER, DISPATCH, RIDER, CHAT))
    assert demand(db, "ordelo_wa", CHAT)["result"] == "prompt"


def test_cap_is_per_dispatch(db):
    sent_prompt(db, minutes_ago=30, message="m1", status="expired")
    sent_prompt(db, minutes_ago=20, message="m2", status="expired")
    db.execute("DELETE FROM delivery_inflight")
    db.execute("UPDATE delivery_detail SET dispatch_id = 9102, rider_id = 'R8'")
    db.execute("INSERT INTO delivery_dispatch (dispatch_id, order_number, rider_id, status) VALUES (9102, %s, 'R8', 'pickedup')", (ORDER,))
    db.execute("INSERT INTO delivery_inflight (dispatch_id, order_number, rider_id) VALUES (9102, %s, 'R8')", (ORDER,))
    assert demand(db, "ordelo_wa", CHAT)["result"] == "prompt"


def test_a_pending_prompt_within_cooldown_waits_even_at_the_cap(db):
    sent_prompt(db, minutes_ago=30, message="m1", status="expired")
    sent_prompt(db, minutes_ago=2, message="m2", status="pending")
    assert demand(db, "ordelo_wa", CHAT)["result"] == "waiting"


def test_fresh_pin_beats_the_cap(db):
    sent_prompt(db, minutes_ago=30, message="m1", status="expired")
    sent_prompt(db, minutes_ago=20, message="m2", status="expired")
    observe(db, minutes_ago=1)
    assert demand(db, "ordelo_wa", CHAT)["result"] == "pin"


# ---- concurrency and grants -----------------------------------------------------------------------------------------

def test_the_advisory_lock_serialises_two_asks(db):
    """A holds the order's lock in an open transaction; B's ask waits, then sees A's prompt and coalesces."""
    a = psycopg.connect(URI)
    try:
        a.execute("SET TIME ZONE 'UTC'")
        first = a.execute("SELECT wa_location_demand('customer', %s, %s, NULL, %s)", (CUSTOMER, ORDER, CB)).fetchone()[0]
        assert first["result"] == "prompt"
        result = {}

        def ask():
            with psycopg.connect(URI, autocommit=True) as b:
                result["b"] = b.execute("SELECT wa_location_demand('restaurant_admin', %s, %s, NULL, %s)",
                                        (ADMIN, ORDER, CB)).fetchone()[0]

        t = threading.Thread(target=ask)
        t.start()
        time.sleep(0.4)
        assert "b" not in result  # blocked on the advisory lock
        a.commit()
        t.join(5)
        assert result["b"]["result"] == "waiting"
    finally:
        a.close()


def test_not_executable_by_anon_or_authenticated(db):
    for role in ("anon", "authenticated"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, 'wa_location_demand(text,text,text,text,text)', 'EXECUTE')",
                         (role,)) is False


def test_requester_check_allows_the_chat(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO wa_location_request (order_number, dispatch_id, rider_id, location_requested_by, requester_id) "
                   "VALUES (%s, %s, %s, 'telegram', 'x')", (ORDER, DISPATCH, RIDER))
    db.execute("INSERT INTO wa_location_request (order_number, dispatch_id, rider_id, location_requested_by, requester_id) "
               "VALUES (%s, %s, %s, 'ordelo_wa', %s)", (ORDER, DISPATCH, RIDER, CHAT))
