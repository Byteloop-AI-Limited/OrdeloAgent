"""Isolated-database tests for takeaway collection completion (plans/ordelo-wa-conversation/agent-run-order-events.md P5).

Covers restaurant_order_collected() and t_order_collected() (restaurant_admin/restaurant_ready_adjust_notices.sql), the receipt
snapshot's can_collect / completed_at, and the pg_cron fallback job_takeaway_auto_collected() (takeaway/job_takeaway_auto_collected.sql).
Skipped without ORDELO_TEST_DB_URI.
"""

from __future__ import annotations

import pytest

from ._mode_helpers import link_admin
from .conftest import _connect, fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

BOT = "rest_admin"
TAKE = "ELAS-TAKE-7"
ADA, CAT = "447700900001", "447700900003"  # CAT is not in restaurant_master.admins


@pytest.fixture(autouse=True)
def clean(db):
    db.execute(
        "TRUNCATE public.takeaway_summary, public.t_invites, public.restaurant_master, public.restaurant_admin, public.food_order, public.order_item, "
        "public.order_customer_event RESTART IDENTITY CASCADE"
    )
    db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, admins) VALUES ('ELAS', 'Elas Kitchen', %s)", ([ADA],))


def link(db, phone=ADA, uid=111, first="Ada"):
    if phone == ADA:
        link_admin(db, phone, uid, first)
    else:
        db.execute("INSERT INTO public.t_invites (rest_ref, phone_number, status, claimed_at, telegram_user_id, "
                   "telegram_chat_id, telegram_first_name) VALUES ('ELAS', %s, 'claimed', now(), %s, %s, %s)",
                   (phone, uid, uid, first))


def takeaway(db, number=TAKE, status="pickup_confirmed", origin="web", ready_ago: str | None = None):
    """A confirmed takeaway; ready_ago (an interval) marks it ready that long ago."""
    db.execute(
        "INSERT INTO public.takeaway_summary (order_number, status, restaurant_confirmation_status, restaurant_admin, pickup_time) "
        "VALUES (%s, %s, 'restaurant_accept', %s, now() + interval '20 minutes')", (number, status, ADA))
    db.execute("INSERT INTO public.food_order (order_id, order_number, total_price, payment_status, origin_channel) "
               "VALUES (%s, %s, 12.0, 'paid', %s)", (number, number, origin))
    if ready_ago is not None:
        db.execute("UPDATE public.takeaway_summary SET ready_at = now() - %s::interval, ready_by = %s WHERE order_number = %s",
                   (ready_ago, ADA, number))
    return number


def collected(db, number=TAKE, phone=ADA, channel="whatsapp"):
    return fetch_one(db, "SELECT public.restaurant_order_collected(%s, %s, %s)", (number, phone, channel))


def status(db, number=TAKE):
    return fetch_one(db, "SELECT status FROM public.takeaway_summary WHERE order_number = %s", (number,))


def events(db, number=TAKE):
    return db.execute("SELECT event_key, event_type, data FROM public.order_customer_event WHERE order_number = %s", (number,)).fetchall()


# ---- restaurant_order_collected ----------------------------------------------------------------------------------


def test_collected_ok_completes_and_records_web_event_without_phone(db):
    takeaway(db, ready_ago="5 minutes")
    out = collected(db)
    assert out["result"] == "ok" and out["collected_by_phone"] == ADA and out["collected_at"] and out["channel"] == "whatsapp"
    assert status(db) == "completed"
    assert events(db) == [("collected", "collected", {"channel": "whatsapp"})]
    assert fetch_one(db, "SELECT public.t_receipt_status(%s, 'takeaway', NULL)", (TAKE,)) == "done"


def test_collected_twice_is_already_collected_with_time(db):
    takeaway(db, ready_ago="5 minutes")
    first = collected(db)
    again = collected(db)
    assert again["result"] == "already_collected"
    assert again["collected_at"] is not None and again["collected_at"][:19] == first["collected_at"][:19]
    assert len(events(db)) == 1


def test_collected_before_ready_is_not_ready(db):
    takeaway(db)
    assert collected(db) == {"result": "not_ready_state", "progress": "not_ready"}
    assert status(db) == "pickup_confirmed" and events(db) == []


@pytest.mark.parametrize("state", ["restaurant_unconfirmed", "declined"])
def test_collected_not_in_progress(db, state):
    takeaway(db, status=state)
    assert collected(db) == {"result": "not_ready_state", "progress": "not_in_progress"}
    assert status(db) == state


def test_collected_unknown_order_is_not_found(db):
    assert collected(db, "ELAS-NONE-1") == {"result": "not_found"}


def test_collected_whatsapp_origin_completes_without_event(db):
    takeaway(db, origin="whatsapp", ready_ago="5 minutes")
    assert collected(db)["result"] == "ok"
    assert status(db) == "completed" and events(db) == []
    assert collected(db) == {"result": "already_collected", "collected_at": None}


def test_collected_race_two_connections_one_wins(db):
    takeaway(db, ready_ago="5 minutes")
    a, b = _connect(autocommit=False), _connect(autocommit=False)
    try:
        r1 = fetch_one(a, "SELECT public.restaurant_order_collected(%s, %s, 'telegram')", (TAKE, ADA))
        import threading

        out = {}

        def second():
            out["r"] = fetch_one(b, "SELECT public.restaurant_order_collected(%s, %s, 'whatsapp')", (TAKE, ADA))
            b.commit()

        t = threading.Thread(target=second)
        t.start()
        t.join(0.3)
        assert t.is_alive()  # waits on the row lock
        a.commit()
        t.join(5)
        assert r1["result"] == "ok" and out["r"]["result"] == "already_collected"
    finally:
        a.close()
        b.close()
    assert events(db) == [("collected", "collected", {"channel": "telegram"})]


# ---- t_order_collected (Telegram) --------------------------------------------------------------------------------


def test_t_order_collected_authorised(db):
    takeaway(db, ready_ago="5 minutes")
    link(db)
    out = fetch_one(db, "SELECT public.t_order_collected(%s, 111, %s)", (BOT, TAKE))
    assert out["result"] == "ok" and out["collected_by"] == "Ada" and out["channel"] == "telegram"
    assert events(db)[0][2] == {"channel": "telegram"}


def test_t_order_collected_not_authorised_and_not_found(db):
    takeaway(db, ready_ago="5 minutes")
    link(db, phone=CAT, uid=222, first="Cat")
    assert fetch_one(db, "SELECT public.t_order_collected(%s, 222, %s)", (BOT, TAKE)) == {"result": "not_authorised"}
    assert fetch_one(db, "SELECT public.t_order_collected(%s, 999, %s)", (BOT, TAKE)) == {"result": "not_authorised"}
    assert status(db) == "pickup_confirmed"
    assert fetch_one(db, "SELECT public.t_order_collected(%s, 111, 'ELAS-NONE-1')", (BOT,)) == {"result": "not_found"}


# ---- receipt snapshot: Collected button state --------------------------------------------------------------------


def snap_facts(db, number=TAKE):
    return fetch_one(db, "SELECT public.t_receipt_snapshot(%s, %s, 'takeaway', NULL)", (BOT, number))["facts"]


def test_snapshot_can_collect_only_while_ready(db):
    takeaway(db)
    assert snap_facts(db)["can_collect"] is False
    db.execute("UPDATE public.takeaway_summary SET ready_at = now(), ready_by = %s", (ADA,))
    f = snap_facts(db)
    assert f["can_collect"] is True and f["completed_at"] is None
    collected(db)
    f = snap_facts(db)
    assert f["can_collect"] is False and f["completed_at"] is not None


def test_snapshot_delivery_has_can_collect_false(db):
    db.execute("INSERT INTO public.delivery_summary (order_number, status, restaurant_confirmation_status, restaurant_admin, pickup_time, customer_id) "
               "VALUES ('ELAS-DEL-1', 'unassigned', 'restaurant_accept', %s, now(), '447700900099')", (ADA,))
    try:
        f = fetch_one(db, "SELECT public.t_receipt_snapshot(%s, 'ELAS-DEL-1', 'delivery', NULL)", (BOT,))["facts"]
        assert f["can_collect"] is False
    finally:
        db.execute("DELETE FROM public.delivery_summary WHERE order_number = 'ELAS-DEL-1'")


# ---- job_takeaway_auto_collected ---------------------------------------------------------------------------------


def test_job_collects_only_web_takeaways_ready_over_two_hours(db):
    takeaway(db, "ELAS-OLD-1", ready_ago="2 hours 1 minute")
    takeaway(db, "ELAS-NEW-1", ready_ago="1 hour 59 minutes")
    takeaway(db, "ELAS-WA-1", origin="whatsapp", ready_ago="3 hours")
    takeaway(db, "ELAS-NOTREADY-1")
    takeaway(db, "ELAS-DONE-1", ready_ago="3 hours")
    db.execute("UPDATE public.takeaway_summary SET status = 'completed' WHERE order_number = 'ELAS-DONE-1'")
    assert fetch_one(db, "SELECT public.job_takeaway_auto_collected()") == 1
    assert status(db, "ELAS-OLD-1") == "completed"
    assert events(db, "ELAS-OLD-1") == [("collected", "collected", {"channel": "auto"})]
    assert status(db, "ELAS-NEW-1") == "pickup_confirmed"
    assert status(db, "ELAS-WA-1") == "pickup_confirmed"
    assert status(db, "ELAS-NOTREADY-1") == "pickup_confirmed"
    assert events(db, "ELAS-DONE-1") == []
    assert fetch_one(db, "SELECT public.job_takeaway_auto_collected()") == 0


def test_job_is_scheduled_every_five_minutes(db):
    row = db.execute("SELECT schedule, command FROM cron.job WHERE jobname = 'job_takeaway_auto_collected'").fetchone()
    assert row == ("*/5 * * * *", "SELECT public.job_takeaway_auto_collected()")


@pytest.mark.parametrize("fn", [
    "restaurant_order_collected(text,text,text)",
    "t_order_collected(text,bigint,text)",
    "job_takeaway_auto_collected()",
])
def test_functions_are_service_only(db, fn):
    for role in ("anon", "authenticated"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, f"public.{fn}")) is False
