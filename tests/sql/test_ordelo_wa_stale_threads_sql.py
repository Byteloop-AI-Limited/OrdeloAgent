"""Checkpoint retention and the ORDELO_WA idle cap in the shared stale-thread job."""

import pytest
from psycopg.types.json import Jsonb

from tests.sql.test_ordelo_wa_sql import CHAT, CHAT_THREAD, ORDER, bind, chat_thread, order  # noqa: F401

PEER = "https://peer.example/thread-hooks/ORDELO_WA/terminate-stale-active-threads"


def run_job(db):
    """Run the job once; the ORDELO_WA thread ids it posted, and the report."""
    db.execute("UPDATE http_stub_status SET status=202")
    start = db.execute("SELECT coalesce(max(id), 0) FROM http_calls").fetchone()[0]
    report = db.execute("SELECT job_terminate_stale_active_threads_new()").fetchone()[0]
    posted = [body["threads"] for url, body in db.execute(
        "SELECT url, body::jsonb FROM http_calls WHERE id>%s ORDER BY id", (start,)).fetchall() if url == PEER]
    return [t["thread_id"] for batch in posted for t in batch], report


def idle(db, thread_id=CHAT_THREAD, minutes=30):
    db.execute("UPDATE thread SET last_access_dtts = now() - make_interval(mins => %s) WHERE thread_id=%s",
               (minutes, thread_id))


@pytest.fixture
def peer(order):  # noqa: F811
    order.execute("INSERT INTO ordelo_config(config_key, config_value) VALUES ('ORDELO_WA_APP_URL', ' https://peer.example/')")
    chat_thread(order)
    idle(order)
    return order


def checkpoint(db, retained):
    db.execute("INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, checkpoint) VALUES (%s, '', '001', %s)",
               (CHAT_THREAD, Jsonb({"channel_values": {"retain_thread": retained}})))


def test_idle_peer_without_a_checkpoint_is_skipped_until_the_cap(peer):
    posted, report = run_job(peer)
    assert posted == [] and report["missing_checkpoint_count"] == 1
    idle(peer, minutes=1440)
    assert run_job(peer)[0] == [CHAT_THREAD]


@pytest.mark.parametrize("value, minutes", [("25", 25), (" 3 ", 3), ("0", 10), ("abc", 10), (None, 10)])
def test_idle_minutes_come_from_ordelo_config(peer, value, minutes):
    if value is not None:
        peer.execute("INSERT INTO ordelo_config(config_key, config_value) VALUES ('ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES', %s)",
                     (value,))
    assert peer.execute("SELECT ordelo_wa_stale_minutes()").fetchone()[0] == minutes
    checkpoint(peer, False)
    idle(peer, minutes=minutes - 1)
    assert run_job(peer)[0] == []
    idle(peer, minutes=minutes + 1)
    assert run_job(peer)[0] == [CHAT_THREAD]


def test_checkpoint_retains_the_peer_until_the_24_hour_cap(peer):
    checkpoint(peer, True)
    idle(peer, minutes=1439)
    posted, report = run_job(peer)
    assert posted == [] and report["retained_count"] == 1
    idle(peer, minutes=1440)
    posted, report = run_job(peer)
    assert posted == [CHAT_THREAD] and report["retained_count"] == 0


def test_latest_root_checkpoint_overrides_legacy_thread_and_subscription_retention(peer):
    peer.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    bind(peer)
    peer.execute("UPDATE ordelo_wa_subscription SET chat_thread_id=%s", (CHAT_THREAD,))
    peer.execute("UPDATE thread SET retain_thread=true WHERE thread_id=%s", (CHAT_THREAD,))
    checkpoint(peer, True)
    assert run_job(peer)[0] == []
    for namespace, checkpoint_id, retained in [("", "002", False), ("child", "003", True)]:
        peer.execute(
            "INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, checkpoint) VALUES (%s, %s, %s, %s)",
            (CHAT_THREAD, namespace, checkpoint_id, Jsonb({"channel_values": {"retain_thread": retained}})),
        )
    posted, report = run_job(peer)
    assert posted == [CHAT_THREAD] and report["retained_count"] == 0


@pytest.mark.parametrize("claimed", [False, True], ids=["unused-link", "claimed-checkout"])
def test_entry_claim_delays_but_does_not_retain_an_idle_chat(peer, claimed):
    checkpoint(peer, False)
    token_hash = "ab" * 32
    assert peer.execute(
        "SELECT ordelo_wa_entry_create(%s, recipient) FROM thread WHERE thread_id=%s",
        (token_hash, CHAT_THREAD),
    ).fetchone() == (True,)
    peer.execute("UPDATE ordelo_wa_entry SET chat_thread_id=%s WHERE token_hash=decode(%s,'hex')",
                 (CHAT_THREAD, token_hash))
    if claimed:
        peer.execute("INSERT INTO thread(thread_id, agent) VALUES ('WEB-RETENTION', 'WEB')")
        peer.execute("""
            INSERT INTO web_session_meta(thread_id,visitor_id,cust_id,rest_ref,mode,town_slug,utm,expires_at)
            VALUES ('WEB-RETENTION','visitor','customer','STRK','collection','orpington',%s,now()+interval '30 min')
        """, (Jsonb({"ordelo_wa_basket": "a" * 32}),))
        assert peer.execute(
            "SELECT ordelo_wa_entry_claim(decode(%s, 'hex'), 'WEB-RETENTION')", (token_hash,),
        ).fetchone() == (True,)
    posted, report = run_job(peer)
    assert posted == ([] if claimed else [CHAT_THREAD]) and report["retained_count"] == 0
    if claimed:
        peer.execute("UPDATE ordelo_wa_entry_checkout SET claimed_at=now()-interval '16 minutes'")
        assert run_job(peer)[0] == [CHAT_THREAD]


def close_due(db):
    return db.execute("SELECT ordelo_wa_thread_close_due(%s, %s)", (CHAT_THREAD, CHAT)).fetchone()[0]


def subscription(db):
    db.execute("INSERT INTO ordelo_wa_subscription(order_number,destination,expires_at) "
               "VALUES (%s,%s,now()+interval '1 hour')", (ORDER, CHAT))


@pytest.mark.parametrize("value,expected", [(None, 15), ('0', 0), ('000', 0), ('30', 30), ('31', 15), ('-1', 15), ('abc', 15)])
def test_grace_config(peer, value, expected):
    if value is not None:
        peer.execute("INSERT INTO ordelo_config(config_key,config_value) VALUES ('ORDELO_WA_CHECKOUT_GRACE_MINUTES',%s)", (value,))
    assert peer.execute("SELECT ordelo_wa_checkout_grace_minutes()").fetchone()[0] == expected


def test_checkout_deadline_and_job_recheck(peer):
    idle(peer, minutes=12)
    checkpoint(peer, False)
    assert close_due(peer)
    assert not peer.execute("SELECT ordelo_wa_thread_close_due(%s,%s)", (CHAT_THREAD, '447700900002')).fetchone()[0]
    peer.execute("INSERT INTO ordelo_wa_entry(token_hash,destination,expires_at) VALUES (decode(%s,'hex'),%s,now()+interval '1 hour')", ('ab' * 32, CHAT))
    peer.execute("INSERT INTO ordelo_wa_entry_checkout(thread_id,token_hash,claimed_at) VALUES ('WEB-1',decode(%s,'hex'),now()-interval '5 minutes')", ('ab' * 32,))
    assert not close_due(peer)
    assert run_job(peer)[0] == []
    peer.execute("INSERT INTO ordelo_config(config_key,config_value) VALUES ('ORDELO_WA_CHECKOUT_GRACE_MINUTES','0')")
    assert close_due(peer) and run_job(peer)[0] == [CHAT_THREAD]
    peer.execute("UPDATE ordelo_config SET config_value='15' WHERE config_key='ORDELO_WA_CHECKOUT_GRACE_MINUTES'")
    idle(peer, minutes=1441)
    assert run_job(peer)[0] == [CHAT_THREAD]


@pytest.mark.parametrize('minutes,payment,expected', [(14, 'requires_payment', False), (16, 'requires_payment', True), (5, 'paid', True), (36, 'requires_payment', True)])
def test_unpaid_order_grace(peer, minutes, payment, expected):
    idle(peer, minutes=20)
    subscription(peer)
    peer.execute("UPDATE food_order SET order_dtts=now()-make_interval(mins => %s),payment_status=%s WHERE order_number=%s", (minutes, payment, ORDER))
    assert close_due(peer) is expected
    peer.execute("SET LOCAL TIME ZONE 'America/New_York'")
    assert close_due(peer) is expected


def test_unpaid_event_extends_grace_only_inside_accept_window(peer):
    idle(peer, minutes=20)
    subscription(peer)
    peer.execute("UPDATE food_order SET order_dtts=now()-interval '30 minutes' WHERE order_number=%s", (ORDER,))
    peer.execute("INSERT INTO ordelo_wa_order_event(subscription_id,order_number,version,milestone,events,created_at) SELECT id,order_number,1,'{}'::jsonb,'[]'::jsonb,now()-interval '2 minutes' FROM ordelo_wa_subscription WHERE order_number=%s", (ORDER,))
    assert not close_due(peer)
    peer.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    assert close_due(peer)
    peer.execute("UPDATE food_order SET payment_status='requires_payment',order_dtts=now()-interval '36 minutes' WHERE order_number=%s", (ORDER,))
    assert close_due(peer)


def test_restaurant_threads_keep_the_checkpoint_rule(db):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO ordelo_config(config_key, config_value) VALUES ('SFCS_APP_URL', 'https://sfcs.example')")
        db.execute("INSERT INTO restaurant_master(rest_ref, rest_name, rest_stale_active_threads_minutes) VALUES ('SFCS', 'SFCS', 5)")
        for suffix, retained in [("kept", True), ("idle", False), ("nocp", None)]:
            thread_id = f"SFCS-{suffix}"
            db.execute("INSERT INTO thread(thread_id, agent, recipient, is_active, last_access_dtts) "
                       "VALUES (%s, 'SFCS', '447700900301', true, now() - interval '6 minutes')", (thread_id,))
            if retained is not None:
                db.execute("INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, checkpoint) VALUES (%s,'','001',%s)",
                           (thread_id, Jsonb({"channel_values": {"retain_thread": retained}})))
        db.execute("UPDATE http_stub_status SET status=202")
        report = db.execute("SELECT job_terminate_stale_active_threads_new()").fetchone()[0]
        assert report["retained_count"] == 1 and report["missing_checkpoint_count"] == 1
        threads = db.execute("SELECT body::jsonb->'threads' FROM http_calls ORDER BY id DESC LIMIT 1").fetchone()[0]
        assert [t["thread_id"] for t in threads] == ["SFCS-idle"]


def test_legacy_objects_are_absent(db):
    for name in ["ordelo_wa_idle_threads(integer)", "ordelo_wa_thread_held(text)", "ordelo_wa_idle_claim(text)",
                 "ordelo_wa_stage_progress(text)", "ordelo_wa_claim(uuid)", "ordelo_wa_finish(uuid,boolean)"]:
        assert db.execute("SELECT to_regprocedure(%s)", (name,)).fetchone() == (None,)
    assert db.execute("SELECT to_regclass('public.ordelo_wa_delivery')").fetchone() == (None,)
