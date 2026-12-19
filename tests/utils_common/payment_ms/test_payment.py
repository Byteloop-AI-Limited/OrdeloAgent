"""Payment URL payload contract tests."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
import respx

from utils_common.payment_ms import payment


@pytest.fixture(autouse=True)
def mock_disclosure(monkeypatch):
    async def disclose(order_number):
        return SimpleNamespace(notes="No onions")

    monkeypatch.setattr(payment, "restaurant_customer_disclosure", disclose)


class _TakeawayOrder:
    payment_uri = "https://payment.example.com/payment-url"
    order_number = "ELAS-ABCD-1"
    notes = "No onions"
    rest_ref = "ELAS"

    async def generate_product_order_summary(self) -> dict:
        return {
            "total": 12.5,
            "items": [
                {
                    "product_name": "Burger",
                    "quantity": 1,
                    "price": 12.5,
                    "modifications": [],
                }
            ],
        }


@respx.mock
async def test_generate_automatic_payment_url_uses_collection_auto_capture() -> None:
    route = respx.post(_TakeawayOrder.payment_uri).mock(
        return_value=httpx.Response(200, json={"url": "https://pay.example.com/auto"})
    )

    result = await payment.generate_automatic_payment_url(_TakeawayOrder())

    assert result == "https://pay.example.com/auto"
    assert route.called
    payload = json.loads(route.calls[0].request.content)
    assert payload["action"] == "collection"
    assert payload["manual_mode_capture"] is False
    assert payload["total_amount"] == 12.5


@respx.mock
async def test_generate_takeaway_manual_payment_url_uses_collection_manual_capture() -> None:
    route = respx.post(_TakeawayOrder.payment_uri).mock(
        return_value=httpx.Response(200, json={"url": "https://pay.example.com/manual"})
    )

    result = await payment.generate_takeaway_manual_payment_url(_TakeawayOrder())

    assert result == "https://pay.example.com/manual"
    payload = json.loads(route.calls[0].request.content)
    assert payload == {
        "total_amount": 12.5,
        "items": [
            {
                "product_name": "Burger",
                "quantity": 1,
                "price": 12.5,
                "modifications": [],
            }
        ],
        "currency": "GBP",
        "action": "collection",
        "restaurant_confirmation_code": "N/A",
        "manual_mode_capture": True,
        "notes": "No onions",
        "printonlyjob": False,
        "restRef": "ELAS",
    }


@pytest.mark.parametrize(
    ("owner", "disclosed_notes"),
    [
        ("restaurant", "No onions; leave at the blue door"),
        ("ordelo", "No onions"),
        ("ordelo", None),
    ],
)
@pytest.mark.parametrize("mode", ["manual", "automatic", "print_only"])
@respx.mock
async def test_takeaway_payload_notes_use_restaurant_disclosure(
    monkeypatch, owner, disclosed_notes, mode
) -> None:
    order = _TakeawayOrder()
    order.notes = "No onions; leave at the blue door"
    calls = []

    async def disclose(order_number):
        calls.append(order_number)
        return SimpleNamespace(customer_owner=owner, notes=disclosed_notes, customer_label="BR6")

    monkeypatch.setattr(payment, "restaurant_customer_disclosure", disclose)
    route = respx.post(order.payment_uri).mock(
        return_value=httpx.Response(200, json={"url": "https://pay.example.com/result"})
    )

    if mode == "manual":
        await payment.generate_takeaway_manual_payment_url(order)
    else:
        await payment.generate_automatic_payment_url(order, is_print_only=mode == "print_only")

    payload = json.loads(route.calls[0].request.content)
    assert payload["notes"] == disclosed_notes
    assert "Zed Secret" not in json.dumps(payload) and "W-123" not in json.dumps(payload)  # no customer name or W-id
    assert payload["printonlyjob"] is (mode == "print_only")
    assert calls == [order.order_number]
    assert order.notes == "No onions; leave at the blue door"


_RETURN_URLS = {
    "success_url": "https://restaurant-test.ordelo.app/checkout/return?order=ELAS-ABCD-1",
    "cancel_url": "https://restaurant-test.ordelo.app/checkout?resume=1",
}


@respx.mock
async def test_takeaway_manual_payment_url_adds_return_urls_when_given() -> None:
    route = respx.post(_TakeawayOrder.payment_uri).mock(
        return_value=httpx.Response(200, json={"url": "https://pay.example.com/manual"})
    )

    await payment.generate_takeaway_manual_payment_url(_TakeawayOrder(), return_urls=_RETURN_URLS)

    payload = json.loads(route.calls[0].request.content)
    assert payload["success_url"] == _RETURN_URLS["success_url"]
    assert payload["cancel_url"] == _RETURN_URLS["cancel_url"]
    assert payload["action"] == "collection" and payload["restRef"] == "ELAS"


class _DeliveryOrder:
    payment_uri = "https://payment.example.com/delivery-url"

    async def gen_payment_intent_payload(self) -> dict:
        return {
            "items": [],
            "currency": "GBP",
            "action": "delivery",
            "manual_mode_capture": True,
            "notes": None,
            "restRef": "elas",
        }


@respx.mock
async def test_payment_intent_url_adds_return_urls_when_given() -> None:
    route = respx.post(_DeliveryOrder.payment_uri).mock(
        return_value=httpx.Response(200, json={"url": "https://pay.example.com/intent"})
    )

    assert await payment.generate_payment_intent_url(_DeliveryOrder(), return_urls=_RETURN_URLS) == "https://pay.example.com/intent"

    payload = json.loads(route.calls[0].request.content)
    assert payload["success_url"] == _RETURN_URLS["success_url"]
    assert payload["cancel_url"] == _RETURN_URLS["cancel_url"]


@respx.mock
async def test_payment_intent_url_without_return_urls_leaves_payload_unchanged() -> None:
    route = respx.post(_DeliveryOrder.payment_uri).mock(
        return_value=httpx.Response(200, json={"url": "https://pay.example.com/intent"})
    )

    await payment.generate_payment_intent_url(_DeliveryOrder())

    payload = json.loads(route.calls[0].request.content)
    assert "success_url" not in payload and "cancel_url" not in payload
