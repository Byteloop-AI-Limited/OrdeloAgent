"""
Failed Delivery follow-up reconciler and typed RPC wrappers.
    . Drives the two post-record sides of a Failed Delivery (ADR-0038): releasing the customer from the restaurant app
      and notifying/closing the exact rider thread.
    . Calls only the service-role RPCs defined in ordelo_datamodels/dispatch/delivery_failure.sql via asyncio.to_thread.
    . Python function -> SQL function mapping:
        pending        -> delivery_failure_pending(p_limit)
        mark           -> delivery_failure_mark(p_event_key, p_step)              marked | already_marked | not_found
        claim_notice   -> delivery_failure_claim_notice(p_event_key, p_notice)    claimed | already_claimed | not_found
        finish_notice  -> delivery_failure_finish_notice(p_event_key, p_notice, p_ok)  finished | not_found
        claim_alerts   -> delivery_failure_claim_alerts()
    . Customer release repeats on every sweep until the restaurant app returns HTTP 200 with {"result": "not_retained"};
      'released', 404, 409, 5xx and timeouts stay pending for the next sweep.
    . Web orders never call a restaurant app.
    . Rider notice is claimed at most once; even if the agent turn fails, the job card is redrawn, the rider menu is
      synced, and only that dispatch's exact thread is closed before marking 'rider_closed'. A failed thread close leaves
      the row pending.
    . Stuck steps returned by delivery_failure_claim_alerts() are sent once to Overwatch via alert_ops.
  Classes/Functions:
    . FailedDeliveryRow, FailedDeliveryAlert
    . pending, mark, claim_notice, finish_notice, claim_alerts
    . reconcile_failed_deliveries

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . delivery_failure_pending (function, ordelo_datamodels/dispatch/delivery_failure.sql): calls (RPC)
  . delivery_failure_mark (function, ordelo_datamodels/dispatch/delivery_failure.sql): calls (RPC)
  . delivery_failure_claim_notice (function, ordelo_datamodels/dispatch/delivery_failure.sql): calls (RPC)
  . delivery_failure_finish_notice (function, ordelo_datamodels/dispatch/delivery_failure.sql): calls (RPC)
  . delivery_failure_claim_alerts (function, ordelo_datamodels/dispatch/delivery_failure.sql): calls (RPC)
(end of database objects)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from loguru import logger

from channels.telegram.ops_alerts import alert_ops
from config.params import get_restaurant_webhook_url_async

WEBHOOK_TIMEOUT_SECS = 5.0
StepName = Literal["customer_released", "rider_closed"]
NoticeName = Literal["customer", "rider"]

_RIDER_CUE = (
    "Factual update: operations recorded this delivery (order {order_number}, dispatch {dispatch_id}) "
    "as not delivered (reason: {reason}). The job is now closed. "
    "Tell the rider clearly in one short message that operations recorded this delivery as not delivered "
    "and that the job is closed."
)


@dataclass(frozen=True)
class FailedDeliveryRow:
    event_key: str
    order_number: str
    dispatch_id: int
    reason: str
    web: bool
    customer_released_at: str | None
    customer_notice_status: str
    rider_closed_at: str | None
    rider_notice_status: str
    rider_id: str | None
    thread_id: str | None
    delivery_summary: dict[str, Any] | None


@dataclass(frozen=True)
class FailedDeliveryAlert:
    event_key: str
    order_number: str
    dispatch_id: int
    kind: str


def _service_client():
    from config import client_ordelo_service

    return client_ordelo_service


async def _rpc(name: str, params: dict[str, Any] | None = None) -> Any:
    client = _service_client()
    resp = await asyncio.to_thread(lambda: client.rpc(name, params or {}).execute())
    return resp.data


def _parse_row(raw: dict[str, Any]) -> FailedDeliveryRow:
    return FailedDeliveryRow(
        event_key=raw["event_key"],
        order_number=raw["order_number"],
        dispatch_id=int(raw["dispatch_id"]),
        reason=raw["reason"],
        web=bool(raw.get("web")),
        customer_released_at=raw.get("customer_released_at"),
        customer_notice_status=raw.get("customer_notice_status") or "pending",
        rider_closed_at=raw.get("rider_closed_at"),
        rider_notice_status=raw.get("rider_notice_status") or "pending",
        rider_id=raw.get("rider_id"),
        thread_id=raw.get("thread_id"),
        delivery_summary=raw.get("delivery_summary"),
    )


def _parse_alert(raw: dict[str, Any]) -> FailedDeliveryAlert:
    return FailedDeliveryAlert(
        event_key=raw["event_key"],
        order_number=raw["order_number"],
        dispatch_id=int(raw["dispatch_id"]),
        kind=raw["kind"],
    )


async def pending(limit: int = 20) -> list[FailedDeliveryRow]:
    data = await _rpc("delivery_failure_pending", {"p_limit": limit})
    if not isinstance(data, list):
        return []
    return [_parse_row(item) for item in data]


async def mark(event_key: str, step: StepName) -> str:
    data = await _rpc("delivery_failure_mark", {"p_event_key": event_key, "p_step": step})
    return str(data.get("result") or "unknown") if isinstance(data, dict) else "unknown"


async def claim_notice(event_key: str, notice: NoticeName) -> str:
    data = await _rpc(
        "delivery_failure_claim_notice",
        {"p_event_key": event_key, "p_notice": notice},
    )
    return str(data.get("result") or "unknown") if isinstance(data, dict) else "unknown"


async def finish_notice(event_key: str, notice: NoticeName, ok: bool) -> str:
    data = await _rpc(
        "delivery_failure_finish_notice",
        {"p_event_key": event_key, "p_notice": notice, "p_ok": bool(ok)},
    )
    return str(data.get("result") or "unknown") if isinstance(data, dict) else "unknown"


async def claim_alerts() -> list[FailedDeliveryAlert]:
    data = await _rpc("delivery_failure_claim_alerts")
    if not isinstance(data, list):
        return []
    return [_parse_alert(item) for item in data]


async def _post_customer_failed(row: FailedDeliveryRow) -> bool:
    """POST the failed-delivery hook; return True only on HTTP 200 with result='not_retained'."""
    rest_ref = row.order_number.split("-")[0]
    url = await get_restaurant_webhook_url_async(rest_ref, "delivery-failed")
    payload = {
        **(row.delivery_summary or {}),
        "dispatch_id": row.dispatch_id,
        "event_key": row.event_key,
        "reason": row.reason,
    }
    try:
        async with httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT_SECS, follow_redirects=False) as client:
            resp = await client.post(url, json=payload)
    except Exception as exc:
        logger.warning(
            "failed_delivery: customer hook error event_key={} order={} error_type={}",
            row.event_key,
            row.order_number,
            type(exc).__name__,
        )
        return False

    if resp.status_code != 200:
        logger.info(
            "failed_delivery: customer hook pending event_key={} order={} status={}",
            row.event_key,
            row.order_number,
            resp.status_code,
        )
        return False

    try:
        body = resp.json()
    except Exception:
        return False
    return isinstance(body, dict) and body.get("result") == "not_retained"


async def _read_card_state(thread_id: str) -> tuple[str | None, str | None]:
    """Best-effort read of (reply_to_msg_id, rider_name) from the dispatch's checkpoint."""
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        from config import pg_settings
        from ordelo.agents.agent_runner import builder

        pool = await pg_settings.get_pool()
        graph = builder.compile(checkpointer=AsyncPostgresSaver(pool))
        snap = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        values = getattr(snap, "values", None) or {}
        return values.get("reply_to_msg_id"), values.get("rider_name")
    except Exception:
        logger.warning("failed_delivery: could not read card state for thread={}", thread_id)
        return None, None


async def _close_rider_side(row: FailedDeliveryRow) -> bool:
    """Notify (at most once), redraw card, sync menu, close exact thread, mark rider_closed.

    Returns True when rider_closed was marked. A thread-close failure returns False so the row stays pending.
    """
    if not row.thread_id:
        await mark(row.event_key, "rider_closed")
        return True

    claim = await claim_notice(row.event_key, "rider")
    if claim == "claimed":
        ok = False
        try:
            from ordelo.agents.agent_runner import run_rider_agent_w_custom_msg

            result = await run_rider_agent_w_custom_msg(
                recipient=row.rider_id,
                thread_id=row.thread_id,
                dispatch_id=row.dispatch_id,
                system_msg=_RIDER_CUE.format(
                    order_number=row.order_number,
                    dispatch_id=row.dispatch_id,
                    reason=row.reason,
                ),
            )
            ok = result is not None
        except Exception as exc:
            logger.error(
                "failed_delivery: rider notice failed event_key={} thread={} error_type={}",
                row.event_key,
                row.thread_id,
                type(exc).__name__,
            )
            ok = False
        try:
            await finish_notice(row.event_key, "rider", ok)
        except Exception as exc:
            logger.error(
                "failed_delivery: finish_notice failed event_key={} error_type={}",
                row.event_key,
                type(exc).__name__,
            )

    # Best-effort card redraw and menu sync never block closing the exact thread.
    try:
        from ordelo import rider_job_card
        from ordelo.rider_messaging import for_dispatch

        card_ref, rider_name = await _read_card_state(row.thread_id)
        messenger = await for_dispatch(row.dispatch_id, rider_id=row.rider_id)
        await rider_job_card.redraw(messenger, card_ref, row.dispatch_id, rider_name=rider_name)
    except Exception as exc:
        logger.warning(
            "failed_delivery: card redraw failed event_key={} error_type={}",
            row.event_key,
            type(exc).__name__,
        )

    if row.rider_id:
        try:
            from channels.telegram.rider.commands import sync_rider_menu

            await sync_rider_menu(row.rider_id)
        except Exception as exc:
            logger.warning(
                "failed_delivery: menu sync failed event_key={} error_type={}",
                row.event_key,
                type(exc).__name__,
            )

    # Close exactly this dispatch's thread; if it fails, leave the row pending for the next sweep.
    from ordelo.agents import rider_threads

    await rider_threads.close(row.thread_id)
    await mark(row.event_key, "rider_closed")
    return True


async def _send_alerts() -> int:
    sent = 0
    alerts = await claim_alerts()
    for alert in alerts:
        text = (
            f"⚠️ Failed Delivery step stuck · order {alert.order_number} · "
            f"dispatch {alert.dispatch_id} · step {alert.kind} ({alert.event_key}). "
            "Please check and follow up."
        )
        await alert_ops(text)
        sent += 1
    return sent


async def reconcile_failed_deliveries(limit: int = 20) -> dict[str, int]:
    """Reconcile pending Failed Delivery rows and emit one-shot Overwatch alerts."""
    summary = {"pending": 0, "customer_released": 0, "rider_closed": 0, "alerts": 0, "errors": 0}
    rows = await pending(limit=limit)
    summary["pending"] = len(rows)

    for row in rows:
        try:
            if not row.web and not row.customer_released_at:
                if await _post_customer_failed(row):
                    await mark(row.event_key, "customer_released")
                    summary["customer_released"] += 1
            if not row.rider_closed_at:
                if await _close_rider_side(row):
                    summary["rider_closed"] += 1
        except Exception as exc:
            summary["errors"] += 1
            logger.error(
                "failed_delivery: row error event_key={} order={} error_type={}",
                row.event_key,
                row.order_number,
                type(exc).__name__,
            )

    try:
        summary["alerts"] = await _send_alerts()
    except Exception as exc:
        summary["errors"] += 1
        logger.error("failed_delivery: alert sweep failed error_type={}", type(exc).__name__)

    return summary
