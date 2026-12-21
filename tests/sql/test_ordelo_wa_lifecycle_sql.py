"""Latest accurate milestone and lifecycle coverage for the Ordelo chat (ordelo_wa_progress_state / claim).

Key Functions:
  - test_delivery_journey_with_redispatch: every milestone, and a second rider is a new snapshot
  - test_two_changes_before_a_claim_send_only_the_newest
  - test_cancellation_reason_and_payment_outcome
  - test_unpaid_release_stays_silent
  - test_collection_milestones
  - test_stop_before_claim_sends_nothing
"""

from __future__ import annotations

import pytest

from tests.sql.test_ordelo_wa_sql import CHAT, INVITE, ORDER, PAGE, bind, call, order  # noqa: F401  (fixture)


def state(db):
    return call(db, "progress_state", ORDER)


def paid(db):
    db.execute("UPDATE food_order SET payment_status='requires_capture' WHERE order_number=%s", (ORDER,))


def summary(db, **cols):
    sets = ", ".join(f"{k}=%s" for k in cols)
    db.execute(f"UPDATE delivery_summary SET {sets} WHERE order_number=%s", (*cols.values(), ORDER))


def dispatch(db, status):
    return db.execute("INSERT INTO delivery_dispatch(order_number, rider_id, status) VALUES (%s, 'R9', %s) "
                      "RETURNING dispatch_id", (ORDER, status)).fetchone()[0]


def event(db, event_type, payload=None):
    db.execute("INSERT INTO order_customer_event(order_number, event_key, event_type, data) VALUES (%s, %s, %s, %s)",
               (ORDER, event_type, event_type, '{"payload": %s}' % (payload or "{}")))


def send(db):
    """Stage, claim and finish one ticket: what the chat receives now, or None."""
    rows = db.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchall()
    if not rows:
        return None
    got = call(db, "order_event_claim", rows[0][0])
    call(db, "order_event_finish", rows[0][0], True)
    assert got["result"] == "claimed"
    return got["milestone"] if got["update_due"] else None


def test_delivery_journey_with_redispatch(order):  # noqa: F811
    bind(order)
    paid(order)
    assert send(order) == {"state": "waiting_for_restaurant", "collection": False}
    order.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    assert send(order) is None  # unconfirmed summary: still waiting
    summary(order, restaurant_confirmation_status="restaurant_accept")
    assert send(order) == {"state": "accepted", "collection": False}
    summary(order, pickup_time="2026-12-07 18:10+00", status="unassigned")
    assert send(order) == {"state": "looking_for_rider", "collection": False, "pickup": "18:10"}
    first = dispatch(order, "assigned")
    summary(order, status="assigned")
    assert send(order) == {"state": "rider_assigned", "collection": False, "pickup": "18:10", "rider": first}
    # dispatch_cancel_before_pickup: old dispatch declined, summary unassigned, redispatch stamped.
    order.execute("UPDATE delivery_dispatch SET status='declined' WHERE dispatch_id=%s", (first,))
    summary(order, status="unassigned", redispatch_dtts="2026-12-07 18:05+00")
    assert send(order) == {"state": "looking_for_rider", "collection": False, "pickup": "18:10",
                           "rider_changed": True}
    second = dispatch(order, "assigned")
    summary(order, status="assigned")
    assert send(order) == {"state": "rider_assigned", "collection": False, "pickup": "18:10", "rider": second,
                           "rider_changed": True}
    order.execute("UPDATE delivery_dispatch SET status='pickedup' WHERE dispatch_id=%s", (second,))
    assert send(order) == {"state": "on_its_way", "collection": False}
    order.execute("UPDATE delivery_dispatch SET status='completed' WHERE dispatch_id=%s", (second,))
    summary(order, status="completed")
    assert send(order) == {"state": "delivered", "collection": False}


def test_reassignment_never_staged_in_between_is_still_a_new_message(order):  # noqa: F811
    bind(order)
    paid(order)
    order.execute("INSERT INTO delivery_summary(order_number, status, pickup_time, restaurant_confirmation_status) "
                  "VALUES (%s, 'assigned', '2026-12-07 18:10+00', 'restaurant_accept')", (ORDER,))
    first = dispatch(order, "assigned")
    assert send(order)["rider"] == first
    # The whole redispatch happens between two sweeps.
    order.execute("UPDATE delivery_dispatch SET status='declined' WHERE dispatch_id=%s", (first,))
    summary(order, redispatch_dtts="2026-12-07 18:05+00")
    second = dispatch(order, "assigned")
    got = send(order)
    assert got["state"] == "rider_assigned" and got["rider"] == second and got["rider_changed"] is True


def test_two_changes_before_a_claim_send_only_the_newest(order):  # noqa: F811
    bind(order)
    paid(order)
    order.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    stale = order.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchall()[0][0]
    summary(order, restaurant_confirmation_status="auto_accept", pickup_time="2026-12-07 18:10+00", status="unassigned")
    got = call(order, "order_event_claim", stale)
    assert got["milestone"]["state"] == "looking_for_rider"
    call(order, "order_event_finish", stale, True)
    outcomes = order.execute("SELECT outcome, milestone->>'state' FROM ordelo_wa_order_event ORDER BY created_at").fetchall()
    assert outcomes == [("accepted", "looking_for_rider")]
    assert send(order) is None


def test_stale_ticket_behind_a_newer_pending_one_is_superseded(order):  # noqa: F811
    bind(order)
    paid(order)
    old = order.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchall()[0][0]
    order.execute("INSERT INTO delivery_summary(order_number, restaurant_confirmation_status) "
                  "VALUES (%s, 'restaurant_accept')", (ORDER,))
    new = order.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchall()[0][0]
    assert new != old and call(order, "order_event_claim", old) == {"result": "superseded"}
    assert call(order, "order_event_claim", new)["milestone"]["state"] == "accepted"


@pytest.mark.parametrize("setup,reason", [
    (("timedout", "restaurant_accept"), "no_rider"),
    (("declined", "auto_decline"), "not_answered"),
    (("declined", "restaurant_decline"), "restaurant_declined"),
])
def test_cancellation_reason_and_payment_outcome(order, setup, reason):  # noqa: F811
    bind(order)
    paid(order)
    order.execute("INSERT INTO delivery_summary(order_number, status, restaurant_confirmation_status) "
                  "VALUES (%s, %s, %s)", (ORDER, *setup))
    assert send(order) == {"state": "cancelled", "collection": False, "reason": reason,
                           "payment": "release_pending"}
    # A release job alone (the attempt) is not a release; only completion or release evidence is.
    order.execute("INSERT INTO web_payment_release(order_number, reason) VALUES (%s, 'declined')", (ORDER,))
    assert send(order) is None
    order.execute("UPDATE web_payment_release SET completed_at=now() WHERE order_number=%s", (ORDER,))
    assert send(order)["payment"] == "released"


def test_captured_then_cancelled_stays_refund_pending(order):  # noqa: F811
    bind(order)
    paid(order)
    order.execute("INSERT INTO delivery_summary(order_number, status) VALUES (%s, 'declined')", (ORDER,))
    event(order, "payment_captured")
    assert send(order)["payment"] == "refund_pending"
    event(order, "payment_released", '{"payment_cancelled": true}')
    assert send(order) is None  # nothing new: a refund is made by hand and never read from release evidence


def test_failed_delivery_is_sent_once_and_ends_the_chat_for_that_order(order):  # noqa: F811
    bind(order)
    paid(order)
    order.execute("INSERT INTO delivery_summary(order_number, status, restaurant_confirmation_status) "
                  "VALUES (%s, 'failed', 'restaurant_accept')", (ORDER,))
    assert send(order) == {"state": "failed", "collection": False}
    assert order.execute("SELECT final_milestone->>'state' FROM ordelo_wa_subscription WHERE order_number=%s", (ORDER,)).fetchone()[0] == "failed"
    order.execute("UPDATE delivery_summary SET status='completed' WHERE order_number=%s", (ORDER,))
    assert send(order) is None  # frozen
    assert not call(order, "issue_invitation", ORDER, PAGE, INVITE)  # no new link for a finished order


def test_rejection_events_cancel_a_paid_order_without_a_terminal_summary(order):  # noqa: F811
    bind(order)
    paid(order)
    event(order, "no_rider_found")
    assert send(order) == {"state": "cancelled", "collection": False, "reason": "no_rider",
                           "payment": "release_pending"}


def test_unpaid_release_stays_silent(order):  # noqa: F811
    bind(order)
    order.execute("INSERT INTO web_payment_release(order_number, reason) VALUES (%s, 'unpaid')", (ORDER,))
    assert state(order)["state"] == "awaiting_payment" and send(order) is None


def test_collection_milestones(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='requires_capture', action='takeaway' WHERE order_number=%s",
                  (ORDER,))
    order.execute("INSERT INTO takeaway_summary(order_number) VALUES (%s)", (ORDER,))
    assert send(order) == {"state": "waiting_for_restaurant", "collection": True}
    order.execute("UPDATE takeaway_summary SET restaurant_confirmation_status='restaurant_accept' WHERE order_number=%s",
                  (ORDER,))
    assert send(order) == {"state": "accepted", "collection": True}
    order.execute("UPDATE takeaway_summary SET pickup_time='2026-12-07 18:20+00', status='pickup_confirmed' "
                  "WHERE order_number=%s", (ORDER,))
    assert send(order) == {"state": "preparing", "collection": True, "pickup": "18:20"}
    order.execute("UPDATE takeaway_summary SET ready_at=now() WHERE order_number=%s", (ORDER,))
    assert send(order) == {"state": "ready_for_collection", "collection": True}


def test_stop_before_claim_sends_nothing(order):  # noqa: F811
    bind(order)
    paid(order)
    ticket = order.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchall()[0][0]
    order.execute("INSERT INTO delivery_summary(order_number, restaurant_confirmation_status) "
                  "VALUES (%s, 'restaurant_accept')", (ORDER,))
    call(order, "stop", CHAT)
    assert call(order, "order_event_claim", ticket) == {"result": "dropped"}
