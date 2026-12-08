"""
Safe callback-query answers for Telegram handlers.
    . answer_quietly(query, text, show_alert): answers a button tap and NEVER raises or waits long
    . Why: answering the tap (clearing the spinner / showing a toast) is a courtesy. If the Bot API call hangs or
      fails (a dead pooled connection, an expired query) it must not stop the real work of the handler, and
      the webhook handler has only 25 s in total. Handlers start it as a task and run their real work beside it.
    . is_not_modified / is_gone: classify an edit error (shared by the order cards and the rider job card)
  Classes/Functions:
    . answer_quietly, is_not_modified, is_gone
"""

import asyncio

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery
from loguru import logger

CALLBACK_ANSWER_TIMEOUT_SECS = 3
_GONE_MARKERS = ("not found", "can't be edited", "can't be deleted", "message_id_invalid", "chat not found")


def is_not_modified(e: Exception) -> bool:
    """The edit changed nothing (text and buttons identical): a success for the caller."""
    return isinstance(e, TelegramBadRequest) and "message is not modified" in str(e).lower()


def is_gone(e: Exception) -> bool:
    """The message was deleted, cannot be edited, or the chat blocked the bot: nothing to edit any more."""
    if isinstance(e, TelegramForbiddenError):
        return True
    text = str(e).lower()
    return isinstance(e, TelegramBadRequest) and any(m in text for m in _GONE_MARKERS)


async def answer_quietly(query: CallbackQuery, text: str | None = None, show_alert: bool = False) -> None:
    try:
        await asyncio.wait_for(query.answer(text, show_alert=show_alert), timeout=CALLBACK_ANSWER_TIMEOUT_SECS)
    except (TelegramAPIError, asyncio.TimeoutError) as e:
        logger.warning(f"telegram: could not answer callback query ({type(e).__name__}): {e}")
