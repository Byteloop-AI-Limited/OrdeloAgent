"""The order progress change signal (notifications/order_progress.sql, P3; ADR 0020 decision 4).

Deferred constraint triggers call order_progress_changed() at COMMIT, so these tests commit real rows (a unique order
number, removed in teardown) instead of using the force-rolled-back `order` fixture. net.http_post is the conftest
stand-in that records calls in net.http_calls.
"""

import time
from hashlib import sha256

import pytest

from tests.sql.conftest import _connect

ORDER = "STRK-TEST-9301"
CHAT = "447700900093"
CHAT_THREAD = "ORDELO_WA-00000000-0000-0000-0000-000000009301"
PAGE = sha256(b"signal page").digest()
INVITE = sha256(b"signal invite").digest()
URL = " https://peer.example/ "  # trimmed and trailing '/' removed, like utils_common/ordelo_wa/app_url.py


def _cleanup(conn):
    conn.execute("DELETE FROM ordelo_wa_order_event WHERE order_number = %s", (ORDER,))
    conn.execute("DELETE FROM ordelo_wa_subscription WHERE order_number = %s", (ORDER,))
    conn.execute("DELETE FROM ordelo_wa_invitation WHERE order_number = %s", (ORDER,))
    for table in ("order_customer_event", "web_payment_release", "delivery_dispatch", "delivery_summary",
                  "takeaway_summary", "order_access_grant"):
        conn.execute(f"DELETE FROM {table} WHERE order_number = %s", (ORDER,))
    conn.execute("DELETE FROM order_item WHERE order_id = 'TEST-9301'")
    conn.execute("DELETE FROM food_order WHERE order_number = %s", (ORDER,))
    conn.execute("DELETE FROM thread WHERE thread_id = %s", (CHAT_THREAD,))
    conn.execute("DELETE FROM ordelo_config WHERE config_key = 'ORDELO_WA_APP_URL'")
    conn.execute("DELETE FROM net.http_calls WHERE url LIKE 'https://peer.example%%'")


@pytest.fixture
def committed(sql_env):
    """A committed web delivery order (unpaid) and the peer URL; `bound` adds the live chat binding."""
    conn = _connect()
    _cleanup(conn)
    conn.execute("""
        INSERT INTO food_order(order_id, order_number, origin_channel, payment_mode, action, payment_status, total_price)
        VALUES ('TEST-9301', %s, 'web', 'test', 'delivery', 'requires_payment', 20)
    """, (ORDER,))
    conn.execute("INSERT INTO order_item(order_id, product_name, quantity) VALUES ('TEST-9301', 'TEST3100', 1)")
    conn.execute("INSERT INTO order_access_grant(order_number, kind, secret_hash, expires_at) "
                 "VALUES (%s, 'page_token', %s, now() + interval '1 hour')", (ORDER, PAGE))
    conn.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    conn.execute("INSERT INTO ordelo_config(config_key, config_value) VALUES ('ORDELO_WA_APP_URL', %s)", (URL,))
    try:
        yield conn
    finally:
        if not conn.autocommit:
            conn.rollback()
            conn.autocommit = True
        _cleanup(conn)
        conn.close()


@pytest.fixture
def bound(committed):
    committed.execute("INSERT INTO thread(thread_id, agent, recipient, is_active) VALUES (%s, 'ORDELO_WA', %s, true)",
                      (CHAT_THREAD, CHAT))
    assert committed.execute("SELECT ordelo_wa_issue_invitation(%s, %s, %s)", (ORDER, PAGE, INVITE)).fetchone()[0]
    assert committed.execute("SELECT ordelo_wa_redeem_invitation(%s, %s, %s)",
                             (INVITE.hex(), CHAT, CHAT_THREAD)).fetchone()[0]
    assert tickets(committed) == [] and posts(committed) == []
    return committed


def tickets(conn):
    return [str(r[0]) for r in conn.execute(
        "SELECT id FROM ordelo_wa_order_event WHERE order_number = %s ORDER BY version", (ORDER,))]


def posts(conn):
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT url, headers->>'X-Ordelo-Event' FROM net.http_calls WHERE url LIKE 'https://peer.example%%' ORDER BY id")]


def pay(conn):
    conn.execute("UPDATE food_order SET payment_status = 'paid' WHERE order_number = %s", (ORDER,))


def test_a_write_stages_one_ticket_and_posts_once_at_commit(bound):
    bound.autocommit = False
    pay(bound)
    assert posts(bound) == [] and tickets(bound) == []  # deferred: nothing before COMMIT
    bound.commit()
    bound.autocommit = True
    ticket, = tickets(bound)
    assert posts(bound) == [("https://peer.example/order-event-wake", ticket)]
    headers = bound.execute("SELECT headers FROM net.http_calls WHERE headers->>'X-Ordelo-Event' = %s", (ticket,)).fetchone()[0]
    assert headers["Content-Type"] == "application/json"
    assert bound.execute("SHOW lock_timeout").fetchone()[0] == "0"  # the 200ms is scoped to the function

    # Watched column rewritten to the same value: no trigger; a projection-neutral change stages nothing new.
    pay(bound)
    bound.execute("UPDATE delivery_summary SET rest_confirmation_code = 43 WHERE order_number = %s", (ORDER,))
    assert tickets(bound) == [ticket] and len(posts(bound)) == 1


def test_restaurant_accept_wakes_through_the_summary_trigger(bound):
    pay(bound)
    first, = tickets(bound)
    bound.execute("UPDATE delivery_summary SET restaurant_confirmation_status = 'restaurant_accept', status = 'unassigned' "
                  "WHERE order_number = %s", (ORDER,))
    staged = tickets(bound)
    assert len(staged) == 2 and staged[0] == first
    assert posts(bound)[-1] == ("https://peer.example/order-event-wake", staged[1])


def test_rollback_stages_and_posts_nothing(bound):
    bound.autocommit = False
    pay(bound)
    bound.execute("INSERT INTO order_customer_event(order_number, event_key, event_type) "
                  "VALUES (%s, 'payment_authorised', 'payment_authorised')", (ORDER,))
    bound.rollback()
    bound.autocommit = True
    assert tickets(bound) == [] and posts(bound) == []


def test_lock_timeout_commits_the_write_and_stages_nothing(bound):
    warnings = []
    bound.add_notice_handler(lambda notice: warnings.append(notice.message_primary))
    holder = _connect(autocommit=False)
    try:
        holder.execute("SELECT 1 FROM ordelo_wa_subscription WHERE order_number = %s FOR UPDATE", (ORDER,))
        bound.autocommit = False
        pay(bound)
        started = time.monotonic()
        bound.commit()  # the trigger waits 200 ms for the row lock, warns, and lets the write commit
        elapsed = time.monotonic() - started
        bound.autocommit = True
    finally:
        holder.rollback()
        holder.close()
    assert elapsed < 2
    assert warnings == ["order_progress_changed skipped table=food_order sqlstate=55P03"]  # no phone, URL or error text
    assert bound.execute("SELECT payment_status FROM food_order WHERE order_number = %s", (ORDER,)).fetchone()[0] == "paid"
    assert tickets(bound) == [] and posts(bound) == []


def test_non_web_order_is_a_no_op(bound):
    bound.execute("UPDATE food_order SET origin_channel = 'whatsapp' WHERE order_number = %s", (ORDER,))
    pay(bound)
    bound.execute("INSERT INTO order_customer_event(order_number, event_key, event_type) VALUES (%s, 'k', 'payment_captured')",
                  (ORDER,))
    assert tickets(bound) == [] and posts(bound) == []


def test_order_without_a_live_binding_is_a_no_op(committed):
    pay(committed)
    committed.execute("INSERT INTO web_payment_release(order_number, reason) VALUES (%s, 'restaurant_declined')", (ORDER,))
    assert tickets(committed) == [] and posts(committed) == []


def test_stopped_binding_is_a_no_op(bound):
    bound.execute("UPDATE ordelo_wa_subscription SET stopped_at = now() WHERE order_number = %s", (ORDER,))
    pay(bound)
    assert tickets(bound) == [] and posts(bound) == []


@pytest.mark.parametrize("url", [None, "http://peer.example", "https://user:pw@peer.example", "https://peer.example/x",
                                 "https://peer.example?x=1", "   "])
def test_bad_url_skips_staging_and_post_but_the_write_commits(bound, url):
    if url is None:
        bound.execute("DELETE FROM ordelo_config WHERE config_key = 'ORDELO_WA_APP_URL'")
    else:
        bound.execute("UPDATE ordelo_config SET config_value = %s WHERE config_key = 'ORDELO_WA_APP_URL'", (url,))
    pay(bound)
    assert bound.execute("SELECT payment_status FROM food_order WHERE order_number = %s", (ORDER,)).fetchone()[0] == "paid"
    assert tickets(bound) == [] and posts(bound) == []


def test_triggers_are_deferred_constraint_triggers_on_the_watched_columns(sql_env):
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT c.relname, t.tgname, t.tgdeferrable, t.tginitdeferred, t.tgconstraint <> 0,
                   coalesce((SELECT array_agg(a.attname::text ORDER BY a.attname) FROM pg_attribute a
                             WHERE a.attrelid = t.tgrelid AND a.attnum = ANY (t.tgattr)), '{}')
            FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
            WHERE t.tgfoid = 'public.order_progress_changed()'::regprocedure ORDER BY 1, 2""").fetchall()
    finally:
        conn.close()
    assert [(r[0], r[1], sorted(r[5])) for r in rows] == [
        ("delivery_dispatch", "order_progress_changed_insert", []),
        ("delivery_dispatch", "order_progress_changed_update", ["status"]),
        ("delivery_summary", "order_progress_changed_update",
         ["pickup_time", "redispatch_dtts", "restaurant_confirmation_status", "status"]),
        ("food_order", "order_progress_changed_update", ["payment_status"]),
        ("order_customer_event", "order_progress_changed_insert", []),
        ("takeaway_summary", "order_progress_changed_update",
         ["pickup_time", "ready_at", "restaurant_confirmation_status", "status"]),
        ("web_payment_release", "order_progress_changed_insert", []),
        ("web_payment_release", "order_progress_changed_update", ["completed_at"]),
    ]
    assert all(r[2] and r[3] and r[4] for r in rows)


def test_customer_event_and_dispatch_writes_wake(bound):
    pay(bound)
    count = len(tickets(bound))
    bound.execute("INSERT INTO order_customer_event(order_number, event_key, event_type) "
                  "VALUES (%s, 'payment_captured', 'payment_captured')", (ORDER,))
    assert len(tickets(bound)) == count + 1
    bound.execute("UPDATE delivery_summary SET restaurant_confirmation_status = 'restaurant_accept', status = 'assigned' "
                  "WHERE order_number = %s", (ORDER,))
    count = len(tickets(bound))
    bound.execute("INSERT INTO delivery_dispatch(order_number, rider_id, status) VALUES (%s, 'R9301', 'assigned')", (ORDER,))
    assert len(tickets(bound)) == count + 1
    assert posts(bound)[-1][1] == tickets(bound)[-1]


def test_takeaway_ready_and_release_completion_wake(bound):
    bound.execute("UPDATE food_order SET action = 'takeaway' WHERE order_number = %s", (ORDER,))
    bound.execute("INSERT INTO takeaway_summary(order_number) VALUES (%s)", (ORDER,))
    pay(bound)
    count = len(tickets(bound))
    bound.execute("UPDATE takeaway_summary SET ready_at = now() WHERE order_number = %s", (ORDER,))
    assert len(tickets(bound)) == count + 1
    assert posts(bound)[-1][1] == tickets(bound)[-1]
