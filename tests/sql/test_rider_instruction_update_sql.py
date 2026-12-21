"""rider_instruction_update.sql (phase 4, customer delivery-instruction updates) on isolated Postgres.

Covers every result of rider_instruction_save / claim / apply / mark_notified / acknowledge, consecutive revisions under
concurrent saves (row lock on food_order), A -> B -> A staleness, duplicate acknowledgement, a deleted dispatch row (stale)
row, kitchen_changed, the legacy 'unclear' guard, saved after food_collected (owner, 14 Dec), too_late after the late states, no_access,
the one-time claim, the guarded pg_net POST (header X-Ordelo-Instructions, empty body) and the grants.
"""
import threading
import time
import uuid

import psycopg
import pytest

from tests.sql.conftest import URI, fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

CHAT = "447700900201"
OTHER = "447700900202"
ORDER = "STRK-RIU-1"
OID = "RIU-1"
BASE = "https://instructions.example.test"
URL = BASE + "/customer-support/rider-instructions"
SIGS = ["rider_instruction_save(text,text,text)", "rider_instruction_claim(uuid)",
        "rider_instruction_apply(text,integer,text,text)", "rider_instruction_mark_notified(text,integer,bigint)",
        "rider_instruction_acknowledge(text,integer,bigint)"]
TABLES = ["rider_instruction_update", "food_order", "ordelo_wa_subscription", "delivery_summary", "delivery_inflight",
          "delivery_dispatch", "order_customer_event", "web_order_request"]


def wipe(db):
    for t in TABLES:
        col = "order_id" if t == "food_order" else "order_number"
        if t == "food_order":
            db.execute("DELETE FROM food_order WHERE order_id LIKE 'RIU-%'")
        else:
            db.execute(f"DELETE FROM {t} WHERE {col} LIKE 'STRK-RIU-%'")
    db.execute("DELETE FROM ordelo_config WHERE config_key = 'ORDELO_APP_URL'")
    db.execute("DELETE FROM net.http_calls WHERE url LIKE %s", (BASE + "%",))


def add_order(db, number=ORDER, oid=OID, action="delivery", kitchen="No onions", notes="No onions"):
    db.execute("INSERT INTO food_order (order_id, order_number, action, kitchen_note, notes, origin_channel) "
               "VALUES (%s, %s, %s, %s, %s, 'web')", (oid, number, action, kitchen, notes))
    db.execute("INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at) "
               "VALUES (%s, %s, now() + interval '1 hour')", (number, CHAT))


@pytest.fixture(autouse=True)
def clean(db):
    wipe(db)
    db.execute("INSERT INTO ordelo_config (config_key, config_value) VALUES ('ORDELO_APP_URL', %s)", (BASE + "/",))
    add_order(db)
    yield
    wipe(db)


def save(db, text="Ring twice", order=ORDER, sender=CHAT):
    return fetch_one(db, "SELECT rider_instruction_save(%s, %s, %s)", (sender, order, text))


def rpc(db, name, *args):
    return fetch_one(db, f"SELECT rider_instruction_{name}({', '.join(['%s'] * len(args))})", args)


def posts(db):
    return db.execute("SELECT url, body, headers FROM net.http_calls WHERE url LIKE %s ORDER BY id", (BASE + "%",)).fetchall()


def revrow(db, revision, order=ORDER):
    cur = db.execute("SELECT * FROM rider_instruction_update WHERE order_number = %s AND revision = %s", (order, revision))
    return dict(zip([c.name for c in cur.description], cur.fetchone()))


def inflight(db, dispatch_id, order=ORDER, status="assigned"):
    db.execute("INSERT INTO delivery_dispatch (dispatch_id, order_number, rider_id, status) VALUES (%s, %s, 'R1', %s)",
               (dispatch_id, order, status))
    db.execute("INSERT INTO delivery_inflight (dispatch_id, order_number, rider_id) VALUES (%s, %s, 'R1')", (dispatch_id, order))


def event(db, event_type, key=None):
    db.execute("INSERT INTO order_customer_event (order_number, event_key, event_type) VALUES (%s, %s, %s)",
               (ORDER, key or event_type, event_type))


# ---- save --------------------------------------------------------------------------------------------------------

def test_save_inserts_revision_one_and_queues_one_post(db):
    out = save(db, "  Ring twice  ")
    assert out == {"result": "saved", "revision": 1, "rider_assigned": False}
    r = revrow(db, 1)
    assert r["text"] == "Ring twice" and r["dispatch_id"] is None and r["ticket"] is not None
    assert r["applied_at"] is None and r["notified_at"] is None and r["acknowledged_at"] is None
    [(url, body, headers)] = posts(db)
    assert url == URL and body in ({}, "{}")
    assert headers["X-Ordelo-Instructions"] == str(r["ticket"])


def test_second_save_is_revision_two_with_its_own_ticket(db):
    save(db, "a")
    assert save(db, "b")["revision"] == 2
    assert revrow(db, 1)["ticket"] != revrow(db, 2)["ticket"] and len(posts(db)) == 2


def test_save_with_inflight_rider_reports_it_and_records_the_dispatch(db):
    inflight(db, 501)
    out = save(db)
    assert out["rider_assigned"] is True and revrow(db, out["revision"])["dispatch_id"] == 501


@pytest.mark.parametrize("text", [None, "", "   \n\t "])
def test_invalid_empty_text_writes_nothing(db, text):
    assert save(db, text) == {"result": "invalid"}
    assert fetch_one(db, "SELECT count(*) FROM rider_instruction_update") == 0 and posts(db) == []


def test_invalid_empty_sender_or_order(db):
    assert save(db, sender="  ") == {"result": "invalid"}
    assert save(db, order=" ") == {"result": "invalid"}


def test_text_is_cut_to_300_characters(db):
    save(db, "x" * 500)
    assert len(revrow(db, 1)["text"]) == 300


@pytest.mark.parametrize("sub", [
    "UPDATE ordelo_wa_subscription SET destination = '447700900999'",
    "UPDATE ordelo_wa_subscription SET stopped_at = now()",
    "UPDATE ordelo_wa_subscription SET expires_at = now() - interval '1 minute'",
    "DELETE FROM ordelo_wa_subscription",
])
def test_no_access_for_other_stopped_expired_or_missing_subscription(db, sub):
    db.execute(sub)
    assert save(db) == {"result": "no_access"}
    assert fetch_one(db, "SELECT count(*) FROM rider_instruction_update") == 0 and posts(db) == []


def test_no_access_for_unknown_order(db):
    assert save(db, order="STRK-RIU-NOPE") == {"result": "no_access"}


def test_not_delivery_for_a_takeaway_order(db):
    db.execute("UPDATE food_order SET action = 'takeaway'")
    assert save(db) == {"result": "not_delivery"}
    assert posts(db) == []


def test_saved_after_food_collected(db):
    """Owner, 14 Dec 2026: the rider is on the way after pickup, the most useful time for "knock instead"."""
    event(db, "food_collected")
    assert save(db)["result"] == "saved"


def test_food_collected_estimate_does_not_block(db):
    db.execute("INSERT INTO order_customer_event (order_number, event_key, event_type, is_estimate) VALUES (%s, 'e', 'food_collected', true)", (ORDER,))
    assert save(db)["result"] == "saved"


@pytest.mark.parametrize("etype", ["delivered", "restaurant_declined", "no_rider_found", "payment_released"])
def test_too_late_for_other_final_events(db, etype):
    event(db, etype)
    assert save(db) == {"result": "too_late"}


@pytest.mark.parametrize("status", ["completed", "declined", "timedout"])
def test_too_late_for_final_delivery_summary_status(db, status):
    db.execute("INSERT INTO delivery_summary (order_number, status) VALUES (%s, %s)", (ORDER, status))
    assert save(db) == {"result": "too_late"}


def test_too_late_when_a_dispatch_is_completed(db):
    db.execute("INSERT INTO delivery_dispatch (order_number, rider_id, status) VALUES (%s, 'R1', 'completed')", (ORDER,))
    assert save(db) == {"result": "too_late"}


def test_saved_when_a_dispatch_is_pickedup(db):
    db.execute("INSERT INTO delivery_dispatch (order_number, rider_id, status) VALUES (%s, 'R1', 'pickedup')", (ORDER,))
    assert save(db)["result"] == "saved"


def test_active_delivery_summary_is_not_too_late(db):
    db.execute("INSERT INTO delivery_summary (order_number, status) VALUES (%s, 'assigned')", (ORDER,))
    assert save(db)["result"] == "saved"


def test_unclear_for_a_legacy_order(db):
    db.execute("UPDATE food_order SET kitchen_note = NULL, notes = 'old free text', origin_channel = 'whatsapp'")
    assert save(db) == {"result": "unclear"}
    assert posts(db) == []


def test_web_order_without_kitchen_note_saves_again_after_a_revision_or_pin_line(db):
    """Live 12 Dec (STRK-UBBT-32): the second instruction on a web order with no kitchen note came back 'unclear'."""
    db.execute("UPDATE food_order SET kitchen_note = NULL, notes = 'Delivery instructions: porch box', origin_channel = 'web'")
    assert save(db)["result"] == "saved"
    db.execute("UPDATE food_order SET kitchen_note = NULL, notes = 'Map pin is approximate', origin_channel = 'web'")
    assert save(db)["result"] == "saved"


@pytest.mark.parametrize("kitchen, notes", [(None, None), (None, ""), ("Note", "Note"), ("", "x")])
def test_not_unclear_when_kitchen_note_present_or_notes_empty(db, kitchen, notes):
    db.execute("UPDATE food_order SET kitchen_note = %s, notes = %s", (kitchen, notes))
    assert save(db)["result"] == "saved"


def test_failed_post_keeps_the_revision(db):
    db.execute("DROP SCHEMA net CASCADE")
    try:
        assert save(db)["result"] == "saved"
    finally:
        # restore the stand-in the later tests use
        from tests.sql.conftest import _PG_NET_STUB
        db.execute(_PG_NET_STUB)
    assert revrow(db, 1)["text"] == "Ring twice"


def test_default_base_url_when_unconfigured(db):
    db.execute("DELETE FROM ordelo_config WHERE config_key = 'ORDELO_APP_URL'")
    save(db)
    try:
        assert fetch_one(db, "SELECT count(*) FROM net.http_calls WHERE url = 'https://agent.ordelo.app/customer-support/rider-instructions'") >= 1
    finally:
        db.execute("DELETE FROM net.http_calls WHERE url LIKE 'https://agent.ordelo.app/customer-support/rider-instructions'")


def test_concurrent_saves_get_consecutive_revisions(db):
    """Session A saves and holds its transaction open; B waits on the food_order row lock and then takes revision 2."""
    a = psycopg.connect(URI, autocommit=False)
    b = psycopg.connect(URI, autocommit=True)
    results = {}
    try:
        results["a"] = a.execute("SELECT rider_instruction_save(%s, %s, 'first')", (CHAT, ORDER)).fetchone()[0]

        def second():
            results["b"] = b.execute("SELECT rider_instruction_save(%s, %s, 'second')", (CHAT, ORDER)).fetchone()[0]

        t = threading.Thread(target=second)
        t.start()
        time.sleep(0.7)
        assert t.is_alive(), "B must wait for A's uncommitted save"
        a.commit()
        t.join(10)
        assert not t.is_alive()
    finally:
        a.close()
        b.close()
    assert [results["a"]["revision"], results["b"]["revision"]] == [1, 2]


def test_many_concurrent_saves_are_consecutive(db):
    outs = []
    lock = threading.Lock()

    def worker(i):
        c = psycopg.connect(URI, autocommit=True)
        try:
            r = c.execute("SELECT rider_instruction_save(%s, %s, %s)", (CHAT, ORDER, f"t{i}")).fetchone()[0]
            with lock:
                outs.append(r["revision"])
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert sorted(outs) == [1, 2, 3, 4, 5, 6]


# ---- claim -------------------------------------------------------------------------------------------------------

def test_claim_returns_the_revision_kitchen_note_and_address_once(db):
    addr = '{"pin_precision": "street", "street": "High St"}'
    db.execute("INSERT INTO thread (thread_id) VALUES ('RIU-T') ON CONFLICT DO NOTHING")
    db.execute("INSERT INTO web_order_request (idempotency_key, thread_id, body_hash, order_number, address) "
               "VALUES ('RIU-K', 'RIU-T', 'h', %s, %s::jsonb)", (ORDER, addr))
    try:
        save(db, "Ring twice")
        ticket = revrow(db, 1)["ticket"]
        out = rpc(db, "claim", ticket)
        assert out == {"result": "claimed", "order_number": ORDER, "revision": 1, "text": "Ring twice",
                       "kitchen_note": "No onions", "address": {"pin_precision": "street", "street": "High St"},
                       "is_latest": True}
        assert revrow(db, 1)["ticket"] is None
        assert rpc(db, "claim", ticket) == {"result": "not_found"}
    finally:
        db.execute("DELETE FROM web_order_request WHERE idempotency_key = 'RIU-K'")
        db.execute("DELETE FROM thread WHERE thread_id = 'RIU-T'")


def test_claim_without_address_row_gives_null_address(db):
    save(db)
    out = rpc(db, "claim", revrow(db, 1)["ticket"])
    assert out["address"] is None


def test_claim_of_an_older_revision_is_not_latest(db):
    save(db, "a")
    save(db, "b")
    out = rpc(db, "claim", revrow(db, 1)["ticket"])
    assert out["is_latest"] is False and out["revision"] == 1


@pytest.mark.parametrize("ticket", [None, uuid.uuid4()])
def test_claim_unknown_or_null_ticket(db, ticket):
    assert rpc(db, "claim", ticket) == {"result": "not_found"}


# ---- apply -------------------------------------------------------------------------------------------------------

def test_apply_sets_notes_and_applied_at(db):
    save(db)
    assert rpc(db, "apply", ORDER, 1, "No onions\nDelivery instructions: Ring twice", "No onions") == {"result": "applied"}
    assert fetch_one(db, "SELECT notes FROM food_order WHERE order_number = %s", (ORDER,)) == "No onions\nDelivery instructions: Ring twice"
    assert revrow(db, 1)["applied_at"] is not None


def test_apply_stale_when_a_newer_revision_exists(db):
    save(db, "a")
    save(db, "b")
    assert rpc(db, "apply", ORDER, 1, "new", "No onions") == {"result": "stale"}
    assert fetch_one(db, "SELECT notes FROM food_order WHERE order_number = %s", (ORDER,)) == "No onions"
    assert revrow(db, 1)["applied_at"] is None


def test_apply_kitchen_changed(db):
    save(db)
    assert rpc(db, "apply", ORDER, 1, "new", "Something else") == {"result": "kitchen_changed"}
    assert fetch_one(db, "SELECT notes FROM food_order WHERE order_number = %s", (ORDER,)) == "No onions"


def test_apply_null_expected_kitchen_matches_null_kitchen(db):
    db.execute("UPDATE food_order SET kitchen_note = NULL, notes = NULL")
    save(db)
    assert rpc(db, "apply", ORDER, 1, "Delivery instructions: Ring twice", None) == {"result": "applied"}


def test_apply_not_found(db):
    assert rpc(db, "apply", ORDER, 9, "x", "No onions") == {"result": "not_found"}
    assert rpc(db, "apply", "STRK-RIU-NOPE", 1, "x", None) == {"result": "not_found"}


# ---- mark_notified -----------------------------------------------------------------------------------------------

def test_mark_notified_sets_stamp_and_dispatch(db):
    save(db)
    assert rpc(db, "mark_notified", ORDER, 1, 77) == {"result": "marked"}
    r = revrow(db, 1)
    assert r["notified_at"] is not None and r["dispatch_id"] == 77


def test_mark_notified_not_found(db):
    assert rpc(db, "mark_notified", ORDER, 1, 77) == {"result": "not_found"}


# ---- acknowledge -------------------------------------------------------------------------------------------------

def move_to(db, dispatch):
    """The order's live inflight row is now this dispatch (reassignment replaces it)."""
    db.execute("DELETE FROM delivery_inflight WHERE order_number = %s", (ORDER,))
    if dispatch is not None:
        db.execute("INSERT INTO delivery_dispatch (dispatch_id, order_number, rider_id, status) VALUES (%s, %s, 'R1', "
                   "'assigned') ON CONFLICT DO NOTHING", (dispatch, ORDER))
        db.execute("INSERT INTO delivery_inflight (dispatch_id, order_number, rider_id) VALUES (%s, %s, 'R1')", (dispatch, ORDER))


def notified(db, dispatch=77, text="Ring twice"):
    move_to(db, dispatch)
    revision = save(db, text)["revision"]
    rpc(db, "mark_notified", ORDER, revision, dispatch)
    return revision


def test_acknowledge_latest_notified_revision(db):
    rev = notified(db)
    assert rpc(db, "acknowledge", ORDER, rev, 77) == {"result": "acknowledged"}
    assert revrow(db, rev)["acknowledged_at"] is not None


def test_acknowledge_duplicate(db):
    rev = notified(db)
    rpc(db, "acknowledge", ORDER, rev, 77)
    first = revrow(db, rev)["acknowledged_at"]
    assert rpc(db, "acknowledge", ORDER, rev, 77) == {"result": "duplicate"}
    assert revrow(db, rev)["acknowledged_at"] == first


def test_acknowledge_not_found(db):
    assert rpc(db, "acknowledge", ORDER, 3, 77) == {"result": "not_found"}
    assert rpc(db, "acknowledge", "STRK-RIU-NOPE", 1, 77) == {"result": "not_found"}


def test_acknowledge_stale_when_a_newer_revision_exists(db):
    rev1 = notified(db, text="a")
    notified(db, text="b")
    assert rpc(db, "acknowledge", ORDER, rev1, 77) == {"result": "stale"}
    assert revrow(db, rev1)["acknowledged_at"] is None


def test_acknowledge_before_notification_is_stale(db):
    save(db)
    assert rpc(db, "acknowledge", ORDER, 1, 77) == {"result": "stale"}


def test_acknowledge_with_null_dispatch_is_stale(db):
    rev = notified(db)
    assert rpc(db, "acknowledge", ORDER, rev, None) == {"result": "stale"}


def test_acknowledge_a_b_a_staleness_on_dispatch(db):
    """Rider A (dispatch 9101) was notified, the order moved to rider B (dispatch 9102), then A's old button is pressed."""
    rev = notified(db, dispatch=9101)
    move_to(db, 9102)
    rpc(db, "mark_notified", ORDER, rev, 9102)  # re-notified to B
    assert rpc(db, "acknowledge", ORDER, rev, 9101) == {"result": "stale"}   # A pressing the old button
    assert rpc(db, "acknowledge", ORDER, rev, 9102) == {"result": "acknowledged"}


def test_acknowledge_a_b_a_after_return_to_a(db):
    """A -> B -> A: the dispatch ids differ each time (A's dispatch 9101, B's 9102, A again 9103); only the current one counts."""
    rev = notified(db, dispatch=9101)
    move_to(db, 9102)
    rpc(db, "mark_notified", ORDER, rev, 9102)
    move_to(db, 9103)
    rpc(db, "mark_notified", ORDER, rev, 9103)
    assert rpc(db, "acknowledge", ORDER, rev, 9101) == {"result": "stale"}
    assert rpc(db, "acknowledge", ORDER, rev, 9102) == {"result": "stale"}
    assert rpc(db, "acknowledge", ORDER, rev, 9103) == {"result": "acknowledged"}


def test_acknowledge_after_the_delivery_row_is_gone_is_stale(db):
    """VERIFY phase 4: a tap after the delivery row is gone is rejected; the customer is not told the rider saw it."""
    inflight(db, 91)
    rev = save(db)["revision"]
    rpc(db, "mark_notified", ORDER, rev, 91)
    db.execute("DELETE FROM delivery_inflight WHERE dispatch_id = 91")
    db.execute("DELETE FROM delivery_dispatch WHERE dispatch_id = 91")
    assert revrow(db, rev)["dispatch_id"] == 91  # no foreign key: the revision row survives the delete
    assert rpc(db, "acknowledge", ORDER, rev, 91) == {"result": "stale"}


def test_apply_after_pickup_writes_the_notes(db):
    """Owner, 14 Dec 2026: updates after pickup reach the rider on the way."""
    rev = save(db)["revision"]
    db.execute("INSERT INTO delivery_dispatch (dispatch_id, order_number, rider_id, status) VALUES (95, %s, 'R1', 'pickedup')", (ORDER,))
    assert rpc(db, "apply", ORDER, rev, "new notes", "No onions") == {"result": "applied"}


def test_apply_after_delivery_is_too_late(db):
    """A delayed background run must not change the notes once the order is delivered (review finding, 12 Dec)."""
    rev = save(db)["revision"]
    db.execute("INSERT INTO delivery_dispatch (dispatch_id, order_number, rider_id, status) VALUES (95, %s, 'R1', 'completed')", (ORDER,))
    before = db.execute("SELECT notes FROM food_order WHERE order_number = %s", (ORDER,)).fetchone()
    assert rpc(db, "apply", ORDER, rev, "new notes", "No onions") == {"result": "too_late"}
    assert db.execute("SELECT notes FROM food_order WHERE order_number = %s", (ORDER,)).fetchone() == before


def test_concurrent_acknowledgements_give_one_acknowledged(db):
    rev = notified(db)
    outs = []

    def worker():
        c = psycopg.connect(URI, autocommit=True)
        try:
            outs.append(c.execute("SELECT rider_instruction_acknowledge(%s, %s, 77)", (ORDER, rev)).fetchone()[0]["result"])
        finally:
            c.close()

    ts = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert sorted(outs) == ["acknowledged", "duplicate", "duplicate", "duplicate"]


# ---- structure and grants ----------------------------------------------------------------------------------------

def test_primary_key_is_order_and_revision(db):
    save(db)
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO rider_instruction_update (order_number, revision, text) VALUES (%s, 1, 'x')", (ORDER,))


def test_dispatch_id_has_no_foreign_key(db):
    fks = fetch_one(db, "SELECT count(*) FROM pg_constraint WHERE conrelid = 'public.rider_instruction_update'::regclass AND contype = 'f'")
    assert fks == 0


def test_no_column_added_to_existing_tables(db):
    for table in ("food_order", "delivery_dispatch", "ordelo_wa_subscription"):
        assert fetch_one(db, "SELECT count(*) FROM information_schema.columns WHERE table_name = %s AND column_name LIKE '%%instruction%%'", (table,)) == 0


@pytest.mark.parametrize("sig", SIGS)
def test_function_grants_are_service_role_only(db, sig):
    for role in ("anon", "authenticated", "public"):
        assert fetch_one(db, "SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (role, f"public.{sig}")) is False, role
    assert fetch_one(db, "SELECT has_function_privilege('service_role', %s::regprocedure, 'EXECUTE')", (f"public.{sig}",)) is True


def test_table_is_rls_on_and_closed_to_api_roles(db):
    assert fetch_one(db, "SELECT relrowsecurity FROM pg_class WHERE oid = 'public.rider_instruction_update'::regclass") is True
    assert fetch_one(db, "SELECT count(*) FROM pg_policies WHERE tablename = 'rider_instruction_update'") == 0
    for role in ("anon", "authenticated"):
        assert fetch_one(db, "SELECT has_table_privilege(%s, 'public.rider_instruction_update', 'SELECT')", (role,)) is False


def test_functions_are_security_definer_with_pinned_search_path(db):
    rows = db.execute("SELECT prosecdef, proconfig FROM pg_proc WHERE proname LIKE '%rider_instruction_%'").fetchall()
    assert len(rows) == 7  # five RPCs, the restaurant wrapper and the shared internal
    for secdef, cfg in rows:
        assert secdef is True and any(c.startswith("search_path=") for c in cfg)
