"""Customer-support overwatch alert ingress (thin route; logic in channels/telegram/support_alerts.py).
    . POST /customer-support/overwatch-alert with header X-Ordelo-Support: <one-time ticket uuid> and an empty JSON body.
    . Answers 204 at once (the database call is never held open on Telegram); BackgroundTasks does
      ordelo_wa_support_claim(ticket) -> one Telegram message per overwatch recipient -> ordelo_wa_support_record.
    . The random ticket is the only authority (like X-Ordelo-Event); it claims once. A missing, malformed or unknown
      ticket still gets 204 and is logged, so nothing leaks about which tickets exist.
    . Registration (conductor): app.include_router(customer_support_hooks.router, prefix="/customer-support")

    . POST /customer-support/rider-instructions with header X-Ordelo-Instructions: <ticket uuid> (phase 4): 204 at once;
      BackgroundTasks does rider_instruction_claim -> rebuild notes -> rider_instruction_apply -> (applied) notify_rider
      (ordelo/rider_instructions.py, runs the rider agent and stamps rider_instruction_mark_notified itself on 'sent').
    . POST /customer-support/rider-location with header X-Ordelo-Location: <ticket uuid>: 204 at once; BackgroundTasks
      claims the queued chat request and prompts its exact rider once.

Database objects (ordelo_datamodels/notifications/ordelo_wa_support_case.sql):
  . ordelo_wa_support_claim, ordelo_wa_support_record (via utils_common/ordelo_wa/support.py)
Called by database:
  . ordelo_wa_support_raise() via net.http_post with header X-Ordelo-Support (same base URL rule as app_hook_post), path /customer-support/overwatch-alert
Database objects (ordelo_datamodels/ordering/rider_instruction_update.sql):
  . rider_instruction_claim, rider_instruction_apply (via utils_common/ordelo_wa/instructions.py)
Database objects (ordelo_datamodels/rider_location/ordelo_wa_rider_location.sql):
  . ordelo_wa_rider_location_prompt_claim (via utils_common/ordelo_wa/rider_location.py)
Functions:
  . process_ticket, overwatch_alert, process_instruction_ticket, rider_instructions, rider_location
(end of database objects)
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Header, Response
from loguru import logger

from channels.telegram.support_alerts import send_alerts
from utils_common.ordelo_wa import instructions, support
from utils_common.ordelo_wa.rider_location import process_prompt_ticket
from utils_common.web_ordering.delivery_notes import rebuild_notes

router = APIRouter(tags=["customer-support"])


def _rest_admin_bot():
    from config import rest_admin_bot

    return rest_admin_bot


async def process_ticket(ticket: str) -> None:
    """claim -> send -> record. Never raises."""
    try:
        outcome = await support.claim(ticket)
        if not outcome.is_claimed:
            logger.warning(f"customer support alert: ticket not found ({outcome.result})")
            return
        ok, failed = await send_alerts(_rest_admin_bot(), outcome.case, outcome.recipients)
        await support.record(outcome.case.case_id, ok, failed)
        if ok == 0:
            # Nobody received it; a repeat customer request re-alerts after 1 minute (ordelo_wa_support_raise).
            logger.error(f"customer support alert: case {outcome.case.case_id} reached no recipient ({failed} failed)")
    except Exception:
        logger.exception("customer support alert failed")


@router.post("/overwatch-alert", include_in_schema=False, status_code=204)
async def overwatch_alert(background_tasks: BackgroundTasks, x_ordelo_support: str | None = Header(default=None)) -> Response:
    """
    Called by database:
      . ordelo_wa_support_raise() via net.http_post (header X-Ordelo-Support), path /customer-support/overwatch-alert
    """
    try:
        ticket = str(uuid.UUID(str(x_ordelo_support)))
    except ValueError:
        logger.warning("customer support alert: missing or malformed ticket")
        return Response(status_code=204)
    background_tasks.add_task(process_ticket, ticket)
    return Response(status_code=204)


async def process_instruction_ticket(ticket: str) -> None:
    """claim -> rebuild -> apply -> notify rider -> mark notified. Never raises."""
    try:
        c = await instructions.claim(ticket)
        if not c.is_claimed:
            logger.warning(f"rider instructions: ticket not found ({c.result})")
            return
        notes = rebuild_notes(c.kitchen_note, c.text, c.address)
        result = await instructions.apply(c.order_number, c.revision, notes, c.kitchen_note)
        if result != "applied":
            logger.warning(f"rider instructions: {c.order_number} revision {c.revision} not applied ({result})")
            return
        from ordelo.rider_instructions import notify_rider  # owned by instr-rider; late import keeps this module loadable alone

        # notify_rider stamps notified_at itself with the dispatch it actually sent to (one writer).
        sent = await notify_rider(c.order_number, c.revision)
        if sent != "sent":
            logger.info(f"rider instructions: {c.order_number} revision {c.revision} rider notice {sent}")
    except Exception:
        logger.exception("rider instructions failed")


@router.post("/rider-instructions", include_in_schema=False, status_code=204)
async def rider_instructions(background_tasks: BackgroundTasks, x_ordelo_instructions: str | None = Header(default=None)) -> Response:
    """
    Called by database:
      . rider_instruction_save() via net.http_post (header X-Ordelo-Instructions), path /customer-support/rider-instructions
    """
    try:
        ticket = str(uuid.UUID(str(x_ordelo_instructions)))
    except ValueError:
        logger.warning("rider instructions: missing or malformed ticket")
        return Response(status_code=204)
    background_tasks.add_task(process_instruction_ticket, ticket)
    return Response(status_code=204)


@router.post("/rider-location", include_in_schema=False, status_code=204)
async def rider_location(
    background_tasks: BackgroundTasks,
    x_ordelo_location: uuid.UUID = Header(),
) -> Response:
    """Queue a one-time Ordelo WhatsApp rider-location prompt claim."""
    background_tasks.add_task(process_prompt_ticket, x_ordelo_location)
    return Response(status_code=204)
