"""Survey taps (sv1) through the real rider Dispatcher offline: every result value, dedupe by process_once."""

from __future__ import annotations

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageReplyMarkup, EditMessageText
from aiogram.types import Update

from ordelo_surveys import storage as surveys
from channels.telegram.bots import build_rest_admin_dispatcher, build_rider_dispatcher
from channels.telegram.callbacks import SurveyTap
from config.tgram_setting import TgramBotSettings

from .conftest import callback_update
from .test_storage import DEFN

pytestmark = pytest.mark.usefixtures("inbox_db")

SETTINGS = TgramBotSettings.for_bot("rider", {"tgram_rider_bot_token": "654321:TEST-rider", "tgram_rider_webhook_secret": "abc"})
REST_SETTINGS = TgramBotSettings.for_bot(
    "rest_admin", {"tgram_rest_admin_bot_token": "123456:TEST-rest", "tgram_rest_admin_webhook_secret": "abc"}
)


async def feed(bot, payload):
    dp = build_rider_dispatcher(SETTINGS)
    await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))


def tap(sid, qid="q1", opt="y", user_id=11, update_id=2):
    data = SurveyTap(survey_id=sid, qid=qid, opt=opt).pack()
    payload = callback_update(data, user_id=user_id, update_id=update_id)
    payload["callback_query"]["message"]["text"] = "Sound <b>here</b>?"
    return payload


@pytest.fixture
async def sid(survey_db):
    survey_db.add_rider("R1", 11)
    sid = (await surveys.upsert_survey("golive-1", "rider", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, ["R1"])
    return sid


async def test_recorded_edits_message_and_thanks(recording_bot, survey_db, sid):
    bot, session = recording_bot
    await feed(bot, tap(sid))
    assert session.edited_texts == ["Sound &lt;b&gt;here&lt;/b&gt;?\n\n✅ You chose: Yes"]
    assert session.edits[0].reply_markup is None
    assert session.answers == [("Thanks!", False)]
    assert survey_db.recipient_of(sid, "R1")["answers"]["q1"]["opt"] == "y"


async def test_restaurant_survey_answer_keeps_the_demo_link(recording_bot, survey_db):
    bot, session = recording_bot
    survey_db.add_rider("R1", 11)
    sid = (await surveys.upsert_survey("rest-ready", "rest_admin", "rider", DEFN, None, "t")).survey_id
    await surveys.add_recipients(sid, ["R1"])
    payload = tap(sid)
    link = {"text": "Try the demo now", "url": "https://t.me/ByteloopRidersBot?start=rider_demo"}
    payload["callback_query"]["message"]["reply_markup"] = {"inline_keyboard": [[link]]}
    wrong_bot = tap(sid, update_id=3)
    await feed(bot, wrong_bot)
    assert session.answers == [("This button is no longer valid", False)]
    assert survey_db.recipient_of(sid, "R1")["answers"] == {}

    dp = build_rest_admin_dispatcher(REST_SETTINGS)
    await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))
    assert session.answers[-1] == ("Thanks!", False)
    assert survey_db.recipient_of(sid, "R1")["answers"]["q1"]["opt"] == "y"
    buttons = session.edits[0].reply_markup.inline_keyboard
    assert [[button.url for button in row] for row in buttons] == [[link["url"]]]


async def test_second_tap_keeps_the_first_answer(recording_bot, survey_db, sid):
    bot, session = recording_bot
    await feed(bot, tap(sid, opt="y", update_id=2))
    session.calls.clear()
    await feed(bot, tap(sid, opt="n", update_id=3))
    assert session.answers == [("Already recorded: Yes", False)]
    assert not session.edited_texts and any(isinstance(c, EditMessageReplyMarkup) for c in session.calls)
    assert survey_db.recipient_of(sid, "R1")["answers"]["q1"]["opt"] == "y"


async def test_closed_survey_toast_and_nothing_recorded(recording_bot, survey_db, sid):
    bot, session = recording_bot
    await surveys.close_survey(sid)
    await feed(bot, tap(sid))
    assert session.answers == [("This survey has closed", False)]
    assert survey_db.recipient_of(sid, "R1")["answers"] == {}


async def test_not_recipient_only_toasts(recording_bot, survey_db, sid):
    bot, session = recording_bot
    await feed(bot, tap(sid, user_id=99))
    assert session.answers == [("This isn't for you", False)]
    assert not any(isinstance(c, (EditMessageText, EditMessageReplyMarkup)) for c in session.calls)


@pytest.mark.parametrize("kwargs", [{"qid": "zz"}, {"opt": "zz"}])
async def test_unknown_question_or_option(recording_bot, survey_db, sid, kwargs):
    bot, session = recording_bot
    await feed(bot, tap(sid, **kwargs))
    assert session.answers == [("This button is no longer valid", False)]


async def test_unknown_survey(recording_bot, survey_db, sid):
    bot, session = recording_bot
    await feed(bot, tap(sid + 50))
    assert session.answers == [("This button is no longer valid", False)]


async def test_redelivered_update_is_handled_once(recording_bot, survey_db, sid):
    bot, session = recording_bot
    await feed(bot, tap(sid, update_id=5))
    await feed(bot, tap(sid, update_id=5))
    assert survey_db.rpc_names.count("t_survey_respond") == 1
    assert len(session.answers) == 1


async def test_edit_failure_does_not_break_the_handler(recording_bot, survey_db, sid):
    bot, session = recording_bot
    session.fail = lambda m: (TelegramBadRequest(method=m, message="Bad Request: message can't be edited")
                              if isinstance(m, EditMessageText) else None)
    await feed(bot, tap(sid))
    assert session.answers == [("Thanks!", False)]
    assert survey_db.recipient_of(sid, "R1")["answers"]["q1"]["opt"] == "y"


async def test_non_telegram_edit_exception_still_answers_once(recording_bot, survey_db, sid):
    bot, session = recording_bot
    session.fail = lambda m: RuntimeError("edit exploded") if isinstance(m, EditMessageText) else None
    await feed(bot, tap(sid))
    assert session.answers == [("Thanks!", False)]
    assert survey_db.recipient_of(sid, "R1")["answers"]["q1"]["opt"] == "y"


async def test_answer_comes_before_the_edit(recording_bot, survey_db, sid):
    bot, session = recording_bot
    await feed(bot, tap(sid))
    names = [type(c).__name__ for c in session.calls]
    assert names.index("AnswerCallbackQuery") < names.index("EditMessageText")


async def test_db_down_answers_with_an_alert(recording_bot, survey_db, sid):
    bot, session = recording_bot
    survey_db.fail = True
    await feed(bot, tap(sid))
    assert session.answers and session.answers[0][1] is True and "went wrong" in session.answers[0][0]
