"""The guided demo engine (ordelo_surveys/demo/engine.py) through a real aiogram Dispatcher, with a two-step FAKE adapter.

The fake story is intro -> one step ("offer") -> the recap question. It has no timer and no typed input, so these tests show the
engine alone runs the lifecycle: /demo, taps, compare-and-set before send, send-failed abandon, record, Replay, the recap
question and the ops alert. The rider tests (test_router.py) cover the same mechanics against the real rider adapter.
Offline: FakeRunDb + FakeInboxDb + RecordingSession.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

import pytest
from aiogram import Dispatcher
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import EditMessageReplyMarkup, SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Update

from channels.telegram.callbacks import DemoTap
from config.tgram_setting import TgramBotSettings
from ordelo_surveys.demo import common, engine, runs

from ..conftest import callback_update, message_update

pytestmark = pytest.mark.usefixtures("inbox_db")

SETTINGS = TgramBotSettings.for_bot("rider", {"tgram_rider_bot_token": "654321:TEST-rider", "tgram_rider_webhook_secret": "abc"})
TUID = 111
ENDED = "This demo has ended. Send /demo to start again."
TROUBLE = "Sorry, something went wrong. Please try again in a minute."
SEND_FAILED = "Something went wrong. Send /demo to start again."
DEFN = {
    "kind": "guided_demo", "slug": "engine-demo-v1", "bot_key": "rider", "audience": "rider", "run_ttl_minutes": 30,
    "steps": [{"id": "intro"}, {"id": "offer"}],
    "question": {
        "id": "q1", "banner": "<i>🧪 DEMO · All done</i>", "text": "Clear?", "action": "Tap Yes or No.",
        "options": [
            {"key": "y", "label": "👍 Yes", "reply": "Great.", "banner": "<i>Demo complete</i>", "action": "Send /demo to practise again."},
            {"key": "n", "label": "🤔 No", "reply": "No problem.", "banner": "<i>More practice</i>", "action": "Tap Replay.", "replay_button": "🔁 Replay", "alert_ops": True},
        ],
    },
}


def validate(defn):  # a plain module function: the engine's load cache keys on it
    return [] if defn.get("slug") else ["slug is required"]


def kb(run_id, step, *actions):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=a, callback_data=DemoTap(r=run_id, s=step, a=a).pack())]
                                                 for a in actions])


class FakeAdapter:
    """intro --start--> offer --go--> question. Knobs: live (work in progress), gate_fails."""

    log_name = "fake"
    router_name = "fake_demo"
    created_by = "tests/ordelo_surveys/demo/test_engine.py"
    validate = staticmethod(validate)
    wording = engine.Wording(not_linked="Not linked, send /start.")
    typed = None

    def __init__(self, path: Path):
        self.definition_path = path
        self.live = False
        self.gate_fails = False

    async def gate(self, tuid):
        if self.gate_fails:
            raise RuntimeError("identity lookup down")
        return engine.Gate(refusal="Live work, finish it first.") if self.live else engine.Gate(name="Pat")

    async def live_refusal(self, run, tap):
        return engine.Refusal("Live work, finish it first.", "live_order") if self.live and tap.a in ("start", "go") else None

    def intro(self, defn, run_id, name):
        return common.Bubble(f"INTRO for {name}", kb(run_id, "intro", "start"))

    async def on_tap(self, defn, run, tap, query):
        if (tap.s, tap.a) == ("intro", "start"):
            async def act():
                return {"offer": await engine.send(query.bot, engine.chat_id(query), "OFFER", kb(run.run_id, "offer", "go", "info"))}
            return engine.Move("intro", "offer", act, "offer", ids={"stamp": 7})
        if (tap.s, tap.a) == ("offer", "go"):
            async def act2():
                q = common.question_bubble(defn, run.run_id, lambda t: t)
                return {"question": await engine.send(query.bot, engine.chat_id(query), q.text, q.markup)}
            return engine.Move("offer", "question", act2, "question")
        if (tap.s, tap.a) == ("offer", "info"):
            return engine.Popup("Info only.", alert=True)
        return engine.Popup()

    def option_reply(self, defn, run_id, name, opt):
        return common.option_reply_bubble(defn, run_id, opt, lambda t: t)

    def ops_alert(self, name, masked_ref, run_no):
        return f"Fake alert: {name} ({masked_ref}) run {run_no}"


class Env:
    def __init__(self, adapter):
        self.adapter = adapter
        self.update_id = 100
        self.alerts: list[str] = []

    def next_id(self):
        self.update_id += 1
        return self.update_id


@pytest.fixture
def env(monkeypatch, run_db, tmp_path):
    path = tmp_path / "engine-demo-v1.json"
    path.write_text(json.dumps(DEFN), encoding="utf-8")
    e = Env(FakeAdapter(path))
    run_db.add_rider("R0501", TUID, "Pat")

    async def alert(text):
        e.alerts.append(text)

    monkeypatch.setattr(engine, "alert_ops", alert)
    engine._load.cache_clear()
    yield e
    engine._load.cache_clear()


async def feed(bot, env, payload):
    dp = Dispatcher()
    dp.include_router(engine.build_router(env.adapter))
    dp["tgram_settings"] = SETTINGS
    await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))


async def say(bot, env, text, user_id=TUID):
    await feed(bot, env, message_update(text, user_id=user_id, update_id=env.next_id()))


async def tap(bot, env, data, user_id=TUID, message_id=10):
    await feed(bot, env, callback_update(data, user_id=user_id, update_id=env.next_id(), message_id=message_id))


def dm(r, s, a):
    return DemoTap(r=r, s=s, a=a).pack()


def last_answer(session):
    return session.answers[-1]


def button(markup, label):
    return next(b.callback_data for row in markup.inline_keyboard for b in row if label in b.text)


async def to_offer(bot, session, env, run_db):
    await say(bot, env, "/demo")
    rid = run_db.active_of(TUID)["run_id"]
    await tap(bot, env, dm(rid, "intro", "start"))
    return rid


async def to_question(bot, session, env, run_db):
    rid = await to_offer(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "offer", "go"))
    return rid


def fail_sends(session):
    """Every bubble fails to send except the engine's own send-failed notice."""
    session.fail = lambda m: TelegramNetworkError(m, "boom") if isinstance(m, SendMessage) and m.text != SEND_FAILED else None


# ---- happy path ----------------------------------------------------------------------------------------------------
async def test_the_whole_fake_demo_from_intro_to_yes(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    run = run_db.active_of(TUID)
    assert session.sends[0].text == "INTRO for Pat" and run["step"] == "intro" and run["message_ids"] == {"intro": 1001}
    assert run["definition_sha"] == engine.load(env.adapter.definition_path, validate).sha
    assert next(a["p_created_by"] for n, a in run_db.rpc_args if n == "t_survey_run_start") == FakeAdapter.created_by
    rid = run["run_id"]

    await tap(bot, env, dm(rid, "intro", "start"))
    assert session.sends[1].text == "OFFER" and run_db.active_of(TUID)["step"] == "offer"
    assert run_db.active_of(TUID)["message_ids"] == {"intro": 1001, "stamp": 7, "offer": 1002}  # CAS ids + recorded ids
    assert last_answer(session) == (None, False)

    await tap(bot, env, dm(rid, "offer", "go"))
    question = session.sends[2]
    assert question.text.endswith("👉 Tap Yes or No.") and run_db.active_of(TUID)["step"] == "question"

    update = callback_update(button(question.reply_markup, "Yes"), user_id=TUID, update_id=env.next_id(), message_id=1003)
    banner = "🧪 DEMO · All done"
    before, _, after = question.text.partition(f"<i>{banner}</i>")
    update["callback_query"]["message"].update(
        text=f"{before}{banner}{after}",
        entities=[{"type": "italic", "offset": len(before.encode("utf-16-le")) // 2,
                   "length": len(banner.encode("utf-16-le")) // 2}],
    )
    await feed(bot, env, update)
    assert session.edits[0].message_id == 1003
    assert session.edits[0].text == f"Clear?\n\n✅ You chose: 👍 Yes\n{engine.DIVIDER}\n<i>{banner}</i>\n\n👉 Read the reply below."
    assert session.edits[0].reply_markup is None and session.sends[3].text.startswith("Great.")
    done = run_db.runs[rid]
    assert done["state"] == "completed" and done["answers"]["q1"]["opt"] == "y" and env.alerts == []


async def test_a_popup_answers_and_changes_nothing(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_offer(bot, session, env, run_db)
    sent = len(session.sends)
    await tap(bot, env, dm(rid, "offer", "info"))
    assert last_answer(session) == ("Info only.", True) and len(session.sends) == sent
    assert run_db.active_of(TUID)["step"] == "offer"
    await tap(bot, env, dm(rid, "offer", "nothing"))  # an action the adapter does not know: a quiet answer
    assert last_answer(session) == (None, False)


# ---- /demo ---------------------------------------------------------------------------------------------------------
async def test_a_redelivered_demo_command_and_tap_run_once(recording_bot, env, run_db):
    bot, session = recording_bot
    payload = message_update("/demo", update_id=7)
    await feed(bot, env, payload)
    await feed(bot, env, payload)
    assert run_db.rpc_names.count("t_survey_run_start") == 1 and len(session.sends) == 1
    rid = run_db.active_of(TUID)["run_id"]
    payload = callback_update(dm(rid, "intro", "start"), update_id=8)
    await feed(bot, env, payload)
    await feed(bot, env, payload)
    assert len(session.sends) == 2 and run_db.rpc_names.count("t_survey_run_advance") == 3  # intro record, step change, offer record


async def test_a_second_demo_command_abandons_the_old_run(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    first = run_db.active_of(TUID)["run_id"]
    await say(bot, env, "/demo")
    second = run_db.active_of(TUID)["run_id"]
    assert second != first and run_db.runs[first]["abandon_reason"] == "restarted"
    await tap(bot, env, dm(first, "intro", "start"))  # the old button
    assert last_answer(session) == (ENDED, False) and len(session.sends) == 2


async def test_demo_in_a_group_is_refused_before_any_lookup(recording_bot, env, run_db):
    bot, session = recording_bot
    payload = message_update("/demo", update_id=env.next_id())
    payload["message"]["chat"] = {"id": -100, "type": "group", "title": "x"}
    await feed(bot, env, payload)
    assert session.sent_texts == ["Please message me in a private chat."] and run_db.rpc_names == []


async def test_the_adapter_can_refuse_with_live_work(recording_bot, env, run_db):
    bot, session = recording_bot
    env.adapter.live = True
    await say(bot, env, "/demo")
    assert session.sent_texts == ["Live work, finish it first."] and run_db.rpc_names == []


async def test_a_failing_identity_lookup_says_try_again(recording_bot, env, run_db):
    bot, session = recording_bot
    env.adapter.gate_fails = True
    await say(bot, env, "/demo")
    assert session.sent_texts == [TROUBLE] and run_db.rpc_names == []


async def test_a_person_the_database_does_not_know_gets_the_adapters_not_linked_text(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/demo", user_id=999)
    assert session.sent_texts == ["Not linked, send /start."]


@pytest.mark.parametrize("what", ["wrong_kind", "db_down"])
async def test_a_broken_deploy_or_database_says_try_again(recording_bot, env, run_db, what):
    bot, session = recording_bot
    if what == "wrong_kind":
        run_db.set_kind(DEFN["slug"], "survey")
    else:
        run_db.fail = True
    await say(bot, env, "/demo")
    assert session.sent_texts == [TROUBLE]


# ---- taps: refusals and the compare-and-set ------------------------------------------------------------------------------
async def test_a_stale_snapshot_loses_the_compare_and_set_quietly(recording_bot, env, run_db, monkeypatch):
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


async def test_a_tap_on_a_run_that_has_moved_on_is_quiet(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_offer(bot, session, env, run_db)
    sent = len(session.sends)
    await tap(bot, env, dm(rid, "intro", "start"))  # the intro button again, the run is at 'offer'
    assert last_answer(session) == (None, False) and len(session.sends) == sent


@pytest.mark.parametrize("result", ["expired", "not_active", "unknown_run", "not_owner"])
async def test_advance_refusals_other_than_stale_say_the_demo_has_ended(recording_bot, env, run_db, monkeypatch, result):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    rid = run_db.active_of(TUID)["run_id"]

    async def refuse(*a, **k):
        return runs.AdvanceOutcome(result)

    monkeypatch.setattr(runs, "advance", refuse)
    await tap(bot, env, dm(rid, "intro", "start"))
    assert last_answer(session) == (ENDED, False) and len(session.sends) == 1


async def test_expired_run_buttons_say_the_demo_has_ended(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_offer(bot, session, env, run_db)
    run_db.tick(31)
    await tap(bot, env, dm(rid, "offer", "go"))
    assert last_answer(session) == (ENDED, False) and run_db.runs[rid]["abandon_reason"] == "expired" and len(session.sends) == 2


async def test_another_persons_tap_does_not_touch_the_run(recording_bot, env, run_db):
    bot, session = recording_bot
    run_db.add_rider("R0503", 222, "Kim")
    rid = await to_offer(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "offer", "go"), user_id=222)
    assert last_answer(session) == (ENDED, False) and run_db.runs[rid]["step"] == "offer"


async def test_a_tap_with_the_database_down_answers_the_callback(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_offer(bot, session, env, run_db)
    run_db.fail = True
    await tap(bot, env, dm(rid, "offer", "go"))
    assert last_answer(session) == (TROUBLE, True)
    await tap(bot, env, dm(rid, "question", "y"))  # the question path too
    assert last_answer(session) == (TROUBLE, True) and len(session.answers) == 3  # every tap answered


async def test_every_rpc_that_raises_still_answers_the_callback(recording_bot, env, run_db, monkeypatch):
    bot, session = recording_bot
    rid = await to_offer(bot, session, env, run_db)

    async def boom(*a, **k):
        raise RuntimeError("supabase down")

    for name in ("active_run", "advance"):
        monkeypatch.setattr(runs, name, boom)
        await tap(bot, env, dm(rid, "offer", "go"))
        assert last_answer(session) == (TROUBLE, True)
    assert len(session.answers) == 3  # the Start tap and the two failing taps


async def test_live_work_at_a_tap_abandons_the_run_with_the_adapters_reason(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_offer(bot, session, env, run_db)
    sent = len(session.sends)
    env.adapter.live = True
    await tap(bot, env, dm(rid, "offer", "go"))
    assert last_answer(session) == ("Live work, finish it first.", True) and len(session.sends) == sent
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "live_order"


# ---- send failure --------------------------------------------------------------------------------------------------
async def test_a_failed_bubble_abandons_the_run_and_tells_the_person(recording_bot, env, run_db):
    bot, session = recording_bot
    await say(bot, env, "/demo")
    rid = run_db.active_of(TUID)["run_id"]
    fail_sends(session)
    await tap(bot, env, dm(rid, "intro", "start"))
    assert run_db.runs[rid]["state"] == "abandoned" and run_db.runs[rid]["abandon_reason"] == "send_failed"
    assert session.sent_texts[-1] == SEND_FAILED and len(session.answers) == 1  # the spinner was answered
    session.fail = None
    await say(bot, env, "/demo")  # and /demo starts cleanly again
    assert run_db.active_of(TUID)["run_no"] == 2


async def test_the_step_moves_before_the_bubble_is_sent(recording_bot, env, run_db):
    """Compare-and-set BEFORE send: while the bubble is being sent the database already says 'offer'."""
    bot, session = recording_bot
    await say(bot, env, "/demo")
    rid = run_db.active_of(TUID)["run_id"]
    seen = []
    session.fail = lambda m: seen.append(run_db.runs[rid]["step"]) if isinstance(m, SendMessage) else None
    await tap(bot, env, dm(rid, "intro", "start"))
    assert seen == ["offer"]


# ---- the recap question --------------------------------------------------------------------------------------------
async def test_an_answer_is_recorded_once_and_a_second_tap_says_already_recorded(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    question = session.sends[-1]
    await tap(bot, env, button(question.reply_markup, "Yes"), message_id=1003)
    sent = len(session.sends)
    await tap(bot, env, button(question.reply_markup, "No"), message_id=1003)  # the first answer wins
    assert last_answer(session) == ("Already recorded: 👍 Yes", False) and len(session.sends) == sent
    assert run_db.runs[rid]["answers"]["q1"]["opt"] == "y"
    assert [c for c in session.calls if isinstance(c, EditMessageReplyMarkup) and c.reply_markup is None]  # buttons taken away


async def test_no_alerts_ops_with_a_plain_name_and_offers_replay(recording_bot, env, run_db):
    bot, session = recording_bot
    run_db.riders[TUID]["name"] = "*Pat*_ \x07"
    await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1003)
    assert env.alerts == ["Fake alert: Pat (…0501) run 1"]
    reply = session.sends[-1]
    assert reply.text.startswith("No problem.") and "Replay" in reply.reply_markup.inline_keyboard[0][0].text


async def test_unknown_option_and_stale_answers(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_offer(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "question", "y"))  # the question has not been reached: stale, quiet
    assert last_answer(session) == (None, False)
    await tap(bot, env, dm(rid, "offer", "go"))
    await tap(bot, env, dm(rid, "question", "zzz"))
    assert last_answer(session) == ("This button is no longer valid", False)


async def test_an_expired_answer_says_the_demo_has_ended(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    run_db.tick(31)
    await tap(bot, env, dm(rid, "question", "y"))
    assert last_answer(session) == (ENDED, False)


# ---- Replay --------------------------------------------------------------------------------------------------------
async def test_replay_takes_the_button_away_and_starts_a_new_run(recording_bot, env, run_db):
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1003)
    replay = session.sends[-1].reply_markup.inline_keyboard[0][0].callback_data
    sent = len(session.sends)
    update = callback_update(replay, user_id=TUID, update_id=env.next_id(), message_id=1004)
    update["callback_query"]["message"]["text"] = "No problem.\n──────────\nMore practice\n\n👉 Tap Replay."
    await feed(bot, env, update)
    assert [r["run_no"] for r in run_db.runs_of(TUID)] == [1, 2] and run_db.runs[rid]["state"] == "completed"
    assert len(session.sends) == sent + 1 and session.sends[-1].text == "INTRO for Pat"
    assert session.edits[-1].message_id == 1004 and session.edits[-1].reply_markup is None
    assert session.edits[-1].text.endswith("👉 Continue with the practice in this chat.")


@pytest.mark.parametrize("concurrent", [False, True])
async def test_two_quick_replay_taps_make_one_run(recording_bot, env, run_db, concurrent):
    bot, session = recording_bot
    await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1003)
    replay = session.sends[-1].reply_markup.inline_keyboard[0][0].callback_data
    sent = len(session.sends)
    taps = [tap(bot, env, replay, message_id=1004), tap(bot, env, replay, message_id=1004)]
    if concurrent:
        await asyncio.gather(*taps)
    else:
        for t in taps:
            await t
    assert [r["run_no"] for r in run_db.runs_of(TUID)] == [1, 2]  # one new run, nothing abandoned as 'restarted'
    assert len(session.sends) == sent + 1


async def test_replay_after_a_demo_command_does_not_restart_it(recording_bot, env, run_db):
    bot, session = recording_bot
    await to_question(bot, session, env, run_db)
    await tap(bot, env, button(session.sends[-1].reply_markup, "No"), message_id=1003)
    replay = session.sends[-1].reply_markup.inline_keyboard[0][0].callback_data
    await say(bot, env, "/demo")
    sent = len(session.sends)
    await tap(bot, env, replay, message_id=1004)
    assert len(session.sends) == sent and [r["run_no"] for r in run_db.runs_of(TUID)] == [1, 2]


# ---- the engine owns no timers and no step graph ---------------------------------------------------------------------
async def test_the_engine_runs_the_whole_demo_without_any_timer(recording_bot, env, run_db, monkeypatch):
    sleeps = []

    async def no_sleep(seconds, *a, **k):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    bot, session = recording_bot
    rid = await to_question(bot, session, env, run_db)
    await tap(bot, env, dm(rid, "question", "y"), message_id=1003)
    assert run_db.runs[rid]["state"] == "completed" and sleeps == []


def test_the_engine_source_has_no_timer_and_no_rider_story():
    tree = ast.parse(Path(engine.__file__).read_text(encoding="utf-8"))
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not used & {"sleep", "call_later", "call_at", "wait_s", "spawn"}
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert not imported & {"rider_shift", "rider_links", "jobs", "render"}


def test_the_json_is_read_once_per_process(env):
    first = engine.load(env.adapter.definition_path, validate)
    env.adapter.definition_path.write_text(json.dumps({**DEFN, "slug": "changed-after-load"}), encoding="utf-8")
    assert engine.load(env.adapter.definition_path, validate) is first


def test_an_invalid_definition_is_refused_at_load(env):
    env.adapter.definition_path.write_text(json.dumps({"no": "slug"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="demo definition is invalid"):
        engine.load(env.adapter.definition_path, validate)


# ---- the optional typed-input hook -----------------------------------------------------------------------------------
async def test_a_typed_hook_is_registered_only_when_the_adapter_has_one(recording_bot, env, run_db):
    from aiogram import F

    bot, session = recording_bot
    assert not [h for h in engine.build_router(env.adapter).message.handlers if h.callback.__name__ == "on_typed"]
    seen = []

    async def active_filter(message):
        run = await runs.active_run(DEFN["slug"], message.from_user.id)
        return {"demo_run": run} if run.result == "active" else False

    async def handle(message, run):
        seen.append((message.text, run.step))

    env.adapter.typed = engine.TypedInput((F.text.regexp(r"^\d+$"), active_filter), handle)
    assert [h for h in engine.build_router(env.adapter).message.handlers if h.callback.__name__ == "on_typed"]
    await say(bot, env, "12")  # no active run: not claimed
    assert seen == []
    await say(bot, env, "/demo")
    await say(bot, env, "34")
    assert seen == [("34", "intro")]
