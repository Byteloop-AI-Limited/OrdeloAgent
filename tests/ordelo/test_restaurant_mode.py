"""Offline contract tests for the restaurant_set_mode wrapper."""

import pytest

from ordelo import restaurant_mode

RIDER = "447700900403"


async def test_set_mode_refuses_without_testers(admin_db):
    outcome = await restaurant_mode.set_mode('ELAS', 'test')
    assert outcome.result == 'no_testers'
    assert admin_db.modes['ELAS'] == 'live'


async def test_set_mode_passes_actor_without_riders(admin_db):
    admin_db.riders.add(RIDER)
    admin_db.test_riders = [{"rider_id": RIDER}]
    admin_db._tester_add({'p_rest_ref': 'ELAS', 'p_phone': RIDER, 'p_name': None, 'p_by': None})
    outcome = await restaurant_mode.set_mode("ELAS", "test", by="operator")
    assert outcome.ok and outcome.details["mode"] == "test"
    assert admin_db.rpc_args == [("restaurant_set_mode", {
        "p_rest_ref": "ELAS", "p_mode": "test", "p_by": "operator",
    })]


@pytest.mark.parametrize("ref, old, new, pool, expected", [
    ("ELAS", "live", "live", None, "same_mode"),
    ("ELAS", "test", "live", None, "no_members"),
    ("NONE", "live", "test", None, "not_found"),
    ("ELAS", "live", "bad", None, "bad_mode"),
    ("ELAS", "test", "closed", [{"rider_id": RIDER}], "no_regular_city"),
    ("ELAS", "live", "test", [{"rider_id": "unknown"}], "bad_riders"),
])
async def test_set_mode_returns_each_refusal(admin_db, ref, old, new, pool, expected):
    admin_db.modes["ELAS"] = old
    admin_db.regular_cities["ELAS"] = "dummy"
    admin_db.riders.add(RIDER)
    admin_db.test_riders = pool
    admin_db._tester_add({'p_rest_ref': 'ELAS', 'p_phone': RIDER, 'p_name': None, 'p_by': None})
    outcome = await restaurant_mode.set_mode(ref, new)
    assert outcome.result == expected and not outcome.ok
    assert admin_db.modes["ELAS"] == old
    assert admin_db.rpc_args == [("restaurant_set_mode", {
        "p_rest_ref": ref, "p_mode": new, "p_by": None,
    })]
