"""dispatch_cancel_before_pickup (ordelo_datamodels/dispatch/dispatch_cancel_before_pickup.sql) on the isolated DB.

Covers the D7a race rule: the status check is inside the UPDATE, so only an 'assigned' dispatch is cancelled; a pickup that
holds the row lock makes the cancel wait and then refuse; and after a cancel the conditional pickup UPDATE matches 0 rows.
Phones are in Ofcom's drama range 07700 900xxx.
"""

from __future__ import annotations

import threading
import time

import psycopg
import pytest

from .conftest import URI, fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

ORDER = "STRK-TEST-CX1"
R1, R2 = "447700900701", "447700900702"


def _wipe(db):
    db.execute("DELETE FROM public.delivery_inflight WHERE order_number = %s", (ORDER,))
    db.execute("DELETE FROM public.delivery_detail WHERE order_number = %s", (ORDER,))
    db.execute("DELETE FROM public.delivery_dispatch WHERE order_number = %s", (ORDER,))
    db.execute("DELETE FROM public.delivery_summary WHERE order_number = %s", (ORDER,))
    db.execute("DELETE FROM public.rider_master WHERE rider_id IN (%s, %s)", (R1, R2))


@pytest.fixture(autouse=True)
def clean(db):
    _wipe(db)
    db.execute("INSERT INTO public.rider_master (rider_id, rider_name) VALUES (%s, 'Sam'), (%s, 'Ana')", (R1, R2))
    db.execute("INSERT INTO public.delivery_summary (order_number, status) VALUES (%s, 'assigned')", (ORDER,))
    yield
    _wipe(db)


def job(db, status="assigned") -> int:
    """The state job_assign_dispatch leaves: R1's dispatch, an inflight row, one detail row, and R2's earlier offer."""
    did = fetch_one(db, "INSERT INTO public.delivery_dispatch (order_number, rider_id, status) VALUES (%s, %s, %s) RETURNING dispatch_id",
                    (ORDER, R1, status))
    db.execute("INSERT INTO public.delivery_dispatch (order_number, rider_id, status) VALUES (%s, %s, 'missed')", (ORDER, R2))
    db.execute("INSERT INTO public.delivery_inflight (dispatch_id, order_number, rider_id) VALUES (%s, %s, %s)", (did, ORDER, R1))
    db.execute("INSERT INTO public.delivery_detail (order_number, customer_id, vehicle_type, town, rider_payout, distance, status, dispatch_id, rider_id)"
               " VALUES (%s, 'C1', 'bike', 'Salisbury', 3.25, 1.5, 'assigned', %s, %s)", (ORDER, did, R1))
    return did


def cancel(db, did):
    return fetch_one(db, "SELECT public.dispatch_cancel_before_pickup(%s)", (did,))


def test_assigned_dispatch_is_cancelled_and_the_order_reopened(db):
    did = job(db)
    assert cancel(db, did) == f"cancelled dispatch {did} for order {ORDER}"
    assert db.execute("SELECT status FROM public.delivery_dispatch WHERE order_number = %s", (ORDER,)).fetchall() == [("declined",)]
    assert db.execute("SELECT 1 FROM public.delivery_inflight WHERE dispatch_id = %s", (did,)).fetchall() == []
    assert db.execute("SELECT 1 FROM public.delivery_detail WHERE order_number = %s", (ORDER,)).fetchall() == []
    assert db.execute("SELECT status, redispatch_dtts IS NOT NULL FROM public.delivery_summary WHERE order_number = %s",
                      (ORDER,)).fetchone() == ("unassigned", True)
    assert fetch_one(db, "SELECT status_update_dtts IS NOT NULL FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,))


@pytest.mark.parametrize("status", ["pickedup", "completed"])
def test_a_collected_job_cannot_be_cancelled(db, status):
    did = job(db, status)
    assert cancel(db, did) == f"cannot cancel; dispatch status is {status}"
    assert fetch_one(db, "SELECT status FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,)) == status
    assert fetch_one(db, "SELECT count(*) FROM public.delivery_detail WHERE order_number = %s", (ORDER,)) == 1
    assert fetch_one(db, "SELECT count(*) FROM public.delivery_dispatch WHERE order_number = %s", (ORDER,)) == 2


def test_a_second_cancel_is_refused(db):
    did = job(db)
    cancel(db, did)
    assert cancel(db, did) == "cannot cancel; dispatch status is declined"


def test_unknown_dispatch(db):
    assert cancel(db, 987654321) == "dispatch not found"


def test_pickup_holding_the_lock_makes_the_cancel_wait_and_then_refuse(db):
    did = job(db)
    pickup = psycopg.connect(URI, autocommit=False)
    result: list[str] = []
    try:
        pickup.execute("UPDATE public.delivery_dispatch SET status = 'pickedup' WHERE dispatch_id = %s AND status = 'assigned'", (did,))

        def run_cancel():
            with psycopg.connect(URI, autocommit=True) as c:
                result.append(c.execute("SELECT public.dispatch_cancel_before_pickup(%s)", (did,)).fetchone()[0])

        t = threading.Thread(target=run_cancel)
        t.start()
        time.sleep(0.4)
        assert result == []  # waiting on the row lock
        pickup.commit()
        t.join(5)
    finally:
        pickup.close()
    assert result == ["cannot cancel; dispatch status is pickedup"]
    assert fetch_one(db, "SELECT status FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,)) == "pickedup"
    assert fetch_one(db, "SELECT count(*) FROM public.delivery_inflight WHERE dispatch_id = %s", (did,)) == 1


def test_after_a_cancel_the_conditional_pickup_update_matches_nothing(db):
    did = job(db)
    cancel(db, did)
    cur = db.execute("UPDATE public.delivery_dispatch SET status = 'pickedup' WHERE dispatch_id = %s AND status = 'assigned'", (did,))
    assert cur.rowcount == 0
    assert fetch_one(db, "SELECT status FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,)) == "declined"


def test_cancel_holding_the_lock_makes_the_pickup_update_match_nothing(db):
    did = job(db)
    cancelling = psycopg.connect(URI, autocommit=False)
    rowcount: list[int] = []
    try:
        assert cancelling.execute("SELECT public.dispatch_cancel_before_pickup(%s)", (did,)).fetchone()[0].startswith("cancelled")

        def run_pickup():
            with psycopg.connect(URI, autocommit=True) as c:
                rowcount.append(c.execute("UPDATE public.delivery_dispatch SET status = 'pickedup' "
                                          "WHERE dispatch_id = %s AND status = 'assigned'", (did,)).rowcount)

        t = threading.Thread(target=run_pickup)
        t.start()
        time.sleep(0.4)
        assert rowcount == []
        cancelling.commit()
        t.join(5)
    finally:
        cancelling.close()
    assert rowcount == [0]
    assert fetch_one(db, "SELECT status FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,)) == "declined"
