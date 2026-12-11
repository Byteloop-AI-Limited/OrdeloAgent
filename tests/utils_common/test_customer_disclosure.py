"""The disclosure adapter preserves the RPC contract and fails closed."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from utils_common.order_management import customer_disclosure as disclosure


@pytest.fixture
def rpc(monkeypatch):
    client = Mock()
    monkeypatch.setattr(disclosure, "client_ordelo_service", client)
    return client


def payload(**changes):
    return {
        "customer_owner": "restaurant", "customer_label": "Alice",
        "outward_postcode": None, "address": "Secret Street", "phone": "123",
        "location_url_allowed": True, "notes": "note", "ordelo_rider_line": False,
    } | changes


async def test_direct(rpc):
    rpc.rpc.return_value.execute.return_value = SimpleNamespace(data=payload())
    result = await disclosure.restaurant_customer_disclosure("O1")
    assert result == disclosure.CustomerDisclosure(customer_owner="restaurant", customer_label="Alice", address="Secret Street", phone="123", location_url_allowed=True, notes="note")
    rpc.rpc.assert_called_once_with("restaurant_customer_disclosure", {"p_order_number": "O1"})


async def test_ordelo_drops_inconsistent_sensitive_fields(rpc):
    rpc.rpc.return_value.execute.return_value = SimpleNamespace(data=payload(customer_owner="ordelo", outward_postcode="BR6", ordelo_rider_line=True))
    assert await disclosure.restaurant_customer_disclosure("O1") == disclosure.CustomerDisclosure(customer_label="Alice", outward_postcode="BR6", notes="note", ordelo_rider_line=True)


@pytest.mark.parametrize("data", [None, [], {}, payload(customer_owner="other"), payload(location_url_allowed=1), payload(ordelo_rider_line=None), payload(notes=1), payload(address=3)])
async def test_invalid_response_fails_closed(rpc, data):
    rpc.rpc.return_value.execute.return_value = SimpleNamespace(data=data)
    assert await disclosure.restaurant_customer_disclosure("O1") == disclosure.CustomerDisclosure()


async def test_rpc_error_fails_closed(rpc):
    rpc.rpc.side_effect = RuntimeError("offline")
    assert await disclosure.restaurant_customer_disclosure("O1") == disclosure.CustomerDisclosure()
