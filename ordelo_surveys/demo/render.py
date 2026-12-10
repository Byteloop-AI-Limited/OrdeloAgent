"""
Guided demo bubbles: pure builders, no I/O, no database, no bot, no config (so `--dry-run` works with no secrets).
    . Every builder returns the Telegram HTML text (and, where there is one, the InlineKeyboardMarkup) for one bubble.
    . A dummy bubble is: demo banner (JSON, italic "🧪 DEMO · Step n/5 · ...") + "\\n" + DIVIDER + "\\n" + the REAL body.
    . The offer card body comes from the real ordelo.rider_messaging.offers.job_offer and is formatted exactly like
      TelegramRiderMessenger.offer_job (notice via ordelo.offer_reminders.reminder_notice). The job card comes from the real
      ordelo.rider_messaging.job_card.job_card_view (assigned / picked_up / delivered), formatted like
      TelegramRiderMessenger.job_card / update_job_card. The accepted-offer edit is the real CLOSED_TEXT["accepted"].
    . Keyboards copy the real titles and row layout (rider_offer_kb, view.rows) but carry DemoTap (dm1) callbacks.
    . The heads-up and pickup-reminder texts live in the JSON (a drift test compares them with ordelo/agent_app_handlers.py and
      ordelo/agents/rider_agent.py). The code-accepted replies are LLM-written in the real bot, so they are JSON text too.
    . ordelo.offer_reminders imports config (AWS secrets), so this module never imports it: offer() takes the notice function
      (default: a one-line local copy, used by --dry-run) and the router passes the real ordelo.offer_reminders.reminder_notice.
      A test keeps the copy identical to the real one.
  Classes/Functions:
    . Bubble, Ctx, StoryItem, DIVIDER
    . reminder_notice (copy), pickup_at, intro, offer, offer_accepted, card, heads_up, pickup_reminder, dropoff_prompt, success, wrong_code
    . question, option_reply, tap_text, storyboard
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any, Callable, NamedTuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from channels.telegram.callbacks import DemoTap
from channels.telegram.keyboards import rider_offer_kb
from ordelo.rider_messaging.formatting import wa_to_html
from ordelo.rider_messaging.job_card import JobCardDetails, job_card_view
from ordelo.rider_messaging.offers import job_offer
from ordelo.rider_messaging.telegram import CLOSED_TEXT
from utils_common.tz_utils import fmt_uk_time

from .definition import PLACEHOLDER_RE

DIVIDER = "──────────"
OFFER_KEYS = ("accept", "decline")  # positions of rider_offer_kb's two buttons


class Bubble(NamedTuple):
    text: str
    markup: InlineKeyboardMarkup | None = None


@dataclass(frozen=True)
class Ctx:
    """What a bubble needs besides the JSON: the rider's name and the demo job's pickup time (an aware datetime)."""

    defn: dict
    rider_name: str
    pickup: datetime

    @property
    def dummy(self) -> dict:
        return self.defn["dummy"]


def pickup_at(defn: dict, now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)) + timedelta(minutes=int(defn["dummy"]["pickup_in_minutes"]))


def _step(defn: dict, sid: str) -> dict:
    return next(s for s in defn["steps"] if s["id"] == sid)


def fill(ctx: Ctx, text: str) -> str:
    """Replace {placeholders} (dummy keys, rider_name, pickup_time, minutes). Values are HTML-escaped."""
    values = {k: escape(str(v), quote=False) for k, v in ctx.dummy.items()}
    values.update(
        rider_name=escape(ctx.rider_name or "", quote=False),
        pickup_time=fmt_uk_time(ctx.pickup),
        minutes=escape(str(ctx.dummy["reminder_minutes"]), quote=False),
    )
    return PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text)


def _dummy(ctx: Ctx, banner: str, body: str) -> str:
    return f"{fill(ctx, banner)}\n{DIVIDER}\n{body}"


def reminder_notice(n: int, of: int) -> str:
    """A copy of ordelo.offer_reminders.reminder_notice (that module imports config, which a dry run must not need).
    The router passes the REAL function to offer(); tests keep this copy identical to it."""
    return f"⏰ Still open · reminder {n} of {of}"


def _row(ctx: Ctx) -> dict[str, Any]:
    d = ctx.dummy
    return {
        "pickup_time": ctx.pickup, "distance": d["distance"], "rider_payout": d["rider_payout"], "rest_name": d["rest_name"],
        "rest_address": d["rest_address"], "customer_name": d["customer_name"], "customer_address": d["customer_address"],
        "order_number": d["order_number"], "vehicle_type": d["vehicle_type"],
    }


def _tap(run_id: int, step: str, action: str) -> str:
    return DemoTap(r=run_id, s=step, a=action).pack()


# ---- step 0: intro -------------------------------------------------------------------------------------------------
def intro(ctx: Ctx, run_id: int) -> Bubble:
    step = _step(ctx.defn, "intro")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=b["label"], callback_data=_tap(run_id, "intro", b["key"]))]
                         for b in step["buttons"]]
    )
    return Bubble(_dummy(ctx, step["banner"], fill(ctx, step["text"])), kb)


# ---- step 1: offer -------------------------------------------------------------------------------------------------
def offer(ctx: Ctx, run_id: int, notice_fn: Callable[[int, int], str] = reminder_notice) -> Bubble:
    step = _step(ctx.defn, "offer")
    n, of = step["show"]["notice"]
    o = job_offer(_row(ctx), run_id)
    body = f"<b>{escape(o.header, quote=False)}</b>\n{wa_to_html(o.text.strip())}"  # = TelegramRiderMessenger.offer_job
    body = f"<i>{escape(notice_fn(n, of), quote=False)}</i>\n{body}"
    real = rider_offer_kb(run_id)
    # The real keyboard is one row of two buttons; keep its layout, switch its callbacks to dm1.
    flat = iter(OFFER_KEYS)
    rows = [[InlineKeyboardButton(text=b.text, callback_data=_tap(run_id, "offer", next(flat))) for b in row]
            for row in real.inline_keyboard]
    return Bubble(_dummy(ctx, step["banner"], body), InlineKeyboardMarkup(inline_keyboard=rows))


def offer_accepted(ctx: Ctx) -> str:
    """The offer message after Accept: banner + the real CLOSED_TEXT['accepted'] (what offer_closed(..., 'accepted') sends)."""
    body = CLOSED_TEXT["accepted"].format(order=escape(ctx.dummy["order_number"], quote=False))
    return _dummy(ctx, _step(ctx.defn, "offer")["banner"], body)


# ---- step 2: job card ----------------------------------------------------------------------------------------------
_PHASES = {"assigned": "assigned", "picked_up": "pickedup", "delivered": "completed"}


def card(ctx: Ctx, run_id: int, phase: str = "assigned", now: datetime | None = None) -> Bubble:
    now = now or datetime.now(timezone.utc)
    d = ctx.dummy
    view = job_card_view(
        JobCardDetails(
            dispatch_id=run_id, order_number=d["order_number"], dispatch_status=_PHASES[phase],
            status_at=now if phase == "picked_up" else None, pickup_time=ctx.pickup, rest_name=d["rest_name"],
            rest_address=d["rest_address"], rider_payout=d["rider_payout"], distance=d["distance"], rider_name=ctx.rider_name,
        ),
        phase,  # type: ignore[arg-type]
        now=now,
    )
    body = f"<b>{escape(view.header, quote=False)}</b>\n{wa_to_html(view.text.strip())}"  # = TelegramRiderMessenger._card_body
    rows = [[InlineKeyboardButton(text=b.title, callback_data=_tap(run_id, "card", b.action)) for b in row] for row in view.rows]
    return Bubble(_dummy(ctx, _step(ctx.defn, "card")["banner"], body), InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)


def heads_up(ctx: Ctx) -> str:
    t = _step(ctx.defn, "card")["then"][0]
    return _dummy(ctx, t["banner"], fill(ctx, t["text"]))


# ---- step 3: pickup, step 4: drop-off ------------------------------------------------------------------------------
def pickup_reminder(ctx: Ctx) -> str:
    step = _step(ctx.defn, "pickup")
    return _dummy(ctx, step["banner"], fill(ctx, step["show"]["text"])) + _action(ctx, step)


def dropoff_prompt(ctx: Ctx) -> str:
    step = _step(ctx.defn, "dropoff")
    return _dummy(ctx, step["banner"], fill(ctx, step["show"]["text"])) + _action(ctx, step)


def _action(ctx: Ctx, step: dict) -> str:
    """The bold 'type the code' line, last in the bubble below a second divider, so it is the thing the rider reads last."""
    return f"\n{DIVIDER}\n{fill(ctx, step['action'])}"


def success(ctx: Ctx, step_id: str) -> str:
    ok = _step(ctx.defn, step_id)["on_success"]
    return _dummy(ctx, ok["banner"], fill(ctx, ok["text"]))


def wrong_code(ctx: Ctx, step_id: str) -> str:
    return fill(ctx, _step(ctx.defn, step_id)["on_wrong"])


def tap_text(defn: dict, step_id: str, action: str) -> str | None:
    """The pop-up for a button that does nothing in the demo (offer 'decline', card 'pk' 'dr' 'cc' 'cx')."""
    return (_step(defn, step_id).get("taps") or {}).get(action)


# ---- step 5: question ----------------------------------------------------------------------------------------------
def question(ctx: Ctx, run_id: int) -> Bubble:
    q = ctx.defn["question"]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=o["label"], callback_data=_tap(run_id, "question", o["key"]))]
                         for o in q["options"]]
    )
    return Bubble(_dummy(ctx, q["banner"], fill(ctx, q["text"])), kb)


def option_reply(ctx: Ctx, run_id: int, key: str) -> Bubble | None:
    """The reply to a recorded answer; an option with replay_button also gets the 🔁 button. None if the key is unknown."""
    o = next((o for o in ctx.defn["question"]["options"] if o["key"] == key), None)
    if o is None:
        return None
    kb = None
    if o.get("replay_button"):
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=o["replay_button"],
                                                                         callback_data=_tap(run_id, "question", "replay"))]])
    return Bubble(fill(ctx, o["reply"]), kb)


# ---- the whole storyboard (dry run, tests) -------------------------------------------------------------------------
@dataclass(frozen=True)
class StoryItem:
    label: str
    text: str
    markup: InlineKeyboardMarkup | None = None


def storyboard(defn: dict, rider_name: str = "Alex", now: datetime | None = None, run_id: int = 1) -> list[StoryItem]:
    now = now or datetime.now(timezone.utc)
    ctx = Ctx(defn, rider_name, pickup_at(defn, now))
    items = [StoryItem("Step 0 · /demo: intro bubble", *intro(ctx, run_id))]
    items.append(StoryItem("Step 1 · after Start: job offer", *offer(ctx, run_id)))
    items.append(StoryItem("Step 1 · Decline pop-up (alert only)", tap_text(defn, "offer", "decline") or ""))
    items.append(StoryItem("Step 1 · after Accept: the offer is edited to", offer_accepted(ctx)))
    items.append(StoryItem("Step 2 · job card", *card(ctx, run_id, "assigned", now)))
    items.append(StoryItem("Step 2 · heads-up (reply to the job card)", heads_up(ctx)))
    for a in ("pk", "dr", "cc", "cx"):
        items.append(StoryItem(f"Step 2 · card button {a} pop-up (alert only)", tap_text(defn, "card", a) or ""))
    items.append(StoryItem(f"Step 3 · after {_step(defn, 'card')['advance']['wait_s']} s: pickup reminder (reply to the job card)",
                           pickup_reminder(ctx)))
    items.append(StoryItem("Step 3 · wrong restaurant code", wrong_code(ctx, "pickup")))
    items.append(StoryItem("Step 3 · right restaurant code (👍 reaction on the rider's message, then)", success(ctx, "pickup")))
    items.append(StoryItem("Step 3 · the job card is edited to", *card(ctx, run_id, "picked_up", now)))
    items.append(StoryItem("Step 4 · drop-off prompt", dropoff_prompt(ctx)))
    items.append(StoryItem("Step 4 · wrong customer code", wrong_code(ctx, "dropoff")))
    items.append(StoryItem("Step 4 · right customer code (👍 reaction, then)", success(ctx, "dropoff")))
    items.append(StoryItem("Step 4 · the job card is edited to", *card(ctx, run_id, "delivered", now)))
    items.append(StoryItem("Step 5 · question", *question(ctx, run_id)))
    for o in defn["question"]["options"]:
        r = option_reply(ctx, run_id, o["key"])
        extra = " + ops alert to the Byteloop team" if o.get("alert_ops") else ""
        items.append(StoryItem(f"Step 5 · after '{o['label']}' (the question gets '✅ You chose: ...'){extra}", *(r or Bubble(""))))
    return items
