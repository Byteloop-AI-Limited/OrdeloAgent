"""The rider's job card as a pure view: what the delivery-instructions message says and which buttons it carries, per phase.

Pure: no I/O, no aiogram, no pywa. Every card text and button is composed HERE (the same rule as Receipt.view in
channels/telegram/rest_admin/receipts/model.py). Callers read the dispatch (ordelo/rider_job_card.py), build JobCardDetails
and call job_card_view(); adapters (ordelo/rider_messaging/{telegram,whatsapp,fake}.py) only render the view.

Text is written once in WhatsApp style (*bold*); the Telegram adapter converts it to HTML.
Phases (plans/telegram-rider-cancel-job-card-plan.md section 3.3): assigned, confirm, picked_up, cancelled, reason_given,
delivered, failed. The assigned text is byte-identical to the delivery instructions sent before this module existed.

Customer notes for the rider: rider_note() keeps food_order.notes minus the leading kitchen note (web checkout writes
notes = kitchen_note, then "Delivery instructions: ...", then the map-pin note). The note shows on the assigned, confirm and
picked_up cards only; the job offer before accepting never carries it (ADR 0022 correction, 11 Dec 2026).

Database objects (none; JobCardDetails mirrors delivery_dispatch, delivery_summary and food_order columns)
(end of database objects)

  Classes/Functions:
    . JobCardDetails, JobCardButton, JobCardView
    . rider_note - the customer notes a rider should see (no kitchen note, no markup, capped)
    . phase_of - the phase a dispatch status means
    . job_card_view - the view for one phase
    . instructions_update_view - phase 4: the NEW "📝 Heads up" message after the customer updated the delivery
      instructions (latest notes and, on Telegram, the optional 👍 Got it button for that revision); the card itself is
      redrawn in place with job_card_view
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Protocol

from utils_common.tz_utils import fmt_uk_time

from .models import (
    CANCEL_CONFIRM_LINE,
    CANCEL_NO_TITLE,
    CANCEL_YES_TITLE,
    JOB_CARD_ACTIONS,
    JOB_CARD_CANCEL_TITLE,
    GOT_IT_TITLE,
)

JobCardPhase = Literal["assigned", "confirm", "picked_up", "cancelled", "reason_given", "delivered", "failed"]
JobCardAction = Literal["pk", "dr", "cc", "cx", "cy", "cn", "rr", "ri"]  # cy/cn = confirm yes/no, rr = reason, ri = got it (value = revision)

NOT_GIVEN_PREFIX = "not given"
RIDER_NOTE_LIMIT = 300  # a WhatsApp interactive body is capped at 1024 characters; the card text is about 450
_MARKUP = str.maketrans("", "", "*_~`")


class ReasonLike(Protocol):
    """What the view needs of a cancel reason (ordelo.cancel_reasons.CancelReason has both)."""

    code: str
    label: str


@dataclass(frozen=True)
class JobCardDetails:
    dispatch_id: int
    order_number: str
    dispatch_status: str  # delivery_dispatch.status
    status_at: datetime | None  # delivery_dispatch.status_update_dtts, naive UTC (R15); the PICKUP stamp
    pickup_time: Any  # delivery_summary.pickup_time (str or datetime; fmt_uk_time accepts both)
    rest_name: str
    rest_address: str
    rider_payout: Any
    distance: Any
    reason_for_decline: str | None = None
    rider_name: str | None = None  # only the agent knows it (state); greeting line only
    rider_note: str | None = None  # rider_note(food_order.notes, food_order.kitchen_note); None shows no notes line


@dataclass(frozen=True)
class JobCardButton:
    action: JobCardAction
    title: str
    value: str = ""  # cy/cn: the 8-hex token; rr: the reason code


@dataclass(frozen=True)
class JobCardView:
    dispatch_id: int
    phase: JobCardPhase
    header: str  # "🌟 <order> 🌟"
    text: str  # WhatsApp-style body, status line first when there is one
    rows: tuple[tuple[JobCardButton, ...], ...]


def has_real_reason(reason: str | None) -> bool:
    text = (reason or "").strip()
    return bool(text) and not text.lower().startswith(NOT_GIVEN_PREFIX)


def rider_note(notes: str | None, kitchen_note: str | None) -> str | None:
    """The customer notes a rider should see: delivery instructions and the map-pin warning, not the kitchen note.

    Web checkout stores notes as kitchen_note, then the delivery lines, joined by newlines. A null kitchen_note (direct
    orders, web orders before 11 Dec 2026) keeps the notes whole; notes that do not start with the kitchen note are kept
    whole too, so a rider never loses an instruction. Markup characters are removed and the text is capped.
    """
    text = (notes or "").strip()
    kitchen = (kitchen_note or "").strip()
    if kitchen and text.startswith(kitchen):
        text = text[len(kitchen):].strip()
    lines = [" ".join(line.translate(_MARKUP).split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    if not text:
        return None
    if len(text) > RIDER_NOTE_LIMIT:
        text = text[: RIDER_NOTE_LIMIT - 1].rstrip() + "…"
    return text


def _notes_block(d: JobCardDetails) -> str:
    """'\n\n  📝 *Customer notes*\n  <line>...' or '' (no note keeps every card byte-identical to before)."""
    if not d.rider_note:
        return ""
    lines = "\n".join(f"  {line}" for line in d.rider_note.splitlines())
    return f"\n\n  📝 *Customer notes*\n{lines}"


def phase_of(d: JobCardDetails) -> JobCardPhase:
    status = d.dispatch_status
    if status == "pickedup":
        return "picked_up"
    if status == "completed":
        return "delivered"
    if status == "failed":
        return "failed"
    if status == "declined":
        return "reason_given" if has_real_reason(d.reason_for_decline) else "cancelled"
    return "assigned"


def _clock(value: datetime | None) -> str:
    """HH:MM in UK time; a naive stamp is UTC (R15)."""
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return fmt_uk_time(value)


def _details_block(d: JobCardDetails) -> str:
    return (
        f"  ⏰ Pickup Time - *@{fmt_uk_time(d.pickup_time)}*\n"
        f"  🏠 Pickup location - *{d.rest_name}* {d.rest_address}\n"
        f"\n"
        f"  💰 Earning - *£{d.rider_payout}*\n"
        f"  🛣️ Distance - *{d.distance} miles*"
    )


def _assigned_body(d: JobCardDetails) -> str:
    """Today's delivery-instructions text, byte for byte when there is no rider note (leading newline and trailing indent
    included); a rider note adds the Customer notes block after the distance line."""
    return f"""
Hi {d.rider_name}, here are the Delivery details:
  ⏰ Pickup Time - *@{fmt_uk_time(d.pickup_time)}*
  🏠 Pickup location - *{d.rest_name}* {d.rest_address}

  💰 Earning - *£{d.rider_payout}*
  🛣️ Distance - *{d.distance} miles*{_notes_block(d)}

🔑 After pickup, send me the 2-digit *Restaurant* confirmation code

🔑 After dropoff, send me the 2-digit *Customer* confirmation code

👨‍💻 Please let me know if you have any questions during the delivery process.
    """


def _btn(code: str) -> JobCardButton:
    return JobCardButton(code, JOB_CARD_ACTIONS[code][0])  # type: ignore[arg-type]


def _ack_btn(revision: int) -> JobCardButton:
    return JobCardButton("ri", GOT_IT_TITLE, str(revision))


def job_card_view(
    d: JobCardDetails,
    phase: JobCardPhase | None = None,
    *,
    token: str | None = None,
    now: datetime | None = None,
    show_cancel: bool = True,
) -> JobCardView:
    """The card for one phase (default: the phase the dispatch status means). show_cancel adds the 🚫 Cancel job button
    to the assigned card (on by default since S5; pass False for a card without it)."""
    phase = phase or phase_of(d)
    header = f"🌟 {d.order_number} 🌟"
    rows: tuple[tuple[JobCardButton, ...], ...] = ()

    if phase == "assigned":
        text = _assigned_body(d)
        rows = ((_btn("pk"), _btn("dr")), (_btn("cc"),))
        if show_cancel:
            rows += ((JobCardButton("cx", JOB_CARD_CANCEL_TITLE),),)
    elif phase == "confirm":
        if not token:
            raise ValueError("the confirm phase needs a token")
        text = f"*{CANCEL_CONFIRM_LINE}*\n{_assigned_body(d)}"
        rows = ((JobCardButton("cy", CANCEL_YES_TITLE, token), JobCardButton("cn", CANCEL_NO_TITLE, token)),)
    elif phase == "picked_up":
        at = _clock(d.status_at)
        status = f"*📦 Picked up {at}*" if at else "*📦 Picked up*"
        text = f"{status}\n\n{_details_block(d)}{_notes_block(d)}"
        rows = ((_btn("dr"), _btn("cc")),)
    elif phase == "cancelled":
        text = f"*🚫 You cancelled this job*\n\n{_details_block(d)}"  # no buttons: the reason is asked in a new message
    elif phase == "reason_given":
        reason = (d.reason_for_decline or "").replace("*", "").strip()
        text = f"*🚫 You cancelled · {reason}*\n\n{_details_block(d)}"
    elif phase == "delivered":
        at = _clock(now or datetime.now(timezone.utc))
        text = f"*✅ Delivered {at}*\n\n{_details_block(d)}"
    elif phase == "failed":
        text = f"*⚠️ Delivery not completed*\n\n{_details_block(d)}"
    else:  # pragma: no cover - Literal guards callers
        raise ValueError(f"unknown job card phase {phase!r}")

    return JobCardView(dispatch_id=d.dispatch_id, phase=phase, header=header, text=text, rows=rows)


def instructions_update_view(d: JobCardDetails, revision: int) -> JobCardView:
    """Phase 4: the NEW message telling the rider the customer updated the delivery instructions. It is sent under the job
    card (which is redrawn in place with the same notes) so it lands at the bottom of the chat, like the pickup-time
    "Heads up". Shows the latest customer notes and one row: the optional 👍 Got it (value = the revision; the WhatsApp
    adapter sends the text only)."""
    who = f" {d.rider_name}" if d.rider_name else ""
    text = f"📝 *Heads up{who}, the customer has updated the delivery instructions:*"
    if d.rider_note:
        text += "\n\n" + "\n".join(f"  {line}" for line in d.rider_note.splitlines())
    return JobCardView(
        dispatch_id=d.dispatch_id, phase=phase_of(d), header=f"🌟 {d.order_number} 🌟", text=text,
        rows=((_ack_btn(revision),),),
    )
