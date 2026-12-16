"""
Send a survey (or a reminder) to riders through the campaign's bot.
    . send_survey: every message of the definition, in order, to each pending recipient; questions carry one SurveyTap
      button per option (one per row). Records mark_sent (all message ids) or mark_failed (the error, partial ids kept).
    . send_reminders: reminder_text, then a FRESH copy of each question the recipient has not answered. Message id keys
      are "r<n>" and "<qid>#<n>". Records mark_reminded on success; a failed reminder changes nothing in the database.
    . Recording (mark_sent / mark_failed / mark_reminded) is retried up to 3 times with a short backoff. If it still fails, or
      answers anything but 'ok', the recipient is listed in SendSummary.unrecorded (ref -> message ids already delivered)
      and logged (no secrets); the run goes on. The operator must NOT resend to those riders blindly.
    . ~20 messages/second overall, and at least 0.35 s between two messages to the SAME chat (Telegram per-chat limit). A TelegramRetryAfter is waited out and the call retried ONCE; a second one fails
      that recipient. Forbidden (blocked), chat not found and bad requests fail only that recipient; the run goes on.
    . A failed recipient is never retried here (operator: python -m ordelo_surveys --retry-failed).
    . Storage wrapper: ordelo_surveys/storage.py (ordelo_datamodels/telegram/t_surveys.sql)
    . Called by: ordelo_surveys/cli.py
  Classes/Functions:
    . SendSummary
    . send_survey
    . send_reminders
"""

import asyncio
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from loguru import logger

from . import storage as surveys
from .ui import survey_kb

MESSAGES_PER_SECOND = 20
SAME_CHAT_GAP = 0.35  # seconds between messages to one chat
RECORD_ATTEMPTS = 3
RECORD_BACKOFF = 0.5  # seconds, doubled each retry
MAX_ERROR_CHARS = 200


@dataclass
class SendSummary:
    sent: int = 0
    failed: int = 0
    errors: dict[str, str] = field(default_factory=dict)  # recipient_ref -> short error
    # recipient_ref -> message ids Telegram accepted, but the database record failed (see module docstring)
    unrecorded: dict[str, dict[str, int]] = field(default_factory=dict)


def _short_error(e: Exception) -> str:
    name = type(e).__name__
    detail = " ".join(str(e).split())
    # aiogram appends a docs URL; keep only the Telegram message
    return f"{name}: {detail}"[:MAX_ERROR_CHARS]


class _Sender:
    def __init__(self, bot: Bot, sleep: Callable[[float], Awaitable[None]]):
        self.bot = bot
        self.sleep = sleep
        self.last_chat: int | None = None

    async def send(self, chat_id: int, text: str, markup=None) -> int:
        gap = SAME_CHAT_GAP if chat_id == self.last_chat else 1 / MESSAGES_PER_SECOND
        self.last_chat = chat_id
        await self.sleep(gap)
        for attempt in (1, 2):
            try:
                msg = await self.bot.send_message(
                    chat_id, text, parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True
                )
                return msg.message_id
            except TelegramRetryAfter as e:
                if attempt == 2:
                    raise
                logger.warning(f"survey send: retry-after {e.retry_after}s")
                await self.sleep(e.retry_after)
        raise AssertionError("unreachable")  # pragma: no cover

    async def message(self, survey_id: int, chat_id: int, m: dict) -> int:
        options = m.get("options") or []
        demo_button = m.get("demo_button")
        markup = survey_kb(survey_id, m["id"], options, demo_button) if options or demo_button else None
        return await self.send(chat_id, m["text"], markup)


async def _record(summary: SendSummary, ref: str, ids: dict[str, int], call, sleep) -> bool:
    """Run a mark_* call: up to RECORD_ATTEMPTS tries with backoff. False (and summary.unrecorded) if it never answered 'ok'."""
    for attempt in range(1, RECORD_ATTEMPTS + 1):
        try:
            result = await call()
        except Exception as e:  # noqa: BLE001 - any storage failure must not stop the run
            logger.warning(f"survey send: recording for {ref} failed (attempt {attempt}): {type(e).__name__}")
            if attempt < RECORD_ATTEMPTS:
                await sleep(RECORD_BACKOFF * 2 ** (attempt - 1))
            continue
        if result == "ok":
            return True
        logger.error(f"survey send: recording for {ref} answered {result!r}; message_ids={ids}")
        break
    else:
        logger.error(f"survey send: recording for {ref} FAILED after {RECORD_ATTEMPTS} attempts; message_ids={ids}")
    summary.unrecorded[ref] = dict(ids)
    return False


async def send_survey(
    bot: Bot,
    survey_id: int,
    definition: dict,
    recipients,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> SendSummary:
    sender = _Sender(bot, sleep)
    summary = SendSummary()
    for r in recipients:
        ids: dict[str, int] = {}
        try:
            for m in definition["messages"]:
                ids[m["id"]] = await sender.message(survey_id, r.tcid, m)
        except TelegramAPIError as e:
            err = _short_error(e)
            summary.errors[r.recipient_ref] = err
            if await _record(summary, r.recipient_ref, ids, lambda: surveys.mark_failed(survey_id, r.recipient_ref, err, ids), sleep):
                summary.failed += 1
            continue
        if await _record(summary, r.recipient_ref, ids, lambda: surveys.mark_sent(survey_id, r.recipient_ref, ids), sleep):
            summary.sent += 1
    return summary


async def send_reminders(
    bot: Bot,
    survey_id: int,
    definition: dict,
    recipients,
    *,
    counts: dict[str, int] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> SendSummary:
    """Reminder number n = (counts[ref] or the recipient's reminder_count) + 1."""
    sender = _Sender(bot, sleep)
    summary = SendSummary()
    questions = {m["id"]: m for m in definition["messages"] if m.get("options")}
    reminder_text = definition.get("reminder_text") or "Quick reminder: please tap one of the buttons."
    for r in recipients:
        n = (counts or {}).get(r.recipient_ref, r.reminder_count) + 1
        ids: dict[str, int] = {}
        try:
            ids[f"r{n}"] = await sender.send(r.tcid, reminder_text)
            for qid in r.unanswered:
                if qid in questions:
                    ids[f"{qid}#{n}"] = await sender.message(survey_id, r.tcid, questions[qid])
        except TelegramAPIError as e:
            summary.failed += 1
            summary.errors[r.recipient_ref] = _short_error(e)
            continue
        if await _record(summary, r.recipient_ref, ids, lambda: surveys.mark_reminded(survey_id, r.recipient_ref, ids), sleep):
            summary.sent += 1
    return summary
