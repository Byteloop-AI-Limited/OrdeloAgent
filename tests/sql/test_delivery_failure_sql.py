"""dispatch/delivery_failure.sql and the guarded dispatch_complete_func on isolated Postgres.

Covers every result of delivery_record_failed and dispatch_complete_func, both orders of the completion / failure race in two
sessions, what one record writes (and that a refusal writes nothing), the web case, the follow-up steps, the at-most-once
notice claims, the alerts, the readers of the new 'failed' status, and the grants. tests/sql/minimal_schema.sql has the old
status CHECKs, so migrations/2026-12-delivery-failed-status.sql is tested as an upgrade.
"""
import threading
import time

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one, sql_path

pytestmark = pytest.mark.usefixtures("sql_env")

ORDER = "ELAS-DFAIL-1"
CUSTOMER = "447700900301"
RPCS = ["delivery_failure_get(text)", "delivery_failure_pending(integer)", "delivery_failure_mark(text,text)",
        "delivery_failure_claim_notice(text,text)", "delivery_failure_finish_notice(text,text,boolean)", "delivery_failure_claim_alerts()"]
OWNER_ONLY = ["delivery_record_failed(text,bigint,text,text)", "delivery_failure_row(delivery_failure)"]


def wipe(db):
    db.execute("DELETE FROM delivery_dispatch WHERE order_number LIKE 'ELAS-DFAIL-%'")  # cascades to alerts and failures
    for t in ("delivery_inflight", "delivery_detail", "delivery_summary", "food_order"):
        db.execute(f"DELETE FROM {t} WHERE order_number LIKE 'ELAS-DFAIL-%'")
    db.execute("DELETE FROM ordelo_config WHERE config_key = 'DELIVERY_FAILED_ENABLED'")


def enable(db, value="true"):
    db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('DELIVERY_FAILED_ENABLED', %s) "
               "ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value", (value,))


def job(db, status="pickedup", order=ORDER, origin="whatsapp"):
    db.execute("INSERT INTO food_order (order_id, order_number, origin_channel, recipient) VALUES (%s, %s, %s, %s)",
               (order, order, origin, CUSTOMER))
    db.execute("INSERT INTO delivery_summary (order_number, customer_id, status, restaurant_confirmation_status) "
               "VALUES (%s, %s, 'assigned', 'restaurant_accept')", (order, CUSTOMER))
    did = fetch_one(db, "INSERT INTO delivery_dispatch (order_number, rider_id, status, thread_id) VALUES (%s, 'R1', %s, 'ORDELO-t') "
                        "RETURNING dispatch_id", (order, status))
    db.execute("INSERT INTO delivery_detail (order_number, customer_id, vehicle_type, town, rider_payout, distance, status, dispatch_id) "
               "VALUES (%s, %s, 'bike', 'Testville', 3, 1, 'assigned', %s)", (order, CUSTOMER, did))
    db.execute("INSERT INTO delivery_inflight (dispatch_id, order_number, rider_id) VALUES (%s, %s, 'R1')", (did, order))
    db.execute("INSERT INTO rider_pickup_alert (dispatch_id, phase, audience, offset_minutes, order_number, rider_id, status, due_dtts) "
               "VALUES (%s, 'picked_up', 'ops', 30, %s, 'R1', 'pending', now()), (%s, 'picked_up', 'rider', 10, %s, 'R1', 'sent', now())",
               (did, order, did, order))
    return did


@pytest.fixture(autouse=True)
def clean(db):
    wipe(db)
    enable(db)
    yield
    wipe(db)


def record(db, did, order=ORDER, reason="refused_by_customer", operator="ops"):
    return fetch_one(db, "SELECT delivery_record_failed(%s, %s, %s, %s)", (order, did, reason, operator))


def complete(db, did):
    return fetch_one(db, "SELECT dispatch_complete_func(%s)", (did,))


def rpc(db, name, *args):
    return fetch_one(db, f"SELECT delivery_failure_{name}({', '.join(['%s'] * len(args))})", args)


def state(db, did, order=ORDER):
    return db.execute(
        "SELECT (SELECT status FROM delivery_dispatch WHERE dispatch_id = %(d)s), (SELECT status FROM delivery_detail WHERE dispatch_id = %(d)s), "
        "(SELECT status FROM delivery_summary WHERE order_number = %(o)s), (SELECT count(*) FROM delivery_inflight WHERE order_number = %(o)s), "
        "(SELECT array_agg(status ORDER BY offset_minutes) FROM rider_pickup_alert WHERE dispatch_id = %(d)s)", {"d": did, "o": order}).fetchone()


UNTOUCHED = ("pickedup", "assigned", "assigned", 1, ["sent", "pending"])


# ---- recording ---------------------------------------------------------------------------------------------------

def test_record_moves_every_row_and_writes_one_event_and_one_work_item(db):
    did = job(db)
    key = f"delivery_failed:{did}"
    assert record(db, did) == {"result": "recorded", "event_key": key}
    assert state(db, did) == ("failed", "failed", "failed", 0, ["sent", "superseded"])
    [(event_type, data)] = db.execute("SELECT event_type, data FROM order_customer_event WHERE order_number = %s AND event_key = %s", (ORDER, key)).fetchall()
    assert event_type == "delivery_failed"
    assert data == {"webhook_type": "delivery-failed-recorded", "payload": {"dispatch_id": did}, "body_json": f'{{"dispatch_id": {did}}}',
                    "path_suffix": "", "follow_redirects": False}
    got = rpc(db, "get", ORDER)
    assert got["result"] == "found" and got["event_key"] == key and got["dispatch_id"] == did and got["customer_id"] == CUSTOMER
    assert got["web"] is False and got["customer_notice_status"] == got["rider_notice_status"] == "pending"
    assert got["customer_released_at"] is None and got["rider_closed_at"] is None
    assert "operator" not in got and fetch_one(db, "SELECT operator FROM delivery_failure WHERE order_number = %s", (ORDER,)) == "ops"


def test_the_customer_event_key_has_no_app_route(db):
    """A mapped key would make the notifier POST the failure a second time by itself."""
    from config.params import WEBHOOK_PATHS
    assert "delivery-failed-recorded" not in WEBHOOK_PATHS


def test_a_second_record_returns_the_first_and_writes_nothing(db):
    did = job(db)
    first = record(db, did)
    assert record(db, did, operator="someone else") == {**first, "result": "already_failed"}
    assert fetch_one(db, "SELECT count(*) FROM order_customer_event WHERE order_number = %s", (ORDER,)) == 1
    assert fetch_one(db, "SELECT operator FROM delivery_failure WHERE order_number = %s", (ORDER,)) == "ops"


@pytest.mark.parametrize("args", [{"reason": "rider_exit"}, {"reason": None}, {"operator": "  "}, {"operator": None},
                                  {"order": "ELAS-DFAIL-2"}, {"order": None}])
def test_invalid_arguments_write_nothing(db, args):
    did = job(db)
    assert record(db, did, **args) == {"result": "invalid"}
    assert record(db, did + 100000) == record(db, None) == {"result": "invalid"}
    assert state(db, did) == UNTOUCHED and rpc(db, "get", ORDER) == {"result": "not_found"}


@pytest.mark.parametrize("status", ["unassigned", "accepted", "assigned", "declined", "missed", "timedout"])
def test_only_a_collected_order_can_fail(db, status):
    did = job(db, status=status)
    assert record(db, did) == {"result": "not_picked_up"}
    assert state(db, did)[0] == status and rpc(db, "get", ORDER) == {"result": "not_found"}


@pytest.mark.parametrize("value", [None, "false", "", "1"])
def test_recording_is_off_unless_the_switch_is_true(db, value):
    db.execute("DELETE FROM ordelo_config WHERE config_key = 'DELIVERY_FAILED_ENABLED'")
    if value is not None:
        enable(db, value)
    did = job(db)
    assert record(db, did) == {"result": "disabled"}
    assert state(db, did) == UNTOUCHED
    enable(db)
    assert record(db, did)["result"] == "recorded"


def test_a_web_order_has_no_restaurant_app_steps(db):
    did = job(db, origin="web")
    record(db, did)
    got = rpc(db, "get", ORDER)
    assert got["web"] is True and got["customer_notice_status"] == "not_applicable"
    assert rpc(db, "claim_notice", got["event_key"], "customer") == {"result": "already_claimed"}
    assert [r["event_key"] for r in rpc(db, "pending")] == [got["event_key"]]  # the rider side is still open
    rpc(db, "mark", got["event_key"], "rider_closed")
    assert rpc(db, "pending") == []


# ---- completion and the race ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["pickedup", "assigned"])
def test_complete_once(db, status):
    did = job(db, status=status)
    assert complete(db, did) == "completed"
    assert state(db, did)[:4] == ("completed", "completed", "completed", 0)
    assert complete(db, did) == "already_completed"
    assert record(db, did) == {"result": "already_completed"}
    assert state(db, did)[:3] == ("completed",) * 3


def test_complete_never_overwrites_a_failure(db):
    did = job(db)
    record(db, did)
    assert complete(db, did) == "already_failed"
    assert state(db, did)[:3] == ("failed",) * 3


@pytest.mark.parametrize("status", ["unassigned", "declined", "timedout", "missed", "accepted"])
def test_complete_refuses_a_job_nobody_is_doing(db, status):
    did = job(db, status=status)
    assert complete(db, did) == "not_active" and state(db, did)[0] == status
    assert complete(db, did + 100000) == complete(db, None) == "not_active"


@pytest.mark.parametrize("first, second, expected, final", [
    ("SELECT delivery_record_failed(%s, %s, 'refused_by_customer', 'ops')", "complete", "already_failed", "failed"),
    ("SELECT %s::text, dispatch_complete_func(%s)", "record", {"result": "already_completed"}, "completed"),
])
def test_two_sessions_race_and_the_first_commit_wins(db, first, second, expected, final):
    did = job(db)
    out = {}

    def late():
        with psycopg.connect(URI, autocommit=True) as conn:
            out["result"] = complete(conn, did) if second == "complete" else record(conn, did)

    with psycopg.connect(URI) as conn:
        conn.execute(first, (ORDER, did))
        t = threading.Thread(target=late)
        t.start()
        time.sleep(0.4)
        assert "result" not in out  # waiting on the dispatch row
        conn.commit()
        t.join(5)
    assert out["result"] == expected and state(db, did)[:3] == (final,) * 3


def test_two_operators_at_once_record_one_failure(db):
    did = job(db)
    out = []

    def go():
        with psycopg.connect(URI, autocommit=True) as conn:
            out.append(record(conn, did)["result"])
    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(5) for t in threads]
    assert sorted(out) == ["already_failed"] * 3 + ["recorded"]


# ---- follow-up steps -----------------------------------------------------------------------------------------------

def test_pending_carries_the_summary_without_codes_until_both_sides_are_done(db):
    did = job(db)
    key = record(db, did)["event_key"]
    [item] = rpc(db, "pending")
    assert item["rider_id"] == "R1" and item["thread_id"] == "ORDELO-t" and "operator" not in item
    assert item["delivery_summary"]["order_number"] == ORDER and item["delivery_summary"]["status"] == "failed"
    assert not [k for k in item["delivery_summary"] if "code" in k]
    assert rpc(db, "mark", key, "customer_released") == {"result": "marked"}
    assert rpc(db, "mark", key, "customer_released") == {"result": "already_marked"}
    assert len(rpc(db, "pending")) == 1
    assert rpc(db, "mark", key, "rider_closed") == {"result": "marked"}
    assert rpc(db, "pending") == []
    assert rpc(db, "mark", key, "other") == rpc(db, "mark", "nope", "rider_closed") == {"result": "not_found"}


def test_pending_is_oldest_first_and_limited(db):
    keys = [record(db, job(db, order=f"ELAS-DFAIL-{n}"), order=f"ELAS-DFAIL-{n}")["event_key"] for n in (1, 2, 3)]
    assert [r["event_key"] for r in rpc(db, "pending")] == keys
    assert [r["event_key"] for r in rpc(db, "pending", 2)] == keys[:2]


@pytest.mark.parametrize("notice", ["customer", "rider"])
def test_a_notice_is_claimed_at_most_once_ever(db, notice):
    key = record(db, job(db))["event_key"]
    assert rpc(db, "finish_notice", key, notice, True) == {"result": "not_found"}  # nothing claimed yet
    out = []

    def go():
        with psycopg.connect(URI, autocommit=True) as conn:
            out.append(rpc(conn, "claim_notice", key, notice)["result"])
    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(5) for t in threads]
    assert sorted(out) == ["already_claimed"] * 3 + ["claimed"]
    assert rpc(db, "finish_notice", key, notice, False) == {"result": "finished"}
    assert rpc(db, "get", ORDER)[f"{notice}_notice_status"] == "failed"
    assert rpc(db, "claim_notice", key, notice) == {"result": "already_claimed"}  # a failed send is not repeated
    assert rpc(db, "finish_notice", key, notice, True) == {"result": "not_found"}
    assert rpc(db, "claim_notice", key, "kitchen") == rpc(db, "claim_notice", "nope", notice) == {"result": "not_found"}


def aged(db, key, **cols):
    for col, minutes in cols.items():
        db.execute(f"UPDATE delivery_failure SET {col} = now() - make_interval(secs => %s) WHERE event_key = %s", (minutes * 60, key))


def alerts(db):
    return sorted(a["kind"] for a in rpc(db, "claim_alerts"))


def test_no_alert_while_everything_is_young_or_finished(db):
    key = record(db, job(db))["event_key"]
    aged(db, key, recorded_at=9.9)
    assert alerts(db) == []
    for notice in ("customer", "rider"):
        rpc(db, "claim_notice", key, notice)
    rpc(db, "mark", key, "customer_released")
    aged(db, key, recorded_at=60, customer_notice_at=4.9, rider_notice_at=4.9)
    assert alerts(db) == []
    for notice in ("customer", "rider"):
        rpc(db, "finish_notice", key, notice, True)
    rpc(db, "mark", key, "rider_closed")
    aged(db, key, recorded_at=600, customer_released_at=600, customer_notice_at=600, rider_notice_at=600)
    assert alerts(db) == []


def test_each_stuck_step_alerts_once(db):
    did = job(db)
    key = record(db, did)["event_key"]
    aged(db, key, recorded_at=10.1)
    first = rpc(db, "claim_alerts")
    assert {"event_key": key, "order_number": ORDER, "dispatch_id": did, "kind": "customer_release"} in first
    assert sorted(a["kind"] for a in first) == ["customer_release", "rider_notice"]
    assert alerts(db) == []
    rpc(db, "mark", key, "customer_released")
    aged(db, key, customer_released_at=5.1)  # released, but the app never even claimed the notice
    assert alerts(db) == ["customer_notice"] and alerts(db) == []


@pytest.mark.parametrize("finish", [False, None])
def test_a_failed_or_abandoned_notice_alerts(db, finish):
    key = record(db, job(db))["event_key"]
    rpc(db, "claim_notice", key, "customer")
    if finish is None:
        aged(db, key, customer_notice_at=5.1)
    else:
        rpc(db, "finish_notice", key, "customer", finish)
    assert alerts(db) == ["customer_notice"]


def test_a_web_order_never_alerts_about_its_customer(db):
    key = record(db, job(db, origin="web"))["event_key"]
    aged(db, key, recorded_at=600)
    assert alerts(db) == ["rider_notice"]


# ---- readers of the new status --------------------------------------------------------------------------------------

def test_the_upgraded_checks_accept_failed_and_still_reject_nonsense(db):
    did = job(db)
    for table, key in (("delivery_dispatch", did), ("delivery_detail", did)):
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(f"UPDATE {table} SET status = 'nonsense' WHERE dispatch_id = %s", (key,))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE delivery_summary SET status = 'nonsense' WHERE order_number = %s", (ORDER,))


@pytest.mark.parametrize("file, table", [("delivery_dispatch.sql", "delivery_dispatch"), ("delivery_detail.sql", "delivery_detail"),
                                         ("delivery_summary.sql", "delivery_summary")])
def test_the_owner_files_and_the_migration_install_the_same_check(db, file, table):
    """The owner file repeats the ALTER for a rebuilt database; it must accept what the migration installed."""
    text = sql_path(file).read_text()
    start = text.index(f"ALTER TABLE public.{table} DROP CONSTRAINT")
    end = text.index(";", text.index("ADD CONSTRAINT", start)) + 1
    query = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s::regclass AND conname LIKE %s"
    args = (f"public.{table}", f"{table}_status_check%")
    before = db.execute(query, args).fetchall()
    with db.transaction(force_rollback=True):
        db.execute(text[start:end])
        assert db.execute(query, args).fetchall() == before and "failed" in before[0][0]


def test_a_failed_order_is_closed_for_every_reader(db):
    did = job(db)
    record(db, did)
    assert fetch_one(db, "SELECT closed_at IS NOT NULL FROM delivery_summary WHERE order_number = %s", (ORDER,)) is True
    assert fetch_one(db, "SELECT order_contact_window(%s)", (ORDER,))["reason"] == "closed"
    assert fetch_one(db, "SELECT rider_customer_contact(%s, 'R1')", (did,))["result"] == "not_assigned"
    assert fetch_one(db, "SELECT t_receipt_status(%s, 'delivery', %s)", (ORDER, did)) == "failed"
    assert fetch_one(db, "SELECT rider_offer_order_open(%s)", (ORDER,)) is False
    assert fetch_one(db, "SELECT order_progress(%s)->>'display_status'", (ORDER,)) == "failed"


# ---- grants ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sig", RPCS + OWNER_ONLY)
def test_grants(db, sig):
    for role in ("anon", "authenticated", "public"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, f"public.{sig}")) is False, role
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s::regprocedure, 'EXECUTE')", (f"public.{sig}",)) is (sig in RPCS)


def test_the_service_role_works_the_queue_but_cannot_record(db):
    did = job(db)
    record(db, did)
    with db.transaction(force_rollback=True):
        db.execute("SET LOCAL ROLE service_role")
        assert rpc(db, "get", ORDER)["result"] == "found" and len(rpc(db, "pending")) == 1
        assert rpc(db, "claim_alerts") == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            record(db, did)


def test_table_is_closed_to_api_roles(db):
    for role in ("anon", "authenticated"):
        assert fetch_one(db, "SELECT has_table_privilege(%s, 'public.delivery_failure', 'SELECT')", (role,)) is False
    assert fetch_one(db, "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.delivery_failure'::regclass") is True
