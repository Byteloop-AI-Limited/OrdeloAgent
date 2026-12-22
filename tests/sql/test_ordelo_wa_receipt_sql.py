"""The payment receipt (notifications/ordelo_wa_receipt.sql): one per paid order, via the ticket or the invitation redeem."""

import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from tests.sql.test_ordelo_wa_sql import CHAT, INVITE, ORDER, PAGE, bind, call, chat_thread, order  # noqa: F401

RECEIPT_SQL = Path(__file__).resolve().parents[2] / "ordelo_datamodels" / "notifications" / "ordelo_wa_receipt.sql"
BASE_KEYS = {"order_number", "restaurant", "mode", "kind", "state", "authorised_at", "town"}
FULL_KEYS = BASE_KEYS | {"items", "service_charge", "delivery_fee", "small_order_fee", "final_order_value"}
NOTES, ADDRESS, CODE = "ring the bell twice", "12 Secret Lane", 4821


@pytest.fixture
def receipt_db(order):  # noqa: F811
    """The order fixture plus the live food_order fee columns (tests/sql/minimal_schema.sql lacks them), all rolled back."""
    order.execute("""ALTER TABLE food_order ADD COLUMN IF NOT EXISTS final_order_value float,
                     ADD COLUMN IF NOT EXISTS service_charge float, ADD COLUMN IF NOT EXISTS delivery_fee float""")
    order.execute("INSERT INTO restaurant_master(rest_ref, rest_name) VALUES ('STRK', 'Strikers') ON CONFLICT DO NOTHING")
    order.execute("""UPDATE food_order SET notes=%s, service_charge=0.99, delivery_fee=3.49, small_order_fee=0,
                     final_order_value=22.39 WHERE order_number=%s""", (NOTES, ORDER))
    order.execute("UPDATE order_item SET price=8.95, modifications=ARRAY['No onions'] WHERE order_id='TEST-47'")
    order.execute("INSERT INTO order_item(order_id,product_name,quantity,price) VALUES ('TEST-47','Chips',1,0.01)")
    order.execute("INSERT INTO thread(thread_id, agent) VALUES ('WEB-R1', 'WEB')")
    order.execute("""INSERT INTO web_order_request(idempotency_key,thread_id,body_hash,order_number,address)
                     VALUES ('k','WEB-R1','h',%s,%s)""", (ORDER, json.dumps({"line1": ADDRESS})))
    order.execute("INSERT INTO delivery_summary(order_number, cust_confirmation_code) VALUES (%s, %s)", (ORDER, CODE))
    return order


def pay(db):
    db.execute("UPDATE food_order SET payment_status='requires_capture' WHERE order_number=%s", (ORDER,))
    db.execute("""INSERT INTO order_customer_event(order_number, event_key, event_type, occurred_at)
                  VALUES (%s, 'payment_authorised', 'payment_authorised', '2026-12-08 12:00+00')""", (ORDER,))


def event(db, key):
    db.execute("INSERT INTO order_customer_event(order_number, event_key, event_type) VALUES (%s, %s, 'payment_captured')",
               (ORDER, key))


def claimed_ticket(db):
    ticket = db.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchone()[0]
    assert call(db, "order_event_claim", ticket)["result"] == "claimed"
    return ticket


def rows(db):
    return db.execute("SELECT order_number, ticket IS NOT NULL, kind FROM ordelo_wa_receipt").fetchall()


def assert_private(payload):
    text = json.dumps(payload)
    for secret in (NOTES, ADDRESS, str(CODE), CHAT, "/o/"):
        assert secret not in text
    assert not {"notes", "address", "recipient", "destination", "code"} & set(payload)


def test_ticket_claims_full_receipt_once_and_redeem_after_gets_none(receipt_db):
    bind(receipt_db)
    pay(receipt_db)
    ticket = claimed_ticket(receipt_db)
    got = call(receipt_db, "receipt_claim", ticket)
    assert got.pop("result") == "claimed"
    assert set(got) == FULL_KEYS
    assert got["order_number"] == ORDER and got["restaurant"] == "Strikers" and got["mode"] == "delivery"
    assert got["kind"] == "full" and got["state"] == "waiting_for_restaurant"
    assert got["authorised_at"].startswith("2026-12-08T12:00:00")
    assert got["town"] is None
    assert got["items"] == [
        {"product_name": "TEST3100", "quantity": 2, "price": 8.95, "modifications": ["No onions"]},
        {"product_name": "Chips", "quantity": 1, "price": 0.01, "modifications": []},
    ]
    assert (got["service_charge"], got["delivery_fee"], got["small_order_fee"], got["final_order_value"]) == (
        0.99, 3.49, 0, 22.39)
    assert_private(got)
    assert rows(receipt_db) == [(ORDER, True, "full")]
    assert call(receipt_db, "receipt_claim", ticket) == {"result": "already_sent"}

    # A later invitation for the same order (new chat binding) never sends a second receipt.
    call(receipt_db, "stop", CHAT)
    assert call(receipt_db, "issue_invitation", ORDER, PAGE, INVITE)
    redeemed = call(receipt_db, "redeem_invitation", INVITE.hex(), CHAT, chat_thread(receipt_db))
    assert redeemed["order_number"] == ORDER and "receipt" not in redeemed
    assert rows(receipt_db) == [(ORDER, True, "full")]


def test_redeem_after_payment_returns_receipt_and_ticket_after_gets_none(receipt_db):
    pay(receipt_db)
    redeemed = bind(receipt_db)
    receipt = redeemed.pop("receipt")
    assert redeemed == {"state": "waiting_for_restaurant", "collection": False, "order_number": ORDER}
    assert set(receipt) == FULL_KEYS and receipt["kind"] == "full"
    assert receipt["town"] is None  # no checkout session row for WEB-R1
    assert_private(receipt)
    assert rows(receipt_db) == [(ORDER, False, "full")]
    event(receipt_db, "captured")
    assert call(receipt_db, "receipt_claim", claimed_ticket(receipt_db)) == {"result": "already_sent"}
    assert rows(receipt_db) == [(ORDER, False, "full")]


def test_unpaid_redeem_has_no_receipt_and_unpaid_ticket_is_not_paid(receipt_db):
    redeemed = bind(receipt_db)
    assert "receipt" not in redeemed and redeemed["state"] == "awaiting_payment"
    event(receipt_db, "before-payment")
    assert call(receipt_db, "receipt_claim", claimed_ticket(receipt_db)) == {"result": "not_paid"}
    assert rows(receipt_db) == []


def test_missing_and_dropped(receipt_db):
    assert call(receipt_db, "receipt_claim", uuid4()) == {"result": "missing"}
    bind(receipt_db)
    pay(receipt_db)
    pending = receipt_db.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchone()[0]
    assert call(receipt_db, "receipt_claim", pending) == {"result": "missing"}  # not yet claimed by the event worker
    assert call(receipt_db, "order_event_claim", pending)["result"] == "claimed"
    call(receipt_db, "stop", CHAT)
    assert call(receipt_db, "receipt_claim", pending) == {"result": "dropped"}
    assert rows(receipt_db) == []


@pytest.mark.parametrize("level, kind", [("full", "full"), ("recovered", "full"), ("status_only", "summary")])
def test_invitation_kind_follows_the_page_grant_level(receipt_db, level, kind):
    bind(receipt_db)
    receipt_db.execute("UPDATE order_access_grant SET detail_level=%s WHERE order_number=%s", (level, ORDER))
    pay(receipt_db)
    got = call(receipt_db, "receipt_claim", claimed_ticket(receipt_db))
    assert got["result"] == "claimed" and got["kind"] == kind
    assert set(got) - {"result"} == (FULL_KEYS if kind == "full" else BASE_KEYS)
    assert_private(got)


def direct_binding(db, destination=CHAT):
    """A binding made by neither an invitation nor an entry (or by the entry path, set up by the caller)."""
    db.execute("""INSERT INTO ordelo_wa_subscription(order_number, destination, expires_at, staged_state, sent_state)
                  VALUES (%s, %s, now() + interval '1 hour', ordelo_wa_progress_state(%s), ordelo_wa_progress_state(%s))""",
               (ORDER, destination, ORDER, ORDER))
    chat_thread(db, recipient=destination)


def entry(db, destination):
    db.execute("""INSERT INTO ordelo_wa_entry(token_hash, destination, expires_at, claimed_thread_id, claimed_at)
                  VALUES (%s, %s, now() + interval '1 day', 'WEB-R1', now())""", (sha256(b"entry").digest(), destination))
    db.execute("INSERT INTO ordelo_wa_entry_checkout(thread_id, token_hash) VALUES ('WEB-R1', %s)",
               (sha256(b"entry").digest(),))


def test_a_later_checkout_of_the_same_link_is_full(receipt_db):
    """ADR-0030: every checkout claims the link, so a re-claim's order also gets the full receipt."""
    receipt_db.execute("UPDATE food_order SET action='takeaway' WHERE order_number=%s", (ORDER,))
    receipt_db.execute("""INSERT INTO ordelo_wa_entry(token_hash, destination, expires_at, claimed_thread_id, claimed_at)
                          VALUES (%s, %s, now() + interval '1 day', 'WEB-FIRST', now())""",
                       (sha256(b"entry").digest(), CHAT))
    receipt_db.execute("INSERT INTO ordelo_wa_entry_checkout(thread_id, token_hash) VALUES ('WEB-R1', %s)",
                       (sha256(b"entry").digest(),))
    direct_binding(receipt_db)
    pay(receipt_db)
    got = call(receipt_db, "receipt_claim", claimed_ticket(receipt_db))
    assert got["result"] == "claimed" and got["kind"] == "full"


@pytest.mark.parametrize("entry_destination, kind", [(CHAT, "full"), ("447700900002", "summary"), (None, "summary")])
def test_chat_link_checkout_is_full_and_anything_else_summary(receipt_db, entry_destination, kind):
    receipt_db.execute("UPDATE food_order SET action='takeaway' WHERE order_number=%s", (ORDER,))
    if entry_destination:
        entry(receipt_db, entry_destination)
    direct_binding(receipt_db)
    pay(receipt_db)
    got = call(receipt_db, "receipt_claim", claimed_ticket(receipt_db))
    assert got["result"] == "claimed" and got["kind"] == kind and got["mode"] == "collection"
    assert set(got) - {"result"} == (FULL_KEYS if kind == "full" else BASE_KEYS)
    assert_private(got)
    assert rows(receipt_db) == [(ORDER, True, kind)]


def test_receipt_grants(receipt_db):
    receipt_db.execute(RECEIPT_SQL.read_text())  # its own grants decide (conftest grants service_role every table)
    priv = lambda kind, role, obj, p: receipt_db.execute(  # noqa: E731
        f"SELECT has_{kind}_privilege(%s,%s,%s)", (role, obj, p)).fetchone()[0]
    for role in ("anon", "authenticated", "service_role"):
        assert not priv("table", role, "ordelo_wa_receipt", "SELECT"), role
        assert not priv("function", role, "ordelo_wa_receipt_take(uuid,uuid)", "EXECUTE"), role
        assert not priv("function", role, "ordelo_wa_receipt_payload(uuid)", "EXECUTE"), role
    for role in ("public", "anon", "authenticated"):
        assert not priv("function", role, "ordelo_wa_receipt_claim(uuid)", "EXECUTE"), role
        assert not priv("function", role, "ordelo_wa_receipt_resend(text,text)", "EXECUTE"), role
    assert priv("function", "service_role", "ordelo_wa_receipt_claim(uuid)", "EXECUTE")
    assert priv("function", "service_role", "ordelo_wa_receipt_resend(text,text)", "EXECUTE")
    assert receipt_db.execute("SELECT relrowsecurity FROM pg_class WHERE oid='ordelo_wa_receipt'::regclass").fetchone()[0]


def test_receipt_carries_the_checkout_town_for_the_order_page(receipt_db):
    receipt_db.execute("INSERT INTO web_session_meta(thread_id, visitor_id, cust_id, rest_ref, mode, town_slug) VALUES ('WEB-R1', 'v', 'c', 'STRK', 'delivery', 'orpington')")
    pay(receipt_db)
    assert bind(receipt_db)["receipt"]["town"] == "orpington"


RESEND_KEYS = {"result", "payment_state", "paid_at"}


def test_resend_returns_the_same_receipt_every_time_and_leaves_the_once_only_row_alone(receipt_db):
    pay(receipt_db)
    first = bind(receipt_db)["receipt"]
    before = rows(receipt_db)
    held = call(receipt_db, "receipt_resend", CHAT, ORDER)
    assert (held["result"], held["payment_state"], held["paid_at"]) == ("ok", "authorised", None)
    assert {k: v for k, v in held.items() if k not in RESEND_KEYS} == first
    event(receipt_db, "captured")
    paid = call(receipt_db, "receipt_resend", CHAT, None)  # the chat's only paid order
    assert paid["payment_state"] == "captured" and paid["paid_at"]
    assert paid["order_number"] == ORDER and paid["final_order_value"] == 22.39
    assert_private(paid)
    assert rows(receipt_db) == before


def test_resend_does_not_use_up_the_automatic_receipt(receipt_db):
    bind(receipt_db)
    pay(receipt_db)
    assert call(receipt_db, "receipt_resend", CHAT, ORDER)["result"] == "ok"
    assert rows(receipt_db) == []
    assert call(receipt_db, "receipt_claim", claimed_ticket(receipt_db))["result"] == "claimed"


def test_resend_needs_a_live_paid_binding_of_that_sender(receipt_db):
    no_access = {"result": "no_access"}
    bind(receipt_db)
    assert call(receipt_db, "receipt_resend", CHAT, ORDER) == no_access  # unpaid
    pay(receipt_db)
    assert call(receipt_db, "receipt_resend", "447700900002", ORDER) == no_access
    assert call(receipt_db, "receipt_resend", CHAT, "STRK-ZZZZ-99") == no_access
    assert call(receipt_db, "receipt_resend", None, ORDER) == no_access
    receipt_db.execute("UPDATE ordelo_wa_subscription SET expires_at = now() - interval '1 minute'")
    assert call(receipt_db, "receipt_resend", CHAT, ORDER) == no_access
    receipt_db.execute("UPDATE ordelo_wa_subscription SET expires_at = now() + interval '1 hour', stopped_at = now()")
    assert call(receipt_db, "receipt_resend", CHAT, ORDER) == no_access


def test_resend_keeps_a_summary_chat_without_items_or_prices(receipt_db):
    direct_binding(receipt_db)
    pay(receipt_db)
    got = call(receipt_db, "receipt_resend", CHAT, ORDER)
    assert got["kind"] == "summary" and set(got) == BASE_KEYS | RESEND_KEYS


def test_resend_has_nothing_to_send_once_the_hold_is_released(receipt_db):
    bind(receipt_db)
    pay(receipt_db)
    receipt_db.execute("UPDATE delivery_summary SET status='declined' WHERE order_number=%s", (ORDER,))
    receipt_db.execute("""INSERT INTO order_customer_event(order_number, event_key, event_type) VALUES
                          (%s, 'restaurant_declined', 'restaurant_declined'), (%s, 'payment_released', 'payment_released')""",
                       (ORDER, ORDER))
    assert call(receipt_db, "receipt_resend", CHAT, ORDER) == {"result": "not_charged", "order_number": ORDER}


def test_resend_asks_which_order_when_the_chat_has_several(receipt_db):
    direct_binding(receipt_db)
    pay(receipt_db)
    other = "STRK-SECOND-48"
    receipt_db.execute("""INSERT INTO food_order SELECT (jsonb_populate_record(f, jsonb_build_object(
                          'order_id', 'TEST-48', 'order_number', %s::text))).* FROM food_order f WHERE order_number=%s""", (other, ORDER))
    receipt_db.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (other,))
    receipt_db.execute("""INSERT INTO ordelo_wa_subscription(order_number, destination, expires_at)
                          VALUES (%s, %s, now() + interval '1 hour')""", (other, CHAT))
    assert call(receipt_db, "receipt_resend", CHAT, None) == {"result": "choose", "order_numbers": sorted([ORDER, other])}
    assert call(receipt_db, "receipt_resend", CHAT, ORDER)["order_number"] == ORDER
