"""
Survey answer taps on the rider and restaurant bots (SurveyTap, prefix sv1).
    . The first tap per question is final; t_survey_respond (via surveys.record_response) decides, the handler only shows it
      (recorded / already_answered / closed / not_recipient / unknown_*).
    . Runs once per update through inbox.process_once (a Telegram redelivery cannot record or answer twice).
    . Editing the tapped message may fail (too old, deleted, not modified): that never breaks the handler.
    . Storage wrapper: ordelo_surveys/storage.py (ordelo_datamodels/telegram/t_surveys.sql)
    . Mounted by: channels/telegram/rider/router.py and channels/telegram/rest_admin/router.py
  Classes/Functions:
    . build_survey_router
"""

from html import escape

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, Update
from loguru import logger

from config.tgram_setting import TgramBotSettings

from . import storage as surveys
from channels.telegram.callbacks import SurveyTap
from channels.telegram.inbox import process_once
from channels.telegram.replies import answer_quietly, is_not_modified

TROUBLE = "Sorry, something went wrong. Please try again in a minute."
THANKS = "Thanks!"
CLOSED = "This survey has closed"
NOT_FOR_YOU = "This isn't for you"
INVALID = "This button is no longer valid"


async def _edit(query: CallbackQuery, text: str | None) -> None:
    """Replace the text if supplied and remove answer buttons while keeping the demo link."""
    msg = query.message
    if not isinstance(msg, Message):
        return
    links = []
    if msg.reply_markup:
        links = [[button] for row in msg.reply_markup.inline_keyboard for button in row if button.url]
    markup = InlineKeyboardMarkup(inline_keyboard=links) if links else None
    try:
        if text is None:
            await msg.edit_reply_markup(reply_markup=markup)
        else:
            await msg.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except TelegramAPIError as e:
        if not is_not_modified(e):
            logger.warning(f"Telegram survey message edit failed ({type(e).__name__}): {e}")
    except Exception:  # noqa: BLE001 - an edit is cosmetic; the tap is already answered and recorded
        logger.exception("Telegram survey message edit failed")


async def on_survey_tap(
    query: CallbackQuery, callback_data: SurveyTap, tgram_settings: TgramBotSettings, event_update: Update
):
    bot_key = tgram_settings.bot_key
    await process_once(bot_key, event_update, query.from_user.id, lambda: _handle_tap(query, callback_data, bot_key))


async def _handle_tap(query: CallbackQuery, tap: SurveyTap, bot_key: str):
    try:
        out = await surveys.record_response(tap.survey_id, query.from_user.id, tap.qid, tap.opt, bot_key=bot_key)
    except Exception:
        logger.exception(f"telegram[{bot_key}]: survey tap failed for survey {tap.survey_id}")
        await answer_quietly(query, TROUBLE, show_alert=True)
        return
    logger.info(f"telegram[{bot_key}]: survey {tap.survey_id} {tap.qid} by {query.from_user.id}: {out.result}")
    label = escape(out.label or "")
    # Answer FIRST (clears the spinner), then edit; _edit never raises.
    if out.result == "recorded":
        await answer_quietly(query, THANKS)
        try:
            original = query.message.html_text if isinstance(query.message, Message) else None
        except Exception:  # noqa: BLE001 - e.g. a message with no text
            original = None
        await _edit(query, f"{original}\n\n✅ You chose: {label}" if original is not None else None)
    elif out.result == "already_answered":
        await answer_quietly(query, f"Already recorded: {out.label}")
        await _edit(query, None)
    elif out.result == "closed":
        await answer_quietly(query, CLOSED)
        await _edit(query, None)
    elif out.result == "not_recipient":
        await answer_quietly(query, NOT_FOR_YOU)
    else:  # unknown_survey | unknown_question | unknown_option
        await answer_quietly(query, INVALID)


def build_survey_router() -> Router:
    """A NEW Router each call (an aiogram router can join only one parent)."""
    router = Router(name="rider_survey")
    router.callback_query.register(on_survey_tap, SurveyTap.filter())
    return router
