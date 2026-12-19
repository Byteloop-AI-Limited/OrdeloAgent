"""Stage 3 offer payloads carry customer_postcode beside customer_name (plans/web-customer-contact §3.1, ADR 0025 D14):
the statement trigger of dispatch/delivery_dispatch.sql (WhatsApp and first Telegram offers) and
rider_offer_reminder_snapshot() in dispatch/rider_offer_alert.sql (reminders)."""

import json

import pytest

from .conftest import fetch_one, sql_path

pytestmark = pytest.mark.usefixtures("sql_env")

CUST = "WOFFER000001"
ORDER = "STRK-OFFR-1"


def whook_function_sql() -> str:
    text = sql_path("delivery_dispatch.sql").read_text()
    start = text.index("CREATE OR REPLACE FUNCTION public.delivery_dispatch_whook_statement")
    return text[start:text.index("LANGUAGE plpgsql;", start) + len("LANGUAGE plpgsql;")]


@pytest.fixture
def offer_tx(db):
    """The statement trigger function (not installed by sql_env) plus the summary columns the stand-in table lacks, rolled back."""
    with db.transaction(force_rollback=True):
        db.execute("""ALTER TABLE public.delivery_summary
            ADD COLUMN IF NOT EXISTS rest_lon double precision, ADD COLUMN IF NOT EXISTS rest_lat double precision,
            ADD COLUMN IF NOT EXISTS town varchar(255), ADD COLUMN IF NOT EXISTS customer_lon double precision,
            ADD COLUMN IF NOT EXISTS customer_lat double precision""")
        db.execute("TRUNCATE public.delivery_dispatch, public.delivery_summary, public.delivery_detail, public.http_calls CASCADE")
        db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('ORDELO_APP_URL', 'https://example.test') "
                   "ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value")
        db.execute("INSERT INTO public.customer_master (cust_id, cust_name, postcode) VALUES (%s, 'Offer Person', 'BR6 6DN') "
                   "ON CONFLICT (cust_id) DO UPDATE SET postcode = 'BR6 6DN'", (CUST,))
        db.execute("INSERT INTO public.delivery_summary (order_number, customer_id, customer_name, customer_address, customer_lon, customer_lat, rest_lon, rest_lat, town) "
                   "VALUES (%s, %s, %s, '1 Waring Drive, Orpington', 0, 51, 0, 51, 'Orpington')", (ORDER, CUST, CUST))
        db.execute("INSERT INTO public.delivery_detail (order_number, customer_id, vehicle_type, town, rider_payout, distance, status) "
                   "VALUES (%s, %s, 'bike', 'Orpington', 3.25, 1.5, 'unassigned')", (ORDER, CUST))
        db.execute(whook_function_sql())
        db.execute("DROP TRIGGER IF EXISTS test_offer_whook ON public.delivery_dispatch")
        db.execute("CREATE TRIGGER test_offer_whook AFTER INSERT ON public.delivery_dispatch REFERENCING NEW TABLE AS new_rows "
                   "FOR EACH STATEMENT EXECUTE FUNCTION public.delivery_dispatch_whook_statement()")
        yield db


def test_first_offer_payload_has_postcode_and_keeps_the_name(offer_tx):
    offer_tx.execute("INSERT INTO public.delivery_dispatch (order_number, rider_id, status, rider_payout, vehicle_type, distance) "
                     "VALUES (%s, 'RIDER1', 'unassigned', 3.25, 'bike', 1.5)", (ORDER,))
    body = json.loads(fetch_one(offer_tx, "SELECT body FROM public.http_calls ORDER BY id DESC LIMIT 1"))
    item = body["bulk_dispatch"][0]
    assert item["customer_postcode"] == "BR6 6DN"
    assert item["customer_name"] == CUST and item["customer_address"] == "1 Waring Drive, Orpington"  # existing keys unchanged
    assert {"dispatch_id", "order_number", "rider_id", "rider_payout", "vehicle_type", "distance", "pickup_time", "rest_id", "rest_name",
            "rest_lon", "rest_lat", "rest_address", "town", "customer_id", "customer_lon", "customer_lat"} <= set(item)


def test_first_offer_payload_postcode_is_null_without_a_customer_row(offer_tx):
    offer_tx.execute("UPDATE public.delivery_summary SET customer_id = 'W0000000NONE' WHERE order_number = %s", (ORDER,))
    offer_tx.execute("INSERT INTO public.delivery_dispatch (order_number, rider_id, status, rider_payout, vehicle_type, distance) "
                     "VALUES (%s, 'RIDER1', 'unassigned', 3.25, 'bike', 1.5)", (ORDER,))
    item = json.loads(fetch_one(offer_tx, "SELECT body FROM public.http_calls ORDER BY id DESC LIMIT 1"))["bulk_dispatch"][0]
    assert item["customer_postcode"] is None and item["customer_name"] == CUST


def test_reminder_snapshot_offer_has_postcode_and_keeps_the_name(offer_tx):
    did = fetch_one(offer_tx, "INSERT INTO public.delivery_dispatch (order_number, rider_id, status, rider_payout, vehicle_type, distance) "
                              "VALUES (%s, 'RIDER1', 'unassigned', 3.25, 'bike', 1.5) RETURNING dispatch_id", (ORDER,))
    offer = fetch_one(offer_tx, "SELECT public.rider_offer_reminder_snapshot(%s)", (did,))["offer"]
    assert offer["customer_postcode"] == "BR6 6DN" and offer["customer_name"] == CUST
    assert {"dispatch_id", "order_number", "rider_id", "rider_payout", "vehicle_type", "distance", "pickup_time", "rest_name",
            "rest_address", "customer_name", "customer_address", "customer_postcode"} == set(offer)


def test_both_producers_share_the_same_offer_keys(offer_tx):
    did = fetch_one(offer_tx, "INSERT INTO public.delivery_dispatch (order_number, rider_id, status, rider_payout, vehicle_type, distance) "
                              "VALUES (%s, 'RIDER1', 'unassigned', 3.25, 'bike', 1.5) RETURNING dispatch_id", (ORDER,))
    first = json.loads(fetch_one(offer_tx, "SELECT body FROM public.http_calls ORDER BY id DESC LIMIT 1"))["bulk_dispatch"][0]
    reminder = fetch_one(offer_tx, "SELECT public.rider_offer_reminder_snapshot(%s)", (did,))["offer"]
    assert set(reminder) <= set(first)  # the reminder is a subset of the first offer's keys, and both have the postcode
    assert first["customer_postcode"] == reminder["customer_postcode"]
