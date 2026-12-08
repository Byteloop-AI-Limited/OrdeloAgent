"""Checkpoint retention and the ORDELO_WA idle cap in the shared stale-thread job."""

import pytest
from psycopg.types.json import Jsonb

from tests.sql.test_ordelo_wa_sql import CHAT_THREAD, bind, chat_thread, order  # noqa: F401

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
def test_entry_link_does_not_retain_an_idle_chat(peer, claimed):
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
    assert posted == [CHAT_THREAD] and report["retained_count"] == 0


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
