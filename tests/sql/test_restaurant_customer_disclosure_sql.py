"""Restaurant customer disclosure runs as real SQL on the isolated Postgres."""

import pytest

from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")


@pytest.fixture
def disclosure_db(db):
    # Keep these stand-ins and the new functions local to each test transaction.
    db.execute("BEGIN")
    db.execute("ALTER TABLE public.food_order ADD COLUMN IF NOT EXISTS storefront text")
    db.execute("ALTER TABLE public.food_order ADD COLUMN IF NOT EXISTS kitchen_note text")
    db.execute(
        """CREATE TABLE IF NOT EXISTS public.customer_master (
            cust_id varchar(12) PRIMARY KEY,
            cust_name text,
            postcode text
        )"""
    )
    yield db
    db.execute("ROLLBACK")


def disclosure(db, order_number="DISC-1"):
    return fetch_one(
        db,
        "SELECT public.restaurant_customer_disclosure(%s::varchar)",
        (order_number,),
    )


def insert_order(
    db,
    *,
    storefront="ordelo",
    action="delivery",
    name="W-123",
    postcode="BR6 0TW",
    kitchen_note="No onions",
):
    db.execute(
        "INSERT INTO public.customer_master (cust_id, cust_name, postcode) VALUES (%s, %s, %s)",
        ("W-123", name, postcode),
    )
    db.execute(
        """INSERT INTO public.food_order
           (order_id, order_number, recipient, storefront, action, notes, kitchen_note)
           VALUES ('DISC-1', 'DISC-1', 'W-123', %s, %s, %s, %s)""",
        (storefront, action, "Kitchen and delivery instructions", kitchen_note),
    )
    if action == "delivery":
        db.execute(
            """INSERT INTO public.delivery_summary
               (order_number, customer_name, customer_address, customer_id)
               VALUES ('DISC-1', 'Existing Name', '12 Secret Street', '447700900001')"""
        )
    else:
        db.execute(
            """INSERT INTO public.takeaway_summary (order_number, customer_name, customer_id)
               VALUES ('DISC-1', 'Existing Name', '447700900001')"""
        )


def test_direct_delivery_preserves_existing_fields(disclosure_db):
    insert_order(disclosure_db, storefront="direct")
    assert disclosure(disclosure_db) == {
        "customer_owner": "restaurant",
        "customer_label": "Existing Name",
        "outward_postcode": None,
        "address": "12 Secret Street",
        "phone": "447700900001",
        "location_url_allowed": True,
        "notes": "Kitchen and delivery instructions",
        "ordelo_rider_line": False,
    }


def test_direct_delivery_uses_summary_not_action(disclosure_db):
    insert_order(disclosure_db, storefront="direct")
    disclosure_db.execute("UPDATE public.food_order SET action = 'other' WHERE order_number = 'DISC-1'")
    got = disclosure(disclosure_db)
    assert got["address"] == "12 Secret Street"
    assert got["phone"] == "447700900001"


def test_phone_like_customer_id_never_becomes_label(disclosure_db):
    insert_order(disclosure_db, name="447700900001")
    disclosure_db.execute("UPDATE public.customer_master SET cust_id = '447700900001' WHERE cust_id = 'W-123'")
    disclosure_db.execute("UPDATE public.food_order SET recipient = '447700900001' WHERE order_number = 'DISC-1'")
    assert disclosure(disclosure_db)["customer_label"] == "BR6"


def test_direct_takeaway(disclosure_db):
    insert_order(disclosure_db, storefront="direct", action="takeaway")
    got = disclosure(disclosure_db)
    assert got["customer_owner"] == "restaurant"
    assert got["customer_label"] == "Existing Name"
    assert got["address"] is None
    assert got["phone"] is None
    assert got["notes"] == "Kitchen and delivery instructions"
    assert got["location_url_allowed"] is True
    assert got["ordelo_rider_line"] is False


@pytest.mark.parametrize("storefront", ["ordelo", None, "unknown"])
def test_non_direct_delivery_is_restricted(disclosure_db, storefront):
    insert_order(disclosure_db, storefront=storefront)
    assert disclosure(disclosure_db) == {
        "customer_owner": "ordelo",
        "customer_label": "BR6",
        "outward_postcode": "BR6",
        "address": None,
        "phone": None,
        "location_url_allowed": False,
        "notes": "No onions",  # kitchen note only; delivery instructions go to the rider job card
        "ordelo_rider_line": True,
    }


def test_missing_order_fails_closed(disclosure_db):
    assert disclosure(disclosure_db, "MISSING") == {
        "customer_owner": "ordelo",
        "customer_label": None,
        "outward_postcode": None,
        "address": None,
        "phone": None,
        "location_url_allowed": False,
        "notes": None,
        "ordelo_rider_line": False,
    }


@pytest.mark.parametrize(
    "name,postcode,label",
    [
        ("W-123", "BR6 0TW", "BR6"),
        ("Alice", "br60tw", "BR6"),
        ("+44 7700 900001", "BR6 0TW", "BR6"),
        ("447700900001", "", None),
        (None, None, None),
        ("Alice", None, None),
    ],
)
def test_ordelo_identifiers(disclosure_db, name, postcode, label):
    insert_order(disclosure_db, name=name, postcode=postcode)
    assert disclosure(disclosure_db)["customer_label"] == label


@pytest.mark.parametrize("kitchen_note", [None, "No onions"])
def test_takeaway_has_no_postcode_or_rider_line(disclosure_db, kitchen_note):
    insert_order(disclosure_db, action="takeaway", kitchen_note=kitchen_note)
    got = disclosure(disclosure_db)
    assert got["customer_label"] is None  # an Ordelo collection has no customer line
    assert got["outward_postcode"] is None
    assert got["ordelo_rider_line"] is False
    assert got["notes"] == kitchen_note
    assert got["address"] is None and got["phone"] is None


@pytest.mark.parametrize(
    "postcode,expected",
    [
        ("BR6 6DN", "BR6"),
        ("BR66DN", "BR6"),
        (" br60tw ", "BR6"),
        ("", None),
        ("   ", None),
        (None, None),
        ("BR6", None),
        ("AB12", None),
        ("AB123", "AB"),
    ],
)
def test_outward_postcode(disclosure_db, postcode, expected):
    assert fetch_one(
        disclosure_db, "SELECT public.outward_postcode(%s)", (postcode,)
    ) == expected


@pytest.mark.parametrize(
    "storefront,expected",
    [("direct", True), ("ordelo", False), (None, False), ("DIRECT", False)],
)
def test_ownership(disclosure_db, storefront, expected):
    assert fetch_one(
        disclosure_db, "SELECT public.restaurant_owns_customer(%s)", (storefront,)
    ) is expected


def test_service_only_grants(disclosure_db):
    for signature in (
        "public.restaurant_owns_customer(text)",
        "public.outward_postcode(text)",
        "public.restaurant_customer_disclosure(character varying)",
    ):
        assert fetch_one(
            disclosure_db, "SELECT has_function_privilege('service_role', %s, 'EXECUTE')",
            (signature,),
        )
        for role in ("anon", "authenticated"):
            assert not fetch_one(
                disclosure_db, "SELECT has_function_privilege(%s, %s, 'EXECUTE')",
                (role, signature),
            )
