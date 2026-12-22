"""Render one immutable Telegram kitchen receipt as rich text plus an HTML/keyboard fallback.

  . Pure (no I/O, no aiogram calls): `Receipt.view(viewer)` is the only place receipt text or buttons are built;
    `receipt_toast` the only place action toasts are.
  . Status keys are the SQL `t_receipt_status()` keys (ordelo_datamodels/migrations/
    restaurant_ready_adjust_notices.sql section 5); the database decides them and Python only reads them:
    delivery gone | done | failed | rider_cancelled | picked_up | ready@HH:MI | open@HH:MI;
    takeaway gone | done | ready@HH:MI | open@HH:MI (HH:MI is the pickup time in Europe/London).
  . Implements the owner-approved Basic 2 layout (plans/telegram-kitchen-receipt-basic-2.md); the non-functional
    live-location link is intentionally omitted.
  . `Receipt.phase` is decided once: kitchen while food is being made, handed_over once picked up or collected.
  . `Receipt.timeline(viewer)` is the one shared progress model: done, latest, still to come, skipped Ready and
    explicit rider cancellation; the scheduled-pickup milestone counts but is hidden after handover.
  . Kitchen phase keeps start instructions, pickup time, code, rider, items, money, notes and customer facts prominent,
    with the timeline in the closed Progress disclosure.
  . Handed-over phase leads with the compact header and visible timeline, keeps the rider line under the existing
    disclosure rules, and folds pickup/code/items/money/notes/customer into one closed Order details disclosure.
  . Manual refresh is a secondary `Refresh status` action inside the active receipt disclosure; old `st` callbacks are
    still handled by code outside this model. Kitchen action buttons stay outside the timeline.
  . A `print_url` given to `view()` adds a Print link button while the kitchen has the food (PRINTABLE_KINDS); building
    and signing it is receipts/printing.py's job.
  . The rich form uses native rich blocks and text entities; the HTML fallback carries the same copy with escaping,
    expandable quotes, inline action rows and the same item truncation budget.
  . Authorization failures and vanished orders become rich-compatible one-line notices so rich copies never need a
    rich-to-plain edit.
  Classes/Functions:
    . status_kind
    . Line
    . Step
    . ReceiptFacts
    . ReceiptDestination
    . ReceiptSnapshot
    . Receipt
    . gone_view
    . receipt_toast
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from typing import Literal

from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputRichBlockButtons, InputRichBlockDetails, InputRichBlockParagraph,
    InputRichBlockSectionHeading, InputRichMessage, RichMessageButton, RichTextBold, RichTextCode, RichTextItalic,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from loguru import logger

from utils_common.order_management import kitchen_instructions
from utils_common.order_management.kitchen_instructions import KitchenInstruction
from utils_common.order_management.restaurant_actions import ActionOutcome
from utils_common.tz_utils import UK_TZ, fmt_uk_time, parse_db_iso, to_utc_aware

from ...callbacks import OrderAction
from ..order_cards.model import GONE_TEXT, NO_ACCESS, Actor, View, Viewer

OrderType = Literal["delivery", "takeaway"]
Phase = Literal["kitchen", "handed_over"]
StepState = Literal["done", "latest", "todo", "failed"]
ADJUST_STEPS: tuple[int, ...] = (10, 20)
TEXT_LIMIT = 4000        # Telegram allows 4096 characters; the rest is a safety margin for entity parsing
NOTES_LIMIT = 600
NOT_ADMIN = "You're not an admin for this restaurant any more."
TERMINAL_KINDS: frozenset[str] = frozenset({"gone", "done", "failed", "rider_cancelled"})  # nothing more will ever change
UP_TO_DATE = "Up to date"  # toast for a tap on Refresh status (and for old cards' status badge)
HANDED_OVER_KINDS: frozenset[str] = frozenset({"picked_up", "done", "failed"})  # D55: the food has left the kitchen
STEP_MARKS = {"done": "✓", "latest": "●", "todo": "○", "failed": ""}
CONNECTOR = "┊"
ORDER_DETAILS = "Order details"
REFRESH_STATUS = "Refresh status"
CONTACT_CUSTOMER = "👤 Contact customer"
PRINT = "🖨 Print"
PRINTABLE_KINDS: frozenset[str] = frozenset({"open", "ready"})


def status_kind(key: str) -> str:
    """'ready@12:50' -> 'ready'; 'done' -> 'done'."""
    return key.partition("@")[0]


@dataclass(frozen=True)
class Line:
    qty: float
    name: str
    line_total: float | None
    mods: tuple[str, ...] = ()


def _event_time(at: datetime) -> str:
    """'13:08': event times in the vertical timeline are compact London clock times."""
    return to_utc_aware(at).astimezone(UK_TZ).strftime("%H:%M")


@dataclass(frozen=True)
class Step:
    """One row of the progress flow. `label` is plain text; the HTML renderer escapes it."""

    label: str
    state: StepState
    at: datetime | None = None
    skipped: bool = False

    def body_text(self) -> str:
        """The row without its status mark: '11:02   Ada accepted', or just the label when no time was recorded."""
        if self.at is not None and not self.skipped:
            return f"{_event_time(self.at)}   {self.label}"
        return self.label

    def text(self) -> str:
        """'✓  11:02   Ada accepted' | '●  13:08   Sam picked up' | '○  Delivery pending'."""
        if self.skipped or not STEP_MARKS[self.state]:
            return self.label
        return f"{STEP_MARKS[self.state]}  {self.body_text()}"


@dataclass(frozen=True)
class ReceiptFacts:
    order_number: str
    order_type: OrderType
    rest_name: str
    rest_code: int | None
    pickup_at: datetime | None
    pickup_initial: datetime | None
    pickup_adjusted_by: Actor | None
    ready_at: datetime | None
    ready_by: Actor | None
    rider_id: str | None
    rider_name: str | None
    customer_address: str | None
    customer_phone: str | None
    items: tuple[Line, ...]
    small_order_fee: float | None
    total: float | None
    notes: str | None
    pay_at_restaurant: bool
    completed_at: datetime | None
    # Retained on the matching dispatch after completion; legacy snapshots can omit it.
    rider_picked_up_at: datetime | None = None
    # D58: who accepted, and when. Defaults keep snapshots from a database without the new keys working.
    accepted_by: Actor | None = None
    accepted_at: datetime | None = None
    accepted_auto: bool = False
    # P5: a ready takeaway can be marked Collected. Defaults to False so a database without the key shows no button.
    can_collect: bool = False
    customer_owner: str = "ordelo"
    customer_label: str | None = None
    ordelo_rider_line: bool = False
    # ADR 0026: the database decided an Ordelo-owned order with a contact is inside the reveal window. The admin is NOT
    # checked here (the snapshot is per order); t_contact_reveal checks the tapper on every tap. Defaults to False.
    can_reveal_contact: bool = False


@dataclass(frozen=True)
class ReceiptDestination:
    tcid: int
    tuid: int | None          # None = shared (group) chat
    phone: str | None
    label: str | None = None
    reply_to: int | None = None   # newest existing order-card copy in that chat, so the receipt threads under it


def _actor(d: dict | None) -> Actor | None:
    return Actor(d.get("label") or "", d.get("phone")) if d else None


def _when(v: str | None) -> datetime | None:
    return parse_db_iso(v) if v else None


@dataclass(frozen=True)
class ReceiptSnapshot:
    """What `t_receipt_snapshot` returns, parsed. The status is the key for THIS dispatch."""

    status: str
    rest_ref: str
    dispatch_id: int | None
    facts: ReceiptFacts
    destinations: tuple[ReceiptDestination, ...] = ()

    @classmethod
    def from_json(cls, data: dict | None) -> "ReceiptSnapshot | None":
        if not data:
            return None
        f = data["facts"]
        rider = f.get("rider") or {}
        owner = "restaurant" if f.get("customer_owner") == "restaurant" else "ordelo"
        customer = f.get("customer") or {}
        facts = ReceiptFacts(
            order_number=f["order_number"],
            order_type=f["order_type"],
            rest_name=f.get("rest_name") or "",
            rest_code=f.get("rest_code"),
            pickup_at=_when(f.get("pickup_at")),
            pickup_initial=_when(f.get("pickup_initial")),
            pickup_adjusted_by=_actor(f.get("pickup_adjusted_by")),
            ready_at=_when(f.get("ready_at")),
            ready_by=_actor(f.get("ready_by")),
            rider_id=rider.get("id"),
            rider_name=rider.get("name"),
            customer_address=customer.get("address") if owner == "restaurant" else None,
            customer_phone=customer.get("phone") if owner == "restaurant" else None,
            items=tuple(
                Line(i.get("qty") or 1, i.get("name") or "", i.get("line_total"), tuple(i.get("mods") or ()))
                for i in f.get("items") or ()
            ),
            small_order_fee=f.get("small_order_fee"),
            total=f.get("total"),
            # Old snapshots contain combined delivery instructions: their owner is unknown.
            notes=f.get("notes") if f.get("customer_owner") in ("restaurant", "ordelo") else None,
            pay_at_restaurant=bool(f.get("pay_at_restaurant")),
            completed_at=_when(f.get("completed_at")),
            rider_picked_up_at=_when(f.get("rider_picked_up_at")),
            accepted_by=_actor(f.get("accepted_by")),
            accepted_at=_when(f.get("accepted_at")),
            accepted_auto=bool(f.get("accepted_auto")),
            can_collect=bool(f.get("can_collect")),
            customer_owner=owner,
            customer_label=f.get("customer_label"),
            ordelo_rider_line=bool(f.get("ordelo_rider_line")),
            can_reveal_contact=f.get("customer_owner") == "ordelo" and f.get("can_reveal_contact") is True,
        )
        return cls(
            status=data["status"] or "gone",
            rest_ref=data.get("rest_ref") or "",
            dispatch_id=data.get("dispatch_id"),
            facts=facts,
            destinations=tuple(
                ReceiptDestination(d["tcid"], d.get("tuid"), d.get("phone"), d.get("label"), d.get("reply_to"))
                for d in data.get("destinations") or ()
            ),
        )


def _money(v: float | None) -> str:
    return f"£{float(v):.2f}" if v is not None else "—"


def _qty(q: float) -> str:
    return str(int(q)) if float(q).is_integer() else f"{q:g}"


@dataclass(frozen=True)
class Receipt:
    status: str
    facts: ReceiptFacts

    @classmethod
    def from_snapshot(cls, snap: ReceiptSnapshot) -> "Receipt":
        return cls(snap.status, snap.facts)

    @property
    def kind(self) -> str:
        return status_kind(self.status)

    # ---- pieces -------------------------------------------------------------------------
    def _who_plain(self, actor: Actor | None, viewer: Viewer) -> str:
        if actor is None:
            return "an admin"
        if not viewer.shared and viewer.phone is not None and actor.phone == viewer.phone:
            return "You"
        return actor.label or "an admin"

    def _who(self, actor: Actor | None, viewer: Viewer) -> str:
        return escape(self._who_plain(actor, viewer))

    def _status_line_plain(self, viewer: Viewer) -> str | None:
        f = self.facts
        match self.kind:
            case "ready":
                # The database knows who marked it ready, not whether the message to the rider / customer got through
                # (the tapper is told that in the toast), so this line claims only what is recorded.
                by = f" by {self._who_plain(f.ready_by, viewer)}" if f.ready_by else ""
                return f"✅ Marked ready{by}"
            case "picked_up":
                return "🛵 Picked up by the rider"
            case "done":
                if f.order_type == "takeaway":
                    return "✅ Collected"
                at = f" {fmt_uk_time(f.completed_at)}" if f.completed_at else ""
                return f"✅ Delivered{at}"
            case "failed":
                return "⚠️ Delivery not completed"
            case "rider_cancelled":
                return "⚠️ This rider is no longer on the job"
            case _:
                return None

    def _status_line(self, viewer: Viewer) -> str | None:
        if self.kind == "ready" and self.facts.ready_by:
            return f"✅ Marked ready by {self._who(self.facts.ready_by, viewer)}"
        return self._status_line_plain(viewer)

    def _moved(self, viewer: Viewer, who) -> str:
        """' (moved +10 by Ada)' when the pickup was moved from the original time, else ''. `who` names the actor."""
        f = self.facts
        if f.pickup_at is None or f.pickup_initial is None or f.pickup_initial == f.pickup_at:
            return ""
        mins = round((f.pickup_at - f.pickup_initial).total_seconds() / 60)
        by = f" by {who(f.pickup_adjusted_by, viewer)}" if f.pickup_adjusted_by else ""
        return f" (moved {mins:+d}{by})"

    def _pickup_line(self, viewer: Viewer) -> str:
        f = self.facts
        if f.pickup_at is None:
            return "⏰ Pickup: —"
        return f"⏰ Pickup: <b>{fmt_uk_time(f.pickup_at)}</b>{self._moved(viewer, self._who)}"

    def _item_block(self, i: Line) -> str:
        lines = [f"• {_qty(i.qty)} × {escape(i.name)} — {_money(i.line_total)}"]
        lines += [f"   ↳ {escape(m)}" for m in i.mods]
        return "\n".join(lines)

    def _start(self) -> KitchenInstruction | None:
        """The start signal leads only while open; it goes away after Ready."""
        if self.kind != "open":
            return None
        return kitchen_instructions.start(self.facts.order_type, self.facts.pickup_at)

    def _schedule_label(self, viewer: Viewer, who) -> str:
        """'Pickup scheduled for 1:00 PM (moved +10 by Ada)' without the order-type prefix."""
        f = self.facts
        action = "Pickup" if f.order_type == "delivery" else "Collection"
        if f.pickup_at is None:
            return f"{action} time —"
        return f"{action} scheduled for {fmt_uk_time(f.pickup_at)}{self._moved(viewer, who)}"

    def _schedule_line_html(self, viewer: Viewer) -> str:
        kind = "Delivery" if self.facts.order_type == "delivery" else "Takeaway"
        return f"{kind} · {self._schedule_label(viewer, self._who)}"

    def _schedule_line_plain(self, viewer: Viewer) -> str:
        kind = "Delivery" if self.facts.order_type == "delivery" else "Takeaway"
        return f"{kind} · {self._schedule_label(viewer, self._who_plain)}"

    def _title_lines(self, viewer: Viewer) -> list[str]:
        f = self.facts
        lines = [
            f"<b>Kitchen receipt</b>  /  <code>{escape(f.order_number)}</code>",
            self._schedule_line_html(viewer),
        ]
        if (go := self._start()) is not None:
            lines = [f"<b>{escape(go.headline)}</b>", escape(go.detail), ""] + lines
        if self.phase == "kitchen" and (status := self._status_line(viewer)):
            lines.append(status)
        return lines

    def _code_line(self) -> str:
        code = self.facts.rest_code
        return f"🔑 Restaurant code: <b>{code if code is not None else '—'}</b>"

    def _rider_line(self) -> str | None:
        f = self.facts
        if f.order_type != "delivery" or not (f.rider_name or f.rider_id):
            return None
        who = escape(f.rider_name or f.rider_id or "")
        return f"🛵 Rider: {who}" + (f" — {escape(f.rider_id)}" if f.rider_name and f.rider_id else "")

    def _head(self, viewer: Viewer) -> str:
        """Kitchen phase: title, number, status, code, pickup, rider."""
        lines = self._title_lines(viewer) + [self._code_line(), self._pickup_line(viewer)]
        if rider := self._rider_line():
            lines.append(rider)
        return "\n".join(lines)

    @staticmethod
    def _flow_html(steps: tuple["Step", ...]) -> str:
        """The vertical timeline as Telegram HTML: connectors, bold latest/failure, italic skipped Ready."""
        rows: list[str] = []
        for i, step in enumerate(steps):
            if i and not step.skipped and not steps[i - 1].skipped:
                rows.append(CONNECTOR)
            if step.skipped:
                text = f"{CONNECTOR}  <i>{escape(step.text())}</i>"
            elif step.state == "latest":
                text = f"{STEP_MARKS[step.state]}  <b>{escape(step.body_text())}</b>"
            elif step.state == "failed":
                text = f"<b>{escape(step.text())}</b>"
            else:
                text = escape(step.text())
            rows.append(text)
        return "\n".join(rows)

    @staticmethod
    def _flow_rich_parts(steps: tuple["Step", ...]) -> list:
        """The same vertical timeline as rich text, with entities instead of HTML tags."""
        parts: list = []
        for i, step in enumerate(steps):
            if i:
                parts.append("\n")
                if not step.skipped and not steps[i - 1].skipped:
                    parts.append(f"{CONNECTOR}\n")
            if step.skipped:
                parts.append(f"{CONNECTOR}  ")
                parts.append(RichTextItalic(text=step.text()))
            elif step.state == "latest":
                parts.append(f"{STEP_MARKS[step.state]}  ")
                parts.append(RichTextBold(text=step.body_text()))
            elif step.state == "failed":
                parts.append(RichTextBold(text=step.text()))
            else:
                parts.append(step.text())
        return parts

    @classmethod
    def _flow_paragraph(cls, steps: tuple["Step", ...]) -> InputRichBlockParagraph:
        return InputRichBlockParagraph(text=cls._flow_rich_parts(steps))

    def _order_details_summary(self) -> str:
        quantities = [i.qty for i in self.facts.items]
        if quantities and all(float(q).is_integer() and q > 0 for q in quantities):
            total = int(sum(quantities))
            return f"{ORDER_DETAILS} · {total} {'item' if total == 1 else 'items'}"
        return ORDER_DETAILS

    def _tail(self) -> str:
        f = self.facts
        parts: list[str] = []
        money = []
        if f.small_order_fee:
            money.append(f"Small order fee: {_money(f.small_order_fee)}")
        money.append(f"<b>Total: {_money(f.total)}</b>")
        parts.append("\n".join(money))
        if f.pay_at_restaurant:
            parts.append(f"💷 <b>Pay at restaurant — collect {_money(f.total)}</b>")
        if f.notes and f.notes.strip():
            note = f.notes.strip()
            note = note[:NOTES_LIMIT] + "…" if len(note) > NOTES_LIMIT else note
            parts.append(f"📝 <b>Notes</b>\n<i>{escape(note)}</i>")
        if f.customer_owner == "restaurant":
            if f.order_type == "delivery" and (f.customer_address or f.customer_phone):
                bits = [escape(b) for b in (f.customer_address, f.customer_phone) if b]
                parts.append("🏠 Customer: " + " — ".join(bits))
        else:
            if f.customer_label:
                parts.append("🏠 Customer: " + escape(f.customer_label))
            if f.ordelo_rider_line and f.order_type == "delivery":
                parts.append("🛵 Delivered by Ordelo rider")
        return "\n\n".join(parts)

    def _fit(self, viewer: Viewer) -> tuple[str, int]:
        """The HTML text, and how many items it shows. The rich form shows the same items."""
        tail = self._tail()
        blocks = [self._item_block(i) for i in self.facts.items]
        steps = self.timeline(viewer)
        handed_over = self.phase == "handed_over"
        if handed_over:
            rider = self._rider_line()
            top = "\n".join(self._title_lines(viewer)) + "\n\n" + self._flow_html(steps) + (f"\n{rider}" if rider else "")
            folded = f"{self._pickup_line(viewer)}\n{self._code_line()}"
        else:
            head = self._head(viewer)
            progress = (
                f"<blockquote expandable><b>{escape(self._progress_summary(steps))}</b>\n{self._flow_html(steps)}</blockquote>"
                if steps else ""
            )

        def build(n: int) -> str:
            shown = blocks[:n]
            if n < len(blocks):
                shown.append(f"… and {len(blocks) - n} more items (see WhatsApp/printer)")
            items = "<b>Items</b>\n" + ("\n".join(shown) if shown else "—")
            if handed_over:  # the order folded into one expandable quote (a blockquote cannot nest)
                summary = escape(self._order_details_summary())
                return f"{top}\n\n<blockquote expandable><b>{summary}</b>\n{folded}\n\n{items}\n\n{tail}</blockquote>"
            return "\n\n".join(p for p in (head, progress, items, tail) if p)

        for n in range(len(blocks), -1, -1):
            text = build(n)
            if len(text) <= TEXT_LIMIT:
                return text, n
        return text, 0  # even without items too long (cannot happen: notes are capped); sent as is

    def _compose(self, viewer: Viewer) -> str:
        return self._fit(viewer)[0]

    def _order_action_rows(self) -> list[list[tuple[str, OrderAction]]]:
        """The kitchen action buttons as rows of (label, action); refresh is kept separate from these actions."""
        f = self.facts
        t = "d" if f.order_type == "delivery" else "t"
        base = f.pickup_initial or f.pickup_at
        rows: list[list[tuple[str, OrderAction]]] = []
        if self.kind == "open":
            label = "🍳 Ready – notify rider" if f.order_type == "delivery" else "🍳 Ready for collection"
            rows.append([(label, OrderAction(o=f.order_number, t=t, a="rdy"))])
        if f.order_type == "takeaway" and self.kind == "ready" and f.can_collect:
            rows.append([("📦 Collected", OrderAction(o=f.order_number, t=t, a="col"))])
        if f.order_type == "delivery" and self.kind in ("open", "ready") and base is not None:
            rows.append([
                (f"{fmt_uk_time(base + timedelta(minutes=m))} (+{m})", OrderAction(o=f.order_number, t=t, a="adj", m=m))
                for m in ADJUST_STEPS
            ])
        if f.can_reveal_contact:  # ADR 0026: also after handover, until the database closes the window
            rows.append([(CONTACT_CUSTOMER, OrderAction(o=f.order_number, t=t, a="cc"))])
        return rows

    def _refresh_action(self) -> OrderAction | None:
        if self.kind in TERMINAL_KINDS:
            return None
        f = self.facts
        return OrderAction(o=f.order_number, t="d" if f.order_type == "delivery" else "t", a="st")

    def _keyboard(self, print_url: str | None) -> InlineKeyboardMarkup | None:
        """Kitchen actions first, then Print, with manual refresh last and visually secondary."""
        kb = InlineKeyboardBuilder()
        try:
            for row in self._order_action_rows():
                kb.row(*(InlineKeyboardButton(text=label, callback_data=action.pack()) for label, action in row))
            if print_url:
                kb.row(InlineKeyboardButton(text=PRINT, url=print_url))
            if (refresh := self._refresh_action()) is not None:
                kb.row(InlineKeyboardButton(text=REFRESH_STATUS, callback_data=refresh.pack()))
        except ValueError:  # aiogram refuses callback data over 64 bytes (or with ':' in the number)
            logger.error(f"receipt {self.facts.order_number}: callback data invalid, buttons dropped")
            return None
        markup = kb.as_markup()
        return markup if markup.inline_keyboard else None

    # ---- the two decisions every renderer reads ------------------------------------------------------------------------
    @property
    def phase(self) -> Phase:
        """'handed_over' once the food has left the kitchen (D55); the full kitchen layout otherwise."""
        return "handed_over" if self.kind in HANDED_OVER_KINDS else "kitchen"

    def _accepted_label(self, viewer: Viewer) -> str:
        f = self.facts
        if f.accepted_auto:
            return "Accepted automatically"
        if f.accepted_by is not None:
            return f"{self._who_plain(f.accepted_by, viewer)} accepted"
        return "Accepted"  # snapshot from a database without the accepted keys

    def _ready_label(self, viewer: Viewer) -> str:
        if self.facts.ready_by is not None:
            return f"{self._who_plain(self.facts.ready_by, viewer)} marked ready"
        return "Marked ready"

    def _reached(self, total: int) -> int:
        """How many steps have happened, from the status key alone (the database decides the key)."""
        match self.kind:
            case "open":
                return 2  # accepted + pickup time set
            case "ready":
                return 3
            case "picked_up" | "failed":
                return 4
            case "done":
                return total
            case "rider_cancelled":
                return 3 if self.facts.ready_at else 2
            case _:
                return 0  # 'gone' never reaches the renderers

    def timeline(self, viewer: Viewer) -> tuple[Step, ...]:
        """The order's steps: done ✓, latest ●, still to come ○; a cancelled rider ends it explicitly.

        The scheduled-pickup row still counts in `_reached` (open means accepted + scheduled), but after handover it is
        hidden because the header already carries the scheduled pickup time.
        """
        f = self.facts
        rider = f.rider_name or f.rider_id
        schedule = self._schedule_label(viewer, self._who_plain)
        # (key, label once it has happened, label while still to come, when it happened)
        rows: list[tuple[str, str, str, datetime | None]] = [
            ("accepted", self._accepted_label(viewer), "Accepted", f.accepted_at),
            ("scheduled", schedule, schedule, None),
            ("ready", self._ready_label(viewer) if f.ready_at else "Ready wasn’t marked", "Ready pending", f.ready_at),
        ]
        if f.order_type == "delivery":
            rows.append(("pickup", f"{rider} picked up" if rider else "Picked up", "Pickup pending", f.rider_picked_up_at))
            rows.append(("completed", "Delivered", "Delivery pending", f.completed_at))
        else:
            rows.append(("completed", "Collected", "Collection pending", f.completed_at))
        reached, cancelled, failed = self._reached(len(rows)), self.kind == "rider_cancelled", self.kind == "failed"
        stopped = cancelled or failed
        steps: list[Step] = []
        for i, (key, done, todo, at) in enumerate(rows):
            if i < reached:
                state = "latest" if i == reached - 1 and not stopped else "done"
                step = Step(done, state, at, skipped=key == "ready" and f.ready_at is None)
            elif not stopped:
                step = Step(todo, "todo")
            else:
                continue
            if self.phase == "handed_over" and key == "scheduled":
                continue
            steps.append(step)
        if cancelled:
            steps.append(Step("⚠️ This rider is no longer on the job", "failed"))
        elif failed:
            steps.append(Step("⚠️ Delivery not completed", "failed"))
        return tuple(steps)

    @staticmethod
    def _progress_summary(steps: tuple[Step, ...]) -> str:
        failed_step = next((s for s in steps if s.state == "failed"), None)
        if failed_step is not None:
            if "not completed" in failed_step.label:
                return "Progress · delivery not completed"
            return "Progress · rider no longer on the job"
        happened = sum(s.state in ("done", "latest") for s in steps)
        return f"Progress · step {happened} of {len(steps)}"

    # ---- the rich form: compact header, progress flow as text, embedded buttons ----------------------------------------
    def _refresh_block(self) -> InputRichBlockButtons | None:
        """The secondary manual-refresh action inside a disclosure while the order can still change."""
        if (action := self._refresh_action()) is None:
            return None
        try:
            return InputRichBlockButtons(buttons=[RichMessageButton(text=REFRESH_STATUS, callback_data=action.pack())])
        except ValueError:
            logger.error(f"receipt {self.facts.order_number}: refresh callback data invalid, refresh dropped")
            return None

    def _progress(self, viewer: Viewer) -> InputRichBlockDetails | None:
        """Kitchen phase: the text timeline inside the closed native Progress block, then manual refresh."""
        steps = self.timeline(viewer)
        if not steps:
            return None
        blocks: list = [self._flow_paragraph(steps)]
        if (refresh := self._refresh_block()) is not None:
            blocks.append(refresh)
        return InputRichBlockDetails(summary=self._progress_summary(steps), is_open=False, blocks=blocks)

    def _rich_actions(self) -> list[InputRichBlockButtons]:
        try:
            return [
                InputRichBlockButtons(buttons=[
                    RichMessageButton(
                        text=label, style="success" if action.a in ("rdy", "col") else "primary", callback_data=action.pack()
                    )
                    for label, action in row
                ])
                for row in self._order_action_rows()
            ]
        except ValueError:
            logger.error(f"receipt {self.facts.order_number}: callback data invalid, rich buttons dropped")
            return []

    def _rich_head(self, viewer: Viewer) -> list:
        f = self.facts
        head: list = []
        if (go := self._start()) is not None:
            head += [
                InputRichBlockSectionHeading(text=go.headline, size=2),
                InputRichBlockParagraph(text=RichTextBold(text=go.detail)),
            ]
        head += [
            InputRichBlockParagraph(text=[RichTextBold(text="Kitchen receipt"), "  /  ", RichTextCode(text=f.order_number)]),
            InputRichBlockParagraph(text=self._schedule_line_plain(viewer)),
        ]
        if self.phase == "kitchen" and (status := self._status_line_plain(viewer)):
            head.append(InputRichBlockParagraph(text=status))
        return head

    def _rich_pickup(self, viewer: Viewer) -> InputRichBlockParagraph:
        f = self.facts
        if f.pickup_at is None:
            return InputRichBlockParagraph(text="⏰ Pickup: —")
        return InputRichBlockParagraph(text=[
            "⏰ Pickup: ", RichTextBold(text=fmt_uk_time(f.pickup_at)), self._moved(viewer, self._who_plain),
        ])

    def _rich_code(self) -> InputRichBlockParagraph:
        code = self.facts.rest_code
        return InputRichBlockParagraph(text=f"🔑 Restaurant code: {code if code is not None else '—'}")

    def _rich_rider(self) -> InputRichBlockParagraph | None:
        f = self.facts
        if f.order_type != "delivery" or not (f.rider_name or f.rider_id):
            return None
        who = f.rider_name or f.rider_id or ""
        return InputRichBlockParagraph(text=f"🛵 Rider: {who}" + (f" — {f.rider_id}" if f.rider_name and f.rider_id else ""))

    def _rich_order(self, shown: int) -> list:
        """Items, money, pay line, notes, customer."""
        f = self.facts
        blocks: list = [InputRichBlockParagraph(text=RichTextBold(text="Items"))]
        for item in f.items[:shown]:
            lines = [f"• {_qty(item.qty)} × {item.name} — {_money(item.line_total)}"]
            lines += [f"   ↳ {m}" for m in item.mods]
            blocks.append(InputRichBlockParagraph(text="\n".join(lines)))
        if not f.items[:shown]:
            blocks.append(InputRichBlockParagraph(text="—"))
        if shown < len(f.items):
            blocks.append(InputRichBlockParagraph(text=f"… and {len(f.items) - shown} more items (see WhatsApp/printer)"))
        fee = f"Small order fee: {_money(f.small_order_fee)}\n" if f.small_order_fee else ""
        blocks.append(InputRichBlockParagraph(text=[fee, RichTextBold(text=f"Total: {_money(f.total)}")]))
        if f.pay_at_restaurant:
            blocks.append(InputRichBlockParagraph(text=RichTextBold(text=f"💷 Pay at restaurant — collect {_money(f.total)}")))
        if f.notes and f.notes.strip():
            note = f.notes.strip()
            note = note[:NOTES_LIMIT] + "…" if len(note) > NOTES_LIMIT else note
            blocks.append(InputRichBlockParagraph(text=[RichTextBold(text="📝 Notes"), "\n", RichTextItalic(text=note)]))
        if f.customer_owner == "restaurant":
            if f.order_type == "delivery" and (f.customer_address or f.customer_phone):
                blocks.append(InputRichBlockParagraph(
                    text="🏠 Customer: " + " — ".join(b for b in (f.customer_address, f.customer_phone) if b)
                ))
        else:
            if f.customer_label:
                blocks.append(InputRichBlockParagraph(text="🏠 Customer: " + f.customer_label))
            if f.ordelo_rider_line and f.order_type == "delivery":
                blocks.append(InputRichBlockParagraph(text="🛵 Delivered by Ordelo rider"))
        return blocks

    def _rich(self, viewer: Viewer, shown: int, print_url: str | None) -> InputRichMessage:
        blocks = self._rich_head(viewer)
        rider = self._rich_rider()
        if self.phase == "handed_over":  # what happened on top, the order folded away
            blocks.append(self._flow_paragraph(self.timeline(viewer)))
            if rider is not None:
                blocks.append(rider)
            details: list = [self._rich_pickup(viewer), self._rich_code(), *self._rich_order(shown)]
            if (refresh := self._refresh_block()) is not None:
                details.append(refresh)
            blocks.append(InputRichBlockDetails(summary=self._order_details_summary(), is_open=False, blocks=details))
        else:  # kitchen: the flow in the closed Progress block, everything the kitchen needs on top
            blocks.append(self._rich_pickup(viewer))
            if (progress := self._progress(viewer)) is not None:
                blocks.append(progress)
            blocks.append(self._rich_code())
            if rider is not None:
                blocks.append(rider)
            blocks += self._rich_order(shown)
        blocks += self._rich_actions()  # after handover only Contact customer can remain (ADR 0026)
        if print_url:
            blocks.append(InputRichBlockButtons(buttons=[RichMessageButton(text=PRINT, url=print_url)]))
        return InputRichMessage(blocks=blocks)

    def view(self, viewer: Viewer, print_url: str | None = None) -> View:
        if not viewer.authorised:
            return View(NO_ACCESS, None, True, rich=_note_rich(NO_ACCESS))
        if self.kind == "gone":
            return View(GONE_TEXT, None, True, rich=_note_rich(GONE_TEXT))
        if self.kind not in PRINTABLE_KINDS:
            print_url = None
        text, shown = self._fit(viewer)
        try:
            rich = self._rich(viewer, shown, print_url)
        except Exception:  # the HTML form below is always enough to show the order
            logger.exception(f"receipt {self.facts.order_number}: rich form failed, HTML form only")
            rich = None
        return View(text, self._keyboard(print_url), self.kind in TERMINAL_KINDS, rich)


def _note_rich(text: str) -> InputRichMessage:
    """A one-line rich message. A copy that was sent as rich is also redrawn as rich when it turns into a notice,
    so the edit never has to turn a rich message into plain text."""
    return InputRichMessage(blocks=[InputRichBlockParagraph(text=text)])


def gone_view() -> View:
    """What every copy turns into when the order no longer exists."""
    return View(GONE_TEXT, None, True, rich=_note_rich(GONE_TEXT))


CONTACT_TOASTS: dict[str, tuple[str, bool]] = {
    "not_authorised": (NOT_ADMIN, True),
    "not_ordelo": ("Contact details are not available for this order.", True),
    "no_receipt": ("Contact details are available once the receipt has been sent.", True),
    "expired": ("Contact details are no longer available for this order.", True),
    "no_contact": ("This order has no phone number on file.", True),
    "not_found": (GONE_TEXT, False),
}
CONTACT_SENT = "Sent to you in a private message"
CONTACT_OPEN_PRIVATE_CHAT = "Open a private chat with this bot, then tap again."


def contact_message(name: str | None, phone: str, order_number: str) -> str:
    """The private message that carries the revealed contact (HTML). Only the tapper's own chat ever receives it."""
    who = f"👤 <b>{escape(name)}</b>\n" if name else ""
    return f"{who}📞 +{escape(phone)}\nCustomer of order {escape(order_number)}"


def contact_toast(result: str) -> tuple[str, bool]:
    """(callback answer text, show_alert) for a refused reveal."""
    return CONTACT_TOASTS.get(result, (GONE_TEXT, False))


def receipt_toast(action: Literal["rdy", "adj", "col"], order_type: OrderType, out: ActionOutcome) -> tuple[str, bool]:
    """(callback answer text, show_alert) for a Ready / +N / Collected tap."""
    r = out.result
    if action == "col":
        if r == "ok":
            return "Marked collected", False
        if r == "already_collected":
            return "Already collected", False
        if r == "not_ready_state" and out.progress == "not_ready":
            return "Mark it ready first", False
    if r == "ok":
        if action == "rdy":
            who = "Rider" if order_type == "delivery" else "Customer"
            if out.follow_up_failed:
                return (f"Marked ready, but the {who.lower()} could not be messaged. Please contact them.", True)
            return f"Marked ready — {who.lower()} told", False
        return (f"Pickup {fmt_uk_time(out.pickup_time)}" if out.pickup_time else "Pickup time set"), False
    if r == "unchanged":
        return (f"Pickup already {fmt_uk_time(out.pickup_time)}" if out.pickup_time else "Pickup already set"), False
    if r == "already_ready":
        return (f"Already marked ready by {out.by_label}" if out.by_label else "Already marked ready"), False
    if r == "not_ready_state":
        if out.progress == "picked_up":
            return "Food already picked up", False
        return "This order is no longer in progress", False
    if r == "not_authorised":
        return NOT_ADMIN, True
    return GONE_TEXT, False
