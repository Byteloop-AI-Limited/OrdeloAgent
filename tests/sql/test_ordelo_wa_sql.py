"""Progress authority, worker isolation and sales credit against the installed SQL."""

from hashlib import sha256

import pytest

ORDER = "STRK-TEST-47"
CHAT = "447700900001"
PAGE = sha256(b"page").digest()
INVITE = sha256(b"invite").digest()


@pytest.fixture
def order(db):
    with db.transaction(force_rollback=True):
        db.execute("""
            INSERT INTO food_order(order_id, order_number, origin_channel, payment_mode,
                                   action, payment_status, total_price, rest_cost, commission_rate)
            VALUES ('TEST-47', %s, 'web', 'test', 'delivery', 'requires_payment', 20, 12, .1)
        """, (ORDER,))
        db.execute("INSERT INTO ordelo_wa_order(order_number) VALUES (%s)", (ORDER,))
        db.execute("INSERT INTO order_item(order_id,product_name,quantity) VALUES ('TEST-47','TEST3100',2)")
        db.execute("INSERT INTO ordelo_config(config_key,config_value) VALUES ('ORDELO_WA_PROGRESS_MODE','test')")
        db.execute("""
            INSERT INTO order_access_grant(order_number,kind,secret_hash,expires_at)
            VALUES (%s,'page_token',%s,now()+interval '1 hour')
        """, (ORDER, PAGE))
        yield db


def call(db, fn, *args):
    placeholders = ", ".join(["%s"] * len(args))
    return db.execute(f"SELECT ordelo_wa_{fn}({placeholders})", args).fetchone()[0]


def bind(db):
    assert call(db, "issue_invitation", ORDER, PAGE, INVITE)
    assert call(db, "redeem_invitation", INVITE.hex(), CHAT)["state"] == "awaiting_payment"


def test_one_use_grant_and_chat_scope(order):
    order.execute("UPDATE order_access_grant SET detail_level='recovered' WHERE order_number=%s", (ORDER,))
    assert not call(order, "issue_invitation", ORDER, PAGE, INVITE)
    order.execute("UPDATE order_access_grant SET detail_level='full' WHERE order_number=%s", (ORDER,))
    bind(order)
    assert call(order, "redeem_invitation", INVITE.hex(), "447700900002") is None
    assert call(order, "status", "447700900002", ORDER) == []
    assert set(call(order, "status", CHAT, ORDER)[0]) == {"order_number", "state", "collection"}
    assert call(order, "status", CHAT, "STRK-NONE-47") == []
    call(order, "stop", CHAT)
    assert call(order, "status", CHAT, ORDER) == []


def test_committed_state_repair_only_sends_current_progress(order):
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    # Simulate process loss after authorisation; no customer event exists.
    assert not order.execute("SELECT 1 FROM order_customer_event WHERE order_number=%s", (ORDER,)).fetchone()
    first = call(order, "stage_progress", ORDER)
    claim = call(order, "claim", first)
    assert claim["state"] == "waiting_for_restaurant"
    assert call(order, "claim", first) is None
    call(order, "finish", first, True)
    order.execute("INSERT INTO delivery_summary(order_number,pickup_time) VALUES (%s,'2026-12-07 18:10+00')", (ORDER,))
    old = call(order, "stage_progress", ORDER)
    order.execute("UPDATE delivery_summary SET pickup_time='2026-12-07 18:30+00' WHERE order_number=%s", (ORDER,))
    assert call(order, "claim", old) is None
    latest = call(order, "stage_progress", ORDER)
    assert call(order, "claim", latest)["pickup"] == "18:30"
    assert "notification_outbox" not in order.execute(
        "SELECT string_agg(conname, ' ') FROM pg_constraint WHERE conrelid='ordelo_wa_delivery'::regclass"
    ).fetchone()[0]


def test_stop_and_mixed_basket_prevent_delivery(order):
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    ticket = call(order, "stage_progress", ORDER)
    order.execute("INSERT INTO order_item(order_id,product_name,quantity) VALUES ('TEST-47','ordinary item',1)")
    assert call(order, "claim", ticket) is None
    call(order, "stop", CHAT)
    assert call(order, "claim", ticket) is None


def test_sales_credit_preserves_fulfilment_and_cut(order):
    order.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    assert order.execute("SELECT count,gross,your_cut FROM v_admin_orders_daily WHERE rest_ref='STRK'").fetchone() == (1, 20, 12)
    assert order.execute("SELECT count,gross,your_cut FROM v_admin_sales_daily WHERE rest_ref='STRK'").fetchone() == (0, 0, 12)
    assert order.execute("SELECT count,gross FROM v_ordelo_wa_sales_daily").fetchone() == (1, 20)
    assert not order.execute("SELECT has_function_privilege('anon','ordelo_wa_redeem_invitation(text,text)','EXECUTE')").fetchone()[0]
