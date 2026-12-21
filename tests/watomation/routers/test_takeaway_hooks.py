"""Tests for takeaway webhook handlers covering confirmation, decline, pickup-time, and init paths.

Covers restaurant_unconfirmed/accept/decline/timedout handlers, confirmation flow
routing, pickup-time webhook + background processing, and init-takeaway-order entrypoint.

Key Functions:
  - test_handle_restaurant_timedout_updates_only_null_pickup_time_and_notifies_admins
  - test_handle_restaurant_timedout_skips_admin_notifications_when_update_matches_no_rows
  - test_handle_restaurant_unconfirmed_sends_confirmation_to_admins
  - test_handle_restaurant_accept_sends_pickup_time_to_admins
  - test_handle_restaurant_decline_cancels_payment_and_notifies_customer
  - test_handle_restaurant_decline_pay_at_rest_skips_payment_cancel
  - test_restaurant_confirmation_flow_routes_to_correct_handler
  - test_restaurant_confirmation_flow_unknown_trigger_returns_error
  - test_restaurant_confirmation_flow_no_admins_returns_error
  - test_capture_takeaway_payment_retries_only_pending_payment_intent_lookup
  - test_capture_takeaway_payment_does_not_retry_ambiguous_failure
  - test_capture_takeaway_payment_does_not_retry_transport_timeout
  - test_init_takeaway_order_requires_customer_id
  - test_format_pickup_time_display_delegates_to_fmt_uk_time
  - test_pickup_time_updated_hook_schedules_background_processing
  - test_pickup_time_updated_hook_returns_error_for_invalid_payload
  - test_pickup_time_updated_hook_schedules_admin_receipt_for_configured_auto_accept
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import respx
import pytest

from tests.fixtures.fake_supabase import FakeSupabaseResponse
from tests.fixtures.fake_wa import FakeAsyncWhatsApp
from utils_common.notify import restaurant_notifier
from utils_common.notify.restaurant_notifier import TakeawayReceipt
from watomation.routers import takeaway_hooks


class _FakeBackgroundTasks:
    def __init__(self) -> None:
        self.tasks = []

    def add_task(self, func, *args, **kwargs):
        self.tasks.append({"func": func, "args": args, "kwargs": kwargs})


def _takeaway_summary_row(**overrides):
    row = {
        "order_number": "ELAS-ABCD-1",
        "rest_id": "REST001",
        "rest_name": "Elai",
        "rest_address": "1 Test Street",
        "town": "London",
        "customer_id": "447400000000",
        "customer_name": "Test Customer",
        "status": "restaurant_confirming",
        "restaurant_confirmation_status": "restaurant_timedout",
        "rest_confirmation_code": 11,
        "pickup_time": None,
        "pickup_date": "2026-05-09",
        "rest_ref": "ELAS",
        "dt": "2026-05-09",
        "dtts": "2026-05-09T10:00:00+00:00",
    }
    row.update(overrides)
    return row


def _restaurant_master_row(**overrides):
    row = {
        "rest_id": "REST001",
        "rest_ref": "ELAS",
        "rest_name": "Elai",
        "admins": ["ADMIN01"],
        "lon": -0.1278,
        "lat": 51.5074,
    }
    row.update(overrides)
    return row


class _CaptureFoodOrder:
    order_id = "ABCD-1"
    order_number = "ELAS-ABCD-1"
    payment_uri = "https://payment.example.com/threads/thread-1/orders/ABCD-1/payment-url"
    payment_status = "requires_capture"

    async def gen_capture_payload(self) -> dict:
        return {
            "action": "collection",
            "payment_mode": "capture",
            "rest_payout": 20.0,
            "total_amount": 23.96,
            "notes": "No onions",
            "restRef": "elas",
            "items": [
                {
                    "product_name": "Matilda Cake",
                    "quantity": 4,
                    "price": 5.99,
                    "modifications": [],
                }
            ],
        }


@pytest.fixture
def pickup_defaults(monkeypatch, patch_supabase_client):
    monkeypatch.setattr(takeaway_hooks.restaurant_decision, "client_ordelo_service", patch_supabase_client)

    def register(minutes, *, inherited=True):
        patch_supabase_client.register_rpc(
            "restaurant_default_pickup_minutes",
            FakeSupabaseResponse(data=[{"minutes": minutes, "inherited": inherited}]),
        )

    register(None)
    return register


async def test_handle_restaurant_timedout_updates_only_null_pickup_time_and_notifies_admins(pickup_defaults, monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp) -> None:
    monkeypatch.setattr(takeaway_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(table="takeaway_summary", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))
    summary = takeaway_hooks.TakeawaySummaryData(**_takeaway_summary_row())

    result = await takeaway_hooks._handle_restaurant_timedout(summary, ["ADMIN01", "ADMIN02"])

    assert result["status"] == "success"
    call = patch_supabase_client.calls[-1]
    assert call.table == "takeaway_summary"
    assert call.payload["restaurant_confirmation_status"] == "auto_accept"
    assert call.filters["eq:restaurant_confirmation_status"] == "restaurant_timedout"
    assert call.filters["is:pickup_time"] == "null"
    assert [sent.kwargs["to"] for sent in patch_async_wa_client.sent[-2:]] == ["ADMIN01", "ADMIN02"]


async def test_handle_restaurant_timedout_skips_admin_notifications_when_update_matches_no_rows(pickup_defaults, monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp) -> None:
    monkeypatch.setattr(takeaway_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(table="takeaway_summary", verb="update", response=FakeSupabaseResponse(data=[]))
    summary = takeaway_hooks.TakeawaySummaryData(**_takeaway_summary_row())

    result = await takeaway_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    assert result == {"status": "skipped", "action": "auto_accept_skipped", "order_number": "ELAS-ABCD-1"}
    assert patch_async_wa_client.sent == []
    assert patch_supabase_client.calls[-1].filters["is:pickup_time"] == "null"


async def test_pickup_time_updated_hook_schedules_background_processing() -> None:
    bg = _FakeBackgroundTasks()
    payload = {
        "takeaway_summary": _takeaway_summary_row(
            status="pickup_confirmed",
            restaurant_confirmation_status="restaurant_accept",
            pickup_time="2026-05-09T12:30:00+00:00",
        ),
        "restaurant_master": _restaurant_master_row(),
    }

    result = await takeaway_hooks.pickup_time_updated_hook(bg, payload=payload)

    assert result == {"status": "success"}
    assert [task["func"] for task in bg.tasks] == [
        takeaway_hooks.capture_takeaway_payment,
        takeaway_hooks._post_pickup_time_event,
        restaurant_notifier.notify,
        takeaway_hooks.notify_overwatch,
    ]
    # Step 3 hands the notifier exactly what takeaway_admin_order_receipt used to get (WhatsApp parity).
    assert bg.tasks[2]["args"] == (
        TakeawayReceipt(
            order_number="ELAS-ABCD-1",
            pickup_time="2026-05-09T12:30:00+00:00",
            rest_name="Elai",
            admins=["ADMIN01"],
            restaurant_msg_id=None,
            rest_ref="ELAS",
        ),
    )
    assert bg.tasks[2]["kwargs"] == {}


async def test_pickup_time_updated_hook_returns_error_for_invalid_payload() -> None:
    result = await takeaway_hooks.pickup_time_updated_hook(
        SimpleNamespace(add_task=lambda *args, **kwargs: None),
        payload={"takeaway_summary": {"order_number": "ELAS-ABCD-1"}},
    )

    assert result["status"] == "error"
    assert result["order_number"] == "ELAS-ABCD-1"


@pytest.fixture
def _fake_takeaway_ledger(monkeypatch):
    from utils_common.payment_ms.payment_events import CaptureRecordOutcome, CaptureState

    events: list[tuple[str, str, str, dict | None]] = []

    async def fake_record(order_number, kind, key, payload=None):
        events.append((order_number, kind, key, payload))
        return CaptureRecordOutcome("recorded")

    async def fake_state(order_number):
        return CaptureState("none")

    monkeypatch.setattr(takeaway_hooks, "record_payment_capture", fake_record)
    monkeypatch.setattr(takeaway_hooks, "payment_capture_state", fake_state)
    return events


@respx.mock
async def test_capture_takeaway_payment_retries_only_pending_payment_intent_lookup(
    monkeypatch, _fake_takeaway_ledger,
) -> None:
    order = _CaptureFoodOrder()
    monkeypatch.setattr(
        takeaway_hooks.FoodOrder,
        "from_order_number",
        staticmethod(lambda **_: order),
    )
    sleeps: list[int] = []
    alerts: list[str] = []

    async def _sleep(delay: int) -> None:
        sleeps.append(delay)

    async def _notify(*, log_msg: str) -> None:
        alerts.append(log_msg)

    monkeypatch.setattr(takeaway_hooks.asyncio, "sleep", _sleep)
    monkeypatch.setattr(takeaway_hooks, "notify_overwatch", _notify)
    route = respx.post(order.payment_uri).mock(
        side_effect=[
            httpx.Response(
                500,
                json={
                    "error": "Failed to capture payment: failed to retrieve PaymentIntent from order number ABCD-1"
                },
            ),
            httpx.Response(
                500,
                json={
                    "error": "Failed to capture payment: failed to retrieve PaymentIntent from order number ABCD-1"
                },
            ),
            httpx.Response(200, text=""),
        ]
    )

    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) == ""
    assert sleeps == [2, 5]
    assert len(route.calls) == 3
    assert alerts == []
    payload = json.loads(route.calls[0].request.content)
    assert payload["restaurant_confirmation_code"] == "N/A"
    assert payload["action"] == "collection"
    assert payload["items"][0] == {
        "product_name": "Matilda Cake",
        "quantity": 4,
        "price": 5.99,
        "modifications": [],
    }


@respx.mock
async def test_capture_takeaway_payment_does_not_retry_ambiguous_failure(monkeypatch, _fake_takeaway_ledger) -> None:
    order = _CaptureFoodOrder()
    monkeypatch.setattr(
        takeaway_hooks.FoodOrder,
        "from_order_number",
        staticmethod(lambda **_: order),
    )
    alerts: list[str] = []

    async def _notify(*, log_msg: str) -> None:
        alerts.append(log_msg)

    monkeypatch.setattr(takeaway_hooks, "notify_overwatch", _notify)
    route = respx.post(order.payment_uri).mock(
        return_value=httpx.Response(
            500,
            json={"error": "Failed to capture payment: transfer to restaurant failed"},
        )
    )

    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) is None
    assert len(route.calls) == 1
    assert len(alerts) == 1
    assert "requires reconciliation" in alerts[0]


async def test_capture_takeaway_payment_does_not_retry_transport_timeout(monkeypatch, _fake_takeaway_ledger) -> None:
    order = _CaptureFoodOrder()
    monkeypatch.setattr(
        takeaway_hooks.FoodOrder,
        "from_order_number",
        staticmethod(lambda **_: order),
    )
    alerts: list[str] = []

    class _TimeoutClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("gateway timeout")

    async def _notify(*, log_msg: str) -> None:
        alerts.append(log_msg)

    monkeypatch.setattr(takeaway_hooks.httpx, "AsyncClient", _TimeoutClient)
    monkeypatch.setattr(takeaway_hooks, "notify_overwatch", _notify)

    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) is None
    assert len(alerts) == 1
    assert "gateway timeout" in alerts[0]


async def test_pickup_time_updated_hook_schedules_admin_receipt_for_configured_auto_accept() -> None:
    bg = _FakeBackgroundTasks()
    payload = {
        "takeaway_summary": _takeaway_summary_row(
            status="pickup_confirmed",
            restaurant_confirmation_status="auto_accept",
            rest_confirmation_method="configured_auto",
            pickup_time="2026-05-09T12:30:00+00:00",
        ),
        "restaurant_master": _restaurant_master_row(),
    }

    result = await takeaway_hooks.pickup_time_updated_hook(bg, payload=payload)

    assert result == {"status": "success"}
    assert [task["func"] for task in bg.tasks] == [
        takeaway_hooks.capture_takeaway_payment,
        takeaway_hooks._post_pickup_time_event,
        restaurant_notifier.notify,
        takeaway_hooks.notify_overwatch,
    ]
    # Step 3 hands the notifier exactly what takeaway_admin_order_receipt used to get (WhatsApp parity).
    assert bg.tasks[2]["args"] == (
        TakeawayReceipt(
            order_number="ELAS-ABCD-1",
            pickup_time="2026-05-09T12:30:00+00:00",
            rest_name="Elai",
            admins=["ADMIN01"],
            restaurant_msg_id=None,
            rest_ref="ELAS",
        ),
    )
    assert bg.tasks[2]["kwargs"] == {}


async def test_handle_restaurant_timedout_uses_rest_specific_pickup_config(
    pickup_defaults,
    monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp
) -> None:
    monkeypatch.setattr(takeaway_hooks, "client_ordelo", patch_supabase_client)
    pickup_defaults(45, inherited=False)
    patch_supabase_client.register(
        table="takeaway_summary",
        verb="update",
        response=FakeSupabaseResponse(data=[{"ok": True}]),
    )
    summary = takeaway_hooks.TakeawaySummaryData(**_takeaway_summary_row(rest_ref="SFCS"))

    result = await takeaway_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    assert result["status"] == "success"
    update_call = next(c for c in patch_supabase_client.calls if c.table == "takeaway_summary")
    assert update_call.payload["pickup_time"] == "2026-05-09T11:45:00+01:00"
    assert "45 mins" in patch_async_wa_client.sent[-1].kwargs["text"]


async def test_handle_restaurant_timedout_falls_back_to_global_pickup_config(
    pickup_defaults,
    monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp
) -> None:
    monkeypatch.setattr(takeaway_hooks, "client_ordelo", patch_supabase_client)

    pickup_defaults(20)
    patch_supabase_client.register(
        table="takeaway_summary",
        verb="update",
        response=FakeSupabaseResponse(data=[{"ok": True}]),
    )
    summary = takeaway_hooks.TakeawaySummaryData(**_takeaway_summary_row())

    await takeaway_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    update_call = next(c for c in patch_supabase_client.calls if c.table == "takeaway_summary")
    assert update_call.payload["pickup_time"] == "2026-05-09T11:20:00+01:00"


async def test_handle_restaurant_timedout_falls_back_to_hardcoded_30_minutes(
    pickup_defaults,
    monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp
) -> None:
    monkeypatch.setattr(takeaway_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(
        table="takeaway_summary",
        verb="update",
        response=FakeSupabaseResponse(data=[{"ok": True}]),
    )
    summary = takeaway_hooks.TakeawaySummaryData(**_takeaway_summary_row())

    await takeaway_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    update_call = next(c for c in patch_supabase_client.calls if c.table == "takeaway_summary")
    assert update_call.payload["pickup_time"] == "2026-05-09T11:30:00+01:00"


async def test_handle_restaurant_timedout_hands_an_exact_auto_accepted_notice_to_the_notifier(pickup_defaults, monkeypatch, patch_supabase_client) -> None:
    monkeypatch.setattr(takeaway_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(table="takeaway_summary", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))
    seen = []

    async def fake_notify(notice):
        seen.append(notice)

    monkeypatch.setattr(restaurant_notifier, "notify", fake_notify)
    summary = takeaway_hooks.TakeawaySummaryData(**_takeaway_summary_row())

    await takeaway_hooks._handle_restaurant_timedout(summary, ["ADMIN01", "ADMIN02"])

    assert len(seen) == 1
    n = seen[0]
    assert (n.order_number, n.order_type, n.admins, n.rest_ref) == ("ELAS-ABCD-1", "takeaway", ["ADMIN01", "ADMIN02"], "ELAS")
    assert n.pickup_minutes > 0 and n.pickup_display


async def test_handle_restaurant_decline_by_timeout_tells_admins_and_ops(monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp) -> None:
    monkeypatch.setattr(takeaway_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(table="takeaway_summary", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))
    notices, ops = [], []

    async def fake_notify(notice):
        notices.append(notice)

    async def fake_ops(text):
        ops.append(text)

    async def fake_cancel(order_number):
        return "cancelled"

    monkeypatch.setattr(restaurant_notifier, "notify", fake_notify)
    monkeypatch.setattr(takeaway_hooks, "alert_ops", fake_ops)
    monkeypatch.setattr(takeaway_hooks, "cancel_payment", fake_cancel)
    summary = takeaway_hooks.TakeawaySummaryData(**_takeaway_summary_row(restaurant_confirmation_status="auto_decline"))
    food_order = SimpleNamespace(order_number="ELAS-ABCD-1", payment_status="requires_payment")

    result = await takeaway_hooks._handle_restaurant_decline(summary, food_order, ["ADMIN01"], True)

    assert result["action"] == "auto_declined"
    assert notices == [restaurant_notifier.AutoDeclined("ELAS-ABCD-1", "takeaway", ["ADMIN01"], "ELAS")]
    assert "ELAS-ABCD-1" in ops[0]
    assert patch_supabase_client.calls[-1].payload["status"] == "declined"


@respx.mock
async def test_capture_takeaway_payment_lookup_retry_uses_single_operation_and_records_success(monkeypatch) -> None:
    from utils_common.payment_ms.payment_events import CaptureRecordOutcome, CaptureState
    order = _CaptureFoodOrder()
    order.recipient = "447400000000"
    order.uses_test_payment = False
    monkeypatch.setattr(takeaway_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    events = []

    async def fake_record(order_number, kind, key, payload=None):
        events.append((order_number, kind, key, payload))
        return CaptureRecordOutcome("recorded")

    async def fake_state(order_number):
        return CaptureState("none")

    async def no_sleep(_):
        return None

    alerts = []

    async def fake_notify(*, log_msg: str):
        alerts.append(log_msg)

    monkeypatch.setattr(takeaway_hooks, "record_payment_capture", fake_record)
    monkeypatch.setattr(takeaway_hooks, "payment_capture_state", fake_state)
    monkeypatch.setattr(takeaway_hooks.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(takeaway_hooks, "notify_overwatch", fake_notify)
    respx.post(order.payment_uri).mock(
        side_effect=[
            httpx.Response(500, json={"error": "failed to retrieve PaymentIntent from order number ABCD-1"}),
            httpx.Response(200, text="ok"),
        ]
    )

    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) == "ok"
    assert events == [
        ("ELAS-ABCD-1", "capture_requested", "takeaway", {}),
        ("ELAS-ABCD-1", "capture_succeeded", "takeaway", {}),
    ]
    assert alerts == []


@respx.mock
async def test_capture_takeaway_payment_definite_4xx_records_failed_and_ambiguous_writes_nothing(monkeypatch) -> None:
    from utils_common.payment_ms.payment_events import CaptureRecordOutcome, CaptureState
    order = _CaptureFoodOrder()
    order.recipient = "447400000000"
    order.uses_test_payment = False
    monkeypatch.setattr(takeaway_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    events = []

    async def fake_record(order_number, kind, key, payload=None):
        events.append((order_number, kind, key, payload))
        return CaptureRecordOutcome("recorded")

    async def fake_state(order_number):
        return CaptureState("none")

    async def fake_notify(*, log_msg: str):
        return None

    monkeypatch.setattr(takeaway_hooks, "record_payment_capture", fake_record)
    monkeypatch.setattr(takeaway_hooks, "payment_capture_state", fake_state)
    monkeypatch.setattr(takeaway_hooks, "notify_overwatch", fake_notify)
    respx.post(order.payment_uri).mock(return_value=httpx.Response(400, json={"error": "bad request"}))

    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) is None
    assert events == [
        ("ELAS-ABCD-1", "capture_requested", "takeaway", {}),
        ("ELAS-ABCD-1", "capture_failed", "takeaway", {"status_code": 400}),
    ]

    events.clear()
    respx.post(order.payment_uri).mock(return_value=httpx.Response(502, text="bad gateway"))
    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) is None
    assert events == [("ELAS-ABCD-1", "capture_requested", "takeaway", {})]


async def test_capture_takeaway_payment_pay_at_rest_writes_nothing_to_ledger(monkeypatch) -> None:
    order = _CaptureFoodOrder()
    order.payment_status = "pay_at_rest"
    monkeypatch.setattr(takeaway_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    events = []

    async def fake_record(*args, **kwargs):
        events.append(args)
        raise AssertionError("pay_at_rest must not touch capture ledger")

    async def fake_print(food_order, is_print_only=True):
        return "https://example.test/print"

    monkeypatch.setattr(takeaway_hooks, "record_payment_capture", fake_record)
    monkeypatch.setattr(takeaway_hooks, "generate_automatic_payment_url", fake_print)

    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) is None
    assert events == []


@respx.mock
async def test_capture_takeaway_payment_test_simulation_skips_provider_and_records_test_flag(monkeypatch) -> None:
    from utils_common.payment_ms.payment_events import CaptureRecordOutcome, CaptureState
    order = _CaptureFoodOrder()
    order.recipient = "447400000000"
    order.uses_test_payment = True
    monkeypatch.setattr(takeaway_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    events = []

    async def fake_record(order_number, kind, key, payload=None):
        events.append((order_number, kind, key, payload))
        return CaptureRecordOutcome("recorded")

    async def fake_state(order_number):
        return CaptureState("none")

    async def yes_test(_):
        return True

    monkeypatch.setattr(takeaway_hooks, "record_payment_capture", fake_record)
    monkeypatch.setattr(takeaway_hooks, "payment_capture_state", fake_state)
    monkeypatch.setattr(takeaway_hooks, "order_has_test_item", yes_test)

    assert await takeaway_hooks.capture_takeaway_payment(order.order_number) == "skipped_test_order"
    assert len(respx.calls) == 0
    assert events == [
        ("ELAS-ABCD-1", "capture_requested", "takeaway", {"test": True}),
        ("ELAS-ABCD-1", "capture_succeeded", "takeaway", {"test": True}),
    ]

