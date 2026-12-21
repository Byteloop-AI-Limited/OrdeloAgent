"""SQL tests of the WA support facts (phase 2): timing.rider_picked_up_at and payment_state.
    . order_progress timing.rider_picked_up_at: min(occurred_at) of food_collected, delivery only, nulls stripped.
    . ordelo_wa_status exposes payment_state at the top level and timing.rider_picked_up_at; milestone unchanged.
"""
import json

import pytest

from tests.sql.test_ordelo_wa_sql import order  # noqa: F401
from tests.sql.test_order_progress_sql import (CHAT, ORDER, PRE_P4, delivery, dispatch, event, paid,  # noqa: F401
                                               placed, projection, takeaway)


def status(db):
    rows = db.execute("SELECT ordelo_wa_status(%s,%s)", (CHAT, ORDER)).fetchone()[0]
    return rows[0]


@pytest.fixture
def bound(placed):  # noqa: F811
    placed.execute("INSERT INTO ordelo_wa_subscription(order_number,destination,expires_at) VALUES (%s,%s,now()+interval '1 hour')",
                   (ORDER, CHAT))
    return placed


def test_two_food_collected_events_give_the_min(bound):
    paid(bound)
    delivery(bound, status="assigned")
    event(bound, "food_collected", key="a", at="2026-12-08 12:10Z")
    event(bound, "food_collected", key="b", at="2026-12-08 12:05Z")
    t = projection(bound)["timing"]["rider_picked_up_at"]
    assert bound.execute("SELECT %s::timestamptz = '2026-12-08 12:05Z'::timestamptz", (t,)).fetchone()[0]
    assert "rider_picked_up_at" in status(bound)["timing"]
    assert "rider_picked_up_at" not in projection(bound)["milestone"]


def test_absent_without_event(bound):
    paid(bound)
    delivery(bound, status="assigned")
    assert "rider_picked_up_at" not in projection(bound)["timing"]
    assert "rider_picked_up_at" not in status(bound).get("timing", {})


def test_absent_for_collection_order(bound):
    paid(bound)
    bound.execute("DELETE FROM delivery_summary WHERE order_number=%s", (ORDER,))
    takeaway(bound)
    event(bound, "food_collected", at="2026-12-08 12:05Z")
    assert "rider_picked_up_at" not in projection(bound)["timing"]


def test_milestone_unchanged_by_food_collected(bound):
    paid(bound)
    delivery(bound, status="assigned")
    before = bound.execute("SELECT (order_progress(%s)->'milestone')::text", (ORDER,)).fetchone()[0]
    event(bound, "food_collected", at="2026-12-08 12:05Z")
    after = bound.execute("SELECT (order_progress(%s)->'milestone')::text", (ORDER,)).fetchone()[0]
    assert before == after


def test_payment_state_authorised_and_captured(bound):
    paid(bound)
    delivery(bound, status="assigned")
    assert status(bound)["payment_state"] == "authorised"
    event(bound, "payment_captured")
    assert status(bound)["payment_state"] == "captured"


@pytest.mark.parametrize("captured,state", [(False, "released"), (True, "refund_pending")])
def test_payment_state_released_or_charged(bound, captured, state):
    paid(bound)
    delivery(bound, status="declined", restaurant_confirmation_status="restaurant_decline")
    if captured:
        event(bound, "payment_captured")
    event(bound, "restaurant_declined")
    event(bound, "payment_released")
    assert status(bound)["payment_state"] == state


def test_payment_state_is_text_and_never_null(bound):
    assert bound.execute("SELECT ordelo_wa_status(%s,%s)", (CHAT, ORDER)).fetchone()[0] == []
    paid(bound)
    s = status(bound)
    assert isinstance(s["payment_state"], str)
    assert all(v is not None for v in s.values())
    json.dumps(s)


def test_restaurant_phone_from_public_phone_column(bound):
    paid(bound)
    ref = ORDER.split("-", 1)[0]
    assert "restaurant_phone" not in status(bound)
    bound.execute(
        "INSERT INTO restaurant_master (rest_ref, rest_name, public_phone) VALUES (%s, 'Test', '01689 000000')"
        " ON CONFLICT (rest_ref) DO UPDATE SET public_phone = excluded.public_phone", (ref,))
    assert status(bound)["restaurant_phone"] == "01689 000000"


def test_public_phone_backfill_fills_only_nulls(placed):  # noqa: F811
    from pathlib import Path
    sql = Path("ordelo_datamodels/migrations/restaurant_public_phone.sql").read_text()
    placed.execute("INSERT INTO restaurant_master (rest_ref, rest_name) VALUES ('BNAT', 'B'), ('CRMS', 'C')"
                   " ON CONFLICT (rest_ref) DO NOTHING")
    placed.execute("UPDATE restaurant_master SET public_phone = '0000' WHERE rest_ref = 'CRMS'")
    placed.execute(sql)
    placed.execute(sql)
    phones = dict(placed.execute("SELECT rest_ref, public_phone FROM restaurant_master WHERE rest_ref IN ('BNAT','CRMS')").fetchall())
    assert phones == {"BNAT": "01689637476", "CRMS": "0000"}
