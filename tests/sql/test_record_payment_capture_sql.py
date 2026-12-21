"""payment/record_payment_capture.sql on isolated Postgres: every result, once-only writes, the customer event in the same
transaction, the state the ledger reports, and the grants."""
import threading

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

ORDER, OID = "ELAS-RCAP-1", "OID-RCAP-1"
SIGS = ["record_payment_capture(text,text,text,jsonb)", "payment_capture_state(text)"]


@pytest.fixture(autouse=True)
def clean(db):
    db.execute("DELETE FROM food_order WHERE order_id = %s", (OID,))
    db.execute("INSERT INTO food_order (order_id, order_number, payment_status) VALUES (%s, %s, 'requires_capture')", (OID, ORDER))
    yield
    db.execute("DELETE FROM food_order WHERE order_id = %s", (OID,))


def rec(db, kind, key="op1", order=ORDER, payload='{"test": true}'):
    return fetch_one(db, "SELECT record_payment_capture(%s, %s, %s, %s::jsonb)", (order, kind, key, payload))["result"]


def state(db, order=ORDER):
    return fetch_one(db, "SELECT payment_capture_state(%s)", (order,))


def events(db):
    return db.execute("SELECT event_key, event_type, data->>'webhook_type' FROM order_customer_event WHERE order_number = %s", (ORDER,)).fetchall()


def test_request_then_success_is_recorded_once_and_tells_the_order_page(db):
    assert state(db) == {"result": "none"}
    assert rec(db, "capture_requested") == "recorded" and rec(db, "capture_requested") == "duplicate"
    got = state(db)
    assert got["result"] == "requested" and got["requested_at"] and events(db) == []
    assert rec(db, "capture_succeeded") == "recorded" and rec(db, "capture_succeeded") == "duplicate"
    assert state(db) == {"result": "succeeded"}
    assert events(db) == [("payment_captured", "payment_captured", "web-payment-captured")]
    assert fetch_one(db, "SELECT order_progress(%s)->'payment'", (ORDER,)) == {"state": "captured", "captured": True}
    assert db.execute("SELECT provider_event_id, payload FROM payment_event WHERE order_id = %s ORDER BY id", (OID,)).fetchall() == [
        (f"ordelo:capture_requested:{OID}:op1", {"test": True}), (f"ordelo:capture_succeeded:{OID}:op1", {"test": True})]
    assert fetch_one(db, "SELECT payment_status FROM food_order WHERE order_id = %s", (OID,)) == "requires_capture"  # ADR 0002


def test_a_failure_is_followed_by_the_next_operation(db):
    rec(db, "capture_requested")
    assert rec(db, "capture_failed") == "recorded" and state(db) == {"result": "failed"} and events(db) == []
    rec(db, "capture_requested", "op2")
    assert state(db)["result"] == "requested"
    rec(db, "capture_succeeded", "op2")
    rec(db, "capture_failed", "op3")
    assert state(db) == {"result": "succeeded"}  # a charge that went through is never un-known


def test_a_second_operation_does_not_repeat_the_customer_event(db):
    rec(db, "capture_succeeded", "op1")
    assert rec(db, "capture_succeeded", "op2") == "recorded" and len(events(db)) == 1


@pytest.mark.parametrize("kind, key", [("refund_succeeded", "op1"), (None, "op1"), ("capture_requested", " "), ("capture_requested", None)])
def test_invalid(db, kind, key):
    assert rec(db, kind, key) == "invalid" and state(db) == {"result": "none"}


def test_unknown_order(db):
    assert rec(db, "capture_requested", order="ELAS-RCAP-9") == "unknown_order" and state(db, "ELAS-RCAP-9") == {"result": "none"}


def test_the_event_and_the_ledger_row_roll_back_together(db):
    with db.transaction(force_rollback=True):
        rec(db, "capture_succeeded")
    assert state(db) == {"result": "none"} and events(db) == []


def test_simultaneous_requests_get_one_recorded(db):
    out = []

    def go():
        with psycopg.connect(URI, autocommit=True) as conn:
            out.append(rec(conn, "capture_requested"))
    threads = [threading.Thread(target=go) for _ in range(5)]
    [t.start() for t in threads]
    [t.join(5) for t in threads]
    assert sorted(out) == ["duplicate"] * 4 + ["recorded"]


@pytest.mark.parametrize("sig", SIGS)
def test_grants(db, sig):
    for role in ("anon", "authenticated", "public"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, f"public.{sig}")) is False, role
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s::regprocedure, 'EXECUTE')", (f"public.{sig}",)) is True
