"""Rider bot, job handlers (phase R4): offer taps, job-card taps, /job, and a rider's text to the rider agent.

    ro1:<dispatch_id>:a|d   offer Accept / Decline -> ordelo.dispatch_actions.respond_to_offer (the WhatsApp rules, D48)
                            -> the offer is edited in place to its outcome, buttons removed (D49)
    rj1:<dispatch_id>:pk|dr|cc  job-card buttons -> the rider agent on that dispatch's thread, with the same words a
                            WhatsApp tap gives it (ordelo.rider_messaging.JOB_CARD_ACTIONS)
    rj1:<dispatch_id>:cx    Cancel job -> the agent with cancel_request=True: the confirm step swaps the card's keyboard
    ri1:<dispatch_id>:<revision>  the optional "👍 Got it" under updated delivery instructions (phase 4) -> checks as for rj1,
                            then ordelo.rider_instructions.acknowledge; on 'acknowledged' the customer event
                            rider_instructions_acknowledged is published and the button removed
    rc1:<dispatch_id>:<token>:y|n  the in-card (or fallback message) confirm answer -> the agent (cancel_tap)
    rr1:<dispatch_id>:<code>  a cancel reason under the cancelled card -> ordelo.cancel_reasons.record (no agent, no
                            thread: the thread is closed at cancel, D5)
    /job                    the rider's current job (order, pickup, drop-off) or "no active job"
    text                    linked rider + open thread on Telegram -> the rider agent (run in the background, so a slow
                            LLM turn never hits the 25 s webhook limit); open thread on WhatsApp -> "please reply there"
                            (D44); no open thread -> a fixed line. No AI is used to guess what text means outside a job.
Authorisation (ADR 0011 decision 5): the tapping person's from_user.id -> rider_master.tuid -> rider_id, and the dispatch must
be that rider's, and for job-card (rj1) and cancel-confirm (rc1) taps the job must still be inflight for that rider
(rider_thread_describe 'inflight'; a missing field counts as not inflight). Callback data is never trusted; a chat id authorises nothing. Every decision is re-read from the database.
"""

from __future__ import annotations

import asyncio
from html import escape as _html_escape

from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, Update
from loguru import logger

from config.tgram_setting import TgramBotSettings
from ordelo import cancel_reasons, dispatch_actions, rider_instructions
from ordelo.agents import rider_threads
from ordelo.rider_messaging import JOB_CARD_ACTIONS, dispatch_channel, tg_ref
from ordelo.rider_messaging.formatting import wa_to_html
from ordelo.rider_messaging.offers import offer_header
from ordelo.rider_messaging.models import CANCEL_REQUEST_TEXT, REASON_THANKS, reason_noted_text, wrong_channel_text
from ordelo.rider_messaging.telegram import TelegramRiderMessenger

from .. import rider_links
from ..callbacks import RiderCancelConfirm, RiderCancelReason, RiderInstructionAck, RiderJobAction, RiderOffer
from ..inbox import process_once
from ..replies import answer_quietly, is_gone, is_not_modified

NOT_LINKED = "Please send /start first to link your rider account."
NOT_YOURS = "This offer isn't for you."
NOT_ASSIGNED = "This delivery is no longer assigned to you."
EXPIRED = "This job is expired."
NO_JOB = "No active job right now. New offers will arrive in this chat."
TROUBLE = "Sorry, something went wrong on our side. Please try again in a minute."

# Offer outcome -> how the tapped offer is redrawn (TelegramRiderMessenger.CLOSED_TEXT keys).
OFFER_EDIT = {
    dispatch_actions.ACCEPTED: "accepted",
    dispatch_actions.DECLINED: "declined",
    dispatch_actions.GONE: "gone",
    dispatch_actions.TAKEN: "taken",
    dispatch_actions.ALREADY_ON_THIS_JOB: "assigned",
    # A decline of an assigned job now asks for confirmation; it has not cancelled yet.
}

_background: set[asyncio.Task] = set()


def escape(text) -> str:
    return _html_escape(str(text or ""), quote=False)


def spawn(coro, what: str) -> asyncio.Task:
    """Run an agent turn outside the webhook's 25 s budget; keep a reference and log failures."""
    task = asyncio.create_task(coro)
    _background.add(task)

    def done(t: asyncio.Task) -> None:
        _background.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.opt(exception=t.exception()).error(f"telegram[rider]: background {what} failed")

    task.add_done_callback(done)
    return task


async def _rider_id(tuid: int) -> str | None:
    prof = await rider_links.profile(tuid)
    return prof.rider_id if prof.is_linked else None


# ---- offer Accept / Decline ----------------------------------------------------------------------------------------
async def on_offer_tap(
    query: CallbackQuery, callback_data: RiderOffer, tgram_settings: TgramBotSettings, event_update: Update
):
    await process_once(
        tgram_settings.bot_key, event_update, query.from_user.id,
        lambda: _handle_offer_tap(query, callback_data, tgram_settings),
    )


async def _handle_offer_tap(query: CallbackQuery, callback_data: RiderOffer, tgram_settings: TgramBotSettings):
    try:
        rider_id = await _rider_id(query.from_user.id)
        dc = await dispatch_channel(callback_data.d)
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: offer tap lookup failed")
        await answer_quietly(query, TROUBLE, show_alert=True)
        return
    if rider_id is None:
        await answer_quietly(query, NOT_LINKED, show_alert=True)
        return
    if dc is not None and dc.rider_id != rider_id:
        await answer_quietly(query, NOT_YOURS, show_alert=True)
        return

    answered = asyncio.create_task(answer_quietly(query))
    try:
        chat_id = query.message.chat.id if isinstance(query.message, Message) else query.from_user.id
        here = TelegramRiderMessenger(query.bot, chat_id)
        ref = tg_ref(chat_id, query.message.message_id) if isinstance(query.message, Message) else None
        if dc is None:  # the offer row is gone (order cancelled and re-dispatched, test reset, ...)
            await here.offer_closed(ref, "", "gone")
            return
        out = await dispatch_actions.respond_to_offer(rider_id, dc.dispatch_id, dc.order_number, callback_data.a == "a")
        logger.info(f"telegram[rider]: offer {dc.dispatch_id} tap by {rider_id}: {out.result}")
        reason = OFFER_EDIT.get(out.result)
        if reason:
            await here.offer_closed(ref, out.order_number, reason, header=await offer_header(dc.dispatch_id))
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: offer tap failed for dispatch {callback_data.d}")
    finally:
        await answered


# ---- job-card buttons ----------------------------------------------------------------------------------------------
async def on_job_action(
    query: CallbackQuery, callback_data: RiderJobAction, tgram_settings: TgramBotSettings, event_update: Update
):
    await process_once(
        tgram_settings.bot_key, event_update, query.from_user.id,
        lambda: _handle_job_action(query, callback_data, tgram_settings),
    )


async def _job_actor(query, dispatch_id, tgram_settings):
    try:
        rider_id = await _rider_id(query.from_user.id)
        thread = await rider_threads.for_dispatch(dispatch_id)
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: job action lookup failed")
        await answer_quietly(query, TROUBLE, show_alert=True)
        return
    if rider_id is None:
        await answer_quietly(query, NOT_LINKED, show_alert=True)
        return
    if thread is None or thread.rider_id != rider_id:
        if thread is None:
            await _strip_quietly(query)
        await answer_quietly(query, NOT_YOURS if thread is not None else EXPIRED, show_alert=True)
        return
    if not thread.is_active or thread.dispatch_status in ("completed", "failed"):
        await _strip_quietly(query)
        await answer_quietly(query, EXPIRED)
        return
    if not thread.inflight:  # ADR owner decision 5: the job must still be this rider's inflight job (missing = not inflight)
        await answer_quietly(query, NOT_ASSIGNED, show_alert=True)
        return
    return rider_id, thread


async def _strip_quietly(query) -> None:
    """A stale card must not keep live buttons: remove them, and never fail the tap because of it."""
    try:
        await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.exception("telegram[rider]: could not strip the buttons of a stale card")


async def _handle_job_action(query: CallbackQuery, callback_data: RiderJobAction, tgram_settings: TgramBotSettings):
    actor = await _job_actor(query, callback_data.d, tgram_settings)
    if actor is None:
        return
    rider_id, thread = actor
    await answer_quietly(query)
    from ordelo.agents.agent_runner import run_rider_agent_w_custom_msg

    if callback_data.a == "cx":  # forced into the agent without the LLM (D3); the confirm happens inside the card
        spawn(
            run_rider_agent_w_custom_msg(recipient=rider_id, human_msg=CANCEL_REQUEST_TEXT,
                                         thread_id=thread.thread_id, cancel_request=True),
            f"cancel request for dispatch {callback_data.d}",
        )
        return
    spawn(
        run_rider_agent_w_custom_msg(recipient=rider_id, human_msg=JOB_CARD_ACTIONS[callback_data.a][1],
                                     thread_id=thread.thread_id),
        f"job action {callback_data.a} for dispatch {callback_data.d}",
    )


async def on_cancel_confirm(query: CallbackQuery, callback_data: RiderCancelConfirm, tgram_settings: TgramBotSettings, event_update: Update):
    await process_once(tgram_settings.bot_key, event_update, query.from_user.id,
        lambda: _handle_cancel_confirm(query, callback_data, tgram_settings))


async def _handle_cancel_confirm(query, callback_data, tgram_settings):
    from ordelo.rider_messaging import cancel_tap_text
    actor = await _job_actor(query, callback_data.d, tgram_settings)
    if actor is None:
        return
    rider_id, thread = actor
    await answer_quietly(query)
    try:
        if isinstance(query.message, Message):
            await query.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.exception("telegram[rider]: could not remove cancel buttons")
    from ordelo.agents.agent_runner import run_rider_agent_w_custom_msg
    spawn(run_rider_agent_w_custom_msg(recipient=rider_id, thread_id=thread.thread_id,
        human_msg=cancel_tap_text(callback_data.t, "yes" if callback_data.a == "y" else "no"), cancel_tap=True),
        f"cancel confirmation for dispatch {callback_data.d}")


# ---- updated delivery instructions: "Got it" (ri1) -----------------------------------------------------------------
INSTRUCTIONS_THANKS = "Thanks — the customer will be told."
INSTRUCTIONS_STALE = "These instructions were updated again."


async def on_instruction_ack(
    query: CallbackQuery, callback_data: RiderInstructionAck, tgram_settings: TgramBotSettings, event_update: Update
):
    await process_once(
        tgram_settings.bot_key, event_update, query.from_user.id,
        lambda: _handle_instruction_ack(query, callback_data, tgram_settings),
    )


async def _handle_instruction_ack(query: CallbackQuery, callback_data: RiderInstructionAck, tgram_settings: TgramBotSettings):
    actor = await _job_actor(query, callback_data.d, tgram_settings)  # rider owns the dispatch, job inflight (phase 0)
    if actor is None:
        return
    rider_id, thread = actor
    try:
        out = await rider_instructions.acknowledge(thread.order_number, callback_data.r, callback_data.d)
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: instruction acknowledgement failed for dispatch {callback_data.d}")
        await answer_quietly(query, TROUBLE, show_alert=True)
        return
    logger.info(f"telegram[rider]: instructions r{callback_data.r} ack for {callback_data.d} by {rider_id}: {out.result}")
    if out.result == rider_instructions.STALE:
        await answer_quietly(query, INSTRUCTIONS_STALE, show_alert=True)
        await _drop_ack_button(query)
        return
    if out.result == rider_instructions.NOT_FOUND:
        await answer_quietly(query, EXPIRED)
        await _drop_ack_button(query)
        return
    if out.result == rider_instructions.ACKNOWLEDGED:
        await rider_instructions.publish_acknowledged(thread.order_number, callback_data.r)
        await answer_quietly(query, INSTRUCTIONS_THANKS)
    else:  # duplicate: the customer was told on the first tap
        await answer_quietly(query, ALREADY_NOTED)
    await _drop_ack_button(query)


async def _drop_ack_button(query: CallbackQuery) -> None:
    """Remove only the ri1 button; the card's other buttons stay. Cosmetic: never fails the tap."""
    message = query.message
    markup = getattr(message, "reply_markup", None)
    if not isinstance(message, Message) or markup is None:
        return
    rows = [[b for b in row if not (b.callback_data or "").startswith("ri1:")] for row in markup.inline_keyboard]
    rows = [row for row in rows if row]
    try:
        await message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
    except Exception as e:  # noqa: BLE001
        if not (is_not_modified(e) or is_gone(e)):
            logger.exception("telegram[rider]: could not remove the Got it button")


# ---- cancel reason (rr1) -------------------------------------------------------------------------------------------
ALREADY_NOTED = "Already noted."
CHOOSE_AGAIN = "Please choose again."


async def on_cancel_reason(
    query: CallbackQuery, callback_data: RiderCancelReason, tgram_settings: TgramBotSettings, event_update: Update
):
    await process_once(
        tgram_settings.bot_key, event_update, query.from_user.id,
        lambda: _handle_cancel_reason(query, callback_data, tgram_settings),
    )


async def _handle_cancel_reason(query: CallbackQuery, callback_data: RiderCancelReason, tgram_settings: TgramBotSettings):
    """No _job_actor here: the thread is closed by design (D5). The RPC checks the dispatch is this rider's and cancelled."""
    try:
        rider_id = await _rider_id(query.from_user.id)
        if rider_id is None:
            await answer_quietly(query, NOT_LINKED, show_alert=True)
            return
        out = await cancel_reasons.record(callback_data.d, rider_id, callback_data.c)
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: cancel reason tap failed for dispatch {callback_data.d}")
        await answer_quietly(query, TROUBLE, show_alert=True)
        return
    logger.info(f"telegram[rider]: cancel reason {callback_data.c} for {callback_data.d} by {rider_id}: {out.result}")
    if out.result == cancel_reasons.NOT_YOURS:
        await answer_quietly(query, NOT_YOURS, show_alert=True)
        return
    if out.result in (cancel_reasons.NOT_CANCELLED, cancel_reasons.NOT_FOUND):
        await answer_quietly(query, EXPIRED)
        await _strip_quietly(query)
        return
    if out.result not in (cancel_reasons.RECORDED, cancel_reasons.ALREADY_SET):
        await answer_quietly(query, CHOOSE_AGAIN)  # unknown code: leave the buttons
        return
    toast = REASON_THANKS if out.result == cancel_reasons.RECORDED else ALREADY_NOTED
    await answer_quietly(query, toast)
    label = out.label or _tapped_label(query, callback_data)
    if isinstance(query.message, Message) and label:
        try:
            await query.message.edit_text(wa_to_html(reason_noted_text(label)), reply_markup=None)
        except Exception as e:  # noqa: BLE001 - the reason is already stored; the edit is cosmetic
            if not (is_not_modified(e) or is_gone(e)):
                logger.exception("telegram[rider]: could not edit the reason message")


def _tapped_label(query: CallbackQuery, callback_data: RiderCancelReason) -> str | None:
    """The text of the button the rider tapped (fallback when the RPC returned no label)."""
    markup = getattr(query.message, "reply_markup", None)
    packed = callback_data.pack()
    for row in getattr(markup, "inline_keyboard", None) or []:
        for b in row:
            if b.callback_data == packed:
                return b.text
    return None


# ---- /job ----------------------------------------------------------------------------------------------------------
async def cmd_job(message: Message, tgram_settings: TgramBotSettings):
    try:
        rider_id = await _rider_id(message.from_user.id)
        if rider_id is None:
            await message.answer(NOT_LINKED)
            return
        thread = await rider_threads.active_for_rider(rider_id, touch=False)
        if thread is None or thread.order_number is None:
            await message.answer(NO_JOB)
            return
        summary = await _order_summary(thread.order_number)
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: /job failed")
        await message.answer(TROUBLE)
        return
    from utils_common.tz_utils import fmt_uk_time

    lines = [f"<b>Current job: {escape(thread.order_number)}</b>"]
    if summary:
        if summary.get("pickup_time"):
            lines.append(f"⏰ Pickup: {escape(fmt_uk_time(summary['pickup_time']))}")
        lines.append(f"🏠 {escape(summary.get('rest_name'))}, {escape(summary.get('rest_address'))}")
        lines.append(f"📍 Drop-off: {escape(summary.get('customer_address'))}")
    if thread.channel != "telegram":
        lines.append(escape(wrong_channel_text(thread.order_number, thread.channel).replace("*", "")))
    await message.answer("\n".join(lines))


async def _order_summary(order_number: str) -> dict | None:
    from config import client_ordelo

    resp = await asyncio.to_thread(
        lambda: client_ordelo.table("delivery_summary")
        .select("order_number, pickup_time, rest_name, rest_address, customer_address")
        .eq("order_number", order_number)
        .limit(1)
        .execute()
    )
    return (resp.data or [None])[0]


# ---- text -> the rider agent ---------------------------------------------------------------------------------------
async def on_text(message: Message, tgram_settings: TgramBotSettings, event_update: Update):
    if message.chat.type != "private":
        return
    try:
        rider_id = await _rider_id(message.from_user.id)
        thread = await rider_threads.active_for_rider(rider_id) if rider_id else None
    except Exception:
        logger.exception(f"telegram[{tgram_settings.bot_key}]: text lookup failed for {message.from_user.id}")
        await message.answer(TROUBLE)
        return
    if rider_id is None:
        await message.answer(NOT_LINKED)
        return
    if thread is None:
        await message.answer("No active job. Use /job to check, or /help.")
        return
    if thread.channel != "telegram":
        await message.answer(wa_to_html(wrong_channel_text(thread.order_number, thread.channel)))
        return
    await process_once(
        tgram_settings.bot_key, event_update, message.from_user.id,
        lambda: _queue_agent_text(message, thread),
    )


async def _queue_agent_text(message: Message, thread):
    try:
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    except Exception:
        pass
    from ordelo.agents.agent_runner import run_rider_agent

    spawn(
        run_rider_agent(thread, human_msg=message.text,
                        state_update_dict={"latest_wa_msg_id": tg_ref(message.chat.id, message.message_id)}),
        f"agent turn for {thread.thread_id}",
    )


def build_jobs_router() -> Router:
    """A NEW Router each call. Mounted by rider/router.py before its own text fallback."""
    router = Router(name="rider_jobs")
    router.callback_query.register(on_offer_tap, RiderOffer.filter())
    router.callback_query.register(on_job_action, RiderJobAction.filter())
    router.callback_query.register(on_instruction_ack, RiderInstructionAck.filter())
    router.callback_query.register(on_cancel_confirm, RiderCancelConfirm.filter())
    router.callback_query.register(on_cancel_reason, RiderCancelReason.filter())
    router.message.register(cmd_job, Command("job"))
    router.message.register(on_text, F.text & ~F.text.startswith("/"))
    return router
