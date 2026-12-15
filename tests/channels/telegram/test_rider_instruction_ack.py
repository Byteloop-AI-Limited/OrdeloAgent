"""The rider bot's "👍 Got it" under updated delivery instructions (ri1), driven through a real Dispatcher offline.

channels/telegram/rider/jobs.py on_instruction_ack. Scenario rows (telegram-vertification-loop): allowed actor, unlinked,
another rider's job, not inflight, closed thread, stale revision, duplicate tap, redelivery, RPC down, callback size.
"""

from __future__ import annotations

import pytest
from aiogram.methods import EditMessageReplyMarkup
from aiogram.types import Update

from channels.telegram.bots import build_rider_dispatcher
from channels.telegram.callbacks import RiderInstructionAck, fits_callback_limit
from channels.telegram.rider import jobs
from config.tgram_setting import TgramBotSettings
from ordelo import rider_instructions
from ordelo.agents.rider_threads import RiderThread

from .conftest import callback_update

pytestmark = pytest.mark.usefixtures("inbox_db")

SETTINGS = TgramBotSettings.for_bot("rider", {"tgram_rider_bot_token": "654321:TEST-rider", "tgram_rider_webhook_secret": "abc"})
PHONE = "447700900501"
ORDER = "ELAS-ABCD-1"


async def feed(bot, payload: dict):
    dp = build_rider_dispatcher(SETTINGS)
    await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))


@pytest.fixture
def linked(rider_db):
    return rider_db.add(PHONE, tuid=111, tcid=111)


@pytest.fixture
def threads(monkeypatch):
    class T:
        by_dispatch = {7: RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER, dispatch_status="assigned",
                                      channel="telegram", tcid=111, inflight=True)}

    t = T()

    async def for_dispatch(dispatch_id):
        return t.by_dispatch.get(dispatch_id)

    monkeypatch.setattr(jobs.rider_threads, "for_dispatch", for_dispatch)
    return t


@pytest.fixture
def ack(monkeypatch):
    class A:
        result = "acknowledged"
        fail = False
        acks: list = []
        events: list = []

    a = A()
    a.acks, a.events = [], []

    async def acknowledge(order_number, revision, dispatch_id):
        if a.fail:
            raise RuntimeError("rpc down")
        a.acks.append((order_number, revision, dispatch_id))
        return rider_instructions.AckOutcome(a.result)

    async def publish_acknowledged(order_number, revision):
        a.events.append((order_number, revision))

    monkeypatch.setattr(jobs.rider_instructions, "acknowledge", acknowledge)
    monkeypatch.setattr(jobs.rider_instructions, "publish_acknowledged", publish_acknowledged)
    return a


def tap(revision=3, dispatch=7, **kw):
    payload = callback_update(RiderInstructionAck(d=dispatch, r=revision).pack(), **kw)
    payload["callback_query"]["message"]["reply_markup"] = {"inline_keyboard": [
        [{"text": "Dropoff Location", "callback_data": f"rj1:{dispatch}:dr"}],
        [{"text": "👍 Got it", "callback_data": f"ri1:{dispatch}:{revision}"}]]}
    return payload


def test_callback_shape_and_size():
    assert RiderInstructionAck(d=84217, r=3).pack() == "ri1:84217:3"
    assert fits_callback_limit(RiderInstructionAck(d=2_147_483_647, r=2_147_483_647))


async def test_got_it_acknowledges_publishes_the_event_and_thanks(recording_bot, linked, threads, ack):
    bot, session = recording_bot
    await feed(bot, tap())
    assert ack.acks == [(ORDER, 3, 7)] and ack.events == [(ORDER, 3)]
    assert session.answers == [("Thanks — the customer will be told.", False)]
    assert jobs.INSTRUCTIONS_THANKS == "Thanks — the customer will be told."


async def test_a_second_tap_is_a_duplicate_and_tells_the_customer_nothing(recording_bot, linked, threads, ack):
    bot, session = recording_bot
    ack.result = "duplicate"
    await feed(bot, tap())
    assert ack.events == [] and session.answers == [("Already noted.", False)]


async def test_stale_revision(recording_bot, linked, threads, ack):
    bot, session = recording_bot
    ack.result = "stale"
    await feed(bot, tap(revision=2))
    assert ack.events == [] and session.answers == [("These instructions were updated again.", True)]
    (edit,) = [c for c in session.calls if isinstance(c, EditMessageReplyMarkup)]  # only the dead button is removed
    assert [b.callback_data for row in edit.reply_markup.inline_keyboard for b in row] == ["rj1:7:dr"]


async def test_not_found_is_expired(recording_bot, linked, threads, ack):
    bot, session = recording_bot
    ack.result = "not_found"
    await feed(bot, tap())
    assert ack.events == [] and session.answers == [(jobs.EXPIRED, False)]


async def test_not_inflight_is_refused_before_the_rpc(recording_bot, linked, threads, ack):
    bot, session = recording_bot
    threads.by_dispatch[7] = RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER,
                                         dispatch_status="assigned", channel="telegram", tcid=111, inflight=False)
    await feed(bot, tap())
    assert ack.acks == [] and session.answers == [("This delivery is no longer assigned to you.", True)]


async def test_another_riders_job_is_refused(recording_bot, rider_db, threads, ack):
    bot, session = recording_bot
    rider_db.add("447700900999", tuid=111, tcid=111)
    await feed(bot, tap())
    assert ack.acks == [] and session.answers == [(jobs.NOT_YOURS, True)]


async def test_unlinked_person_is_refused(recording_bot, rider_db, threads, ack):
    bot, session = recording_bot
    await feed(bot, tap())
    assert ack.acks == [] and session.answers == [(jobs.NOT_LINKED, True)]


@pytest.mark.parametrize("thread, alert", [(None, True), (RiderThread("ORDELO-dispatch-7", PHONE, is_active=False, dispatch_id=7), False)])
async def test_closed_or_missing_thread_says_expired(recording_bot, linked, threads, ack, thread, alert):
    bot, session = recording_bot
    threads.by_dispatch[7] = thread
    await feed(bot, tap())
    assert ack.acks == [] and session.answers == [(jobs.EXPIRED, alert)]


async def test_rpc_down_says_try_again_and_publishes_nothing(recording_bot, linked, threads, ack):
    bot, session = recording_bot
    ack.fail = True
    await feed(bot, tap())
    assert ack.events == [] and session.answers == [(jobs.TROUBLE, True)]


async def test_redelivered_update_runs_once(recording_bot, linked, threads, ack, inbox_db):
    bot, _ = recording_bot
    payload = tap(update_id=601)
    await feed(bot, payload)
    await feed(bot, payload)
    assert ack.acks == [(ORDER, 3, 7)] and ack.events == [(ORDER, 3)]
    assert inbox_db.status_of(601, "rider") == "done"
