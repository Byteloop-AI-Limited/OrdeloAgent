"""
Rider adapter of the guided demo engine: the rider's /demo practice delivery, its story, typed codes and timer.
    . The run mechanics (/demo skeleton, dm1 taps, compare-and-set before send, send-failed abandon, Replay, the recap question,
      the ops alert, process_once, loading the JSON once) live in ordelo_surveys/demo/engine.py. This module supplies what is
      the rider's own, through RiderAdapter (the engine's Adapter):
    . gate: not linked -> NOT_LINKED; a live job (rider_shift.inflight_order) -> LIVE_JOB; otherwise the rider's name.
    . on_tap: Start -> offer; Decline -> pop-up only; Accept -> the offer is edited to Accepted, the job card and the heads-up
      reply are sent, and a background task (jobs.spawn) waits wait_s, re-checks for a live job and sends the pickup reminder;
      card buttons -> pop-ups. A live job at Start/Accept abandons the run (reason live_job) and shows LIVE_JOB as an alert.
    . Typed codes: a message handler placed BEFORE jobs.on_text claims "1-4 digits" only while the rider has an active run at
      step card / pickup / dropoff AND no live job. A live job abandons the run (reason live_job) and the message falls
      through unchanged to the real agent. Right code -> 👍, the "accepted" reply, the job card edited, the next bubble;
      wrong code -> the demo "wrong code" text. At step card the restaurant code is also accepted (a lost auto-advance).
    . The auto-advance timer (_auto_advance, with the _sleep seam) is the rider's alone; the engine has no timers.
    . Storage wrapper: ordelo_surveys/demo/runs.py (ordelo_datamodels/telegram/t_surveys.sql). Bubbles: ordelo_surveys/demo/rider/render.py.
    . Mounted by: channels/telegram/rider/router.py (before the jobs router)
  Classes/Functions:
    . build_demo_router, RiderAdapter, loaded
    . awaiting_code, _handle_code, _auto_advance
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message
from loguru import logger

from channels.telegram import rider_links
from channels.telegram.callbacks import DemoTap
from channels.telegram.rider import jobs
from ordelo import rider_shift
from ordelo.offer_reminders import reminder_notice
from ordelo.rider_messaging import tg_ref
from ordelo.rider_messaging.telegram import TelegramRiderMessenger

from .. import engine, runs
from ..common import SURVEYS_DIR, Bubble
from . import render
from .definition import validate_demo

DEMO_FILE = SURVEYS_DIR / "rider-demo-v1.json"
CREATED_BY = "ordelo_surveys/demo/rider/router.py"
LOG = "rider"  # the engine's log prefix: "telegram[rider]: ..."

LIVE_JOB = "You're on a live job right now. Finish it first, then send /demo to practise."
CODE_STEPS = ("card", "pickup", "dropoff")  # steps at which a typed number may be a demo code
CARD_TAPS = ("pk", "dr", "cc", "cx")
WORDING = engine.Wording(not_linked=jobs.NOT_LINKED)


def loaded() -> engine.Loaded:
    """The demo JSON, validated, read once per process (clear with engine._load.cache_clear())."""
    return engine.load(DEMO_FILE, validate_demo)


async def _sleep(seconds: float) -> None:  # one seam for tests
    await asyncio.sleep(seconds)


def _ctx(defn: dict, rider_name: str | None, message_ids: dict | None = None) -> render.Ctx:
    """pickup_ts (epoch seconds, stored with the run) keeps the pickup time identical in every bubble of one run."""
    ts = (message_ids or {}).get("pickup_ts")
    pickup = datetime.fromtimestamp(ts, timezone.utc) if isinstance(ts, (int, float)) else render.pickup_at(defn)
    return render.Ctx(defn, rider_name or "", pickup)


async def _send_failed(bot, chat_id: int, uid: int, run_id: int) -> None:
    await engine.send_failed(bot, chat_id, uid, run_id, WORDING.send_failed, LOG)


async def _record(run_id: int, tuid: int, step: str, ids: dict) -> None:
    await engine.record(run_id, tuid, step, ids, LOG)


# ---- the adapter ---------------------------------------------------------------------------------------------------
class RiderAdapter:
    log_name = LOG
    router_name = "rider_demo"
    created_by = CREATED_BY
    definition_path = DEMO_FILE
    validate = staticmethod(validate_demo)
    wording = WORDING

    def __init__(self):
        self.typed = engine.TypedInput((F.text.regexp(r"^\s*\d{1,4}\s*$"), awaiting_code), _handle_code)

    async def gate(self, tuid: int) -> engine.Gate:
        prof = await rider_links.profile(tuid)
        live = await rider_shift.inflight_order(prof.rider_id) if prof.is_linked else None
        if not prof.is_linked:
            return engine.Gate(refusal=jobs.NOT_LINKED)
        if live is not None:
            return engine.Gate(refusal=LIVE_JOB)
        return engine.Gate(name=prof.rider_name)

    async def live_refusal(self, run: runs.ActiveRun, tap: DemoTap) -> engine.Refusal | None:
        if tap.a in ("start", "accept") and run.ref:  # a real job always wins: no dummy offer or card during one
            if await rider_shift.inflight_order(run.ref) is not None:
                return engine.Refusal(LIVE_JOB, "live_job")
        return None

    def intro(self, defn: dict, run_id: int, name: str | None) -> Bubble:
        return render.intro(_ctx(defn, name), run_id)

    async def on_tap(self, defn: dict, run: runs.ActiveRun, tap: DemoTap, query: CallbackQuery) -> engine.Move | engine.Popup:
        if (tap.s, tap.a) == ("intro", "start"):
            return _start(defn, run, query)
        if (tap.s, tap.a) == ("offer", "accept"):
            return _accept(defn, run, query)
        if (tap.s, tap.a) == ("offer", "decline") and run.step == "offer":
            return engine.Popup(render.tap_text(defn, "offer", "decline"), alert=True)
        if tap.s == "card" and tap.a in CARD_TAPS and run.step in CODE_STEPS:
            return engine.Popup(render.tap_text(defn, "card", tap.a), alert=True)
        return engine.Popup()

    def option_reply(self, defn: dict, run_id: int, name: str | None, opt: str) -> Bubble | None:
        return render.option_reply(render.Ctx(defn, name or "", render.pickup_at(defn)), run_id, opt)

    def ops_alert(self, name: str, masked_ref: str, run_no: int | None) -> str:
        return f"🧪 Demo: rider {name} ({masked_ref}) answered No (run {run_no})."


def _start(defn: dict, run: runs.ActiveRun, query: CallbackQuery) -> engine.Move:
    pickup = render.pickup_at(defn)

    async def act() -> dict:
        if isinstance(query.message, Message):  # one Start per intro: take the button away
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 - cosmetic
                logger.warning("telegram[rider]: could not remove the Start button")
        bubble = render.offer(render.Ctx(defn, run.name or "", pickup), run.run_id, reminder_notice)
        mid = await engine.send(query.bot, engine.chat_id(query), bubble.text, bubble.markup)
        return {"offer": mid}

    return engine.Move("intro", "offer", act, "offer", ids={"pickup_ts": int(pickup.timestamp())})


def _accept(defn: dict, run: runs.ActiveRun, query: CallbackQuery) -> engine.Move:
    uid = query.from_user.id
    ctx = _ctx(defn, run.name, run.message_ids)
    bot, chat_id = query.bot, engine.chat_id(query)
    wait_s = int(next(s for s in defn["steps"] if s["id"] == "card")["advance"]["wait_s"])

    async def act() -> dict:
        if isinstance(query.message, Message):
            await engine.edit(bot, chat_id, query.message.message_id, render.offer_accepted(ctx), None, LOG)
        card = render.card(ctx, run.run_id, "assigned")
        card_mid = await engine.send(bot, chat_id, card.text, card.markup)
        head_mid = await engine.send(bot, chat_id, render.heads_up(ctx), reply_to=card_mid)
        return {"card": card_mid, "headsup": head_mid}

    def after(ids: dict) -> None:
        jobs.spawn(_auto_advance(bot, chat_id, uid, run, ctx, ids["card"], wait_s), f"demo auto-advance for run {run.run_id}")

    return engine.Move("offer", "card", act, "job card", after=after)


async def _auto_advance(bot, chat_id: int, uid: int, run: runs.ActiveRun, ctx: render.Ctx, card_mid: int, wait_s: int) -> None:
    """After wait_s: pickup reminder. A live job meanwhile ends the demo silently; a typed code may have moved the run on."""
    await _sleep(wait_s)
    if run.ref and await rider_shift.inflight_order(run.ref) is not None:
        await runs.abandon(run.run_id, uid, "live_job")
        return
    out = await runs.advance(run.run_id, uid, "card", "pickup", {})
    if out.result != "ok":
        return
    try:
        mid = await engine.send(bot, chat_id, render.pickup_reminder(ctx), reply_to=card_mid)
    except Exception:
        logger.exception(f"telegram[rider]: demo run {run.run_id} pickup reminder not sent")
        await _send_failed(bot, chat_id, uid, run.run_id)
        return
    await _record(run.run_id, uid, "pickup", {"pickup": mid})


# ---- typed codes ---------------------------------------------------------------------------------------------------
async def awaiting_code(message: Message):
    """Filter: claim a typed number only while a demo code is awaited and the rider has no live job; else fall through."""
    if message.chat.type != "private" or message.from_user is None:
        return False
    uid = message.from_user.id
    try:
        run = await runs.active_run(loaded().defn["slug"], uid)
        if run.result != "active" or run.step not in CODE_STEPS or not run.ref:
            return False
        if await rider_shift.inflight_order(run.ref) is not None:  # a real job always wins
            await runs.abandon(run.run_id, uid, "live_job")
            return False
    except Exception:
        logger.exception(f"telegram[rider]: demo code check failed for {uid}")
        return False
    return {"demo_run": run}


async def _handle_code(message: Message, run: runs.ActiveRun):
    defn = loaded().defn
    uid, bot, chat_id = message.from_user.id, message.bot, message.chat.id
    ctx = _ctx(defn, run.name, run.message_ids)
    final = run.step == "dropoff"
    sid = "dropoff" if final else "pickup"  # at step card the restaurant code is accepted too (lost auto-advance)
    if (message.text or "").strip() != defn["dummy"]["customer_code" if final else "restaurant_code"]:
        await engine.send(bot, chat_id, render.wrong_code(ctx, sid))
        return
    out = await runs.advance(run.run_id, uid, run.step, "question" if final else "dropoff", {})
    if out.result == "stale":  # another message won the step
        return
    if out.result != "ok":
        await engine.send(bot, chat_id, WORDING.ended)
        return
    try:
        await TelegramRiderMessenger(bot, chat_id).mark(tg_ref(chat_id, message.message_id), True)  # 👍
    except Exception:  # noqa: BLE001 - a reaction is cosmetic
        logger.warning("telegram[rider]: demo reaction failed")
    try:
        await engine.send(bot, chat_id, render.success(ctx, sid))
        card_mid = run.message_ids.get("card")
        if card_mid:
            card = render.card(ctx, run.run_id, "delivered" if final else "picked_up")
            await engine.edit(bot, chat_id, card_mid, card.text, card.markup, LOG)
        if final:
            q = render.question(ctx, run.run_id)
            mid = await engine.send(bot, chat_id, q.text, q.markup)
        else:
            mid = await engine.send(bot, chat_id, render.dropoff_prompt(ctx))
    except Exception:
        logger.exception(f"telegram[rider]: demo run {run.run_id} reply to a code not sent")
        await _send_failed(bot, chat_id, uid, run.run_id)
        return
    key = "question" if final else "dropoff"
    await _record(run.run_id, uid, key, {key: mid})


def build_demo_router() -> Router:
    """A NEW Router each call. Mounted by channels/telegram/rider/router.py BEFORE the jobs router, so typed codes are seen first."""
    return engine.build_router(RiderAdapter())
