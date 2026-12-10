"""
Guided practice delivery on the rider bot: /demo, dm1 taps and typed demo codes.
    . /demo (private chats only): not linked -> NOT_LINKED; a live job (rider_shift.inflight_order) -> refused; otherwise
      t_survey_run_start (abandons any active run) and the intro bubble. Reruns are unlimited; every run is kept.
    . dm1 taps (DemoTap, always answered): Start -> offer; Decline -> pop-up only; Accept -> the offer is edited to Accepted,
      the job card and the heads-up reply are sent, and a background task (jobs.spawn) waits wait_s, re-checks for a live job
      and sends the pickup reminder; card buttons -> pop-ups; a question option -> t_survey_run_answer (the question is
      edited to "✅ You chose: ...", the option's reply is sent; No also alerts ops and offers 🔁 Replay); Replay -> /demo again.
    . Typed codes: a message handler placed BEFORE jobs.on_text claims "1-4 digits" only while the rider has an active run at
      step card / pickup / dropoff AND no live job. A live job abandons the run (reason live_job) and the message falls
      through unchanged to the real agent. Right code -> 👍, the "accepted" reply, the job card edited, the next bubble;
      wrong code -> the demo "wrong code" text. At step card the restaurant code is also accepted (a lost auto-advance).
    . Step changes are compare-and-set in the database (t_survey_run_advance): the step moves BEFORE the next bubble is sent,
      so a double tap or a redelivery cannot send a bubble twice. stale -> quiet answer; expired / not_active / unknown_run /
      not_owner -> "This demo has ended. Send /demo to start again."
    . Every DemoTap path answers its callback: an RPC that raises ends in the TROUBLE alert pop-up, never a spinner.
    . A bubble that cannot be sent after the step moved abandons the run (reason send_failed) and tells the rider to send /demo.
    . Replay starts a run only when the rider has no active run (and one Replay at a time per rider), so a double tap makes one run.
    . Every handler runs through inbox.process_once (at most once per update).
    . The demo JSON (DEMO_FILE) is read once per process; its sha256 is stored with every run.
    . Storage wrapper: ordelo_surveys/demo/runs.py (ordelo_datamodels/telegram/t_surveys.sql). Bubbles: ordelo_surveys/demo/render.py.
    . Mounted by: channels/telegram/rider/router.py (before the jobs router)
  Classes/Functions:
    . build_demo_router
    . cmd_demo, on_demo_tap, awaiting_code, on_code
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import weakref
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache
from html import escape
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message, ReplyParameters, Update
from loguru import logger

from channels.telegram import rider_links
from channels.telegram.callbacks import DemoTap
from channels.telegram.inbox import process_once
from channels.telegram.ops_alerts import alert_ops, mask
from channels.telegram.replies import answer_quietly, is_not_modified
from channels.telegram.rider import jobs
from config.tgram_setting import TgramBotSettings
from ordelo import rider_shift
from ordelo.offer_reminders import reminder_notice
from ordelo.rider_messaging import tg_ref
from ordelo.rider_messaging.telegram import TelegramRiderMessenger

from . import render, runs
from .definition import validate_demo

DEMO_FILE = Path(__file__).resolve().parent.parent / "surveys" / "rider-demo-v1.json"
CREATED_BY = "ordelo_surveys/demo/router.py"

PRIVATE_ONLY = "Please message me in a private chat."
TROUBLE = "Sorry, something went wrong. Please try again in a minute."
LIVE_JOB = "You're on a live job right now. Finish it first, then send /demo to practise."
ENDED = "This demo has ended. Send /demo to start again."
SEND_FAILED = "Something went wrong. Send /demo to start again."
INVALID = "This button is no longer valid"
CODE_STEPS = ("card", "pickup", "dropoff")  # steps at which a typed number may be a demo code
CARD_TAPS = ("pk", "dr", "cc", "cx")


_replay_locks: "weakref.WeakValueDictionary[int, asyncio.Lock]" = weakref.WeakValueDictionary()  # one Replay at a time per rider
_UNSAFE_NAME = re.compile(r"[\x00-\x1f\x7f-\x9f*_~`]")


def plain_name(name: str | None) -> str:
    """A rider name for the ops alert (WhatsApp plain text): control characters and the marks * _ ~ ` are removed."""
    return " ".join(_UNSAFE_NAME.sub(" ", name or "").split())[:60] or "?"


@dataclass(frozen=True)
class Loaded:
    defn: dict
    sha: str


@cache
def _load(path: str) -> Loaded:
    raw = Path(path).read_bytes()
    defn = json.loads(raw)
    errors = validate_demo(defn)
    if errors:
        raise RuntimeError("demo definition is invalid: " + "; ".join(errors))
    return Loaded(defn, hashlib.sha256(raw).hexdigest())


def loaded() -> Loaded:
    """The demo JSON, validated, read once per process (clear with _load.cache_clear())."""
    return _load(str(DEMO_FILE))


async def _sleep(seconds: float) -> None:  # one seam for tests
    await asyncio.sleep(seconds)


def _ctx(defn: dict, rider_name: str | None, message_ids: dict | None = None) -> render.Ctx:
    """pickup_ts (epoch seconds, stored with the run) keeps the pickup time identical in every bubble of one run."""
    ts = (message_ids or {}).get("pickup_ts")
    pickup = datetime.fromtimestamp(ts, timezone.utc) if isinstance(ts, (int, float)) else render.pickup_at(defn)
    return render.Ctx(defn, rider_name or "", pickup)


# ---- Bot API helpers -----------------------------------------------------------------------------------------------
async def _send(bot, chat_id: int, text: str, markup=None, reply_to: int | None = None) -> int:
    reply = ReplyParameters(message_id=int(reply_to), allow_sending_without_reply=True) if reply_to else None
    sent = await bot.send_message(chat_id, text, reply_markup=markup, reply_parameters=reply)
    return sent.message_id


async def _edit(bot, chat_id: int, message_id: int, text: str, markup=None) -> None:
    """Edit a demo message; an edit is cosmetic, so it never raises."""
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=int(message_id), reply_markup=markup)
    except TelegramAPIError as e:
        if not is_not_modified(e):
            logger.warning(f"telegram[rider]: demo message edit failed ({type(e).__name__}): {e}")
    except Exception:  # noqa: BLE001
        logger.exception("telegram[rider]: demo message edit failed")


async def _send_failed(bot, chat_id: int, uid: int, run_id: int) -> None:
    """A bubble could not be sent after the step moved: abandon the run (a rollback could race a tap) and tell the rider."""
    try:
        await runs.abandon(run_id, uid, "send_failed")
    except Exception:
        logger.exception(f"telegram[rider]: demo run {run_id} could not be abandoned after a failed send")
    try:
        await bot.send_message(chat_id, SEND_FAILED)
    except Exception:  # noqa: BLE001
        logger.warning(f"telegram[rider]: demo run {run_id}: the send-failed notice could not be sent")


async def _record(run_id: int, tuid: int, step: str, ids: dict) -> None:
    """Remember message ids (and touch the expiry) without changing the step. Failing to record is logged, not fatal."""
    try:
        out = await runs.advance(run_id, tuid, step, step, ids)
        if out.result != "ok":
            logger.info(f"telegram[rider]: demo run {run_id} message ids not recorded: {out.result}")
    except Exception:
        logger.exception(f"telegram[rider]: demo run {run_id} message ids not recorded")


# ---- /demo ---------------------------------------------------------------------------------------------------------
async def cmd_demo(message: Message, tgram_settings: TgramBotSettings, event_update: Update):
    if message.chat.type != "private":
        await message.answer(PRIVATE_ONLY)
        return
    user = message.from_user
    if user is None:
        return
    await process_once(tgram_settings.bot_key, event_update, user.id, lambda: _begin(message.bot, message.chat.id, user.id))


async def _begin(bot, chat_id: int, tuid: int) -> None:
    """Start a fresh run for this person (shared by /demo and the Replay button)."""
    try:
        prof = await rider_links.profile(tuid)
        live = await rider_shift.inflight_order(prof.rider_id) if prof.is_linked else None
    except Exception:
        logger.exception(f"telegram[rider]: /demo lookup failed for {tuid}")
        await bot.send_message(chat_id, TROUBLE)
        return
    if not prof.is_linked:
        await bot.send_message(chat_id, jobs.NOT_LINKED)
        return
    if live is not None:
        await bot.send_message(chat_id, LIVE_JOB)
        return
    try:
        demo = loaded()
        out = await runs.start_run(demo.defn["slug"], demo.defn, demo.sha, tuid, CREATED_BY)
    except Exception:
        logger.exception(f"telegram[rider]: /demo could not start a run for {tuid}")
        await bot.send_message(chat_id, TROUBLE)
        return
    if out.result == "not_linked":
        await bot.send_message(chat_id, jobs.NOT_LINKED)
        return
    if out.result != "started" or out.run_id is None:  # invalid_definition | wrong_kind: our deploy is wrong, not the rider
        logger.error(f"telegram[rider]: demo run refused ({out.result}): {out.error}")
        await bot.send_message(chat_id, TROUBLE)
        return
    logger.info(f"telegram[rider]: demo run {out.run_id} (#{out.run_no}) started by {mask(out.rider_id)}"
                + (f", abandoned run {out.abandoned_run_id}" if out.abandoned_run_id else ""))
    ctx = _ctx(demo.defn, out.rider_name or prof.rider_name)
    bubble = render.intro(ctx, out.run_id)
    mid = await _send(bot, chat_id, bubble.text, bubble.markup)
    await _record(out.run_id, tuid, "intro", {"intro": mid})


# ---- dm1 taps ------------------------------------------------------------------------------------------------------
async def on_demo_tap(query: CallbackQuery, callback_data: DemoTap, tgram_settings: TgramBotSettings, event_update: Update):
    await process_once(tgram_settings.bot_key, event_update, query.from_user.id, lambda: _handle_tap(query, callback_data))


def _chat_id(query: CallbackQuery) -> int:
    return query.message.chat.id if isinstance(query.message, Message) else query.from_user.id


async def _advance_failed(query: CallbackQuery, result: str) -> None:
    """A step change that did not go through: stale is a quiet answer (a double tap), the rest says the demo is over."""
    await answer_quietly(query, None if result == "stale" else ENDED)


async def _handle_tap(query: CallbackQuery, tap: DemoTap):
    """Whatever goes wrong, the callback is answered (a spinner must never be left)."""
    try:
        await _dispatch_tap(query, tap)
    except Exception:
        logger.exception(f"telegram[rider]: demo tap {tap.s}:{tap.a} failed for {query.from_user.id}")
        await answer_quietly(query, TROUBLE, show_alert=True)


async def _dispatch_tap(query: CallbackQuery, tap: DemoTap):
    uid = query.from_user.id
    if tap.s == "question":
        if tap.a == "replay":
            await _on_replay(query)
        else:
            await _on_question(query, tap)
        return
    try:
        demo = loaded()
        run = await runs.active_run(demo.defn["slug"], uid)
    except Exception:
        logger.exception(f"telegram[rider]: demo tap lookup failed for {uid}")
        await answer_quietly(query, TROUBLE, show_alert=True)
        return
    if run.result != "active" or run.run_id != tap.r:  # none | expired | a button of an older run
        await answer_quietly(query, ENDED)
        return
    if tap.a in ("start", "accept") and run.rider_id:  # a real job always wins: no dummy offer or card during one
        try:
            live = await rider_shift.inflight_order(run.rider_id)
        except Exception:
            logger.exception(f"telegram[rider]: demo live-job check failed for {uid}")
            await answer_quietly(query, TROUBLE, show_alert=True)
            return
        if live is not None:
            await runs.abandon(run.run_id, uid, "live_job")
            await answer_quietly(query, LIVE_JOB, show_alert=True)
            return
    if (tap.s, tap.a) == ("intro", "start"):
        await _on_start(query, demo.defn, run)
    elif (tap.s, tap.a) == ("offer", "accept"):
        await _on_accept(query, demo.defn, run)
    elif (tap.s, tap.a) == ("offer", "decline") and run.step == "offer":
        await answer_quietly(query, render.tap_text(demo.defn, "offer", "decline"), show_alert=True)
    elif tap.s == "card" and tap.a in CARD_TAPS and run.step in CODE_STEPS:
        await answer_quietly(query, render.tap_text(demo.defn, "card", tap.a), show_alert=True)
    else:
        await answer_quietly(query)


async def _on_start(query: CallbackQuery, defn: dict, run: runs.ActiveRun):
    if run.step != "intro":
        await answer_quietly(query)
        return
    uid = query.from_user.id
    pickup = render.pickup_at(defn)
    out = await runs.advance(run.run_id, uid, "intro", "offer", {"pickup_ts": int(pickup.timestamp())})
    if out.result != "ok":
        await _advance_failed(query, out.result)
        return
    answered = asyncio.create_task(answer_quietly(query))
    try:
        if isinstance(query.message, Message):  # one Start per intro: take the button away
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 - cosmetic
                logger.warning("telegram[rider]: could not remove the Start button")
        try:
            bubble = render.offer(render.Ctx(defn, run.rider_name or "", pickup), run.run_id, reminder_notice)
            mid = await _send(query.bot, _chat_id(query), bubble.text, bubble.markup)
        except Exception:
            logger.exception(f"telegram[rider]: demo run {run.run_id} offer not sent")
            await _send_failed(query.bot, _chat_id(query), uid, run.run_id)
            return
        await _record(run.run_id, uid, "offer", {"offer": mid})
    finally:
        await answered


async def _on_accept(query: CallbackQuery, defn: dict, run: runs.ActiveRun):
    if run.step != "offer":
        await answer_quietly(query)
        return
    uid = query.from_user.id
    out = await runs.advance(run.run_id, uid, "offer", "card", {})
    if out.result != "ok":
        await _advance_failed(query, out.result)
        return
    ctx = _ctx(defn, run.rider_name, run.message_ids)
    bot, chat_id = query.bot, _chat_id(query)
    answered = asyncio.create_task(answer_quietly(query))
    try:
        if isinstance(query.message, Message):
            await _edit(bot, chat_id, query.message.message_id, render.offer_accepted(ctx), None)
        try:
            card = render.card(ctx, run.run_id, "assigned")
            card_mid = await _send(bot, chat_id, card.text, card.markup)
            head_mid = await _send(bot, chat_id, render.heads_up(ctx), reply_to=card_mid)
        except Exception:
            logger.exception(f"telegram[rider]: demo run {run.run_id} job card not sent")
            await _send_failed(bot, chat_id, uid, run.run_id)
            return
        await _record(run.run_id, uid, "card", {"card": card_mid, "headsup": head_mid})
        wait_s = int(next(s for s in defn["steps"] if s["id"] == "card")["advance"]["wait_s"])
        jobs.spawn(_auto_advance(bot, chat_id, uid, run, ctx, card_mid, wait_s), f"demo auto-advance for run {run.run_id}")
    finally:
        await answered


async def _auto_advance(bot, chat_id: int, uid: int, run: runs.ActiveRun, ctx: render.Ctx, card_mid: int, wait_s: int) -> None:
    """After wait_s: pickup reminder. A live job meanwhile ends the demo silently; a typed code may have moved the run on."""
    await _sleep(wait_s)
    if run.rider_id and await rider_shift.inflight_order(run.rider_id) is not None:
        await runs.abandon(run.run_id, uid, "live_job")
        return
    out = await runs.advance(run.run_id, uid, "card", "pickup", {})
    if out.result != "ok":
        return
    try:
        mid = await _send(bot, chat_id, render.pickup_reminder(ctx), reply_to=card_mid)
    except Exception:
        logger.exception(f"telegram[rider]: demo run {run.run_id} pickup reminder not sent")
        await _send_failed(bot, chat_id, uid, run.run_id)
        return
    await _record(run.run_id, uid, "pickup", {"pickup": mid})


async def _on_replay(query: CallbackQuery):
    uid = query.from_user.id
    chat_id = _chat_id(query)
    answered = asyncio.create_task(answer_quietly(query))
    try:
        if isinstance(query.message, Message):  # one Replay per button: take the button away first
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 - cosmetic
                logger.warning("telegram[rider]: could not remove the Replay button")
        lock = _replay_locks.get(uid)
        if lock is None:
            lock = _replay_locks[uid] = asyncio.Lock()
        async with lock:  # a second quick tap waits, then sees the run the first one started
            try:
                current = await runs.active_run(loaded().defn["slug"], uid)
            except Exception:
                logger.exception(f"telegram[rider]: demo replay lookup failed for {uid}")
                await query.bot.send_message(chat_id, TROUBLE)
                return
            if current.result == "active":  # already replayed (or /demo was sent meanwhile): no second run, no second intro
                return
            await _begin(query.bot, chat_id, uid)
    finally:
        await answered


async def _on_question(query: CallbackQuery, tap: DemoTap):
    uid = query.from_user.id
    try:
        defn = loaded().defn
        out = await runs.answer(tap.r, uid, defn["question"]["id"], tap.a)
    except Exception:
        logger.exception(f"telegram[rider]: demo answer failed for run {tap.r}")
        await answer_quietly(query, TROUBLE, show_alert=True)
        return
    logger.info(f"telegram[rider]: demo run {tap.r} answer by {uid}: {out.result}")
    if out.result == "recorded":
        await _after_recorded(query, defn, tap, out)
    elif out.result == "already_answered":
        await answer_quietly(query, f"Already recorded: {out.label}")
        await _strip(query)
    elif out.result == "stale":
        await answer_quietly(query)
    elif out.result in ("unknown_question", "unknown_option"):
        await answer_quietly(query, INVALID)
    else:  # unknown_run | not_owner | not_active | expired
        await answer_quietly(query, ENDED)


async def _strip(query: CallbackQuery) -> None:
    if isinstance(query.message, Message):
        try:
            await query.message.edit_reply_markup(reply_markup=None)
        except Exception:  # noqa: BLE001 - cosmetic
            logger.warning("telegram[rider]: could not remove the demo question buttons")


async def _after_recorded(query: CallbackQuery, defn: dict, tap: DemoTap, out: runs.AnswerOutcome):
    answered = asyncio.create_task(answer_quietly(query))
    try:
        bot, chat_id = query.bot, _chat_id(query)
        if isinstance(query.message, Message):
            try:
                original = query.message.html_text
            except Exception:  # noqa: BLE001
                original = None
            if original is not None:
                await _edit(bot, chat_id, query.message.message_id, f"{original}\n\n✅ You chose: {escape(out.label or '', quote=False)}", None)
            else:
                await _strip(query)
        reply = render.option_reply(render.Ctx(defn, out.rider_name or "", render.pickup_at(defn)), tap.r, out.opt or tap.a)
        if reply is not None:
            await _send(bot, chat_id, reply.text, reply.markup)
        option = next((o for o in defn["question"]["options"] if o["key"] == out.opt), {})
        if option.get("alert_ops"):
            await alert_ops(f"🧪 Demo: rider {plain_name(out.rider_name)} ({mask(out.rider_id)}) "
                            f"answered No (run {out.run_no}).")
    finally:
        await answered


# ---- typed codes ---------------------------------------------------------------------------------------------------
async def awaiting_code(message: Message):
    """Filter: claim a typed number only while a demo code is awaited and the rider has no live job; else fall through."""
    if message.chat.type != "private" or message.from_user is None:
        return False
    uid = message.from_user.id
    try:
        run = await runs.active_run(loaded().defn["slug"], uid)
        if run.result != "active" or run.step not in CODE_STEPS or not run.rider_id:
            return False
        if await rider_shift.inflight_order(run.rider_id) is not None:  # a real job always wins
            await runs.abandon(run.run_id, uid, "live_job")
            return False
    except Exception:
        logger.exception(f"telegram[rider]: demo code check failed for {uid}")
        return False
    return {"demo_run": run}


async def on_code(message: Message, tgram_settings: TgramBotSettings, event_update: Update, demo_run: runs.ActiveRun):
    await process_once(tgram_settings.bot_key, event_update, message.from_user.id, lambda: _handle_code(message, demo_run))


async def _handle_code(message: Message, run: runs.ActiveRun):
    defn = loaded().defn
    uid, bot, chat_id = message.from_user.id, message.bot, message.chat.id
    ctx = _ctx(defn, run.rider_name, run.message_ids)
    final = run.step == "dropoff"
    sid = "dropoff" if final else "pickup"  # at step card the restaurant code is accepted too (lost auto-advance)
    if (message.text or "").strip() != defn["dummy"]["customer_code" if final else "restaurant_code"]:
        await _send(bot, chat_id, render.wrong_code(ctx, sid))
        return
    out = await runs.advance(run.run_id, uid, run.step, "question" if final else "dropoff", {})
    if out.result == "stale":  # another message won the step
        return
    if out.result != "ok":
        await _send(bot, chat_id, ENDED)
        return
    try:
        await TelegramRiderMessenger(bot, chat_id).mark(tg_ref(chat_id, message.message_id), True)  # 👍
    except Exception:  # noqa: BLE001 - a reaction is cosmetic
        logger.warning("telegram[rider]: demo reaction failed")
    try:
        await _send(bot, chat_id, render.success(ctx, sid))
        card_mid = run.message_ids.get("card")
        if card_mid:
            card = render.card(ctx, run.run_id, "delivered" if final else "picked_up")
            await _edit(bot, chat_id, card_mid, card.text, card.markup)
        if final:
            q = render.question(ctx, run.run_id)
            mid = await _send(bot, chat_id, q.text, q.markup)
        else:
            mid = await _send(bot, chat_id, render.dropoff_prompt(ctx))
    except Exception:
        logger.exception(f"telegram[rider]: demo run {run.run_id} reply to a code not sent")
        await _send_failed(bot, chat_id, uid, run.run_id)
        return
    key = "question" if final else "dropoff"
    await _record(run.run_id, uid, key, {key: mid})


def build_demo_router() -> Router:
    """A NEW Router each call. Mounted by rider/router.py BEFORE the jobs router, so typed codes are seen first."""
    router = Router(name="rider_demo")
    router.message.register(cmd_demo, Command("demo"))
    router.callback_query.register(on_demo_tap, DemoTap.filter())
    router.message.register(on_code, F.text.regexp(r"^\s*\d{1,4}\s*$"), awaiting_code)
    return router
