"""The restaurant /demo through the REAL rest-admin Dispatcher, offline (FakeRunDb + FakeAdminDb + a fake guard + RecordingSession).
    . Scenario rows (telegram-vertification-loop): happy path to Yes, Decline pop-up, each pickup button, Next x3, rich receipt
      with the HTML fallback, a failed rich send, the real order paths never touched, No -> ops alert + Replay, unlinked /
      ops-only / not-on-roster / group chat refused, multi-restaurant admin one run, a real order card left alone, the
      live-order guard at /demo and at a tap, a guard error fails closed.
    . The happy path also proves the run keeps the acceptance and simulated pickup event times used by the kitchen receipt.
    . The mechanics every adapter shares (redelivery, stale, expired, foreign tap, RPC errors) are proven in
      tests/ordelo_surveys/demo/test_engine.py and not repeated here.
"""

from __future__ import annotations

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import DeleteMessage, EditMessageReplyMarkup, EditMessageText, SendMessage, SendRichMessage
from aiogram.types import Update

from channels.telegram.bots import build_rest_admin_dispatcher
from channels.telegram.callbacks import DemoTap
from channels.telegram.rest_admin.order_cards import OrderCards
from channels.telegram.rest_admin.order_cards.model import Destination
from channels.telegram.rest_admin.receipts import Receipts
from config.tgram_setting import TgramBotSettings
from ordelo_surveys.demo import engine
from ordelo_surveys.demo.restaurant import router as demo
from tests.channels.telegram.rich_view import all_sends, button_data_of, text_of
from utils_common.order_management import restaurant_actions

from ...conftest import callback_update, message_update
from .conftest import RDEFN, RSHA

pytestmark = pytest.mark.usefixtures("inbox_db")

SETTINGS = TgramBotSettings.for_bot(
    "rest_admin", {"tgram_rest_admin_bot_token": "123456:TEST-token", "tgram_rest_admin_webhook_secret": "abc"})
PHONE = "447700900101"
TUID = 111
TROUBLE = "Sorry, something went wrong. Please try again in a minute."
INTRO, CARD, RECEIPT, NOTICE, QUESTION = 1001, 1002, 1003, 1004, 1005  # the message ids RecordingSession hands out, in order


class Env:
    def __init__(self):
        self.update_id = 100
        self.alerts: list[str] = []
        self.cards: OrderCards | None = None

    def next_id(self):
        self.update_id += 1
        return self.update_id


@pytest.fixture
async def env(monkeypatch, admin_db, run_db, guard_db):
    e = Env()
    admin_db.add_admin(PHONE, "ELAS")
    admin_db.record(PHONE, tuid=TUID, tcid=TUID, channels=["telegram"], t_first_name="Ada")
    run_db.add_admin(PHONE, TUID, "Ada")

    async def alert(text):
        e.alerts.append(text)

    monkeypatch.setattr(engine, "alert_ops", alert)
    engine._load.cache_clear()
    yield e
    engine._load.cache_clear()


async def feed(bot, env, payload):
    dp = build_rest_admin_dispatcher(SETTINGS, env.cards)
    await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))


async def say(bot, env, text, user_id=TUID):
    await feed(bot, env, message_update(text, user_id=user_id, update_id=env.next_id()))


async def tap(bot, env, data, user_id=TUID, message_id=10):
    await feed(bot, env, callback_update(data, user_id=user_id, update_id=env.next_id(), message_id=message_id))


def dm(r, s, a):
    return DemoTap(r=r, s=s, a=a).pack()


def edits(session):
    return [c for c in session.calls if isinstance(c, EditMessageText)]


def stripped(session):
    """Message ids whose inline keyboard was taken off (edit_message_reply_markup with no markup)."""
    return [c.message_id for c in session.calls if isinstance(c, EditMessageReplyMarkup) and c.reply_markup is None]


def rich_sends(session):
    return [c for c in session.calls if isinstance(c, SendRichMessage)]


def active(run_db):
    return run_db.active_of(TUID)


async def to_intro(bot, session, env, run_db):
    await say(bot, env, "/demo")
    return active(run_db)["run_id"]


async def to_order(bot, session, env, run_db):
    rid = await to_intro(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "intro", "start"), message_id=INTRO)
    return rid


async def to_pickup(bot, session, env, run_db):
    rid = await to_order(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)
    return rid


async def to_finding(bot, session, env, run_db, minutes=15):
    rid = await to_pickup(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "pickup", f"p{minutes}"), message_id=CARD)
    return rid


async def to_receipt(bot, session, env, run_db):
    rid = await to_finding(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "finding", "next"), message_id=CARD)
    return rid


async def to_pickedup(bot, session, env, run_db):
    rid = await to_receipt(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "receipt", "next"), message_id=RECEIPT)
    return rid


async def to_question(bot, session, env, run_db):
    rid = await to_pickedup(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "pickedup", "next"), message_id=RECEIPT)
    return rid


def test_the_run_context_restores_the_stored_event_times():
    ids = {"ordered_ts": 1_700_000_000, "accepted_ts": 1_700_000_060, "pickup_ts": 1_700_000_900,
           "picked_up_ts": 1_700_000_960}
    ctx = demo._ctx(RDEFN, "Ada", PHONE, ids)
    assert (ctx.ordered.timestamp(), ctx.accepted_at.timestamp(), ctx.pickup.timestamp(), ctx.rider_picked_up_at.timestamp()) == (
        ids["ordered_ts"], ids["accepted_ts"], ids["pickup_ts"], ids["picked_up_ts"])
    assert demo._ctx(RDEFN, "Ada", PHONE, {"ordered_ts": ids["ordered_ts"]}).accepted_at is None


# ---- happy path ---------------------------------------------------------------------------------------------------------
async def test_the_whole_demo_from_start_to_yes(recording_bot, env, run_db, guard_db, inbox_db):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    intro = session.sends[0]
    assert intro.text.startswith("🧪 <b>Practice order</b>") and intro.reply_markup.inline_keyboard[0][0].text == "▶️ Start demo"
    run = active(run_db)
    rid = run["run_id"]
    assert run["step"] == "intro" and run["definition_sha"] == RSHA and run["message_ids"]["intro"] == INTRO
    assert run["recipient_ref"] == PHONE and run_db.surveys["restaurant-demo-v1"]["bot_key"] == "rest_admin"

    await tap(bot, env, dm(rid, "intro", "start"), message_id=INTRO)
    card = session.sends[1]
    assert card.text.endswith("👉 Tap <b>Accept</b> to take the practice order.") and "🔔 New order — accept or decline" in card.text
    assert [b.text for b in card.reply_markup.inline_keyboard[0]] == ["✅ Accept", "❌ Decline"]
    run = active(run_db)
    assert run["step"] == "order" and run["message_ids"]["order"] == CARD and isinstance(run["message_ids"]["ordered_ts"], int)
    assert stripped(session) == [INTRO]  # the Start button is taken off the intro: one Start per intro

    await tap(bot, env, dm(rid, "order", "decline"), message_id=CARD)
    assert session.answers[-1] == (
        "In a real order, Decline turns the order down, the customer is told and any payment is cancelled. For this practice, tap Accept.",
        True)
    assert edits(session) == [] and active(run_db)["step"] == "order"  # the card stays

    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)
    e = edits(session)[-1]
    assert (e.chat_id, e.message_id) == (TUID, CARD) and e.text.endswith("👉 Tap a <b>pickup time</b> to set when the rider should collect the order.")
    assert "✅ You accepted — choose a pickup time" in e.text
    assert [b.callback_data for b in e.reply_markup.inline_keyboard[0]] == [f"dm1:{rid}:pickup:p{m}" for m in (5, 15, 25)]
    run = active(run_db)
    assert run["step"] == "pickup" and isinstance(run["message_ids"]["accepted_ts"], int)
    assert run["message_ids"]["accepted_ts"] >= run["message_ids"]["ordered_ts"]

    await tap(bot, env, dm(rid, "pickup", "p15"), message_id=CARD)
    e = edits(session)[-1]
    run = active(run_db)
    assert e.text.endswith("Tap <b>Next</b> to simulate a rider accepting.") and "Don&#x27;t start cooking yet" in e.text
    assert [(b.text, b.callback_data) for b in e.reply_markup.inline_keyboard[0]] == [("Next ▶", f"dm1:{rid}:finding:next")]
    assert run["step"] == "finding" and run["message_ids"]["pickup_ts"] == run["message_ids"]["ordered_ts"] + 15 * 60

    await tap(bot, env, dm(rid, "finding", "next"), message_id=CARD)
    [receipt] = rich_sends(session)
    assert receipt.reply_parameters.message_id == CARD and receipt.chat_id == TUID  # rich first, a reply to the card
    text = text_of(receipt)
    for needle in ("🍳 Please start preparing now", "Rider found · ready for pickup at", "Progress · step 2 of 5", "🔑 Restaurant code: 23",
                   "🛵 Rider: Sam (demo rider)", "When the delivery rider arrives at the pickup time, share the 2 digit code"):
        assert needle in text, needle
    assert "Ready –" not in text and "+10" not in text and "+20" not in text
    assert button_data_of(receipt) == [f"dm1:{rid}:receipt:st", f"dm1:{rid}:receipt:next"]
    assert active(run_db)["step"] == "receipt" and active(run_db)["message_ids"]["receipt"] == RECEIPT
    assert stripped(session) == [INTRO, CARD]  # the card's Next is taken off once the receipt is out

    await tap(bot, env, dm(rid, "receipt", "st"), message_id=RECEIPT)
    assert session.answers[-1] == ("In a real order, tapping the status refreshes it.", False)
    n_edits = len(edits(session))

    await tap(bot, env, dm(rid, "receipt", "next"), message_id=RECEIPT)
    e = edits(session)[-1]
    assert len(edits(session)) == n_edits + 1 and (e.chat_id, e.message_id) == (TUID, RECEIPT) and e.rich_message is not None
    assert "Sam (demo rider) picked up" in text_of(e) and button_data_of(e) == [f"dm1:{rid}:pickedup:st", f"dm1:{rid}:pickedup:next"]
    run = active(run_db)
    assert run["step"] == "pickedup" and isinstance(run["message_ids"]["picked_up_ts"], int)
    assert run["message_ids"]["picked_up_ts"] >= run["message_ids"]["pickup_ts"]  # never before the chosen pickup time

    calls_before = len(session.calls)
    await tap(bot, env, dm(rid, "pickedup", "next"), message_id=RECEIPT)
    new = [c for c in session.calls[calls_before:] if isinstance(c, (SendMessage, EditMessageText))]
    assert [type(c).__name__ for c in new] == ["SendMessage", "EditMessageText", "SendMessage"]  # notice, receipt done, question
    notice, done, question = new
    assert notice.text.startswith("✅ Delivered — <b>DEMO-0001</b>") and notice.reply_parameters.message_id == RECEIPT
    assert (done.message_id, done.rich_message is not None) == (RECEIPT, True) and "Delivered" in text_of(done)
    assert button_data_of(done) == []
    assert question.text.endswith("👉 Tap <b>Yes, all clear</b> or <b>Not quite yet</b>.")
    labels = [b.text for r in question.reply_markup.inline_keyboard for b in r]
    assert labels == ["👍 Yes, all clear", "🤔 Not quite yet"]
    run = active(run_db)
    assert run["step"] == "question" and run["message_ids"]["notice"] == NOTICE and run["message_ids"]["question"] == QUESTION

    await tap(bot, env, dm(rid, "question", "y"), message_id=QUESTION)
    assert session.sends[-1].text.endswith("👉 Send /demo to practise again any time.")
    assert "✅ You chose: 👍 Yes, all clear" in edits(session)[-1].text
    done_run = run_db.runs[rid]
    assert done_run["state"] == "completed" and done_run["answers"]["q1"]["opt"] == "y" and env.alerts == []
    assert all(inbox_db.status_of(i) == "done" for i in range(101, env.update_id + 1))  # every handler ran through process_once


async def test_nothing_in_the_whole_demo_leaks_the_admins_phone_a_real_restaurant_or_an_order_callback(recording_bot, env, run_db,
                                                                                                          admin_db):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "question", "n"), message_id=QUESTION)
    dump = "\n".join(repr(c) for c in session.calls)  # every Bot API call with every argument
    assert PHONE not in dump and "7700900101" not in dump
    assert "Ela" not in dump and "ELAS" not in dump  # the dummy restaurant, never one of the admin's
    assert "ord:" not in dump


@pytest.mark.parametrize("minutes", [5, 15, 25])
async def test_each_pickup_button_advances_and_stores_the_matching_pickup_time(recording_bot, env, run_db, minutes):
    bot, session = recording_bot
    rid = await to_finding(bot, session, env, run_db, minutes)
    run = active(run_db)
    assert run["step"] == "finding" and run["message_ids"]["pickup_ts"] == run["message_ids"]["ordered_ts"] + minutes * 60
    from datetime import datetime, timezone

    from utils_common.tz_utils import fmt_uk_time

    at = fmt_uk_time(datetime.fromtimestamp(run["message_ids"]["pickup_ts"], timezone.utc))
    assert f"✅ <b>Pickup time set for {at}</b>" in edits(session)[-1].text
    first_button = edits(session)[-2].reply_markup.inline_keyboard[0]  # the time buttons shown before the tap include this time
    assert at in [b.text for b in first_button]
    await tap(bot, env, dm(rid, "finding", "next"), message_id=CARD)
    assert f"ready for pickup at {at}" in text_of(rich_sends(session)[0])  # every bubble of the run shows the same time


async def test_accept_and_pickup_taps_show_the_real_cards_toasts(recording_bot, env, run_db):
    """The demo answers Accept and a pickup time with the real order card's toast() words."""
    from datetime import datetime, timezone

    from utils_common.tz_utils import fmt_uk_time

    bot, session = recording_bot
    rid = await to_pickup(bot, session, env, run_db)
    assert session.answers[-1] == ("Accepted — pick a time", False)
    await tap(bot, env, dm(rid, "pickup", "p15"), message_id=CARD)
    at = fmt_uk_time(datetime.fromtimestamp(active(run_db)["message_ids"]["pickup_ts"], timezone.utc))
    assert session.answers[-1] == (f"Pickup time set for {at}", False)


async def test_a_pickup_action_that_is_not_a_real_button_does_nothing(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_pickup(bot, session, env, run_db)
    n = len(edits(session))
    await tap(bot, env, dm(rid, "pickup", "p10"), message_id=CARD)
    await tap(bot, env, dm(rid, "pickup", "accept"), message_id=CARD)
    assert len(edits(session)) == n and active(run_db)["step"] == "pickup" and session.answers[-1] == (None, False)


async def test_stale_and_repeated_taps_are_quiet_and_send_nothing_twice(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_receipt(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "finding", "next"), message_id=CARD)  # a second Next on the same card
    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)  # an old Accept
    await tap(bot, env, dm(rid, "pickup", "p5"), message_id=CARD)  # an old time button
    assert len(rich_sends(session)) == 1 and active(run_db)["step"] == "receipt"
    assert [a for a in session.answers[-3:]] == [(None, False)] * 3
    await tap(bot, env, dm(rid, "pickedup", "st"), message_id=RECEIPT)  # the refresh button of a step the run has not reached
    assert session.answers[-1] == (None, False)


# ---- rich receipt and its fallbacks ----------------------------------------------------------------------------------------
async def test_the_receipt_falls_back_to_html_when_telegram_rejects_the_rich_form(recording_bot, env, run_db):
    bot, session = recording_bot
    session.fail = lambda m: TelegramBadRequest(method=m, message="Bad Request: rich message is not supported") if getattr(
        m, "rich_message", None) is not None else None
    rid = await to_pickedup(bot, session, env, run_db)
    html = [c for c in session.calls if isinstance(c, SendMessage) and "Kitchen receipt" in (c.text or "")]
    assert len(html) == 1 and html[0].reply_parameters.message_id == CARD
    assert html[0].text.endswith("Tap <b>Next</b> to simulate pickup.") and "🔑 Restaurant code: <b>23</b>" in html[0].text
    assert [b.callback_data for r in html[0].reply_markup.inline_keyboard for b in r] == [f"dm1:{rid}:receipt:next"]
    picked = [c for c in session.calls if isinstance(c, EditMessageText) and c.rich_message is None and "picked up" in (c.text or "")]
    assert len(picked) == 1 and picked[0].message_id == RECEIPT and picked[0].text.endswith("👉 Tap <b>Next</b> to simulate delivery.")
    assert [b.callback_data for r in picked[0].reply_markup.inline_keyboard for b in r] == [f"dm1:{rid}:pickedup:next"]
    assert active(run_db)["step"] == "pickedup"
    await tap(bot, env, dm(rid, "pickedup", "next"), message_id=RECEIPT)
    assert active(run_db)["step"] == "question"  # the rest of the demo carries on over HTML


async def test_a_receipt_that_cannot_be_sent_abandons_the_run_and_tells_the_admin(recording_bot, env, run_db):
    """TelegramIO.send swallows errors and returns None; the adapter must turn that into a failure (send_failed)."""
    bot, session = recording_bot
    rid = await to_finding(bot, session, env, run_db)
    session.fail = lambda m: TelegramNetworkError(method=m, message="boom") if isinstance(m, (SendRichMessage, SendMessage)) and (
        isinstance(m, SendRichMessage) or "Kitchen receipt" in (m.text or "")) else None
    await tap(bot, env, dm(rid, "finding", "next"), message_id=CARD)
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "send_failed"
    assert session.sends[-1].text == "Something went wrong. Send /demo to start again."
    await tap(bot, env, dm(rid, "receipt", "next"), message_id=RECEIPT)
    assert session.answers[-1] == ("This demo has ended. Send /demo to start again.", False)


# ---- the real order paths are never touched ----------------------------------------------------------------------------------
@pytest.fixture
def real_paths_forbidden(monkeypatch):
    """Anything that could act on a real order, or write the card ledger (t_sent_messages), fails the test if it is reached."""
    hits: list[str] = []

    def boom(name):
        async def _(*a, **k):
            hits.append(name)
            raise AssertionError(f"the demo must never call {name}")

        return _

    monkeypatch.setattr(OrderCards, "tap", boom("OrderCards.tap"))
    monkeypatch.setattr(Receipts, "tap", boom("Receipts.tap"))
    for fn in ("ready", "adjust_pickup", "collected"):
        monkeypatch.setattr(restaurant_actions, fn, boom(f"restaurant_actions.{fn}"))
    from channels.telegram.rest_admin.order_cards import store as card_store_module
    from channels.telegram.rest_admin.receipts import store as receipt_store_module

    for module, cls in ((card_store_module, card_store_module.CardStore), (receipt_store_module, receipt_store_module.ReceiptStore)):
        for name, member in list(vars(cls).items()):
            if callable(member) and not name.startswith("_"):
                monkeypatch.setattr(cls, name, boom(f"{cls.__name__}.{name}"))

        class Recorder:
            def rpc(self, name, args=None, _m=module.__name__):
                hits.append(f"{_m} rpc {name}")
                raise AssertionError(f"the demo must never call {name} (t_sent_messages ledger)")

        monkeypatch.setattr(module, "client_ordelo_service", Recorder())
    return hits


async def test_the_whole_demo_never_calls_the_real_order_card_receipt_or_action_paths(recording_bot, env, run_db, admin_db, guard_db,
                                                                                         real_paths_forbidden):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "question", "y"), message_id=QUESTION)
    assert run_db.runs[rid]["state"] == "completed"  # the whole demo ran
    assert real_paths_forbidden == []
    assert set(run_db.rpc_names) <= {"t_survey_run_start", "t_survey_run_active", "t_survey_run_advance", "t_survey_run_answer",
                                     "t_survey_run_abandon"}
    assert set(admin_db.rpc_names) == {"t_admin_profile"} and {c["p_tuid"] for c in guard_db.calls} == {TUID}
    assert not [c for c in session.calls if isinstance(c, DeleteMessage)]


async def test_a_real_order_card_in_the_same_chat_is_left_alone_and_still_works(recording_bot, env, run_db, card_store):
    bot, session = recording_bot
    env.cards = OrderCards(bot, "rest_admin", store=card_store)
    order = card_store.add_order(destinations=[Destination(TUID, TUID, "447700900001", "Ada")])
    await env.cards.remind(order, 1, 4)  # a REAL card lands in the same private chat
    real_mid = card_store.ledger[0]["message_id"]
    rid = await to_finding(bot, session, env, run_db)
    ledger_before = [dict(r) for r in card_store.ledger]
    await tap(bot, env, dm(rid, "finding", "next"), message_id=CARD)
    await tap(bot, env, dm(rid, "receipt", "next"), message_id=RECEIPT + 1)
    assert [r for r in card_store.ledger] == ledger_before and len(card_store.ledger) == 1  # nothing recorded for any demo message
    assert not [c for c in session.calls if isinstance(c, DeleteMessage)]
    assert all(c.message_id != real_mid for c in edits(session))  # no demo edit ever touched the real card
    await tap(bot, env, f"ord:{order.order_number}:d:acc:0", message_id=real_mid)  # the real button still reaches the real handler
    assert card_store.orders[order.order_number]["status"] == "accepted" and "decide:accept" in card_store.calls
    assert run_db.runs[rid]["state"] == "active"  # and the demo run is not disturbed


# ---- the "Not quite yet" answer -----------------------------------------------------------------------------------------------
async def test_not_quite_yet_alerts_ops_with_a_masked_phone_offers_replay_and_a_replay_starts_a_new_run(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "question", "n"), message_id=QUESTION)
    assert env.alerts == ["Restaurant admin Ada (…0101) answered 'Not quite yet' on the practice order (run 1). Please message them."]
    assert PHONE not in env.alerts[0]
    reply = session.sends[-1]
    assert reply.text.startswith("No problem at all, it's a lot to take in.") and reply.reply_markup.inline_keyboard[0][0].text == "🔁 Replay"
    assert run_db.runs[rid]["state"] == "completed" and run_db.runs[rid]["answers"]["q1"]["opt"] == "n"
    replay = reply.reply_markup.inline_keyboard[0][0].callback_data
    await tap(bot, env, replay, message_id=1007)
    new = active(run_db)
    assert new["run_id"] != rid and new["run_no"] == 2 and session.sends[-1].text.startswith("🧪 <b>Practice order</b>")
    await tap(bot, env, replay, message_id=1007)  # a double tap makes no second run
    assert len(run_db.runs_of(TUID)) == 2


# ---- who may run it ---------------------------------------------------------------------------------------------------------
async def test_an_unlinked_account_is_asked_to_link_and_starts_nothing(recording_bot, env, run_db, guard_db):
    bot, session = recording_bot
    await say(bot, env, "/demo", user_id=999)
    assert session.sends[-1].text == "Please link your phone first: send /start." and run_db.runs == {} and guard_db.calls == []


async def test_an_ops_only_account_is_refused_and_starts_nothing(recording_bot, env, run_db, admin_db, guard_db):
    admin_db.overwatch.add("447700900202")
    admin_db.record("447700900202", tuid=222, tcid=222, channels=["telegram"], t_first_name="Ops")  # linked, on no restaurant list
    run_db.add_admin("447700900202", 222, "Ops", on_roster=False)
    bot, session = recording_bot
    await say(bot, env, "/demo", user_id=222)
    assert session.sends[-1].text == "The practice order is for restaurant admins." and run_db.runs == {} and guard_db.calls == []


async def test_an_admin_removed_from_every_list_is_refused_like_ops_only(recording_bot, env, run_db, admin_db, guard_db):
    admin_db.record("447700900303", tuid=333, tcid=333, channels=["telegram"], t_first_name="Gone")  # on no list, not overwatch
    bot, session = recording_bot
    await say(bot, env, "/demo", user_id=333)
    assert session.sends[-1].text == "The practice order is for restaurant admins." and run_db.runs == {}


async def test_an_admin_the_database_does_not_know_as_a_runner_gets_the_link_hint(recording_bot, env, run_db, admin_db):
    """profile says admin but t_demo_identity finds no row (for example a stale link): start answers not_linked."""
    admin_db.add_admin("447700900404", "ELAS")
    admin_db.record("447700900404", tuid=444, tcid=444, channels=["telegram"], t_first_name="Dan")
    bot, session = recording_bot  # run_db has no admin 444
    await say(bot, env, "/demo", user_id=444)
    assert session.sends[-1].text == "Please link your phone first: send /start." and run_db.runs == {}


async def test_a_group_chat_is_refused_in_private_only_wording(recording_bot, env, run_db, guard_db):
    bot, session = recording_bot
    payload = message_update("/demo", update_id=env.next_id())
    payload["message"]["chat"] = {"id": -100, "type": "supergroup", "title": "Kitchen"}
    await feed(bot, env, payload)
    assert session.sends[-1].text == "Please message me in a private chat." and run_db.runs == {} and guard_db.calls == []


async def test_a_multi_restaurant_admin_gets_one_run_on_the_dummy_restaurant(recording_bot, env, run_db, admin_db):
    admin_db.add_admin(PHONE, "ELAS", "WREN")
    bot, session = recording_bot
    first = await to_intro(bot, session, env, run_db)
    await say(bot, env, "/demo")  # a second /demo ends the first run (restarted), it does not add a second active one
    second = active(run_db)["run_id"]
    assert second != first and run_db.runs[first]["abandon_reason"] == "restarted"
    assert [r["state"] for r in run_db.runs_of(TUID)] == ["abandoned", "active"] and {r["recipient_ref"] for r in run_db.runs_of(TUID)} == {PHONE}
    await tap(bot, env, dm(second, "intro", "start"), message_id=INTRO + 1)
    assert "Demo Restaurant" not in session.sends[-1].text and "Ela" not in session.sends[-1].text
    assert "DEMO-0001" in session.sends[-1].text
    await tap(bot, env, dm(first, "intro", "start"), message_id=INTRO)  # the old intro's button: ended
    assert session.answers[-1] == ("This demo has ended. Send /demo to start again.", False)


# ---- the live-order guard -----------------------------------------------------------------------------------------------------
async def test_demo_is_refused_while_a_real_order_awaits_a_decision(recording_bot, env, run_db, guard_db):
    guard_db.awaiting(2)
    bot, session = recording_bot
    await say(bot, env, "/demo")
    assert session.sends[-1].text == ("You have a real order waiting for Accept or Decline. Please deal with it first, then send /demo.")
    assert run_db.runs == {} and "t_survey_run_start" not in run_db.rpc_names


async def test_a_run_in_progress_ends_at_the_next_tap_while_a_real_order_awaits(recording_bot, env, run_db, guard_db):
    bot, session = recording_bot
    rid = await to_order(bot, session, env, run_db)
    sent, edited = len(session.sends), len(edits(session))
    guard_db.awaiting()
    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)
    assert session.answers[-1] == ("A real order is waiting for Accept or Decline, so this practice has ended. Deal with it first, then send /demo.",
                                   True)
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "live_order"
    assert len(session.sends) == sent and len(edits(session)) == edited  # no bubble follows
    guard_db.answer = "none"  # the real order is dealt with: /demo works again, and an old button of the ended run stays ended
    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)
    assert session.answers[-1] == ("This demo has ended. Send /demo to start again.", False)
    await say(bot, env, "/demo")
    assert active(run_db)["run_id"] != rid


@pytest.mark.parametrize("step_to, action, step_id", [
    (to_intro, "start", "intro"), (to_pickup, "p5", "pickup"), (to_receipt, "next", "receipt"),
])
async def test_the_guard_ends_the_run_at_any_step(recording_bot, env, run_db, guard_db, step_to, action, step_id):
    bot, session = recording_bot
    rid = await step_to(bot, session, env, run_db)
    guard_db.awaiting()
    n = len(all_sends(session))
    await tap(bot, env, dm(rid, step_id, action), message_id=CARD)
    assert run_db.runs[rid]["abandon_reason"] == "live_order" and len(all_sends(session)) == n


async def test_orders_already_accepted_or_cooking_do_not_block(recording_bot, env, run_db, guard_db):
    """The guard answers 'none' for an accepted or cooking order (t_admin_awaiting_order); then /demo and every tap run."""
    guard_db.answer = {"result": "none", "count": 0}
    bot, session = recording_bot
    await to_pickedup(bot, session, env, run_db)
    assert active(run_db)["step"] == "pickedup" and len(guard_db.calls) == 6  # /demo + five taps, each checked


async def test_a_guard_error_at_demo_fails_closed(recording_bot, env, run_db, guard_db):
    guard_db.fail = True
    bot, session = recording_bot
    await say(bot, env, "/demo")
    assert session.sends[-1].text == TROUBLE and run_db.runs == {}


async def test_a_guard_error_at_a_tap_fails_closed_and_moves_nothing(recording_bot, env, run_db, guard_db):
    bot, session = recording_bot
    rid = await to_order(bot, session, env, run_db)
    sent, edited = len(session.sends), len(edits(session))
    guard_db.fail = True
    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)
    assert session.answers[-1] == (TROUBLE, True)
    assert active(run_db)["step"] == "order" and len(session.sends) == sent and len(edits(session)) == edited
    guard_db.fail = False
    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)  # nothing was lost: the same tap works once the guard is back
    assert active(run_db)["step"] == "pickup"


async def test_a_bad_guard_answer_fails_closed_too(recording_bot, env, run_db, guard_db):
    guard_db.answer = {"result": "mystery"}
    bot, session = recording_bot
    await say(bot, env, "/demo")
    assert session.sends[-1].text == TROUBLE and run_db.runs == {}


async def test_an_admin_unlinked_during_a_run_ends_it_at_the_next_tap(recording_bot, env, run_db, guard_db):
    bot, session = recording_bot
    rid = await to_order(bot, session, env, run_db)
    guard_db.answer = "not_linked"
    await tap(bot, env, dm(rid, "order", "accept"), message_id=CARD)
    assert run_db.runs[rid]["abandon_reason"] == "unlinked" and session.answers[-1] == ("Please link your phone first: send /start.", True)


async def test_a_guard_that_says_not_linked_at_demo_asks_to_link(recording_bot, env, run_db, guard_db):
    guard_db.answer = "not_linked"
    bot, session = recording_bot
    await say(bot, env, "/demo")
    assert session.sends[-1].text == "Please link your phone first: send /start." and run_db.runs == {}


def test_every_refusal_and_popup_fits_the_200_character_limit():
    for text in (demo.NOT_LINKED, demo.OPS_ONLY, demo.AWAITING, demo.AWAITING_TAP):
        assert 0 < len(text) <= 200
    assert demo.OPS_ALERT.format(name="Ada", ref="…0101", run_no=1).startswith("Restaurant admin Ada (…0101)")
