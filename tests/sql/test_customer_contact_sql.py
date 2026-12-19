"""ordering/customer_contact.sql on isolated Postgres: the contact projection, the rider's assignment-checked lookup, and
the W-id placeholder that init_delivery() / init_takeaway() put in the summaries (plans/web-customer-contact §2.1, §3.1)."""

import pytest

from .conftest import fetch_one, migration_sql

pytestmark = pytest.mark.usefixtures("sql_env")

SYNTH = "Zyxwv Syntheticname"  # appears nowhere but the protected customer row
WEB, WEB_NAMEONLY, WEB_PHONENAME, WEB_KEYNAME = "WAAAAAAAAAAA", "WBBBBBBBBBBB", "WCCCCCCCCCCC", "WDDDDDDDDDDD"
WA_DIGITS, WA_BSUID, WA_DIGIT_WEB = "447700900001", "BSUID.abc123", "447700900003"


def contact(db, order):
    return fetch_one(db, "SELECT public.order_customer_contact(%s::varchar)", (order,))


def order(db, number, key, channel="web", storefront="ordelo"):
    db.execute("INSERT INTO public.food_order (order_id, order_number, recipient, origin_channel, storefront) VALUES (%s, %s, %s, %s, %s)",
               (number, number, key, channel, storefront))
    return number


@pytest.fixture
def tx(db):
    with db.transaction(force_rollback=True):
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name, cust_phone, postcode) VALUES (%s, %s, '447700900123', 'BR6 6DN')", (WEB, SYNTH))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES (%s, 'Alice')", (WA_DIGITS,))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES (%s, 'Name Only')", (WEB_NAMEONLY,))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name, cust_phone) VALUES (%s, '+44 7700 900123', '447700900124')", (WEB_PHONENAME,))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES (%s, %s)", (WEB_KEYNAME, WEB_KEYNAME))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES (%s, 'Bsuid User')", (WA_BSUID,))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name) VALUES (%s, 'Digit Key On Web')", (WA_DIGIT_WEB,))
        yield db


# ---- order_customer_contact ----------------------------------------------------------------------------------------


def test_web_order_with_checkout_contact(tx):
    order(tx, "CCST-1", WEB)
    assert contact(tx, "CCST-1") == {"result": "ok", "name": SYNTH, "phone": "447700900123", "phone_source": "checkout"}


def test_web_order_without_a_phone_is_no_contact_even_with_a_name(tx):
    order(tx, "CCST-2", WEB_NAMEONLY)
    assert contact(tx, "CCST-2") == {"result": "no_contact", "name": None, "phone": None, "phone_source": None}


def test_whatsapp_digit_key_is_the_transitional_phone(tx):
    order(tx, "CCST-3", WA_DIGITS, channel="whatsapp", storefront="direct")
    assert contact(tx, "CCST-3") == {"result": "ok", "name": "Alice", "phone": WA_DIGITS, "phone_source": "whatsapp_number"}


def test_digit_key_on_a_web_origin_order_is_not_a_phone(tx):
    order(tx, "CCST-4", WA_DIGIT_WEB, channel="web")
    assert contact(tx, "CCST-4")["result"] == "no_contact"


def test_bsuid_shaped_key_yields_no_phone(tx):
    order(tx, "CCST-5", WA_BSUID, channel="whatsapp")
    assert contact(tx, "CCST-5")["result"] == "no_contact"


def test_wid_key_on_a_whatsapp_origin_order_yields_no_phone(tx):
    order(tx, "CCST-6", WEB_NAMEONLY, channel="whatsapp")
    assert contact(tx, "CCST-6")["result"] == "no_contact"


def test_phone_like_name_is_not_a_name(tx):
    order(tx, "CCST-7", WEB_PHONENAME)
    assert contact(tx, "CCST-7") == {"result": "ok", "name": None, "phone": "447700900124", "phone_source": "checkout"}


def test_name_equal_to_the_key_is_not_a_name(tx):
    tx.execute("UPDATE public.customer_master SET cust_phone = '447700900125' WHERE cust_id = %s", (WEB_KEYNAME,))
    order(tx, "CCST-8", WEB_KEYNAME)
    assert contact(tx, "CCST-8")["name"] is None and contact(tx, "CCST-8")["phone"] == "447700900125"


def test_missing_order_and_missing_customer_row(tx):
    assert contact(tx, "NOPE-1") == {"result": "not_found", "name": None, "phone": None, "phone_source": None}
    order(tx, "CCST-9", "W0000000NONE", channel="web")  # no customer_master row at all
    assert contact(tx, "CCST-9")["result"] == "no_contact"


@pytest.mark.parametrize("name,key,expected", [("  Ann ", "X", "Ann"), ("X", "X", None), ("+44 7700 900123", "X", None),
                                                ("07700 900123", "X", None), (None, "X", None), ("   ", "X", None), ("Ann", None, "Ann")])
def test_customer_display_name(tx, name, key, expected):
    assert fetch_one(tx, "SELECT public.customer_display_name(%s, %s)", (name, key)) == expected


# ---- rider_customer_contact ----------------------------------------------------------------------------------------


def dispatch(db, number, rider, status):
    return fetch_one(db, "INSERT INTO public.delivery_dispatch (order_number, rider_id, status) VALUES (%s, %s, %s) RETURNING dispatch_id", (number, rider, status))


def rider_contact(db, did, rider):
    return fetch_one(db, "SELECT public.rider_customer_contact(%s::bigint, %s)", (did, rider))


@pytest.mark.parametrize("status,result", [("assigned", "ok"), ("pickedup", "ok"), ("accepted", "not_assigned"), ("missed", "not_assigned"),
                                           ("declined", "not_assigned"), ("unassigned", "not_assigned"), ("timedout", "not_assigned"), ("completed", "not_assigned")])
def test_rider_assignment_matrix(tx, status, result):
    order(tx, "CCST-R1", WEB)
    did = dispatch(tx, "CCST-R1", "RIDER1", status)
    got = rider_contact(tx, did, "RIDER1")
    assert got["result"] == result
    if result == "ok":
        assert got == {"result": "ok", "order_number": "CCST-R1", "name": SYNTH, "phone": "447700900123", "phone_source": "checkout"}
    else:
        assert got["phone"] is None and got["name"] is None and got["order_number"] is None


def test_a_losing_rider_and_a_reassigned_rider_get_nothing(tx):
    order(tx, "CCST-R2", WEB)
    winner = dispatch(tx, "CCST-R2", "RIDER1", "assigned")
    loser = dispatch(tx, "CCST-R2", "RIDER2", "missed")
    assert rider_contact(tx, loser, "RIDER2")["result"] == "not_assigned"
    assert rider_contact(tx, winner, "RIDER2")["result"] == "not_assigned"  # someone else's dispatch
    assert rider_contact(tx, winner, None)["result"] == "not_assigned"
    assert rider_contact(tx, winner, "RIDER1")["result"] == "ok"
    # reassignment: RIDER1 cancels before pickup (dispatch declined), RIDER3 takes the redispatch
    tx.execute("UPDATE public.delivery_dispatch SET status = 'declined' WHERE dispatch_id = %s", (winner,))
    redispatch = dispatch(tx, "CCST-R2", "RIDER3", "assigned")
    assert rider_contact(tx, winner, "RIDER1")["result"] == "not_assigned"  # a queued request from the old rider
    assert rider_contact(tx, redispatch, "RIDER3")["result"] == "ok"


def test_cancelled_dispatch_row_is_not_found_and_unknown_dispatch_too(tx):
    order(tx, "CCST-R3", WEB)
    did = dispatch(tx, "CCST-R3", "RIDER1", "assigned")
    tx.execute("DELETE FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,))  # cancel before pickup removes the row
    assert rider_contact(tx, did, "RIDER1")["result"] == "not_found"
    assert rider_contact(tx, 987654321, "RIDER1")["result"] == "not_found"


def test_assigned_rider_but_no_phone_is_no_contact_with_the_order(tx):
    order(tx, "CCST-R4", WEB_NAMEONLY)
    got = rider_contact(tx, dispatch(tx, "CCST-R4", "RIDER1", "assigned"), "RIDER1")
    assert got == {"result": "no_contact", "order_number": "CCST-R4", "name": None, "phone": None, "phone_source": None}


def test_whatsapp_order_rider_gets_the_transitional_number(tx):
    order(tx, "CCST-R5", WA_DIGITS, channel="whatsapp", storefront="direct")
    got = rider_contact(tx, dispatch(tx, "CCST-R5", "RIDER1", "pickedup"), "RIDER1")
    assert got["phone"] == WA_DIGITS and got["phone_source"] == "whatsapp_number"


# ---- grants ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("signature", ["public.customer_display_name(text,text)", "public.order_customer_contact(character varying)",
                                       "public.rider_customer_contact(bigint,text)"])
def test_service_only_grants(db, signature):
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')", (signature,))
    for role in ("anon", "authenticated"):
        assert not fetch_one(db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, signature))


# ---- the summaries keep the W-id placeholder ------------------------------------------------------------------------


@pytest.fixture
def init_tx(db):
    """init_delivery / init_takeaway loaded into a rolled-back transaction (the stand-in tables need the real columns first)."""
    with db.transaction(force_rollback=True):
        db.execute("""ALTER TABLE public.delivery_summary
            ADD COLUMN IF NOT EXISTS rest_lon double precision, ADD COLUMN IF NOT EXISTS rest_lat double precision,
            ADD COLUMN IF NOT EXISTS town varchar(255), ADD COLUMN IF NOT EXISTS customer_lon double precision,
            ADD COLUMN IF NOT EXISTS customer_lat double precision, ADD COLUMN IF NOT EXISTS rest_prep_time_minutes integer,
            ADD COLUMN IF NOT EXISTS restaurant_msg_id varchar(255), ADD COLUMN IF NOT EXISTS rider_msg_id varchar(255),
            ADD COLUMN IF NOT EXISTS customer_msg_id varchar(255), ADD COLUMN IF NOT EXISTS dt date NOT NULL DEFAULT CURRENT_DATE""")
        db.execute("""ALTER TABLE public.takeaway_summary
            ADD COLUMN IF NOT EXISTS rest_address text, ADD COLUMN IF NOT EXISTS town varchar(255),
            ADD COLUMN IF NOT EXISTS rest_prep_time_minutes integer, ADD COLUMN IF NOT EXISTS restaurant_msg_id varchar(255),
            ADD COLUMN IF NOT EXISTS customer_msg_id varchar(255), ADD COLUMN IF NOT EXISTS dt date NOT NULL DEFAULT CURRENT_DATE""")
        db.execute("ALTER TABLE public.delivery_summary ALTER COLUMN rest_confirmation_method TYPE varchar")
        db.execute("ALTER TABLE public.takeaway_summary ALTER COLUMN rest_confirmation_method TYPE varchar")
        db.execute("""ALTER TABLE public.restaurant_master
            ADD COLUMN IF NOT EXISTS rest_id varchar(12), ADD COLUMN IF NOT EXISTS lon double precision, ADD COLUMN IF NOT EXISTS lat double precision,
            ADD COLUMN IF NOT EXISTS house_number text, ADD COLUMN IF NOT EXISTS building_name text, ADD COLUMN IF NOT EXISTS street_name text,
            ADD COLUMN IF NOT EXISTS postcode text""")
        db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('CONFIRMATION_CODE_SALT', '150') ON CONFLICT (config_key) DO UPDATE SET config_value = '150'")
        db.execute("INSERT INTO public.restaurant_master (rest_ref, rest_name, rest_id) VALUES ('WCCT', 'Wcc Test Kitchen', 'WCCT1') ON CONFLICT (rest_ref) DO NOTHING")
        for name in ("init_delivery.sql", "init_takeaway.sql"):
            db.execute(migration_sql(name))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name, cust_phone, street_name, postcode, lon, lat) VALUES ('W7K2M9QX4TPA', %s, '447700900123', '1 High St', 'BR6 6DN', 0, 51)", (SYNTH,))
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name, street_name, postcode, lon, lat) VALUES ('447700900001', 'Alice Direct', '2 High St', 'BR6 6DN', 0, 51)")
        yield db


def test_web_key_summaries_hold_the_key_never_the_name(init_tx):
    d = init_tx.execute("SELECT customer_id, customer_name FROM public.init_delivery('W7K2M9QX4TPA', 'WCCT-D1')").fetchone()
    t = init_tx.execute("SELECT customer_id, customer_name FROM public.init_takeaway('W7K2M9QX4TPA', 'WCCT-T1')").fetchone()
    assert d == ("W7K2M9QX4TPA", "W7K2M9QX4TPA") and t == ("W7K2M9QX4TPA", "W7K2M9QX4TPA")
    assert fetch_one(init_tx, "SELECT count(*) FROM public.delivery_summary WHERE to_jsonb(delivery_summary)::text ILIKE %s", (f"%{SYNTH}%",)) == 0
    assert fetch_one(init_tx, "SELECT count(*) FROM public.takeaway_summary WHERE to_jsonb(takeaway_summary)::text ILIKE %s", (f"%{SYNTH}%",)) == 0


def test_direct_whatsapp_summaries_keep_the_profile_name(init_tx):
    assert init_tx.execute("SELECT customer_name FROM public.init_delivery('447700900001', 'WCCT-D2')").fetchone()[0] == "Alice Direct"
    assert init_tx.execute("SELECT customer_name FROM public.init_takeaway('447700900001', 'WCCT-T2')").fetchone()[0] == "Alice Direct"
