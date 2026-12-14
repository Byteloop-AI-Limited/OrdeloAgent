"""ordelo_wa_rider_location.sql (plans/ordelo-wa-rider-location) on isolated Postgres.

The chat's request (every result, the guarded pg_net POST only on 'prompt', idempotency per message), the one-time prompt
claim, the one-time pin claim with its recheck (subscription, exact inflight row, pickedup), finish (delivered or
send_failed, never twice), the unclaimed sweep list (fulfilled, unclaimed, last 10 minutes) and the grants.
"""
import uuid

import pytest

from tests.sql.conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

ORDER = "STRK-WRL-1"
OID = "WRL-1"
CHAT = "447700900401"
OTHER = "447700900402"
RIDER = "R7"
DISPATCH = 9201
BASE = "https://location.example.test"
URL = BASE + "/customer-support/rider-location"
SIGS = ["ordelo_wa_rider_location_request(text,text,text)", "ordelo_wa_rider_location_prompt_claim(uuid)",
        "ordelo_wa_rider_location_claim(uuid)", "ordelo_wa_rider_location_finish(uuid,boolean)",
        "ordelo_wa_rider_location_unclaimed()"]


def wipe(db):
    db.execute("DELETE FROM wa_location_request WHERE order_number LIKE 'STRK-WRL-%'")
    db.execute("DELETE FROM wa_location_observation WHERE order_number LIKE 'STRK-WRL-%'")
    for t in ("delivery_inflight", "delivery_detail", "delivery_dispatch", "delivery_summary", "ordelo_wa_subscription"):
        db.execute(f"DELETE FROM {t} WHERE order_number LIKE 'STRK-WRL-%'")
    db.execute("DELETE FROM food_order WHERE order_id LIKE 'WRL-%'")
    db.execute("DELETE FROM thread WHERE recipient IN (%s, %s)", (CHAT, OTHER))
    db.execute("DELETE FROM ordelo_config WHERE config_key = 'ORDELO_APP_URL'")
    db.execute("DELETE FROM net.http_calls WHERE url LIKE %s", (BASE + "%",))


@pytest.fixture(autouse=True)
def order(db):
    wipe(db)
    db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('ORDELO_APP_URL', %s)", (BASE + "/",))
    db.execute("INSERT INTO food_order (order_id, order_number, action, origin_channel) VALUES (%s, %s, 'delivery', 'web')",
               (OID, ORDER))
    db.execute("INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at) VALUES (%s, %s, now() + interval '1 hour')",
               (ORDER, CHAT))
    db.execute("INSERT INTO delivery_summary (order_number, customer_id) VALUES (%s, 'W123')", (ORDER,))
    db.execute("INSERT INTO delivery_dispatch (dispatch_id, order_number, rider_id, status) VALUES (%s, %s, %s, 'pickedup')",
               (DISPATCH, ORDER, RIDER))
    db.execute("INSERT INTO delivery_detail (order_number, customer_id, vehicle_type, town, rider_payout, distance, status, "
               "dispatch_id, rider_id) VALUES (%s, 'W123', 'bike', 'Town', 3.25, 1.5, 'assigned', %s, %s)", (ORDER, DISPATCH, RIDER))
    db.execute("INSERT INTO delivery_inflight (dispatch_id, order_number, rider_id) VALUES (%s, %s, %s)", (DISPATCH, ORDER, RIDER))
    yield
    wipe(db)


def ask(db, message="wamid.1", sender=CHAT, order=ORDER):
    return fetch_one(db, "SELECT ordelo_wa_rider_location_request(%s, %s, %s)", (sender, order, message))


def rpc(db, name, *args):
    return fetch_one(db, f"SELECT ordelo_wa_rider_location_{name}({', '.join(['%s'] * len(args))})", args)


def posts(db):
    return db.execute("SELECT url, body, headers FROM net.http_calls WHERE url LIKE %s ORDER BY id", (BASE + "%",)).fetchall()


def rows(db):
    cur = db.execute("SELECT * FROM wa_location_request WHERE order_number = %s ORDER BY created_at", (ORDER,))
    return [dict(zip([c.name for c in cur.description], r)) for r in cur.fetchall()]


def observe(db, minutes_ago=0, source="telegram_current"):
    return fetch_one(db, "INSERT INTO wa_location_observation (order_number, dispatch_id, rider_id, latitude, longitude, source, "
                     "observed_at) VALUES (%s, %s, %s, 51.5, -0.12, %s, now() - make_interval(mins => %s)) RETURNING observation_id",
                     (ORDER, DISPATCH, RIDER, source, minutes_ago))


def fulfil_all(db, obs):
    db.execute("UPDATE wa_location_request SET status = 'fulfilled', observation_id = %s, wa_location_res_time = now() "
               "WHERE order_number = %s AND status = 'pending'", (obs, ORDER))


def sent_prompt(db, minutes_ago, message):
    db.execute("INSERT INTO wa_location_request (order_number, dispatch_id, rider_id, location_requested_by, requester_id, status, "
               "wa_location_prompt_time, wa_request_message_id) VALUES (%s, %s, %s, 'ordelo_wa', %s, 'expired', "
               "now() - make_interval(mins => %s), %s)", (ORDER, DISPATCH, RIDER, CHAT, minutes_ago, message))


# ---- request ---------------------------------------------------------------------------------------------------------

def test_prompt_writes_a_chat_row_and_queues_one_post(db):
    assert ask(db) == {"result": "prompt"}
    [r] = rows(db)
    assert r["location_requested_by"] == "ordelo_wa" and r["requester_id"] == CHAT and r["callback_url"] is None
    assert r["idempotency_key"] == f"ordelo_wa:{ORDER}:wamid.1" and r["wa_location_prompt_time"] is not None
    [(url, body, headers)] = posts(db)
    assert url == URL and body in ({}, "{}") and headers["X-Ordelo-Location"] == str(r["request_id"])


def test_second_ask_waits_without_a_post(db):
    ask(db, "wamid.1")
    assert ask(db, "wamid.2") == {"result": "waiting"} and len(posts(db)) == 1 and len(rows(db)) == 2


def test_same_message_replays(db):
    ask(db, "wamid.1")
    assert ask(db, "wamid.1") == {"result": "waiting"} and len(rows(db)) == 1 and len(posts(db)) == 1


def test_replay_of_a_fulfilled_ask(db):
    ask(db, "wamid.1")
    fulfil_all(db, observe(db))
    assert ask(db, "wamid.1") == {"result": "replay", "status": "fulfilled"}


def test_fresh_observation_is_a_pin_ticket_without_a_post(db):
    obs_time = fetch_one(db, "SELECT now() - interval '2 minutes'")
    observe(db, minutes_ago=2, source="restaurant_confirmation")
    out = ask(db)
    [r] = rows(db)
    assert out["result"] == "pin" and out["ticket"] == str(r["request_id"]) and out["source"] == "restaurant_confirmation"
    assert out["observed_at"].startswith(obs_time.date().isoformat()) and r["status"] == "fulfilled" and posts(db) == []


def test_limit_reached_with_and_without_an_earlier_pin(db):
    sent_prompt(db, 30, "m1")
    sent_prompt(db, 20, "m2")
    assert ask(db, "wamid.a") == {"result": "limit_reached"} and posts(db) == []
    observe(db, minutes_ago=25)
    out = ask(db, "wamid.b")
    assert out["result"] == "limit_reached" and out["ticket"] and out["source"] == "telegram_current" and posts(db) == []


def test_not_picked_up_before_rider_or_pickup(db):
    db.execute("UPDATE delivery_dispatch SET status = 'assigned'")
    assert ask(db) == {"result": "not_picked_up"}
    db.execute("UPDATE delivery_detail SET dispatch_id = NULL")
    assert ask(db) == {"result": "not_picked_up"} and rows(db) == [] and posts(db) == []


def test_not_inflight_after_delivery(db):
    db.execute("DELETE FROM delivery_inflight")
    db.execute("UPDATE delivery_dispatch SET status = 'completed'")
    assert ask(db) == {"result": "not_inflight"} and rows(db) == []


def test_collection_order_is_not_delivery(db):
    db.execute("UPDATE food_order SET action = 'takeaway' WHERE order_id = %s", (OID,))
    assert ask(db) == {"result": "not_delivery"} and rows(db) == []


@pytest.mark.parametrize("sub", [
    "UPDATE ordelo_wa_subscription SET destination = '447700900999'",
    "UPDATE ordelo_wa_subscription SET stopped_at = now()",
    "UPDATE ordelo_wa_subscription SET expires_at = now() - interval '1 minute'",
    "DELETE FROM ordelo_wa_subscription",
])
def test_no_access_without_an_active_subscription(db, sub):
    db.execute(sub + " WHERE order_number = %s", (ORDER,))
    assert ask(db) == {"result": "no_access"} and rows(db) == []


def test_no_access_for_another_phone_and_invalid_input(db):
    assert ask(db, sender=OTHER) == {"result": "no_access"}
    assert ask(db, sender=" ") == {"result": "invalid"} and ask(db, order="") == {"result": "invalid"}


def test_no_message_id_means_no_idempotency_key(db):
    ask(db, None)
    assert rows(db)[0]["idempotency_key"] is None


# ---- prompt claim ------------------------------------------------------------------------------------------------------

def ticket(db):
    return rows(db)[-1]["request_id"]


def test_prompt_claim_once(db):
    ask(db)
    t = ticket(db)
    assert rpc(db, "prompt_claim", t) == {"result": "claimed", "request_id": str(t), "order_number": ORDER,
                                          "dispatch_id": DISPATCH, "rider_id": RIDER}
    assert rpc(db, "prompt_claim", t) == {"result": "missing"}


def test_prompt_claim_missing_for_unknown_coalesced_or_sent(db):
    assert rpc(db, "prompt_claim", uuid.uuid4()) == {"result": "missing"}
    ask(db, "wamid.1")
    ask(db, "wamid.2")  # waiting: no prompt time
    assert rpc(db, "prompt_claim", ticket(db)) == {"result": "missing"}
    db.execute("UPDATE wa_location_request SET wa_request_message_id = 'sent' WHERE wa_location_prompt_time IS NOT NULL")
    assert rpc(db, "prompt_claim", rows(db)[0]["request_id"]) == {"result": "missing"}


def test_prompt_claim_expires_after_delivery(db):
    ask(db)
    db.execute("DELETE FROM delivery_inflight")
    assert rpc(db, "prompt_claim", ticket(db)) == {"result": "expired"}
    assert rows(db)[0]["status"] == "expired"


def test_prompt_claim_ignores_customer_rows(db):
    db.execute("INSERT INTO wa_location_request (order_number, dispatch_id, rider_id, location_requested_by, requester_id, "
               "wa_location_prompt_time) VALUES (%s, %s, %s, 'customer', 'W123', now())", (ORDER, DISPATCH, RIDER))
    assert rpc(db, "prompt_claim", ticket(db)) == {"result": "missing"}


# ---- pin claim and finish ----------------------------------------------------------------------------------------------

def fulfilled_ticket(db):
    ask(db)
    fulfil_all(db, observe(db))
    return ticket(db)


def test_claim_once_returns_the_pin_and_a_chat_thread(db):
    t = fulfilled_ticket(db)
    out = rpc(db, "claim", t)
    assert out["result"] == "claimed" and out["ticket"] == str(t) and out["destination"] == CHAT and out["order_number"] == ORDER
    assert out["latitude"] == 51.5 and out["longitude"] == -0.12 and out["source"] == "telegram_current" and out["observed_at"]
    assert out["chat_thread_id"].startswith("ORDELO_WA-") and out["thread_started"] is True
    assert rpc(db, "claim", t) == {"result": "missing"}
    assert rows(db)[0]["last_route_attempt_time"] is not None


def test_claim_missing_for_pending_unknown_or_customer_rows(db):
    ask(db)
    assert rpc(db, "claim", ticket(db)) == {"result": "missing"}
    assert rpc(db, "claim", uuid.uuid4()) == {"result": "missing"}


@pytest.mark.parametrize("change", [
    "UPDATE ordelo_wa_subscription SET stopped_at = now() WHERE order_number = 'STRK-WRL-1'",
    "DELETE FROM delivery_inflight WHERE order_number = 'STRK-WRL-1'",
    "UPDATE delivery_dispatch SET status = 'completed' WHERE order_number = 'STRK-WRL-1'",
    "UPDATE delivery_inflight SET rider_id = 'R0' WHERE order_number = 'STRK-WRL-1'",
])
def test_claim_rechecks_and_expires(db, change):
    t = fulfilled_ticket(db)
    db.execute(change)
    assert rpc(db, "claim", t) == {"result": "expired"}
    r = rows(db)[0]
    assert r["status"] == "expired" and r["route_error"] == "not_active"


def test_finish_sent_delivers_once(db):
    t = fulfilled_ticket(db)
    assert rpc(db, "finish", t, True) == {"result": "missing"}  # not claimed yet
    rpc(db, "claim", t)
    assert rpc(db, "finish", t, True) == {"result": "delivered"}
    r = rows(db)[0]
    assert r["status"] == "delivered" and r["routed_at"] is not None
    assert rpc(db, "finish", t, True) == {"result": "missing"}


def test_finish_not_sent_is_never_sent_again(db):
    t = fulfilled_ticket(db)
    rpc(db, "claim", t)
    assert rpc(db, "finish", t, False) == {"result": "send_failed"}
    r = rows(db)[0]
    assert r["status"] == "fulfilled" and r["route_error"] == "send_failed"
    assert rpc(db, "finish", t, True) == {"result": "missing"} and rpc(db, "claim", t) == {"result": "missing"}
    assert unclaimed(db) == []


def test_one_share_for_a_prompt_and_an_already_asked_row_is_one_pin(db):
    """Live 14 Dec: the prompt row and the coalesced "already asked" row were both fulfilled by one share and each woke
    the chat, which sent the same pin twice. The first claim takes both; the sibling's own claim is missing."""
    assert ask(db, "wamid.1")["result"] == "prompt"
    assert ask(db, "wamid.2")["result"] == "waiting"
    fulfil_all(db, observe(db))
    first, second = [r["request_id"] for r in rows(db)]
    assert rpc(db, "claim", second)["result"] == "claimed"
    assert rpc(db, "claim", first) == {"result": "missing"}
    assert all(r["last_route_attempt_time"] is not None for r in rows(db)) and unclaimed(db) == []
    assert rpc(db, "finish", second, True) == {"result": "delivered"}
    assert [r["status"] for r in rows(db)] == ["delivered", "delivered"]


def test_a_failed_send_marks_the_siblings_too(db):
    ask(db, "wamid.1")
    ask(db, "wamid.2")
    fulfil_all(db, observe(db))
    first, _ = [r["request_id"] for r in rows(db)]
    rpc(db, "claim", first)
    assert rpc(db, "finish", first, False) == {"result": "send_failed"}
    assert [(r["status"], r["route_error"]) for r in rows(db)] == [("fulfilled", "send_failed")] * 2


def test_claim_expiry_covers_the_siblings(db):
    ask(db, "wamid.1")
    ask(db, "wamid.2")
    fulfil_all(db, observe(db))
    db.execute("UPDATE ordelo_wa_subscription SET stopped_at = now() WHERE order_number = 'STRK-WRL-1'")
    assert rpc(db, "claim", rows(db)[0]["request_id"]) == {"result": "expired"}
    assert [(r["status"], r["route_error"]) for r in rows(db)] == [("expired", "not_active")] * 2


# ---- unclaimed --------------------------------------------------------------------------------------------------------

def unclaimed(db):
    return [r[0] for r in db.execute("SELECT request_id FROM ordelo_wa_rider_location_unclaimed()").fetchall()]


def test_unclaimed_lists_fulfilled_unclaimed_chat_rows_of_the_last_ten_minutes(db):
    t = fulfilled_ticket(db)
    assert unclaimed(db) == [t]
    db.execute("UPDATE wa_location_request SET wa_location_res_time = now() - interval '11 minutes'")
    assert unclaimed(db) == []
    db.execute("UPDATE wa_location_request SET wa_location_res_time = now()")
    rpc(db, "claim", t)
    assert unclaimed(db) == []


def test_unclaimed_ignores_customer_rows(db):
    obs = observe(db)
    db.execute("INSERT INTO wa_location_request (order_number, dispatch_id, rider_id, location_requested_by, requester_id, status, "
               "observation_id, wa_location_res_time) VALUES (%s, %s, %s, 'customer', 'W123', 'fulfilled', %s, now())",
               (ORDER, DISPATCH, RIDER, obs))
    assert unclaimed(db) == []


# ---- grants ------------------------------------------------------------------------------------------------------------

def test_grants_service_role_only(db):
    for sig in SIGS:
        for role in ("anon", "authenticated"):
            assert fetch_one(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, sig)) is False, (role, sig)
        assert fetch_one(db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (sig,)) is True, sig
