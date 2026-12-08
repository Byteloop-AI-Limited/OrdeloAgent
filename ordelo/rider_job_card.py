"""The one redraw entry point for the rider's job card (plan section 4.2).

    from ordelo import rider_job_card
    await rider_job_card.redraw(messenger, card_ref, dispatch_id)

Callers say WHICH job and WHICH message; they never say what to draw. Behind the call: read the dispatch and its order
summary, derive the phase from delivery_dispatch.status (a late redraw always shows the true state), build the pure view
(ordelo/rider_messaging/job_card.py) and hand it to messenger.update_job_card. redraw never raises: a card must never block a
pickup, a completion or a cancel.

Database objects (REST reads through client_ordelo, in asyncio.to_thread; no SQL file, no writes)
    . delivery_dispatch: status, status_update_dtts, rider_payout, distance, reason_for_decline, order_number
    . delivery_summary: pickup_time, rest_name, rest_address
(end of database objects)

  Classes/Functions:
    . load_details - the two reads, as JobCardDetails (None when the dispatch row is gone)
    . redraw - read, build, update the card
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Sequence

from loguru import logger

from ordelo import cancel_reasons
from ordelo.rider_messaging.job_card import JobCardDetails, JobCardPhase, ReasonLike, job_card_view, phase_of
from ordelo.rider_messaging.models import MsgRef
from ordelo.rider_messaging.port import RiderMessenger
from utils_common.tz_utils import parse_db_iso


def _first_row(resp: Any) -> dict | None:
    data = resp["data"] if isinstance(resp, dict) else getattr(resp, "data", None)
    return data[0] if data else None


def _as_naive_utc(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    dt = parse_db_iso(value) if isinstance(value, str) else value
    return dt  # naive stays naive (R15: the view treats it as UTC)


def _read(dispatch_id: int) -> tuple[dict, dict] | None:
    from config import client_ordelo

    dispatch = _first_row(
        client_ordelo.table("delivery_dispatch")
        .select("order_number,status,status_update_dtts,rider_payout,distance,reason_for_decline")
        .eq("dispatch_id", dispatch_id)
        .limit(1)
        .execute()
    )
    if dispatch is None:
        return None
    summary = _first_row(
        client_ordelo.table("delivery_summary")
        .select("order_number,pickup_time,rest_name,rest_address")
        .eq("order_number", dispatch["order_number"])
        .limit(1)
        .execute()
    )
    return dispatch, summary or {}


async def load_details(dispatch_id: int, *, rider_name: str | None = None) -> JobCardDetails | None:
    """Two REST reads (delivery_dispatch, delivery_summary). None when the dispatch row does not exist."""
    rows = await asyncio.to_thread(_read, dispatch_id)
    if rows is None:
        return None
    dispatch, summary = rows
    return JobCardDetails(
        dispatch_id=dispatch_id,
        order_number=dispatch["order_number"],
        dispatch_status=dispatch.get("status") or "",
        status_at=_as_naive_utc(dispatch.get("status_update_dtts")),
        pickup_time=summary.get("pickup_time"),
        rest_name=summary.get("rest_name") or "",
        rest_address=summary.get("rest_address") or "",
        rider_payout=dispatch.get("rider_payout"),
        distance=dispatch.get("distance"),
        reason_for_decline=dispatch.get("reason_for_decline"),
        rider_name=rider_name,
    )


async def redraw(
    messenger: RiderMessenger,
    ref: MsgRef | None,
    dispatch_id: int,
    *,
    rider_name: str | None = None,
    confirm_token: str | None = None,
    resend: bool = False,
    now: datetime | None = None,
    reasons: Sequence[ReasonLike] | None = None,
    show_cancel: bool = True,
) -> MsgRef | None:
    """Show the card's true phase. Returns the ref of the message now showing it, or None (unknown dispatch, channel cannot
    show it here, or any failure: logged, never raised). confirm_token shows the in-card confirm only while 'assigned'.
    reasons (the cancel buttons) default to ordelo.cancel_reasons.reasons() (read only for the cancelled phase); show_cancel
    adds the Cancel button to the assigned card."""
    try:
        details = await load_details(dispatch_id, rider_name=rider_name)
        if details is None:
            logger.warning(f"job card: dispatch {dispatch_id} not found; nothing to redraw")
            return None
        phase: JobCardPhase = "confirm" if confirm_token and details.dispatch_status == "assigned" else phase_of(details)
        if reasons is None:
            reasons = await cancel_reasons.reasons() if phase == "cancelled" else ()
        view = job_card_view(
            details, phase, token=confirm_token, reasons=reasons, now=now, show_cancel=show_cancel
        )
        return await messenger.update_job_card(ref, view, resend=resend)
    except Exception as e:  # noqa: BLE001 - a card must never block the caller
        logger.error(f"job card: redraw of dispatch {dispatch_id} failed: {type(e).__name__}: {e}")
        return None
