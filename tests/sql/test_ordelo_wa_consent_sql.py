"""Isolated-database tests for notifications/ordelo_wa_consent.sql (Ordelo marketing consent and dual STOP).

Key Functions:
  - test_dual_stop_suppresses_marketing_and_stops_progress_atomically
  - test_dual_stop_without_a_row_and_repeated_is_idempotent
  - test_aliases_stay_order_only
  - test_marketing_withdraw_keeps_order_updates
  - test_marketing_withdraw_beats_an_old_yes_and_is_idempotent
  - test_issue_needs_the_exact_active_thread_and_a_due_prompt
  - test_choose_yes_and_no_close_exactly_the_original_thread
  - test_stale_taps_write_nothing
  - test_new_activity_supersedes_the_prompt
  - test_stop_beats_an_old_yes_in_both_orders
  - test_due_rules_and_cooldowns
  - test_lengths_and_no_restaurant_writes
  - test_grants
"""

from __future__ import annotations

import threading
from hashlib import sha256

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one
from tests.sql.test_ordelo_wa_sql import CHAT, ORDER, bind, order  # noqa: F401  (fixture)

YES, NO = sha256(b"yes").digest(), sha256(b"no").digest()


def fn(db, name, *args):
    placeholders = ", ".join(["%s"] * len(args))
    return db.execute(f"SELECT public.{name}({placeholders})", args).fetchone()[0]


def thread(db, sender=CHAT):
    return fn(db, "ordelo_wa_thread_for_turn", sender, True)["thread_id"]


def row(db, sender=CHAT):
    return db.execute("SELECT choice, decided_at IS NOT NULL, suppressed_at IS NOT NULL, prompt_yes_hash IS NOT NULL "
                      "FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,)).fetchone()


def active(db, tid):
    return fetch_one(db, "SELECT is_active FROM public.thread WHERE thread_id = %s", (tid,))


def issue(db, tid, sender=CHAT, yes=YES, no=NO, ttl=60):
    return fn(db, "ordelo_wa_consent_issue", sender, tid, yes, no, ttl)


# --- dual STOP ----------------------------------------------------------------------------------------------------

def test_dual_stop_suppresses_marketing_and_stops_progress_atomically(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    ticket = fn(order, "ordelo_wa_stage_order_events", ORDER)
    tid = thread(order)
    assert issue(order, tid)["result"] == "issued"
    assert fn(order, "ordelo_wa_dual_stop", CHAT) == {"result": "stopped", "subscriptions": 1}
    assert fn(order, "ordelo_wa_order_event_claim", ticket) == {"result": "dropped"}
    assert row(order) == (None, False, True, False)
    assert fn(order, "ordelo_wa_consent_due", CHAT) == {"result": "suppressed"}
    assert active(order, tid) is True  # STOP never closes or creates a conversation


def test_dual_stop_rolls_back_as_one_unit(order):  # noqa: F811
    bind(order)
    order.execute("""CREATE FUNCTION pg_temp.boom() RETURNS trigger LANGUAGE plpgsql AS $$
                     BEGIN RAISE EXCEPTION 'subscription write failed'; END $$""")
    order.execute("CREATE TRIGGER boom BEFORE UPDATE ON ordelo_wa_subscription FOR EACH ROW EXECUTE FUNCTION pg_temp.boom()")
    with pytest.raises(psycopg.errors.RaiseException):
        with order.transaction():
            fn(order, "ordelo_wa_dual_stop", CHAT)
    order.execute("DROP TRIGGER boom ON ordelo_wa_subscription")
    assert row(order) is None
    assert fetch_one(order, "SELECT count(*) FROM ordelo_wa_subscription WHERE stopped_at IS NULL") == 1


def test_dual_stop_without_a_row_and_repeated_is_idempotent(db):
    sender = "447700900201"
    assert fn(db, "ordelo_wa_dual_stop", sender) == {"result": "stopped", "subscriptions": 0}
    first = fetch_one(db, "SELECT suppressed_at FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,))
    assert fn(db, "ordelo_wa_dual_stop", sender)["result"] == "stopped"
    assert fetch_one(db, "SELECT suppressed_at FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,)) == first
    assert fn(db, "ordelo_wa_dual_stop", "+44770") == {"result": "invalid"}


def test_aliases_stay_order_only(order):  # noqa: F811
    bind(order)
    fn(order, "ordelo_wa_stop", CHAT)  # 'unsubscribe' / 'stop updates' / 'cancel updates'
    assert row(order) is None


def test_marketing_withdraw_keeps_order_updates(order):  # noqa: F811
    bind(order)
    order.execute("UPDATE food_order SET payment_status='paid' WHERE order_number=%s", (ORDER,))
    tid = thread(order)
    assert issue(order, tid)["result"] == "issued"
    assert fn(order, "ordelo_wa_marketing_withdraw", CHAT) == {"result": "withdrawn", "already": False}
    assert row(order) == (None, False, True, False)  # prompt invalidated, suppressed, no choice written
    assert fn(order, "ordelo_wa_consent_due", CHAT) == {"result": "suppressed"}
    assert fn(order, "ordelo_wa_consent_choose", CHAT, YES, None) == {"result": "stale"}
    assert fetch_one(order, "SELECT count(*) FROM ordelo_wa_subscription WHERE stopped_at IS NULL") == 1
    assert fn(order, "ordelo_wa_stage_order_events", ORDER) is not None
    assert active(order, tid) is True


def test_marketing_withdraw_beats_an_old_yes_and_is_idempotent(db):
    sender = "447700900216"
    issue(db, thread(db, sender), sender)
    assert fn(db, "ordelo_wa_consent_choose", sender, YES, None)["result"] == "yes"
    assert fn(db, "ordelo_wa_marketing_withdraw", sender) == {"result": "withdrawn", "already": False}
    first = fetch_one(db, "SELECT suppressed_at FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,))
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "suppressed"}
    assert fn(db, "ordelo_wa_marketing_withdraw", sender) == {"result": "withdrawn", "already": True}
    assert fetch_one(db, "SELECT suppressed_at FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,)) == first
    assert fn(db, "ordelo_wa_marketing_withdraw", "+44770") == {"result": "invalid"}


# --- prompt and choice --------------------------------------------------------------------------------------------

def test_issue_needs_the_exact_active_thread_and_a_due_prompt(db):
    sender = "447700900202"
    tid = thread(db, sender)
    other = thread(db, "447700900203")
    assert issue(db, other, sender)["result"] == "no_thread"
    assert issue(db, "SFCS-x", sender)["result"] == "no_thread"
    assert issue(db, tid, sender, yes=YES, no=YES)["result"] == "invalid"
    assert issue(db, tid, sender, ttl=0)["result"] == "invalid"
    first = issue(db, tid, sender)
    second = issue(db, tid, sender)  # a fresh card supersedes the earlier one... but only while due
    assert first["result"] == "issued" and second == {"result": "cooldown_attempt"}


@pytest.mark.parametrize("token,choice", [(YES, True), (NO, False)])
def test_choose_yes_and_no_close_exactly_the_original_thread(db, token, choice):
    sender = "447700900204" if choice else "447700900205"
    tid = thread(db, sender)
    gen = issue(db, tid, sender)["generation"]
    assert fn(db, "ordelo_wa_consent_sent", sender, gen, "wamid.card")
    out = fn(db, "ordelo_wa_consent_choose", sender, token, "wamid.card")
    assert out == {"result": "yes" if choice else "no", "thread_id": tid}
    assert active(db, tid) is False and row(db, sender) == (choice, True, False, False)
    # the same tap again (provider redelivery) changes nothing
    stamp = fetch_one(db, "SELECT decided_at FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,))
    assert fn(db, "ordelo_wa_consent_choose", sender, token, "wamid.card") == {"result": "stale"}
    assert fetch_one(db, "SELECT decided_at FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,)) == stamp
    # the next hi opens a fresh thread
    assert fn(db, "ordelo_wa_thread_for_turn", sender, True)["result"] == "created"


def test_stale_taps_write_nothing(db):
    sender = "447700900206"
    tid = thread(db, sender)
    gen = issue(db, tid, sender)["generation"]
    fn(db, "ordelo_wa_consent_sent", sender, gen, "wamid.card")
    stale = {"result": "stale"}
    assert fn(db, "ordelo_wa_consent_choose", sender, sha256(b"forged").digest(), "wamid.card") == stale
    assert fn(db, "ordelo_wa_consent_choose", sender, YES, "wamid.other") == stale       # wrong context
    assert fn(db, "ordelo_wa_consent_choose", "447700900207", YES, "wamid.card") == stale  # another chat
    assert fn(db, "ordelo_wa_consent_sent", sender, gen - 1, "wamid.x") is False        # old generation
    db.execute("UPDATE ordelo_wa_marketing_consent SET prompt_expires_at = now() - interval '1 second' WHERE sender = %s",
               (sender,))
    assert fn(db, "ordelo_wa_consent_choose", sender, YES, "wamid.card") == stale        # expired
    assert row(db, sender)[0] is None and active(db, tid) is True


def test_tap_after_the_thread_closed_or_rotated_is_stale(db):
    sender = "447700900208"
    tid = thread(db, sender)
    issue(db, tid, sender)
    fn(db, "ordelo_wa_thread_close", tid)
    assert fn(db, "ordelo_wa_consent_choose", sender, NO, None) == {"result": "stale"}
    successor = fn(db, "ordelo_wa_thread_for_turn", sender, False)["thread_id"]
    assert successor != tid and active(db, successor) is True and row(db, sender)[0] is None


def test_new_activity_supersedes_the_prompt(db):
    sender = "447700900209"
    tid = thread(db, sender)
    issue(db, tid, sender)
    assert fn(db, "ordelo_wa_thread_for_turn", sender, True)["result"] == "resumed"
    assert fn(db, "ordelo_wa_consent_choose", sender, YES, None) == {"result": "stale"}
    assert active(db, tid) is True and row(db, sender)[0] is None


def test_stop_beats_an_old_yes_in_both_orders(db):
    a, b = "447700900210", "447700900211"
    # Yes first, then STOP: suppression overrides the Yes.
    issue(db, thread(db, a), a)
    assert fn(db, "ordelo_wa_consent_choose", a, YES, None)["result"] == "yes"
    fn(db, "ordelo_wa_dual_stop", a)
    assert fn(db, "ordelo_wa_consent_due", a) == {"result": "suppressed"}
    # STOP first, then the old Yes: stale, nothing written.
    issue(db, thread(db, b), b)
    fn(db, "ordelo_wa_dual_stop", b)
    assert fn(db, "ordelo_wa_consent_choose", b, YES, None) == {"result": "stale"}
    assert row(db, b) == (None, False, True, False)


def test_concurrent_yes_and_stop_serialise(db):
    sender = "447700900212"
    issue(db, thread(db, sender), sender)
    results, barrier = {}, threading.Barrier(2)

    def run(name, sql):
        with psycopg.connect(URI) as conn:
            with conn.transaction():
                barrier.wait()
                results[name] = conn.execute(sql, (sender,)).fetchone()[0]

    workers = [threading.Thread(target=run, args=("yes", "SELECT public.ordelo_wa_consent_choose(%s, '\\x"
                                                    + YES.hex() + "'::bytea, NULL)")),
               threading.Thread(target=run, args=("stop", "SELECT public.ordelo_wa_dual_stop(%s)"))]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "suppressed"}
    assert results["yes"]["result"] in ("yes", "stale")


def test_due_rules_and_cooldowns(db):
    sender = "447700900213"
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "due"}
    issue(db, thread(db, sender), sender)
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "cooldown_attempt"}
    fn(db, "ordelo_wa_consent_choose", sender, NO, None)
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "cooldown_no"}
    db.execute("UPDATE ordelo_wa_marketing_consent SET decided_at = now() - interval '30 days' + interval '1 minute', "
               "prompt_attempted_at = now() - interval '31 days' WHERE sender = %s", (sender,))
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "cooldown_no"}
    db.execute("UPDATE ordelo_wa_marketing_consent SET decided_at = now() - interval '30 days' WHERE sender = %s", (sender,))
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "due"}
    db.execute("UPDATE ordelo_wa_marketing_consent SET choice = true WHERE sender = %s", (sender,))
    assert fn(db, "ordelo_wa_consent_due", sender) == {"result": "settled"}


@pytest.mark.parametrize("sender", ["1234567", "447700900214", "4477009002141", "447700900214567"])
def test_lengths_and_no_restaurant_writes(db, sender):
    before = fetch_one(db, "SELECT count(*) FROM cust_rest_map") if fetch_one(
        db, "SELECT to_regclass('public.cust_rest_map') IS NOT NULL") else None
    tid = thread(db, sender)
    issue(db, tid, sender)
    assert fn(db, "ordelo_wa_consent_choose", sender, YES, None)["result"] == "yes"
    assert fetch_one(db, "SELECT sender FROM ordelo_wa_marketing_consent WHERE sender = %s", (sender,)) == sender
    if before is not None:
        assert fetch_one(db, "SELECT count(*) FROM cust_rest_map") == before


@pytest.mark.parametrize("role", ["anon", "authenticated", "service_role"])
def test_grants(db, role):
    db.execute(f"SET ROLE {role}")
    try:
        # Table access: the scratch fixture grants every table to service_role afterwards, so the table revoke is
        # checked on live instead (docs/releases evidence); here anon/authenticated must still be refused.
        table = () if role == "service_role" else ("SELECT * FROM public.ordelo_wa_marketing_consent",)
        for sql in ("SELECT public.ordelo_wa_consent_due('447700900215')",
                    "SELECT public.ordelo_wa_consent_choose('447700900215', '\\x00'::bytea, NULL)", *table):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(sql)
        if role == "service_role":
            assert db.execute("SELECT public.ordelo_wa_dual_stop('447700900215')").fetchone()[0]["result"] == "stopped"
            assert db.execute("SELECT public.ordelo_wa_marketing_withdraw('447700900215')").fetchone()[0]["result"] == "withdrawn"
        else:
            for name in ("ordelo_wa_dual_stop", "ordelo_wa_marketing_withdraw"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    db.execute(f"SELECT public.{name}('447700900215')")
    finally:
        db.execute("RESET ROLE")
