from copy import deepcopy

import pytest

from ordelo_surveys.sim_offer.definition import validate_sim_offer, with_offer_message


@pytest.fixture
def data():
    return {"sim_offer": {
        "order_number": "BNAT-AB12-07", "restaurant": {"name": "R", "address": "A"},
        "dropoff": {"name": "C", "address": "B"}, "distance_miles": "0.45", "payout": "7.25",
        "pickup_in_minutes": 25, "vehicle_type": "car", "reminder_offsets_secs": [10, 20],
        "close_after_secs": 90, "accept_flip_secs": 7,
    }}


def test_valid_and_question(data):
    assert validate_sim_offer(data) == []
    original = deepcopy(data)
    result = with_offer_message(data)
    assert data == original
    assert [o["key"] for o in result["messages"][0]["options"]] == ["accept", "decline"]
    assert with_offer_message(result) == result


@pytest.mark.parametrize("key,value", [
    ("order_number", "BNAT-<ORDER_SUFFIX>-07"), ("reminder_offsets_secs", [20, 10]),
    ("reminder_offsets_secs", []), ("close_after_secs", 20), ("payout", "NaN"),
    ("distance_miles", "oops"), ("pickup_in_minutes", 181), ("restaurant", {"name": "", "address": "x"}),
    ("dropoff", {"name": "x", "address": " "}), ("accept_flip_secs", 0),
])
def test_invalid(data, key, value):
    data["sim_offer"][key] = value
    assert validate_sim_offer(data)
