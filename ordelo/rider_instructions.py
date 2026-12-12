"""Phase 4: telling the inflight rider about updated delivery instructions, and the rider's optional acknowledgement.

Flow (plans/ordelo-wa-support-release, decisions 17-20, 28): the customer's instruction is saved and applied to
food_order.notes by the support route (watomation/routers/customer_support_hooks.py); that route then calls notify_rider().
This module owns the rider side only:

    notify_rider(order_number, revision) -> 'sent' | 'no_rider' | 'failed'     never raises
        finds the inflight dispatch (delivery_progress.check_delivery_progress), seeds instruction_revision into the rider
        graph state and runs the RIDER AGENT on that dispatch's thread (ordelo/agents/agent_runner). The graph forces the
        tool send_updated_delivery_instructions (no LLM choice), which redraws the job card in place and sends a NEW
        "📝 Heads up" message with the latest notes under it and, on Telegram, the optional "👍 Got it" button (callback
        ri1:<dispatch_id>:<revision>). WhatsApp riders get the text without a button. On 'sent' it records rider_instruction_mark_notified (idempotent; the route need not).
    acknowledge(order_number, revision, dispatch_id) -> AckOutcome
        the Telegram tap (channels/telegram/rider/jobs.py, ri1) -> rider_instruction_acknowledge.
    publish_acknowledged(order_number, revision)
        the customer event 'rider_instructions_acknowledged' (event_key 'rider_instructions_acknowledged:<revision>'),
        published through utils_common/notify/customer_notifier.publish (never raises).

Python function -> RPC:
    mark_notified -> rider_instruction_mark_notified(p_order_number, p_revision, p_dispatch_id)   marked | not_found
    acknowledge   -> rider_instruction_acknowledge(p_order_number, p_revision, p_dispatch_id)     acknowledged | duplicate | stale | not_found
RPCs are DEFINED in ordelo_datamodels/ordering/rider_instruction_update.sql (table public.rider_instruction_update). Both go
through client_ordelo_service inside asyncio.to_thread. Tests: tests/ordelo/test_rider_instructions.py,
tests/channels/telegram/test_rider_instruction_ack.py.

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . rider_instruction_mark_notified (function, ordelo_datamodels/ordering/rider_instruction_update.sql): calls (name passed to a helper)
  . rider_instruction_acknowledge (function, ordelo_datamodels/ordering/rider_instruction_update.sql): calls (name passed to a helper)
  . delivery_inflight (table, ordelo_datamodels/dispatch/delivery_inflight.sql): reads, via check_delivery_progress
(end of database objects)

  Classes/Functions:
    . notify_rider - run the rider agent so the rider sees the updated card
    . mark_notified - record notified_at and the dispatch the rider was told on
    . acknowledge, AckOutcome - the rider's "Got it"
    . publish_acknowledged - the customer event
    . SENT, NO_RIDER, FAILED, ACKNOWLEDGED, DUPLICATE, STALE, NOT_FOUND - results
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from loguru import logger

from config import client_ordelo_service
from ordelo.delivery_progress import DeliveryProgress, check_delivery_progress
from utils_common.notify.customer_notifier import CustomerOrderEvent, publish

SENT, NO_RIDER, FAILED = "sent", "no_rider", "failed"
ACKNOWLEDGED, DUPLICATE, STALE, NOT_FOUND = "acknowledged", "duplicate", "stale", "not_found"
MARKED = "marked"

EVENT_TYPE = "rider_instructions_acknowledged"
EVENT_WEBHOOK = "rider-instructions-ack"  # not in config.params.WEBHOOK_PATHS: no restaurant-app webhook exists (handoff)

# What the forced tool answers when the card went out (ordelo/agents/rider_agent.INSTRUCTIONS_SENT).
_SENT_MARK = "Updated delivery instructions sent"


@dataclass(frozen=True)
class AckOutcome:
    result: str  # acknowledged | duplicate | stale | not_found


async def _rpc(name: str, args: dict) -> Any:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    return resp.data


async def mark_notified(order_number: str, revision: int, dispatch_id: int | None) -> str:
    """rider_instruction_mark_notified; returns its result ('marked' | 'not_found'). Raises on an unexpected answer."""
    data = await _rpc(
        "rider_instruction_mark_notified",
        {"p_order_number": order_number, "p_revision": revision, "p_dispatch_id": dispatch_id},
    )
    if not isinstance(data, dict) or "result" not in data:
        raise RuntimeError(f"unexpected rider_instruction_mark_notified response: {data!r}")
    return str(data["result"])


async def acknowledge(order_number: str, revision: int, dispatch_id: int) -> AckOutcome:
    """rider_instruction_acknowledge. Raises when the RPC fails or answers without a result (callers show 'trouble')."""
    data = await _rpc(
        "rider_instruction_acknowledge",
        {"p_order_number": order_number, "p_revision": revision, "p_dispatch_id": dispatch_id},
    )
    if not isinstance(data, dict) or "result" not in data:
        raise RuntimeError(f"unexpected rider_instruction_acknowledge response: {data!r}")
    return AckOutcome(str(data["result"]))


async def publish_acknowledged(order_number: str, revision: int) -> None:
    """The customer event the order-event path stages for the support chat. publish() records first and never raises."""
    await publish(
        order_number,
        CustomerOrderEvent(
            EVENT_TYPE, f"{EVENT_TYPE}:{revision}", EVENT_WEBHOOK, {"revision": revision}, f"/{order_number}"
        ),
    )


async def notify_rider(order_number: str, revision: int) -> str:
    """Show the inflight rider the updated delivery instructions through the rider agent graph.

    'sent'      the agent ran and its tool sent the card (notified_at recorded, best effort)
    'no_rider'  no inflight delivery for the order, or no open rider thread to run the agent on
    'failed'    the inflight state could not be read, the agent raised, or the card did not go out
    """
    try:
        progress, row = await check_delivery_progress(order_number=order_number)
        if progress is DeliveryProgress.NOT_IN_PROGRESS:
            return NO_RIDER
        if progress is DeliveryProgress.UNKNOWN or not row:
            logger.warning(f"rider instructions: inflight state of {order_number} unknown; rider not told")
            return FAILED
        # AWAITING_PICKUP and PICKED_UP both: a rider carrying the food still needs the new instructions.
        dispatch_id, rider_id = row.get("dispatch_id"), row.get("rider_id")
        from ordelo.agents.agent_runner import clear_instruction_cue, run_rider_agent_w_custom_msg  # local: heavy

        try:
            answer = await run_rider_agent_w_custom_msg(
                recipient=rider_id,
                dispatch_id=dispatch_id,
                system_msg=(
                    f"The customer updated the delivery instructions for order {order_number} (revision {revision}). "
                    "The system redraws the job card and sends the rider a new message with the latest notes."
                ),
                state_update_dict={"instruction_revision": revision},
            )
        finally:
            try:  # the cue is single use; a failed run must not resend it on the rider's next message
                await clear_instruction_cue(rider_id, dispatch_id=dispatch_id)
            except Exception:  # noqa: BLE001
                logger.exception(f"rider instructions: could not clear the cue for {order_number}")
        if answer is None:
            return NO_RIDER
        if _SENT_MARK not in str(answer):
            logger.warning(f"rider instructions: card for {order_number} r{revision} not sent ({answer!r})")
            return FAILED
        try:
            await mark_notified(order_number, revision, dispatch_id)
        except Exception:  # noqa: BLE001 - the rider has the card; the stamp is bookkeeping
            logger.exception(f"rider instructions: mark_notified failed for {order_number} r{revision}")
        return SENT
    except Exception:  # noqa: BLE001 - notify_rider never raises
        logger.exception(f"rider instructions: notify_rider failed for {order_number} r{revision}")
        return FAILED
