"""/demo, dm1 taps and typed codes through the real rider Dispatcher, offline (FakeRunDb + FakeRiderDb + RecordingSession).

Scenario rows (telegram-vertification-loop): happy path, decline pop-up, wrong code, lost auto-advance, restart abandons, stale
button, expired run, a live job at /demo, a live job at a typed code (the real agent must see it), digits with no run, unlinked,
No -> ops alert + replay, process_once dedup, every RPC result value the router can meet.
"""

from __future__ import annotations

import asyncio

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, SendMessage, SetMessageReaction
from aiogram.types import Update

from channels.telegram.bots import build_rider_dispatcher
from channels.telegram.callbacks import DemoTap
from channels.telegram.rider import jobs
from config.tgram_setting import TgramBotSettings
from ordelo import rider_shift
from ordelo_surveys.demo import engine, runs
from ordelo_surveys.demo.rider import router as demo
from tests.ordelo_surveys.demo.helpers import DEFN, SHA

from ..conftest import callback_update, message_update

pytestmark = pytest.mark.usefixtures("inbox_db")

SETTINGS = TgramBotSettings.for_bot("rider", {"tgram_rider_bot_token": "654321:TEST-rider", "tgram_rider_webhook_secret": "abc"})
PHONE = "447700900501"
TUID = 111


class Env:
    """Counters for update ids and the knobs a scenario turns."""

    def __init__(self):
        self.update_id = 100
        self.inflight: str | None = None
        self.alerts: list[str] = []
        self.fell_through: list[str] = []  # texts that reached the real jobs.on_text
        self.gate = asyncio.Event()  # the auto-advance waits here (instead of wait_s seconds) until a test drains

    def next_id(self):
        self.update_id += 1
        return self.update_id


@pytest.fixture
async def env(monkeypatch, rider_db, run_db):
    e = Env()
    rider_db.add(PHONE, name="Sam", tuid=TUID, tcid=TUID)
    run_db.add_rider(PHONE, TUID, "Sam")

    async def inflight_order(rider_id):
        return e.inflight

    async def alert(text):
        e.alerts.append(text)

    async def no_wait(seconds):
        await e.gate.wait()

    async def jobs_on_text(message):  # stands in for the real agent hand-over
        e.fell_through.append(message.text)

    monkeypatch.setattr(rider_shift, "inflight_order", inflight_order)
    monkeypatch.setattr(engine, "alert_ops", alert)
    monkeypatch.setattr(demo, "_sleep", no_wait)
    monkeypatch.setattr(jobs, "on_text", jobs_on_text)
    engine._load.cache_clear()
    yield e
    await drain(e)  # no background task outlives its test
    engine._load.cache_clear()


async def feed(bot, payload):
    dp = build_rider_dispatcher(SETTINGS)
    await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))


async def drain(env):
    """Let the background auto-advance tasks (jobs.spawn) run, and wait for them."""
    env.gate.set()
    while jobs._background:
        await asyncio.gather(*list(jobs._background))


async def say(bot, env, text, user_id=TUID):
    await feed(bot, message_update(text, user_id=user_id, update_id=env.next_id()))


async def tap(bot, env, data, user_id=TUID, message_id=10):
    await feed(bot, callback_update(data, user_id=user_id, update_id=env.next_id(), message_id=message_id))


def dm(r, s, a):
    return DemoTap(r=r, s=s, a=a).pack()


def button(markup, label):
    return next(b.callback_data for row in markup.inline_keyboard for b in row if label in b.text)


def last_answer(session):
    return session.answers[-1]


async def to_offer(bot, session, env):
    """/demo then Start. Returns (run_id, offer message id)."""
    await say(bot, env, "/demo")
    run_id = int(session.sends[0].reply_markup.inline_keyboard[0][0].callback_data.split(":")[1])
    await tap(bot, env, dm(run_id, "intro", "start"))
    return run_id, session.sends[-1]


async def to_pickup(bot, session, env, run_db):
    run_id, _ = await to_offer(bot, session, env)
    await tap(bot, env, dm(run_id, "offer", "accept"), message_id=2000)
    await drain(env)
    return run_id


async def to_question(bot, session, env, run_db):
    run_id = await to_pickup(bot, session, env, run_db)
    await say(bot, env, "23")
    await say(bot, env, "47")
    return run_id


# ---- happy path ----------------------------------------------------------------------------------------------------
async def test_demo_deep_link_starts_the_rider_walkthrough(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/start rider_demo")
    assert run_db.active_of(TUID)["step"] == "intro"
    assert "Start demo" in session.sends[0].reply_markup.inline_keyboard[0][0].text


async def test_the_whole_demo_from_start_to_yes(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    intro = session.sends[0]
    assert intro.text.endswith("👉 Tap <b>Start demo</b>.") and "Start demo" in intro.reply_markup.inline_keyboard[0][0].text
    run = run_db.active_of(TUID)
    assert run["step"] == "intro" and run["definition_sha"] == SHA and run["message_ids"]["intro"] == 1001
    rid = run["run_id"]

    await tap(bot, env, dm(rid, "intro", "start"))
    offer = session.sends[1]
    assert "Still open · reminder 1 of 7" in offer.text and "Order number - <b>DEMO-0001</b>" in offer.text
    assert [b.text for b in offer.reply_markup.inline_keyboard[0]] == ["✅ Accept", "❌ Decline"]
    assert run_db.active_of(TUID)["step"] == "offer" and isinstance(run["message_ids"]["pickup_ts"], int)

    await tap(bot, env, dm(rid, "offer", "accept"), message_id=2000)
    assert session.edits[0].message_id == 2000 and "👍 Accepted · <b>DEMO-0001</b>" in session.edits[0].text
    assert session.edits[0].text.endswith("👉 Read the job card below.") and session.edits[0].reply_markup is None
    card, heads_up = session.sends[2], session.sends[3]
    assert "Hi Sam, here are the Delivery details" in card.text and "Cancel job" in card.reply_markup.inline_keyboard[-1][0].text
    assert heads_up.reply_parameters.message_id == 1003 and "Heads up!" in heads_up.text  # a reply to the card
    assert run_db.active_of(TUID)["step"] == "card"

    await drain(env)  # the auto-advance
    reminder = session.sends[4]
    assert reminder.reply_parameters.message_id == 1003 and "Sam, pickup for order <b>DEMO-0001</b>" in reminder.text
    assert run_db.active_of(TUID)["step"] == "pickup"

    await say(bot, env, "23")
    assert [c for c in session.calls if isinstance(c, SetMessageReaction)][0].reaction[0].emoji == "👍"
    assert session.sends[5].text.startswith("The restaurant confirmation code 23 is accepted. You have successfully picked up "
                                          "the food and are now on the way to the customer. Let me know if you need any further assistance.")
    assert session.edits[1].message_id == 1003 and "📦 Picked up" in session.edits[1].text
    assert "<b>Type 47 and send it.</b>" in session.sends[6].text and run_db.active_of(TUID)["step"] == "dropoff"

    await say(bot, env, "47")
    assert session.sends[7].text.startswith("The customer confirmation code 47 is accepted. The delivery is now completed. Thank you "
                                          "for your work! If you need anything else, just let me know.")
    assert "✅ Delivered" in session.edits[2].text and session.edits[2].reply_markup is None
    question = session.sends[8]
    assert "Did you understand how a delivery works?" in question.text and run_db.active_of(TUID)["step"] == "question"

    await tap(bot, env, button(question.reply_markup, "Yes"), message_id=1009)
    assert session.edits[3].text.endswith("✅ You chose: ✅ Yes, I understand") and session.edits[3].reply_markup is None
    assert session.sends[9].text.startswith("You're ready ✅")
    done = run_db.runs[rid]
    assert done["state"] == "completed" and done["answers"]["q1"]["opt"] == "y"
    assert env.alerts == [] and env.fell_through == []


# ---- offer taps ----------------------------------------------------------------------------------------------------
async def test_decline_is_a_popup_only(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, offer = await to_offer(bot, session, env)
    sent_before = len(session.sends)
    await tap(bot, env, button(offer.reply_markup, "Decline"))
    assert last_answer(session) == ("In a real offer, Decline passes the job to another rider. For this demo, tap Accept.", True)
    assert len(session.sends) == sent_before and not session.edits and run_db.active_of(TUID)["step"] == "offer"


async def test_card_buttons_are_popups(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_pickup(bot, session, env, run_db)
    for a, text in (("pk", "restaurant's map pin"), ("dr", "drop-off pin"), ("cc", "customer's phone"), ("cx", "Cancel is switched off")):
        await tap(bot, env, dm(rid, "card", a))
        assert text in last_answer(session)[0] and last_answer(session)[1] is True
    assert run_db.active_of(TUID)["step"] == "pickup"


# ---- typed codes ---------------------------------------------------------------------------------------------------
async def test_wrong_codes_get_the_demo_reply_and_keep_the_step(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_pickup(bot, session, env, run_db)
    n = len(session.sends)
    await say(bot, env, "12")
    assert session.sends[n].text.startswith("❌ Wrong <b>restaurant</b> confirmation code.")
    assert session.sends[n].text.endswith("👉 <b>Restaurant code is 23.</b>\n<b>Type 23 and send it.</b>")
    await say(bot, env, "47")  # the customer code at the restaurant step is wrong too
    assert "Wrong <b>restaurant</b>" in session.sends[n + 1].text and run_db.active_of(TUID)["step"] == "pickup"
    await say(bot, env, "23")
    await say(bot, env, "23")  # the restaurant code at the customer step
    assert session.sends[-1].text.endswith("👉 <b>Customer code is 47.</b>\n<b>Type 47 and send it.</b>")
    assert "Wrong <b>customer</b>" in session.sends[-1].text and run_db.active_of(TUID)["step"] == "dropoff"
    assert env.fell_through == []


@pytest.mark.parametrize("backdoor", ["77", "44"])
async def test_the_real_backdoor_codes_are_wrong_in_the_demo(recording_bot, env, run_db, backdoor):
    bot, session = recording_bot
    await to_pickup(bot, session, env, run_db)
    await say(bot, env, backdoor)
    assert "Wrong <b>restaurant</b>" in session.sends[-1].text and run_db.active_of(TUID)["step"] == "pickup"
    assert not [c for c in session.calls if isinstance(c, SetMessageReaction)]


async def test_lost_auto_advance_still_accepts_the_restaurant_code_at_step_card(recording_bot, env, run_db, monkeypatch):
    bot, session = recording_bot

    def lost(coro, what):  # the background task never runs (restart, timeout)
        coro.close()

    monkeypatch.setattr(jobs, "spawn", lost)
    rid, _ = await to_offer(bot, session, env)
    await tap(bot, env, dm(rid, "offer", "accept"), message_id=2000)
    assert run_db.active_of(TUID)["step"] == "card"
    await say(bot, env, "23")
    assert "The restaurant confirmation code 23 is accepted" in session.sends[-2].text
    assert "<b>Type 47 and send it.</b>" in session.sends[-1].text and run_db.active_of(TUID)["step"] == "dropoff"
    assert "📦 Picked up" in session.edits[-1].text


async def test_a_late_auto_advance_after_a_typed_code_sends_nothing(recording_bot, env, run_db, monkeypatch):
    bot, session = recording_bot
    held = []
    monkeypatch.setattr(jobs, "spawn", lambda coro, what: held.append(coro))
    rid, _ = await to_offer(bot, session, env)
    await tap(bot, env, dm(rid, "offer", "accept"), message_id=2000)
    await say(bot, env, "23")
    n = len(session.sends)
    env.gate.set()
    await held[0]  # the auto-advance wakes up late: the step already moved on (stale)
    assert len(session.sends) == n and run_db.active_of(TUID)["step"] == "dropoff"


async def test_digits_with_no_run_fall_through_to_the_real_handler(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "23")
    assert env.fell_through == ["23"] and not session.sends
    await say(bot, env, "12345")  # five digits are never a demo code
    assert env.fell_through == ["23", "12345"]


async def test_digits_at_the_intro_or_offer_step_fall_through(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_offer(bot, session, env)
    await say(bot, env, "23")
    assert env.fell_through == ["23"]


async def test_a_live_job_at_a_typed_code_abandons_the_run_and_falls_through(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_pickup(bot, session, env, run_db)
    n = len(session.sends)
    env.inflight = "ELAS-REAL-1"  # a real job was accepted meanwhile
    await say(bot, env, "23")
    assert env.fell_through == ["23"]  # the real agent sees the real code
    assert len(session.sends) == n and not [c for c in session.calls if isinstance(c, SetMessageReaction)]
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "live_job"


async def test_a_live_job_during_the_wait_ends_the_demo_silently(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, _ = await to_offer(bot, session, env)
    await tap(bot, env, dm(rid, "offer", "accept"), message_id=2000)
    env.inflight = "ELAS-REAL-1"
    await drain(env)
    assert len(session.sends) == 4  # intro, offer, card, heads-up: no pickup reminder
    assert run_db.runs[rid]["abandon_reason"] == "live_job"


async def test_typed_code_in_a_group_is_not_claimed(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_pickup(bot, session, env, run_db)
    payload = message_update("23", update_id=env.next_id())
    payload["message"]["chat"] = {"id": -100, "type": "group", "title": "x"}
    await feed(bot, payload)
    assert env.fell_through == ["23"] and run_db.active_of(TUID)["step"] == "pickup"


async def test_db_down_in_the_code_filter_falls_through(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_pickup(bot, session, env, run_db)
    run_db.fail = True
    await say(bot, env, "23")
    assert env.fell_through == ["23"]


async def test_an_expired_run_does_not_claim_codes(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_pickup(bot, session, env, run_db)
    run_db.tick(31)
    await say(bot, env, "23")
    assert env.fell_through == ["23"]


# ---- /demo ---------------------------------------------------------------------------------------------------------
async def test_a_live_job_refuses_demo(recording_bot, env, run_db):
    bot, session = recording_bot
    env.inflight = "ELAS-REAL-1"
    await say(bot, env, "/demo")
    assert session.sent_texts == ["You're on a live job right now. Finish it first, then send /demo to practise."]
    assert "t_survey_run_start" not in run_db.rpc_names


async def test_unlinked_users_are_asked_to_start(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/demo", user_id=999)
    assert session.sent_texts == ["Please send /start first to link your rider account."]
    assert "t_survey_run_start" not in run_db.rpc_names


async def test_a_rider_without_a_chat_gets_not_linked_from_the_run_start(recording_bot, env, run_db, rider_db):
    bot, session = recording_bot
    rider_db.add("447700900502", tuid=333, tcid=333)  # linked for profile()
    run_db.add_rider("447700900502", 333, linked=False)  # but the run RPC finds no chat
    await say(bot, env, "/demo", user_id=333)
    assert session.sent_texts == ["Please send /start first to link your rider account."]


async def test_demo_in_a_group_is_refused(recording_bot, env, run_db):
    bot, session = recording_bot
    payload = message_update("/demo", update_id=env.next_id())
    payload["message"]["chat"] = {"id": -100, "type": "group", "title": "x"}
    await feed(bot, payload)
    assert session.sent_texts == ["Please message me in a private chat."] and run_db.rpc_names == []


@pytest.mark.parametrize("kind_or_fail", ["wrong_kind", "invalid", "db_down"])
async def test_a_broken_deploy_or_database_says_try_again(recording_bot, env, run_db, monkeypatch, kind_or_fail):
    bot, session = recording_bot
    if kind_or_fail == "wrong_kind":
        run_db.set_kind(DEFN["slug"], "survey")
    elif kind_or_fail == "invalid":
        async def bad(*a, **k):
            return runs.StartOutcome("invalid_definition", error="x")
        monkeypatch.setattr(runs, "start_run", bad)
    else:
        run_db.fail = True
    await say(bot, env, "/demo")
    assert session.sent_texts == ["Sorry, something went wrong. Please try again in a minute."]


async def test_a_redelivered_demo_command_starts_one_run(recording_bot, env, run_db):
    bot, session = recording_bot
    payload = message_update("/demo", update_id=7)
    await feed(bot, payload)
    await feed(bot, payload)
    assert run_db.rpc_names.count("t_survey_run_start") == 1 and len(session.sends) == 1


async def test_a_redelivered_accept_sends_the_card_once(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, _ = await to_offer(bot, session, env)
    payload = callback_update(dm(rid, "offer", "accept"), update_id=77, message_id=2000)
    await feed(bot, payload)
    await feed(bot, payload)
    await drain(env)
    assert [s.text for s in session.sends].count(session.sends[2].text) == 1 and len(session.sends) == 5


async def test_demo_again_abandons_the_old_run_and_old_buttons_end(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, offer = await to_offer(bot, session, env)
    await say(bot, env, "/demo")
    assert run_db.runs[rid]["abandon_reason"] == "restarted" and run_db.active_of(TUID)["run_no"] == 2
    await tap(bot, env, button(offer.reply_markup, "Accept"))
    assert last_answer(session) == ("This demo has ended. Send /demo to start again.", False)
    assert len(session.sends) == 3  # intro, offer, new intro: the old Accept did nothing


# ---- stale, expired, foreign taps ----------------------------------------------------------------------------------
async def test_a_second_start_tap_is_answered_quietly(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, _ = await to_offer(bot, session, env)
    await tap(bot, env, dm(rid, "intro", "start"))
    assert last_answer(session) == (None, False) and len(session.sends) == 2


async def test_start_takes_the_start_button_off_the_intro(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_offer(bot, session, env)
    assert [c for c in session.calls if isinstance(c, EditMessageReplyMarkup) and c.reply_markup is None]


async def test_a_stale_snapshot_loses_the_compare_and_set_quietly(recording_bot, env, run_db, monkeypatch):
    """Two taps race: both read step 'intro', the database lets only one move the step (advance -> stale)."""
    bot, session = recording_bot
    await say(bot, env, "/demo")
    rid = run_db.active_of(TUID)["run_id"]
    real = runs.active_run

    async def snapshot_then_lose(slug, tuid):
        out = await real(slug, tuid)
        run_db.runs[rid]["step"] = "offer"  # the other tap already moved it
        return out

    monkeypatch.setattr(runs, "active_run", snapshot_then_lose)
    await tap(bot, env, dm(rid, "intro", "start"))
    assert last_answer(session) == (None, False) and len(session.sends) == 1


async def test_expired_run_buttons_say_the_demo_has_ended(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, offer = await to_offer(bot, session, env)
    run_db.tick(31)
    await tap(bot, env, button(offer.reply_markup, "Accept"))
    assert last_answer(session) == ("This demo has ended. Send /demo to start again.", False)
    assert run_db.runs[rid]["abandon_reason"] == "expired" and len(session.sends) == 2


async def test_another_persons_tap_does_not_touch_the_run(recording_bot, env, run_db, rider_db):
    bot, session = recording_bot
    rider_db.add("447700900503", tuid=222, tcid=222)
    run_db.add_rider("447700900503", 222, "Kim")
    rid, offer = await to_offer(bot, session, env)
    await tap(bot, env, button(offer.reply_markup, "Accept"), user_id=222)
    assert last_answer(session) == ("This demo has ended. Send /demo to start again.", False)
    assert run_db.runs[rid]["step"] == "offer"


async def test_a_tap_with_the_database_down_alerts_the_rider(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, offer = await to_offer(bot, session, env)
    run_db.fail = True
    await tap(bot, env, button(offer.reply_markup, "Accept"))
    assert "went wrong" in last_answer(session)[0] and last_answer(session)[1] is True


@pytest.mark.parametrize("result", ["expired", "not_active", "unknown_run", "not_owner"])
async def test_advance_refusals_other_than_stale_say_the_demo_has_ended(recording_bot, env, run_db, monkeypatch, result):
    bot, session = recording_bot
    rid, offer = await to_offer(bot, session, env)

    async def refuse(*a, **k):
        return runs.AdvanceOutcome(result)

    monkeypatch.setattr(runs, "advance", refuse)
    await tap(bot, env, button(offer.reply_markup, "Accept"))
    assert last_answer(session) == ("This demo has ended. Send /demo to start again.", False)
    await say(bot, env, "23")  # the step is still 'offer': not claimed
    assert env.fell_through == ["23"]


async def test_a_typed_code_that_loses_to_expiry_says_the_demo_has_ended(recording_bot, env, run_db, monkeypatch):
    bot, session = recording_bot
    await to_pickup(bot, session, env, run_db)
    real = runs.advance

    async def expire_first(run_id, tuid, f, t, ids=None):
        run_db.tick(31)
        return await real(run_id, tuid, f, t, ids)

    monkeypatch.setattr(runs, "advance", expire_first)
    await say(bot, env, "23")
    assert session.sends[-1].text == "This demo has ended. Send /demo to start again."


# ---- the question --------------------------------------------------------------------------------------------------
async def test_no_alerts_ops_with_a_masked_phone_and_offers_replay(recording_bot, env, run_db):
    bot, session = recording_bot
    run_db.riders[TUID]["name"] = "Sam <b>"  # plain text for WhatsApp: no HTML escaping
    rid = await to_question(bot, session, env, run_db)
    question = session.sends[-1]
    await tap(bot, env, button(question.reply_markup, "No"), message_id=1009)
    assert env.alerts == ["🧪 Demo: rider Sam <b> (…0501) answered No (run 1)."]
    assert PHONE not in env.alerts[0]
    reply = session.sends[-1]
    assert "contact the Byteloop team" in reply.text and reply.reply_markup.inline_keyboard[0][0].text == "🔁 Replay demo"
    assert run_db.runs[rid]["answers"]["q1"]["opt"] == "n"

    n = len(session.sends)
    await tap(bot, env, reply.reply_markup.inline_keyboard[0][0].callback_data, message_id=1011)
    assert [c for c in session.calls if isinstance(c, EditMessageReplyMarkup)]  # the Replay button is taken away
    assert run_db.active_of(TUID)["run_no"] == 2 and "Step 0/5" in session.sends[n].text  # a fresh intro
    assert run_db.runs[rid]["state"] == "completed"  # run 1 is kept


async def test_yes_after_no_keeps_every_run_and_the_report_shows_the_latest(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1009)
    await tap(bot, env, button(session.sends[-1].reply_markup, "Replay"), message_id=1011)
    rid2 = run_db.active_of(TUID)["run_id"]
    await tap(bot, env, dm(rid2, "intro", "start"))
    await tap(bot, env, dm(rid2, "offer", "accept"), message_id=3000)
    await drain(env)
    await say(bot, env, "23")
    await say(bot, env, "47")
    await tap(bot, env, button(session.sends[-1].reply_markup, "Yes"), message_id=1020)
    rep = await runs.run_report(DEFN["slug"])
    assert rep.counts["runs"] == 2 and rep.counts["latest_yes"] == 1 and rep.counts["latest_no"] == 0
    assert rep.riders[0]["runs"] == 2 and rep.riders[0]["latest_answer"] == "y" and len(env.alerts) == 1


async def test_a_second_answer_shows_the_stored_one(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    q = session.sends[-1]
    await tap(bot, env, button(q.reply_markup, "Yes"), message_id=1009)
    await tap(bot, env, button(q.reply_markup, "No"), message_id=1009)
    assert last_answer(session) == ("Already recorded: ✅ Yes, I understand", False)
    assert run_db.runs[rid]["answers"]["q1"]["opt"] == "y" and env.alerts == []


async def test_answering_before_the_question_is_stale_and_quiet(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_pickup(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "question", "y"))
    assert last_answer(session) == (None, False) and run_db.active_of(TUID)["step"] == "pickup"


async def test_unknown_option_and_foreign_and_expired_answers(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "question", "zz"))
    assert last_answer(session) == ("This button is no longer valid", False)
    await tap(bot, env, dm(rid, "question", "y"), user_id=222)
    assert last_answer(session) == ("This demo has ended. Send /demo to start again.", False)
    run_db.tick(31)
    await tap(bot, env, dm(rid, "question", "y"))
    assert last_answer(session) == ("This demo has ended. Send /demo to start again.", False)
    await tap(bot, env, dm(rid, "question", "y"))  # now abandoned: not_active
    assert last_answer(session)[0] == "This demo has ended. Send /demo to start again."
    await tap(bot, env, dm(9999, "question", "y"))  # unknown run
    assert last_answer(session)[0] == "This demo has ended. Send /demo to start again."


async def test_unknown_question_id_is_invalid(recording_bot, env, run_db, monkeypatch):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)

    async def bad_q(*a, **k):
        return runs.AnswerOutcome("unknown_question")

    monkeypatch.setattr(runs, "answer", bad_q)
    await tap(bot, env, dm(rid, "question", "y"))
    assert last_answer(session) == ("This button is no longer valid", False)


async def test_replay_with_the_database_down_says_try_again(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1009)
    run_db.fail = True
    await tap(bot, env, button(session.sends[-1].reply_markup, "Replay"), message_id=1011)
    assert session.sent_texts[-1] == "Sorry, something went wrong. Please try again in a minute."


async def test_every_answer_is_answered_exactly_once(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_question(bot, session, env, run_db)
    before = len([c for c in session.calls if isinstance(c, AnswerCallbackQuery)])
    await tap(bot, env, button(session.sends[-1].reply_markup, "Yes"), message_id=1009)
    assert len([c for c in session.calls if isinstance(c, AnswerCallbackQuery)]) == before + 1


# ---- mounting ------------------------------------------------------------------------------------------------------
def test_the_demo_router_is_mounted_before_the_jobs_router():
    from channels.telegram.rider.router import build_router

    names = [r.name for r in build_router().sub_routers]
    assert names.index("rider_demo") < names.index("rider_jobs") and names.index("rider_survey") < names.index("rider_demo")


def test_demo_is_in_the_menu_but_not_the_inflight_menu():
    from channels.telegram.rider.commands import HELP_TEXT, INFLIGHT_COMMANDS, INFLIGHT_HELP_TEXT, RIDER_COMMANDS

    assert ("demo", "Practice delivery (2 min)") in [(c.command, c.description) for c in RIDER_COMMANDS]
    assert "demo" not in [c.command for c in INFLIGHT_COMMANDS] and "/demo" in HELP_TEXT and "/demo" not in INFLIGHT_HELP_TEXT


def test_the_loaded_file_is_validated_and_its_sha_is_the_file_sha():
    engine._load.cache_clear()
    loaded = demo.loaded()
    assert loaded.sha == SHA and loaded.defn == DEFN


# ---- review fixes --------------------------------------------------------------------------------------------------
SEND_FAILED = "Something went wrong. Send /demo to start again."


def fail_sends(session):
    """Every bubble fails to send except the rider notice itself."""
    session.fail = lambda m: TelegramNetworkError(m, "boom") if isinstance(m, SendMessage) and m.text != SEND_FAILED else None


async def test_start_and_accept_taps_answer_the_callback_when_an_rpc_raises(recording_bot, env, run_db, monkeypatch):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    rid = int(session.sends[0].reply_markup.inline_keyboard[0][0].callback_data.split(":")[1])

    async def boom(*a, **k):
        raise RuntimeError("supabase down")

    real = runs.advance
    monkeypatch.setattr(runs, "advance", boom)
    await tap(bot, env, dm(rid, "intro", "start"))
    assert "went wrong" in last_answer(session)[0] and last_answer(session)[1] is True
    monkeypatch.setattr(runs, "advance", real)
    await tap(bot, env, dm(rid, "intro", "start"), message_id=11)  # the run is intact: a retry works
    offer = session.sends[-1]
    monkeypatch.setattr(runs, "advance", boom)
    n = len([c for c in session.calls if isinstance(c, AnswerCallbackQuery)])
    await tap(bot, env, button(offer.reply_markup, "Accept"))
    assert len([c for c in session.calls if isinstance(c, AnswerCallbackQuery)]) == n + 1
    assert "went wrong" in last_answer(session)[0] and last_answer(session)[1] is True


async def test_a_card_tap_with_the_run_lookup_raising_is_answered(recording_bot, env, run_db, monkeypatch):
    bot, session = recording_bot
    rid = await to_pickup(bot, session, env, run_db)

    async def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(runs, "active_run", boom)
    await tap(bot, env, dm(rid, "card", "pk"))
    assert last_answer(session)[1] is True and "went wrong" in last_answer(session)[0]


async def test_a_failed_offer_send_abandons_the_run_and_tells_the_rider(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    rid = int(session.sends[0].reply_markup.inline_keyboard[0][0].callback_data.split(":")[1])
    fail_sends(session)
    await tap(bot, env, dm(rid, "intro", "start"))
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "send_failed"
    assert session.sent_texts[-1] == SEND_FAILED
    assert len(session.answers) == 1  # the spinner was answered
    session.fail = None
    await say(bot, env, "/demo")  # and /demo starts cleanly again
    assert run_db.active_of(TUID)["run_no"] == 2


async def test_a_failed_job_card_send_abandons_the_run(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, offer = await to_offer(bot, session, env)
    fail_sends(session)
    await tap(bot, env, button(offer.reply_markup, "Accept"), message_id=2000)
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "send_failed"
    assert session.sent_texts[-1] == SEND_FAILED
    assert not jobs._background  # no auto-advance was started


async def test_a_failed_pickup_reminder_abandons_the_run(recording_bot, env, run_db):
    bot, session = recording_bot
    rid, offer = await to_offer(bot, session, env)
    await tap(bot, env, button(offer.reply_markup, "Accept"), message_id=2000)
    fail_sends(session)
    await drain(env)
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "send_failed"
    assert session.sent_texts[-1] == SEND_FAILED


async def test_a_failed_reply_to_a_code_abandons_the_run(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_pickup(bot, session, env, run_db)
    fail_sends(session)
    await say(bot, env, "23")
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "send_failed"
    assert session.sent_texts[-1] == SEND_FAILED


@pytest.mark.parametrize("concurrent", [False, True])
async def test_two_quick_replay_taps_start_one_run_and_one_intro(recording_bot, env, run_db, concurrent):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1009)
    replay = session.sends[-1].reply_markup.inline_keyboard[0][0].callback_data
    intros = len(session.sends)
    taps = [tap(bot, env, replay, message_id=1011), tap(bot, env, replay, message_id=1011)]
    if concurrent:
        await asyncio.gather(*taps)
    else:
        for t in taps:
            await t
    assert [r["run_no"] for r in run_db.runs_of(TUID)] == [1, 2]  # exactly one new run, and nothing abandoned as 'restarted'
    assert run_db.runs[rid]["state"] == "completed"
    assert len(session.sends) == intros + 1 and "Step 0/5" in session.sends[-1].text
    assert len([c for c in session.calls if isinstance(c, AnswerCallbackQuery)]) >= 2 + 2  # every tap answered


async def test_replay_after_a_demo_command_does_not_restart_it(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1009)
    replay = session.sends[-1].reply_markup.inline_keyboard[0][0].callback_data
    await say(bot, env, "/demo")
    n = len(session.sends)
    await tap(bot, env, replay, message_id=1011)
    assert len(session.sends) == n and [r["run_no"] for r in run_db.runs_of(TUID)] == [1, 2]


@pytest.mark.parametrize("name, shown", [
    ("*Sam*_ ~`x`", "Sam x"), ("O'Brien & Co", "O'Brien & Co"), ("Li\nBo\x07 <i>", "Li Bo <i>"), ("", "?"),
])
async def test_the_ops_alert_name_is_plain_text(recording_bot, env, run_db, name, shown):
    bot, session = recording_bot
    run_db.riders[TUID]["name"] = name
    await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1009)
    assert env.alerts == [f"🧪 Demo: rider {shown} (…0501) answered No (run 1)."]


async def test_plain_name_only_strips_marks_and_control_characters():
    assert engine.plain_name("a<b>*") == "a<b>"  # the alert helper only strips marks and control characters


@pytest.mark.parametrize("stage", ["start", "accept"])
async def test_a_live_job_blocks_demo_start_and_accept_taps(recording_bot, env, run_db, stage):
    """A real job accepted mid-demo: Start / Accept send no dummy offer or card, the run ends (live_job)."""
    bot, session = recording_bot
    if stage == "start":
        await say(bot, env, "/demo")
        rid = run_db.active_of(TUID)["run_id"]
        button = dm(rid, "intro", "start")
    else:
        rid, _ = await to_offer(bot, session, env)
        button = dm(rid, "offer", "accept")
    n = len(session.sends)
    env.inflight = "ELAS-REAL-1"
    await tap(bot, env, button)
    assert len(session.sends) == n
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "live_job"
    assert last_answer(session) == (demo.LIVE_JOB, True)

