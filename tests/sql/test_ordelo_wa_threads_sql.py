"""Isolated-database tests for agent_threads/ordelo_wa_threads.sql (peer conversation threads).

Key Functions:
  - test_first_turn_creates_and_next_turn_resumes
  - test_every_valid_length_gets_its_own_thread
  - test_invalid_recipients_are_refused_without_a_write
  - test_never_adopts_another_agents_row
  - test_malformed_active_peer_row_fails_closed
  - test_touch_false_leaves_activity_alone
  - test_close_is_exact_and_next_turn_creates_a_new_thread
  - test_concurrent_first_turns_leave_one_thread
  - test_public_roles_cannot_call
"""

from __future__ import annotations

import re
import threading

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one

CANON = re.compile(r"^ORDELO_WA-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def call(db, fn, *args):
    placeholders = ", ".join(["%s"] * len(args))
    return fetch_one(db, f"SELECT public.{fn}({placeholders})", args)


def active_rows(db, recipient):
    return db.execute("SELECT thread_id FROM public.thread WHERE agent = 'ORDELO_WA' AND recipient = %s AND is_active",
                      (recipient,)).fetchall()


def test_first_turn_creates_and_next_turn_resumes(db):
    first = call(db, "ordelo_wa_thread_for_turn", "447700900123", True)
    assert first["result"] == "created" and CANON.match(first["thread_id"])
    db.execute("UPDATE public.thread SET last_access_dtts = now() - interval '2 hours' WHERE thread_id = %s",
               (first["thread_id"],))
    again = call(db, "ordelo_wa_thread_for_turn", "447700900123", True)
    assert again == {"result": "resumed", "thread_id": first["thread_id"]}
    assert fetch_one(db, "SELECT last_access_dtts > now() - interval '1 minute' FROM public.thread WHERE thread_id = %s",
                     (first["thread_id"],))
    row = db.execute("SELECT agent, recipient, is_active, retain_thread FROM public.thread WHERE thread_id = %s",
                     (first["thread_id"],)).fetchone()
    assert row == ("ORDELO_WA", "447700900123", True, False)


def test_every_valid_length_gets_its_own_thread(db):
    senders = ["1" + "2" * n for n in range(6, 15)]  # 7..15 digits
    senders += ["447700900123456", "447700900123999"]  # two 15-digit senders sharing their first 12 digits
    ids = {s: call(db, "ordelo_wa_thread_for_turn", s, True)["thread_id"] for s in senders}
    assert len(set(ids.values())) == len(senders)
    for s in senders:
        assert active_rows(db, s) == [(ids[s],)]


@pytest.mark.parametrize("bad", ["123456", "1234567890123456", "0447700900123", "+447700900123", "4477009x0123", "", None])
def test_invalid_recipients_are_refused_without_a_write(db, bad):
    before = fetch_one(db, "SELECT count(*) FROM public.thread")
    assert call(db, "ordelo_wa_thread_for_turn", bad, True) == {"result": "invalid"}
    assert fetch_one(db, "SELECT count(*) FROM public.thread") == before


def test_never_adopts_another_agents_row(db):
    db.execute("INSERT INTO public.thread (thread_id, agent, recipient, is_active) VALUES "
               "('SFCS-abc', 'SFCS', '447700900124', TRUE), ('legacy-null', NULL, '447700900124', TRUE)")
    out = call(db, "ordelo_wa_thread_for_turn", "447700900124", True)
    assert out["result"] == "created"
    assert db.execute("SELECT thread_id, agent, is_active FROM public.thread WHERE thread_id IN ('SFCS-abc', 'legacy-null') "
                      "ORDER BY 1").fetchall() == [("SFCS-abc", "SFCS", True), ("legacy-null", None, True)]


def test_malformed_active_peer_row_fails_closed(db):
    db.execute("INSERT INTO public.thread (thread_id, agent, recipient, is_active) VALUES "
               "('ORDELO_WA-not-a-uuid', 'ORDELO_WA', '447700900125', TRUE)")
    assert call(db, "ordelo_wa_thread_for_turn", "447700900125", True) == {"result": "malformed"}
    assert active_rows(db, "447700900125") == [("ORDELO_WA-not-a-uuid",)]


def test_touch_false_leaves_activity_alone(db):
    tid = call(db, "ordelo_wa_thread_for_turn", "447700900126", True)["thread_id"]
    db.execute("UPDATE public.thread SET last_access_dtts = now() - interval '2 hours' WHERE thread_id = %s", (tid,))
    assert call(db, "ordelo_wa_thread_for_turn", "447700900126", False) == {"result": "resumed", "thread_id": tid}
    assert fetch_one(db, "SELECT last_access_dtts < now() - interval '1 hour' FROM public.thread WHERE thread_id = %s", (tid,))


def test_close_is_exact_and_next_turn_creates_a_new_thread(db):
    db.execute("INSERT INTO public.thread (thread_id, agent, recipient, is_active) VALUES "
               "('SFCS-keep', 'SFCS', '447700900127', TRUE)")
    tid = call(db, "ordelo_wa_thread_for_turn", "447700900127", True)["thread_id"]
    assert call(db, "ordelo_wa_thread_close", "SFCS-keep") == {"result": "not_active", "thread_id": "SFCS-keep"}
    assert call(db, "ordelo_wa_thread_close", tid) == {"result": "closed", "thread_id": tid}
    assert call(db, "ordelo_wa_thread_close", tid) == {"result": "not_active", "thread_id": tid}
    nxt = call(db, "ordelo_wa_thread_for_turn", "447700900127", True)
    assert nxt["result"] == "created" and nxt["thread_id"] != tid
    assert fetch_one(db, "SELECT is_active FROM public.thread WHERE thread_id = 'SFCS-keep'") is True


def test_current_reads_without_writing(db):
    assert call(db, "ordelo_wa_thread_current", "447700900131") == {"result": "none"}
    assert fetch_one(db, "SELECT count(*) FROM public.thread WHERE recipient = '447700900131'") == 0
    tid = call(db, "ordelo_wa_thread_for_turn", "447700900131", True)["thread_id"]
    db.execute("UPDATE public.thread SET last_access_dtts = now() - interval '2 hours' WHERE thread_id = %s", (tid,))
    assert call(db, "ordelo_wa_thread_current", "447700900131") == {"result": "active", "thread_id": tid}
    assert fetch_one(db, "SELECT last_access_dtts < now() - interval '1 hour' FROM public.thread WHERE thread_id = %s", (tid,))
    call(db, "ordelo_wa_thread_close", tid)
    assert call(db, "ordelo_wa_thread_current", "447700900131") == {"result": "none"}
    assert call(db, "ordelo_wa_thread_current", "12345") == {"result": "invalid"}


def test_unique_index_rejects_a_second_active_peer_row(db):
    call(db, "ordelo_wa_thread_for_turn", "447700900128", True)
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO public.thread (thread_id, agent, recipient, is_active) VALUES "
                   "('ORDELO_WA-00000000-0000-4000-8000-000000000000', 'ORDELO_WA', '447700900128', TRUE)")


def test_concurrent_first_turns_leave_one_thread(db):
    results, barrier = [], threading.Barrier(2)

    def turn():
        with psycopg.connect(URI) as conn:
            with conn.transaction():
                barrier.wait()
                results.append(conn.execute("SELECT public.ordelo_wa_thread_for_turn('447700900129', true)").fetchone()[0])

    workers = [threading.Thread(target=turn) for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert sorted(r["result"] for r in results) == ["created", "resumed"]
    assert len({r["thread_id"] for r in results}) == 1
    assert len(active_rows(db, "447700900129")) == 1


@pytest.mark.parametrize("role", ["anon", "authenticated", "service_role"])
def test_public_roles_cannot_call(db, role):
    db.execute(f"SET ROLE {role}")
    try:
        for sql in ("SELECT public.ordelo_wa_thread_for_turn('447700900130', true)",
                    "SELECT public.ordelo_wa_thread_current('447700900130')",
                    "SELECT public.ordelo_wa_thread_close('x')"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(sql)
    finally:
        db.execute("RESET ROLE")
