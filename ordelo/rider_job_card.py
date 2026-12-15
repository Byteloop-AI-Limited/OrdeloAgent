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
    . food_order: notes, kitchen_note (the rider's Customer notes, job_card.rider_note; also read by
      ordelo/agent_app_handlers._send_delivery_instructions through read_rider_note)
(end of database objects)

  Classes/Functions:
    . read_rider_note - sync read of food_order notes for one order, as the rider should see them (None on any failure)
    . load_details - the three reads, as JobCardDetails (None when the dispatch row is gone)
    . redraw - read, build, update the card
    . announce_updated - phase 4: after the customer updated the delivery instructions, redraw the card in place and send
      a NEW "📝 Heads up" message under it (so the rider sees it at the bottom of the chat)
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from loguru import logger

from ordelo.rider_messaging.job_card import (
    JobCardDetails, JobCardPhase, instructions_update_view, job_card_view, phase_of, rider_note,
)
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


def read_rider_note(order_number: str) -> str | None:
    """Sync (wrap in asyncio.to_thread): food_order.notes minus the kitchen note. None when there is nothing to show or
    the read fails; a missing note must never block the card."""
    from config import client_ordelo

    try:
        row = _first_row(
            client_ordelo.table("food_order")
            .select("notes,kitchen_note")
            .eq("order_number", order_number)
            .limit(1)
            .execute()
        )
    except Exception as e:  # noqa: BLE001 - the card still goes out without the note
        logger.warning(f"job card: notes for {order_number} not read: {type(e).__name__}: {e}")
        return None
    return rider_note(row.get("notes"), row.get("kitchen_note")) if row else None


def _read(dispatch_id: int) -> tuple[dict, dict, str | None] | None:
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
    return dispatch, summary or {}, read_rider_note(dispatch["order_number"])


async def load_details(dispatch_id: int, *, rider_name: str | None = None) -> JobCardDetails | None:
    """Three REST reads (delivery_dispatch, delivery_summary, food_order). None when the dispatch row does not exist."""
    rows = await asyncio.to_thread(_read, dispatch_id)
    if rows is None:
        return None
    dispatch, summary, note = rows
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
        rider_note=note,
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
    show_cancel: bool = True,
) -> MsgRef | None:
    """Show the card's true phase. Returns the ref of the message now showing it, or None (unknown dispatch, channel cannot
    show it here, or any failure: logged, never raised). confirm_token shows the in-card confirm only while 'assigned'.
    show_cancel adds the Cancel button to the assigned card."""
    try:
        details = await load_details(dispatch_id, rider_name=rider_name)
        if details is None:
            logger.warning(f"job card: dispatch {dispatch_id} not found; nothing to redraw")
            return None
        phase: JobCardPhase = "confirm" if confirm_token and details.dispatch_status == "assigned" else phase_of(details)
        view = job_card_view(details, phase, token=confirm_token, now=now, show_cancel=show_cancel)
        return await messenger.update_job_card(ref, view, resend=resend)
    except Exception as e:  # noqa: BLE001 - a card must never block the caller
        logger.error(f"job card: redraw of dispatch {dispatch_id} failed: {type(e).__name__}: {e}")
        return None


async def announce_updated(
    messenger: RiderMessenger, card_ref: MsgRef | None, dispatch_id: int, revision: int, *, rider_name: str | None = None
) -> MsgRef | None:
    """Phase 4: the customer updated the delivery instructions. The job card is redrawn IN PLACE with the latest notes
    (Telegram; WhatsApp cannot edit), then a NEW "📝 Heads up" message with those notes is sent as a reply to the card,
    with the optional 👍 Got it button for this revision on Telegram. The card is usually scrolled out of view on a phone,
    so the new message is what the rider actually sees (owner, 12 Dec 2026). Only an assigned or picked-up job gets it.
    Returns the new message's ref, or None when nothing was sent (any other phase, an unknown dispatch, a failure; logged,
    never raised). A failed card edit does not stop the message. Called from the rider agent tool
    send_updated_delivery_instructions only (the agent graph owns every rider-facing send)."""
    try:
        details = await load_details(dispatch_id, rider_name=rider_name)
        if details is None:
            logger.warning(f"job card: dispatch {dispatch_id} not found; updated instructions not sent")
            return None
        phase = phase_of(details)
        if phase not in ("assigned", "picked_up"):
            logger.info(f"job card: dispatch {dispatch_id} is {phase}; updated instructions not sent")
            return None
        if card_ref is not None:
            try:
                await messenger.update_job_card(card_ref, job_card_view(details, phase))
            except Exception as e:  # noqa: BLE001 - the new message below still carries the notes
                logger.warning(f"job card: in-place update of dispatch {dispatch_id} failed: {type(e).__name__}: {e}")
        return await messenger.instructions_updated(instructions_update_view(details, revision), reply_to=card_ref)
    except Exception as e:  # noqa: BLE001 - the tool reports 'not sent'
        logger.error(f"job card: updated instructions for dispatch {dispatch_id} not sent: {type(e).__name__}: {e}")
        return None