"""The restaurant-app wrappers restaurant_support_raise and restaurant_rider_instruction_save on isolated Postgres.

They share their work with the Ordelo chat's RPCs (test_ordelo_wa_support_case_sql.py, test_rider_instruction_update_sql.py cover
that part). Here: who may act on an order (brand, sender, channel, existence), every result, simultaneous raises, a case shared
by both families, repeated instructions on a WhatsApp order, the upgraded category CHECK and the grants.
"""
import threading

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

CUSTOMER = "447700900401"
STRANGER = "447700900402"
OVERWATCH = "447700900403"
BRANDS = ["ELAS", "CHKS"]
ELAS, CHKS, SFCS, WEB, PICKUP = "ELAS-RSUP-1", "CHKS-RSUP-1", "SFCS-RSUP-1", "ELAS-RSUP-2", "ELAS-RSUP-3"
BASE = "https://restaurant-support.example.test"
WRAPPERS = ["restaurant_support_raise(text[],text,text,text,text)", "restaurant_rider_instruction_save(text[],text,text,text)"]
INTERNAL = ["support_case_open(text,text,text,text)", "support_case_category_ok(text)", "rider_instruction_store(text,text)",
            "restaurant_order_owned(text[],text,text)"]


def wipe(db):
    for t in ("ordelo_wa_support_case", "rider_instruction_update", "ordelo_wa_subscription", "delivery_inflight", "delivery_dispatch",
              "delivery_summary", "food_order"):
        db.execute(f"DELETE FROM {t} WHERE order_number LIKE '%-RSUP-%'")
    db.execute("DELETE FROM restaurant_admin WHERE phone = %s", (OVERWATCH,))
    db.execute("DELETE FROM ordelo_config WHERE config_key IN ('overwatch_list', 'ORDELO_APP_URL')")
    db.execute("DELETE FROM net.http_calls WHERE url LIKE %s", (BASE + "%",))


def order(db, number, origin="whatsapp", action="delivery", notes=None, kitchen=None):
    db.execute("INSERT INTO food_order (order_id, order_number, origin_channel, recipient, action, notes, kitchen_note) "
               "VALUES (%s, %s, %s, %s, %s, %s, %s)", (number, number, origin, CUSTOMER, action, notes, kitchen))


@pytest.fixture(autouse=True)
def clean(db):
    wipe(db)
    db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('overwatch_list', %s), ('ORDELO_APP_URL', %s)", (OVERWATCH, BASE))
    db.execute("INSERT INTO restaurant_admin (phone, channels, tuid, tcid, name) VALUES (%s, '{telegram}', 9401, 9402, 'Ops')", (OVERWATCH,))
    for number in (ELAS, CHKS, SFCS):
        order(db, number)
    order(db, WEB, origin="web")
    order(db, PICKUP, action="takeaway")
    yield
    wipe(db)


def raise_(db, number=ELAS, sender=CUSTOMER, brands=BRANDS, category="refund_request", summary="wants a refund"):
    return fetch_one(db, "SELECT restaurant_support_raise(%s, %s, %s, %s, %s)", (brands, sender, number, category, summary))


def save(db, number=ELAS, sender=CUSTOMER, brands=BRANDS, text="Third floor, ring twice"):
    return fetch_one(db, "SELECT restaurant_rider_instruction_save(%s, %s, %s, %s)", (brands, sender, number, text))


def written(db):
    return db.execute("SELECT (SELECT count(*) FROM ordelo_wa_support_case WHERE order_number LIKE '%-RSUP-%'), "
                      "(SELECT count(*) FROM rider_instruction_update WHERE order_number LIKE '%-RSUP-%'), "
                      "(SELECT count(*) FROM net.http_calls WHERE url LIKE 'https://restaurant-support.%')").fetchone()


DENIED = [
    {"sender": STRANGER}, {"brands": ["CHKS"]}, {"brands": []}, {"brands": None}, {"number": SFCS}, {"number": WEB},
    {"number": "ELAS-RSUP-99"}, {"number": None}, {"number": "  "},
]


@pytest.mark.parametrize("args", DENIED, ids=str)
def test_only_the_customers_own_whatsapp_order_of_these_brands(db, args):
    assert raise_(db, **args) == {"result": "no_access"}
    assert save(db, **args) == {"result": "no_access"}
    assert written(db) == (0, 0, 0)


@pytest.mark.parametrize("args", [{"sender": None}, {"sender": " "}], ids=str)
def test_a_missing_sender_is_invalid(db, args):
    assert raise_(db, **args) == save(db, **args) == {"result": "invalid"}


def test_invalid_input(db):
    assert raise_(db, category="nonsense") == raise_(db, category=None) == {"result": "invalid"}
    assert save(db, text="  ") == save(db, text=None) == {"result": "invalid"}
    assert raise_(db, category="nonsense", sender=STRANGER) == {"result": "invalid"}  # checked before access
    assert written(db) == (0, 0, 0)


@pytest.mark.parametrize("number", [ELAS, CHKS, PICKUP])
def test_one_account_answers_for_both_brands_and_both_order_kinds(db, number):
    out = raise_(db, number=number)
    assert out["result"] == "raised"
    assert db.execute("SELECT order_number, destination, category, summary, case_key FROM ordelo_wa_support_case WHERE case_id = %s",
                      (out["case_id"],)).fetchone() == (number, CUSTOMER, "refund_request", "wants a refund", f"{number}:refund_request")


def test_brands_are_compared_in_any_case(db):
    assert raise_(db, brands=["elas"])["result"] == "raised"


def test_repeat_is_recent_then_reminded(db):
    first = raise_(db)
    again = raise_(db)
    assert again["result"] == "recent" and again["case_id"] == first["case_id"] and "raised_at" in again
    db.execute("UPDATE ordelo_wa_support_case SET raised_at = now() - interval '5 minutes', recipients_ok = 1 WHERE case_id = %s", (first["case_id"],))
    assert raise_(db)["result"] == "reminded"
    assert written(db) == (1, 0, 2)


def test_nobody_to_alert_is_unavailable_but_a_strange_order_is_still_no_access(db):
    db.execute("UPDATE restaurant_admin SET channels = '{whatsapp}' WHERE phone = %s", (OVERWATCH,))
    assert raise_(db) == {"result": "unavailable"}
    assert raise_(db, sender=STRANGER) == {"result": "no_access"}
    assert written(db) == (0, 0, 0)


def test_simultaneous_raises_open_one_case(db):
    out = []

    def go():
        with psycopg.connect(URI, autocommit=True) as conn:
            out.append(raise_(conn)["result"])
    threads = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in threads]
    [t.join(5) for t in threads]
    assert sorted(out) == ["raised"] + ["recent"] * 4 and written(db) == (1, 0, 1)


def test_refused_delivery_is_accepted_by_both_families(db):
    assert raise_(db, category="refused_delivery")["result"] == "raised"
    assert fetch_one(db, "SELECT ordelo_wa_support_raise(%s, NULL, 'refused_delivery', NULL)", (STRANGER,))["result"] == "raised"
    db.execute("DELETE FROM ordelo_wa_support_case WHERE destination = %s", (STRANGER,))


def test_a_revoked_chat_subscription_does_not_open_the_order_to_the_peer(db):
    db.execute("INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at, stopped_at) VALUES (%s, %s, now() + interval '1 hour', now())",
               (WEB, CUSTOMER))
    assert fetch_one(db, "SELECT ordelo_wa_support_raise(%s, %s, 'other', NULL)", (CUSTOMER, WEB)) == {"result": "no_access"}
    assert fetch_one(db, "SELECT rider_instruction_save(%s, %s, 'x')", (CUSTOMER, WEB)) == {"result": "no_access"}


# ---- instructions ---------------------------------------------------------------------------------------------------

def test_save_reports_the_rider_and_queues_one_post(db):
    assert save(db) == {"result": "saved", "revision": 1, "rider_assigned": False}
    did = fetch_one(db, "INSERT INTO delivery_dispatch (order_number, rider_id, status) VALUES (%s, 'R1', 'pickedup') RETURNING dispatch_id", (ELAS,))
    db.execute("INSERT INTO delivery_inflight (dispatch_id, order_number, rider_id) VALUES (%s, %s, 'R1')", (did, ELAS))
    assert save(db) == {"result": "saved", "revision": 2, "rider_assigned": True}
    assert written(db) == (0, 2, 2)


def test_save_refusals(db):
    assert save(db, number=PICKUP) == {"result": "not_delivery"}
    db.execute("INSERT INTO delivery_summary (order_number, status) VALUES (%s, 'failed')", (ELAS,))
    assert save(db) == {"result": "too_late"}
    db.execute("UPDATE food_order SET notes = 'nuts allergy' WHERE order_number = %s", (CHKS,))
    assert save(db, number=CHKS) == {"result": "unclear"}  # free-text notes with no separate kitchen note: a person sorts it out
    db.execute("UPDATE food_order SET kitchen_note = 'nuts allergy' WHERE order_number = %s", (CHKS,))
    assert save(db, number=CHKS)["result"] == "saved"


def apply(db, revision, notes, kitchen=None):
    return fetch_one(db, "SELECT rider_instruction_apply(%s, %s, %s, %s)", (ELAS, revision, notes, kitchen))["result"]


def test_a_customer_can_correct_the_instruction_on_a_whatsapp_order(db):
    """After the first one is applied the notes are ours, so the second is not an unreadable old note."""
    save(db, text="Third floor")
    assert apply(db, 1, "Third floor") == "applied"
    assert save(db, text="Sorry, fourth floor") == {"result": "saved", "revision": 2, "rider_assigned": False}
    assert apply(db, 2, "Fourth floor") == "applied"


def test_a_late_background_run_cannot_change_the_notes_of_a_failed_order(db):
    save(db)
    did = fetch_one(db, "INSERT INTO delivery_dispatch (order_number, rider_id, status) VALUES (%s, 'R1', 'failed') RETURNING dispatch_id", (ELAS,))
    assert did and apply(db, 1, "x") == "too_late"
    assert fetch_one(db, "SELECT notes FROM food_order WHERE order_number = %s", (ELAS,)) is None


# ---- grants and upgrade -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sig", WRAPPERS + INTERNAL)
def test_grants(db, sig):
    for role in ("anon", "authenticated", "public"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, f"public.{sig}")) is False, role
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s::regprocedure, 'EXECUTE')", (f"public.{sig}",)) is (sig in WRAPPERS)


def test_both_wrappers_work_for_the_service_role_only(db):
    with db.transaction(force_rollback=True):
        db.execute("SET LOCAL ROLE service_role")
        assert raise_(db)["result"] == "raised" and save(db)["result"] == "saved"
    for call in (raise_, save):
        with db.transaction(force_rollback=True):
            db.execute("SET LOCAL ROLE anon")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                call(db)


def test_the_category_check_is_widened_on_an_installed_table(db):
    """The live table has the old CHECK; applying the file again must replace it, and keep old rows."""
    from tests.sql.conftest import sql_path
    with db.transaction(force_rollback=True):
        db.execute("ALTER TABLE ordelo_wa_support_case DROP CONSTRAINT ordelo_wa_support_case_category_check")
        db.execute("ALTER TABLE ordelo_wa_support_case ADD CONSTRAINT ordelo_wa_support_case_category_check CHECK (category IN ('late_delivery', 'refund_request'))")
        old = raise_(db)
        db.execute(sql_path("ordelo_wa_support_case.sql").read_text())
        assert raise_(db, category="refused_delivery")["result"] == "raised"
        assert raise_(db)["case_id"] == old["case_id"]
        assert fetch_one(db, "SELECT count(*) FROM pg_constraint WHERE conrelid = 'ordelo_wa_support_case'::regclass AND conname LIKE '%%category%%'") == 1
