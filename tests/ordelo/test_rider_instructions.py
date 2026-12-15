"""Phase 4, rider side: updated delivery instructions (ordelo/rider_instructions.py, the job-card resend, the forced agent tool).

Offline: REST by the fake Supabase client, the agent runner and the progress gate faked at their seams, the messenger recording.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from channels.telegram.keyboards import rider_job_card_markup
from ordelo import rider_instructions, rider_job_card
from ordelo.agents import rider_agent
from ordelo.delivery_progress import DeliveryProgress
from ordelo.rider_messaging.fake import RecordingRiderMessenger
from ordelo.rider_messaging.job_card import JobCardDetails, instructions_update_view, job_card_view
from tests.fixtures.fake_supabase import FakeSupabaseResponse

ORDER = "ELAS-ABCD-1"
DISPATCH = {"order_number": ORDER, "status": "assigned", "status_update_dtts": "2026-07-09T12:41:00",
            "rider_payout": 5.5, "distance": 2.3, "reason_for_decline": None}
SUMMARY = {"order_number": ORDER, "pickup_time": "2026-07-09T12:30:00+00:00", "rest_name": "Elai", "rest_address": "1 Test Street"}
NOTES = {"notes": "Make it spicy\nDelivery instructions: gate code 4321", "kitchen_note": "Make it spicy"}


def details(**kw) -> JobCardDetails:
    base = dict(dispatch_id=84217, order_number=ORDER, dispatch_status="assigned", status_at=None,
                pickup_time="2026-07-09T12:30:00+00:00", rest_name="Elai", rest_address="1 Test Street",
                rider_payout=5.5, distance=2.3, rider_name="Bas")
    return JobCardDetails(**{**base, **kw})


# ---- the views ------------------------------------------------------------------------------------------------------
def test_update_message_is_a_heads_up_with_the_latest_notes_and_the_got_it_button():
    view = instructions_update_view(details(rider_note="Delivery instructions: gate code 4321"), 3)
    assert view.header == f"🌟 {ORDER} 🌟"
    assert view.text.startswith("📝 *Heads up Bas, the customer has updated the delivery instructions:*")
    assert "gate code 4321" in view.text
    assert [[(b.action, b.value) for b in row] for row in view.rows] == [[("ri", "3")]]
    data = [b.callback_data for row in rider_job_card_markup(view).inline_keyboard for b in row]
    assert data == ["ri1:84217:3"]


def test_update_message_without_a_rider_name_or_notes():
    view = instructions_update_view(details(rider_name=None, dispatch_status="pickedup"), 2)
    assert view.text == "📝 *Heads up, the customer has updated the delivery instructions:*" and view.phase == "picked_up"


def test_cards_carry_no_got_it_button():
    for status, phase in (("assigned", "assigned"), ("pickedup", "picked_up")):
        view = job_card_view(details(dispatch_status=status), phase)
        assert all(b.action != "ri" for row in view.rows for b in row) and "Heads up" not in view.text


# ---- announce_updated ----------------------------------------------------------------------------------------------
@pytest.fixture
def db(patch_supabase_client):
    def put(**dispatch_overrides):
        patch_supabase_client.register(table="delivery_dispatch", verb="select",
                                       response=FakeSupabaseResponse(data=[{**DISPATCH, **dispatch_overrides}]))
        patch_supabase_client.register(table="delivery_summary", verb="select", response=FakeSupabaseResponse(data=[SUMMARY]))
        patch_supabase_client.register(table="food_order", verb="select", response=FakeSupabaseResponse(data=[NOTES]))

    put()
    return put


async def test_announce_edits_the_card_in_place_then_sends_a_new_heads_up_under_it(db):
    fake = RecordingRiderMessenger("telegram")
    ref = await rider_job_card.announce_updated(fake, "card", 10, 3, rider_name="Bas")
    assert fake.methods == ["update_job_card", "instructions_updated"]
    (_, edit), (_, sent) = fake.calls
    assert edit["ref"] == "card" and "gate code 4321" in edit["view"].text and edit["resend"] is False
    assert all(b.action != "ri" for row in edit["view"].rows for b in row)
    assert ref == "fake:1" and sent["reply_to"] == "card"  # a NEW message, threaded under the card
    assert "Delivery instructions: gate code 4321" in sent["view"].text and "spicy" not in sent["view"].text
    assert sent["view"].rows == ((sent["view"].rows[0][0],),) and sent["view"].rows[0][0].value == "3"


async def test_announce_without_a_card_ref_still_sends_the_message(db):
    fake = RecordingRiderMessenger("telegram")
    assert await rider_job_card.announce_updated(fake, None, 10, 3) == "fake:1"
    assert fake.methods == ["instructions_updated"]


async def test_a_failed_card_edit_does_not_stop_the_message(db):
    class EditBoom(RecordingRiderMessenger):
        async def update_job_card(self, ref, view, *, resend=False):
            raise RuntimeError("edit failed")

    fake = EditBoom("telegram")
    assert await rider_job_card.announce_updated(fake, "card", 10, 3) is not None
    assert fake.methods == ["instructions_updated"]


@pytest.mark.parametrize("overrides", [{"status": "completed"}, {"status": "declined"}])
async def test_announce_skips_finished_jobs(db, overrides):
    db(**overrides)
    fake = RecordingRiderMessenger()
    assert await rider_job_card.announce_updated(fake, "card", 10, 3) is None and fake.calls == []


async def test_announce_never_raises(db):
    class Boom(RecordingRiderMessenger):
        async def instructions_updated(self, view, *, reply_to=None):
            raise RuntimeError("telegram down")

    assert await rider_job_card.announce_updated(Boom(), "card", 10, 3) is None


async def test_a_newly_assigned_rider_reads_the_latest_notes(db, patch_supabase_client):
    """A replacement rider's first card is built from food_order.notes at that moment (agent_app_handlers L437)."""
    patch_supabase_client.register(table="food_order", verb="select", response=FakeSupabaseResponse(
        data=[{"notes": "Make it spicy\nDelivery instructions: NEW instruction", "kitchen_note": "Make it spicy"}]))
    assert rider_job_card.read_rider_note(ORDER) == "Delivery instructions: NEW instruction"


# ---- the tool and the graph ----------------------------------------------------------------------------------------
def _runtime(messenger):
    return SimpleNamespace(context=SimpleNamespace(messenger=messenger, recipient="RIDER01", thread_id="t", dispatch_id=10))


async def test_tool_edits_the_card_sends_the_heads_up_and_disarms_the_cue(db):
    fake = RecordingRiderMessenger("telegram")
    result = await rider_agent.send_updated_delivery_instructions(
        3, {"dispatch_id": 10, "rider_name": "Bas", "reply_to_msg_id": "card", "instruction_revision": 3}, "tool-1",
        _runtime(fake))
    assert fake.methods == ["update_job_card", "instructions_updated"]
    assert fake.calls[1][1]["reply_to"] == "card"
    assert result.update["instruction_revision"] is None and "reply_to_msg_id" not in result.update  # still the card
    assert isinstance(result.update["messages"][0], ToolMessage)
    assert result.update["messages"][-1].content == rider_agent.INSTRUCTIONS_SENT  # /dontRespond: no second message


async def test_tool_reports_not_sent_and_still_disarms(db):
    db(status="completed")
    fake = RecordingRiderMessenger()
    result = await rider_agent.send_updated_delivery_instructions(
        3, {"dispatch_id": 10, "instruction_revision": 3}, "tool-1", _runtime(fake))
    assert fake.calls == [] and result.update["instruction_revision"] is None
    assert result.update["messages"][-1].content == rider_agent.INSTRUCTIONS_NOT_SENT
    assert rider_instructions._SENT_MARK not in rider_agent.INSTRUCTIONS_NOT_SENT


@pytest.mark.parametrize("cue", [None, 2])
async def test_a_model_made_call_without_the_matching_cue_sends_nothing(db, cue):
    """Branch review 12 Dec: the tool is visible to the rider model; only the seeded revision may send a card."""
    fake = RecordingRiderMessenger("telegram")
    result = await rider_agent.send_updated_delivery_instructions(
        3, {"dispatch_id": 10, "instruction_revision": cue}, "tool-1", _runtime(fake))
    assert fake.methods == [] and result.update["messages"][-1].content == rider_agent.INSTRUCTIONS_NOT_SENT


def test_the_tool_is_registered_and_documented():
    assert "send_updated_delivery_instructions" in [t.name for t in rider_agent.rider_agent_tools]
    assert "send_updated_delivery_instructions" in rider_agent.rider_agent_prompt


def test_agent_node_forces_the_tool_without_the_llm():
    out = rider_agent.agent_node({"instruction_revision": 3, "messages": [AIMessage("earlier")]})
    call = out.update["messages"][0].tool_calls[0]
    assert out.goto == "toolNode" and call["name"] == "send_updated_delivery_instructions" and call["args"] == {"revision": 3}


def test_agent_node_does_not_loop_on_a_failed_tool(monkeypatch):
    monkeypatch.setattr(rider_agent, "rider_agent", SimpleNamespace(invoke=lambda state: AIMessage("ok")))
    out = rider_agent.agent_node({"instruction_revision": 3, "messages": [ToolMessage("error", tool_call_id="x")]})
    assert out.goto == "respondNode"  # the cue is not forced again after a tool error


# ---- notify_rider --------------------------------------------------------------------------------------------------
@pytest.fixture
def notify(monkeypatch):
    class N:
        progress = (DeliveryProgress.AWAITING_PICKUP, {"dispatch_id": 10, "rider_id": "RIDER01", "order_number": ORDER})
        answer = rider_agent.INSTRUCTIONS_SENT
        runs: list = []
        marks: list = []
        raise_run = False
        raise_mark = False

    n = N()
    n.runs, n.marks, n.clears = [], [], []

    async def gate(*, order_number=None, rider_id=None):
        return n.progress

    async def run(**kwargs):
        if n.raise_run:
            raise RuntimeError("graph down")
        n.runs.append(kwargs)
        return n.answer

    async def mark(order_number, revision, dispatch_id):
        if n.raise_mark:
            raise RuntimeError("rpc down")
        n.marks.append((order_number, revision, dispatch_id))
        return "marked"

    monkeypatch.setattr(rider_instructions, "check_delivery_progress", gate)
    async def clear(recipient, *, dispatch_id=None):
        n.clears.append((recipient, dispatch_id))

    monkeypatch.setattr("ordelo.agents.agent_runner.run_rider_agent_w_custom_msg", run)
    monkeypatch.setattr("ordelo.agents.agent_runner.clear_instruction_cue", clear)
    monkeypatch.setattr(rider_instructions, "mark_notified", mark)
    return n


async def test_notify_runs_the_rider_agent_on_the_inflight_dispatch(notify):
    assert await rider_instructions.notify_rider(ORDER, 3) == "sent"
    (run,) = notify.runs
    assert run["recipient"] == "RIDER01" and run["dispatch_id"] == 10  # the agent graph, never a side-channel send
    assert run["state_update_dict"] == {"instruction_revision": 3} and ORDER in run["system_msg"]
    assert notify.marks == [(ORDER, 3, 10)]
    assert notify.clears == [("RIDER01", 10)]  # the single-use cue is disarmed after the run


async def test_notify_also_reaches_a_rider_who_has_picked_up(notify):
    notify.progress = (DeliveryProgress.PICKED_UP, notify.progress[1])
    assert await rider_instructions.notify_rider(ORDER, 3) == "sent"


async def test_notify_without_an_inflight_rider(notify):
    notify.progress = (DeliveryProgress.NOT_IN_PROGRESS, None)
    assert await rider_instructions.notify_rider(ORDER, 3) == "no_rider"
    assert notify.runs == [] and notify.marks == []


async def test_notify_with_no_open_thread_is_no_rider(notify):
    notify.answer = None
    assert await rider_instructions.notify_rider(ORDER, 3) == "no_rider" and notify.marks == []


@pytest.mark.parametrize("setup", ["unknown", "run_raises", "card_not_sent"])
async def test_notify_failures_return_failed_and_never_raise(notify, setup):
    if setup == "unknown":
        notify.progress = (DeliveryProgress.UNKNOWN, None)
    elif setup == "run_raises":
        notify.raise_run = True
    else:
        notify.answer = rider_agent.INSTRUCTIONS_NOT_SENT
    assert await rider_instructions.notify_rider(ORDER, 3) == "failed" and notify.marks == []
    if setup == "run_raises":
        assert notify.clears == [("RIDER01", 10)]  # a failed run must not leave the cue to fire on the next message


async def test_a_failed_notified_stamp_does_not_fail_the_notification(notify):
    notify.raise_mark = True
    assert await rider_instructions.notify_rider(ORDER, 3) == "sent"


# ---- RPC wrappers and the customer event ---------------------------------------------------------------------------
class _Rpc:
    def __init__(self, data):
        self.data, self.calls = data, []

    def rpc(self, name, args):
        self.calls.append((name, args))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.data))


@pytest.mark.parametrize("result", ["acknowledged", "duplicate", "stale", "not_found"])
async def test_acknowledge_passes_the_rpc_result_through(monkeypatch, result):
    rpc = _Rpc({"result": result})
    monkeypatch.setattr(rider_instructions, "client_ordelo_service", rpc)
    out = await rider_instructions.acknowledge(ORDER, 3, 10)
    assert out.result == result
    assert rpc.calls == [("rider_instruction_acknowledge", {"p_order_number": ORDER, "p_revision": 3, "p_dispatch_id": 10})]


async def test_mark_notified_calls_its_rpc_and_rejects_a_bad_shape(monkeypatch):
    rpc = _Rpc({"result": "marked"})
    monkeypatch.setattr(rider_instructions, "client_ordelo_service", rpc)
    assert await rider_instructions.mark_notified(ORDER, 3, 10) == "marked"
    assert rpc.calls[0][0] == "rider_instruction_mark_notified"
    monkeypatch.setattr(rider_instructions, "client_ordelo_service", _Rpc(None))
    with pytest.raises(RuntimeError):
        await rider_instructions.acknowledge(ORDER, 3, 10)


async def test_publish_acknowledged_uses_the_contract_event(monkeypatch):
    seen = []

    async def fake_publish(order_number, event):
        seen.append((order_number, event))

    monkeypatch.setattr(rider_instructions, "publish", fake_publish)
    await rider_instructions.publish_acknowledged(ORDER, 4)
    ((order, event),) = seen
    assert order == ORDER and event.event_type == "rider_instructions_acknowledged"
    assert event.event_key == "rider_instructions_acknowledged:4" and event.is_estimate is False
