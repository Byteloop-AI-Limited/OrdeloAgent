"""restaurant_admin/customer_contact_reveal.sql on isolated Postgres: every t_contact_reveal result, the 24 h and 48 h window
edges, the audit row on every path, delivery recording, grants, and the snapshot's can_reveal_contact
(plans/web-customer-contact §3.1; ADR 0026)."""

import pytest

from ._mode_helpers import link_admin, unlink_admin
from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

BOT = "rest_admin"
ADA, UID = "447700900001", 111
WEB = "WREVEAL00001"
ORDER, TAKE = "ELAS-REVL-1", "ELAS-REVL-2"
SYNTH = "Zyxwv Syntheticname"


@pytest.fixture(autouse=True)
def clean(db):
    db.execute(
        "TRUNCATE public.delivery_summary, public.takeaway_summary, public.t_invites, public.restaurant_master, public.restaurant_admin, "
        "public.t_order_alerts, public.t_sent_messages, public.t_inbox, public.food_order, public.order_item, public.customer_master, "
        "public.customer_contact_reveal, public.delivery_inflight, public.delivery_dispatch, public.rider_master RESTART IDENTITY CASCADE")
    db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, admins) VALUES ('ELAS', 'Elas Kitchen', %s)", ([ADA],))
    link_admin(db, ADA, UID, "Ada")
    db.execute("INSERT INTO public.customer_master (cust_id, cust_name, cust_phone, postcode) VALUES (%s, %s, '447700900123', 'BR6 6DN')", (WEB, SYNTH))


def place(db, number=ORDER, kind="delivery", status="assigned", storefront="ordelo", receipt=True, closed_at=None, age="1 hour", key=WEB,
          channel="web"):
    db.execute(f"INSERT INTO public.food_order (order_id, order_number, recipient, origin_channel, storefront, order_dtts, total_price) "
               f"VALUES (%s, %s, %s, %s, %s, now() - interval '{age}', 10)", (number, number, key, channel, storefront))
    if kind == "delivery":
        db.execute("INSERT INTO public.delivery_summary (order_number, status, restaurant_confirmation_status, restaurant_admin, pickup_time) "
                   "VALUES (%s, 'assigned', 'restaurant_accept', %s, now() + interval '20 minutes')", (number, ADA))
        db.execute("UPDATE public.delivery_summary SET status = %s WHERE order_number = %s", (status, number))
        if closed_at is not None:  # the trigger stamps now(); set the time directly for the window edge tests
            db.execute("UPDATE public.delivery_summary SET closed_at = " + closed_at + " WHERE order_number = %s", (number,))
    else:
        db.execute("INSERT INTO public.takeaway_summary (order_number, status, restaurant_confirmation_status, restaurant_admin, pickup_time) "
                   "VALUES (%s, 'pickup_confirmed', 'restaurant_accept', %s, now() + interval '20 minutes')", (number, ADA))
        db.execute("UPDATE public.takeaway_summary SET status = %s WHERE order_number = %s", (status, number))
        if closed_at is not None:
            db.execute("UPDATE public.takeaway_summary SET closed_at = " + closed_at + " WHERE order_number = %s", (number,))
    if receipt:
        db.execute("INSERT INTO public.t_sent_messages (bot_key, tcid, message_id, tuid, subject_type, subject_ref, order_type, kind, rest_ref) "
                   "VALUES (%s, 1, %s, %s, 'order', %s, %s, 'receipt', 'ELAS')", (BOT, abs(hash(number)) % 100000, UID, number, kind))
    return number


def reveal(db, number=ORDER, uid=UID, bot=BOT):
    return fetch_one(db, "SELECT public.t_contact_reveal(%s, %s, %s)", (bot, uid, number))


def window(db, number=ORDER):
    return fetch_one(db, "SELECT public.order_contact_window(%s::varchar)", (number,))


def audits(db):
    return db.execute("SELECT order_number, rest_ref, bot_key, tg_user_id, admin_phone, result, delivered FROM public.customer_contact_reveal ORDER BY id").fetchall()


# ---- the window --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("closed,eligible,reason", [
    ("now() - interval '23 hours 59 minutes'", True, "closed"),
    ("now() - interval '24 hours 1 minute'", False, "closed_expired"),
    ("now() - interval '5 minutes'", True, "closed"),
])
@pytest.mark.parametrize("status", ["completed", "declined", "timedout"])
def test_closed_window_edges(db, status, closed, eligible, reason):
    place(db, status=status, closed_at=closed)
    got = window(db)
    assert got["eligible"] is eligible and got["reason"] == reason and got["closes_at"] is not None


def test_closed_window_at_exactly_24_hours_is_still_eligible(db):
    """now() is fixed within a statement, so closed_at = now() - 24 h makes closes_at = now(): <= is eligible."""
    place(db, status="completed")
    with db.transaction(force_rollback=True):
        db.execute("UPDATE public.delivery_summary SET closed_at = now() - interval '24 hours' WHERE order_number = %s", (ORDER,))
        assert window(db)["eligible"] is True  # inside one transaction now() is fixed, so closes_at = now() exactly
        db.execute("UPDATE public.delivery_summary SET closed_at = now() - interval '24 hours 1 second' WHERE order_number = %s", (ORDER,))
        assert window(db)["eligible"] is False


def test_terminal_with_null_closed_at_is_not_eligible(db):
    place(db, status="completed")
    db.execute("UPDATE public.delivery_summary SET closed_at = NULL WHERE order_number = %s", (ORDER,))
    assert window(db) == {"eligible": False, "closes_at": None, "reason": "closed_unknown"}
    assert reveal(db)["result"] == "expired"


@pytest.mark.parametrize("age,eligible,reason", [("47 hours", True, "open"), ("49 hours", False, "open_too_old"), ("1 minute", True, "open")])
def test_open_order_backstop(db, age, eligible, reason):
    place(db, status="assigned", age=age)
    got = window(db)
    assert got["eligible"] is eligible and got["reason"] == reason


def test_a_rider_withdrawing_does_not_close_the_window(db):
    place(db, status="assigned")
    db.execute("UPDATE public.delivery_summary SET status = 'unassigned' WHERE order_number = %s", (ORDER,))  # cancel before pickup: order continues
    assert fetch_one(db, "SELECT closed_at FROM public.delivery_summary WHERE order_number = %s", (ORDER,)) is None
    assert window(db)["reason"] == "open"


def test_takeaway_uses_its_own_summary(db):
    place(db, TAKE, kind="takeaway", status="completed")
    assert window(db, TAKE)["reason"] == "closed"
    assert window(db, "NOPE-1") == {"eligible": False, "closes_at": None, "reason": "not_found"}


# ---- t_contact_reveal: every result, and an audit row for each --------------------------------------------------------


def test_ok_releases_the_contact_and_audits_it(db):
    place(db)
    got = reveal(db)
    assert got["result"] == "ok" and got["name"] == SYNTH and got["phone"] == "447700900123" and got["phone_source"] == "checkout"
    assert audits(db) == [(ORDER, "ELAS", BOT, UID, ADA, "ok", None)]
    assert got["audit_id"] == fetch_one(db, "SELECT id FROM public.customer_contact_reveal")


def test_not_found(db):
    got = reveal(db, "ELAS-NOPE-9")
    assert got["result"] == "not_found" and got["phone"] is None and got["name"] is None
    assert audits(db) == [("ELAS-NOPE-9", None, BOT, UID, None, "not_found", None)]


@pytest.mark.parametrize("who", ["other_user", "unlinked"])
def test_not_authorised(db, who):
    place(db)
    if who == "unlinked":
        unlink_admin(db, ADA)
    got = reveal(db, uid=999 if who == "other_user" else UID)
    assert got["result"] == "not_authorised" and got["phone"] is None
    assert audits(db)[0][5] == "not_authorised" and audits(db)[0][4] is None


def test_revoked_admin_after_a_previous_ok(db):
    place(db)
    assert reveal(db)["result"] == "ok"
    unlink_admin(db, ADA)  # the same RPC the portals use: the next tap is refused although the button is still drawn
    assert reveal(db)["result"] == "not_authorised"
    assert [a[5] for a in audits(db)] == ["ok", "not_authorised"]


@pytest.mark.parametrize("storefront", ["direct", None, "unknown", "ORDELO"])
def test_not_ordelo(db, storefront):
    place(db, storefront=storefront)
    got = reveal(db)
    assert got["result"] == "not_ordelo" and got["phone"] is None
    assert audits(db)[0][5] == "not_ordelo"


def test_no_receipt_before_the_kitchen_receipt_is_sent(db):
    place(db, receipt=False)
    assert reveal(db)["result"] == "no_receipt"
    assert audits(db)[0][5] == "no_receipt"


def test_an_order_card_is_not_a_receipt(db):
    place(db, receipt=False)
    db.execute("INSERT INTO public.t_sent_messages (bot_key, tcid, message_id, tuid, subject_type, subject_ref, order_type, kind, rest_ref) "
               "VALUES (%s, 1, 777, %s, 'order', %s, 'delivery', 'order_card', 'ELAS')", (BOT, UID, ORDER))
    assert reveal(db)["result"] == "no_receipt"


@pytest.mark.parametrize("closed,result", [("now() - interval '23 hours 59 minutes'", "ok"), ("now() - interval '24 hours 1 minute'", "expired")])
def test_24_hour_boundary(db, closed, result):
    place(db, status="completed", closed_at=closed)
    assert reveal(db)["result"] == result


def test_expired_after_the_open_backstop(db):
    place(db, status="assigned", age="49 hours")
    assert reveal(db)["result"] == "expired"


def test_declined_order_with_a_receipt_row_follows_the_same_window(db):
    place(db, status="declined", closed_at="now() - interval '1 hour'")
    assert reveal(db)["result"] == "ok"


def test_no_contact(db):
    db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES ('WNOPHONE0001', 'Name Only')")
    place(db, key="WNOPHONE0001")
    got = reveal(db)
    assert got["result"] == "no_contact" and got["phone"] is None and got["name"] is None
    assert audits(db)[0][5] == "no_contact"


def test_check_order_the_first_failing_check_wins(db):
    """Not authorised beats not-Ordelo beats no receipt beats expired."""
    place(db, storefront="direct", receipt=False, status="completed", closed_at="now() - interval '3 days'")
    assert reveal(db, uid=999)["result"] == "not_authorised"
    assert reveal(db)["result"] == "not_ordelo"
    db.execute("UPDATE public.food_order SET storefront = 'ordelo'")
    assert reveal(db)["result"] == "no_receipt"


def test_every_tap_is_audited_including_a_second_deliberate_one(db):
    place(db)
    first, second = reveal(db), reveal(db)
    assert first["result"] == second["result"] == "ok" and first["audit_id"] != second["audit_id"]
    assert len(audits(db)) == 2


def test_audit_holds_no_contact(db):
    place(db)
    reveal(db)
    text = fetch_one(db, "SELECT to_jsonb(r)::text FROM public.customer_contact_reveal r")
    assert SYNTH not in text and "447700900123" not in text


def test_a_failed_audit_insert_releases_nothing(db):
    place(db)
    db.execute("ALTER TABLE public.customer_contact_reveal ADD CONSTRAINT test_block CHECK (false) NOT VALID")
    try:
        with pytest.raises(Exception):
            reveal(db)
    finally:
        db.execute("ALTER TABLE public.customer_contact_reveal DROP CONSTRAINT test_block")
    assert audits(db) == []


# ---- t_contact_reveal_delivered ----------------------------------------------------------------------------------------


def test_delivery_outcome_is_recorded_once_for_ok_rows_only(db):
    place(db)
    ok_id = reveal(db)["audit_id"]
    refused = reveal(db, uid=999)["audit_id"]
    rec = lambda i, d: fetch_one(db, "SELECT public.t_contact_reveal_delivered(%s, %s)", (i, d))  # noqa: E731
    assert rec(ok_id, False) == {"result": "ok"}
    assert fetch_one(db, "SELECT delivered FROM public.customer_contact_reveal WHERE id = %s", (ok_id,)) is False
    assert rec(ok_id, True) == {"result": "ok"}  # first outcome wins: a repeat changes nothing
    assert fetch_one(db, "SELECT delivered FROM public.customer_contact_reveal WHERE id = %s", (ok_id,)) is False
    assert fetch_one(db, "SELECT delivered_at IS NOT NULL FROM public.customer_contact_reveal WHERE id = %s", (ok_id,)) is True
    assert rec(refused, True) == {"result": "not_found"}
    assert rec(424242, True) == {"result": "not_found"}
    assert rec(ok_id, None) == {"result": "not_found"}
    assert fetch_one(db, "SELECT delivered FROM public.customer_contact_reveal WHERE id = %s", (refused,)) is None


# ---- grants ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("signature", ["public.order_contact_window(character varying)", "public.t_contact_reveal(text,bigint,text)",
                                       "public.t_contact_reveal_delivered(bigint,boolean)"])
def test_service_only_function_grants(db, signature):
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (signature,))
    for role in ("anon", "authenticated"):
        assert not fetch_one(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, signature))


def test_audit_table_is_locked(db):
    assert fetch_one(db, "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.customer_contact_reveal'::regclass") is True
    for role in ("anon", "authenticated"):
        for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not fetch_one(db, "SELECT has_table_privilege(%s, 'public.customer_contact_reveal', %s)", (role, priv))


# ---- t_receipt_snapshot facts.can_reveal_contact ----------------------------------------------------------------------


def can_reveal(db, number=ORDER, kind="delivery"):
    return fetch_one(db, "SELECT public.t_receipt_snapshot(%s, %s, %s, NULL)", (BOT, number, kind))["facts"]["can_reveal_contact"]


def test_snapshot_flag_true_for_an_open_ordelo_order_with_a_phone(db):
    place(db)
    assert can_reveal(db) is True


def test_snapshot_flag_false_for_direct_missing_phone_and_closed_window(db):
    place(db, ORDER, storefront="direct")
    assert can_reveal(db) is False
    place(db, TAKE, kind="takeaway", status="completed", closed_at="now() - interval '2 days'")
    assert can_reveal(db, TAKE, "takeaway") is False
    db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES ('WNOPHONE0002', 'Name Only')")
    place(db, "ELAS-REVL-3", key="WNOPHONE0002")
    assert can_reveal(db, "ELAS-REVL-3") is False


def test_snapshot_flag_follows_the_window_for_a_takeaway_and_keeps_other_keys(db):
    place(db, TAKE, kind="takeaway", status="completed", closed_at="now() - interval '1 hour'")
    facts = fetch_one(db, "SELECT public.t_receipt_snapshot(%s, %s, 'takeaway', NULL)", (BOT, TAKE))["facts"]
    assert facts["can_reveal_contact"] is True
    assert {"customer_owner", "customer_label", "ordelo_rider_line", "can_collect", "rider_picked_up_at", "items"} <= set(facts)
    assert facts["customer_label"] is None  # an Ordelo collection has no customer line
