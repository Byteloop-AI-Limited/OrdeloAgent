"""
Restaurant guided demo bubbles: pure builders, no I/O, no database, no bot, and no config at import (so `--dry-run` works from a
bare shell: the real models come through ordelo_surveys/demo/restaurant/builders.py, which has an offline import shim).
    . A dummy bubble shows the real body, a divider, italic demo help and the next action.
    . The order card body is the real Card.view(Viewer(phone)) text (new order, "You accepted - choose a pickup time", the
      pickup-set hold text). The kitchen receipt is the real Receipt.view(Viewer(phone)): HTML text (the fallback) and the rich
      message (sent first). Only the Delivered notice is a copy (DELIVERED_TEMPLATE), pinned to restaurant_notifier.py by a test.
    . OrderAction -> DemoTap: the real views carry 'ord:' callbacks (OrderCards.tap / Receipts.tap would act on a real order
      number). Every button is rewritten to a dm1 DemoTap here and nothing else leaves this module: acc->accept, dec->decline,
      pk+m->p<m>, st->st (the receipt's manual status refresh); rdy / adj / col (Ready, +10, +20, Collected) are DROPPED. Disabled progress
      buttons (no callback) are kept. A callback that is not an OrderAction raises, so a change in the real builders is loud.
    . Rich form: a divider, italic help and the action follow the receipt. A rich [Next ▶] button block is appended, buttons
      are rewritten as above, recursively (the progress fold-out is an InputRichBlockDetails holding button blocks).
    . Dummy times: 'Ordered' is the moment of Start (ordered_ts in the run); the three pickup buttons are the real PICKUP_MINUTES
      after it; the chosen one is pickup_ts. Acceptance and the simulated pickup handover carry their own event times so the
      receipt timeline matches a real order. The admin's phone (from the run) is used for Viewer and Actor and never appears in text.
    . Bubble, DIVIDER and the placeholder/question helpers live in ordelo_surveys/demo/common.py (shared with every bot's demo).
  Classes/Functions:
    . Ctx, DemoView, StoryItem (Bubble and DIVIDER are re-exported from common)
    . DELIVERED_TEMPLATE, delivered_notice, html_to_rich, rich_summary
    . fill, intro, order_card, receipt, delivered, receipt_done_note, question, option_reply, decline_popup, status_popup
    . storyboard, dry_run_header
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape, unescape
from typing import Any

from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputRichBlockButtons, InputRichBlockDetails, InputRichBlockDivider,
    InputRichBlockParagraph, InputRichBlockSectionHeading, InputRichMessage, RichMessageButton, RichTextBold, RichTextItalic,
)

from channels.telegram.callbacks import DemoTap, OrderAction
from utils_common.tz_utils import fmt_uk_time

from ..common import DIVIDER, Bubble, demo_text, option_reply_bubble, question_bubble
from ..common import fill as fill_values
from . import builders

# restaurant_notifier.py builds this inline: f"✅ Delivered — <b>{escape(notice.order_number)}</b>". A test pins the two together.
DELIVERED_TEMPLATE = "✅ Delivered — <b>{order_number}</b>"
CARD_ACTIONS = {"acc": "accept", "dec": "decline"}  # OrderAction.a -> DemoTap.a on the order card ('pk' becomes p<m>)
STEP_OF_CARD_STATUS = {"awaiting": "order", "accepted": "pickup", "pickup_set": "finding"}
STEP_OF_RECEIPT_KIND = {"open": "receipt", "picked_up": "pickedup", "done": "pickedup"}  # the banner a receipt state carries


@dataclass(frozen=True)
class Ctx:
    """What a bubble needs besides the JSON: the admin's first name, the admin's phone (Viewer and Actor, never shown), the
    moment of Start (UTC) and, once chosen, the pickup time. `now` is the 'Delivered' time of the finished receipt;
    accepted_at and rider_picked_up_at are the demo's event times for the receipt timeline."""

    defn: dict
    name: str
    phone: str | None
    ordered: datetime
    pickup: datetime | None = None
    now: datetime | None = None
    accepted_at: datetime | None = None
    rider_picked_up_at: datetime | None = None

    @property
    def dummy(self) -> dict:
        return self.defn["dummy"]


@dataclass(frozen=True)
class DemoView:
    """What TelegramIO.send / edit read from a view (duck-typed like order_cards.model.View): HTML text, keyboard, rich form."""

    text: str
    keyboard: InlineKeyboardMarkup | None = None
    terminal: bool = False
    rich: InputRichMessage | None = None


def _step(defn: dict, sid: str) -> dict:
    return next(s for s in defn["steps"] if s["id"] == sid)


def fill(ctx: Ctx, text: str) -> str:
    """Replace {placeholders} (dummy keys, admin_name, pickup_time). Values are HTML-escaped."""
    values = {k: v for k, v in ctx.dummy.items() if k != "items"}
    values.update(admin_name=ctx.name or "", pickup_time=fmt_uk_time(ctx.pickup) if ctx.pickup else "")
    return fill_values(text, values)


def _tap(run_id: int, step: str, action: str) -> str:
    return DemoTap(r=run_id, s=step, a=action).pack()


def _demo_text(ctx: Ctx, copy: dict, body: str) -> str:
    return demo_text(body, fill(ctx, copy["banner"]), fill(ctx, copy["action"]))


def _phone(ctx: Ctx) -> str:
    if not ctx.phone:
        raise RuntimeError("the demo run has no admin phone (run.ref)")
    return ctx.phone


def _next_button(ctx: Ctx, run_id: int, step_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=ctx.defn["labels"]["next"],
                                                                       callback_data=_tap(run_id, step_id, "next"))]])


# ---- step 0: intro -------------------------------------------------------------------------------------------------
def intro(ctx: Ctx, run_id: int) -> Bubble:
    step = _step(ctx.defn, "intro")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=b["label"], callback_data=_tap(run_id, "intro", b["key"]))]
                         for b in step["buttons"]]
    )
    return Bubble(_demo_text(ctx, step, fill(ctx, step["text"])), kb)


# ---- steps 1-3: the order card -------------------------------------------------------------------------------------
def _card_action(data: str, step_id: str) -> str:
    """The demo action for one real card button: acc/dec on the order step, pk on the pickup step; anything else is a bug."""
    act = OrderAction.unpack(data)
    if step_id == "order" and act.a in CARD_ACTIONS:
        return CARD_ACTIONS[act.a]
    if step_id == "pickup" and act.a == "pk":
        return f"p{act.m}"
    raise RuntimeError(f"unexpected order card button {act.a!r} at demo step {step_id}")


def order_card(ctx: Ctx, run_id: int, step_id: str) -> Bubble:
    """The order card for step order (awaiting), pickup (accepted, time buttons) or finding (pickup set, hold text, Next)."""
    status = {v: k for k, v in STEP_OF_CARD_STATUS.items()}[step_id]
    real = builders.card_view(ctx.dummy, ctx.name, _phone(ctx), ctx.ordered, status, ctx.pickup)
    step = _step(ctx.defn, step_id)
    text = _demo_text(ctx, step, real.text)
    if step_id == "finding":  # the real card has no keyboard here: the demo's own Next
        return Bubble(text, _next_button(ctx, run_id, "finding"))
    if real.keyboard is None:  # e.g. Viewer and Actor phones differ: the pickup buttons would silently vanish
        raise RuntimeError(f"the demo order card at step {step_id} has no buttons")
    rows = [[InlineKeyboardButton(text=b.text, callback_data=_tap(run_id, step_id, _card_action(b.callback_data, step_id)))
             for b in row] for row in real.keyboard.inline_keyboard]
    return Bubble(text, InlineKeyboardMarkup(inline_keyboard=rows))


# ---- steps 4-5: the kitchen receipt --------------------------------------------------------------------------------
def html_to_rich(html: str) -> Any:
    """Banner HTML (only <i> and <b>, the validator guarantees it) -> rich text: a string, a RichText object or a list."""
    root: list = []
    stack: list[tuple[str, list]] = [("", root)]
    for part in re.split(r"(</?[ib]>)", html):
        if not part:
            continue
        if part in ("<i>", "<b>"):
            stack.append((part[1], []))
        elif part in ("</i>", "</b>"):
            tag, items = stack.pop()
            node = (RichTextItalic if tag == "i" else RichTextBold)(text=items[0] if len(items) == 1 else (items or ""))
            stack[-1][1].append(node)
        else:
            stack[-1][1].append(unescape(part))
    return root[0] if len(root) == 1 else root


def _blocks(blocks: list, run_id: int, status_step: str) -> list:
    """Real receipt blocks -> demo blocks, recursively: manual-refresh 'st' becomes a DemoTap, Ready / +N / Collected are dropped,
    disabled buttons stay. Empty button rows disappear."""
    out: list = []
    for b in blocks:
        if isinstance(b, InputRichBlockButtons):
            kept = []
            for btn in b.buttons:
                if btn.callback_data is None:
                    kept.append(btn)  # a disabled progress step: no callback, nothing to translate
                elif OrderAction.unpack(btn.callback_data).a == "st":
                    kept.append(btn.model_copy(update={"callback_data": _tap(run_id, status_step, "st")}))
                # rdy / adj / col: dropped (owner decision 3: no Ready, +10 or +20 in the demo)
            if kept:
                out.append(b.model_copy(update={"buttons": kept}))
        elif isinstance(b, InputRichBlockDetails):
            out.append(b.model_copy(update={"blocks": _blocks(b.blocks, run_id, status_step)}))
        else:
            out.append(b)
    return out


def receipt(ctx: Ctx, run_id: int, kind: str) -> DemoView:
    """The kitchen receipt for kind open (step receipt, Next), picked_up (step pickedup, Next) or done (no button).

    Rich form first (the real one, translated), HTML text + keyboard as the fallback. Both carry the same help and action."""
    step_id = STEP_OF_RECEIPT_KIND[kind]
    if ctx.pickup is None:
        raise RuntimeError("the demo receipt needs the chosen pickup time")
    real = builders.receipt_view(
        ctx.dummy, ctx.name, _phone(ctx), kind, ctx.pickup,
        completed_at=ctx.now or datetime.now(timezone.utc), accepted_at=ctx.accepted_at,
        rider_picked_up_at=ctx.rider_picked_up_at if kind == "picked_up" else None,
    )
    step = _step(ctx.defn, step_id)
    copy = step["then"][0] if kind == "done" else step
    banner, action = fill(ctx, copy["banner"]), fill(ctx, copy["action"])
    keyboard = _next_button(ctx, run_id, step_id) if kind != "done" else None
    rich = None
    if real.rich is not None:
        blocks = [*_blocks(list(real.rich.blocks), run_id, step_id), InputRichBlockDivider(),
                  InputRichBlockParagraph(text=html_to_rich(banner)),
                  InputRichBlockParagraph(text=html_to_rich(f"👉 {action}"))]
        if kind != "done":
            blocks.append(InputRichBlockButtons(buttons=[RichMessageButton(
                text=ctx.defn["labels"]["next"], style="primary", callback_data=_tap(run_id, step_id, "next"))]))
        rich = InputRichMessage(blocks=blocks)
    return DemoView(demo_text(real.text, banner, action), keyboard, kind == "done", rich)


# ---- the Delivered notice (no real builder) --------------------------------------------------------------------------
def delivered_notice(order_number: str) -> str:
    """The real notice's text: restaurant_notifier.py sends f"✅ Delivered — <b>{escape(order_number)}</b>"."""
    return DELIVERED_TEMPLATE.format(order_number=escape(order_number))


def delivered(ctx: Ctx) -> Bubble:
    copy = _step(ctx.defn, "pickedup")["then"][0]
    return Bubble(_demo_text(ctx, copy, delivered_notice(ctx.dummy["order_number"])))


# ---- pop-ups ---------------------------------------------------------------------------------------------------------
def decline_popup(defn: dict) -> str:
    return _step(defn, "order")["taps"]["decline"]


def status_popup(defn: dict) -> str:
    return _step(defn, "receipt")["taps"]["st"]


# ---- recap question ----------------------------------------------------------------------------------------------------
def question(ctx: Ctx, run_id: int) -> Bubble:
    return question_bubble(ctx.defn, run_id, lambda t: fill(ctx, t))


def option_reply(ctx: Ctx, run_id: int, key: str) -> Bubble | None:
    """The reply to a recorded answer; an option with replay_button also gets the 🔁 button. None if the key is unknown."""
    return option_reply_bubble(ctx.defn, run_id, key, lambda t: fill(ctx, t))


# ---- dry run -----------------------------------------------------------------------------------------------------------
def _plain(t: Any) -> str:
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        return "".join(_plain(x) for x in t)
    return _plain(t.text)


def rich_summary(rich: InputRichMessage) -> str:
    """A readable outline of a rich message: paragraphs, headings, folded blocks, and every button as [label] (disabled marked)."""
    lines: list[str] = []

    def walk(blocks: list, depth: int) -> None:
        pad = "  " * depth
        for b in blocks:
            if isinstance(b, InputRichBlockParagraph):
                lines.extend(pad + ln for ln in _plain(b.text).split("\n"))
            elif isinstance(b, InputRichBlockSectionHeading):
                lines.append(f"{pad}# {_plain(b.text)}")
            elif isinstance(b, InputRichBlockDivider):
                lines.append(pad + DIVIDER)
            elif isinstance(b, InputRichBlockButtons):
                lines.append(pad + " ".join(
                    f"[{_plain(x.text)}{' (disabled)' if x.disabled is not None else ''}]" for x in b.buttons))
            elif isinstance(b, InputRichBlockDetails):
                lines.append(f"{pad}▸ {_plain(b.summary)} (folded)")
                walk(list(b.blocks), depth + 1)
            else:
                lines.append(f"{pad}<{type(b).__name__}>")

    walk(list(rich.blocks), 0)
    return "\n".join(lines)


@dataclass(frozen=True)
class StoryItem:
    label: str
    text: str
    markup: InlineKeyboardMarkup | None = None
    rich: InputRichMessage | None = None


def _ctx_for_story(defn: dict, name: str, now: datetime, minutes: int | None) -> Ctx:
    ordered = now.replace(microsecond=0)
    pickup = ordered + timedelta(minutes=minutes) if minutes is not None else None
    return Ctx(  # a made-up phone, never printed
        defn, name, "447700900123", ordered, pickup, ordered + timedelta(minutes=30),
        accepted_at=(ordered + timedelta(minutes=1)) if pickup else None,
        rider_picked_up_at=(pickup + timedelta(minutes=1)) if pickup else None,
    )


def storyboard(defn: dict, admin_name: str = "Alex", now: datetime | None = None, run_id: int = 1) -> list[StoryItem]:
    now = now or datetime.now(timezone.utc)
    mins = builders.pickup_minutes()
    chosen = mins[len(mins) // 2]
    start = _ctx_for_story(defn, admin_name, now, None)
    picked = _ctx_for_story(defn, admin_name, now, chosen)
    items = [StoryItem("Step 0 · /demo: intro bubble", *intro(start, run_id))]
    items.append(StoryItem("Step 1 · after Start: the new order card", *order_card(start, run_id, "order")))
    items.append(StoryItem("Step 1 · Decline pop-up (alert only; the card stays)", decline_popup(defn)))
    items.append(StoryItem("Step 2 · after Accept: the card is edited to", *order_card(start, run_id, "pickup")))
    items.append(StoryItem(f"Step 3 · after a pickup time (here +{chosen} min): the card is edited to",
                           *order_card(picked, run_id, "finding")))
    for kind, label in (("open", "Step 4 · after Next: the kitchen receipt, sent as a reply to the card"),
                        ("picked_up", "Step 5 · after Next: the receipt is edited to"),
                        ("done", "Step 5 · after the next Next, once the Delivered notice is sent: the receipt is edited to")):
        v = receipt(picked, run_id, kind)
        items.append(StoryItem(f"{label} (RICH form, sent first)", rich_summary(v.rich) if v.rich else "(no rich form)", None, v.rich))
        items.append(StoryItem(f"{label} (HTML fallback, used if Telegram rejects the rich form)", v.text, v.keyboard))
        if kind == "open":
            items.append(StoryItem("Step 4 · status refresh pop-up (Refresh status is the only 'st' button)", status_popup(defn)))
    items.append(StoryItem("Step 5 · the Delivered notice, a reply to the receipt", *delivered(picked)))
    items.append(StoryItem("Step 5 · the recap question (sent in the same tap)", *question(picked, run_id)))
    for o in defn["question"]["options"]:
        r = option_reply(picked, run_id, o["key"])
        extra = " + ops alert to the Byteloop team" if o.get("alert_ops") else ""
        items.append(StoryItem(f"Step 5 · after '{o['label']}' (the question gets '✅ You chose: ...'){extra}", *(r or Bubble(""))))
    return items


def dry_run_header(defn: dict, n_items: int) -> str:
    """The second line of the operator CLI's --dry-run output (ordelo_surveys/cli.py)."""
    d = defn["dummy"]
    return (f"Run expires {defn.get('run_ttl_minutes', 30)} min after its last step. Dummy order {d['order_number']}, restaurant code "
            f"{d['restaurant_code']}, pickup buttons from the real card ({', '.join(f'+{m}' for m in builders.pickup_minutes())} min). "
            f"Admin name below: Alex. {n_items} bubbles/pop-ups in order:")
