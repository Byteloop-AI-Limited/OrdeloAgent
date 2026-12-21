"""Tests for rider agent tools and routing nodes.

The tools are called directly with simple runtime/context fakes, avoiding a real
LangGraph/checkpointer while still exercising DB, WA, and Command updates.

Key Functions:
  - test_notify_pickup_time_adjusted_sends_message
  - test_notify_pickup_time_adjusted_no_pickup_time
  - test_notify_pickup_reminder_before_pickup_uses_real_minutes_not_the_offset
  - test_notify_pickup_reminder_past_pickup_warns_rider
  - test_notify_pickup_reminder_without_offset_cue_sends_nothing
  - test_notify_pickup_reminder_no_pickup_time
  - test_notify_pickup_reminder_in_transit_chases_the_delivery
  - test_notify_pickup_reminder_clears_phase_with_offset
  - test_notify_pickup_reminder_in_transit_never_claims_a_future_time_has_passed
  - test_notify_pickup_reminder_accepts_a_datetime_from_graph_state
  - test_notify_pickup_reminder_accepts_a_naive_datetime_from_graph_state
  - test_send_pickup_and_dropoff_location_send_whatsapp_locations
  - test_send_start_live_tracking_link_sends_button_url
  - test_cancel_delivery_before_pickup_closes_thread_alerts_says_and_shows_reasons
  - test_verify_restaurant_confirmation_code_wrong_and_success_paths
  - test_verify_customer_confirmation_code_wrong_path
  - test_terminate_delivery_job_closes_thread
  - test_request_rider_current_location_sends_intro_and_request_and_records_id
  - test_request_rider_current_location_noop_without_pending_request
  - test_request_rider_current_location_marks_failed_on_send_error
  - test_agent_node_cancel_request_forces_the_tool_without_llm (and the other cancel card tests below)
  - test_cancel_confirmation_survives_an_old_checkpoint_with_awaiting_cancel_reason
  - test_agent_node_forces_location_tool_call_when_flagged
  - test_respond_node_sends_last_ai_message
"""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END
from loguru import logger

from ordelo.agents import rider_agent
from ordelo.rider_messaging.whatsapp import WhatsAppRiderMessenger
from tests.fixtures.fake_supabase import FakeSupabaseResponse
from tests.fixtures.fake_wa import FakeAsyncWhatsApp


def _runtime(*, client, wa, recipient="RIDER01", thread_id="ORDELO-dispatch-10"):
    """The tools talk through ctx.messenger since R3. The WhatsApp adapter around the fake pywa client proves the
    rider still gets exactly the same WhatsApp calls (every assertion below is on fake_async_wa)."""
    return SimpleNamespace(context=SimpleNamespace(
        client_ordelo=client, messenger=WhatsAppRiderMessenger(wa, recipient), recipient=recipient,
        thread_id=thread_id, dispatch_id=10,
    ))


class _Redraws:
    """Records rider_job_card.redraw calls (the card is covered in tests/ordelo/test_rider_job_card.py)."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.ret = None  # None = this channel shows no card (WhatsApp)

    async def __call__(self, messenger, ref, dispatch_id, **kw):
        self.calls.append((ref, dispatch_id, kw))
        return self.ret


@pytest.fixture(autouse=True)
def redraws(monkeypatch):
    rec = _Redraws()
    monkeypatch.setattr(rider_agent.rider_job_card, "redraw", rec)
    return rec


REASONS = [SimpleNamespace(code="vehicle", label="Vehicle problem"), SimpleNamespace(code="far", label="Too far / wrong area")]


@pytest.fixture(autouse=True)
def cancel_reason_list(monkeypatch):
    async def reasons():
        return REASONS

    monkeypatch.setattr(rider_agent.cancel_reasons, "reasons", reasons)


def _summary_row(**overrides):
    row = {
        "order_number": "ELAS-ABCD-1",
        "rest_name": "Elai",
        "rest_lat": 51.5074,
        "rest_lon": -0.1278,
        "rest_address": "1 Test Street",
        "customer_lat": 51.5174,
        "customer_lon": -0.1378,
        "customer_address": "2 Customer Road",
        "customer_id": "447400000000",
        "rest_confirmation_code": 11,
        "cust_confirmation_code": 22,
    }
    row.update(overrides)
    return row


async def test_notify_pickup_time_adjusted_sends_message(fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client) -> None:
    result = await rider_agent.notify_pickup_time_adjusted(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "reply_to_msg_id": "msg-1",
            "pickup_time": "2026-05-09T11:40:00+00:00",
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    sent = fake_async_wa.sent[-1]
    assert sent.kwargs["to"] == "RIDER01"
    assert "updated" in sent.kwargs["text"]
    assert isinstance(result.update["messages"][-1], AIMessage)
    assert "/dontRespond" in result.update["messages"][-1].content


async def test_notify_pickup_time_adjusted_no_pickup_time(fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client) -> None:
    result = await rider_agent.notify_pickup_time_adjusted(
        {"rider_name": "Bas", "order_number": "ELAS-ABCD-1", "pickup_time": None},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert fake_async_wa.sent == []
    assert "/dontRespond" in result.update["messages"][-1].content


def _pickup_time_in(minutes: float) -> str:
    """Pickup time `minutes` from now. Keep callers off .5 boundaries: the tool
    rounds to whole minutes, and a boundary value can flip the before/after
    branch under a slow test run."""
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


async def test_notify_pickup_reminder_accepts_a_datetime_from_graph_state(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    """State holds pickup_time as a datetime on the normal path, not an ISO string.

    init_ordelo_graph (agent_runner.py) writes DeliverySummary.pickup_time, typed
    Optional[datetime]. Parsing that with parse_db_iso raises TypeError, ToolNode
    swallows it, and the router still logs "Pickup alert sent" while the SQL has
    already marked the checkpoint sent -- the alert is lost for good. Every other
    test here passes a string, which is why the suite was green while the normal
    path was broken.
    """
    result = await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "pickup_time": datetime.now(timezone.utc) + timedelta(minutes=4.2),
            "pickup_alert_offset": -5,
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert fake_async_wa.sent, "a datetime in state must still produce a message"
    assert "in about 4 min" in fake_async_wa.sent[-1].kwargs["text"]
    assert result.update["pickup_alert_offset"] is None


async def test_notify_pickup_reminder_accepts_a_naive_datetime_from_graph_state(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    """to_utc_aware promises a naive value is treated as UTC, so the subtraction
    against an aware now() cannot raise 'can't subtract offset-naive and
    offset-aware datetimes'."""
    naive_pickup = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=7.2)

    await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "pickup_time": naive_pickup,
            "pickup_alert_offset": 5,
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert "7 min past the pickup time" in fake_async_wa.sent[-1].kwargs["text"]


async def test_notify_pickup_reminder_before_pickup_uses_real_minutes_not_the_offset(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    """The -5 checkpoint can fire at 1 minute to pickup; the text must say 1, not 5."""
    result = await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "reply_to_msg_id": "msg-1",
            # 1.2 min sits mid-bucket (0.5..1.5 rounds to 1), so elapsed test
            # time cannot tip this onto a rounding boundary and flip the branch.
            "pickup_time": _pickup_time_in(1.2),
            "pickup_alert_offset": -5,
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    text = fake_async_wa.sent[-1].kwargs["text"]
    assert "in about" in text and "past the pickup time" not in text
    assert "in about 1 min" in text
    assert "5 min" not in text
    # The cue is cleared so a later, unrelated turn cannot re-fire the alert.
    assert result.update["pickup_alert_offset"] is None


async def test_notify_pickup_reminder_past_pickup_warns_rider(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "pickup_time": _pickup_time_in(-7.2),
            "pickup_alert_offset": 5,
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    text = fake_async_wa.sent[-1].kwargs["text"]
    assert "past the pickup time" in text and "in about" not in text
    assert "7 min past the pickup time" in text


async def test_notify_pickup_reminder_without_offset_cue_sends_nothing(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    """Guards against the LLM calling this on its own initiative."""
    result = await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "pickup_time": _pickup_time_in(3),
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert fake_async_wa.sent == []
    assert "/dontRespond" in result.update["messages"][-1].content


async def test_notify_pickup_reminder_no_pickup_time(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    result = await rider_agent.notify_pickup_reminder(
        {"rider_name": "Bas", "order_number": "ELAS-ABCD-1", "pickup_time": None, "pickup_alert_offset": 2},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert fake_async_wa.sent == []
    assert result.update["pickup_alert_offset"] is None


async def test_notify_pickup_reminder_in_transit_chases_the_delivery(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    """picked_up phase must chase the delivery, not send the rider to collect again."""
    await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "pickup_time": _pickup_time_in(-31.2),
            "pickup_alert_offset": 30,
            "pickup_alert_phase": "picked_up",
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    text = fake_async_wa.sent[-1].kwargs["text"]
    assert "you collected order" in text
    assert "31 min past the pickup time" in text
    assert "Please collect ASAP" not in text
    assert "head over now" not in text


async def test_notify_pickup_reminder_in_transit_never_claims_a_future_time_has_passed(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    """A negative offset in the delivery config must not produce a false statement."""
    await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "pickup_time": _pickup_time_in(9.2),
            "pickup_alert_offset": -10,
            "pickup_alert_phase": "picked_up",
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    text = fake_async_wa.sent[-1].kwargs["text"]
    assert "past the pickup time" not in text
    assert "still about 9 min away" in text


async def test_notify_pickup_reminder_clears_phase_with_offset(
    fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client
) -> None:
    """A stale phase left in state would pick the wrong message next time."""
    result = await rider_agent.notify_pickup_reminder(
        {
            "rider_name": "Bas",
            "order_number": "ELAS-ABCD-1",
            "pickup_time": _pickup_time_in(-31.2),
            "pickup_alert_offset": 30,
            "pickup_alert_phase": "picked_up",
        },
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert result.update["pickup_alert_offset"] is None
    assert result.update["pickup_alert_phase"] is None


async def test_send_pickup_and_dropoff_location_send_whatsapp_locations(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    runtime = _runtime(client=patch_supabase_client, wa=fake_async_wa)

    pickup = await rider_agent.send_pickup_location({"order_number": "ELAS-ABCD-1", "reply_to_msg_id": "msg-1"}, "tool-1", runtime)
    dropoff = await rider_agent.send_dropoff_location({"order_number": "ELAS-ABCD-1", "reply_to_msg_id": "msg-1"}, "tool-2", runtime)

    assert pickup.update["messages"][0].content == "Pickup location sent to user."
    assert dropoff.update["messages"][0].content == "Dropoff location sent to user."
    assert fake_async_wa.sent[0].method == "send_location"
    assert fake_async_wa.sent[0].kwargs["latitude"] == 51.5074
    assert fake_async_wa.sent[1].kwargs["latitude"] == 51.5174
    assert fake_async_wa.sent[2].method == "send_message"


def _dropoff_text(wa) -> str:
    return next(c.kwargs["text"] for c in reversed(wa.sent) if c.method == "send_message")


@pytest.mark.parametrize("precision, fragment", [("street", "street, not the door"), ("postcode", "postcode centre")])
async def test_dropoff_warns_rider_when_web_pin_is_approximate(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, precision, fragment) -> None:
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register(table="web_order_request", verb="select", response=FakeSupabaseResponse(data=[{"address": {"pin_precision": precision}}]))

    await rider_agent.send_dropoff_location({"order_number": "ELAS-ABCD-1", "reply_to_msg_id": "msg-1"}, "tool-2", _runtime(client=patch_supabase_client, wa=fake_async_wa))

    text = _dropoff_text(fake_async_wa)
    assert text.startswith("Dropoff:\n") and "⚠️" in text and fragment in text


@pytest.mark.parametrize("data", [[], [{"address": None}], [{"address": {"pin_precision": "exact"}}], [{"address": {}}]])
async def test_dropoff_has_no_warning_for_exact_pin_or_whatsapp_order(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, data) -> None:
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register(table="web_order_request", verb="select", response=FakeSupabaseResponse(data=data))

    await rider_agent.send_dropoff_location({"order_number": "ELAS-ABCD-1", "reply_to_msg_id": "msg-1"}, "tool-2", _runtime(client=patch_supabase_client, wa=fake_async_wa))

    assert "⚠️" not in _dropoff_text(fake_async_wa)


async def test_dropoff_survives_pin_lookup_failure(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register(table="web_order_request", verb="select", response=RuntimeError("db down"))

    result = await rider_agent.send_dropoff_location({"order_number": "ELAS-ABCD-1", "reply_to_msg_id": "msg-1"}, "tool-2", _runtime(client=patch_supabase_client, wa=fake_async_wa))

    assert result.update["messages"][0].content == "Dropoff location sent to user."
    assert "⚠️" not in _dropoff_text(fake_async_wa)


async def test_send_start_live_tracking_link_sends_button_url(fake_async_wa: FakeAsyncWhatsApp, patch_supabase_client) -> None:
    result = await rider_agent.send_start_live_tracking_link(
        {"start_live_tracking_url": "https://track.example.com/start", "reply_to_msg_id": "msg-1"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    sent = fake_async_wa.sent[-1]
    assert sent.kwargs["header"] == "Enable Live Tracking"
    assert sent.kwargs["buttons"].url == "https://track.example.com/start"
    assert "live location tracking" in result.update["messages"][0].content


def test_legacy_start_tracking_helper_is_not_exposed_to_the_rider_agent() -> None:
    assert rider_agent.send_start_live_tracking_link not in rider_agent._rider_agent_tools


async def test_cancel_delivery_before_pickup_closes_thread_alerts_says_and_shows_reasons(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    """R3 order: close the thread, menu, overwatch alert, the card redrawn, then ONE new reason message LAST."""
    order = []

    async def verdict(_):
        return rider_agent.job_exit.Verdict.ASK_CONFIRM

    async def close(ctx):
        order.append("close")

    async def report(**kw):
        order.append(("alert", kw["dispatch_id"], kw["rider_phone"]))

    async def menu(_):
        order.append("menu")

    import channels.telegram.rider.commands as commands

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    monkeypatch.setattr(rider_agent, "_close_own_thread", close)
    monkeypatch.setattr(rider_agent.job_exit, "report_cancel", report)
    monkeypatch.setattr(commands, "sync_rider_menu", menu)
    patch_supabase_client.register_rpc("dispatch_cancel_before_pickup", FakeSupabaseResponse(data="cancelled dispatch 10 for order ELAS-ABCD-1"))

    orig_call = redraws.__call__

    async def tracked(messenger, ref, dispatch_id, **kw):
        order.append("card")
        return await orig_call(messenger, ref, dispatch_id, **kw)

    monkeypatch.setattr(rider_agent.rider_job_card, "redraw", tracked)

    result = await rider_agent.cancel_delivery_before_pickup(
        {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "rider_name": "Bas", "cancel_confirmed": True, "reply_to_msg_id": "m-1"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert order == ["close", "menu", ("alert", 10, "RIDER01"), "card"]
    last = fake_async_wa.sent[-1].kwargs
    assert last["text"] == "Why did you cancel *ELAS-ABCD-1*? Tap one:"
    assert [r.title for r in last["buttons"].sections[0].rows] == ["Vehicle problem", "Too far / wrong area"]
    assert not any("gone to other riders" in str(c.kwargs.get("text")) for c in fake_async_wa.sent)
    assert "resend" not in redraws.calls[-1][2] or redraws.calls[-1][2]["resend"] is False
    assert result.update["cancel_confirmed"] is False and result.update["cancel_confirm_token"] is None
    assert "awaiting_cancel_reason" not in result.update
    assert isinstance(result.update["messages"][-1], AIMessage) and result.update["messages"][-1].content.startswith("/dontRespond")
    assert patch_supabase_client.rpc_calls[-1].payload == {"name": "dispatch_cancel_before_pickup", "args": {"p_dispatch_id": 10}}


async def test_cancel_steps_are_independent(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    async def verdict(_):
        return rider_agent.job_exit.Verdict.ASK_CONFIRM

    async def boom(*a, **kw):
        raise RuntimeError("down")

    import channels.telegram.rider.commands as commands

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    monkeypatch.setattr(rider_agent, "_close_own_thread", boom)
    monkeypatch.setattr(rider_agent.job_exit, "report_cancel", boom)
    monkeypatch.setattr(commands, "sync_rider_menu", boom)
    patch_supabase_client.register_rpc("dispatch_cancel_before_pickup", FakeSupabaseResponse(data="cancelled dispatch 10 for order X"))
    result = await rider_agent.cancel_delivery_before_pickup(
        {"dispatch_id": 10, "order_number": "X", "cancel_confirmed": True}, "t", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert fake_async_wa.sent[-1].kwargs["text"] == "Why did you cancel *X*? Tap one:"
    assert redraws.calls
    assert result.update["messages"][-1].content == "/dontRespond: cancelled"


async def test_cancel_refused_by_a_pickup_race_redraws_picked_up(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    responses = iter([rider_agent.job_exit.Verdict.ASK_CONFIRM, rider_agent.job_exit.Verdict.REFUSE])

    async def verdict(_):
        return next(responses)

    async def refusal(state, ctx, words):
        pass

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    monkeypatch.setattr(rider_agent, "_exit_refusal", refusal)
    patch_supabase_client.register_rpc("dispatch_cancel_before_pickup", FakeSupabaseResponse(data="cannot cancel; dispatch status is pickedup"))
    await rider_agent.cancel_delivery_before_pickup(
        {"dispatch_id": 10, "order_number": "X", "cancel_confirmed": True}, "t", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert len(redraws.calls) == 1 and "resend" not in redraws.calls[0][2]  # the DB phase decides what shows


async def test_cancel_other_exits_redraw_the_card(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    async def verdict(_):
        return rider_agent.job_exit.Verdict.UNKNOWN

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    await rider_agent.cancel_delivery_before_pickup({"dispatch_id": 10, "order_number": "X"}, "t", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert len(redraws.calls) == 1
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", lambda _: _ask())  # not confirmed
    await rider_agent.cancel_delivery_before_pickup({"dispatch_id": 10, "order_number": "X"}, "t", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert len(redraws.calls) == 2


async def _ask():
    return rider_agent.job_exit.Verdict.ASK_CONFIRM


async def test_ask_cancel_confirmation_swaps_the_card_keyboard(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    redraws.ret = "tg:1:2"
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", lambda _: _ask())
    result = await rider_agent.request_cancel_confirmation(
        "cancel", {"dispatch_id": 10, "reply_to_msg_id": "tg:1:2", "messages": [HumanMessage("cancel")]}, "tool", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    token = result.update["cancel_confirm_token"]
    assert token and redraws.calls[-1][2]["confirm_token"] == token
    assert fake_async_wa.sent == []  # no separate message


async def test_ask_cancel_confirmation_falls_back_to_a_separate_message(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    redraws.ret = None
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", lambda _: _ask())
    result = await rider_agent.request_cancel_confirmation(
        "cancel", {"dispatch_id": 10, "messages": [HumanMessage("cancel")]}, "tool", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert result.update["cancel_confirm_token"]
    assert len(fake_async_wa.sent[-1].kwargs["buttons"]) == 2


async def test_restaurant_code_redraws_the_card_as_picked_up(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    _pickup_guard_setup(monkeypatch, patch_supabase_client, update_rows=[{"ok": 1}], current_status="pickedup")
    state = {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "reply_to_msg_id": "m-1"}
    rt = _runtime(client=patch_supabase_client, wa=fake_async_wa)
    await rider_agent.verify_restaurant_confirmation_code(99, state, "t", rt)
    assert redraws.calls == []  # a wrong code never redraws
    await rider_agent.verify_restaurant_confirmation_code(11, state, "t", rt)
    assert [c[:2] for c in redraws.calls] == [("m-1", 10)]


async def test_pickup_after_cancel_does_not_redraw_picked_up(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    _pickup_guard_setup(monkeypatch, patch_supabase_client, update_rows=[], current_status="declined")
    await rider_agent.verify_restaurant_confirmation_code(
        11, {"dispatch_id": 10, "order_number": "ELAS-ABCD-1"}, "t", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert redraws.calls == []


async def test_pickup_time_change_redraws_the_card(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    await rider_agent.notify_pickup_time_adjusted(
        {"rider_name": "Bas", "order_number": "X", "dispatch_id": 10, "reply_to_msg_id": "m-1", "pickup_time": "2026-05-09T11:40:00+00:00"},
        "t", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert [c[:2] for c in redraws.calls] == [("m-1", 10)]


@pytest.fixture
def verification_logs():
    lines = []
    sink = logger.add(lambda message: lines.append(message.record["message"]))
    try:
        yield lines
    finally:
        logger.remove(sink)


async def test_verify_restaurant_confirmation_code_wrong_and_success_paths(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws, verification_logs) -> None:
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register(table="delivery_dispatch", verb="update", response=FakeSupabaseResponse(data=[{"ok": True}]))
    webhook_calls = []
    observations = []

    async def _fake_rest_webhook(order_number, customer_id):
        webhook_calls.append((order_number, customer_id))

    class _Logger:
        async def info(self, message):
            webhook_calls.append(("log", message))

    async def _fake_wa_logger():
        return _Logger()

    class _FakeWaLocation:
        def __init__(self, *, wa_client=None):
            self.wa_client = wa_client

        async def observe_restaurant_confirmation(self, observation):
            observations.append(observation)
            return 0

    monkeypatch.setattr(rider_agent, "post_rider_event_restaurant_cc", _fake_rest_webhook)
    monkeypatch.setattr(rider_agent, "get_wa_logger", _fake_wa_logger)
    monkeypatch.setattr(rider_agent, "WaLocation", _FakeWaLocation)
    state = {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"}
    runtime = _runtime(client=patch_supabase_client, wa=fake_async_wa)

    wrong = await rider_agent.verify_restaurant_confirmation_code(99, state, "tool-1", runtime)
    assert wrong.update["messages"][0].content == "❌ Wrong *restaurant* confirmation code. Please try again. The restaurant has the 2-digit code on its order receipt."
    assert "99" not in wrong.update["messages"][0].content and "11" not in wrong.update["messages"][0].content
    assert fake_async_wa.sent[-1].kwargs["emoji"] == "❌"

    success = await rider_agent.verify_restaurant_confirmation_code(11, state, "tool-2", runtime)
    assert success.update["is_restaurant_confirmation_code_verified"] is True
    assert ("ELAS-ABCD-1", "447400000000") in webhook_calls
    assert observations[0].latitude == 51.5074
    assert observations[0].longitude == -0.1278
    assert patch_supabase_client.calls[-1].payload["status"] == "pickedup"
    assert [c[1] for c in redraws.calls] == [10]
    lines = [line for line in verification_logs if line.startswith("verify_restaurant_confirmation_code:")]
    assert lines == ["verify_restaurant_confirmation_code: dispatch_id=10 match=False", "verify_restaurant_confirmation_code: dispatch_id=10 match=True"]
    assert all("99" not in line and "11" not in line for line in lines)


def _pickup_guard_setup(monkeypatch, patch_supabase_client, *, update_rows, current_status):
    """Fake the pickup guard: the conditional UPDATE returns update_rows; the re-read returns current_status."""
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register(table="delivery_dispatch", verb="update", response=FakeSupabaseResponse(data=update_rows))
    patch_supabase_client.register(table="delivery_dispatch", verb="select", response=FakeSupabaseResponse(data=[{"status": current_status}]))
    events, logs, observations = [], [], []

    async def _event(order_number, customer_id):
        events.append(order_number)

    class _Logger:
        async def info(self, message):
            logs.append(message)

    async def _get_logger():
        return _Logger()

    class _Loc:
        async def observe_restaurant_confirmation(self, observation):
            observations.append(observation)
            return 0

    monkeypatch.setattr(rider_agent, "post_rider_event_restaurant_cc", _event)
    monkeypatch.setattr(rider_agent, "get_wa_logger", _get_logger)
    monkeypatch.setattr(rider_agent, "WaLocation", _Loc)
    return events, logs, observations


async def test_pickup_after_cancel_does_not_mark_pickedup(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    events, logs, observations = _pickup_guard_setup(monkeypatch, patch_supabase_client, update_rows=[], current_status="declined")
    state = {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"}

    result = await rider_agent.verify_restaurant_confirmation_code(11, state, "tool-1", _runtime(client=patch_supabase_client, wa=fake_async_wa))

    assert "cancelled and is no longer yours" in result.update["messages"][0].content
    assert "is_restaurant_confirmation_code_verified" not in result.update
    update_call = next(c for c in patch_supabase_client.calls if c.verb == "update")
    assert update_call.filters["eq:status"] == "assigned"
    assert update_call.filters["eq:dispatch_id"] == 10
    assert events == [] and logs == [] and observations == []
    assert fake_async_wa.sent == []  # no reaction


async def test_second_correct_restaurant_code_is_not_cancelled(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    events, logs, observations = _pickup_guard_setup(monkeypatch, patch_supabase_client, update_rows=[], current_status="pickedup")
    state = {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"}

    result = await rider_agent.verify_restaurant_confirmation_code(11, state, "tool-1", _runtime(client=patch_supabase_client, wa=fake_async_wa))

    assert "Already picked up" in result.update["messages"][0].content
    assert "cancelled" not in result.update["messages"][0].content
    assert fake_async_wa.sent[-1].kwargs["emoji"] == "✅"
    assert events == [] and logs == [] and observations == []


async def test_verify_customer_confirmation_code_wrong_path(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, verification_logs) -> None:
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))

    result = await rider_agent.verify_customer_confirmation_code(
        99,
        {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert result.update["messages"][0].content == "❌ Wrong *customer* confirmation code. Please try again. The customer has the 2-digit code."
    assert "99" not in result.update["messages"][0].content and "22" not in result.update["messages"][0].content
    assert fake_async_wa.sent[-1].kwargs["emoji"] == "❌"
    lines = [line for line in verification_logs if line.startswith("verify_customer_confirmation_code:")]
    assert lines == ["verify_customer_confirmation_code: dispatch_id=10 match=False"]
    assert all("99" not in line and "22" not in line for line in lines)


async def test_terminate_delivery_job_closes_thread(monkeypatch, patch_pg_pool, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    closed = []

    async def fake_close(thread_id):
        closed.append(thread_id)
        return True

    monkeypatch.setattr(rider_agent.rider_threads, "close", fake_close)
    assert "reason_for_decline" not in inspect.signature(rider_agent.terminate_delivery_job).parameters
    patch_supabase_client.register(table="delivery_dispatch", verb="select", response=FakeSupabaseResponse(data=[{"status": "completed"}]))

    result = await rider_agent.terminate_delivery_job(
        {"dispatch_id": 10, "reply_to_msg_id": "msg-1"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert not any(c.verb == "update" for c in patch_supabase_client.calls)
    assert "awaiting_cancel_reason" not in result.update
    assert fake_async_wa.sent[-1].kwargs["text"] == "Delivery job completed ✅, thank you."
    assert "buttons" not in fake_async_wa.sent[-1].kwargs
    assert closed == ["ORDELO-dispatch-10"]  # exactly the run's own thread (R2), not every thread of the phone


async def test_request_rider_current_location_sends_intro_and_request_and_records_id(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp
) -> None:
    recorded = []

    class _FakeWaLocation:
        def __init__(self, *, wa_client=None):
            self.wa_client = wa_client

        async def record_prompt_sent(self, request_id, message_id):
            recorded.append((request_id, message_id))

        async def mark_prompt_failed(self, request_id, reason):
            raise AssertionError("mark_prompt_failed should not be called on success")

    monkeypatch.setattr(rider_agent, "WaLocation", _FakeWaLocation)

    result = await rider_agent.request_rider_current_location(
        "Your customer is asking where you are.",
        {"wa_location_request_id": "req-1"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert fake_async_wa.sent[0].method == "send_message"
    assert fake_async_wa.sent[0].kwargs["text"] == "Your customer is asking where you are."
    assert fake_async_wa.sent[1].method == "request_location"
    assert recorded[0][0] == "req-1"
    assert result.update["wa_location_request_id"] is None
    assert result.update["force_wa_location_prompt"] is False
    assert "/dontRespond" in result.update["messages"][-1].content


async def test_request_rider_current_location_noop_without_pending_request(
    patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp
) -> None:
    result = await rider_agent.request_rider_current_location(
        "Your customer is asking where you are.",
        {},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert fake_async_wa.sent == []
    assert "No pending location request" in result.update["messages"][0].content


async def test_request_rider_current_location_marks_failed_on_send_error(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp
) -> None:
    failed = []

    class _FakeWaLocation:
        def __init__(self, *, wa_client=None):
            self.wa_client = wa_client

        async def record_prompt_sent(self, request_id, message_id):
            raise AssertionError("record_prompt_sent should not be called on failure")

        async def mark_prompt_failed(self, request_id, reason):
            failed.append((request_id, reason))

    async def _boom(**_kwargs):
        raise RuntimeError("wa down")

    monkeypatch.setattr(rider_agent, "WaLocation", _FakeWaLocation)
    monkeypatch.setattr(fake_async_wa, "request_location", _boom)

    result = await rider_agent.request_rider_current_location(
        "Your customer is asking where you are.",
        {"wa_location_request_id": "req-1"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert failed == [("req-1", "RuntimeError")]
    assert result.update["wa_location_request_id"] is None
    assert "Failed to send" in result.update["messages"][0].content


def test_agent_node_ends_on_a_trailing_ai_message() -> None:
    assert rider_agent.agent_node({"messages": [AIMessage("done")]}).goto == END


def test_agent_node_forces_location_tool_call_when_flagged() -> None:
    # Preceded by a plain AIMessage, mirroring the state after the LLM missed
    # the tool -- the deterministic branch must still fire, not hit the
    # trailing-AIMessage END guard.
    result = rider_agent.agent_node(
        {
            "force_wa_location_prompt": True,
            "wa_location_request_id": "req-1",
            "messages": [AIMessage("some earlier reply")],
        }
    )

    assert result.goto == "toolNode"
    call = result.update["messages"][0].tool_calls[0]
    assert call["name"] == "request_rider_current_location"
    assert "intro_message" in call["args"]


async def test_respond_node_sends_last_ai_message(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    result = await rider_agent.respond_node(
        {"reply_to_msg_id": "msg-1", "messages": [AIMessage("Hello rider")]},
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert result.goto == END
    assert fake_async_wa.sent[-1].kwargs == {"to": "RIDER01", "text": "Hello rider", "reply_to_message_id": "msg-1"}


async def test_verify_customer_confirmation_code_right_code_tells_the_restaurant_delivery_completed(
    monkeypatch, patch_pg_pool, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, verification_logs
) -> None:
    from utils_common.notify import restaurant_notifier
    from utils_common.notify.restaurant_notifier import DeliveryCompleted

    closed = []

    async def fake_close(thread_id):
        closed.append(thread_id)
        return True

    monkeypatch.setattr(rider_agent.rider_threads, "close", fake_close)
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register_rpc("dispatch_complete_func", FakeSupabaseResponse(data="completed"))
    monkeypatch.setattr(rider_agent, "client_ordelo", patch_supabase_client)
    seen = []

    async def fake_notify(notice):
        seen.append(notice)

    async def no_customer_event(*a, **kw):
        return None

    monkeypatch.setattr(restaurant_notifier, "notify", fake_notify)
    monkeypatch.setattr(rider_agent, "post_rider_event_customer_cc", no_customer_event)

    result = await rider_agent.verify_customer_confirmation_code(
        22,
        {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert result.update["is_customer_confirmation_code_verified"] is True
    assert [line for line in verification_logs if line.startswith("verify_customer_confirmation_code:")] == [
        "verify_customer_confirmation_code: dispatch_id=10 match=True"
    ]
    assert seen == [DeliveryCompleted("ELAS-ABCD-1", "ELAS")]
    assert closed == ["ORDELO-dispatch-10"]


def test_cancel_confirmation_requires_trusted_tap():
    from ordelo.rider_messaging import cancel_tap_text
    text = cancel_tap_text("12345678", "yes")
    tap = {"cancel_tap": True}
    # An untrusted message that merely looks like a tap is typed text (D7b): token dropped, card restored.
    state = {"cancel_confirm_token": "12345678", "messages": [HumanMessage(text)]}
    result = rider_agent.agent_node(state)
    assert result.goto == "restoreCard" and result.update == {"cancel_confirm_token": None, "card_note": None}
    state["messages"] = [HumanMessage(text, additional_kwargs=tap)]
    result = rider_agent.agent_node(state)
    assert result.update["cancel_confirmed"] is True
    assert result.update["messages"][0].tool_calls[0]["name"] == "cancel_delivery_before_pickup"


def test_agent_node_no_tap_restores_the_card():
    from ordelo.rider_messaging import cancel_tap_text
    state = {"cancel_confirm_token": "12345678",
             "messages": [HumanMessage(cancel_tap_text("12345678", "no"), additional_kwargs={"cancel_tap": True})]}
    result = rider_agent.agent_node(state)
    assert result.goto == "restoreCard"
    assert result.update == {"cancel_confirm_token": None, "cancel_confirmed": False, "card_note": "Okay, the job stays with you."}


def test_agent_node_expired_tap_restores_the_card():
    from ordelo.rider_messaging import cancel_tap_text
    state = {"cancel_confirm_token": "12345678",
             "messages": [HumanMessage(cancel_tap_text("87654321", "yes"), additional_kwargs={"cancel_tap": True})]}
    result = rider_agent.agent_node(state)
    assert result.goto == "restoreCard" and "expired" in result.update["card_note"]
    state["cancel_confirm_token"] = None
    assert rider_agent.agent_node(state).goto == "restoreCard"


def test_agent_node_cancel_request_forces_the_tool_without_llm(monkeypatch):
    def no_llm(_):
        raise AssertionError("the LLM must not run")
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=no_llm))
    state = {"messages": [HumanMessage("I want to cancel this job.", additional_kwargs={"cancel_request": True})]}
    result = rider_agent.agent_node(state)
    assert result.goto == "toolNode"
    call = result.update["messages"][0].tool_calls[0]
    assert call["name"] == "request_cancel_confirmation"
    assert call["args"] == {"rider_words": "I want to cancel this job."}


def test_cancel_request_words_typed_by_rider_still_go_to_llm(monkeypatch):
    seen = []
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda s: seen.append(1) or AIMessage("ok")))
    result = rider_agent.agent_node({"messages": [HumanMessage("I want to cancel this job.")]})
    assert seen and result.goto == "respondNode"


def test_typed_text_while_confirm_pending_drops_token_restores_card_and_reaches_llm(monkeypatch):
    state = {"cancel_confirm_token": "12345678", "messages": [HumanMessage("what's the code?")]}
    first = rider_agent.agent_node(state)
    assert first.goto == "restoreCard"
    state2 = {**state, **first.update}  # the token is gone
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda s: AIMessage("it is 11")))
    assert rider_agent.agent_node(state2).goto == "respondNode"


def test_restore_card_is_a_node_not_an_llm_tool():
    assert "restoreCard" in rider_agent.builder.nodes
    assert "restore_card_node" not in [t.name for t in rider_agent.rider_agent_tools]
    assert "restoreCard" not in [t.name for t in rider_agent.rider_agent_tools]
    names = [t.name for t in rider_agent.rider_agent_tools]
    assert "capture_reason_for_cancel_before_pickup" not in names


async def test_restore_card_node_says_the_note_only_when_the_card_was_not_redrawn(patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws) -> None:
    rt = _runtime(client=patch_supabase_client, wa=fake_async_wa)
    state = {"dispatch_id": 10, "reply_to_msg_id": "m-1", "card_note": "Okay, the job stays with you."}
    redraws.ret = "tg:1:2"
    result = await rider_agent.restore_card_node(state, rt)
    assert result.goto == END and result.update == {"card_note": None} and fake_async_wa.sent == []
    redraws.ret = None  # WhatsApp: no card
    result = await rider_agent.restore_card_node(state, rt)
    assert result.goto == END and fake_async_wa.sent[-1].kwargs["text"] == "Okay, the job stays with you."
    fake_async_wa.sent.clear()
    result = await rider_agent.restore_card_node({"dispatch_id": 10}, rt)  # D7b: no note
    assert result.goto == "riderAgent" and fake_async_wa.sent == []


async def test_customer_code_redraws_the_card_as_delivered_before_closing(
    monkeypatch, patch_pg_pool, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws
) -> None:
    from utils_common.notify import restaurant_notifier

    order = []

    async def fake_close(thread_id):
        order.append("close")
        return True

    async def tracked(messenger, ref, dispatch_id, **kw):
        order.append(("card", kw.get("now") is not None))

    async def none(*a, **kw):
        return None

    monkeypatch.setattr(rider_agent.rider_threads, "close", fake_close)
    monkeypatch.setattr(rider_agent.rider_job_card, "redraw", tracked)
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register_rpc("dispatch_complete_func", FakeSupabaseResponse(data="completed"))
    monkeypatch.setattr(rider_agent, "client_ordelo", patch_supabase_client)
    monkeypatch.setattr(restaurant_notifier, "notify", none)
    monkeypatch.setattr(rider_agent, "post_rider_event_customer_cc", none)
    await rider_agent.verify_customer_confirmation_code(
        22, {"dispatch_id": 10, "order_number": "ELAS-ABCD-1"}, "t", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert order == [("card", True), "close"]


async def test_cancel_confirmation_survives_an_old_checkpoint_with_awaiting_cancel_reason(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    """R10: a thread checkpointed before the deploy still has awaiting_cancel_reason=True; one turn must run cleanly."""
    from langgraph.checkpoint.memory import MemorySaver

    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "old-1"}}
    await graph.aupdate_state(config, {"awaiting_cancel_reason": True, "dispatch_id": 10, "order_number": "ELAS-ABCD-1",
                                       "messages": [AIMessage("Please tell me the reason")]}, as_node="toolNode")
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda s: AIMessage("Hi, anything else?")))
    ctx = _runtime(client=patch_supabase_client, wa=fake_async_wa).context
    ctx.pool = None
    result = await graph.ainvoke({"messages": [HumanMessage("vehicle problem")]}, config=config, context=ctx)
    assert result["messages"][-1].content == "Hi, anything else?"
    assert fake_async_wa.sent[-1].kwargs["text"] == "Hi, anything else?"


async def test_unconfirmed_cancel_never_calls_rpc(monkeypatch, patch_supabase_client, fake_async_wa):
    async def verdict(_):
        return rider_agent.job_exit.Verdict.ASK_CONFIRM
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    result = await rider_agent.cancel_delivery_before_pickup(
        {"dispatch_id": 10, "order_number": "ORDER"}, "tool", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert "Not confirmed" in result.update["messages"][0].content
    assert not patch_supabase_client.rpc_calls


async def test_terminate_assigned_sends_confirmation_without_closing(monkeypatch, patch_supabase_client, fake_async_wa, redraws):
    async def verdict(_):
        return rider_agent.job_exit.Verdict.ASK_CONFIRM
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    async def no_close(_):
        raise AssertionError("closed assigned job")
    monkeypatch.setattr(rider_agent, "_close_own_thread", no_close)
    result = await rider_agent.terminate_delivery_job({"dispatch_id": 10}, "tool", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert result.update["cancel_confirm_token"]
    assert redraws.calls[-1][2]["confirm_token"] == result.update["cancel_confirm_token"]  # in-card confirm first
    assert len(fake_async_wa.sent[-1].kwargs["buttons"]) == 2  # WhatsApp has no card: the separate message


async def test_terminate_picked_up_refuses_without_closing(monkeypatch, patch_supabase_client, fake_async_wa):
    async def verdict(_):
        return rider_agent.job_exit.Verdict.REFUSE
    async def refusal(state, ctx, words):
        await ctx.messenger.say("refused")
    async def no_close(_):
        raise AssertionError("closed picked-up job")
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    monkeypatch.setattr(rider_agent, "_exit_refusal", refusal)
    monkeypatch.setattr(rider_agent, "_close_own_thread", no_close)
    await rider_agent.terminate_delivery_job({"dispatch_id": 10}, "tool", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert fake_async_wa.sent[-1].kwargs["text"] == "refused"


async def test_cancel_rpc_refusal_does_not_claim_success(monkeypatch, patch_supabase_client, fake_async_wa):
    responses = iter([rider_agent.job_exit.Verdict.ASK_CONFIRM, rider_agent.job_exit.Verdict.REFUSE])
    async def verdict(_):
        return next(responses)
    calls = []
    async def refusal(state, ctx, words):
        calls.append(words)
        await ctx.messenger.say("refused")
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    monkeypatch.setattr(rider_agent, "_exit_refusal", refusal)
    patch_supabase_client.register_rpc("dispatch_cancel_before_pickup", FakeSupabaseResponse(data="cannot cancel; dispatch status is pickedup"))
    result = await rider_agent.cancel_delivery_before_pickup(
        {"dispatch_id": 10, "order_number": "ORDER", "cancel_confirmed": True, "messages": [HumanMessage("cancel")]},
        "tool", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert result.update["cancel_confirmed"] is False
    assert "not completed" in result.update["messages"][0].content
    assert calls == ["cancel"]


async def test_terminate_unknown_status_keeps_thread_open(monkeypatch, patch_supabase_client, fake_async_wa):
    async def verdict(_):
        return rider_agent.job_exit.Verdict.UNKNOWN
    async def no_close(_):
        raise AssertionError("closed job after failed status read")
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", verdict)
    monkeypatch.setattr(rider_agent, "_close_own_thread", no_close)
    result = await rider_agent.terminate_delivery_job({"dispatch_id": 10}, "tool", _runtime(client=patch_supabase_client, wa=fake_async_wa))
    assert "not closed" in result.update["messages"][0].content


class _FakeTelegramMessenger:
    """Minimal Telegram-like RiderMessenger recording sends/marks without hitting Bot API."""

    channel = "telegram"

    def __init__(self) -> None:
        self.said: list[str] = []
        self.marks: list[tuple[str, bool]] = []
        self.cancel_prompts: list[tuple[int, str, str]] = []

    async def say(self, text: str, *, header=None, reply_to=None, link=None) -> str:
        self.said.append(text)
        return f"tg:1:{len(self.said)}"

    async def mark(self, message_ref: str, *, ok: bool) -> None:
        self.marks.append((message_ref, ok))

    async def confirm_cancel(self, dispatch_id: int, token: str, text: str) -> str:
        self.cancel_prompts.append((dispatch_id, token, text))
        return f"tg:1:c{len(self.cancel_prompts)}"


def _make_ctx(client, messenger, *, recipient="RIDER01", thread_id="ORDELO-dispatch-10", dispatch_id=10):
    return SimpleNamespace(
        pool=None,
        client_ordelo=client,
        messenger=messenger,
        recipient=recipient,
        thread_id=thread_id,
        dispatch_id=dispatch_id,
    )


def _patch_pickup_and_delivery_side_effects(monkeypatch, patch_supabase_client, *, rest_code=60, cust_code=22):
    patch_supabase_client.register(
        table="delivery_summary",
        verb="select",
        response=FakeSupabaseResponse(data=[_summary_row(rest_confirmation_code=rest_code, cust_confirmation_code=cust_code)]),
    )
    patch_supabase_client.register(
        table="delivery_dispatch",
        verb="update",
        response=FakeSupabaseResponse(data=[{"ok": True}]),
    )
    patch_supabase_client.register(
        table="delivery_dispatch",
        verb="select",
        response=FakeSupabaseResponse(data=[{"status": "pickedup"}]),
    )
    patch_supabase_client.register_rpc("dispatch_complete_func", FakeSupabaseResponse(data="completed"))

    class _Logger:
        async def info(self, _message):
            pass

    async def _get_logger():
        return _Logger()

    class _Loc:
        async def observe_restaurant_confirmation(self, _observation):
            return 0

    async def _noop(*_a, **_kw):
        return None

    from utils_common.notify import restaurant_notifier

    monkeypatch.setattr(rider_agent, "client_ordelo", patch_supabase_client)
    monkeypatch.setattr(rider_agent, "get_wa_logger", _get_logger)
    monkeypatch.setattr(rider_agent, "WaLocation", _Loc)
    monkeypatch.setattr(rider_agent, "post_rider_event_restaurant_cc", _noop)
    monkeypatch.setattr(rider_agent, "post_rider_event_customer_cc", _noop)
    monkeypatch.setattr(restaurant_notifier, "notify", _noop)
    monkeypatch.setattr(rider_agent.rider_threads, "close", _noop)


@pytest.mark.parametrize("channel", ["whatsapp", "telegram"])
async def test_incident_replay_five_bare_60s_always_verify_on_both_channels(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, channel
) -> None:
    """Redacted incident replay (F1/D15): with reminder/notification turns in history, sending '60'
    five times triggers verify_restaurant_confirmation_code every time on both WhatsApp and Telegram,
    fires once per rider message, and the model writes the reply from the ToolMessage."""
    from langchain_core.messages import SystemMessage, ToolMessage
    from langgraph.checkpoint.memory import MemorySaver

    _patch_pickup_and_delivery_side_effects(monkeypatch, patch_supabase_client, rest_code=60, cust_code=22)

    llm_calls: list[list] = []

    def scripted_llm(state):
        llm_calls.append(list(state["messages"]))
        last = state["messages"][-1]
        assert isinstance(last, ToolMessage), "bare number must hit toolNode before the model runs"
        return AIMessage(f"Reply from tool: {last.content}")

    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=scripted_llm))

    messenger = WhatsAppRiderMessenger(fake_async_wa, "RIDER01") if channel == "whatsapp" else _FakeTelegramMessenger()
    ctx = _make_ctx(patch_supabase_client, messenger)
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": f"incident-{channel}"}}

    history = [
        SystemMessage("Rider accepted job ELAS-TEST-1."),
        AIMessage("Delivery instructions sent."),
        SystemMessage("Pickup alert due (offset -5)."),
        AIMessage("/dontRespond: Rider reminded about pickup, in about 5 min."),
        SystemMessage("Food is ready for pickup."),
        AIMessage("/dontRespond: Food is ready for pickup!"),
    ]
    await graph.aupdate_state(
        config,
        {
            "dispatch_id": 10,
            "order_number": "ELAS-TEST-1",
            "rider_name": "Bas",
            "is_restaurant_confirmation_code_verified": False,
            "is_customer_confirmation_code_verified": False,
            "messages": history,
        },
        as_node="toolNode",
    )

    for attempt in range(5):
        # Reset only the verified flag to replay the incident's repeated unverified "60" turns.
        await graph.aupdate_state(
            config,
            {"is_restaurant_confirmation_code_verified": False},
            as_node="toolNode",
        )
        result = await graph.ainvoke(
            {"messages": [HumanMessage("60")]},
            config=config,
            context=ctx,
        )
        tool_msgs = [m for m in result["messages"] if isinstance(m, ToolMessage)]
        assert len(tool_msgs) == attempt + 1
        assert tool_msgs[-1].name == "verify_restaurant_confirmation_code"
        assert "accepted" in tool_msgs[-1].content.lower()
        assert result["messages"][-1].content.startswith("Reply from tool:")

    assert len(llm_calls) == 5
    if channel == "whatsapp":
        assert len([c for c in fake_async_wa.sent if c.method == "send_message"]) == 5
    else:
        assert len(messenger.said) == 5


def test_bare_code_routing_whitespace_and_non_bare_text(monkeypatch) -> None:
    llm_seen: list[str] = []
    monkeypatch.setattr(
        rider_agent,
        "rider_agent",
        SimpleNamespace(invoke=lambda s: llm_seen.append(str(s["messages"][-1].content)) or AIMessage("handled by llm")),
    )

    for raw, expected in [("60", 60), ("  60 \n", 60), ("060", 60), ("5", 5), ("77", 77), ("44", 44)]:
        cmd = rider_agent.agent_node({
            "messages": [HumanMessage(raw)],
            "is_restaurant_confirmation_code_verified": False,
        })
        assert cmd.goto == "toolNode"
        call = cmd.update["messages"][0].tool_calls[0]
        assert call["name"] == "verify_restaurant_confirmation_code"
        assert call["args"] == {"restaurant_confirmation_code": expected}
    assert llm_seen == []

    for non_bare in ["restaurant code 60", "60?", "1234", "code: 60", ""]:
        cmd = rider_agent.agent_node({
            "messages": [HumanMessage(non_bare)],
            "is_restaurant_confirmation_code_verified": False,
        })
        assert cmd.goto == "respondNode"
    assert llm_seen == ["restaurant code 60", "60?", "1234", "code: 60", ""]


def test_bare_code_missing_or_old_state_and_both_verified(monkeypatch) -> None:
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda _s: AIMessage("already done")))

    # Old/missing state with no verified flags routes to restaurant check.
    cmd_missing = rider_agent.agent_node({"messages": [HumanMessage("60")]})
    assert cmd_missing.goto == "toolNode"
    assert cmd_missing.update["messages"][0].tool_calls[0]["name"] == "verify_restaurant_confirmation_code"

    # Restaurant verified, customer flag missing routes to customer check.
    cmd_cust = rider_agent.agent_node({
        "messages": [HumanMessage("22")],
        "is_restaurant_confirmation_code_verified": True,
    })
    assert cmd_cust.goto == "toolNode"
    assert cmd_cust.update["messages"][0].tool_calls[0]["name"] == "verify_customer_confirmation_code"

    # Both verified falls through to the model.
    cmd_done = rider_agent.agent_node({
        "messages": [HumanMessage("22")],
        "is_restaurant_confirmation_code_verified": True,
        "is_customer_confirmation_code_verified": True,
    })
    assert cmd_done.goto == "respondNode"


async def test_bare_code_wrong_code_keeps_job_unverified(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    from langchain_core.messages import ToolMessage
    from langgraph.checkpoint.memory import MemorySaver

    _patch_pickup_and_delivery_side_effects(monkeypatch, patch_supabase_client, rest_code=60, cust_code=22)
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda s: AIMessage(f"Try again: {s['messages'][-1].content}")))

    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"))
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "wrong-code-1"}}
    await graph.aupdate_state(config, {"dispatch_id": 10, "order_number": "ELAS-TEST-1"}, as_node="toolNode")

    result = await graph.ainvoke({"messages": [HumanMessage("99")]}, config=config, context=ctx)
    assert result.get("is_restaurant_confirmation_code_verified") is not True
    tool_msg = next(m for m in reversed(result["messages"]) if isinstance(m, ToolMessage))
    assert tool_msg.name == "verify_restaurant_confirmation_code"
    assert "Wrong *restaurant*" in tool_msg.content


async def test_bare_code_with_no_dispatch_does_not_hit_db(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    from langchain_core.messages import ToolMessage
    from langgraph.checkpoint.memory import MemorySaver

    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda s: AIMessage(s["messages"][-1].content)))
    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"), dispatch_id=None)
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "no-dispatch-1"}}

    result = await graph.ainvoke({"messages": [HumanMessage("60")]}, config=config, context=ctx)
    tool_msg = next(m for m in reversed(result["messages"]) if isinstance(m, ToolMessage))
    assert tool_msg.name == "verify_restaurant_confirmation_code"
    assert "NULL" in tool_msg.content
    assert patch_supabase_client.calls == []


async def test_bare_code_with_pending_cancel_prompt_clears_token_and_verifies(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws
) -> None:
    from langchain_core.messages import ToolMessage
    from langgraph.checkpoint.memory import MemorySaver

    _patch_pickup_and_delivery_side_effects(monkeypatch, patch_supabase_client, rest_code=60, cust_code=22)
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda s: AIMessage(f"OK: {s['messages'][-1].content}")))

    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"))
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "pending-cancel-code-1"}}
    await graph.aupdate_state(
        config,
        {"dispatch_id": 10, "order_number": "ELAS-TEST-1", "cancel_confirm_token": "abcd1234"},
        as_node="toolNode",
    )

    result = await graph.ainvoke({"messages": [HumanMessage("60")]}, config=config, context=ctx)
    assert result["cancel_confirm_token"] is None
    assert result["is_restaurant_confirmation_code_verified"] is True
    assert redraws.calls  # card restored before verifying
    tool_msg = next(m for m in reversed(result["messages"]) if isinstance(m, ToolMessage))
    assert tool_msg.name == "verify_restaurant_confirmation_code"


async def test_bare_44_before_pickup_fails_at_restaurant_then_77_then_44_completes(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp
) -> None:
    """D18: bare 44 before pickup goes to restaurant check and fails; bare 77 passes pickup; bare 44 then completes delivery."""
    from langchain_core.messages import ToolMessage
    from langgraph.checkpoint.memory import MemorySaver

    _patch_pickup_and_delivery_side_effects(monkeypatch, patch_supabase_client, rest_code=60, cust_code=22)
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda s: AIMessage(s["messages"][-1].content)))

    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"))
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "universal-codes-1"}}
    await graph.aupdate_state(config, {"dispatch_id": 10, "order_number": "ELAS-TEST-1"}, as_node="toolNode")

    r1 = await graph.ainvoke({"messages": [HumanMessage("44")]}, config=config, context=ctx)
    t1 = next(m for m in reversed(r1["messages"]) if isinstance(m, ToolMessage))
    assert t1.name == "verify_restaurant_confirmation_code"
    assert "Wrong *restaurant*" in t1.content
    assert r1.get("is_restaurant_confirmation_code_verified") is not True

    r2 = await graph.ainvoke({"messages": [HumanMessage("77")]}, config=config, context=ctx)
    t2 = next(m for m in reversed(r2["messages"]) if isinstance(m, ToolMessage))
    assert t2.name == "verify_restaurant_confirmation_code"
    assert r2["is_restaurant_confirmation_code_verified"] is True

    r3 = await graph.ainvoke({"messages": [HumanMessage("44")]}, config=config, context=ctx)
    t3 = next(m for m in reversed(r3["messages"]) if isinstance(m, ToolMessage))
    assert t3.name == "verify_customer_confirmation_code"
    assert r3["is_customer_confirmation_code_verified"] is True


@pytest.mark.parametrize("rider_text,quoted", [
    ("Yes", "Yes"),
    ("yes please", "yes please"),
    ("ok", "ok"),
    ("Yeah", "Yeah"),
    ("Sure, on my way", "Sure"),
    ("Everything is fine", "I want to cancel"),
    ("Where is the pickup?", ""),
])
async def test_unrelated_affirmative_or_bad_quote_never_opens_cancel_confirmation(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, rider_text, quoted
) -> None:
    """F2: even if the model calls request_cancel_confirmation, a bare affirmative or fabricated quote is refused
    with no verdict call and no cancel state left behind."""
    from langchain_core.messages import ToolMessage
    from langgraph.checkpoint.memory import MemorySaver

    async def no_verdict(_):
        raise AssertionError("job_exit.verdict_for must not be called for a refused cancel quote")

    calls = 0

    def scripted_llm(state):
        nonlocal calls
        calls += 1
        if calls == 1:
            return AIMessage(content="", tool_calls=[{
                "name": "request_cancel_confirmation",
                "args": {"rider_words": quoted},
                "id": "bad_cancel_1",
            }])
        last = state["messages"][-1]
        assert isinstance(last, ToolMessage)
        return AIMessage(f"Not cancelled: {last.content}")

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", no_verdict)
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=scripted_llm))

    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"))
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": f"bad-cancel-{hash((rider_text, quoted))}"}}
    await graph.aupdate_state(config, {"dispatch_id": 10, "order_number": "ELAS-TEST-1"}, as_node="toolNode")

    result = await graph.ainvoke({"messages": [HumanMessage(rider_text)]}, config=config, context=ctx)
    assert result.get("cancel_confirm_token") is None
    assert result.get("cancel_confirmed") is not True
    assert fake_async_wa.sent[-1].method == "send_message"
    assert "buttons" not in fake_async_wa.sent[-1].kwargs
    tool_msg = next(m for m in reversed(result["messages"]) if isinstance(m, ToolMessage))
    assert "not opened" in tool_msg.content.lower()


async def test_pending_cancel_prompt_plus_typed_yes_clears_token_and_refuses_cancel(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws
) -> None:
    from langgraph.checkpoint.memory import MemorySaver

    async def no_verdict(_):
        raise AssertionError("job_exit.verdict_for must not be called for typed 'yes'")

    calls = 0

    def scripted_llm(_state):
        nonlocal calls
        calls += 1
        if calls == 1:
            return AIMessage(content="", tool_calls=[{
                "name": "request_cancel_confirmation",
                "args": {"rider_words": "yes"},
                "id": "bad_cancel_yes",
            }])
        return AIMessage("Okay, staying on the job.")

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", no_verdict)
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=scripted_llm))

    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"))
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "pending-cancel-yes-1"}}
    await graph.aupdate_state(
        config,
        {"dispatch_id": 10, "order_number": "ELAS-TEST-1", "cancel_confirm_token": "abcd1234"},
        as_node="toolNode",
    )

    result = await graph.ainvoke({"messages": [HumanMessage("yes")]}, config=config, context=ctx)
    assert result["cancel_confirm_token"] is None
    assert result.get("cancel_confirmed") is not True
    assert redraws.calls


async def test_cancel_request_refused_after_intervening_system_message(monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp) -> None:
    from langchain_core.messages import SystemMessage

    async def no_verdict(_):
        raise AssertionError("job_exit.verdict_for must not be called on a notification turn")

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", no_verdict)
    state = {
        "dispatch_id": 10,
        "messages": [
            HumanMessage("I want to cancel"),
            SystemMessage("Pickup alert due."),
            AIMessage(content="", tool_calls=[{"name": "request_cancel_confirmation", "args": {"rider_words": "I want to cancel"}, "id": "t1"}]),
        ],
    }
    result = await rider_agent.request_cancel_confirmation(
        "I want to cancel", state, "t1", _runtime(client=patch_supabase_client, wa=fake_async_wa)
    )
    assert "cancel_confirm_token" not in result.update
    assert "not opened" in result.update["messages"][0].content.lower()


async def test_genuine_cancel_request_with_verbatim_quote_opens_confirmation(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp, redraws
) -> None:
    from langgraph.checkpoint.memory import MemorySaver

    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", lambda _: _ask())

    def scripted_llm(_state):
        return AIMessage(content="", tool_calls=[{
            "name": "request_cancel_confirmation",
            "args": {"rider_words": "need to cancel this job"},
            "id": "real_cancel_1",
        }])

    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=scripted_llm))

    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"))
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "genuine-cancel-1"}}
    await graph.aupdate_state(config, {"dispatch_id": 10, "order_number": "ELAS-TEST-1"}, as_node="toolNode")

    result = await graph.ainvoke(
        {"messages": [HumanMessage("Sorry, I need to cancel this job please.")]},
        config=config,
        context=ctx,
    )
    assert result["cancel_confirm_token"]
    assert result["cancel_confirmed"] is False


async def test_trusted_cancel_tap_and_confirm_tap_keep_precedence(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp
) -> None:
    from langgraph.checkpoint.memory import MemorySaver

    def no_llm(_state):
        raise AssertionError("trusted tap must not invoke the model")

    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=no_llm))
    monkeypatch.setattr(rider_agent.job_exit, "verdict_for", lambda _: _ask())

    ctx = _make_ctx(patch_supabase_client, WhatsAppRiderMessenger(fake_async_wa, "RIDER01"))
    graph = rider_agent.builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "trusted-tap-1"}}
    await graph.aupdate_state(config, {"dispatch_id": 10, "order_number": "ELAS-TEST-1"}, as_node="toolNode")

    result = await graph.ainvoke(
        {"messages": [HumanMessage("yes", additional_kwargs={"cancel_request": True})]},
        config=config,
        context=ctx,
    )
    assert result["cancel_confirm_token"]
    assert result["cancel_confirmed"] is False


@pytest.mark.parametrize("rpc_result, expected_verified, expected_customer, expected_kitchen, expected_mark, expected_close, expected_substr", [
    ("already_completed", True, 1, 0, False, True, "already recorded as completed"),
    ("already_failed", False, 0, 0, False, False, "already recorded this delivery as not delivered"),
    ("not_active", False, 0, 0, False, False, "not recorded"),
    ("unexpected", False, 0, 0, False, False, "not recorded"),
])
async def test_verify_customer_confirmation_code_non_completed_outcomes(
    monkeypatch, patch_pg_pool, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp,
    rpc_result, expected_verified, expected_customer, expected_kitchen, expected_mark, expected_close, expected_substr,
) -> None:
    from utils_common.notify import restaurant_notifier

    closed, customer_events, kitchen_notices = [], [], []

    async def fake_close(thread_id):
        closed.append(thread_id)
        return True

    async def fake_customer(*a, **kw):
        customer_events.append(a)

    async def fake_kitchen(notice):
        kitchen_notices.append(notice)

    async def noop_menu(_rider_id):
        return None

    async def noop_redraw(*a, **kw):
        return None

    monkeypatch.setattr(rider_agent.rider_threads, "close", fake_close)
    monkeypatch.setattr(rider_agent, "post_rider_event_customer_cc", fake_customer)
    monkeypatch.setattr(restaurant_notifier, "notify", fake_kitchen)
    monkeypatch.setattr(rider_agent.rider_job_card, "redraw", noop_redraw)
    monkeypatch.setattr("channels.telegram.rider.commands.sync_rider_menu", noop_menu)
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register_rpc("dispatch_complete_func", FakeSupabaseResponse(data=rpc_result))
    monkeypatch.setattr(rider_agent, "client_ordelo", patch_supabase_client)

    result = await rider_agent.verify_customer_confirmation_code(
        22,
        {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert bool(result.update.get("is_customer_confirmation_code_verified")) is expected_verified
    assert len(customer_events) == expected_customer
    assert len(kitchen_notices) == expected_kitchen
    assert any(c.kwargs.get("emoji") == "✅" for c in fake_async_wa.sent) is expected_mark
    assert bool(closed) is expected_close
    assert expected_substr in result.update["messages"][0].content


async def test_verify_customer_confirmation_code_rpc_exception_sends_nothing(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp
) -> None:
    from utils_common.notify import restaurant_notifier

    customer_events, kitchen_notices = [], []

    async def fake_customer(*a, **kw):
        customer_events.append(a)

    async def fake_kitchen(notice):
        kitchen_notices.append(notice)

    monkeypatch.setattr(rider_agent, "post_rider_event_customer_cc", fake_customer)
    monkeypatch.setattr(restaurant_notifier, "notify", fake_kitchen)
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register_rpc("dispatch_complete_func", RuntimeError("db down"))
    monkeypatch.setattr(rider_agent, "client_ordelo", patch_supabase_client)

    result = await rider_agent.verify_customer_confirmation_code(
        22, {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"},
        "tool-1", _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert "is_customer_confirmation_code_verified" not in result.update
    assert customer_events == [] and kitchen_notices == []
    assert "not recorded" in result.update["messages"][0].content


async def test_verify_customer_confirmation_code_notice_failure_still_closes_thread(
    monkeypatch, patch_supabase_client, fake_async_wa: FakeAsyncWhatsApp
) -> None:
    from utils_common.notify import restaurant_notifier

    closed = []

    async def fake_close(thread_id):
        closed.append(thread_id)
        return True

    async def boom(*a, **kw):
        raise RuntimeError("webhook down")

    async def noop(*a, **kw):
        return None

    monkeypatch.setattr(rider_agent.rider_threads, "close", fake_close)
    monkeypatch.setattr(rider_agent, "post_rider_event_customer_cc", boom)
    monkeypatch.setattr(restaurant_notifier, "notify", boom)
    monkeypatch.setattr(rider_agent.rider_job_card, "redraw", noop)
    monkeypatch.setattr("channels.telegram.rider.commands.sync_rider_menu", noop)
    patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[_summary_row()]))
    patch_supabase_client.register_rpc("dispatch_complete_func", FakeSupabaseResponse(data="completed"))
    monkeypatch.setattr(rider_agent, "client_ordelo", patch_supabase_client)

    result = await rider_agent.verify_customer_confirmation_code(
        22, {"dispatch_id": 10, "order_number": "ELAS-ABCD-1", "latest_wa_msg_id": "wa-msg"},
        "tool-1", _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )

    assert result.update["is_customer_confirmation_code_verified"] is True
    assert closed == ["ORDELO-dispatch-10"]
