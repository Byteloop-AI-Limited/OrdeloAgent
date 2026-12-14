"""
Restaurant-admin adapter of the guided demo engine: the admin's /demo practice order, on @OrdeloRestaurantBot.
    . The run mechanics (/demo skeleton, dm1 taps, compare-and-set before send, send-failed abandon, Replay, the recap question,
      the ops alert, process_once, loading the JSON once) live in ordelo_surveys/demo/engine.py. This module supplies what is
      the restaurant's own, through RestaurantAdapter (the engine's Adapter). There is no typed input and no timer: every step
      moves on a tap.
    . gate (/demo): channels.telegram.admin_links.profile must be a linked admin (is_admin). Not linked -> NOT_LINKED; ops-only
      or not on any roster -> OPS_ONLY; then the live-work guard (ordelo_surveys/demo/restaurant/guard.py): any order of the
      admin's restaurants awaiting Accept or Decline -> AWAITING (no run starts). A guard error is raised, so the engine says
      "Sorry, something went wrong" and nothing moves (fails closed).
    . on_tap: the guard runs first at EVERY tap of the run (an awaiting real order ends the run: abandoned, reason live_order,
      pop-up, no bubble). Then, by (step, action):
        intro start      -> order card (new order) sent; ordered_ts stored
        order accept     -> card edited to 'You accepted - choose a pickup time' (the real card); accepted_ts stored
        order decline    -> pop-up only, the card stays
        pickup p5/p15/p25 (the real PICKUP_MINUTES) -> card edited to the pickup-set hold view with Next; pickup_ts stored
        finding next     -> kitchen receipt sent as a reply to the card (rich first; the HTML form if Telegram rejects it);
                            None from TelegramIO.send is a failure, so the engine's send-failed path runs
        receipt next     -> the receipt is edited to picked_up (Next); picked_up_ts stored
        pickedup next    -> the Delivered notice is sent as a reply to the receipt, the receipt is edited to done, then the
                            recap question is sent, all in that one tap
        st (manual status refresh) -> pop-up only
    . Never calls OrderCards.tap, Receipts.tap, restaurant_actions.* or CardStore, never writes t_sent_messages: the demo
      messages have no ledger row, so no sweep or refresh can ever touch them. Their ids live in t_survey_run.message_ids
      (intro, order, receipt, notice, question) beside the integers ordered_ts, accepted_ts, pickup_ts and picked_up_ts
      (epoch seconds).
    . Viewer and Actor use the SAME phone, run.ref (the admin's roster phone): 'You accepted' and the time buttons appear.
      The phone never appears in any text.
    . Storage wrapper: ordelo_surveys/demo/runs.py (ordelo_datamodels/telegram/t_surveys.sql). Bubbles:
      ordelo_surveys/demo/restaurant/render.py. Real models: ordelo_surveys/demo/restaurant/builders.py (lazy imports).
    . Mounted by: channels/telegram/rest_admin/router.py (before the text fallback router)
  Classes/Functions:
    . build_demo_router, RestaurantAdapter, loaded
    . NOT_LINKED, OPS_ONLY, AWAITING, AWAITING_TAP, WORDING
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from aiogram import Router
from aiogram.types import CallbackQuery, Message
from loguru import logger

from channels.telegram import admin_links
from channels.telegram.callbacks import DemoTap

from .. import engine, runs
from ..common import SURVEYS_DIR, Bubble
from . import builders, guard, render
from .definition import validate_demo

DEMO_FILE = SURVEYS_DIR / "restaurant-demo-v1.json"
CREATED_BY = "ordelo_surveys/demo/restaurant/router.py"
LOG = "rest_admin"  # the engine's log prefix: "telegram[rest_admin]: ..."

NOT_LINKED = "Please link your phone first: send /start."
OPS_ONLY = "The practice order is for restaurant admins."
AWAITING = "You have a real order waiting for Accept or Decline. Please deal with it first, then send /demo."
AWAITING_TAP = "A real order is waiting for Accept or Decline, so this practice has ended. Deal with it first, then send /demo."
WORDING = engine.Wording(not_linked=NOT_LINKED)
OPS_ALERT = "Restaurant admin {name} ({ref}) answered 'Not quite yet' on the practice order (run {run_no}). Please message them."


def loaded() -> engine.Loaded:
    """The demo JSON, validated, read once per process (clear with engine._load.cache_clear())."""
    return engine.load(DEMO_FILE, validate_demo)


def _io(bot):
    """TelegramIO(bot): the real send/edit with the rich-first, HTML-fallback rule. Imported here, not at module level: its
    package __init__ pulls in the order-card store, and this seam lets tests swap it."""
    from channels.telegram.rest_admin.order_cards.io import TelegramIO

    return TelegramIO(bot)


def _epoch(value) -> datetime | None:
    return datetime.fromtimestamp(value, timezone.utc) if isinstance(value, (int, float)) else None


def _ctx(defn: dict, name: str | None, phone: str | None, message_ids: dict | None = None) -> render.Ctx:
    """The event times stored with the run (epoch seconds) keep every bubble of one run on the same times."""
    ids = message_ids or {}
    return render.Ctx(
        defn, name or "", phone, _epoch(ids.get("ordered_ts")) or _now(), pickup=_epoch(ids.get("pickup_ts")),
        accepted_at=_epoch(ids.get("accepted_ts")), rider_picked_up_at=_epoch(ids.get("picked_up_ts")),
    )


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _message_id(query: CallbackQuery, stored: int | None) -> int:
    """The message the button sits on (the card or the receipt); the stored id when the callback carries no message."""
    if isinstance(query.message, Message):
        return query.message.message_id
    if stored is None:
        raise RuntimeError("the demo message to edit is unknown")
    return int(stored)


async def _send_receipt(bot, chat_id: int, view: render.DemoView, reply_to: int | None) -> int:
    """Rich first, HTML fallback (TelegramIO). TelegramIO.send swallows errors and returns None: that is a failure here."""
    mid = await _io(bot).send(chat_id, view, reply_to=reply_to)
    if mid is None:
        raise RuntimeError("the kitchen receipt could not be sent")
    return mid


async def _edit_receipt(bot, chat_id: int, message_id: int, view: render.DemoView) -> None:
    """Edit the receipt copy (rich first, HTML fallback). An edit is cosmetic, so a failure is logged, not raised."""
    outcome = await _io(bot).edit(SimpleNamespace(tcid=chat_id, message_id=int(message_id)), view)
    if outcome != "edited":
        logger.warning(f"telegram[rest_admin]: demo receipt edit did not go through ({outcome})")


# ---- the adapter ---------------------------------------------------------------------------------------------------
class RestaurantAdapter:
    log_name = LOG
    router_name = "rest_admin_demo"
    created_by = CREATED_BY
    definition_path = DEMO_FILE
    validate = staticmethod(validate_demo)
    wording = WORDING
    typed = None  # no typed input: the restaurant flow has none

    async def gate(self, tuid: int) -> engine.Gate:
        prof = await admin_links.profile(tuid)
        if not prof.is_admin:
            return engine.Gate(refusal=OPS_ONLY if prof.is_ops_only or prof.result == "not_on_roster" else NOT_LINKED)
        out = await guard.awaiting_order(tuid)  # an error is raised: the engine fails closed
        if out.result == "awaiting":
            return engine.Gate(refusal=AWAITING)
        if out.result == "not_linked":
            return engine.Gate(refusal=NOT_LINKED)
        return engine.Gate(name=prof.t_first_name)

    async def live_refusal(self, run: runs.ActiveRun, tap: DemoTap) -> engine.Refusal | None:
        # The guard needs the Telegram user id, which this hook does not get: on_tap runs it first at every tap instead.
        return None

    def intro(self, defn: dict, run_id: int, name: str | None) -> Bubble:
        return render.intro(_ctx(defn, name, None), run_id)

    async def on_tap(self, defn: dict, run: runs.ActiveRun, tap: DemoTap, query: CallbackQuery) -> engine.Move | engine.Popup:
        uid = query.from_user.id
        out = await guard.awaiting_order(uid)  # an error is raised: the engine answers "Sorry, something went wrong"
        if out.result != "none":  # a real order is waiting (or the admin is no longer linked): real work always wins
            await runs.abandon(run.run_id, uid, "live_order" if out.result == "awaiting" else "unlinked")
            return engine.Popup(AWAITING_TAP if out.result == "awaiting" else NOT_LINKED, alert=True)
        key = (tap.s, tap.a)
        if key == ("intro", "start"):
            return _start(defn, run, query)
        if key == ("order", "accept"):
            return _accept(defn, run, query)
        if key == ("order", "decline"):
            return engine.Popup(render.decline_popup(defn), alert=True) if run.step == "order" else engine.Popup()
        if tap.s == "pickup" and tap.a in {f"p{m}": m for m in builders.pickup_minutes()}:
            return _pickup(defn, run, query, int(tap.a[1:]))
        if key == ("finding", "next"):
            return _receipt(defn, run, query)
        if key == ("receipt", "next"):
            return _picked_up(defn, run, query)
        if key == ("pickedup", "next"):
            return _delivered(defn, run, query)
        if tap.a == "st" and tap.s in ("receipt", "pickedup") and run.step == tap.s:
            return engine.Popup(render.status_popup(defn))
        return engine.Popup()

    def option_reply(self, defn: dict, run_id: int, name: str | None, opt: str) -> Bubble | None:
        return render.option_reply(_ctx(defn, name, None), run_id, opt)

    def ops_alert(self, name: str, masked_ref: str, run_no: int | None) -> str:
        return OPS_ALERT.format(name=name, ref=masked_ref, run_no=run_no)


# ---- transitions -----------------------------------------------------------------------------------------------------
def _start(defn: dict, run: runs.ActiveRun, query: CallbackQuery) -> engine.Move:
    ordered = _now()  # whole seconds: the stored ordered_ts rebuilds exactly this moment
    ctx = render.Ctx(defn, run.name or "", run.ref, ordered)
    bot, chat_id = query.bot, engine.chat_id(query)

    async def act() -> dict:
        await engine.close_button(query, "Read the practice order below.", LOG)
        bubble = render.order_card(ctx, run.run_id, "order")
        return {"order": await engine.send(bot, chat_id, bubble.text, bubble.markup)}

    return engine.Move("intro", "order", act, "order card", ids={"ordered_ts": int(ordered.timestamp())})


def _accept(defn: dict, run: runs.ActiveRun, query: CallbackQuery) -> engine.Move:
    ctx = _ctx(defn, run.name, run.ref, run.message_ids)
    accepted = _now()
    bot, chat_id = query.bot, engine.chat_id(query)

    async def act() -> dict:
        bubble = render.order_card(ctx, run.run_id, "pickup")
        await engine.edit(bot, chat_id, _message_id(query, run.message_ids.get("order")), bubble.text, bubble.markup, LOG)
        return {}

    return engine.Move("order", "pickup", act, "pickup choice", ids={"accepted_ts": int(accepted.timestamp())},
                       toast=builders.tap_toast("acc"))


def _pickup(defn: dict, run: runs.ActiveRun, query: CallbackQuery, minutes: int) -> engine.Move:
    ctx = _ctx(defn, run.name, run.ref, run.message_ids)
    at = ctx.ordered + timedelta(minutes=minutes)  # the same time the real button showed
    ctx = replace(ctx, pickup=at)
    bot, chat_id = query.bot, engine.chat_id(query)

    async def act() -> dict:
        bubble = render.order_card(ctx, run.run_id, "finding")
        await engine.edit(bot, chat_id, _message_id(query, run.message_ids.get("order")), bubble.text, bubble.markup, LOG)
        return {}

    return engine.Move("pickup", "finding", act, "finding card", ids={"pickup_ts": int(at.timestamp())},
                       toast=builders.tap_toast("pk", at))


def _receipt(defn: dict, run: runs.ActiveRun, query: CallbackQuery) -> engine.Move:
    ctx = _ctx(defn, run.name, run.ref, run.message_ids)
    bot, chat_id = query.bot, engine.chat_id(query)
    card_mid = _message_id(query, run.message_ids.get("order"))

    async def act() -> dict:
        view = render.receipt(ctx, run.run_id, "open")
        mid = await _send_receipt(bot, chat_id, view, card_mid)  # a reply to the card
        await engine.close_button(query, "Read the kitchen receipt below and follow its instructions.", LOG)
        return {"receipt": mid}

    return engine.Move("finding", "receipt", act, "kitchen receipt")


def _picked_up(defn: dict, run: runs.ActiveRun, query: CallbackQuery) -> engine.Move:
    ctx = _ctx(defn, run.name, run.ref, run.message_ids)
    now = _now()
    picked_up = max(now, ctx.pickup or now)  # the compressed demo never collects before the chosen pickup time
    ctx = replace(ctx, rider_picked_up_at=picked_up)
    bot, chat_id = query.bot, engine.chat_id(query)

    async def act() -> dict:
        view = render.receipt(ctx, run.run_id, "picked_up")
        await _edit_receipt(bot, chat_id, _message_id(query, run.message_ids.get("receipt")), view)
        return {}

    return engine.Move("receipt", "pickedup", act, "picked-up receipt", ids={"picked_up_ts": int(picked_up.timestamp())})


def _delivered(defn: dict, run: runs.ActiveRun, query: CallbackQuery) -> engine.Move:
    ctx = replace(_ctx(defn, run.name, run.ref, run.message_ids), now=_now())
    bot, chat_id = query.bot, engine.chat_id(query)
    receipt_mid = _message_id(query, run.message_ids.get("receipt"))

    async def act() -> dict:
        notice = render.delivered(ctx)
        notice_mid = await engine.send(bot, chat_id, notice.text, notice.markup, reply_to=receipt_mid)
        await _edit_receipt(bot, chat_id, receipt_mid, render.receipt(ctx, run.run_id, "done"))  # also takes Next away
        q = render.question(ctx, run.run_id)
        return {"notice": notice_mid, "question": await engine.send(bot, chat_id, q.text, q.markup)}

    return engine.Move("pickedup", "question", act, "delivered notice and question")


def build_demo_router() -> Router:
    """A NEW Router each call. Mounted by channels/telegram/rest_admin/router.py BEFORE the text fallback router."""
    return engine.build_router(RestaurantAdapter())
