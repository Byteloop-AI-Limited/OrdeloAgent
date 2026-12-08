"""The rider's job card as a pure view: what the delivery-instructions message says and which buttons it carries, per phase.

Pure: no I/O, no aiogram, no pywa. Every card text and button is composed HERE (the same rule as Receipt.view in
channels/telegram/rest_admin/receipts/model.py). Callers read the dispatch (ordelo/rider_job_card.py), build JobCardDetails
and call job_card_view(); adapters (ordelo/rider_messaging/{telegram,whatsapp,fake}.py) only render the view.

Text is written once in WhatsApp style (*bold*); the Telegram adapter converts it to HTML.
Phases (plans/telegram-rider-cancel-job-card-plan.md section 3.3): assigned, confirm, picked_up, cancelled, reason_given,
delivered. The assigned text is byte-identical to the delivery instructions sent before this module existed.

Database objects (none; JobCardDetails mirrors delivery_dispatch and delivery_summary columns)
(end of database objects)

  Classes/Functions:
    . JobCardDetails, JobCardButton, JobCardView
    . phase_of - the phase a dispatch status means
    . job_card_view - the view for one phase
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, Sequence

from utils_common.tz_utils import fmt_uk_time

from .models import (
    CANCEL_CONFIRM_LINE,
    CANCEL_NO_TITLE,
    CANCEL_YES_TITLE,
    JOB_CARD_ACTIONS,
    JOB_CARD_CANCEL_TITLE,
)

JobCardPhase = Literal["assigned", "confirm", "picked_up", "cancelled", "reason_given", "delivered"]
JobCardAction = Literal["pk", "dr", "cc", "cx", "cy", "cn", "rr"]  # cy/cn = confirm yes/no, rr = reason

NOT_GIVEN_PREFIX = "not given"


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


def phase_of(d: JobCardDetails) -> JobCardPhase:
    status = d.dispatch_status
    if status == "pickedup":
        return "picked_up"
    if status == "completed":
        return "delivered"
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
    """Today's delivery-instructions text, byte for byte (leading newline and trailing indent included)."""
    return f"""
Hi {d.rider_name}, here are the Delivery details:
  ⏰ Pickup Time - *@{fmt_uk_time(d.pickup_time)}*
  🏠 Pickup location - *{d.rest_name}* {d.rest_address}

  💰 Earning - *£{d.rider_payout}*
  🛣️ Distance - *{d.distance} miles*

🔑 After pickup, send me the 2-digit *Restaurant* confirmation code

🔑 After dropoff, send me the 2-digit *Customer* confirmation code

👨‍💻 Please let me know if you have any questions during the delivery process.
    """


def _btn(code: str) -> JobCardButton:
    return JobCardButton(code, JOB_CARD_ACTIONS[code][0])  # type: ignore[arg-type]


def job_card_view(
    d: JobCardDetails,
    phase: JobCardPhase | None = None,
    *,
    token: str | None = None,
    reasons: Sequence[ReasonLike] = (),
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
        text = f"{status}\n\n{_details_block(d)}"
        rows = ((_btn("dr"), _btn("cc")),)
    elif phase == "cancelled":
        text = f"*🚫 You cancelled this job*\nWhy? Tap one:\n\n{_details_block(d)}"
        rows = tuple((JobCardButton("rr", r.label, r.code),) for r in reasons)
    elif phase == "reason_given":
        reason = (d.reason_for_decline or "").replace("*", "").strip()
        text = f"*🚫 You cancelled · {reason}*\n\n{_details_block(d)}"
    elif phase == "delivered":
        at = _clock(now or datetime.now(timezone.utc))
        text = f"*✅ Delivered {at}*\n\n{_details_block(d)}"
    else:  # pragma: no cover - Literal guards callers
        raise ValueError(f"unknown job card phase {phase!r}")

    return JobCardView(dispatch_id=d.dispatch_id, phase=phase, header=header, text=text, rows=rows)
