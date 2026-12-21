"""The rider bot's job handlers (phase R4), driven through a real Dispatcher offline.

channels/telegram/rider/jobs.py: offer taps (ro1), job-card taps (rj1 incl. cx Cancel), cancel confirms (rc1), cancel
reasons (rr1), /job and a rider's text.
The domain calls are faked at their seams: dispatch_channel (the offer row), dispatch_actions.respond_to_offer (the shared
offer rules, tested in tests/ordelo/test_dispatch_actions.py), rider_threads (the thread SQL, tested in
tests/sql/test_rider_threads_sql.py) and the agent runner (only the spawned coroutine is captured).
Scenario rows (telegram-vertification-loop): allowed actor, not linked, another rider's offer/job, stale/closed job,
DB down, wrong channel, callbacks within 64 bytes.
"""

from __future__ import annotations

import pytest
from aiogram.methods import EditMessageText, SendChatAction, SendMessage
from aiogram.types import Update

from channels.telegram.bots import build_rider_dispatcher
from channels.telegram.callbacks import RiderCancelReason, RiderJobAction, RiderOffer, fits_callback_limit
from channels.telegram.keyboards import rider_cancel_reason_kb, rider_job_card_markup, rider_offer_kb
from channels.telegram.rider import jobs
from config.tgram_setting import TgramBotSettings
from ordelo import dispatch_actions
from ordelo.agents.rider_threads import RiderThread
from ordelo.rider_messaging import DispatchChannel, JOB_CARD_ACTIONS
from ordelo.rider_messaging.job_card import JobCardDetails, job_card_view

from tests.ordelo.fake_cancel_reasons import FakeCancelReasonDb

from .conftest import callback_update, message_update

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
def offers(monkeypatch):
    """dispatch_channel + respond_to_offer fakes."""

    class Offers:
        rows: dict[int, DispatchChannel] = {}
        outcome = dispatch_actions.ACCEPTED
        calls: list[tuple] = []
        fail = False

    o = Offers()
    o.rows = {7: DispatchChannel(7, PHONE, "telegram", 111, "tg:111:10", ORDER, "unassigned")}
    o.calls = []

    async def fake_dc(dispatch_id):
        if o.fail:
            raise RuntimeError("db down")
        return o.rows.get(dispatch_id)

    async def fake_respond(rider_id, dispatch_id, order_number, accept):
        o.calls.append((rider_id, dispatch_id, order_number, accept))
        return dispatch_actions.OfferOutcome(o.outcome, order_number, dispatch_id)

    async def fake_header(dispatch_id):
        return None

    monkeypatch.setattr(jobs, "offer_header", fake_header)
    monkeypatch.setattr(jobs, "dispatch_channel", fake_dc)
    monkeypatch.setattr(jobs.dispatch_actions, "respond_to_offer", fake_respond)
    return o


@pytest.fixture
def threads(monkeypatch):
    class Threads:
        active: RiderThread | None = RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER,
                                                 dispatch_status="assigned", channel="telegram", tcid=111, inflight=True)
        by_dispatch: dict[int, RiderThread] = {}
        touched: list[bool] = []

    t = Threads()
    t.by_dispatch = {7: t.active}
    t.touched = []

    async def active_for_rider(rider_id, touch=True):
        t.touched.append(touch)
        return t.active if t.active and t.active.rider_id == rider_id else None

    async def for_dispatch(dispatch_id):
        return t.by_dispatch.get(dispatch_id)

    monkeypatch.setattr(jobs.rider_threads, "active_for_rider", active_for_rider)
    monkeypatch.setattr(jobs.rider_threads, "for_dispatch", for_dispatch)
    return t


@pytest.fixture
def spawned(monkeypatch):
    """Capture what would run in the background (the agent turn) instead of running the graph."""
    runs: list[tuple[str, tuple, dict]] = []

    async def fake_run_rider_agent(thread, **kwargs):
        runs.append(("run_rider_agent", (thread,), kwargs))

    async def fake_run_custom(recipient=None, **kwargs):
        runs.append(("run_rider_agent_w_custom_msg", (recipient,), kwargs))

    monkeypatch.setattr("ordelo.agents.agent_runner.run_rider_agent", fake_run_rider_agent)
    monkeypatch.setattr("ordelo.agents.agent_runner.run_rider_agent_w_custom_msg", fake_run_custom)
    pending = []
    monkeypatch.setattr(jobs, "spawn", lambda coro, what: pending.append(coro))

    async def drain():
        while pending:
            await pending.pop(0)
        return runs

    return drain


async def test_offer_tap_includes_header(recording_bot, linked, offers, monkeypatch):
    async def header(dispatch_id):
        assert dispatch_id == 7
        return "2 miles & £5"

    monkeypatch.setattr(jobs, "offer_header", header)
    bot, session = recording_bot
    await feed(bot, callback_update(RiderOffer(d=7, a="a").pack()))
    assert session.edited_texts == [
        "👍 Accepted · <b>ELAS-ABCD-1</b>\n2 miles &amp; £5\nWaiting for confirmation…"
    ]


# ---- callbacks fit -------------------------------------------------------------------------------------------------
def _card_details(**kw):
    base = dict(dispatch_id=1, order_number="ELAS-ABCD-1", dispatch_status="assigned", status_at=None,
                pickup_time="2026-05-09T12:30:00+00:00", rest_name="Elai", rest_address="1 Test Street", rider_payout=5.5,
                distance=2.3, rider_name="Bas")
    return JobCardDetails(**{**base, **kw})


def _data(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def test_offer_and_job_card_callbacks_fit_64_bytes():
    from types import SimpleNamespace

    big = 2_147_483_647
    view = job_card_view(_card_details(dispatch_id=big), "assigned", show_cancel=True)
    datas = [b.callback_data for row in rider_offer_kb(big).inline_keyboard for b in row]
    datas += _data(rider_job_card_markup(view))
    datas += _data(rider_job_card_markup(job_card_view(_card_details(dispatch_id=big), "confirm", token="a1b2c3d4")))
    reasons = [SimpleNamespace(code="a" * 16, label="Long code")]
    datas += _data(rider_cancel_reason_kb(big, reasons))
    assert len(datas) == 5 + 1 + 2 + 1 and all(1 <= len(d.encode()) <= 64 for d in datas)
    assert fits_callback_limit(RiderJobAction(d=big, a="cx")) and fits_callback_limit(RiderOffer(d=big, a="d"))
    assert fits_callback_limit(RiderCancelReason(d=big, c="a" * 16))
    assert RiderCancelReason.unpack(f"rr1:{big}:{'a' * 16}").c == "a" * 16
    plain = job_card_view(_card_details(), "assigned", show_cancel=False)
    assert [b.text for row in rider_job_card_markup(plain).inline_keyboard for b in row] == [v[0] for v in JOB_CARD_ACTIONS.values()]


def test_job_card_markup_per_phase():
    assigned = rider_job_card_markup(job_card_view(_card_details(), "assigned", show_cancel=False))
    assert [[b.callback_data for b in row] for row in assigned.inline_keyboard] == [["rj1:1:pk", "rj1:1:dr"], ["rj1:1:cc"]]
    default = rider_job_card_markup(job_card_view(_card_details(), "assigned"))  # Cancel is on by default since S5
    assert _data(default)[-1] == "rj1:1:cx"
    with_cancel = rider_job_card_markup(job_card_view(_card_details(), "assigned", show_cancel=True))
    assert [b.text for b in with_cancel.inline_keyboard[-1]] == ["🚫 Cancel job"]
    assert with_cancel.inline_keyboard[-1][0].callback_data == "rj1:1:cx"
    confirm = rider_job_card_markup(job_card_view(_card_details(), "confirm", token="12345678"))
    yes, no = confirm.inline_keyboard[0]
    assert (yes.callback_data, no.callback_data) == ("rc1:1:12345678:y", "rc1:1:12345678:n")
    assert (yes.style, no.style) == ("danger", "success")
    assert _data(rider_job_card_markup(job_card_view(_card_details(dispatch_status="pickedup")))) == ["rj1:1:dr", "rj1:1:cc"]
    assert rider_job_card_markup(job_card_view(_card_details(dispatch_status="declined"))) is None  # cancelled: no buttons
    assert rider_job_card_markup(job_card_view(_card_details(dispatch_status="declined", reason_for_decline="Too far"))) is None
    assert rider_job_card_markup(job_card_view(_card_details(dispatch_status="completed"))) is None


def test_cancel_reason_kb_one_button_per_row_with_rr1_data():
    from types import SimpleNamespace

    reasons = [SimpleNamespace(code=c, label=l) for c, l in (("vehicle", "Vehicle problem"), ("far", "Too far / wrong area"),
               ("restaurant", "Restaurant delay"), ("personal", "Personal"), ("other", "Something else"))]
    kb = rider_cancel_reason_kb(1, reasons)
    assert len(kb.inline_keyboard) == 5 and all(len(row) == 1 for row in kb.inline_keyboard)
    assert _data(kb) == ["rr1:1:vehicle", "rr1:1:far", "rr1:1:restaurant", "rr1:1:personal", "rr1:1:other"]
    assert kb.inline_keyboard[0][0].text == "Vehicle problem"
    assert rider_cancel_reason_kb(1, []) is None


def test_cancel_reason_kb_leaves_out_a_button_that_cannot_travel():
    from types import SimpleNamespace

    bad = [SimpleNamespace(code="x:y", label="Bad"), SimpleNamespace(code="ok", label="Fine"),
           SimpleNamespace(code="z" * 60, label="Too long")]
    assert _data(rider_cancel_reason_kb(1, bad)) == ["rr1:1:ok"]
    assert all(len(d.encode()) <= 64 for d in _data(rider_cancel_reason_kb(2_147_483_647, bad)))


# ---- offer taps ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "outcome, accept, edited",
    [
        (dispatch_actions.ACCEPTED, True, "👍 Accepted · <b>ELAS-ABCD-1</b>\nWaiting for confirmation…"),
        (dispatch_actions.DECLINED, False, "Declined · <b>ELAS-ABCD-1</b>"),
        (dispatch_actions.TAKEN, True, "❌ Taken by another rider · <b>ELAS-ABCD-1</b>"),
        (dispatch_actions.GONE, True, "This job is no longer available · <b>ELAS-ABCD-1</b>"),
        (dispatch_actions.ALREADY_ON_THIS_JOB, True, "✅ The job is yours · <b>ELAS-ABCD-1</b>"),
    ],
)
async def test_offer_tap_applies_the_shared_rules_and_edits_the_offer(recording_bot, linked, offers, outcome, accept, edited):
    bot, session = recording_bot
    offers.outcome = outcome
    await feed(bot, callback_update(RiderOffer(d=7, a="a" if accept else "d").pack()))
    assert offers.calls == [(PHONE, 7, ORDER, accept)]
    edits = [c for c in session.calls if isinstance(c, EditMessageText)]
    assert [(e.text, e.chat_id, e.message_id, e.reply_markup) for e in edits] == [(edited, 111, 10, None)]


async def test_offer_tap_ignored_outcome_leaves_the_offer_alone(recording_bot, linked, offers):
    bot, session = recording_bot
    offers.outcome = dispatch_actions.IGNORED
    await feed(bot, callback_update(RiderOffer(d=7, a="a").pack()))
    assert offers.calls and session.edited_texts == []


async def test_offer_tap_by_someone_not_linked_is_refused(recording_bot, rider_db, offers):
    bot, session = recording_bot
    await feed(bot, callback_update(RiderOffer(d=7, a="a").pack()))
    assert offers.calls == [] and session.answers == [(jobs.NOT_LINKED, True)]


async def test_offer_tap_on_another_riders_offer_is_refused(recording_bot, rider_db, offers):
    bot, session = recording_bot
    rider_db.add("447700900999", tuid=111, tcid=111)  # the tapper is a different rider
    await feed(bot, callback_update(RiderOffer(d=7, a="a").pack()))
    assert offers.calls == [] and session.answers == [(jobs.NOT_YOURS, True)]


async def test_offer_tap_on_a_vanished_offer_says_gone(recording_bot, linked, offers):
    bot, session = recording_bot
    await feed(bot, callback_update(RiderOffer(d=99, a="a").pack()))
    assert offers.calls == [] and session.edited_texts == ["This job is no longer available"]


async def test_offer_tap_when_the_db_is_down_says_try_again(recording_bot, linked, offers):
    bot, session = recording_bot
    offers.fail = True
    await feed(bot, callback_update(RiderOffer(d=7, a="a").pack()))
    assert offers.calls == [] and session.answers == [(jobs.TROUBLE, True)]


# ---- job-card taps -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("action", ["pk", "dr", "cc"])
async def test_job_card_tap_reaches_the_agent_with_the_whatsapp_words(recording_bot, linked, threads, spawned, action):
    bot, session = recording_bot
    await feed(bot, callback_update(RiderJobAction(d=7, a=action).pack()))
    runs = await spawned()
    assert runs == [("run_rider_agent_w_custom_msg", (PHONE,),
                     {"human_msg": JOB_CARD_ACTIONS[action][1], "thread_id": "ORDELO-dispatch-7"})]
    assert session.answers == [(None, False)]


async def test_job_card_tap_on_a_closed_or_finished_job_says_expired(recording_bot, linked, threads, spawned):
    bot, session = recording_bot
    threads.by_dispatch[7] = RiderThread("ORDELO-dispatch-7", PHONE, is_active=False, dispatch_id=7)
    await feed(bot, callback_update(RiderJobAction(d=7, a="pk").pack()))
    threads.by_dispatch[8] = None
    await feed(bot, callback_update(RiderJobAction(d=8, a="pk").pack(), update_id=3))
    assert await spawned() == []
    assert [a[0] for a in session.answers] == [jobs.EXPIRED, jobs.EXPIRED]


async def test_job_card_tap_on_another_riders_job_is_refused(recording_bot, rider_db, threads, spawned):
    bot, session = recording_bot
    rider_db.add("447700900999", tuid=111, tcid=111)
    await feed(bot, callback_update(RiderJobAction(d=7, a="cc").pack()))
    assert await spawned() == [] and session.answers == [(jobs.NOT_YOURS, True)]


@pytest.mark.parametrize("make_data", [lambda: RiderJobAction(d=7, a="pk").pack(), lambda: RiderJobAction(d=7, a="cx").pack(),
                                       lambda: __import__("channels.telegram.callbacks", fromlist=["x"]).RiderCancelConfirm(d=7, t="12345678", a="y").pack()])
async def test_job_card_and_cancel_confirm_taps_are_refused_when_not_inflight(recording_bot, linked, threads, spawned, make_data):
    bot, session = recording_bot
    threads.by_dispatch[7] = RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER,
                                         dispatch_status="assigned", channel="telegram", tcid=111, inflight=False)
    await feed(bot, callback_update(make_data()))
    assert await spawned() == []
    assert session.answers == [(jobs.NOT_ASSIGNED, True)]
    assert jobs.NOT_ASSIGNED == "This delivery is no longer assigned to you."


async def test_snapshot_without_the_inflight_field_fails_closed(recording_bot, linked, threads, spawned):
    from ordelo.agents.rider_threads import _thread
    old = _thread({"result": "found", "thread_id": "ORDELO-dispatch-7", "rider_id": PHONE, "is_active": True, "dispatch_id": 7,
                   "dispatch_status": "assigned", "channel": "telegram"})  # SQL not applied yet: no 'inflight' key
    assert old.inflight is False
    assert _thread({"result": "found", "thread_id": "t", "rider_id": PHONE, "inflight": True}).inflight is True
    threads.by_dispatch[7] = old
    bot, session = recording_bot
    await feed(bot, callback_update(RiderJobAction(d=7, a="pk").pack()))
    assert await spawned() == [] and session.answers == [(jobs.NOT_ASSIGNED, True)]


async def test_offer_and_reason_taps_do_not_need_inflight(recording_bot, linked, offers, threads):
    bot, _ = recording_bot
    await feed(bot, callback_update(RiderOffer(d=7, a="a").pack()))  # before assignment: never inflight
    assert offers.calls == [(PHONE, 7, ORDER, True)]


# ---- /job ----------------------------------------------------------------------------------------------------------
async def test_job_command_shows_the_current_job(recording_bot, linked, threads, monkeypatch):
    bot, session = recording_bot

    async def summary(order_number):
        return {"order_number": order_number, "pickup_time": None, "rest_name": "Elas", "rest_address": "1 High St",
                "customer_address": "2 Low Rd"}

    monkeypatch.setattr(jobs, "_order_summary", summary)
    await feed(bot, message_update("/job"))
    assert session.sent_texts == ["<b>Current job: ELAS-ABCD-1</b>\n🏠 Elas, 1 High St\n📍 Drop-off: 2 Low Rd"]
    assert threads.touched == [False]  # /job never keeps a thread alive


async def test_job_command_without_a_job(recording_bot, linked, threads):
    bot, session = recording_bot
    threads.active = None
    await feed(bot, message_update("/job"))
    assert session.sent_texts == [jobs.NO_JOB]


async def test_job_command_for_a_whatsapp_job_points_there(recording_bot, linked, threads, monkeypatch):
    bot, session = recording_bot
    threads.active = RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER, channel="whatsapp")

    async def summary(order_number):
        return None

    monkeypatch.setattr(jobs, "_order_summary", summary)
    await feed(bot, message_update("/job"))
    assert session.sent_texts == ["<b>Current job: ELAS-ABCD-1</b>\nYour current job ELAS-ABCD-1 is on WhatsApp. Please reply there."]


# ---- text ----------------------------------------------------------------------------------------------------------
async def test_text_on_a_telegram_job_runs_the_agent_in_the_background(recording_bot, linked, threads, spawned):
    bot, session = recording_bot
    await feed(bot, message_update("I'm at the restaurant"))
    runs = await spawned()
    assert runs == [("run_rider_agent", (threads.active,),
                     {"human_msg": "I'm at the restaurant", "state_update_dict": {"latest_wa_msg_id": "tg:111:10"}})]
    assert [type(c) for c in session.calls] == [SendChatAction]  # the reply comes from the agent, not the handler


async def test_offer_redelivery_runs_business_action_once(recording_bot, linked, offers, inbox_db):
    bot, _ = recording_bot
    payload = callback_update(RiderOffer(d=7, a="d").pack(), update_id=301)
    await feed(bot, payload)
    await feed(bot, payload)
    assert offers.calls == [(PHONE, 7, ORDER, False)]
    assert inbox_db.rpc_names == ["t_inbox_claim", "t_inbox_finish", "t_inbox_claim"]
    assert inbox_db.status_of(301, "rider") == "done"


async def test_job_card_redelivery_queues_one_agent_turn(recording_bot, linked, threads, spawned, inbox_db):
    bot, _ = recording_bot
    payload = callback_update(RiderJobAction(d=7, a="pk").pack(), update_id=302)
    await feed(bot, payload)
    await feed(bot, payload)
    assert len(await spawned()) == 1
    assert inbox_db.rpc_names == ["t_inbox_claim", "t_inbox_finish", "t_inbox_claim"]
    assert inbox_db.status_of(302, "rider") == "done"


async def test_agent_text_redelivery_queues_one_turn_after_thread_lookup(recording_bot, linked, threads, spawned, inbox_db):
    bot, _ = recording_bot
    payload = message_update("At pickup", update_id=303)
    await feed(bot, payload)
    await feed(bot, payload)
    assert len(await spawned()) == 1
    assert threads.touched == [True, True]
    assert inbox_db.rpc_names == ["t_inbox_claim", "t_inbox_finish", "t_inbox_claim"]
    assert inbox_db.status_of(303, "rider") == "done"


async def test_text_without_telegram_thread_and_read_only_job_skip_inbox(recording_bot, linked, threads, spawned, inbox_db):
    bot, _ = recording_bot
    threads.active = None
    await feed(bot, message_update("hello", update_id=304))
    await feed(bot, message_update("/job", update_id=305))
    threads.active = RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER, channel="whatsapp")
    await feed(bot, message_update("hello", update_id=306))
    assert await spawned() == []
    assert inbox_db.rpc_names == []


async def test_text_on_a_whatsapp_job_points_there(recording_bot, linked, threads, spawned):
    bot, session = recording_bot
    threads.active = RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER, channel="whatsapp")
    await feed(bot, message_update("hello"))
    assert await spawned() == []
    assert session.sent_texts == ["Your current job <b>ELAS-ABCD-1</b> is on WhatsApp. Please reply there."]


async def test_text_from_someone_not_linked_asks_for_start(recording_bot, rider_db, threads, spawned, inbox_db):
    bot, session = recording_bot
    await feed(bot, message_update("hello"))
    assert await spawned() == []
    assert len(session.sent_texts) == 1 and all(isinstance(c, SendMessage) for c in session.calls)
    assert inbox_db.rpc_names == []


async def test_unknown_command_from_a_linked_rider(recording_bot, linked, threads, spawned):
    bot, session = recording_bot
    await feed(bot, message_update("/whatever"))
    assert await spawned() == []
    assert session.sent_texts == ["I don't know that command. Try /help."]


async def test_cancel_button_is_authorized_and_routed_through_dispatcher(recording_bot, linked, threads, spawned):
    from aiogram.methods import EditMessageReplyMarkup
    from channels.telegram.callbacks import RiderCancelConfirm
    bot, session = recording_bot
    await feed(bot, callback_update(RiderCancelConfirm(d=7, t="12345678", a="y").pack()))
    runs = await spawned()
    assert runs == [("run_rider_agent_w_custom_msg", (PHONE,), {
        "thread_id": "ORDELO-dispatch-7", "human_msg": "[cancel-confirm:12345678:yes]", "cancel_tap": True})]
    assert session.answers == [(None, False)]
    assert any(isinstance(call, EditMessageReplyMarkup) for call in session.calls)


async def test_cancel_button_for_other_rider_is_rejected(recording_bot, rider_db, threads, spawned):
    from channels.telegram.callbacks import RiderCancelConfirm
    bot, session = recording_bot
    rider_db.add("447700900999", tuid=111, tcid=111)
    await feed(bot, callback_update(RiderCancelConfirm(d=7, t="12345678", a="y").pack()))
    assert await spawned() == []
    assert session.answers == [(jobs.NOT_YOURS, True)]


# ---- cancel (cx), stale cards, reasons (rr1) -----------------------------------------------------------------------
async def test_cancel_job_tap_forces_a_cancel_request(recording_bot, linked, threads, spawned):
    bot, session = recording_bot
    await feed(bot, callback_update(RiderJobAction(d=7, a="cx").pack()))
    runs = await spawned()
    assert runs == [("run_rider_agent_w_custom_msg", (PHONE,), {
        "thread_id": "ORDELO-dispatch-7", "human_msg": "I want to cancel this job.", "cancel_request": True})]
    assert session.answers == [(None, False)]


async def test_cancel_job_redelivery_queues_one_turn(recording_bot, linked, threads, spawned, inbox_db):
    bot, _ = recording_bot
    payload = callback_update(RiderJobAction(d=7, a="cx").pack(), update_id=402)
    await feed(bot, payload)
    await feed(bot, payload)
    assert len(await spawned()) == 1
    assert inbox_db.status_of(402, "rider") == "done"


async def test_cancel_job_tap_on_another_riders_job_is_refused(recording_bot, rider_db, threads, spawned):
    from aiogram.methods import EditMessageReplyMarkup
    bot, session = recording_bot
    rider_db.add("447700900999", tuid=111, tcid=111)
    await feed(bot, callback_update(RiderJobAction(d=7, a="cx").pack()))
    assert await spawned() == []
    assert session.answers == [(jobs.NOT_YOURS, True)]
    assert not any(isinstance(c, EditMessageReplyMarkup) for c in session.calls)  # NOT_YOURS never edits


async def test_cancel_job_tap_on_a_closed_job_strips_buttons_and_says_expired(recording_bot, linked, threads, spawned):
    from aiogram.methods import EditMessageReplyMarkup
    bot, session = recording_bot
    threads.by_dispatch[7] = RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, order_number=ORDER,
                                         dispatch_status="declined", channel="telegram", tcid=111, is_active=False, inflight=True)
    await feed(bot, callback_update(RiderJobAction(d=7, a="cx").pack()))
    assert await spawned() == []
    assert session.answers == [(jobs.EXPIRED, False)]
    assert any(isinstance(c, EditMessageReplyMarkup) for c in session.calls)


@pytest.fixture
def reasons_db(monkeypatch):
    alerts = []

    async def alert(text):
        alerts.append(text)

    monkeypatch.setattr("ordelo.cancel_reasons.alert_ops", alert)
    db = FakeCancelReasonDb().install(monkeypatch)
    db.alerts = alerts
    return db


async def test_reason_tap_records_once_and_edits_the_tapped_message(recording_bot, linked, reasons_db):
    bot, session = recording_bot
    reasons_db.add(7, rider_id=PHONE)
    await feed(bot, callback_update(RiderCancelReason(d=7, c="vehicle").pack(), update_id=501))
    assert reasons_db.reason_of(7) == "Vehicle problem"
    assert session.answers == [("Thanks, noted.", False)]
    assert session.edited_texts == ["Thanks, noted: Vehicle problem"]
    assert session.edits[-1].reply_markup is None
    assert len(reasons_db.alerts) == 1  # D7d follow-up on RECORDED
    await feed(bot, callback_update(RiderCancelReason(d=7, c="far").pack(), update_id=502))  # a second tap: first reason wins
    assert reasons_db.reason_of(7) == "Vehicle problem"
    assert session.answers[-1] == ("Already noted.", False)
    assert session.edited_texts[-1] == "Thanks, noted: Vehicle problem" and len(reasons_db.alerts) == 1


async def test_reason_tap_by_another_rider_is_refused(recording_bot, rider_db, reasons_db):
    bot, session = recording_bot
    rider_db.add("447700900999", tuid=111, tcid=111)
    reasons_db.add(7, rider_id=PHONE)
    await feed(bot, callback_update(RiderCancelReason(d=7, c="vehicle").pack()))
    assert session.answers == [(jobs.NOT_YOURS, True)]
    assert reasons_db.reason_of(7) is None


async def test_reason_tap_unlinked(recording_bot, rider_db, reasons_db):
    bot, session = recording_bot
    reasons_db.add(7, rider_id=PHONE)
    await feed(bot, callback_update(RiderCancelReason(d=7, c="vehicle").pack()))
    assert session.answers == [(jobs.NOT_LINKED, True)]
    assert reasons_db.rpc_names == []


async def test_reason_tap_redelivery_runs_once(recording_bot, linked, reasons_db, inbox_db):
    bot, _ = recording_bot
    reasons_db.add(7, rider_id=PHONE)
    payload = callback_update(RiderCancelReason(d=7, c="vehicle").pack(), update_id=503)
    await feed(bot, payload)
    await feed(bot, payload)
    assert reasons_db.rpc_names.count("rider_cancel_reason_set") == 1
    assert inbox_db.status_of(503, "rider") == "done"


@pytest.mark.parametrize("setup, code, toast, alert, edited, stripped", [
    ({}, "vehicle", "Thanks, noted.", False, "Thanks, noted: Vehicle problem", False),
    ({"reason": "Too far"}, "vehicle", "Already noted.", False, "Thanks, noted: Too far", False),
    ({"rider_id": "447700900999"}, "vehicle", jobs.NOT_YOURS, True, None, False),
    ({"status": "assigned"}, "vehicle", jobs.EXPIRED, False, None, True),
    ({}, "nope", "Please choose again.", False, None, False),
    (None, "vehicle", jobs.EXPIRED, False, None, True),  # not found
])
async def test_reason_tap_maps_every_outcome(recording_bot, linked, reasons_db, setup, code, toast, alert, edited, stripped):
    bot, session = recording_bot
    if setup is not None:
        reasons_db.add(7, **{"rider_id": PHONE, **setup})
    await feed(bot, callback_update(RiderCancelReason(d=7, c=code).pack()))
    from aiogram.methods import EditMessageReplyMarkup

    assert session.answers == [(toast, alert)]
    assert session.edited_texts == ([edited] if edited else [])
    assert any(isinstance(c, EditMessageReplyMarkup) for c in session.calls) is stripped


async def test_reason_tap_rpc_failure_is_trouble(recording_bot, linked, reasons_db):
    bot, session = recording_bot
    reasons_db.add(7, rider_id=PHONE)
    reasons_db.fail_record = True
    await feed(bot, callback_update(RiderCancelReason(d=7, c="vehicle").pack()))
    assert session.answers == [(jobs.TROUBLE, True)]


async def test_job_action_on_failed_dispatch_answers_expired(recording_bot, linked, threads, spawned):
    from ordelo.agents.rider_threads import _thread

    threads.by_dispatch[7] = _thread({
        "result": "found", "thread_id": "ORDELO-dispatch-7", "rider_id": PHONE,
        "is_active": True, "dispatch_id": 7, "dispatch_status": "failed", "channel": "telegram", "inflight": False,
    })
    bot, session = recording_bot
    await feed(bot, callback_update(RiderJobAction(d=7, a="pk").pack()))
    assert await spawned() == [] and session.answers == [(jobs.EXPIRED, False)]
