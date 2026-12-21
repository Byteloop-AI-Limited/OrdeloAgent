"""Tests for delivery webhook router functions.

Router callables are invoked directly with fake background tasks and patched
side-effect helpers, covering dispatch scheduling, inflight initialization,
missed dispatch updates, timeout notifications, availability fan-out, and
restaurant confirmation routing.

Key Functions:
  - test_wa_send_delivery_dispatch_request_to_rider_builds_accept_decline_buttons
  - test_delivery_dispatch_hook_empty_and_dummy_town_scheduling
  - test_delivery_inflight_graph_init_hook_schedules_core_background_tasks
  - test_notify_missed_dispatches_hook_updates_dispatches_and_schedules_messages
  - test_notify_food_ready_for_pickup_schedules_rider_agent
  - test_notify_food_ready_for_pickup_skips_once_food_is_picked_up
  - test_notify_food_ready_for_pickup_skips_when_progress_unknown
  - test_delivery_timedout_answers_before_any_side_effect
  - test_delivery_timedout_notifies_admins_and_posts_non_test_event
  - test_delivery_timedout_refired_webhook_sends_everything_once
  - test_delivery_timedout_claim_error_fails_open
  - test_delivery_timedout_tells_admins_for_configured_auto_accept_too
  - test_check_rider_allocation_status_returns_summary_status
  - test_shift_and_admin_availability_hooks_schedule_background_processing
  - test_restaurant_confirmation_flow_routes_and_validates_payload
  - test_restaurant_confirmation_flow_routes_pickuptime_adjusted
  - test_handle_restaurant_pickuptime_adjusted_notifies_inflight_rider
  - test_handle_restaurant_pickuptime_adjusted_skips_when_no_inflight
  - test_handle_restaurant_pickuptime_adjusted_skips_once_food_is_picked_up
  - test_handle_restaurant_pickuptime_adjusted_skips_when_progress_unknown
  - test_rider_pickup_alerts_hook_schedules_background_processing
  - test_rider_pickup_alerts_hook_ignores_empty_payload
  - test_process_rider_pickup_alerts_drives_agent_with_offset_cue
  - test_process_rider_pickup_alerts_skips_once_food_is_picked_up
  - test_process_rider_pickup_alerts_skips_when_progress_unknown
  - test_process_rider_pickup_alerts_isolates_a_failing_alert
  - test_process_rider_pickup_alerts_in_transit_runs_agent_when_picked_up
  - test_process_rider_pickup_alerts_in_transit_skipped_while_awaiting_pickup
  - test_process_rider_pickup_alerts_unknown_phase_is_skipped
  - test_process_rider_pickup_alerts_missing_phase_defaults_to_awaiting_pickup
  - test_process_rider_pickup_alerts_ops_audience_escalates_instead_of_running_agent
  - test_process_rider_pickup_alerts_ops_audience_skipped_on_phase_mismatch
  - test_process_rider_pickup_alerts_unknown_audience_is_skipped
  - test_process_rider_pickup_alerts_missing_audience_defaults_to_rider
  - test_process_rider_pickup_alerts_rest_admins_audience_messages_admins_not_agent_or_overwatch
  - test_process_rider_pickup_alerts_rest_admins_audience_skipped_on_phase_mismatch
  - test_process_rider_pickup_alerts_three_audiences_on_one_tick_are_all_delivered
  - test_process_rider_pickup_alerts_sends_to_the_rider_on_the_live_inflight_row
  - test_handle_restaurant_decline_is_terminal_cancels_payment_and_tells_whatsapp_customer
  - test_handle_restaurant_decline_pay_at_rest_skips_payment_cancel
  - test_handle_restaurant_decline_by_timeout_tells_admins_and_ops_after_the_customer
  - test_handle_restaurant_decline_by_an_admin_sends_no_timeout_notice
  - test_restaurant_confirmation_flow_routes_auto_decline_even_with_no_admins
  - test_restaurant_confirmation_flow_admin_decline_is_not_flagged_as_timeout
  - test_handle_restaurant_decline_web_customer_gets_event_not_a_whatsapp_message
  - test_handle_restaurant_decline_web_customer_queues_release_when_cancel_fails
  - test_handle_restaurant_decline_survives_payment_cancel_exception
  - test_handle_restaurant_timedout_uses_rest_specific_delivery_pickup_config
  - test_handle_restaurant_timedout_falls_back_to_global_delivery_pickup_config
  - test_handle_restaurant_timedout_falls_back_to_hardcoded_30_minutes_delivery
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

import httpx
import pytest
import respx

from ordelo.rider_messaging import DispatchChannel, use_messenger
from ordelo.rider_messaging.fake import RecordingRiderMessenger
from ordelo_datamodels.delivery_pymodels import DeliverySummary
from utils_common.notify import restaurant_notifier
from utils_common.notify.restaurant_notifier import AutoAccepted, AutoDeclined, KitchenReceipt, RiderAlert
from watomation.routers import delivery_hooks
from ordelo.delivery_progress import DeliveryProgress
from tests.fixtures.fake_supabase import FakeSupabaseResponse
from tests.fixtures.fake_wa import FakeAsyncWhatsApp


@pytest.fixture(autouse=True)
def cue_clears(monkeypatch):
    """Records clear_pickup_alert_cue calls and keeps them off the real DB pool.

    The router disarms the single-use pickup-alert cue after every rider run, which
    otherwise opens a live graph checkpointer and hangs the suite.
    """
    calls = []

    async def _clear(recipient, **_kwargs):  # dispatch_id= since R2 (the alert names its dispatch)
        calls.append(recipient)

    monkeypatch.setattr(delivery_hooks, "clear_pickup_alert_cue", _clear)
    return calls


@pytest.fixture(autouse=True)
def normal_dispatch_audience(monkeypatch):
    async def allowed(*args):
        return True
    monkeypatch.setattr(delivery_hooks, "rider_dispatch_allowed", allowed)


class _FakeBackgroundTasks:
    def __init__(self) -> None:
        self.tasks = []

    def add_task(self, func, *args, **kwargs):
        self.tasks.append({"func": func, "args": args, "kwargs": kwargs})


def _progress(state: DeliveryProgress, row: dict | None = None):
    async def _check(**_kwargs):
        return state, row

    return _check


def _progress_by_order(state: DeliveryProgress, rows_by_order: dict):
    """Progress stub that resolves a different inflight row per order.

    The flat _progress() helper returns one fixed row for every call, which
    papers over a distinction the router now depends on: it takes the recipient
    from the live progress row rather than the payload, so an order re-dispatched
    between the sweep and the background task reaches the new rider.
    """

    async def _check(**kwargs):
        return state, rows_by_order.get(kwargs.get("order_number"))

    return _check


def _summary_row(**overrides):
    row = {
        "order_number": "ELAS-ABCD-1",
        "rest_id": "REST001",
        "rest_name": "Elai",
        "rest_lon": -0.1278,
        "rest_lat": 51.5074,
        "rest_address": "1 Test Street",
        "town": "London",
        "customer_id": "447400000000",
        "customer_name": "Test Customer",
        "customer_lon": -0.1378,
        "customer_lat": 51.5174,
        "customer_address": "2 Customer Road",
        "status": "assigned",
        "restaurant_confirmation_status": "restaurant_unconfirmed",
        "rest_confirmation_code": 11,
        "cust_confirmation_code": 22,
        "pickup_time": datetime(2026, 5, 9, 12, 30, tzinfo=timezone.utc),
        "pickup_date": date(2026, 5, 9),
        "rest_ref": "ELAS",
        "dt": date(2026, 5, 9),
        "dtts": datetime(2026, 5, 9, 10, 0, tzinfo=timezone.utc),
        "distance": 2.3,
        "rider_payout": 5.5,
        "vehicle_type": "bike",
    }
    row.update(overrides)
    return row


def _restaurant_payload(trigger_reason="restaurant_unconfirmed", admins=None):
    admins = ["ADMIN01"] if admins is None else admins
    delivery_summary = {
        **_summary_row(),
        "pickup_time": None,
        "pickup_date": "2026-05-09",
        "dt": "2026-05-09",
        "dtts": "2026-05-09T10:00:00+00:00",
    }
    return {
        "trigger_reason": trigger_reason,
        "delivery_summary": delivery_summary,
        "restaurant_master": {
            "rest_id": "REST001",
            "rest_ref": "ELAS",
            "rest_name": "Elai",
            "admins": admins,
            "lon": -0.1278,
            "lat": 51.5074,
        },
        "food_order": {
            "order_id": "ABCD-1",
            "order_number": "ELAS-ABCD-1",
            "recipient": "447400000000",
            "thread_id": "thread-1",
            "action": "delivery",
            "total_price": 20.0,
            "payment_status": "requires_payment",
        },
        "order_items": [
            {"order_id": "ABCD-1", "sku": "burger", "quantity": 2, "price": 5.0, "product_name": "Burger"}
        ],
    }


async def test_wa_send_delivery_dispatch_request_to_rider_builds_accept_decline_buttons(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    # The dispatch row says WhatsApp (stamped from rider_master at INSERT, D44): the old message, byte for byte.
    patch_supabase_client.register(table="delivery_dispatch", verb="select", response=FakeSupabaseResponse(data=[
        {"dispatch_id": 10, "rider_id": "RIDER01", "channel": "whatsapp", "channel_msg_ref": None, "order_number": "ELAS-ABCD-1", "status": "unassigned"}
    ]))
    await delivery_hooks.wa_send_delivery_dispatch_request_to_rider("RIDER01", _summary_row(), 10, _async_wa_client=fake_async_wa)

    sent = fake_async_wa.sent[-1]
    assert sent.kwargs["to"] == "RIDER01"
    assert "2.3 miles" in sent.kwargs["header"]
    payloads = [json.loads(button.callback_data) for button in sent.kwargs["buttons"]]
    assert {payload["status"] for payload in payloads} == {"accepted", "declined"}
    # The offer's MsgRef (the wamid) is stored on the dispatch for later edits / threading (D49).
    assert patch_supabase_client.calls[-1].payload == {"channel_msg_ref": "wamid.send_message.1"}


async def test_dispatch_request_on_a_telegram_dispatch_goes_to_the_rider_bot(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    fake = RecordingRiderMessenger(channel="telegram")
    patch_supabase_client.register(table="delivery_dispatch", verb="update", response=FakeSupabaseResponse(data=[]))
    with use_messenger(fake):
        await delivery_hooks.wa_send_delivery_dispatch_request_to_rider("RIDER01", _summary_row(), 10, _async_wa_client=fake_async_wa)
    assert fake_async_wa.sent == []
    [(method, kwargs)] = fake.calls
    assert method == "offer_job" and kwargs["offer"].dispatch_id == 10 and kwargs["offer"].order_number == "ELAS-ABCD-1"
    assert patch_supabase_client.calls[-1].payload == {"channel_msg_ref": "fake:1"}


async def test_delivery_dispatch_hook_empty_and_dummy_town_scheduling(monkeypatch) -> None:
    bg = _FakeBackgroundTasks()
    assert await delivery_hooks.delivery_dispatch_hook(bg, payload={}) == {"status": "success"}
    classified = []
    reads = []
    async def marker(order_number):
        classified.append(order_number)
        return order_number == "ELAS-TEST-1"
    async def dummy_riders():
        reads.append(True)
        return frozenset({"OPS-RIDER"})
    monkeypatch.setattr(delivery_hooks, "order_has_test_item", marker)
    monkeypatch.setattr(delivery_hooks, "read_dummy_riders", dummy_riders)
    payload = {"bulk_dispatch": [
        {**_summary_row(order_number="ELAS-TEST-1", customer_id="W-ANON"), "rider_id": "OTHER", "dispatch_id": 1},
        {**_summary_row(order_number="ELAS-TEST-1", customer_id="W-ANON"), "rider_id": "OPS-RIDER", "dispatch_id": 2},
        {**_summary_row(order_number="ELAS-LIVE-1", customer_id="OPS-RIDER"), "rider_id": "RIDER02", "dispatch_id": 3},
    ]}
    assert await delivery_hooks.delivery_dispatch_hook(bg, payload=payload) == {"status": "success"}
    assert [t["kwargs"]["recipient"] for t in bg.tasks] == ["OPS-RIDER", "RIDER02"]
    assert classified == ["ELAS-TEST-1", "ELAS-LIVE-1"]
    assert len(reads) == 1


async def test_dispatch_unknown_order_does_not_send_or_block_other_orders(monkeypatch):
    async def marker(number):
        if number == "UNKNOWN":
            raise RuntimeError("lookup failed")
        return False
    monkeypatch.setattr(delivery_hooks, "order_has_test_item", marker)
    bg = _FakeBackgroundTasks()
    await delivery_hooks.delivery_dispatch_hook(bg, payload={"bulk_dispatch": [
        {**_summary_row(order_number=n), "rider_id": "RIDER", "dispatch_id": i}
        for i,n in enumerate(["UNKNOWN", "ELAS-LIVE-1"])
    ]})
    assert len(bg.tasks) == 1
    assert bg.tasks[0]["kwargs"]["delivery_summary"]["order_number"] == "ELAS-LIVE-1"


async def test_blocked_stale_dispatch_and_missed_notice_never_send(monkeypatch, fake_async_wa):
    async def blocked(*args):
        return False
    monkeypatch.setattr(delivery_hooks, "rider_dispatch_allowed", blocked)
    monkeypatch.setattr(delivery_hooks, "_async_wa_client", fake_async_wa)
    await delivery_hooks.wa_send_delivery_dispatch_request_to_rider("OTHER", _summary_row(), 10, _async_wa_client=fake_async_wa)
    await delivery_hooks._send_missed_dispatch_if_allowed("ELAS-ABCD-1", "OTHER", "missed")
    assert fake_async_wa.sent == []


async def test_missed_notice_whatsapp_text_unchanged_telegram_offer_edited(monkeypatch, fake_async_wa):
    async def allowed(*args):
        return True

    monkeypatch.setattr(delivery_hooks, "rider_dispatch_allowed", allowed)
    monkeypatch.setattr(delivery_hooks, "_async_wa_client", fake_async_wa)
    channels = {
        1: DispatchChannel(1, "RIDER_WA", "whatsapp", None, "wamid.1", "ELAS-ABCD-1", "accepted"),
        2: DispatchChannel(2, "RIDER_TG", "telegram", 555, "tg:555:9", "ELAS-ABCD-1", "accepted"),
    }

    async def fake_dc(dispatch_id):
        return channels.get(dispatch_id)

    monkeypatch.setattr(delivery_hooks, "dispatch_channel", fake_dc)
    fake = RecordingRiderMessenger(channel="telegram")
    with use_messenger(fake):
        await delivery_hooks._send_missed_dispatch_if_allowed("ELAS-ABCD-1", "RIDER_WA", "missed text", dispatch_id=1)
        await delivery_hooks._send_missed_dispatch_if_allowed("ELAS-ABCD-1", "RIDER_TG", "missed text", dispatch_id=2)
    assert [s.kwargs for s in fake_async_wa.sent] == [{"to": "RIDER_WA", "text": "missed text"}]
    assert fake.calls == [("offer_closed", {"ref": "tg:555:9", "order_number": "ELAS-ABCD-1", "reason": "taken"})]


class _JsonRequest:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


async def test_close_threads_closes_a_dispatch_thread_exactly_and_legacy_threads_as_before(monkeypatch, patch_pg_pool, fake_async_wa):
    """R2: a rider dispatch thread is closed by id and the goodbye goes out on the job's channel; others are unchanged."""
    from ordelo.agents.rider_threads import RiderThread

    monkeypatch.setattr(delivery_hooks, "_async_wa_client", fake_async_wa)
    threads = {"ORDELO-dispatch-7": RiderThread("ORDELO-dispatch-7", "RIDER_TG", dispatch_id=7, channel="telegram", tcid=555)}
    closed, made_inactive = [], []

    async def describe(thread_id):
        return threads.get(thread_id)

    async def close(thread_id):
        closed.append(thread_id)
        return True

    class _Handler:
        def __init__(self, pool):
            pass

        async def make_threads_inactive(self, recipient):
            made_inactive.append(recipient)

    monkeypatch.setattr(delivery_hooks.rider_threads, "describe", describe)
    monkeypatch.setattr(delivery_hooks.rider_threads, "close", close)
    monkeypatch.setattr("utils_common.thread_management.ThreadHandler", _Handler)
    fake = RecordingRiderMessenger(channel="telegram")
    with use_messenger(fake):
        out = await delivery_hooks.close_threads(_JsonRequest([
            {"thread_id": "ORDELO-dispatch-7", "recipient": "RIDER_TG"},
            {"thread_id": "ORDELO-uuid-legacy", "recipient": "RIDER_WA"},
        ]))
    assert out == {"status": "success", "processed_count": 2}
    assert closed == ["ORDELO-dispatch-7"] and made_inactive == ["RIDER_WA"]
    assert fake.texts == [delivery_hooks._GOODBYE_TEXT]
    assert [s.kwargs for s in fake_async_wa.sent] == [{"to": "RIDER_WA", "text": delivery_hooks._GOODBYE_TEXT}]


async def test_delivery_inflight_graph_init_hook_schedules_core_background_tasks() -> None:
    bg = _FakeBackgroundTasks()
    payload = {
        "delivery_inflight": [{"dispatch_id": 10}],
        "delivery_summary": _summary_row(),
        "rider_master": {"rider_id": "RIDER01", "rider_name": "Bas"},
    }

    result = await delivery_hooks.delivery_inflight_graph_init_hook(bg, payload=payload)

    assert result == {"status": "success"}
    from channels.telegram.rider.commands import sync_rider_menu

    assert [task["func"] for task in bg.tasks] == [
        sync_rider_menu,
        delivery_hooks.capture_delivery_payment,
        delivery_hooks.post_rider_event_inflight,
        restaurant_notifier.notify,
        delivery_hooks.init_ordelo_graph,
        delivery_hooks.dispatch_actions.close_open_offers,
        delivery_hooks.notify_overwatch,
    ]
    assert bg.tasks[0]["args"] == ("RIDER01",)
    assert bg.tasks[4]["kwargs"]["rider_id"] == "RIDER01"
    # D49: unanswered Telegram offers of this order become "Taken by another rider"; the winner's "The job is yours".
    assert bg.tasks[5]["args"] == ("ELAS-ABCD-1", "taken")
    assert bg.tasks[5]["kwargs"] == {"statuses": ("unassigned",), "winner_dispatch_id": 10}
    # Step 3 hands the notifier exactly what admin_order_reciept used to get (WhatsApp parity), plus the dispatch id for Telegram.
    assert bg.tasks[3]["args"] == (
        KitchenReceipt(
            delivery_summary=DeliverySummary(**_summary_row()),
            rider_master={"rider_id": "RIDER01", "rider_name": "Bas"},
            dispatch_id=10,
        ),
    )
    assert bg.tasks[3]["kwargs"] == {}


async def test_notify_missed_dispatches_hook_updates_dispatches_and_schedules_messages(monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp) -> None:
    monkeypatch.setattr(delivery_hooks, "client", patch_supabase_client)
    patch_supabase_client.register(table="delivery_dispatch", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))
    bg = _FakeBackgroundTasks()

    result = await delivery_hooks.notify_missed_dispatches_hook(
        bg,
        payload={"missed_dispatches": [{"order_number": "ELAS-ABCD-1", "dispatches": [{"rider_id": "RIDER01", "dispatch_id": 10}]}]},
    )

    assert result == {"status": "success"}
    assert bg.tasks[0]["kwargs"]["to"] == "RIDER01"
    assert patch_supabase_client.calls[-1].filters["in:dispatch_id"] == [10]


async def test_notify_food_ready_for_pickup_schedules_rider_agent(monkeypatch) -> None:
    bg = _FakeBackgroundTasks()
    monkeypatch.setattr(delivery_hooks, "check_delivery_progress", _progress(DeliveryProgress.AWAITING_PICKUP))

    result = await delivery_hooks.notify_food_ready_for_pickup("RIDER01", bg, payload={"restaurant_name": "Elai"})

    assert result["status"] == "success"
    assert bg.tasks[0]["func"] == delivery_hooks.run_rider_agent_w_custom_msg
    assert "Elai" in bg.tasks[0]["kwargs"]["system_msg"]


async def test_notify_food_ready_for_pickup_skips_once_food_is_picked_up(monkeypatch) -> None:
    bg = _FakeBackgroundTasks()
    monkeypatch.setattr(delivery_hooks, "check_delivery_progress", _progress(DeliveryProgress.PICKED_UP))

    result = await delivery_hooks.notify_food_ready_for_pickup("RIDER01", bg, payload={"restaurant_name": "Elai"})

    assert result["status"] == "skipped"
    assert result["action"] == "picked_up"
    assert bg.tasks == []


async def test_notify_food_ready_for_pickup_skips_when_progress_unknown(monkeypatch) -> None:
    # The only caller (restaurant-agent runtime, in the sibling repo) never
    # inspects the response, so a read failure returns "skipped" like every
    # other non-awaiting-pickup outcome rather than raising -- see the
    # docstring on notify_food_ready_for_pickup.
    bg = _FakeBackgroundTasks()
    monkeypatch.setattr(delivery_hooks, "check_delivery_progress", _progress(DeliveryProgress.UNKNOWN))

    result = await delivery_hooks.notify_food_ready_for_pickup("RIDER01", bg, payload={"restaurant_name": "Elai"})

    assert result["status"] == "skipped"
    assert result["action"] == "unknown"
    assert bg.tasks == []


class _NoRiderEnv:
    """Fakes for handle_no_rider_found: the claim RPC (claim_delivery_hook contract), capture state, customer event and offer close."""

    def __init__(self) -> None:
        self.claims: set[tuple[str, str]] = set()
        self.claim_error: Exception | None = None
        self.capture_state: str = "none"
        self.capture_state_error: Exception | None = None
        self.customer_events: list[tuple[str, bool]] = []
        self.closed_offers: list[tuple] = []

    async def claim(self, order_number, hook):
        from ordelo.delivery_hook_claims import HookClaim
        if self.claim_error is not None:
            return HookClaim("error")  # the wrapper fails open on an RPC error
        key = (order_number, hook)
        if key in self.claims:
            return HookClaim("duplicate")
        self.claims.add(key)
        return HookClaim("claimed")

    async def get_capture_state(self, order_number):
        from utils_common.payment_ms.payment_events import CaptureState
        if self.capture_state_error is not None:
            raise self.capture_state_error
        return CaptureState(result=self.capture_state)

    async def post_delivery_timedout(self, delivery_summary, *, payment_cancelled):
        self.customer_events.append((delivery_summary["order_number"], payment_cancelled))

    async def close_open_offers(self, order_number, reason, *, statuses):
        self.closed_offers.append((order_number, reason, statuses))


@pytest.fixture
def no_rider(monkeypatch) -> _NoRiderEnv:
    env = _NoRiderEnv()
    monkeypatch.setattr(delivery_hooks, "claim_delivery_hook", env.claim)
    monkeypatch.setattr(delivery_hooks, "payment_capture_state", env.get_capture_state)
    monkeypatch.setattr(delivery_hooks, "post_delivery_timedout", env.post_delivery_timedout)
    monkeypatch.setattr(delivery_hooks.dispatch_actions, "close_open_offers", env.close_open_offers)
    return env


async def _timedout(row: dict) -> dict:
    """Call the route, check it only scheduled handle_no_rider_found, then run that task."""
    bg = _FakeBackgroundTasks()
    result = await delivery_hooks.delivery_timedout(bg, payload={"delivery_summary": [row]})
    assert [t["func"] for t in bg.tasks] == [delivery_hooks.handle_no_rider_found]
    for task in bg.tasks:
        await task["func"](*task["args"], **task["kwargs"])
    return result


async def test_delivery_timedout_answers_before_any_side_effect(monkeypatch, no_rider) -> None:
    """The trigger's http_post (5 s, inside the cron transaction) must never wait on payment or notices."""
    async def boom(*_a, **_k):
        raise AssertionError("side effect ran before the route answered")

    monkeypatch.setattr(delivery_hooks, "cancel_payment", boom)
    monkeypatch.setattr(delivery_hooks, "notify_overwatch", boom)
    monkeypatch.setattr(restaurant_notifier, "notify", boom)
    bg = _FakeBackgroundTasks()

    result = await delivery_hooks.delivery_timedout(bg, payload={"delivery_summary": [_summary_row()]})

    assert result == {"status": "success"}
    assert [t["func"] for t in bg.tasks] == [delivery_hooks.handle_no_rider_found]
    assert no_rider.claims == set()


async def test_delivery_timedout_notifies_admins_and_posts_non_test_event(monkeypatch, no_rider) -> None:
    async def _fake_cancel(order_number):
        return "cancelled"

    monkeypatch.setattr(delivery_hooks, "cancel_payment", _fake_cancel)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: ["ADMIN01", "ADMIN02"]))
    notices = _capture_rest_admin_alerts(monkeypatch)
    overwatch = _capture_overwatch(monkeypatch)

    result = await _timedout(_summary_row(order_number="ELAS-ABCD-1"))

    assert result == {"status": "success"}
    assert notices == [delivery_hooks.NoRiderFound("ELAS-ABCD-1", ["ADMIN01", "ADMIN02"], "ELAS")]
    assert len(overwatch) == 1 and "ELAS-ABCD-1" in overwatch[0] and "released" in overwatch[0]
    assert no_rider.customer_events == [("ELAS-ABCD-1", True)]
    # D49: Telegram offers still open (never answered, or accepted but never assigned) become "Offer expired".
    assert no_rider.closed_offers == [("ELAS-ABCD-1", "expired", ("unassigned", "accepted"))]


async def test_delivery_timedout_refired_webhook_sends_everything_once(monkeypatch, no_rider) -> None:
    """ELAS-GKSH-28: the cron re-fired the hook 12 times; only the first request may act."""
    cancels = []

    async def _fake_cancel(order_number):
        cancels.append(order_number)
        return "cancelled" if len(cancels) == 1 else None  # a repeat cancel fails: already cancelled

    monkeypatch.setattr(delivery_hooks, "cancel_payment", _fake_cancel)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: ["ADMIN01"]))
    notices = _capture_rest_admin_alerts(monkeypatch)
    overwatch = _capture_overwatch(monkeypatch)

    for _ in range(3):
        await _timedout(_summary_row(order_number="ELAS-GKSH-28"))

    assert cancels == ["ELAS-GKSH-28"]
    assert len(notices) == 1
    assert len(overwatch) == 1 and "released" in overwatch[0]
    assert no_rider.customer_events == [("ELAS-GKSH-28", True)]
    assert len(no_rider.closed_offers) == 1


async def test_delivery_timedout_claim_error_fails_open(monkeypatch, no_rider) -> None:
    """If the claim RPC cannot be reached the kitchen is still told (a duplicate beats a kitchen still cooking)."""
    async def _fake_cancel(order_number):
        return "cancelled"

    no_rider.claim_error = RuntimeError("supabase down")
    monkeypatch.setattr(delivery_hooks, "cancel_payment", _fake_cancel)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: ["ADMIN01"]))
    notices = _capture_rest_admin_alerts(monkeypatch)
    overwatch = _capture_overwatch(monkeypatch)

    await _timedout(_summary_row(order_number="ELAS-ABCD-1"))

    assert len(notices) == 1 and len(overwatch) == 1
    assert no_rider.customer_events == [("ELAS-ABCD-1", True)]


async def test_delivery_timedout_forwards_unconfirmed_cancellation(monkeypatch, no_rider) -> None:
    async def _fake_cancel(order_number):
        return None

    monkeypatch.setattr(delivery_hooks, "cancel_payment", _fake_cancel)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: []))
    _capture_rest_admin_alerts(monkeypatch)
    overwatch = _capture_overwatch(monkeypatch)

    await _timedout(_summary_row(order_number="ELAS-ABCD-1"))

    assert no_rider.customer_events == [("ELAS-ABCD-1", False)]
    assert "release queued" in overwatch[0]


async def test_delivery_timedout_admin_lookup_failure_still_notifies(monkeypatch, no_rider):
    async def cancel(order_number):
        return "cancelled"

    def fail(rest_ref):
        raise RuntimeError("admin lookup failed")

    monkeypatch.setattr(delivery_hooks, "cancel_payment", cancel)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", fail)
    notices, overwatch = _capture_rest_admin_alerts(monkeypatch), _capture_overwatch(monkeypatch)
    result = await _timedout(_summary_row(order_number="ELAS-ABCD-1", restaurant_msg_id="wamid.card"))
    assert result == {"status": "success"}
    assert notices == [delivery_hooks.NoRiderFound("ELAS-ABCD-1", [], "ELAS", "wamid.card")]
    assert len(overwatch) == 1
    assert no_rider.customer_events == [("ELAS-ABCD-1", True)] and len(no_rider.closed_offers) == 1


async def test_delivery_timedout_admin_notice_failure_still_tells_overwatch_and_customer(monkeypatch, no_rider):
    async def cancel(order_number):
        return "cancelled"

    async def notify_fails(notice):
        raise RuntimeError("telegram down")

    monkeypatch.setattr(delivery_hooks, "cancel_payment", cancel)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", lambda _: ["A1"])
    monkeypatch.setattr(restaurant_notifier, "notify", notify_fails)
    overwatch = _capture_overwatch(monkeypatch)
    await _timedout(_summary_row(order_number="ELAS-ABCD-1"))
    assert len(overwatch) == 1
    assert no_rider.customer_events == [("ELAS-ABCD-1", True)] and len(no_rider.closed_offers) == 1


async def test_delivery_timedout_test_order_still_tells_admins(monkeypatch, no_rider):
    async def cancel(order_number):
        return "skipped_test_order"

    monkeypatch.setattr(delivery_hooks, "cancel_payment", cancel)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", lambda _: ["A1"])
    notices = _capture_rest_admin_alerts(monkeypatch)
    _capture_overwatch(monkeypatch)
    await _timedout(_summary_row(order_number="STRK-TEST-1"))
    assert notices == [delivery_hooks.NoRiderFound("STRK-TEST-1", ["A1"], "STRK")]
    assert no_rider.customer_events == []
    assert no_rider.closed_offers == [("STRK-TEST-1", "expired", ("unassigned", "accepted"))]


async def test_delivery_timedout_tells_admins_for_configured_auto_accept_too(
    monkeypatch, patch_async_wa_client: FakeAsyncWhatsApp, no_rider
) -> None:
    async def _fake_cancel(order_number):
        return "cancelled"

    monkeypatch.setattr(delivery_hooks, "cancel_payment", _fake_cancel)
    monkeypatch.setattr(
        delivery_hooks.RestaurantMaster,
        "get_admins_for",
        classmethod(lambda cls, rest_ref: ["ADMIN01"]),
    )
    overwatch = _capture_overwatch(monkeypatch)

    result = await _timedout(_summary_row(rest_confirmation_method="configured_auto"))

    assert result == {"status": "success"}
    assert patch_async_wa_client.sent[-1].kwargs["text"].startswith("*❌ No rider found")
    assert len(overwatch) == 1  # overwatch is told for configured auto-accept orders too
    assert no_rider.customer_events == [("ELAS-ABCD-1", True)]


@respx.mock
async def test_timeout_webhook_serialises_verified_payment_cancellation(monkeypatch, inline_notifier) -> None:
    async def _webhook_url(rest_ref, webhook_type):
        assert (rest_ref, webhook_type) == ("ELAS", "delivery-timedout")
        return "https://rest.example.com/delivery-timedout"

    inline_notifier.webhook = _webhook_url
    route = respx.post("https://rest.example.com/delivery-timedout").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )

    await delivery_hooks.post_delivery_timedout(
        {"order_number": "ELAS-ABCD-1"}, payment_cancelled=True
    )

    assert route.called
    assert json.loads(route.calls.last.request.content)["payment_cancelled"] is True


async def test_check_rider_allocation_status_returns_summary_status(monkeypatch, patch_supabase_client) -> None:
    monkeypatch.setattr(delivery_hooks, "client", patch_supabase_client)
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[{"status": "unassigned"}]))

    assert await delivery_hooks.check_rider_allocation_status("ELAS-ABCD-1") == {"delivery_summary_status": "unassigned"}


async def test_shift_and_admin_availability_hooks_schedule_background_processing(patch_supabase_client) -> None:
    # The UPDATE is filtered to WhatsApp riders (R5); only the rows it switched off are asked.
    patch_supabase_client.register(table="rider_master", verb="update",
                                   response=FakeSupabaseResponse(data=[{"rider_id": "RIDER01"}]))
    bg = _FakeBackgroundTasks()
    result = await delivery_hooks.shift_availability_enquiry_hook(
        payload={"event_type": "shift", "riders": [{"rider_id": "RIDER01", "rider_name": "Bas"},
                                                   {"rider_id": "TGRIDER", "rider_name": "Tom"}]},
        background_tasks=bg,
    )
    assert result == {"status": "success", "riders_scheduled": 1}
    update = patch_supabase_client.calls[-1]
    assert update.payload["is_in_shift"] is False and update.filters["eq:channel"] == "whatsapp"
    assert bg.tasks[-1]["func"] == delivery_hooks._process_shift_availability
    assert bg.tasks[-1]["args"][0] == [{"rider_id": "RIDER01", "rider_name": "Bas"}]

    bg2 = _FakeBackgroundTasks()
    result = await delivery_hooks.admin_availability_enquiry_hook(
        payload={
            "event_type": "admin",
            "restaurant_admins": {
                "ELAS": ["ADMIN01", "ADMIN02"],
                "BNAT": ["ADMIN02", "ADMIN03"],
            },
        },
        background_tasks=bg2,
    )
    assert result == {"status": "success", "admins_scheduled": 3}
    assert bg2.tasks[-1]["func"] == delivery_hooks._process_admin_availability
    assert bg2.tasks[-1]["args"][0] == {
        "ADMIN01": ["ELAS"],
        "ADMIN02": ["ELAS", "BNAT"],
        "ADMIN03": ["BNAT"],
    }


async def test_restaurant_confirmation_flow_routes_and_validates_payload() -> None:
    bg = _FakeBackgroundTasks()
    result = await delivery_hooks.restaurant_confirmation_flow(bg, payload=_restaurant_payload("restaurant_accept"))
    assert result["status"] == "accepted"
    assert bg.tasks[0]["func"] == delivery_hooks._handle_restaurant_accept

    result = await delivery_hooks.restaurant_confirmation_flow(_FakeBackgroundTasks(), payload=_restaurant_payload("restaurant_unknown"))
    assert result["status"] == "error"
    assert "Unknown trigger_reason" in result["message"]

    result = await delivery_hooks.restaurant_confirmation_flow(_FakeBackgroundTasks(), payload=_restaurant_payload("restaurant_accept", admins=[]))
    assert result == {"status": "error", "message": "No restaurant contacts", "order_number": "ELAS-ABCD-1"}


async def test_restaurant_confirmation_flow_routes_pickuptime_adjusted() -> None:
    bg = _FakeBackgroundTasks()
    result = await delivery_hooks.restaurant_confirmation_flow(
        bg, payload=_restaurant_payload("restaurant_pickuptime_adjusted")
    )
    assert result["status"] == "accepted"
    assert bg.tasks[0]["func"] == delivery_hooks._handle_restaurant_pickuptime_adjusted


def _adjusted_summary():
    from watomation.routers.delivery_hooks import DeliverySummaryData

    return DeliverySummaryData(**{
        **_summary_row(),
        "pickup_time": "2026-05-09T11:40:00+00:00",
        "pickup_date": "2026-05-09",
        "dt": "2026-05-09",
        "dtts": "2026-05-09T10:00:00+00:00",
    })


async def test_handle_restaurant_pickuptime_adjusted_notifies_inflight_rider(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    result = await delivery_hooks._handle_restaurant_pickuptime_adjusted(_adjusted_summary())

    assert result["status"] == "success"
    assert calls[0]["recipient"] == "RIDER01"
    assert calls[0]["state_update_dict"]["pickup_time"] == "2026-05-09T11:40:00+00:00"
    assert "notify_pickup_time_adjusted" in calls[0]["system_msg"]


async def test_handle_restaurant_pickuptime_adjusted_skips_when_no_inflight(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks, "check_delivery_progress", _progress(DeliveryProgress.NOT_IN_PROGRESS)
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    result = await delivery_hooks._handle_restaurant_pickuptime_adjusted(_adjusted_summary())

    assert result["status"] == "skipped"
    assert result["action"] == "no_inflight_rider"
    assert calls == []


async def test_handle_restaurant_pickuptime_adjusted_skips_once_food_is_picked_up(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.PICKED_UP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    result = await delivery_hooks._handle_restaurant_pickuptime_adjusted(_adjusted_summary())

    assert result["status"] == "skipped"
    assert result["action"] == "already_picked_up"
    assert result["rider_id"] == "RIDER01"
    assert calls == []


async def test_handle_restaurant_pickuptime_adjusted_skips_when_progress_unknown(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks, "check_delivery_progress", _progress(DeliveryProgress.UNKNOWN)
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    result = await delivery_hooks._handle_restaurant_pickuptime_adjusted(_adjusted_summary())

    assert result["status"] == "skipped"
    assert result["action"] == "progress_unknown"
    assert calls == []


@pytest.fixture
def pickup_defaults(monkeypatch, patch_supabase_client):
    monkeypatch.setattr(delivery_hooks.restaurant_decision, "client_ordelo_service", patch_supabase_client)

    def register(minutes, *, inherited=True):
        patch_supabase_client.register_rpc(
            "restaurant_default_pickup_minutes",
            FakeSupabaseResponse(data=[{"minutes": minutes, "inherited": inherited}]),
        )

    register(None)
    return register


async def test_handle_restaurant_timedout_uses_rest_specific_delivery_pickup_config(
    pickup_defaults,
    monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp
) -> None:
    monkeypatch.setattr(delivery_hooks, "client_ordelo", patch_supabase_client)
    pickup_defaults(45, inherited=False)
    patch_supabase_client.register(
        table="delivery_summary",
        verb="update",
        response=FakeSupabaseResponse(data=[{"ok": True}]),
    )
    from watomation.routers.delivery_hooks import DeliverySummaryData
    summary = DeliverySummaryData(**{**_summary_row(), "pickup_time": None, "pickup_date": "2026-05-09", "dt": "2026-05-09", "dtts": "2026-05-09T10:00:00+00:00", "rest_ref": "SFCS"})

    result = await delivery_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    assert result["status"] == "success"
    update_call = next(c for c in patch_supabase_client.calls if c.table == "delivery_summary")
    assert update_call.payload["pickup_time"] == "2026-05-09T11:45:00+01:00"
    assert "45 mins" in patch_async_wa_client.sent[-1].kwargs["text"]
    assert patch_async_wa_client.sent[-1].kwargs["to"] == "ADMIN01"


async def test_handle_restaurant_timedout_notifies_after_the_update_with_an_exact_notice(
    pickup_defaults,
    monkeypatch, patch_supabase_client
) -> None:
    """The auto-accept notice goes out AFTER the UPDATE, so a failed send can never stop the auto-accept."""
    monkeypatch.setattr(delivery_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(table="delivery_summary", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))
    seen = []

    async def fake_notify(notice):
        seen.append((notice, [c.table for c in patch_supabase_client.calls if c.verb == "update"]))

    monkeypatch.setattr(restaurant_notifier, "notify", fake_notify)
    from watomation.routers.delivery_hooks import DeliverySummaryData
    summary = DeliverySummaryData(**{**_summary_row(), "pickup_time": None, "pickup_date": "2026-05-09", "dt": "2026-05-09", "dtts": "2026-05-09T10:00:00+00:00"})

    await delivery_hooks._handle_restaurant_timedout(summary, ["ADMIN01", "ADMIN02"])

    assert seen == [
        (AutoAccepted("ELAS-ABCD-1", "delivery", ["ADMIN01", "ADMIN02"], "11:30 AM", 30, "ELAS"), ["delivery_summary"])
    ]


async def test_handle_restaurant_timedout_still_updates_when_the_notice_cannot_be_sent(
    pickup_defaults,
    monkeypatch, patch_supabase_client, patch_async_wa_client
) -> None:
    monkeypatch.setattr(delivery_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(table="delivery_summary", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))

    attempts = []

    async def boom(**kwargs):
        attempts.append(kwargs["to"])
        raise RuntimeError("whatsapp down")

    monkeypatch.setattr(patch_async_wa_client, "send_message", boom)
    from watomation.routers.delivery_hooks import DeliverySummaryData
    summary = DeliverySummaryData(**{**_summary_row(), "pickup_time": None, "pickup_date": "2026-05-09", "dt": "2026-05-09", "dtts": "2026-05-09T10:00:00+00:00"})

    result = await delivery_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    assert attempts == ["ADMIN01"]  # the send was tried and failed
    assert result["status"] == "success"
    assert any(c.table == "delivery_summary" and c.verb == "update" for c in patch_supabase_client.calls)


async def test_handle_restaurant_timedout_falls_back_to_global_delivery_pickup_config(
    pickup_defaults,
    monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp
) -> None:
    monkeypatch.setattr(delivery_hooks, "client_ordelo", patch_supabase_client)

    pickup_defaults(20)
    patch_supabase_client.register(
        table="delivery_summary",
        verb="update",
        response=FakeSupabaseResponse(data=[{"ok": True}]),
    )
    from watomation.routers.delivery_hooks import DeliverySummaryData
    summary = DeliverySummaryData(**{**_summary_row(), "pickup_time": None, "pickup_date": "2026-05-09", "dt": "2026-05-09", "dtts": "2026-05-09T10:00:00+00:00"})

    await delivery_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    update_call = next(c for c in patch_supabase_client.calls if c.table == "delivery_summary")
    assert update_call.payload["pickup_time"] == "2026-05-09T11:20:00+01:00"


async def test_handle_restaurant_timedout_falls_back_to_hardcoded_30_minutes_delivery(
    pickup_defaults,
    monkeypatch, patch_supabase_client, patch_async_wa_client: FakeAsyncWhatsApp
) -> None:
    monkeypatch.setattr(delivery_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(
        table="delivery_summary",
        verb="update",
        response=FakeSupabaseResponse(data=[{"ok": True}]),
    )
    from watomation.routers.delivery_hooks import DeliverySummaryData
    summary = DeliverySummaryData(**{**_summary_row(), "pickup_time": None, "pickup_date": "2026-05-09", "dt": "2026-05-09", "dtts": "2026-05-09T10:00:00+00:00"})

    await delivery_hooks._handle_restaurant_timedout(summary, ["ADMIN01"])

    update_call = next(c for c in patch_supabase_client.calls if c.table == "delivery_summary")
    assert update_call.payload["pickup_time"] == "2026-05-09T11:30:00+01:00"


async def test_timeout_replay_does_not_replace_pickup_or_send_notice(
    pickup_defaults, monkeypatch, patch_supabase_client
) -> None:
    async def unexpected_notice(_notice):
        pytest.fail("A timeout replay must not send another notice")

    monkeypatch.setattr(restaurant_notifier, "notify", unexpected_notice)
    patch_supabase_client.register(
        table="delivery_summary", verb="update", response=FakeSupabaseResponse(data=[])
    )
    row = _summary_row()
    for field in ("pickup_time", "pickup_date", "dt", "dtts"):
        row[field] = row[field].isoformat()
    result = await delivery_hooks._handle_restaurant_timedout(
        delivery_hooks.DeliverySummaryData(**row), ["ADMIN01"]
    )
    assert result["action"] == "auto_accept_skipped"
    update_call = next(c for c in patch_supabase_client.calls if c.verb == "update")
    assert update_call.filters["eq:restaurant_confirmation_status"] == "restaurant_timedout"
    assert update_call.filters["is:pickup_time"] == "null"


def _alert(**overrides):
    alert = {
        "order_number": "ELAS-ABCD-1",
        "rider_id": "RIDER01",
        "dispatch_id": 11,
        "phase": "awaiting_pickup",
        "audience": "rider",
        "offset_minutes": -5,
        "pickup_time": "2026-05-09T11:40:00+00:00",
        "minutes_since_pickup": -4.2,
        "rider_name": "Bas",
        "rest_name": "Elai",
        "rest_ref": "ELAS",
        "rest_admins": ["ADMIN01"],
    }
    alert.update(overrides)
    return alert


async def test_rider_pickup_alerts_hook_schedules_background_processing() -> None:
    bg = _FakeBackgroundTasks()
    alerts = [_alert(), _alert(order_number="ELAS-ABCD-2", rider_id="RIDER02")]

    result = await delivery_hooks.rider_pickup_alerts_hook(
        payload={"event_type": "rider_pickup_alerts", "alerts": alerts},
        background_tasks=bg,
    )

    assert result == {"status": "success", "alerts_scheduled": 2}
    assert bg.tasks[0]["func"] == delivery_hooks._process_rider_pickup_alerts
    assert bg.tasks[0]["args"][0] == alerts


async def test_rider_pickup_alerts_hook_ignores_empty_payload() -> None:
    bg = _FakeBackgroundTasks()

    result = await delivery_hooks.rider_pickup_alerts_hook(payload={}, background_tasks=bg)

    assert result == {"status": "success", "alerts_scheduled": 0}
    assert bg.tasks == []


async def test_process_rider_pickup_alerts_drives_agent_with_offset_cue(monkeypatch, cue_clears) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts([_alert(offset_minutes=5)])

    assert len(calls) == 1
    assert calls[0]["recipient"] == "RIDER01"
    assert calls[0]["state_update_dict"] == {
        "pickup_alert_offset": 5,
        "pickup_alert_phase": "awaiting_pickup",
        # Sourced from the payload, not from whatever the thread last stored.
        "order_number": "ELAS-ABCD-1",
        "pickup_time": "2026-05-09T11:40:00+00:00",
    }
    assert cue_clears == ["RIDER01"]
    assert "notify_pickup_reminder" in calls[0]["system_msg"]


async def test_process_rider_pickup_alerts_skips_once_food_is_picked_up(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.PICKED_UP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts([_alert()])

    assert calls == []


async def test_process_rider_pickup_alerts_skips_when_progress_unknown(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks, "check_delivery_progress", _progress(DeliveryProgress.UNKNOWN)
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts([_alert()])

    assert calls == []


async def test_process_rider_pickup_alerts_isolates_a_failing_alert(monkeypatch) -> None:
    """One rider's alert blowing up must not cost the other riders theirs."""
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress_by_order(
            DeliveryProgress.AWAITING_PICKUP,
            {
                "ELAS-ABCD-1": {"rider_id": "RIDER01"},
                "ELAS-ABCD-2": {"rider_id": "RIDER02"},
            },
        ),
    )
    calls = []

    async def _fake_run(**kwargs):
        if kwargs["recipient"] == "RIDER01":
            raise RuntimeError("graph unavailable")
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts(
        [_alert(), _alert(order_number="ELAS-ABCD-2", rider_id="RIDER02")]
    )

    assert [c["recipient"] for c in calls] == ["RIDER02"]


async def test_process_rider_pickup_alerts_in_transit_runs_agent_when_picked_up(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.PICKED_UP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts(
        [_alert(phase="picked_up", offset_minutes=30)]
    )

    assert len(calls) == 1
    assert calls[0]["state_update_dict"] == {
        "pickup_alert_offset": 30,
        "pickup_alert_phase": "picked_up",
        # Sourced from the payload, not from whatever the thread last stored.
        "order_number": "ELAS-ABCD-1",
        "pickup_time": "2026-05-09T11:40:00+00:00",
    }


async def test_process_rider_pickup_alerts_in_transit_skipped_while_awaiting_pickup(monkeypatch) -> None:
    """The inverse of the awaiting-pickup case: a delivery-phase alert must not
    reach a rider who has not collected yet."""
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts(
        [_alert(phase="picked_up", offset_minutes=30)]
    )

    assert calls == []


async def test_process_rider_pickup_alerts_unknown_phase_is_skipped(monkeypatch) -> None:
    """An unrecognised phase must not silently fall back to a real one."""
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts([_alert(phase="in_the_air")])

    assert calls == []


async def test_process_rider_pickup_alerts_missing_phase_defaults_to_awaiting_pickup(monkeypatch) -> None:
    """Keeps a pre-phase payload working if the app is deployed ahead of the migration."""
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    alert = _alert()
    del alert["phase"]
    await delivery_hooks._process_rider_pickup_alerts([alert])

    assert len(calls) == 1
    assert calls[0]["state_update_dict"]["pickup_alert_phase"] == "awaiting_pickup"


def _capture_escalations(monkeypatch) -> list:
    calls = []

    async def _fake_escalate(**kwargs):
        calls.append(kwargs)
        return {"overwatch": "sent"}

    monkeypatch.setattr(delivery_hooks, "notify_ops_rider_alert", _fake_escalate)
    return calls


def _capture_overwatch(monkeypatch) -> list:
    sent = []

    async def _fake_overwatch(log_msg: str):
        sent.append(log_msg)

    monkeypatch.setattr(delivery_hooks, "notify_overwatch", _fake_overwatch)
    return sent


def _capture_rest_admin_alerts(monkeypatch) -> list:
    """The RiderAlert notices handed to restaurant_notifier.notify (the WhatsApp text itself is tested in test_restaurant_notifier)."""
    calls = []

    async def _fake_notify(notice):
        calls.append(notice)

    monkeypatch.setattr(restaurant_notifier, "notify", _fake_notify)
    return calls


async def test_process_rider_pickup_alerts_ops_audience_escalates_instead_of_running_agent(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.PICKED_UP, {"rider_id": "RIDER01"}),
    )
    escalations = _capture_escalations(monkeypatch)
    agent_calls = []

    async def _fake_run(**kwargs):
        agent_calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts(
        [_alert(audience="ops", phase="picked_up", offset_minutes=30)]
    )

    assert agent_calls == [], "ops escalations must never run the rider graph"
    assert len(escalations) == 1
    assert escalations[0]["phase"] == "picked_up"
    assert escalations[0]["order_number"] == "ELAS-ABCD-1"


async def test_process_rider_pickup_alerts_ops_audience_skipped_on_phase_mismatch(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.PICKED_UP, {"rider_id": "RIDER01"}),
    )
    escalations = _capture_escalations(monkeypatch)

    # An awaiting-pickup escalation must not fire once the food is collected.
    await delivery_hooks._process_rider_pickup_alerts(
        [_alert(audience="ops", phase="awaiting_pickup", offset_minutes=10)]
    )

    assert escalations == []


async def test_process_rider_pickup_alerts_unknown_audience_is_skipped(monkeypatch) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    escalations = _capture_escalations(monkeypatch)
    agent_calls = []

    async def _fake_run(**kwargs):
        agent_calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts([_alert(audience="carrier_pigeon")])

    assert escalations == []
    assert agent_calls == []


async def test_process_rider_pickup_alerts_missing_audience_defaults_to_rider(monkeypatch) -> None:
    """Keeps a pre-audience payload working if the app is deployed ahead of the migration."""
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    escalations = _capture_escalations(monkeypatch)
    agent_calls = []

    async def _fake_run(**kwargs):
        agent_calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    alert = _alert()
    del alert["audience"]
    await delivery_hooks._process_rider_pickup_alerts([alert])

    assert escalations == []
    assert len(agent_calls) == 1


async def test_process_rider_pickup_alerts_rest_admins_audience_messages_admins_not_agent_or_overwatch(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress_by_order(
            DeliveryProgress.AWAITING_PICKUP, {"ELAS-ABCD-1": {"rider_id": "RIDER_NEW"}}
        ),
    )
    escalations = _capture_escalations(monkeypatch)
    rest_admin_alerts = _capture_rest_admin_alerts(monkeypatch)
    agent_calls = []

    async def _fake_run(**kwargs):
        agent_calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts(
        [_alert(audience="rest_admins", rider_id="RIDER_OLD", offset_minutes=7)]
    )

    assert escalations == []
    assert agent_calls == []
    assert len(rest_admin_alerts) == 1
    assert isinstance(rest_admin_alerts[0], RiderAlert)
    assert rest_admin_alerts[0].order_number == "ELAS-ABCD-1"
    assert rest_admin_alerts[0].rest_admins == ["ADMIN01"]
    # Live inflight row, not the payload's stale rider -- same guarantee as #4.
    assert rest_admin_alerts[0].rider_id == "RIDER_NEW"


async def test_process_rider_pickup_alerts_rest_admins_audience_skipped_on_phase_mismatch(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.PICKED_UP, {"rider_id": "RIDER01"}),
    )
    rest_admin_alerts = _capture_rest_admin_alerts(monkeypatch)

    # A still-awaiting-pickup rest_admins alert must not fire once collected.
    await delivery_hooks._process_rider_pickup_alerts(
        [_alert(audience="rest_admins", phase="awaiting_pickup", offset_minutes=7)]
    )

    assert rest_admin_alerts == []


async def test_process_rider_pickup_alerts_three_audiences_on_one_tick_are_all_delivered(
    monkeypatch,
) -> None:
    """Mirrors runbook step 6: rider/7, ops/10, rest_admins/7 due together for the
    same order. All three must be delivered from a single run."""
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress(DeliveryProgress.AWAITING_PICKUP, {"rider_id": "RIDER01"}),
    )
    escalations = _capture_escalations(monkeypatch)
    rest_admin_alerts = _capture_rest_admin_alerts(monkeypatch)
    agent_calls = []

    async def _fake_run(**kwargs):
        agent_calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts(
        [
            _alert(audience="rider", offset_minutes=7),
            _alert(audience="ops", offset_minutes=10),
            _alert(audience="rest_admins", offset_minutes=7),
        ]
    )

    assert len(agent_calls) == 1
    assert len(escalations) == 1
    assert len(rest_admin_alerts) == 1


async def test_process_rider_pickup_alerts_sends_to_the_rider_on_the_live_inflight_row(
    monkeypatch, cue_clears
) -> None:
    """The payload's rider can be stale by the time the background task runs.

    If the original rider declines pre-pickup between the sweep's POST and this
    task, dispatch_cancel_before_pickup deletes the dispatch and the order is
    re-dispatched. The gate then reports AWAITING_PICKUP for the *new* rider, and
    sending to the payload's rider would nag someone about a job they no longer
    have.
    """
    monkeypatch.setattr(
        delivery_hooks,
        "check_delivery_progress",
        _progress_by_order(
            DeliveryProgress.AWAITING_PICKUP, {"ELAS-ABCD-1": {"rider_id": "RIDER_NEW"}}
        ),
    )
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(delivery_hooks, "run_rider_agent_w_custom_msg", _fake_run)

    await delivery_hooks._process_rider_pickup_alerts([_alert(rider_id="RIDER_OLD")])

    assert [c["recipient"] for c in calls] == ["RIDER_NEW"]
    assert cue_clears == ["RIDER_NEW"]


# ---- restaurant decline (R1-a): terminal, payment cancelled, customer told, never dispatchable ----------


class _DeclineFakes:
    def __init__(self):
        self.cancelled: list[str] = []
        self.cancel_result: object = "cancelled"
        self.cancel_raises = False
        self.released: list[tuple[str, str]] = []
        self.events: list[tuple[str, object]] = []


@pytest.fixture
def decline_fakes(monkeypatch, patch_supabase_client, patch_async_wa_client):
    fakes = _DeclineFakes()
    monkeypatch.setattr(delivery_hooks, "client_ordelo", patch_supabase_client)
    patch_supabase_client.register(table="delivery_summary", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))

    async def _cancel(order_number):
        fakes.cancelled.append(order_number)
        if fakes.cancel_raises:
            raise RuntimeError("stripe down")
        return fakes.cancel_result

    async def _publish(order_number, event):
        fakes.events.append((order_number, event))

    async def _release(order_number, reason):
        fakes.released.append((order_number, reason))

    monkeypatch.setattr(delivery_hooks, "cancel_payment", _cancel)
    monkeypatch.setattr(delivery_hooks.customer_notifier, "publish", _publish)
    monkeypatch.setattr("utils_common.web_ordering.lifecycle.queue_release", _release)
    fakes.wa = patch_async_wa_client
    fakes.db = patch_supabase_client
    return fakes


def _decline_models(customer_id="447400000000", payment_status="requires_payment"):
    payload = _restaurant_payload("restaurant_decline")
    payload["delivery_summary"]["customer_id"] = customer_id
    payload["delivery_summary"]["restaurant_confirmation_status"] = "restaurant_decline"
    payload["food_order"]["payment_status"] = payment_status
    model = delivery_hooks.RestaurantConfirmationPayload(**payload)
    return model.delivery_summary, model.food_order


async def test_handle_restaurant_decline_is_terminal_cancels_payment_and_tells_whatsapp_customer(decline_fakes) -> None:
    summary, food_order = _decline_models()

    result = await delivery_hooks._handle_restaurant_decline(summary, food_order)

    assert result == {"status": "success", "action": "declined", "order_number": "ELAS-ABCD-1"}
    update = next(c for c in decline_fakes.db.calls if c.table == "delivery_summary")
    assert update.payload["status"] == "declined"                      # never 'unassigned': not dispatchable
    assert update.filters["eq:order_number"] == "ELAS-ABCD-1"
    assert update.filters["eq:restaurant_confirmation_status"] == "restaurant_decline"
    assert update.filters["eq:status"] == "restaurant_unconfirmed"      # only a not-yet-terminal order is touched
    assert decline_fakes.cancelled == ["ELAS-ABCD-1"]
    sent = decline_fakes.wa.sent[-1].kwargs
    assert sent["to"] == "447400000000"
    assert "ELAS-ABCD-1" in sent["text"] and "Elai" in sent["text"] and "payment has been cancelled" in sent["text"]
    assert decline_fakes.events == [] and decline_fakes.released == []


async def test_handle_restaurant_decline_by_timeout_tells_admins_and_ops_after_the_customer(decline_fakes, monkeypatch) -> None:
    order = []
    notices, ops = [], []

    async def fake_notify(notice):
        order.append("admins")
        notices.append(notice)

    async def fake_ops(text):
        order.append("ops")
        ops.append(text)

    monkeypatch.setattr(delivery_hooks.restaurant_notifier, "notify", fake_notify)
    monkeypatch.setattr(delivery_hooks, "alert_ops", fake_ops)
    original_cancel = delivery_hooks.cancel_payment

    async def cancel_marks(order_number):
        order.append("refund")
        return await original_cancel(order_number)

    monkeypatch.setattr(delivery_hooks, "cancel_payment", cancel_marks)
    summary, food_order = _decline_models()

    result = await delivery_hooks._handle_restaurant_decline(summary, food_order, ["ADMIN01"], True)

    assert result == {"status": "success", "action": "auto_declined", "order_number": "ELAS-ABCD-1"}
    update = next(c for c in decline_fakes.db.calls if c.table == "delivery_summary")
    assert update.filters["eq:restaurant_confirmation_status"] == "auto_decline"
    assert order == ["refund", "admins", "ops"]  # a failed notice can never stop the refund
    assert notices == [AutoDeclined("ELAS-ABCD-1", "delivery", ["ADMIN01"], "ELAS")]
    assert "ELAS-ABCD-1" in ops[0]


async def test_handle_restaurant_decline_by_an_admin_sends_no_timeout_notice(decline_fakes, monkeypatch) -> None:
    notices = []

    async def fake_notify(notice):
        notices.append(notice)

    monkeypatch.setattr(delivery_hooks.restaurant_notifier, "notify", fake_notify)
    summary, food_order = _decline_models()
    await delivery_hooks._handle_restaurant_decline(summary, food_order, ["ADMIN01"])
    assert notices == []


async def test_restaurant_confirmation_flow_routes_auto_decline_even_with_no_admins() -> None:
    bg = _FakeBackgroundTasks()
    result = await delivery_hooks.restaurant_confirmation_flow(bg, payload=_restaurant_payload("auto_decline", admins=[]))
    assert result["status"] == "accepted"
    task = bg.tasks[0]
    assert task["func"] == delivery_hooks._handle_restaurant_decline
    assert task["args"][2:] == ([], True)  # refund must run with no admins; flagged as a timeout decline


async def test_restaurant_confirmation_flow_admin_decline_is_not_flagged_as_timeout() -> None:
    bg = _FakeBackgroundTasks()
    await delivery_hooks.restaurant_confirmation_flow(bg, payload=_restaurant_payload("restaurant_decline"))
    assert bg.tasks[0]["args"][2:] == (["ADMIN01"], False)


async def test_handle_restaurant_decline_pay_at_rest_skips_payment_cancel(decline_fakes) -> None:
    summary, food_order = _decline_models(payment_status="pay_at_rest")

    await delivery_hooks._handle_restaurant_decline(summary, food_order)

    assert decline_fakes.cancelled == []
    assert "payment" not in decline_fakes.wa.sent[-1].kwargs["text"]
    assert decline_fakes.db.calls[-1].payload["status"] == "declined"


async def test_handle_restaurant_decline_web_customer_gets_event_not_a_whatsapp_message(decline_fakes) -> None:
    summary, food_order = _decline_models(customer_id="WABCDEFGHIJK")

    await delivery_hooks._handle_restaurant_decline(summary, food_order)

    assert decline_fakes.wa.sent == []                                  # a W-id is not a phone number
    assert len(decline_fakes.events) == 1
    order_number, event = decline_fakes.events[0]
    assert order_number == "ELAS-ABCD-1"
    assert (event.event_type, event.event_key, event.webhook_type) == ("restaurant_declined", "restaurant_declined", "web-restaurant-declined")
    assert event.payload == {"payment_cancelled": True}
    assert decline_fakes.released == []


async def test_handle_restaurant_decline_web_customer_queues_release_when_cancel_fails(decline_fakes) -> None:
    decline_fakes.cancel_result = None
    summary, food_order = _decline_models(customer_id="WABCDEFGHIJK")

    await delivery_hooks._handle_restaurant_decline(summary, food_order)

    assert decline_fakes.released == [("ELAS-ABCD-1", "restaurant_declined")]
    assert decline_fakes.events[0][1].payload == {"payment_cancelled": False}


async def test_handle_restaurant_decline_survives_payment_cancel_exception(decline_fakes) -> None:
    decline_fakes.cancel_raises = True
    summary, food_order = _decline_models(customer_id="WABCDEFGHIJK")

    result = await delivery_hooks._handle_restaurant_decline(summary, food_order)

    assert result["action"] == "declined"
    assert decline_fakes.released == [("ELAS-ABCD-1", "restaurant_declined")]
    assert decline_fakes.events[0][1].payload == {"payment_cancelled": False}


# ---------------------------------------------------------------------------
# OA-3: capture ledger (capture_delivery_payment & handle_no_rider_found)
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402


class _FakeCaptureLedger:
    """In-memory fake matching record_payment_capture / payment_capture_state semantics."""

    def __init__(self) -> None:
        self.keys: set[tuple[str, str, str]] = set()
        self.events: list[tuple[str, str, str, dict]] = []
        self.record_hook = None
        self.state_override: str | None = None

    async def record(self, order_number: str, kind: str, operation_key: str, payload: dict | None = None):
        from utils_common.payment_ms.payment_events import CaptureRecordOutcome
        p = payload if payload is not None else {}
        if self.record_hook is not None:
            res = self.record_hook(order_number, kind, operation_key, p)
            if isinstance(res, CaptureRecordOutcome):
                if res.recorded:
                    self.keys.add((order_number, kind, operation_key))
                    self.events.append((order_number, kind, operation_key, p))
                return res
        triple = (order_number, kind, operation_key)
        if triple in self.keys:
            return CaptureRecordOutcome("duplicate")
        self.keys.add(triple)
        self.events.append((order_number, kind, operation_key, p))
        return CaptureRecordOutcome("recorded")

    async def state(self, order_number: str):
        from utils_common.payment_ms.payment_events import CaptureState
        if self.state_override is not None:
            return CaptureState(result=self.state_override)
        relevant = [e for e in self.events if e[0] == order_number]
        if any(e[1] == "capture_succeeded" for e in relevant):
            return CaptureState(result="succeeded")
        if not relevant:
            return CaptureState(result="none")
        last_kind = relevant[-1][1]
        if last_kind == "capture_failed":
            return CaptureState(result="failed")
        return CaptureState(result="requested", requested_at="2026-12-21T10:00:00+00:00")


def _make_capture_order(*, recipient: str = "447400000000", uses_test_payment: bool = False):
    class _Order:
        order_id = "ORD-1"
        order_number = "ELAS-ORD-1"
        payment_uri = "https://payment.example.com/threads/t1/orders/ORD-1/payment-url"
        payment_status = "requires_capture"
        rest_ref = "ELAS"

        def __init__(self):
            self.recipient = recipient
            self.uses_test_payment = uses_test_payment

        async def gen_capture_payload(self) -> dict:
            return {"action": "delivery", "payment_mode": "capture", "restRef": "ELAS"}

    return _Order()


@pytest.fixture
def capture_env(monkeypatch):
    ledger = _FakeCaptureLedger()
    alerts: list[str] = []
    published: list[tuple[str, object]] = []

    async def fake_alert(*, log_msg: str):
        alerts.append(log_msg)

    async def fake_publish(order_number, event):
        published.append((order_number, event))

    async def fake_has_test(order_number):
        return False

    monkeypatch.setattr(delivery_hooks, "record_payment_capture", ledger.record)
    monkeypatch.setattr(delivery_hooks, "payment_capture_state", ledger.state)
    monkeypatch.setattr(delivery_hooks, "notify_overwatch", fake_alert)
    monkeypatch.setattr(delivery_hooks.customer_notifier, "publish", fake_publish)
    monkeypatch.setattr(delivery_hooks, "order_has_test_item", fake_has_test)

    return SimpleNamespace(ledger=ledger, alerts=alerts, published=published)


@respx.mock
async def test_capture_delivery_payment_records_request_and_success_whatsapp_no_publish(monkeypatch, capture_env) -> None:
    order = _make_capture_order(recipient="447400000000")
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    route = respx.post(order.payment_uri).mock(return_value=httpx.Response(200, text="ok"))

    result = await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101)

    assert result == "ok"
    assert len(route.calls) == 1
    assert capture_env.ledger.events == [
        ("ELAS-ORD-1", "capture_requested", "delivery", {}),
        ("ELAS-ORD-1", "capture_succeeded", "delivery", {}),
    ]
    assert capture_env.alerts == []
    assert capture_env.published == []


@respx.mock
async def test_capture_delivery_payment_web_order_publishes_payment_captured(monkeypatch, capture_env) -> None:
    order = _make_capture_order(recipient="WABCDEFGHIJK")
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    respx.post(order.payment_uri).mock(return_value=httpx.Response(200, text="ok"))

    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101) == "ok"
    assert len(capture_env.published) == 1
    order_number, event = capture_env.published[0]
    assert order_number == "ELAS-ORD-1"
    assert (event.event_type, event.event_key, event.webhook_type) == (
        "payment_captured", "payment_captured", "web-payment-captured"
    )


@respx.mock
async def test_capture_delivery_payment_duplicate_after_success_skips_provider(monkeypatch, capture_env) -> None:
    order = _make_capture_order()
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    route = respx.post(order.payment_uri).mock(return_value=httpx.Response(200, text="ok"))

    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101) == "ok"
    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=102) is None
    assert len(route.calls) == 1
    assert capture_env.alerts == []


@respx.mock
async def test_capture_delivery_payment_simultaneous_acceptance_calls_provider_once(monkeypatch, capture_env) -> None:
    order = _make_capture_order()
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    route = respx.post(order.payment_uri).mock(return_value=httpx.Response(200, text="ok"))

    r1, r2 = await asyncio.gather(
        delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101),
        delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=102),
    )

    assert len(route.calls) == 1
    assert sorted(x is not None for x in (r1, r2)) == [False, True]


@respx.mock
async def test_capture_delivery_payment_redispatch_after_failure_uses_retry_key(monkeypatch, capture_env) -> None:
    order = _make_capture_order()
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    route = respx.post(order.payment_uri).mock(
        side_effect=[
            httpx.Response(400, json={"error": "declined"}),
            httpx.Response(200, text="ok"),
        ]
    )

    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101) is None
    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=202) == "ok"
    assert len(route.calls) == 2
    assert capture_env.ledger.events == [
        ("ELAS-ORD-1", "capture_requested", "delivery", {}),
        ("ELAS-ORD-1", "capture_failed", "delivery", {"status_code": 400}),
        ("ELAS-ORD-1", "capture_requested", "delivery:retry:202", {}),
        ("ELAS-ORD-1", "capture_succeeded", "delivery:retry:202", {}),
    ]


@respx.mock
async def test_capture_delivery_payment_redispatch_after_unknown_alerts_without_calling_provider(monkeypatch, capture_env) -> None:
    order = _make_capture_order()
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    route = respx.post(order.payment_uri).mock(return_value=httpx.Response(502, text="bad gateway"))

    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101) is None
    assert capture_env.ledger.events == [("ELAS-ORD-1", "capture_requested", "delivery", {})]
    assert len(capture_env.alerts) == 1 and "unknown" in capture_env.alerts[0]

    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=202) is None
    assert len(route.calls) == 1
    assert len(capture_env.alerts) == 2 and "already requested" in capture_env.alerts[1]


@respx.mock
async def test_capture_delivery_payment_timeout_writes_no_result_and_alerts_once(monkeypatch, capture_env) -> None:
    order = _make_capture_order()
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    respx.post(order.payment_uri).mock(side_effect=httpx.ReadTimeout("timed out"))

    assert await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101) is None
    assert capture_env.ledger.events == [("ELAS-ORD-1", "capture_requested", "delivery", {})]
    assert len(capture_env.alerts) == 1 and "ReadTimeout" in capture_env.alerts[0]


@respx.mock
async def test_capture_delivery_payment_test_simulation_skips_provider_and_records_test_flag(monkeypatch, capture_env) -> None:
    order = _make_capture_order(recipient="WABCDEFGHIJK", uses_test_payment=True)
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))

    async def yes_test(_):
        return True

    monkeypatch.setattr(delivery_hooks, "order_has_test_item", yes_test)

    result = await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101)

    assert result == "skipped_test_order"
    assert len(respx.calls) == 0
    assert capture_env.ledger.events == [
        ("ELAS-ORD-1", "capture_requested", "delivery", {"test": True}),
        ("ELAS-ORD-1", "capture_succeeded", "delivery", {"test": True}),
    ]
    assert len(capture_env.published) == 1


@respx.mock
async def test_capture_delivery_payment_ledger_outage_still_captures_and_alerts(monkeypatch, capture_env) -> None:
    order = _make_capture_order()
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))

    def boom(*_a, **_k):
        raise RuntimeError("ledger down")

    capture_env.ledger.record_hook = boom
    route = respx.post(order.payment_uri).mock(return_value=httpx.Response(200, text="ok"))

    result = await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101)

    assert result == "ok"
    assert len(route.calls) == 1
    assert any("missing" in a for a in capture_env.alerts)
    assert any("not recorded" in a for a in capture_env.alerts)


async def test_capture_payload_failure_records_nothing_so_a_redispatch_can_capture(monkeypatch, capture_env) -> None:
    order = _make_capture_order()

    async def broken():
        raise KeyError("amount")

    recorded = []
    capture_env.ledger.record_hook = lambda *a: recorded.append(a)
    monkeypatch.setattr(order, "gen_capture_payload", broken, raising=False)
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))

    with pytest.raises(KeyError):
        await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101)

    assert recorded == []


@respx.mock
async def test_capture_delivery_payment_success_record_retries_twice_then_alerts(monkeypatch, capture_env) -> None:
    order = _make_capture_order()
    monkeypatch.setattr(delivery_hooks.FoodOrder, "from_order_number", staticmethod(lambda **_: order))
    attempts = []

    def fail_succeeded(order_number, kind, key, payload):
        if kind == "capture_succeeded":
            attempts.append(kind)
            raise RuntimeError("db blip")
        return None

    capture_env.ledger.record_hook = fail_succeeded
    respx.post(order.payment_uri).mock(return_value=httpx.Response(200, text="ok"))

    result = await delivery_hooks.capture_delivery_payment(order.order_number, 55, dispatch_id=101)

    assert result == "ok"
    assert len(attempts) == 3
    assert len(capture_env.alerts) == 1 and "succeeded at the provider" in capture_env.alerts[0]


async def test_no_rider_found_when_already_charged_skips_cancel_and_queue_release(monkeypatch, no_rider) -> None:
    no_rider.capture_state = "succeeded"
    called = []

    async def should_not_cancel(order_number):
        called.append(("cancel", order_number))
        return "cancelled"

    async def should_not_queue(order_number, reason):
        called.append(("queue", order_number))

    monkeypatch.setattr(delivery_hooks, "cancel_payment", should_not_cancel)
    monkeypatch.setattr("utils_common.web_ordering.lifecycle.queue_release", should_not_queue)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: ["A1"]))
    _capture_rest_admin_alerts(monkeypatch)
    overwatch = _capture_overwatch(monkeypatch)

    await _timedout(_summary_row(order_number="ELAS-CHARGED-1", customer_id="WABCDEFGHIJK"))

    assert called == []
    assert no_rider.customer_events == [("ELAS-CHARGED-1", False)]
    assert "already charged" in overwatch[0] and "manual refund due" in overwatch[0]


@pytest.mark.parametrize("state", ["requested", "error"])
async def test_no_rider_found_when_capture_unknown_and_cancel_fails_tells_overwatch_to_check_provider(
    monkeypatch, no_rider, state: str
) -> None:
    if state == "error":
        no_rider.capture_state_error = RuntimeError("rpc down")
    else:
        no_rider.capture_state = "requested"

    async def cancel_fails(order_number):
        return None

    monkeypatch.setattr(delivery_hooks, "cancel_payment", cancel_fails)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: []))
    _capture_rest_admin_alerts(monkeypatch)
    overwatch = _capture_overwatch(monkeypatch)

    await _timedout(_summary_row(order_number="ELAS-UNK-1"))

    assert no_rider.customer_events == [("ELAS-UNK-1", False)]
    assert "check payment state at the provider" in overwatch[0]


async def test_no_rider_found_when_capture_failed_queues_release_as_before(monkeypatch, no_rider) -> None:
    no_rider.capture_state = "failed"

    async def cancel_fails(order_number):
        return None

    monkeypatch.setattr(delivery_hooks, "cancel_payment", cancel_fails)
    monkeypatch.setattr(delivery_hooks.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: []))
    _capture_rest_admin_alerts(monkeypatch)
    overwatch = _capture_overwatch(monkeypatch)

    await _timedout(_summary_row(order_number="ELAS-FAIL-1"))

    assert no_rider.customer_events == [("ELAS-FAIL-1", False)]
    assert "release queued" in overwatch[0]
