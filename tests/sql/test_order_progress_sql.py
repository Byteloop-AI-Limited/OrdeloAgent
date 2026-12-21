"""SQL tests of order_progress(): one progress projection for the page and the chat (ADR 0020, plan P4).
    . The old Python derive() cases moved here: every page display_status (13 values), payment states and
      the 35-minute unpaid window, release evidence without an event.
    . Union vocabulary (Q15): reasons no_rider, not_answered, restaurant_declined, cancelled_by_restaurant;
      payment release_pending, refund_pending, released.
    . Columns first (Q14): customer events never advance the status; only capture and release come from them.
    . milestone never depends on p_at; timing, confirmation deadline, privacy and permissions.
    . Cutover guard (invariant 8): the operator SELECT in notifications/order_progress.sql returns no row and
      the pre-P4 ordelo_wa_progress_state (tests/sql/fixtures/ordelo_wa_progress_state_pre_p4.sql) is
      byte-identical to order_progress(n)->'milestone' at every delivery and collection stage.
  Helpers/fixtures
    . projection, status, event, paid, delivery, takeaway, dispatch, guard_sql, placed (fixture)
"""
from pathlib import Path

import pytest

from tests.sql.conftest import sql_path
from tests.sql.test_ordelo_wa_sql import CHAT, ORDER, order  # noqa: F401

PLACED = "2026-12-08 11:50Z"
AT = "2026-12-08T12:00:00Z"
PRE_P4 = Path(__file__).parent / "fixtures" / "ordelo_wa_progress_state_pre_p4.sql"


def projection(db, at=AT):
    return db.execute("SELECT order_progress(%s,%s::timestamptz)", (ORDER, at)).fetchone()[0]


def status(db, at=AT):
    return projection(db, at)["display_status"]


def event(db, event_type, key=None, at=None, data="{}"):
    db.execute("INSERT INTO order_customer_event(order_number,event_key,event_type,occurred_at,data) "
               "VALUES (%s,%s,%s,coalesce(%s::timestamptz,now()),%s::jsonb)", (ORDER, key or event_type, event_type, at, data))


def paid(db):
    db.execute("UPDATE food_order SET payment_status='requires_capture' WHERE order_number=%s", (ORDER,))


def delivery(db, **cols):
    db.execute("INSERT INTO delivery_summary(order_number) VALUES (%s) ON CONFLICT DO NOTHING", (ORDER,))
    for col, value in cols.items():
        db.execute(f"UPDATE delivery_summary SET {col}=%s WHERE order_number=%s", (value, ORDER))


def takeaway(db, **cols):
    db.execute("UPDATE food_order SET action='takeaway' WHERE order_number=%s", (ORDER,))
    db.execute("INSERT INTO takeaway_summary(order_number) VALUES (%s) ON CONFLICT DO NOTHING", (ORDER,))
    for col, value in cols.items():
        db.execute(f"UPDATE takeaway_summary SET {col}=%s WHERE order_number=%s", (value, ORDER))


def dispatch(db, state, rider="R9"):
    return db.execute("INSERT INTO delivery_dispatch(order_number,rider_id,status) VALUES (%s,%s,%s) RETURNING dispatch_id",
                      (ORDER, rider, state)).fetchone()[0]


def guard_sql():
    """The cutover-guard SELECT exactly as written (commented) in notifications/order_progress.sql."""
    text = sql_path("order_progress.sql").read_text()
    block = text.split("-- cutover-guard:begin\n", 1)[1].split("-- cutover-guard:end", 1)[0]
    return "\n".join(line[3:] for line in block.splitlines())


@pytest.fixture
def placed(order):  # noqa: F811
    order.execute("UPDATE food_order SET order_dtts=%s WHERE order_number=%s", (PLACED, ORDER))
    return order


# ---- the 13 page statuses (the old derive() cases) ------------------------------------------------------------

def test_unpaid_web_order_awaits_payment_then_times_out(placed):
    assert status(placed, "2026-12-08T12:24:00Z") == "awaiting_payment"  # 34 minutes
    assert status(placed, "2026-12-08T12:25:00Z") == "payment_not_completed"  # 35 minutes
    assert projection(placed, "2026-12-08T12:25:00Z")["payment"] == {"state": "not_completed", "captured": False}
    assert projection(placed, "2026-12-08T12:24:00Z")["payment"] == {"state": "pending", "captured": False}


def test_payment_handoff_evidence_reads_payment_in_progress(placed):
    event(placed, "payment_handoff_started")
    assert status(placed) == "payment_in_progress"


def test_unpaid_whatsapp_order_is_confirming_payment(placed):
    placed.execute("UPDATE food_order SET origin_channel='whatsapp' WHERE order_number=%s", (ORDER,))
    assert status(placed) == "confirming_payment"
    assert status(placed, "2026-12-08T12:30:00Z") == "payment_not_completed"


def test_authorised_order_waits_for_restaurant(placed):
    paid(placed)
    delivery(placed)
    value = projection(placed)
    assert value["display_status"] == "waiting_for_restaurant"
    assert value["payment"] == {"state": "authorised", "captured": False}


def test_accepted_without_pickup_reads_the_next_step(placed):
    """The page has no 'accepted' status: delivery reads looking_for_rider, collection preparing; the chat keeps 'accepted'."""
    paid(placed)
    delivery(placed, restaurant_confirmation_status="restaurant_accept")
    value = projection(placed)
    assert (value["display_status"], value["milestone"]["state"]) == ("looking_for_rider", "accepted")
    placed.execute("DELETE FROM delivery_summary WHERE order_number=%s", (ORDER,))
    takeaway(placed, restaurant_confirmation_status="auto_accept")
    value = projection(placed)
    assert (value["display_status"], value["milestone"]["state"]) == ("preparing", "accepted")


def test_delivery_with_pickup_is_looking_for_rider(placed):
    paid(placed)
    delivery(placed, restaurant_confirmation_status="restaurant_accept", pickup_time="2026-12-08 12:30Z", status="unassigned")
    value = projection(placed)
    assert value["display_status"] == "looking_for_rider"
    assert value["pickup_time"]["is_estimate"] is False and value["pickup_time"]["updated"] is False


def test_collection_with_pickup_is_preparing(placed):
    paid(placed)
    takeaway(placed, restaurant_confirmation_status="restaurant_accept", pickup_time="2026-12-08 12:30Z", status="pickup_confirmed")
    assert status(placed) == "preparing"


def test_rider_assigned_then_on_its_way_then_delivered(placed):
    paid(placed)
    delivery(placed, restaurant_confirmation_status="restaurant_accept", pickup_time="2026-12-08 12:30Z", status="assigned")
    rider = dispatch(placed, "assigned")
    assert status(placed) == "rider_assigned"
    assert projection(placed)["milestone"]["rider"] == rider
    placed.execute("UPDATE delivery_dispatch SET status='pickedup' WHERE dispatch_id=%s", (rider,))
    assert status(placed) == "on_its_way"
    placed.execute("UPDATE delivery_dispatch SET status='completed' WHERE dispatch_id=%s", (rider,))
    delivery(placed, status="completed")
    assert status(placed) == "delivered"


def test_collection_ready_then_collected(placed):
    paid(placed)
    takeaway(placed, restaurant_confirmation_status="restaurant_accept", pickup_time="2026-12-08 12:30Z",
             status="pickup_confirmed", ready_at="2026-12-08 12:25Z")
    assert status(placed) == "ready_for_collection"
    takeaway(placed, status="completed")
    assert status(placed) == "collected"


# ---- cancellation: one union vocabulary (Q15) ---------------------------------------------------------------

@pytest.mark.parametrize("cols,events,reason", [
    ({"status": "timedout"}, [], "no_rider"),
    ({}, ["no_rider_found"], "no_rider"),
    ({"status": "declined", "restaurant_confirmation_status": "auto_decline"}, [], "not_answered"),
    ({"status": "declined", "restaurant_confirmation_status": "restaurant_decline"}, [], "restaurant_declined"),
    ({}, ["restaurant_declined"], "restaurant_declined"),
])
def test_cancel_reasons(placed, cols, events, reason):
    paid(placed)
    delivery(placed, **cols)
    for name in events:
        event(placed, name)
    value = projection(placed)
    assert value["display_status"] == "cancelled"
    assert value["cancel_reason"] == value["milestone"]["reason"] == reason


def test_release_job_alone_is_cancelled_by_restaurant(placed):
    paid(placed)
    delivery(placed, restaurant_confirmation_status="restaurant_accept")
    placed.execute("INSERT INTO web_payment_release(order_number,reason) VALUES (%s,'cancelled')", (ORDER,))
    value = projection(placed)
    assert value["display_status"] == "cancelled"
    assert value["cancel_reason"] == "cancelled_by_restaurant"
    assert "reason" not in value["milestone"]  # the chat milestone is unchanged (byte-stable across P4)
    assert value["payment"]["state"] == value["milestone"]["payment"] == "release_pending"


@pytest.mark.parametrize("captured,release,payload,state", [
    (False, None, None, "release_pending"),
    (True, None, None, "refund_pending"),
    (False, "completed", None, "released"),  # release evidence survives a missing event (old derive case)
    (False, None, '{"payload": {"payment_cancelled": true}}', "released"),
    (True, "completed", None, "refund_pending"),  # a charge is never read as refunded: refunds are made by hand (D11)
    (True, None, "event", "refund_pending"),
])
def test_cancelled_payment_states(placed, captured, release, payload, state):
    paid(placed)
    delivery(placed, status="declined")
    if captured:
        event(placed, "payment_captured")
    if release:
        placed.execute("INSERT INTO web_payment_release(order_number,reason,completed_at) VALUES (%s,'declined',now())", (ORDER,))
    if payload == "event":
        event(placed, "payment_released")
    elif payload:
        event(placed, "no_rider_found", data=payload)
    value = projection(placed)
    assert value["payment"] == {"state": state, "captured": captured}
    assert value["milestone"]["payment"] == state


# ---- columns first (Q14) ------------------------------------------------------------------------------------

def test_events_never_advance_the_status(placed):
    """Old derive() trusted 'delivered' and 'rider_assigned' events; the projection reads the columns."""
    paid(placed)
    delivery(placed)
    for name in ("rider_assigned", "food_collected", "delivered", "ready_for_collection"):
        event(placed, name)
    value = projection(placed)
    assert value["display_status"] == value["milestone"]["state"] == "waiting_for_restaurant"
    assert [e["type"] for e in value["timeline"]] == ["rider_assigned", "food_collected", "delivered", "ready_for_collection"]


def test_authorisation_comes_from_the_payment_column(placed):
    event(placed, "payment_authorised")
    assert status(placed) == "awaiting_payment"
    paid(placed)
    assert status(placed) == "waiting_for_restaurant"


def test_capture_comes_from_its_event_not_the_column(placed):
    placed.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    delivery(placed)
    assert projection(placed)["payment"] == {"state": "authorised", "captured": False}
    event(placed, "payment_captured")
    assert projection(placed)["payment"] == {"state": "captured", "captured": True}


# ---- milestone independent of p_at, timing, confirmation, privacy -------------------------------------------

@pytest.mark.parametrize("setup", ["unpaid", "waiting", "assigned", "cancelled"])
def test_milestone_never_depends_on_p_at(placed, setup):
    if setup != "unpaid":
        paid(placed)
        delivery(placed, **{"waiting": {}, "assigned": {"status": "assigned"}, "cancelled": {"status": "declined"}}[setup])
    values = [projection(placed, at)["milestone"] for at in ("2026-12-08T11:51:00Z", "2026-12-08T12:30:00Z", "2027-01-01T00:00:00Z")]
    assert values[0] == values[1] == values[2]
    assert values[0] == placed.execute("SELECT ordelo_wa_progress_state(%s)", (ORDER,)).fetchone()[0]


def test_timing_facts(placed):
    paid(placed)
    delivery(placed, restaurant_confirmation_status="restaurant_accept", pickup_time="2026-12-08 12:30Z", status="assigned")
    event(placed, "payment_authorised", at="2026-12-08 11:51Z")
    event(placed, "delivered", at="2026-12-08 12:50Z")
    timing = projection(placed)["timing"]
    assert set(timing) == {"placed_at", "pickup_at", "payment_authorised_at"}  # delivered_at only once delivered
    delivery(placed, status="completed")
    event(placed, "payment_captured", at="2026-12-08 12:51Z")
    timing = projection(placed)["timing"]
    assert set(timing) == {"placed_at", "pickup_at", "payment_authorised_at", "payment_captured_at", "delivered_at"}
    assert placed.execute("SELECT order_progress(%s)->'timing'->>'delivered_at' = to_jsonb('2026-12-08 12:50Z'::timestamptz)#>>'{}'",
                          (ORDER,)).fetchone()[0] is True


def test_confirmation_deadline_only_for_a_decline_policy(placed):
    paid(placed)
    delivery(placed, dtts="2026-12-08 11:51Z")
    assert "confirmation" not in projection(placed)
    placed.execute("INSERT INTO ordelo_config(config_key,config_value) VALUES ('STRK_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION','decline'),"
                   "('STRK_RESTAURANT_CONFIRMATION_TIMEOUT_TIME','2') ON CONFLICT (config_key) DO UPDATE SET config_value=EXCLUDED.config_value")
    value = projection(placed)
    assert value["confirmation"]["on_timeout"] == "decline"
    assert placed.execute("SELECT order_progress(%s)->'confirmation'->>'deadline_at' = to_jsonb('2026-12-08 11:53Z'::timestamptz)#>>'{}'",
                          (ORDER,)).fetchone()[0] is True


def _keys(value):
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def test_projection_never_contains_private_details(placed):
    placed.execute("UPDATE food_order SET notes='private note' WHERE order_number=%s", (ORDER,))
    paid(placed)
    delivery(placed, customer_address="private address", cust_confirmation_code=918273, rest_confirmation_code=827364,
             status="assigned")
    dispatch(placed, "assigned")
    value = projection(placed)
    text = str(value)
    assert "private note" not in text and "private address" not in text
    assert "918273" not in text and "827364" not in text and CHAT not in text
    assert not _keys(value) & {"address", "notes", "phone", "customer_code", "destination", "recipient", "delivery"}


def test_unknown_order_is_null(placed):
    assert placed.execute("SELECT order_progress('STRK-NONE-1')").fetchone()[0] is None


def test_projection_permissions(placed):
    values = placed.execute("SELECT has_function_privilege('anon','public.order_progress(text,timestamp with time zone)','EXECUTE'), "
                            "has_function_privilege('authenticated','public.order_progress(text,timestamp with time zone)','EXECUTE'), "
                            "has_function_privilege('service_role','public.order_progress(text,timestamp with time zone)','EXECUTE')").fetchone()
    assert values == (False, False, True)


# ---- cutover guard: byte-identical milestone (invariant 8) --------------------------------------------------

DELIVERY_STAGES = [
    ("awaiting_payment", []),
    ("waiting_for_restaurant", ["paid", "UPDATE delivery_summary SET status='restaurant_unconfirmed'"]),
    ("accepted", ["UPDATE delivery_summary SET restaurant_confirmation_status='restaurant_accept'"]),
    ("looking_for_rider", ["UPDATE delivery_summary SET pickup_time='2026-12-08 12:30Z', status='unassigned'"]),
    ("rider_assigned", ["dispatch:assigned", "UPDATE delivery_summary SET status='assigned'"]),
    ("looking_for_rider", ["UPDATE delivery_dispatch SET status='declined'",
                           "UPDATE delivery_summary SET status='unassigned', redispatch_dtts='2026-12-08 12:20Z'"]),
    ("rider_assigned", ["dispatch:assigned", "UPDATE delivery_summary SET status='assigned', "
                        "restaurant_confirmation_status='restaurant_pickuptime_adjusted', pickup_time='2026-12-08 12:45Z'"]),
    ("on_its_way", ["UPDATE delivery_dispatch SET status='pickedup' WHERE status='assigned'"]),
    ("delivered", ["UPDATE delivery_dispatch SET status='completed' WHERE status='pickedup'",
                   "UPDATE delivery_summary SET status='completed'", "event:delivered", "event:payment_captured"]),
]
COLLECTION_STAGES = [
    ("awaiting_payment", ["collection"]),
    ("waiting_for_restaurant", ["paid"]),
    ("accepted", ["UPDATE takeaway_summary SET restaurant_confirmation_status='auto_accept'"]),
    ("preparing", ["UPDATE takeaway_summary SET pickup_time='2026-12-08 12:30Z', status='pickup_confirmed'"]),
    ("ready_for_collection", ["UPDATE takeaway_summary SET ready_at='2026-12-08 12:28Z'"]),
    ("collected", ["UPDATE takeaway_summary SET status='completed'", "event:collected"]),
]
CANCELLED_BRANCHES = [
    ("delivery", ["UPDATE delivery_summary SET status='timedout'"]),
    ("delivery", ["event:no_rider_found", "event:payment_captured"]),
    ("delivery", ["UPDATE delivery_summary SET status='declined', restaurant_confirmation_status='auto_decline'"]),
    ("delivery", ["UPDATE delivery_summary SET status='declined'", "release:completed"]),
    ("delivery", ["release:pending"]),
    ("collection", ["UPDATE takeaway_summary SET status='declined', restaurant_confirmation_status='restaurant_decline'",
                    "event:payment_captured"]),
]


def _apply(db, step):
    if step == "paid":
        paid(db)
    elif step == "collection":  # a takeaway order has a takeaway_summary and no delivery_summary
        db.execute("DELETE FROM delivery_summary WHERE order_number=%s", (ORDER,))
        takeaway(db)
    elif step.startswith("dispatch:"):
        dispatch(db, step.split(":")[1])
    elif step.startswith("event:"):
        event(db, step.split(":")[1])
    elif step.startswith("release:"):
        db.execute("INSERT INTO web_payment_release(order_number,reason,completed_at) VALUES (%s,'declined',"
                   + ("now()" if step.endswith("completed") else "NULL") + ")", (ORDER,))
    else:
        db.execute(step + " WHERE order_number=%s" if " WHERE " not in step else step.replace(" WHERE ", " WHERE order_number=%s AND "),
                   (ORDER,))


@pytest.fixture
def pre_p4(placed):
    """Live just before the swap: order_progress exists, ordelo_wa_progress_state still has its old body; one active binding.

    A delivery order with its delivery_summary; the "collection" step swaps it for a takeaway order."""
    placed.execute(PRE_P4.read_text())
    placed.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    placed.execute("INSERT INTO ordelo_wa_subscription(order_number,destination,expires_at) VALUES (%s,%s,now()+interval '1 hour')",
                   (ORDER, CHAT))
    return placed


def _identical(db):
    old, new = db.execute("SELECT ordelo_wa_progress_state(%s)::text, (order_progress(%s)->'milestone')::text",
                          (ORDER, ORDER)).fetchone()
    assert old is not None and old == new
    assert db.execute(guard_sql()).fetchall() == []
    return db.execute("SELECT order_progress(%s)->'milestone'->>'state'", (ORDER,)).fetchone()[0]


@pytest.mark.parametrize("stages", [DELIVERY_STAGES, COLLECTION_STAGES], ids=["delivery", "collection"])
def test_cutover_guard_milestone_is_byte_identical_at_every_stage(pre_p4, stages):
    for expected, steps in stages:
        for step in steps:
            _apply(pre_p4, step)
        assert _identical(pre_p4) == expected


@pytest.mark.parametrize("mode,steps", CANCELLED_BRANCHES)
def test_cutover_guard_milestone_is_byte_identical_when_cancelled(pre_p4, mode, steps):
    _apply(pre_p4, "paid")
    if mode == "collection":
        _apply(pre_p4, "collection")
    for step in steps:
        _apply(pre_p4, step)
    assert _identical(pre_p4) == "cancelled"


def test_cutover_guard_shows_the_one_intended_difference_a_charged_order_with_release_evidence(pre_p4):
    """The old body called this 'refunded'; nothing records a refund, so the projection now says refund_pending."""
    for step in ("paid", "event:payment_captured", "event:payment_released", "event:restaurant_declined"):
        _apply(pre_p4, step)
    [(_, number, old, new)] = pre_p4.execute(guard_sql()).fetchall()
    assert number == ORDER and '"payment": "refunded"' in old
    assert new == old.replace("refunded", "refund_pending")


def test_failed_delivery_is_terminal_with_its_own_timeline_and_payment(placed):
    paid(placed)
    event(placed, "payment_captured", at="2026-12-08 12:00Z")
    event(placed, "food_collected", at="2026-12-08 12:05Z")
    delivery(placed, status="failed", restaurant_confirmation_status="restaurant_accept")
    dispatch(placed, "failed")
    event(placed, "delivery_failed", at="2026-12-08 12:30Z")
    # later facts of any kind never move it
    event(placed, "delivered", at="2026-12-08 12:40Z")
    event(placed, "no_rider_found", at="2026-12-08 12:41Z")
    value = projection(placed)
    assert value["display_status"] == "failed"
    assert value["milestone"] == {"state": "failed", "collection": False}
    assert "cancel_reason" not in value
    assert value["payment"] == {"state": "captured", "captured": True}
    assert "delivery_failed" in [e["type"] for e in value["timeline"]]
    assert value["timing"]["failed_at"].startswith("2026-12-08T12:30:00")
    assert "delivered_at" not in value["timing"]


def test_failed_delivery_that_was_never_charged_stays_authorised(placed):
    paid(placed)
    delivery(placed, status="failed")
    assert projection(placed)["payment"] == {"state": "authorised", "captured": False}


def test_cutover_guard_reports_a_differing_binding(pre_p4):
    """The guard is not vacuous: a changed old body shows the binding with both texts."""
    pre_p4.execute("""CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_state(p_order_number text) RETURNS jsonb
                      LANGUAGE sql STABLE AS $$ SELECT '{"state": "awaiting_payment"}'::jsonb $$""")
    rows = pre_p4.execute(guard_sql()).fetchall()
    assert [(r[1], r[2], r[3]) for r in rows] == [(ORDER, '{"state": "awaiting_payment"}', '{"state": "awaiting_payment", "collection": false}')]
