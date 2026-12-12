"""Offline contract tests for the restaurant_set_mode wrapper."""

import pytest

from ordelo import restaurant_mode

RIDER = "447700900403"


async def test_set_mode_passes_riders_and_actor(admin_db):
    admin_db.riders.add(RIDER)
    riders = ({"rider_id": RIDER, "vehicle_type": "bicycle"},)

    outcome = await restaurant_mode.set_mode("ELAS", "test", riders=riders, by="operator")

    assert outcome.ok and outcome.details["mode"] == "test"
    assert admin_db.rpc_args == [("restaurant_set_mode", {
        "p_rest_ref": "ELAS", "p_mode": "test", "p_riders": list(riders), "p_by": "operator",
    })]


@pytest.mark.parametrize("ref, old, new, riders, expected", [
    ("ELAS", "live", "live", None, "same_mode"),
    ("ELAS", "test", "live", None, "no_members"),
    ("NONE", "live", "test", None, "not_found"),
    ("ELAS", "live", "bad", None, "bad_mode"),
    ("ELAS", "test", "closed", [{"rider_id": RIDER}], "no_regular_city"),
    ("ELAS", "live", "test", [{"rider_id": "unknown"}], "bad_riders"),
])
async def test_set_mode_returns_each_refusal(admin_db, ref, old, new, riders, expected):
    admin_db.modes["ELAS"] = old
    admin_db.regular_cities["ELAS"] = "dummy"
    admin_db.riders.add(RIDER)

    outcome = await restaurant_mode.set_mode(ref, new, riders=riders)

    assert outcome.result == expected and not outcome.ok
    assert admin_db.modes["ELAS"] == old
    assert admin_db.rpc_args == [("restaurant_set_mode", {
        "p_rest_ref": ref, "p_mode": new, "p_riders": riders or [], "p_by": None,
    })]
