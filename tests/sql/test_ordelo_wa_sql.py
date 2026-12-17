"""Progress authority, worker isolation and sales credit against the installed SQL."""

from datetime import datetime
from hashlib import sha256
from pathlib import Path

import pytest

ORDER = "STRK-TEST-47"
CHAT = "447700900001"
CHAT_THREAD = "ORDELO_WA-00000000-0000-0000-0000-000000000047"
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
        db.execute("""
            INSERT INTO order_access_grant(order_number,kind,secret_hash,expires_at)
            VALUES (%s,'page_token',%s,now()+interval '1 hour')
        """, (ORDER, PAGE))
        yield db


def call(db, fn, *args):
    placeholders = ", ".join(["%s"] * len(args))
    return db.execute(f"SELECT ordelo_wa_{fn}({placeholders})", args).fetchone()[0]


def chat_thread(db, thread_id=CHAT_THREAD, recipient=CHAT):
    db.execute("INSERT INTO thread(thread_id, agent, recipient, is_active) VALUES (%s, 'ORDELO_WA', %s, true) "
               "ON CONFLICT (thread_id) DO NOTHING", (thread_id, recipient))
    return thread_id


def bind(db):
    assert call(db, "issue_invitation", ORDER, PAGE, INVITE)
    claimed = call(db, "redeem_invitation", INVITE.hex(), CHAT, chat_thread(db))
    assert "chat_thread_id" not in claimed
    return claimed


def test_one_use_grant_and_chat_scope(order):
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    order.execute("UPDATE order_access_grant SET detail_level='recovered' WHERE order_number=%s", (ORDER,))
    assert not call(order, "issue_invitation", ORDER, PAGE, INVITE)
    order.execute("UPDATE order_access_grant SET detail_level='full' WHERE order_number=%s", (ORDER,))
    bind(order)
    assert call(order, "redeem_invitation", INVITE.hex(), "447700900002") is None
    assert call(order, "status", "447700900002", ORDER) == []
    assert set(call(order, "status", CHAT, ORDER)[0]) == {"order_number", "state", "collection", "timing", "payment_state"}
    assert call(order, "status", CHAT, "STRK-NONE-47") == []
    order.execute("UPDATE ordelo_wa_subscription SET expires_at = now()")
    assert call(order, "status", CHAT, None) == []
    order.execute("UPDATE ordelo_wa_subscription SET expires_at = now() + interval '1 hour'")
    call(order, "stop", CHAT)
    assert call(order, "status", CHAT, ORDER) == []


def test_status_without_timestamps_retains_legacy_shape(order):
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    bind(order)
    order.execute("UPDATE food_order SET order_dtts = NULL WHERE order_number = %s", (ORDER,))
    assert call(order, "status", CHAT, ORDER) == [
        {"order_number": ORDER, "state": "waiting_for_restaurant", "collection": False, "payment_state": "authorised"},
    ]


def status_times(status):
    return {key: datetime.fromisoformat(value) for key, value in status["timing"].items()}


def record_customer_event(db, event_type, instant, key=None):
    db.execute(
        """INSERT INTO order_customer_event(order_number, event_key, event_type, occurred_at)
           VALUES (%s, %s, %s, %s)""",
        (ORDER, key or event_type, event_type, instant),
    )


def test_delivery_timing_uses_committed_events_and_current_dispatch(order):
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    bind(order)
    order.execute("SET LOCAL TIME ZONE 'America/New_York'")
    placed, authorised, captured, pickup, delivered = (
        "2026-12-08T00:38:00Z", "2026-12-08T00:39:00Z", "2026-12-08T00:40:00Z",
        "2026-12-08T01:08:00Z", "2026-12-08T00:43:00Z",
    )
    order.execute("UPDATE food_order SET order_dtts = %s WHERE order_number = %s", (placed, ORDER))
    instant = datetime.fromisoformat
    assert status_times(call(order, "status", CHAT, ORDER)[0]) == {"placed_at": instant(placed)}
    dispatch = assign(order, "pickedup")
    order.execute("UPDATE delivery_summary SET pickup_time = %s WHERE order_number = %s", (pickup, ORDER))
    assert status_times(call(order, "status", CHAT, ORDER)[0]) == {
        "placed_at": instant(placed), "pickup_at": instant(pickup),
    }
    record_customer_event(order, "payment_authorised", authorised)
    record_customer_event(order, "payment_captured", pickup, "duplicate_capture")
    record_customer_event(order, "payment_captured", captured)
    record_customer_event(order, "rider_assigned", captured)
    record_customer_event(order, "food_collected", captured)
    record_customer_event(order, "collected", delivered)
    status, = call(order, "status", CHAT, ORDER)
    assert status["state"] == "on_its_way"
    expected = {"placed_at": instant(placed), "pickup_at": instant(pickup),
                "payment_authorised_at": instant(authorised), "payment_captured_at": instant(captured),
                "rider_picked_up_at": instant(captured)}
    assert status_times(status) == expected

    order.execute("UPDATE delivery_dispatch SET status = 'declined' WHERE dispatch_id = %s", (dispatch,))
    order.execute("""UPDATE delivery_summary SET status = 'unassigned', redispatch_dtts = now()
                     WHERE order_number = %s""", (ORDER,))
    status, = call(order, "status", CHAT, None)
    assert status["state"] == "looking_for_rider" and status["rider_changed"] is True
    assert status_times(status) == expected

    order.execute("UPDATE delivery_summary SET status = 'completed' WHERE order_number = %s", (ORDER,))
    status, = call(order, "status", CHAT, ORDER)
    assert status["state"] == "delivered"
    assert status_times(status) == expected
    record_customer_event(order, "delivered", delivered)
    assert status_times(call(order, "status", CHAT, ORDER)[0]) == expected | {"delivered_at": instant(delivered)}
    order.execute("UPDATE delivery_summary SET status = 'declined' WHERE order_number = %s", (ORDER,))
    status, = call(order, "status", CHAT, ORDER)
    assert status["state"] == "cancelled"
    assert status_times(status) == expected


def test_collection_timing_uses_takeaway_ready_and_confirmed_collection(order):
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    bind(order)
    pickup, ready, collected = "2026-10-25T01:30:00Z", "2026-10-25T00:30:00Z", "2026-10-25T01:35:00Z"
    order.execute("UPDATE food_order SET action = 'takeaway' WHERE order_number = %s", (ORDER,))
    order.execute("INSERT INTO takeaway_summary(order_number, pickup_time, ready_at) VALUES (%s, %s, %s)",
                  (ORDER, pickup, ready))
    record_customer_event(order, "ready_for_collection", pickup)
    record_customer_event(order, "delivered", collected)
    status, = call(order, "status", CHAT, ORDER)
    assert status["state"] == "ready_for_collection" and status["collection"] is True
    assert set(status["timing"]) == {"placed_at", "pickup_at", "ready_at"}
    assert status_times(status)["pickup_at"] == datetime.fromisoformat(pickup)
    assert status_times(status)["ready_at"] == datetime.fromisoformat(ready)
    record_customer_event(order, "collected", collected)
    assert "collected_at" not in call(order, "status", CHAT, ORDER)[0]["timing"]
    order.execute("UPDATE takeaway_summary SET status = 'completed' WHERE order_number = %s", (ORDER,))
    status, = call(order, "status", CHAT, ORDER)
    assert status["state"] == "collected"
    assert status_times(status)["collected_at"] == datetime.fromisoformat(collected)
    assert "delivered_at" not in status["timing"]


def test_committed_state_repair_only_sends_current_progress(order):
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    # Simulate process loss after authorisation; no customer event exists.
    assert not order.execute("SELECT 1 FROM order_customer_event WHERE order_number=%s", (ORDER,)).fetchone()
    first = call(order, "stage_order_events", ORDER)
    claim = call(order, "order_event_claim", first)
    assert claim["milestone"]["state"] == "waiting_for_restaurant"
    assert call(order, "order_event_claim", first) == {"result": "missing"}
    call(order, "order_event_finish", first, True)
    order.execute("INSERT INTO delivery_summary(order_number,pickup_time) VALUES (%s,'2026-12-07 18:10+00')", (ORDER,))
    old = call(order, "stage_order_events", ORDER)
    order.execute("UPDATE delivery_summary SET pickup_time='2026-12-07 18:30+00' WHERE order_number=%s", (ORDER,))
    sent = call(order, "order_event_claim", old)  # the order moved on before the claim: the newest milestone, on this ticket
    assert sent["milestone"]["state"] == "looking_for_rider" and sent["milestone"]["pickup"] == "18:30"
    call(order, "order_event_finish", old, True)
    assert order.execute("SELECT ordelo_wa_stage_order_events(%s)", (ORDER,)).fetchall() == []  # nothing left to send
    assert "notification_outbox" not in order.execute(
        "SELECT string_agg(conname, ' ') FROM pg_constraint WHERE conrelid='ordelo_wa_order_event'::regclass"
    ).fetchone()[0]


def test_unpaid_claim_without_active_chat_drops_without_mutating_subscription(order):
    bind(order)
    order.execute("UPDATE thread SET is_active=false WHERE thread_id=%s", (CHAT_THREAD,))
    record_customer_event(order, "payment_handoff_started", "2026-12-14T12:00:00Z")
    ticket = call(order, "stage_order_events", ORDER)
    before = order.execute("SELECT staged_state, sent_state, event_version FROM ordelo_wa_subscription").fetchone()
    threads = order.execute("SELECT count(*) FROM thread").fetchone()
    assert call(order, "order_event_claim", ticket) == {"result": "no_chat"}
    assert order.execute("SELECT count(*) FROM thread").fetchone() == threads
    assert order.execute("SELECT outcome FROM ordelo_wa_order_event WHERE id=%s", (ticket,)).fetchone() == ("dropped",)
    assert order.execute("SELECT staged_state, sent_state, event_version FROM ordelo_wa_subscription").fetchone() == before


def test_unpaid_claim_uses_active_chat_without_touch(order):
    bind(order)
    order.execute("UPDATE thread SET last_access_dtts=now()-interval '1 hour' WHERE thread_id=%s", (CHAT_THREAD,))
    before = order.execute("SELECT last_access_dtts FROM thread WHERE thread_id=%s", (CHAT_THREAD,)).fetchone()
    record_customer_event(order, "payment_handoff_started", "2026-12-14T12:00:00Z")
    claim = call(order, "order_event_claim", call(order, "stage_order_events", ORDER))
    assert claim["result"] == "claimed" and claim["chat_thread_id"] == CHAT_THREAD
    assert claim["thread_started"] is False and claim["previous_thread_id"] is None and claim["customer_name"] is None
    assert order.execute("SELECT last_access_dtts FROM thread WHERE thread_id=%s", (CHAT_THREAD,)).fetchone() == before


def test_paid_claim_new_chat_has_latest_closed_thread_and_recorded_customer_name(order):
    bind(order)
    order.execute("UPDATE thread SET is_active=false, last_access_dtts=now()-interval '2 hours' WHERE thread_id=%s", (CHAT_THREAD,))
    last = "ORDELO_WA-00000000-0000-0000-0000-000000000048"
    chat_thread(order, last)
    order.execute("UPDATE thread SET is_active=false, last_access_dtts=now()-interval '1 hour' WHERE thread_id=%s", (last,))
    order.execute("INSERT INTO customer_master(cust_id,cust_name) VALUES ('W-TEST-47','Alex Example')")
    order.execute("UPDATE food_order SET payment_status='paid', recipient='W-TEST-47' WHERE order_number=%s", (ORDER,))
    claim = call(order, "order_event_claim", call(order, "stage_order_events", ORDER))
    assert claim["result"] == "claimed" and claim["thread_started"] is True
    assert claim["chat_thread_id"] not in (CHAT_THREAD, last)
    assert claim["previous_thread_id"] == last and claim["customer_name"] == "Alex Example"


def test_claim_does_not_return_synthetic_checkout_customer_key_as_name(order):
    bind(order)
    order.execute("INSERT INTO customer_master(cust_id,cust_name) VALUES ('W-TEST-47','W-TEST-47')")
    order.execute("UPDATE food_order SET payment_status='paid', recipient='W-TEST-47' WHERE order_number=%s", (ORDER,))
    claim = call(order, "order_event_claim", call(order, "stage_order_events", ORDER))
    assert claim["result"] == "claimed" and claim["customer_name"] is None


def test_status_excludes_unpaid_before_limit_and_for_exact_number(plain):
    bind(plain)
    other = sha256(b"other invitation").digest()
    assert call(plain, "issue_invitation", PLAIN, PLAIN_PAGE, other)
    assert call(plain, "redeem_invitation", other.hex(), CHAT, CHAT_THREAD)
    plain.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (PLAIN,))
    assert call(plain, "status", CHAT, ORDER) == []
    assert [row["order_number"] for row in call(plain, "status", CHAT, None)] == [PLAIN]
    assert call(plain, "status", CHAT, PLAIN)[0]["order_number"] == PLAIN


def test_stop_prevents_delivery(order):
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    ticket = call(order, "stage_order_events", ORDER)
    call(order, "stop", CHAT)
    assert call(order, "order_event_claim", ticket) == {"result": "dropped"}


def test_sales_credit_preserves_fulfilment_and_cut(order):
    order.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    assert order.execute("SELECT count,gross,your_cut FROM v_admin_orders_daily WHERE rest_ref='STRK'").fetchone() == (1, 20, 12)
    assert order.execute("SELECT count,gross,your_cut FROM v_admin_sales_daily WHERE rest_ref='STRK'").fetchone() == (0, 0, 12)
    assert order.execute("SELECT count,gross FROM v_ordelo_wa_sales_daily").fetchone() == (1, 20)
    assert not order.execute("SELECT has_function_privilege('anon','ordelo_wa_redeem_invitation(text,text,text)','EXECUTE')").fetchone()[0]


PROGRESS_SQL = Path(__file__).resolve().parents[2] / "ordelo_datamodels" / "notifications" / "ordelo_wa_progress.sql"
PEER_RPCS = ["issue_invitation(text,bytea,bytea)", "redeem_invitation(text,text,text)", "stop(text)", "status(text,text)",
             "stage_order_events(text)", "order_event_claim(uuid)", "order_event_finish(uuid,boolean)", "progress_enabled(text)"]


def test_worker_fence_grants(order):
    # conftest grants service_role every table after loading; re-apply the idempotent file so its own grants decide.
    order.execute(PROGRESS_SQL.read_text())
    priv = lambda kind, role, obj, p: order.execute(f"SELECT has_{kind}_privilege(%s,%s,%s)", (role, obj, p)).fetchone()[0]  # noqa: E731
    for table in ("ordelo_wa_invitation", "ordelo_wa_subscription", "ordelo_wa_order_event", "ordelo_wa_rich", "ordelo_wa_rich_check"):
        for role in ("anon", "authenticated", "service_role"):
            assert not priv("table", role, table, "SELECT"), (role, table)  # queue and destination are RPC-only
    for fn in PEER_RPCS + ["progress_state(text)"]:
        for role in ("public", "anon", "authenticated"):
            assert not priv("function", role, f"ordelo_wa_{fn}", "EXECUTE"), (role, fn)
    for fn in PEER_RPCS:
        assert priv("function", "service_role", f"ordelo_wa_{fn}", "EXECUTE"), fn


def test_retention_purges_only_due_rows(order):
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    call(order, "stage_order_events", ORDER)
    active = order.execute("SELECT id FROM ordelo_wa_subscription WHERE stopped_at IS NULL").fetchone()[0]
    # A second, long-stopped subscription on the same order with an old delivery row; the live one stays untouched.
    old = order.execute("""
        INSERT INTO ordelo_wa_subscription(order_number,destination,expires_at,stopped_at)
        VALUES (%s,'447700900003',now()-interval '40 days',now()-interval '31 days') RETURNING id""", (ORDER,)).fetchone()[0]
    order.execute("""INSERT INTO ordelo_wa_order_event
                    (subscription_id, order_number, chat_thread_id, version, milestone, events, created_at, outcome)
                    VALUES (%s,%s,%s,2,'{}','[]',now()-interval '91 days','accepted'),
                           (%s,%s,%s,3,'{}','[]',now()-interval '89 days','accepted')""",
                  (old, ORDER, CHAT_THREAD, old, ORDER, CHAT_THREAD))
    assert order.execute("SELECT ordelo_wa_purge()").fetchone()[0] == {
        "destinations_cleared": 1, "invitations_deleted": 0, "deliveries_deleted": 1, "details_deleted": 0}
    order.execute("UPDATE ordelo_wa_invitation SET expires_at=now()-interval '8 days'")
    assert order.execute("SELECT ordelo_wa_purge()").fetchone()[0] == {
        "destinations_cleared": 0, "invitations_deleted": 1, "deliveries_deleted": 0, "details_deleted": 0}
    assert order.execute("SELECT ordelo_wa_purge()").fetchone()[0] == {
        "destinations_cleared": 0, "invitations_deleted": 0, "deliveries_deleted": 0, "details_deleted": 0}
    assert order.execute("SELECT destination FROM ordelo_wa_subscription WHERE id=%s", (active,)).fetchone()[0] == CHAT
    assert order.execute("SELECT destination FROM ordelo_wa_subscription WHERE id=%s", (old,)).fetchone()[0] is None
    assert order.execute("SELECT count(*) FROM ordelo_wa_order_event WHERE subscription_id=%s", (active,)).fetchone()[0] == 1
    assert call(order, "status", CHAT, ORDER)[0]["order_number"] == ORDER  # the live chat still works
    assert order.execute("SELECT count(*) FROM ordelo_wa_order").fetchone()[0] == 1
    assert order.execute("SELECT schedule FROM cron.job WHERE jobname='job_ordelo_wa_purge'").fetchone()[0] == "40 3 * * *"
    assert not order.execute("SELECT has_function_privilege('service_role','ordelo_wa_purge()','EXECUTE')").fetchone()[0]


def test_expired_invitation_is_refused_then_reissued(order):
    assert call(order, "issue_invitation", ORDER, PAGE, INVITE)
    order.execute("UPDATE ordelo_wa_invitation SET expires_at=now()-interval '1 minute' WHERE order_number=%s", (ORDER,))
    assert call(order, "redeem_invitation", INVITE.hex(), CHAT) is None
    assert order.execute("SELECT count(*) FROM ordelo_wa_subscription").fetchone()[0] == 0
    fresh = sha256(b"fresh").digest()
    assert call(order, "issue_invitation", ORDER, PAGE, fresh)  # the page can issue a new one
    assert call(order, "redeem_invitation", INVITE.hex(), CHAT) is None  # the old secret is gone
    assert call(order, "redeem_invitation", fresh.hex(), CHAT)["order_number"] == ORDER


# --- S5: ordinary web orders opt in under their own switch; no Sales credit is written ---

PLAIN = "STRK-TEST-48"
PLAIN_PAGE = sha256(b"plain page").digest()
S4_PROGRESS_SQL = Path(__file__).resolve().parent / "fixtures" / "ordelo_wa_progress_s4.sql"


def _mode(db, key, value):
    db.execute("DELETE FROM ordelo_config WHERE config_key=%s", (key,))
    if value is not None:
        db.execute("INSERT INTO ordelo_config(config_key,config_value) VALUES (%s,%s)", (key, value))


@pytest.fixture
def plain(order):
    """An ordinary (unattributed) web test order next to the attributed one."""
    order.execute("""
        INSERT INTO food_order(order_id, order_number, origin_channel, payment_mode,
                               action, payment_status, total_price, rest_cost, commission_rate)
        VALUES ('TEST-48', %s, 'web', 'test', 'delivery', 'requires_payment', 20, 12, .1)
    """, (PLAIN,))
    order.execute("INSERT INTO order_item(order_id,product_name,quantity) VALUES ('TEST-48','TEST3100',2)")
    order.execute("""
        INSERT INTO order_access_grant(order_number,kind,secret_hash,expires_at)
        VALUES (%s,'page_token',%s,now()+interval '1 hour')
    """, (PLAIN, PLAIN_PAGE))
    yield order


def enabled(db, number):
    return db.execute("SELECT ordelo_wa_progress_enabled(%s)", (number,)).fetchone()[0]


def test_every_web_order_is_eligible_without_a_switch(plain):
    """No control switch (owner, 7 Dec 2026): config rows are ignored; only the order's origin matters."""
    for value in (None, "off"):
        _mode(plain, "ORDELO_WA_PROGRESS_MODE", value)
        _mode(plain, "ORDELO_WA_WEB_OPTIN_MODE", value)
        assert enabled(plain, ORDER) and enabled(plain, PLAIN)
    plain.execute("INSERT INTO order_item(order_id,product_name,quantity) VALUES ('TEST-48','ordinary item',1)")
    plain.execute("UPDATE food_order SET payment_mode='live', order_number=order_number WHERE order_number=%s", (PLAIN,))
    assert enabled(plain, PLAIN)  # real orders and mixed baskets too
    plain.execute("ALTER TABLE food_order DISABLE TRIGGER USER")  # origin is immutable in production
    plain.execute("UPDATE food_order SET origin_channel='whatsapp' WHERE order_number=%s", (PLAIN,))
    plain.execute("ALTER TABLE food_order ENABLE TRIGGER USER")
    assert not enabled(plain, PLAIN)  # restaurant WhatsApp orders keep their own channel
    assert not enabled(plain, "STRK-NONE-1")


def test_plain_order_progress_never_writes_credit(plain):
    plain.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (PLAIN,))
    before = plain.execute("SELECT count,gross,your_cut FROM v_admin_sales_daily WHERE rest_ref='STRK'").fetchone()
    wa_before = plain.execute("SELECT count(*) FROM v_ordelo_wa_sales_daily").fetchone()[0]
    assert call(plain, "issue_invitation", PLAIN, PLAIN_PAGE, INVITE)
    assert not call(plain, "progress_linked", PLAIN)
    assert not plain.execute("SELECT 1 FROM ordelo_wa_subscription WHERE order_number=%s", (PLAIN,)).fetchone()
    assert call(plain, "redeem_invitation", INVITE.hex(), CHAT, chat_thread(plain))["order_number"] == PLAIN
    assert call(plain, "progress_linked", PLAIN)
    assert plain.execute(
        "SELECT chat_thread_id FROM ordelo_wa_subscription WHERE order_number=%s", (PLAIN,),
    ).fetchone() == (None,)
    plain.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (PLAIN,))
    ticket = call(plain, "stage_order_events", PLAIN)
    assert call(plain, "order_event_claim", ticket)["milestone"]["state"] == "waiting_for_restaurant"
    call(plain, "order_event_finish", ticket, True)
    assert set(call(plain, "status", CHAT, PLAIN)[0]) == {"order_number", "state", "collection", "timing", "payment_state"}
    assert not plain.execute("SELECT 1 FROM ordelo_wa_order WHERE order_number=%s", (PLAIN,)).fetchone()
    assert plain.execute("SELECT count,gross,your_cut FROM v_admin_sales_daily WHERE rest_ref='STRK'").fetchone() == before
    assert plain.execute("SELECT count(*) FROM v_ordelo_wa_sales_daily").fetchone()[0] == wa_before
    call(plain, "stop", CHAT)
    assert call(plain, "status", CHAT, PLAIN) == []


def test_upgrade_from_live_s4_shape_is_idempotent(order):
    fk = """SELECT conrelid::regclass::text, confrelid::regclass::text, convalidated FROM pg_constraint
            WHERE contype='f' AND conrelid IN ('ordelo_wa_invitation'::regclass,'ordelo_wa_subscription'::regclass)
            ORDER BY 1"""
    order.execute("DROP TABLE ordelo_wa_order_event, ordelo_wa_subscription, ordelo_wa_invitation CASCADE")
    order.execute("DROP FUNCTION IF EXISTS ordelo_wa_redeem_invitation(text,text,text)")
    order.execute(S4_PROGRESS_SQL.read_text())
    assert {r[1] for r in order.execute(fk).fetchall()} == {"ordelo_wa_order"}
    _mode(order, "ORDELO_WA_PROGRESS_MODE", "test")  # the S4 functions still read the switch
    assert call(order, "issue_invitation", ORDER, PAGE, INVITE)
    assert call(order, "redeem_invitation", INVITE.hex(), CHAT)
    cleanup = PROGRESS_SQL.parents[1] / "migrations/ordelo_wa_order_event_cleanup.sql"
    for _ in range(2):  # the second apply must change nothing
        order.execute(PROGRESS_SQL.read_text())
        order.execute(cleanup.read_text())
        assert order.execute("SELECT to_regclass('public.ordelo_wa_delivery')").fetchone()[0] is None
        assert order.execute(fk).fetchall() == [("ordelo_wa_invitation", "food_order", True),
                                               ("ordelo_wa_subscription", "food_order", True)]
    assert order.execute("SELECT is_nullable FROM information_schema.columns WHERE table_name='ordelo_wa_subscription' "
                         "AND column_name='destination'").fetchone()[0] == "YES"
    assert order.execute("SELECT count(*) FROM ordelo_wa_subscription WHERE stopped_at IS NULL").fetchone()[0] == 1
    assert order.execute("SELECT count(*) FROM ordelo_wa_invitation").fetchone()[0] == 1


# --- S3: rich details unlocked by a code Ordelo sends to the linked chat ---

DETAILS = {"restaurant": "Strikers Sports Bar", "phone": "01689000000", "items": [{"name": "TEST3100", "quantity": 2}],
           "total": 20}


def rich(db, fn, *args):
    return db.execute(f"SELECT ordelo_wa_rich_{fn}({', '.join(['%s'] * len(args))})", args).fetchone()[0]


def code_sent(db, code="123456", private=True):
    ticket = rich(db, "start", ORDER, PAGE, private)
    claimed = rich(db, "claim", ticket, sha256(code.encode()).hexdigest())
    assert claimed == {"kind": "code", "destination": CHAT, "order_number": ORDER, "chat_thread_id": CHAT_THREAD, "thread_started": False}
    return ticket


def test_rich_unlock_lifecycle(order):
    from psycopg.types.json import Jsonb
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    assert not rich(order, "offer", ORDER)                      # no linked chat yet
    bind(order)
    assert rich(order, "offer", ORDER)
    assert rich(order, "start", ORDER, sha256(b"other page").digest()) is None   # needs the full page grant
    ticket = code_sent(order)
    assert rich(order, "claim", ticket, sha256(b"999999").hexdigest()) is None   # a check is claimed once
    assert "details" not in call(order, "status", CHAT, ORDER)[0]
    assert rich(order, "verify", ORDER, PAGE, sha256(b"000000").digest(), Jsonb(DETAILS)) == {
        "result": "wrong_code", "attempts_left": 4}
    verified = rich(order, "verify", ORDER, PAGE, sha256(b"123456").digest(), Jsonb(DETAILS))
    assert verified["result"] == "verified" and str(verified["ticket"]) == str(ticket)
    assert call(order, "status", CHAT, ORDER)[0]["details"] == DETAILS
    assert not rich(order, "offer", ORDER)
    summary = rich(order, "claim", ticket, None)                 # the one-time summary for the chat
    assert summary == {"kind": "summary", "destination": CHAT, "order_number": ORDER, "chat_thread_id": CHAT_THREAD, "thread_started": False, "details": DETAILS}
    assert rich(order, "claim", ticket, None) is None
    call(order, "stop", CHAT)
    assert call(order, "status", CHAT, ORDER) == []


def test_rich_wrong_codes_lock_and_limits(order):
    from psycopg.types.json import Jsonb
    bind(order)
    code_sent(order)
    for left in (4, 3, 2, 1, 0):
        assert rich(order, "verify", ORDER, PAGE, sha256(b"000000").digest(), Jsonb(DETAILS))["attempts_left"] == left
    assert rich(order, "verify", ORDER, PAGE, sha256(b"123456").digest(), Jsonb(DETAILS)) == {"result": "locked"}
    for _ in range(4):
        rich(order, "start", ORDER, PAGE)
    assert rich(order, "start", ORDER, PAGE) is None             # 5 checks a day per chat
    assert rich(order, "verify", ORDER, PAGE, sha256(b"1").digest(), Jsonb(["not", "an", "object"])) == {
        "result": "unavailable"}


def test_rich_details_purged_with_the_destination(order):
    from psycopg.types.json import Jsonb
    bind(order)
    code_sent(order)
    rich(order, "verify", ORDER, PAGE, sha256(b"123456").digest(), Jsonb(DETAILS))
    order.execute("UPDATE ordelo_wa_subscription SET stopped_at=now()-interval '31 days'")
    order.execute("UPDATE ordelo_wa_rich_check SET created_at=now()-interval '2 days'")
    assert order.execute("SELECT ordelo_wa_purge()").fetchone()[0]["details_deleted"] == 1
    assert order.execute("SELECT count(*) FROM ordelo_wa_rich_check").fetchone()[0] == 0


# --- private order access: full order-page link and delivery handover code (ADR-0027) ------------------------------

def proved(db, code="123456"):
    from psycopg.types.json import Jsonb
    bind(db)
    ticket = code_sent(db, code)
    assert rich(db, "verify", ORDER, PAGE, sha256(code.encode()).digest(), Jsonb(DETAILS))["result"] == "verified"
    return ticket


def link_claim(db, ticket, token=b"chat-token"):
    return db.execute("SELECT ordelo_wa_private_link_claim(%s, %s)", (ticket, sha256(token).hexdigest())).fetchone()[0]


def handover(db, ticket):
    return db.execute("SELECT ordelo_wa_handover_claim(%s)", (ticket,)).fetchone()[0]


def chat_grant(db, token=b"chat-token"):
    return db.execute("SELECT detail_level, expires_at > now(), source_grant_id IS NOT NULL, subscription_id IS NOT NULL "
                      "FROM order_access_grant WHERE secret_hash = %s", (sha256(token).digest(),)).fetchone()


def test_private_link_is_minted_once_and_dies_with_the_binding(order):
    ticket = proved(order)
    assert not rich(order, "offer", ORDER)                       # proof recorded
    assert link_claim(order, ticket) == {"kind": "link", "destination": CHAT, "order_number": ORDER, "chat_thread_id": CHAT_THREAD, "thread_started": False}
    assert chat_grant(order) == ("full", True, True, True)
    assert order.execute("SELECT g.expires_at <= s.expires_at FROM order_access_grant g JOIN ordelo_wa_subscription s "
                         "ON s.id = g.subscription_id").fetchone()[0]
    assert link_claim(order, ticket, b"again") is None           # once per proof
    chat = sha256(b"chat-token").digest()
    assert rich(order, "start", ORDER, chat) is None             # a chat-issued grant never extends its own proof
    assert not call(order, "full_grant", ORDER, chat)
    call(order, "stop", CHAT)
    assert chat_grant(order)[1] is False                         # STOP expires the chat link
    assert call(order, "full_grant", ORDER, PAGE)                # the checkout grant keeps working


def test_purged_destination_expires_the_chat_link_and_the_proof(order):
    ticket = proved(order)
    link_claim(order, ticket)
    order.execute("UPDATE ordelo_wa_subscription SET stopped_at=now()-interval '31 days'")
    order.execute("SELECT ordelo_wa_purge()")
    assert chat_grant(order)[1] is False
    assert order.execute("SELECT count(*) FROM ordelo_wa_private").fetchone()[0] == 0


def test_verify_matches_only_the_challenge_this_grant_started(order):
    from psycopg.types.json import Jsonb
    other = sha256(b"other full page").digest()
    order.execute("INSERT INTO order_access_grant(order_number,kind,secret_hash,expires_at) "
                  "VALUES (%s,'page_token',%s,now()+interval '1 hour')", (ORDER, other))
    bind(order)
    code_sent(order)                                             # started with PAGE
    assert rich(order, "verify", ORDER, other, sha256(b"123456").digest(), Jsonb(DETAILS)) == {"result": "no_code"}
    assert rich(order, "verify", ORDER, PAGE, sha256(b"123456").digest(), Jsonb(DETAILS))["result"] == "verified"


def test_a_legacy_summary_leaves_the_proof_offer_open(order):
    from psycopg.types.json import Jsonb
    bind(order)
    order.execute("INSERT INTO ordelo_wa_rich(subscription_id, details) SELECT id, %s FROM ordelo_wa_subscription",
                  (Jsonb(DETAILS),))
    assert rich(order, "offer", ORDER)


def test_expired_source_grant_blocks_the_link_and_the_code(order):
    ticket = proved(order)
    order.execute("UPDATE order_access_grant SET expires_at = now() - interval '1 second' WHERE secret_hash = %s",
                  (PAGE,))
    assert link_claim(order, ticket) is None and handover(order, ticket) is None


def assign(db, status="assigned"):
    db.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    db.execute("INSERT INTO delivery_summary(order_number, status) VALUES (%s, 'assigned') "
               "ON CONFLICT (order_number) DO UPDATE SET status = 'assigned'", (ORDER,))
    return db.execute("INSERT INTO delivery_dispatch(order_number, rider_id, status) VALUES (%s, 'R9', %s) "
                      "RETURNING dispatch_id", (ORDER, status)).fetchone()[0]


def test_handover_code_proof_before_assignment_then_once_per_dispatch(order):
    ticket = proved(order)
    assert handover(order, ticket) is None                       # no rider yet: link only
    first = assign(order)
    # offers to other riders are rows of their own, created at the same time and often with a higher id
    order.execute("INSERT INTO delivery_dispatch(order_number, rider_id, status) VALUES (%s, 'R8', 'unassigned')",
                  (ORDER,))
    out = handover(order, ticket)
    assert out == {"kind": "handover", "destination": CHAT, "order_number": ORDER, "chat_thread_id": CHAT_THREAD, "thread_started": False, "code": "57"}
    assert handover(order, ticket) is None                       # verify path and assignment wake converge
    # redispatch: the old dispatch is cancelled before pickup and a new rider is assigned
    order.execute("UPDATE delivery_summary SET status='unassigned' WHERE order_number=%s", (ORDER,))
    order.execute("UPDATE delivery_dispatch SET status='declined' WHERE dispatch_id=%s", (first,))
    assert handover(order, ticket) is None                       # stale assignment
    assign(order)
    assert handover(order, ticket)["code"] == "57"
    order.execute("UPDATE delivery_summary SET status='completed' WHERE order_number=%s", (ORDER,))
    assert handover(order, ticket) is None
    columns = {r[0] for r in order.execute("SELECT column_name FROM information_schema.columns "
                                           "WHERE table_name = 'ordelo_wa_private'")}
    assert columns == {"subscription_id", "ticket", "page_grant_id", "proved_at", "link_sent_at", "code_dispatch_id",
                       "code_sent_at"}                          # the code itself is never stored


def test_handover_code_after_assignment_via_the_progress_ticket(order):
    bind(order)
    dispatch = assign(order, "pickedup")
    delivery = call(order, "stage_order_events", ORDER)
    assert call(order, "order_event_claim", delivery)["result"] == "claimed"
    call(order, "order_event_finish", delivery, True)
    assert handover(order, delivery) is None                     # no proof yet: ordinary progress only
    from psycopg.types.json import Jsonb
    ticket = code_sent(order)
    rich(order, "verify", ORDER, PAGE, sha256(b"123456").digest(), Jsonb(DETAILS))
    assert handover(order, delivery) is None  # legacy on-the-way ticket has no dispatch identity
    assert call(order, 'handover_claim', delivery, str(dispatch))["kind"] == "handover"
    assert handover(order, ticket) is None


def test_entry_handover_permission_expected_dispatch_and_deferral(order):
    bind(order)
    order.execute("UPDATE ordelo_wa_subscription SET source='entry'")
    first = assign(order)
    ticket = call(order, 'stage_order_events', ORDER)
    assert call(order, 'order_event_claim', ticket)['result'] == 'claimed'
    assert call(order, 'handover_claim', ticket, str(first)) is None
    order.execute("UPDATE ordelo_wa_subscription SET share_delivery_code=true")
    assert call(order, 'handover_claim', ticket, str(first + 100)) is None
    assert call(order, 'handover_claim', ticket, str(first))['kind'] == 'handover'
    assert call(order, 'handover_claim', ticket, str(first)) is None
    order.execute("UPDATE delivery_dispatch SET status='declined' WHERE dispatch_id=%s", (first,))
    second = assign(order)
    assert call(order, 'handover_claim', ticket, str(first)) is None
    assert call(order, 'handover_claim', ticket, str(second)) is None
    next_ticket = call(order, 'stage_order_events', ORDER)
    assert call(order, 'order_event_claim', next_ticket)['result'] == 'claimed'
    assert call(order, 'handover_claim', next_ticket, str(second))['kind'] == 'handover'


def test_legacy_event_ticket_cannot_consume_a_later_assignment(order):
    proved(order)
    first = assign(order)
    old = call(order, 'stage_order_events', ORDER)
    assert call(order, 'order_event_claim', old)['result'] == 'claimed'
    call(order, 'order_event_finish', old, True)
    order.execute("UPDATE delivery_dispatch SET status='declined' WHERE dispatch_id=%s", (first,))
    second = assign(order)
    new = call(order, 'stage_order_events', ORDER)
    assert call(order, 'order_event_claim', new)['result'] == 'claimed'
    call(order, 'order_event_finish', new, True)
    assert call(order, 'handover_claim', old) is None
    assert call(order, 'handover_claim', new)['kind'] == 'handover'
    assert order.execute('SELECT code_dispatch_id FROM ordelo_wa_subscription').fetchone()[0] == second


def test_entry_page_proof_does_not_grant_code_permission(order):
    ticket = proved(order)
    order.execute("UPDATE ordelo_wa_subscription SET source='entry', share_delivery_code=false")
    assign(order)
    assert handover(order, ticket) is None
    order.execute("UPDATE ordelo_wa_subscription SET share_delivery_code=true")
    assert handover(order, ticket)['kind'] == 'handover'


def test_late_proof_waits_for_pending_assignment(order):
    ticket = proved(order)
    assign(order)
    event = call(order, 'stage_order_events', ORDER)
    assert handover(order, ticket) == {'result': 'deferred'}
    assert call(order, 'order_event_claim', event)['result'] == 'claimed'
    call(order, 'order_event_finish', event, True)
    assert handover(order, ticket)['kind'] == 'handover'
    assert handover(order, ticket) is None


def test_entry_permission_is_denied_after_withdrawal_and_expiry(order):
    bind(order)
    order.execute("UPDATE ordelo_wa_subscription SET source='entry', share_delivery_code=true")
    dispatch = assign(order)
    event = call(order, 'stage_order_events', ORDER)
    assert call(order, 'order_event_claim', event)['result'] == 'claimed'
    order.execute("UPDATE ordelo_wa_subscription SET expires_at=now()-interval '1 second'")
    assert call(order, 'handover_claim', event, str(dispatch)) is None
    order.execute("UPDATE ordelo_wa_subscription SET expires_at=now()+interval '1 hour'")
    call(order, 'stop_order', ORDER, 'checkout_opt_out')
    assert call(order, 'handover_claim', event, str(dispatch)) is None


def test_no_handover_code_for_collection_or_after_stop(order):
    ticket = proved(order)
    assign(order)
    call(order, "stop", CHAT)
    assert handover(order, ticket) is None
    order.execute("UPDATE ordelo_wa_subscription SET stopped_at = NULL")
    order.execute("UPDATE food_order SET action='takeaway' WHERE order_number=%s", (ORDER,))
    assert handover(order, ticket) is None


@pytest.mark.parametrize("role,allowed", [("anon", False), ("authenticated", False), ("service_role", True)])
def test_private_claims_are_service_role_only(order, role, allowed):
    import psycopg
    order.execute(f"SET ROLE {role}")
    try:
        for sql in ("SELECT ordelo_wa_handover_claim(gen_random_uuid())",
                    "SELECT ordelo_wa_private_link_claim(gen_random_uuid(), repeat('a', 64))"):
            if allowed:
                assert order.execute(sql).fetchone()[0] is None
            else:
                with pytest.raises(psycopg.errors.InsufficientPrivilege), order.transaction():
                    order.execute(sql)
    finally:
        order.execute("RESET ROLE")


def test_a_summary_only_check_from_an_older_page_grants_no_new_privilege(order):
    from psycopg.types.json import Jsonb
    bind(order)
    ticket = rich(order, "start", ORDER, PAGE)                   # the older backend's two-argument call
    rich(order, "claim", ticket, sha256(b"123456").hexdigest())
    assert rich(order, "verify", ORDER, PAGE, sha256(b"123456").digest(), Jsonb(DETAILS))["result"] == "verified"
    assert rich(order, "claim", ticket, None)["kind"] == "summary"
    assert link_claim(order, ticket) is None and handover(order, ticket) is None
    assert rich(order, "offer", ORDER)                           # the expanded check stays available


def test_reapplying_leaves_one_rich_start_signature(order):
    sql = (Path(__file__).resolve().parents[2] / "ordelo_datamodels/notifications/ordelo_wa_progress.sql").read_text()
    order.execute("CREATE OR REPLACE FUNCTION public.ordelo_wa_rich_start(text, bytea) RETURNS uuid "
                  "LANGUAGE sql AS 'SELECT NULL::uuid'")             # the shape before the private flag
    order.execute(sql)
    order.execute(sql)
    assert [r[0] for r in order.execute("SELECT oid::regprocedure::text FROM pg_proc "
                                         "WHERE proname = 'ordelo_wa_rich_start'")] == [
        "ordelo_wa_rich_start(text,bytea,boolean)"]
    assert order.execute("SELECT ordelo_wa_rich_start('STRK-NONE-0', '\\x00'::bytea)").fetchone()[0] is None
