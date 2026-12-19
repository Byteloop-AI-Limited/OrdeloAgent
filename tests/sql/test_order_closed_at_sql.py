"""order_summary_stamp_closed_at() (ordelo_datamodels/ordering/order_closed_at.sql) on isolated Postgres: every way an
order ends stamps closed_at on its summary, a re-write keeps the first stamp, leaving the terminal set clears it,
open orders stay NULL, and the trigger function is not callable as an RPC."""

import pytest

from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

D = "STRK-CLOS-1"
T = "STRK-CLOS-2"


@pytest.fixture(autouse=True)
def clean(db):
    db.execute("DELETE FROM public.delivery_summary WHERE order_number LIKE 'STRK-CLOS-%'")
    db.execute("DELETE FROM public.takeaway_summary WHERE order_number LIKE 'STRK-CLOS-%'")
    db.execute("INSERT INTO public.delivery_summary (order_number) VALUES (%s)", (D,))
    db.execute("INSERT INTO public.takeaway_summary (order_number) VALUES (%s)", (T,))
    yield


def closed(db, table, order):
    return fetch_one(db, f"SELECT closed_at FROM public.{table} WHERE order_number = %s", (order,))


def set_status(db, table, order, status):
    db.execute(f"UPDATE public.{table} SET status = %s WHERE order_number = %s", (status, order))


def test_new_orders_are_open(db):
    assert closed(db, "delivery_summary", D) is None
    assert closed(db, "takeaway_summary", T) is None


@pytest.mark.parametrize("path", [
    ["unassigned", "assigned", "completed"],  # delivered
    ["unassigned", "timedout"],  # no rider found (the payment-release queue follows this)
    ["declined"],  # restaurant declined or nobody answered (auto_decline)
])
def test_every_delivery_ending_stamps_closed_at(db, path):
    for status in path[:-1]:
        set_status(db, "delivery_summary", D, status)
        assert closed(db, "delivery_summary", D) is None
    set_status(db, "delivery_summary", D, path[-1])
    assert fetch_one(db, "SELECT closed_at BETWEEN now() - interval '1 minute' AND now() FROM public.delivery_summary WHERE order_number = %s", (D,)) is True


@pytest.mark.parametrize("path", [["pickup_confirmed", "completed"], ["declined"]])
def test_every_takeaway_ending_stamps_closed_at(db, path):
    for status in path[:-1]:
        set_status(db, "takeaway_summary", T, status)
        assert closed(db, "takeaway_summary", T) is None
    set_status(db, "takeaway_summary", T, path[-1])
    assert closed(db, "takeaway_summary", T) is not None


def test_rewriting_the_same_terminal_status_keeps_the_first_stamp(db):
    set_status(db, "delivery_summary", D, "timedout")
    first = closed(db, "delivery_summary", D)
    db.execute("SELECT pg_sleep(0.02)")
    set_status(db, "delivery_summary", D, "timedout")
    assert closed(db, "delivery_summary", D) == first


def test_moving_to_another_terminal_status_restamps(db):
    set_status(db, "delivery_summary", D, "timedout")
    first = closed(db, "delivery_summary", D)
    db.execute("SELECT pg_sleep(0.02)")
    set_status(db, "delivery_summary", D, "completed")
    assert closed(db, "delivery_summary", D) > first


def test_leaving_the_terminal_set_clears_the_stamp(db):
    set_status(db, "delivery_summary", D, "timedout")
    set_status(db, "delivery_summary", D, "unassigned")  # an operator re-opening the search
    assert closed(db, "delivery_summary", D) is None


def test_an_update_without_status_does_not_touch_the_stamp(db):
    set_status(db, "delivery_summary", D, "completed")
    first = closed(db, "delivery_summary", D)
    db.execute("UPDATE public.delivery_summary SET ready_at = now() WHERE order_number = %s", (D,))
    assert closed(db, "delivery_summary", D) == first


def test_history_with_unknown_time_stays_unknown_when_its_status_is_repeated(db):
    """An order that ended before the file was applied has NULL closed_at; a repeated write must not stamp it now."""
    db.execute("ALTER TABLE public.delivery_summary DISABLE TRIGGER trigger_delivery_summary_closed_at")
    try:
        set_status(db, "delivery_summary", D, "completed")
    finally:
        db.execute("ALTER TABLE public.delivery_summary ENABLE TRIGGER trigger_delivery_summary_closed_at")
    assert closed(db, "delivery_summary", D) is None
    set_status(db, "delivery_summary", D, "completed")  # e.g. a repeated dispatch_complete_func
    assert closed(db, "delivery_summary", D) is None


def test_inserting_a_terminal_row_stamps_it(db):
    db.execute("INSERT INTO public.takeaway_summary (order_number, status) VALUES ('STRK-CLOS-3', 'declined')")
    assert closed(db, "takeaway_summary", "STRK-CLOS-3") is not None


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_trigger_function_is_not_an_rpc(db, role):
    assert fetch_one(db, "SELECT has_function_privilege(%s, 'public.order_summary_stamp_closed_at()', 'EXECUTE')", (role,)) is False
