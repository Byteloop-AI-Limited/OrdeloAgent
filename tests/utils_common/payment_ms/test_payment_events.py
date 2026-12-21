"""Tests for the payment events inbox (plan M2).

Key Functions:
  - test_parse_stripe_checkout_session_completed
  - test_parse_body_without_event_id_uses_order_key
  - test_parse_ignores_other_event_types_and_rejects_missing_order
  - test_record_payment_authorised_calls_rpc_and_maps_outcome
  - test_record_payment_capture_uses_service_client_and_maps_results
  - test_payment_capture_state_uses_service_client_and_maps_results
"""

from __future__ import annotations

import pytest

from tests.fixtures.fake_supabase import FakeSupabaseResponse
from utils_common.payment_ms import payment_events


def _stripe_body() -> dict:
    return {
        "id": "evt_123",
        "type": "checkout.session.completed",
        "data": {"object": {
            "id": "cs_test_1",
            "payment_intent": "pi_1",
            "amount_total": 1948,
            "metadata": {"orderID": "QKZD-31", "threadID": "WEB-1"},
            "customer_details": {"email": "a@example.com"},
        }},
    }


def test_parse_stripe_checkout_session_completed() -> None:
    evt = payment_events.parse_payment_complete(_stripe_body())

    assert evt.provider_event_id == "evt_123"
    assert evt.order_id == "QKZD-31"
    assert evt.payment_intent_id == "pi_1"
    assert evt.amount_pence == 1948
    assert evt.payload == {"type": "checkout.session.completed", "session_id": "cs_test_1", "source": "stripe"}
    assert "a@example.com" not in str(evt.payload)


def test_parse_body_without_event_id_uses_order_key() -> None:
    evt = payment_events.parse_payment_complete({"data": {"object": {"metadata": {"orderID": "ABCD-1"}}}})

    assert evt.provider_event_id == "authorised:ABCD-1"
    assert evt.payment_intent_id is None
    assert evt.payload["source"] == "ordelo_or_test"


def test_parse_ignores_other_event_types_and_rejects_missing_order() -> None:
    other = _stripe_body() | {"type": "payment_intent.created"}
    assert payment_events.parse_payment_complete(other) is None

    with pytest.raises(ValueError):
        payment_events.parse_payment_complete({"data": {"object": {"metadata": {}}}})


async def test_record_payment_authorised_calls_rpc_and_maps_outcome(patch_supabase_client) -> None:
    patch_supabase_client.register_rpc(
        "record_payment_authorised",
        FakeSupabaseResponse(data={"outcome": "applied", "order": {"order_id": "QKZD-31"}}),
    )
    evt = payment_events.parse_payment_complete(_stripe_body())

    outcome = await payment_events.record_payment_authorised(evt)

    assert outcome.applied and outcome.order == {"order_id": "QKZD-31"}
    call = patch_supabase_client.rpc_calls[-1]
    assert call.payload["args"] == {
        "p_provider_event_id": "evt_123",
        "p_order_id": "QKZD-31",
        "p_payment_intent_id": "pi_1",
        "p_amount_pence": 1948,
        "p_payload": evt.payload,
    }

    patch_supabase_client.register_rpc(
        "record_payment_authorised",
        FakeSupabaseResponse(data={"outcome": "rejected_state", "payment_status": "requires_capture"}),
    )
    outcome = await payment_events.record_payment_authorised(evt)
    assert not outcome.applied
    assert outcome.payment_status == "requires_capture"


@pytest.mark.parametrize("result", ["recorded", "duplicate", "unknown_order", "invalid"])
async def test_record_payment_capture_uses_service_client_and_maps_results(monkeypatch, patch_supabase_client, result: str) -> None:
    monkeypatch.setattr(payment_events, "client_ordelo_service", patch_supabase_client)
    patch_supabase_client.register_rpc("record_payment_capture", FakeSupabaseResponse(data={"result": result}))

    outcome = await payment_events.record_payment_capture(
        "ELAS-1", payment_events.CAPTURE_REQUESTED, "delivery", {"test": True}
    )

    assert outcome.result == result
    assert outcome.recorded is (result == "recorded")
    assert outcome.duplicate is (result == "duplicate")
    call = patch_supabase_client.rpc_calls[-1]
    assert call.payload["name"] == "record_payment_capture"
    assert call.payload["args"] == {
        "p_order_number": "ELAS-1",
        "p_kind": "capture_requested",
        "p_operation_key": "delivery",
        "p_payload": {"test": True},
    }


@pytest.mark.parametrize(
    "rpc_data, expected_result, expected_at",
    [
        ({"result": "none"}, "none", None),
        ({"result": "requested", "requested_at": "2026-12-21T10:00:00+00:00"}, "requested", "2026-12-21T10:00:00+00:00"),
        ({"result": "succeeded"}, "succeeded", None),
        ({"result": "failed"}, "failed", None),
    ],
)
async def test_payment_capture_state_uses_service_client_and_maps_results(
    monkeypatch, patch_supabase_client, rpc_data: dict, expected_result: str, expected_at: str | None
) -> None:
    monkeypatch.setattr(payment_events, "client_ordelo_service", patch_supabase_client)
    patch_supabase_client.register_rpc("payment_capture_state", FakeSupabaseResponse(data=rpc_data))

    state = await payment_events.payment_capture_state("ELAS-1")

    assert state.result == expected_result
    assert state.requested_at == expected_at
    call = patch_supabase_client.rpc_calls[-1]
    assert call.payload["name"] == "payment_capture_state"
    assert call.payload["args"] == {"p_order_number": "ELAS-1"}
