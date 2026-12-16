"""Restaurant demo guard on isolated Postgres: restaurant_admin/t_admin_awaiting_order.sql.

Python wrapper: ordelo_surveys/demo/restaurant/guard.py (awaiting_order). Phones are fake (Ofcom drama range).
Awaiting means public.t_order_card_status(restaurant_confirmation_status, pickup_time) = 'awaiting' (the card's own rule),
for an order of one of the admin's restaurants (admin_roster) created in the last 60 minutes, in delivery or takeaway.
"""

import pytest

from .conftest import fetch_one, set_admins

pytestmark = pytest.mark.usefixtures("sql_env")

A1, A2, A3 = "447700900121", "447700900122", "447700900123"
T_A1, T_A2, T_A3, T_NONE = 990000000301, 990000000302, 990000000303, 990000000399
# GRD1: A1 and A2. GRD2: A1 only (so A1 is a multi-restaurant admin). GRD3: nobody we care about.


@pytest.fixture(autouse=True)
def clean(db):
    db.execute("TRUNCATE public.restaurant_tester_membership, public.restaurant_admin_membership, public.restaurant_admin")
    db.execute("DELETE FROM public.delivery_summary WHERE order_number LIKE 'GRD%'")      # not TRUNCATE: other tables reference the summaries
    db.execute("DELETE FROM public.takeaway_summary WHERE order_number LIKE 'GRD%'")
    db.execute("DELETE FROM public.restaurant_master WHERE rest_ref IN ('GRD1', 'GRD2', 'GRD3')")
    db.execute("INSERT INTO public.restaurant_admin (phone, channels, tuid, tcid, t_first_name) VALUES"
               " (%s, ARRAY['telegram'], %s, %s, 'Asha'), (%s, ARRAY['telegram'], %s, %s, 'Bo'), (%s, ARRAY['telegram'], %s, %s, 'Olu')",
               (A1, T_A1, T_A1 + 1, A2, T_A2, T_A2 + 1, A3, T_A3, T_A3 + 1))      # A3 is linked but on no restaurant's list
    db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, admins) VALUES"
               " ('GRD1', 'Guard One', %s), ('GRD2', 'Guard Two', %s), ('GRD3', 'Guard Three', %s)",
               ([A1, A2], [A1], []))


def guard(db, tuid):
    return fetch_one(db, "SELECT public.t_admin_awaiting_order(%s)", (tuid,))


def delivery(db, order, status="restaurant_unconfirmed", pickup=False, age="1 minute"):
    db.execute("INSERT INTO public.delivery_summary (order_number, restaurant_confirmation_status, pickup_time, dtts)"
               " VALUES (%s, %s, CASE WHEN %s THEN now() + interval '20 minutes' END, now() - %s::interval)", (order, status, pickup, age))


def takeaway(db, order, status="restaurant_unconfirmed", pickup=False, age="1 minute"):
    db.execute("INSERT INTO public.takeaway_summary (order_number, restaurant_confirmation_status, pickup_time, dtts)"
               " VALUES (%s, %s, CASE WHEN %s THEN now() + interval '20 minutes' END, now() - %s::interval)", (order, status, pickup, age))


# ---- awaiting -------------------------------------------------------------------------------------------------------

def test_awaiting_for_an_unconfirmed_delivery_order(db):
    delivery(db, "GRD1-0001")
    assert guard(db, T_A1) == {"result": "awaiting", "count": 1}


def test_awaiting_for_an_unconfirmed_takeaway_order(db):
    takeaway(db, "GRD1-0002")
    assert guard(db, T_A1) == {"result": "awaiting", "count": 1}


def test_count_adds_delivery_and_takeaway_orders(db):
    delivery(db, "GRD1-0001")
    delivery(db, "GRD1-0003")
    takeaway(db, "GRD1-0002")
    assert guard(db, T_A1) == {"result": "awaiting", "count": 3}
    assert guard(db, T_A2) == {"result": "awaiting", "count": 3}              # a colleague on the same restaurant sees the same orders


@pytest.mark.parametrize("status, pickup, awaiting", [
    ("restaurant_unconfirmed", False, True),
    ("restaurant_timedout", False, True),             # the timeout handler sets a pickup within seconds; until then still awaiting
    ("auto_accept", False, True),                     # same card rule: no pickup yet
    ("restaurant_timedout", True, False),
    ("auto_accept", True, False),
    ("restaurant_accept", False, False),
    ("restaurant_accept", True, False),
    ("restaurant_pickuptime_adjusted", True, False),
    ("restaurant_decline", False, False),
    ("auto_decline", False, False),
])
def test_the_guard_uses_the_cards_own_status_rule(db, status, pickup, awaiting):
    delivery(db, "GRD1-0001", status, pickup)
    expected = fetch_one(db, "SELECT public.t_order_card_status(%s, CASE WHEN %s THEN now() END) = 'awaiting'", (status, pickup))
    assert expected is awaiting                       # the table above is the card's rule, not a second one
    assert guard(db, T_A1) == ({"result": "awaiting", "count": 1} if awaiting else {"result": "none", "count": 0})


@pytest.mark.parametrize("status", ["restaurant_accept", "restaurant_decline", "auto_decline"])
def test_takeaway_decided_orders_are_not_awaiting(db, status):
    takeaway(db, "GRD1-0001", status)
    assert guard(db, T_A1) == {"result": "none", "count": 0}


# ---- none -----------------------------------------------------------------------------------------------------------

def test_none_when_there_are_no_orders(db):
    assert guard(db, T_A1) == {"result": "none", "count": 0}


def test_none_for_accepted_declined_and_auto_accepted_with_pickup(db):
    delivery(db, "GRD1-0001", "restaurant_accept")
    delivery(db, "GRD1-0002", "restaurant_decline")
    delivery(db, "GRD1-0003", "auto_accept", pickup=True)
    takeaway(db, "GRD1-0004", "restaurant_accept", pickup=True)
    assert guard(db, T_A1) == {"result": "none", "count": 0}


def test_none_when_the_only_awaiting_order_belongs_to_another_restaurant(db):
    delivery(db, "GRD3-0001")                         # GRD3 has no admin on its list
    takeaway(db, "GRD3-0002")
    assert guard(db, T_A1) == {"result": "none", "count": 0}
    assert guard(db, T_A2) == {"result": "none", "count": 0}


def test_none_for_an_order_older_than_the_window_and_awaiting_just_inside_it(db):
    delivery(db, "GRD1-0001", age="61 minutes")
    takeaway(db, "GRD1-0002", age="3 hours")
    assert guard(db, T_A1) == {"result": "none", "count": 0}
    delivery(db, "GRD1-0003", age="59 minutes")
    assert guard(db, T_A1) == {"result": "awaiting", "count": 1}              # only the order inside 60 minutes counts


def test_none_for_a_linked_admin_who_is_on_no_restaurant_list(db):
    delivery(db, "GRD1-0001")
    assert guard(db, T_A3) == {"result": "none", "count": 0}                  # linked, but no roster row, so no restaurants


# ---- multi-restaurant admin -----------------------------------------------------------------------------------------

def test_a_multi_restaurant_admin_is_awaiting_for_the_second_restaurant_only(db):
    delivery(db, "GRD2-0001")                         # A1 is on GRD1 and GRD2; the order is on GRD2 only
    assert guard(db, T_A1) == {"result": "awaiting", "count": 1}
    assert guard(db, T_A2) == {"result": "none", "count": 0}                  # A2 is on GRD1 only: not their order


def test_a_multi_restaurant_admin_counts_both_restaurants(db):
    delivery(db, "GRD1-0001")
    takeaway(db, "GRD2-0002")
    assert guard(db, T_A1) == {"result": "awaiting", "count": 2}


def test_the_roster_decides_not_the_record(db):
    delivery(db, "GRD1-0001")
    set_admins(db, "GRD1", [A2])  # A1 taken off GRD1
    assert guard(db, T_A1) == {"result": "none", "count": 0}
    assert guard(db, T_A2) == {"result": "awaiting", "count": 1}


# ---- not_linked -----------------------------------------------------------------------------------------------------

def test_not_linked_for_an_unknown_tuid_a_null_tuid_and_a_record_with_no_link(db):
    delivery(db, "GRD1-0001")
    db.execute("INSERT INTO public.restaurant_admin (phone, channels) VALUES (%s, ARRAY['whatsapp'])", ("447700900124",))
    assert guard(db, T_NONE) == {"result": "not_linked", "count": 0}
    assert guard(db, None) == {"result": "not_linked", "count": 0}


# ---- read-only and grants -------------------------------------------------------------------------------------------

def test_the_guard_writes_nothing(db):
    delivery(db, "GRD1-0001")
    before = fetch_one(db, "SELECT (SELECT count(*) FROM public.delivery_summary) + (SELECT count(*) FROM public.takeaway_summary)"
                           " + (SELECT count(*) FROM public.trigger_log)")
    guard(db, T_A1)
    after = fetch_one(db, "SELECT (SELECT count(*) FROM public.delivery_summary) + (SELECT count(*) FROM public.takeaway_summary)"
                          " + (SELECT count(*) FROM public.trigger_log)")
    assert before == after
    assert fetch_one(db, "SELECT provolatile FROM pg_proc WHERE oid = 'public.t_admin_awaiting_order(bigint)'::regprocedure") == "s"


def test_the_guard_is_service_role_only(db):
    sig = "public.t_admin_awaiting_order(bigint)"
    for role in ("anon", "authenticated"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, sig)) is False
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (sig,)) is True
    assert fetch_one(db, "SELECT has_function_privilege('public', %s, 'EXECUTE')", (sig,)) is False   # PUBLIC revoked too


def test_anon_and_authenticated_cannot_call_it_at_all(db):
    import psycopg

    for role in ("anon", "authenticated"):
        db.execute(f"SET ROLE {role}")
        try:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute("SELECT public.t_admin_awaiting_order(%s)", (T_A1,))
        finally:
            db.execute("RESET ROLE")
