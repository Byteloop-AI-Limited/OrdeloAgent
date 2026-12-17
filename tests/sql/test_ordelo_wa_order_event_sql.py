"""The order-event queue and chat-scoped proof claims (ADR-0029)."""

from hashlib import sha256
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from tests.sql.test_ordelo_wa_sql import (
    CHAT, CHAT_THREAD, DETAILS, INVITE, ORDER, PAGE, PLAIN, PLAIN_PAGE, PROGRESS_SQL,
    assign, bind, call, chat_thread, handover, link_claim, order, plain, rich,  # noqa: F401
)


def record(db, event_key, order_number=ORDER, event_id=None):
    return db.execute(
        """INSERT INTO order_customer_event(id, order_number, event_key, event_type, data)
           VALUES (coalesce(%s, nextval('order_customer_event_id_seq')), %s, %s, 'payment_captured', '{"private": true}')
           RETURNING id""",
        (event_id, order_number, event_key),
    ).fetchone()[0]


def stage(db, order_number=ORDER):
    return [row[0] for row in db.execute("SELECT ordelo_wa_stage_order_events(%s)", (order_number,))]


def test_frozen_final_status_survives_missing_summary(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    final = {"state": "delivered", "collection": False}
    order.execute("UPDATE ordelo_wa_subscription SET final_milestone=%s, staged_state=%s, sent_state=%s", (Jsonb(final), Jsonb(final), Jsonb(final)))
    assert stage(order) == []
    status, = call(order, "status", CHAT, ORDER)
    assert status["state"] == "delivered"


def test_cancel_reason_freezes_while_payment_advances(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    order.execute("INSERT INTO delivery_summary(order_number,status,restaurant_confirmation_status) VALUES (%s,'declined','auto_decline')", (ORDER,))
    first, = stage(order)
    initial = call(order, 'order_event_claim', first)
    assert initial['milestone']['reason'] == 'not_answered'
    assert initial['milestone']['payment'] == 'release_pending'
    call(order, 'order_event_finish', first, True)
    order.execute("UPDATE delivery_summary SET restaurant_confirmation_status='restaurant_unconfirmed' WHERE order_number=%s", (ORDER,))
    assert stage(order) == []
    order.execute("INSERT INTO order_customer_event(order_number,event_key,event_type) VALUES (%s,'released-test','payment_released')", (ORDER,))
    ticket, = stage(order)
    result = call(order, 'order_event_claim', ticket)
    assert result['update_due'] is True
    assert result['milestone']['reason'] == 'not_answered'
    assert result['milestone']['payment'] == 'released'
    status, = call(order, 'status', CHAT, ORDER)
    assert status['payment_state'] == 'released'


def test_stop_order_supersedes_pending_and_removes_status(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    ticket, = stage(order)
    assert call(order, "stop_order", ORDER, "test") == {"result": "stopped", "count": 1}
    assert order.execute("SELECT outcome FROM ordelo_wa_order_event WHERE id=%s", (ticket,)).fetchone()[0] == "superseded"
    assert call(order, "status", CHAT, ORDER) == []


@pytest.mark.parametrize("helper,role", [
    ("cleanup_delivery_order", "postgres"),
    ("test_reset_order_and_dispatch", "service_role"),
    ("test_reset_takeaway_order", "service_role"),
    ("clear_dispatch", "postgres"),
])
def test_test_helpers_stop_subscription_before_changes(order, helper, role):  # noqa: F811
    from pathlib import Path
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    if helper == "test_reset_takeaway_order":
        order.execute("UPDATE food_order SET action='takeaway' WHERE order_number=%s", (ORDER,))
        order.execute("INSERT INTO takeaway_summary(order_number,status) VALUES (%s,'restaurant_unconfirmed')", (ORDER,))
    else:
        order.execute("INSERT INTO delivery_summary(order_number,status) VALUES (%s,'restaurant_unconfirmed')", (ORDER,))
    if helper == "clear_dispatch":
        order.execute("INSERT INTO delivery_dispatch(order_number,rider_id,status) VALUES (%s,'R9','assigned')", (ORDER,))
    ticket, = stage(order)
    root = Path(__file__).resolve().parents[2]
    order.execute((root / "ordelo_datamodels" / "test_support" / (helper + ".sql")).read_text())
    order.execute("SET LOCAL ROLE " + role)
    if helper == "clear_dispatch":
        order.execute("SELECT clear_dispatch()")
    else:
        order.execute("SELECT " + helper + "(%s)", (ORDER,))
    order.execute("RESET ROLE")
    assert order.execute("SELECT outcome FROM ordelo_wa_order_event WHERE id=%s", (ticket,)).fetchone()[0] == "superseded"
    assert call(order, "status", CHAT, ORDER) == []
    assert stage(order) == []


def test_status_only_timing_does_not_stage_a_new_milestone(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status = 'paid' WHERE order_number = %s", (ORDER,))
    order.execute("INSERT INTO delivery_summary(order_number, pickup_time) VALUES (%s, '2026-12-08 01:08+00')", (ORDER,))
    ticket, = stage(order)
    claim = call(order, "order_event_claim", ticket)
    assert claim["milestone"] == {"state": "looking_for_rider", "collection": False, "pickup": "01:08"}
    call(order, "order_event_finish", ticket, True)
    queue = "SELECT to_jsonb(q) FROM ordelo_wa_order_event q WHERE q.order_number = %s"
    subscription = "SELECT to_jsonb(s) FROM ordelo_wa_subscription s WHERE s.order_number = %s"
    before = order.execute(queue, (ORDER,)).fetchall(), order.execute(subscription, (ORDER,)).fetchall()
    initial, = call(order, "status", CHAT, ORDER)

    # The full pickup instant moves by a day while the stored milestone's London HH:MM stays the same.
    order.execute("UPDATE delivery_summary SET pickup_time = '2026-12-09 01:08+00' WHERE order_number = %s", (ORDER,))
    for _ in range(2):
        order.execute(PROGRESS_SQL.read_text())
        current, = call(order, "status", CHAT, ORDER)
        assert current["timing"]["pickup_at"] != initial["timing"]["pickup_at"]
        assert current["pickup"] == initial["pickup"] == "01:08"
        assert stage(order) == []
        assert (order.execute(queue, (ORDER,)).fetchall(), order.execute(subscription, (ORDER,)).fetchall()) == before


@pytest.mark.parametrize("old_wake_first", [True, False])
def test_replacement_keeps_events_and_claims_the_due_milestone(order, old_wake_first):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET action='takeaway', payment_status='paid' WHERE order_number=%s", (ORDER,))
    order.execute("INSERT INTO takeaway_summary(order_number, ready_at) VALUES (%s, now())", (ORDER,))
    first_event = record(order, "first")
    old, = stage(order)
    assert stage(order) == [old]
    second_event = record(order, "second")
    new, = stage(order)
    assert new != old
    if old_wake_first:
        assert call(order, "order_event_claim", old) == {"result": "superseded"}
    result = call(order, "order_event_claim", new)
    assert result["result"] == "claimed"
    assert result["ticket"] == str(new)
    assert result["subscription_id"] == str(order.execute("SELECT id FROM ordelo_wa_subscription").fetchone()[0])
    assert result["version"] == 2 and result["chat_thread_id"] == CHAT_THREAD
    assert result["milestone"]["state"] == "ready_for_collection" and result["update_due"] is True
    assert [(row["id"], row["event_key"]) for row in result["events"]] == [
        (first_event, "first"), (second_event, "second"),
    ]
    assert all(set(row) == {"id", "event_key", "created_at"} for row in result["events"])
    if not old_wake_first:
        assert call(order, "order_event_claim", old) == {"result": "superseded"}
    assert call(order, "order_event_claim", new) == {"result": "missing"}
    call(order, "order_event_finish", new, True)
    assert call(order, "order_event_claim", new) == {"result": "missing"}
    assert stage(order) == []


def test_late_lower_id_is_staged_without_another_order_events(plain):  # noqa: F811
    bind(plain)
    other_invite = sha256(b"other order invitation").digest()
    other_chat = "447700900002"
    other_thread = chat_thread(plain, "ORDELO_WA-00000000-0000-0000-0000-000000000049", other_chat)
    assert call(plain, "issue_invitation", PLAIN, PLAIN_PAGE, other_invite)
    assert call(plain, "redeem_invitation", other_invite.hex(), other_chat, other_thread)
    plain.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    low = plain.execute("SELECT nextval('order_customer_event_id_seq')").fetchone()[0]
    high = record(plain, "higher-id-visible-first")
    other_id = record(plain, "another-order", PLAIN)
    assert low < high < other_id
    first = call(plain, "order_event_claim", stage(plain)[0])
    assert [row["id"] for row in first["events"]] == [high]
    call(plain, "order_event_finish", first["ticket"], True)
    record(plain, "lower-id-visible-later", event_id=low)
    second = call(plain, "order_event_claim", stage(plain)[0])
    assert second["version"] == 2 and second["update_due"] is False
    assert [row["id"] for row in second["events"]] == [low]
    call(plain, "order_event_finish", second["ticket"], False)
    assert plain.execute("SELECT outcome FROM ordelo_wa_order_event WHERE id=%s", (second["ticket"],)).fetchone() == (
        "unconfirmed",
    )
    other = call(plain, "order_event_claim", stage(plain, PLAIN)[0])
    assert [row["id"] for row in other["events"]] == [other_id]


def test_event_only_first_ticket_does_not_repeat_the_linked_milestone(order):  # noqa: F811
    linked = bind(order)
    event_id = record(order, "before-link")
    first = call(order, "order_event_claim", stage(order)[0])
    assert first["milestone"]["state"] == linked["state"]
    assert first["update_due"] is False and [row["id"] for row in first["events"]] == [event_id]


def test_versions_continue_across_subscription_replacement(order):  # noqa: F811
    bind(order)
    older_id = record(order, "old-binding")
    old = call(order, "order_event_claim", stage(order)[0])
    assert old["version"] == 1 and old["events"][0]["id"] == older_id
    call(order, "order_event_finish", old["ticket"], True)
    call(order, "stop", CHAT)
    order.execute("UPDATE thread SET is_active=false WHERE thread_id=%s", (CHAT_THREAD,))
    new_thread = chat_thread(order, "ORDELO_WA-00000000-0000-0000-0000-000000000048")
    assert call(order, "issue_invitation", ORDER, PAGE, INVITE)
    assert call(order, "redeem_invitation", INVITE.hex(), CHAT, new_thread)["order_number"] == ORDER
    new_id = record(order, "new-binding")
    current = call(order, "order_event_claim", stage(order)[0])
    assert current["version"] == 2 and current["chat_thread_id"] == new_thread
    assert current["subscription_id"] != old["subscription_id"]
    assert [row["id"] for row in current["events"]] == [new_id]


def test_event_with_no_stored_thread_routes_after_chat_closed(order):  # noqa: F811
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    bind(order)
    assert order.execute("SELECT chat_thread_id FROM ordelo_wa_subscription").fetchone() == (None,)
    other = chat_thread(order, "ORDELO_WA-00000000-0000-0000-0000-000000000049", "447700900002")
    record(order, "event")
    ticket, = stage(order)
    assert order.execute("SELECT chat_thread_id FROM ordelo_wa_order_event WHERE id=%s", (ticket,)).fetchone() == (None,)
    order.execute("UPDATE thread SET is_active=false WHERE thread_id=%s", (CHAT_THREAD,))
    result = call(order, "order_event_claim", ticket)
    assert result["result"] == "claimed" and result["thread_started"] is True
    assert result["chat_thread_id"] not in {CHAT_THREAD, other}
    assert order.execute("SELECT recipient FROM thread WHERE thread_id=%s",
                         (result["chat_thread_id"],)).fetchone() == (CHAT,)
    assert call(order, "order_event_claim", ticket) == {"result": "missing"}
    assert call(order, "order_event_claim", uuid4()) == {"result": "missing"}


def test_details_and_proof_each_resolve_a_replacement_chat(order):  # noqa: F811
    bind(order)
    ticket = rich(order, "start", ORDER, PAGE, True)
    code = sha256(b"123456")
    order.execute("UPDATE ordelo_wa_subscription SET chat_thread_id=%s", (CHAT_THREAD,))
    order.execute("UPDATE thread SET is_active=false WHERE thread_id=%s", (CHAT_THREAD,))
    first = rich(order, "claim", ticket, code.hexdigest())
    assert first["thread_started"] and first["chat_thread_id"] != CHAT_THREAD
    assert rich(order, "verify", ORDER, PAGE, code.digest(), Jsonb(DETAILS))["result"] == "verified"
    assign(order)
    previous = first["chat_thread_id"]
    for claim in (lambda: rich(order, "claim", ticket, None),
                  lambda: link_claim(order, ticket),
                  lambda: handover(order, ticket)):
        order.execute("UPDATE thread SET is_active=false WHERE thread_id=%s", (previous,))
        result = claim()
        assert result["destination"] == CHAT and result["thread_started"] is True
        assert result["chat_thread_id"] not in {previous, CHAT_THREAD}
        assert result["milestone"]["state"] == "rider_assigned"
        previous = result["chat_thread_id"]

def test_outbound_allocator_reuses_thread_without_touching_it(order):  # noqa: F811
    chat_thread(order)
    order.execute("UPDATE thread SET last_access_dtts=now()-interval '1 hour' WHERE thread_id=%s", (CHAT_THREAD,))
    consent = order.execute("SELECT ordelo_wa_consent_issue(%s, %s, %s, %s, 60)",
                            (CHAT, CHAT_THREAD, sha256(b"yes").digest(), sha256(b"no").digest())).fetchone()[0]
    assert consent["result"] == "issued"
    before, = order.execute("SELECT last_access_dtts FROM thread WHERE thread_id=%s", (CHAT_THREAD,)).fetchone()
    result = call(order, "thread_for_destination", CHAT)
    assert result == {"chat_thread_id": CHAT_THREAD, "thread_started": False}
    assert order.execute("SELECT last_access_dtts FROM thread WHERE thread_id=%s", (CHAT_THREAD,)).fetchone() == (before,)
    prompt = order.execute("SELECT generation, prompt_yes_hash IS NOT NULL FROM ordelo_wa_marketing_consent "
                           "WHERE sender=%s", (CHAT,)).fetchone()
    assert prompt == (consent["generation"], True)
    assert call(order, "thread_for_destination", "invalid") is None


def test_claim_carries_the_checkout_town_slug(order):  # noqa: F811
    order.execute("INSERT INTO thread(thread_id, agent) VALUES ('WEB-TOWN-47', 'WEB')")
    order.execute("""INSERT INTO web_session_meta(thread_id,visitor_id,cust_id,rest_ref,mode,town_slug)
                     VALUES ('WEB-TOWN-47','v','C-TOWN-47','STRK','delivery','orpington')""")
    order.execute("INSERT INTO web_order_request(idempotency_key,thread_id,body_hash,order_number) "
                  "VALUES ('town-47','WEB-TOWN-47','hash',%s)", (ORDER,))
    bind(order)
    record(order, "paid")
    claim = call(order, "order_event_claim", stage(order)[0])
    assert claim["result"] == "claimed" and claim["town"] == "orpington"
    assert "town" not in claim["milestone"]


@pytest.mark.parametrize("restaurant,phone,expected_name", [
    (True, '01689 123456', 'Test Kitchen'),
    (True, None, 'Test Kitchen'),
    (False, None, None),
])
def test_claim_restaurant_contact_does_not_change_milestone_or_due(order, restaurant, phone, expected_name):  # noqa: F811
    if restaurant:
        order.execute("INSERT INTO restaurant_master(rest_ref, rest_name, public_phone) VALUES ('STRK', %s, %s)",
                      (expected_name, phone))
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    first = call(order, "order_event_claim", stage(order)[0])
    assert first["result"] == "claimed" and first["update_due"] is True
    assert first["restaurant_name"] == expected_name and first["restaurant_phone"] == phone
    assert first["milestone"] == {"state": "waiting_for_restaurant", "collection": False}
    assert order.execute("SELECT sent_state FROM ordelo_wa_subscription WHERE order_number=%s", (ORDER,)).fetchone()[0] == first["milestone"]
    call(order, "order_event_finish", first["ticket"], True)
    record(order, "next-event")
    second = call(order, "order_event_claim", stage(order)[0])
    assert second["milestone"] == first["milestone"] and second["update_due"] is False
    assert second["restaurant_name"] == expected_name and second["restaurant_phone"] == phone


def test_claim_town_is_null_without_a_checkout_session(order):  # noqa: F811
    bind(order)
    record(order, "paid")
    claim = call(order, "order_event_claim", stage(order)[0])
    assert claim["result"] == "claimed" and "town" in claim and claim["town"] is None
