"""Customer-support overwatch alert ingress (thin route; logic in channels/telegram/support_alerts.py).
    . POST /customer-support/overwatch-alert with header X-Ordelo-Support: <one-time ticket uuid> and an empty JSON body.
    . Answers 204 at once (the database call is never held open on Telegram); BackgroundTasks does
      ordelo_wa_support_claim(ticket) -> one Telegram message per overwatch recipient -> ordelo_wa_support_record.
    . The random ticket is the only authority (like X-Ordelo-Event); it claims once. A missing, malformed or unknown
      ticket still gets 204 and is logged, so nothing leaks about which tickets exist.
    . Registration (conductor): app.include_router(customer_support_hooks.router, prefix="/customer-support")

Database objects (ordelo_datamodels/notifications/ordelo_wa_support_case.sql):
  . ordelo_wa_support_claim, ordelo_wa_support_record (via utils_common/ordelo_wa/support.py)
Called by database:
  . ordelo_wa_support_raise() via net.http_post with header X-Ordelo-Support (same base URL rule as app_hook_post), path /customer-support/overwatch-alert
(end of database objects)
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Header, Response
from loguru import logger

from channels.telegram.support_alerts import send_alerts
from utils_common.ordelo_wa import support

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
