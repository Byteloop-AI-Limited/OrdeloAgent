"""rider_cancel_reasons / rider_cancel_reason_set (ordelo_datamodels/dispatch/rider_cancel_reason.sql) on the isolated DB.

Covers every result value, overwrite of NULL and of a legacy 'not given (next job started)', no overwrite of a real
reason, the config list (key order, bad JSON, invalid entries, the 10-row cap) and the server-only grants.
Phones are in Ofcom's drama range 07700 900xxx.
"""

from __future__ import annotations

import json

import pytest

from .conftest import fetch_one

pytestmark = pytest.mark.usefixtures("sql_env")

ORDER = "STRK-TEST-CR1"
R1, R2 = "447700900801", "447700900802"
DEFAULTS = [
    {"code": "vehicle", "label": "Vehicle problem"},
    {"code": "far", "label": "Too far / wrong area"},
    {"code": "personal", "label": "Personal emergency"},
    {"code": "restaurant", "label": "Restaurant delay"},
    {"code": "other", "label": "Something else"},
]


def _wipe(db):
    db.execute("DELETE FROM public.delivery_dispatch WHERE order_number = %s", (ORDER,))
    db.execute("DELETE FROM public.ordelo_config WHERE config_key = 'RIDER_CANCEL_REASONS'")


@pytest.fixture(autouse=True)
def clean(db):
    _wipe(db)
    yield
    _wipe(db)


def dispatch(db, rider=R1, status="declined", thread="ORDELO-dispatch-1", reason=None) -> int:
    return fetch_one(db, "INSERT INTO public.delivery_dispatch (order_number, rider_id, status, thread_id, reason_for_decline)"
                         " VALUES (%s, %s, %s, %s, %s) RETURNING dispatch_id", (ORDER, rider, status, thread, reason))


def record(db, did, rider=R1, code="vehicle"):
    return fetch_one(db, "SELECT public.rider_cancel_reason_set(%s, %s, %s)", (did, rider, code))


def stored(db, did):
    return fetch_one(db, "SELECT reason_for_decline FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,))


def set_config(db, value):
    db.execute("INSERT INTO public.ordelo_config (config_key, config_value) VALUES ('RIDER_CANCEL_REASONS', %s)", (value,))


def reasons(db):
    return fetch_one(db, "SELECT public.rider_cancel_reasons()")


# ---- rider_cancel_reasons ------------------------------------------------------------------------------------------
def test_default_list_when_the_key_is_missing(db):
    assert reasons(db) == DEFAULTS


def test_config_order_is_kept_not_sorted(db):
    set_config(db, '{"zeta":"Last letter first","alpha":"Second","mid":"Third"}')
    assert reasons(db) == [{"code": "zeta", "label": "Last letter first"}, {"code": "alpha", "label": "Second"},
                           {"code": "mid", "label": "Third"}]


@pytest.mark.parametrize("value", ["not json", "[1, 2]", "{}", '{"Bad Code":"x"}', "", '{"a":1}', "null"])
def test_bad_or_empty_config_falls_back_to_the_defaults(db, value):
    set_config(db, value)
    assert reasons(db) == DEFAULTS


def test_invalid_entries_are_skipped(db):
    set_config(db, json.dumps({"ok": "Fine", "Upper": "bad code", "1x": "bad code", "toolongcode_1234567": "bad code",
                               "blank": "   ", "long": "x" * 25, "edge": "y" * 24, "num": 5, "padded": "  Trim me  "}))
    assert reasons(db) == [{"code": "ok", "label": "Fine"}, {"code": "edge", "label": "y" * 24},
                           {"code": "padded", "label": "Trim me"}]


def test_more_than_ten_rows_are_truncated(db):
    set_config(db, json.dumps({f"c{i}": f"Reason {i}" for i in range(15)}))
    got = reasons(db)
    assert [r["code"] for r in got] == [f"c{i}" for i in range(10)]


# ---- rider_cancel_reason_set ---------------------------------------------------------------------------------------
def test_recorded_writes_the_label(db):
    did = dispatch(db)
    assert record(db, did, code="far") == {"result": "recorded", "dispatch_id": did, "order_number": ORDER,
                                           "code": "far", "label": "Too far / wrong area"}
    assert stored(db, did) == "Too far / wrong area"
    assert fetch_one(db, "SELECT status_update_dtts IS NOT NULL FROM public.delivery_dispatch WHERE dispatch_id = %s", (did,))


def test_a_legacy_not_given_value_is_overwritten(db):
    did = dispatch(db, reason="not given (next job started)")
    assert record(db, did)["result"] == "recorded"
    assert stored(db, did) == "Vehicle problem"


def test_a_real_reason_is_final_and_a_repeat_changes_nothing(db):
    did = dispatch(db)
    record(db, did, code="vehicle")
    assert record(db, did, code="vehicle") == {"result": "already_set", "dispatch_id": did, "order_number": ORDER,
                                               "code": "vehicle", "label": "Vehicle problem"}
    out = record(db, did, code="far")
    assert out["result"] == "already_set" and out["label"] == "Vehicle problem"
    assert stored(db, did) == "Vehicle problem"


def test_legacy_free_text_reason_is_not_overwritten(db):
    did = dispatch(db, reason="bike broke down")
    assert record(db, did)["result"] == "already_set"
    assert stored(db, did) == "bike broke down"


def test_not_found(db):
    assert record(db, 987654321) == {"result": "not_found", "dispatch_id": 987654321}


def test_not_yours(db):
    did = dispatch(db)
    assert record(db, did, rider=R2) == {"result": "not_yours", "dispatch_id": did}
    assert stored(db, did) is None


@pytest.mark.parametrize("status", ["assigned", "pickedup", "completed", "accepted"])
def test_not_cancelled_when_the_dispatch_is_not_declined(db, status):
    did = dispatch(db, status=status)
    assert record(db, did)["result"] == "not_cancelled"
    assert stored(db, did) is None


def test_a_plain_offer_decline_has_no_thread_and_is_not_a_cancel(db):
    did = dispatch(db, thread=None)
    assert record(db, did)["result"] == "not_cancelled"
    assert stored(db, did) is None


@pytest.mark.parametrize("code", ["nope", "", "VEHICLE"])
def test_unknown_code_stores_nothing(db, code):
    did = dispatch(db)
    out = record(db, did, code=code)
    assert out["result"] == "unknown_code" and out["code"] == code
    assert stored(db, did) is None


def test_the_codes_come_from_the_config_when_set(db):
    set_config(db, '{"tyre":"Flat tyre"}')
    did = dispatch(db)
    assert record(db, did, code="vehicle")["result"] == "unknown_code"
    assert record(db, did, code="tyre")["label"] == "Flat tyre"
    assert stored(db, did) == "Flat tyre"


# ---- grants --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_public_roles_cannot_call(db, role):
    db.execute(f"SET ROLE {role}")
    try:
        for sql in ("SELECT public.rider_cancel_reasons()", "SELECT public.rider_cancel_reason_set(1, 'x', 'vehicle')"):
            with pytest.raises(Exception, match="permission denied"):
                db.execute(sql)
    finally:
        db.execute("RESET ROLE")


def test_service_role_can_call(db):
    db.execute("SET ROLE service_role")
    try:
        assert db.execute("SELECT public.rider_cancel_reasons()").fetchone()[0] == DEFAULTS
        assert db.execute("SELECT public.rider_cancel_reason_set(987654321, 'x', 'vehicle')").fetchone()[0]["result"] == "not_found"
    finally:
        db.execute("RESET ROLE")
