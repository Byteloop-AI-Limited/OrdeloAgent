"""Isolated-database tests for agent_threads/ordelo_wa_idle.sql (peer idle close).

Key Functions:
  - test_idle_threshold_and_checkpoint
  - test_claim_asks_when_due_and_closes_otherwise
  - test_delivery_hold_until_finished
  - test_takeaway_hold_until_pickup_time_confirmed
  - test_live_prompt_is_pending_and_expired_prompt_closes
  - test_retained_and_foreign_threads_are_never_touched
  - test_grants
"""

from __future__ import annotations

from hashlib import sha256

import psycopg
import pytest

from tests.sql.conftest import fetch_one
from tests.sql.test_ordelo_wa_sql import CHAT, ORDER, bind, order  # noqa: F401  (fixture)

YES, NO = sha256(b"yes").digest(), sha256(b"no").digest()


def fn(db, name, *args):
    placeholders = ", ".join(["%s"] * len(args))
    return db.execute(f"SELECT public.{name}({placeholders})", args).fetchone()[0]


def idle_thread(db, sender=CHAT, minutes=11, checkpoint=True):
    tid = fn(db, "ordelo_wa_thread_for_turn", sender, True)["thread_id"]
    db.execute("UPDATE public.thread SET last_access_dtts = CURRENT_TIMESTAMP - make_interval(mins => %s) "
               "WHERE thread_id = %s", (minutes, tid))
    if checkpoint:
        db.execute("INSERT INTO public.checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint) "
                   "VALUES (%s, '', '1', '{}')", (tid,))
    return tid


def candidates(db):
    return fn(db, "ordelo_wa_idle_threads", 50)


def active(db, tid):
    return fetch_one(db, "SELECT is_active FROM public.thread WHERE thread_id = %s", (tid,))


def test_idle_threshold_and_checkpoint(db):
    recent = idle_thread(db, "447700900301", minutes=9)
    idle = idle_thread(db, "447700900302", minutes=10)
    bare = idle_thread(db, "447700900303", checkpoint=False)
    got = candidates(db)
    assert idle in got and recent not in got and bare not in got
    assert fn(db, "ordelo_wa_idle_claim", recent) == {"result": "not_idle"}
    assert active(db, recent) is True


def test_claim_asks_when_due_and_closes_otherwise(db):
    due = idle_thread(db, "447700900304")
    assert fn(db, "ordelo_wa_idle_claim", due) == {"result": "ask", "recipient": "447700900304", "thread_id": due}
    assert active(db, due) is True  # asking never closes; the tap or the expiry does
    stopped = idle_thread(db, "447700900305")
    fn(db, "ordelo_wa_dual_stop", "447700900305")
    assert fn(db, "ordelo_wa_idle_claim", stopped) == {"result": "closed", "thread_id": stopped}
    assert active(db, stopped) is False
    assert fn(db, "ordelo_wa_idle_claim", stopped) == {"result": "not_idle"}  # replayed wake


def test_delivery_hold_until_finished(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    order.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    tid = idle_thread(order)
    assert fn(order, "ordelo_wa_thread_held", CHAT) is True
    assert tid not in candidates(order) and fn(order, "ordelo_wa_idle_claim", tid) == {"result": "not_idle"}
    order.execute("UPDATE delivery_summary SET status='completed' WHERE order_number=%s", (ORDER,))
    assert fn(order, "ordelo_wa_thread_held", CHAT) is False and tid in candidates(order)


def test_unpaid_or_stopped_orders_do_not_hold(order):  # noqa: F811
    bind(order)
    assert fn(order, "ordelo_wa_thread_held", CHAT) is False  # awaiting payment
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    order.execute("INSERT INTO delivery_summary(order_number) VALUES (%s)", (ORDER,))
    assert fn(order, "ordelo_wa_thread_held", CHAT) is True
    fn(order, "ordelo_wa_stop", CHAT)
    assert fn(order, "ordelo_wa_thread_held", CHAT) is False


def test_takeaway_hold_until_pickup_time_confirmed(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid', action='takeaway' WHERE order_number=%s", (ORDER,))
    order.execute("INSERT INTO takeaway_summary(order_number) VALUES (%s)", (ORDER,))
    assert fn(order, "ordelo_wa_thread_held", CHAT) is True
    order.execute("UPDATE takeaway_summary SET pickup_time = now() + interval '20 minutes' WHERE order_number=%s", (ORDER,))
    assert fn(order, "ordelo_wa_thread_held", CHAT) is False


def test_live_prompt_is_pending_and_expired_prompt_closes(db):
    sender = "447700900306"
    tid = idle_thread(db, sender)
    assert fn(db, "ordelo_wa_consent_issue", sender, tid, YES, NO, 60)["result"] == "issued"
    assert tid not in candidates(db)
    assert fn(db, "ordelo_wa_idle_claim", tid) == {"result": "pending"}
    db.execute("UPDATE ordelo_wa_marketing_consent SET prompt_expires_at = now() - interval '1 second' WHERE sender = %s",
               (sender,))
    assert tid in candidates(db)
    assert fn(db, "ordelo_wa_idle_claim", tid) == {"result": "closed", "thread_id": tid}  # unanswered: no decision
    assert fetch_one(db, "SELECT choice FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,)) is None


def test_settled_and_cooldown_close_without_a_card(db):
    yes, no = "447700900307", "447700900308"
    for sender, token in ((yes, YES), (no, NO)):
        tid = idle_thread(db, sender)
        fn(db, "ordelo_wa_consent_issue", sender, tid, YES, NO, 60)
        assert fn(db, "ordelo_wa_consent_choose", sender, token, None)["result"] in ("yes", "no")
        nxt = idle_thread(db, sender)
        assert fn(db, "ordelo_wa_idle_claim", nxt)["result"] == "closed"


def test_retained_and_foreign_threads_are_never_touched(db):
    kept = idle_thread(db, "447700900309")
    db.execute("UPDATE public.thread SET retain_thread = TRUE WHERE thread_id = %s", (kept,))
    db.execute("INSERT INTO public.thread (thread_id, agent, recipient, is_active, last_access_dtts) VALUES "
               "('SFCS-idle', 'SFCS', '447700900310', TRUE, CURRENT_TIMESTAMP - interval '1 hour')")
    got = candidates(db)
    assert kept not in got and "SFCS-idle" not in got
    assert fn(db, "ordelo_wa_idle_claim", kept) == {"result": "not_idle"}
    assert fn(db, "ordelo_wa_idle_claim", "SFCS-idle") == {"result": "not_idle"}
    assert active(db, kept) is True and active(db, "SFCS-idle") is True


@pytest.mark.parametrize("role", ["anon", "authenticated", "service_role"])
def test_grants(db, role):
    db.execute(f"SET ROLE {role}")
    try:
        for sql in ("SELECT public.ordelo_wa_idle_threads(5)", "SELECT public.ordelo_wa_thread_held('447700900311')"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(sql)
        claim = "SELECT public.ordelo_wa_idle_claim('ORDELO_WA-x')"
        if role == "service_role":
            assert db.execute(claim).fetchone()[0] == {"result": "not_idle"}
        else:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(claim)
    finally:
        db.execute("RESET ROLE")
