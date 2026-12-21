"""
Payment events inbox and capture ledger wrappers (plan M2, ADR-0004, OA-3).

Stripe posts ``checkout.session.completed`` straight to Ordelo's
``/payment-hooks/payment-complete``, unsigned (D23). This module turns that
body into a ``PaymentAuthorisedEvent`` and applies it at most once through the
``record_payment_authorised`` SQL function, which logs the event and moves the
order from ``requires_payment`` to ``requires_capture`` in one transaction.
It also wraps the service-role capture ledger RPCs defined in
``ordelo_datamodels/payment/record_payment_capture.sql``.

  . The event id is Stripe's ``id``; bodies without one (restaurant-agents
    ``/paid3100``, the test route) use ``authorised:<order_id>``, so they are
    still de-duplicated per order.
  . Event types other than ``checkout.session.completed`` are ignored.
  . Only non-personal fields are stored in ``payment_event.payload``.
  . Capture ledger RPCs use ``client_ordelo_service`` via ``asyncio.to_thread``
    and never touch ``food_order.payment_status``.

Functions/Classes:
  . PaymentAuthorisedEvent - parsed authorisation
  . PaymentOutcome - result of applying one
  . CaptureRecordOutcome - result of recording a capture ledger step
  . CaptureState - current capture state reported by the ledger
  . parse_payment_complete - body -> event (None when the type is ignored)
  . record_payment_authorised - apply an event via the SQL function
  . record_payment_capture - call record_payment_capture RPC
  . payment_capture_state - call payment_capture_state RPC

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . record_payment_authorised (function, ordelo_datamodels/payment/record_payment_authorised.sql): calls, calls (name passed to a helper)
  . record_payment_capture (function, ordelo_datamodels/payment/record_payment_capture.sql): called by record_payment_capture via client_ordelo_service
  . payment_capture_state (function, ordelo_datamodels/payment/record_payment_capture.sql): called by payment_capture_state via client_ordelo_service
(end of database objects)
"""

import asyncio
from dataclasses import dataclass, field
from typing import Any, Optional

from config import client_ordelo, client_ordelo_service, logger

CHECKOUT_SESSION_COMPLETED = "checkout.session.completed"

APPLIED = "applied"
DUPLICATE = "duplicate"
REJECTED_STATE = "rejected_state"
UNKNOWN_ORDER = "unknown_order"

CAPTURE_REQUESTED = "capture_requested"
CAPTURE_SUCCEEDED = "capture_succeeded"
CAPTURE_FAILED = "capture_failed"

RECORDED = "recorded"
INVALID = "invalid"

CAPTURE_STATE_NONE = "none"
CAPTURE_STATE_REQUESTED = "requested"
CAPTURE_STATE_SUCCEEDED = "succeeded"
CAPTURE_STATE_FAILED = "failed"


@dataclass(frozen=True)
class PaymentAuthorisedEvent:
    provider_event_id: str
    order_id: str
    payment_intent_id: Optional[str] = None
    amount_pence: Optional[int] = None
    payload: dict = field(default_factory=dict)


@dataclass(frozen=True)
class PaymentOutcome:
    outcome: str
    order: Optional[dict] = None
    payment_status: Optional[str] = None

    @property
    def applied(self) -> bool:
        return self.outcome == APPLIED


@dataclass(frozen=True)
class CaptureRecordOutcome:
    result: str

    @property
    def recorded(self) -> bool:
        return self.result == RECORDED

    @property
    def duplicate(self) -> bool:
        return self.result == DUPLICATE


@dataclass(frozen=True)
class CaptureState:
    result: str
    requested_at: Optional[str] = None


def parse_payment_complete(body: dict[str, Any]) -> Optional[PaymentAuthorisedEvent]:
    """Parse a payment-complete body.

    Returns None for a Stripe event type other than checkout.session.completed.
    Raises ValueError when the body has no ``data.object.metadata.orderID``.
    """
    event_type = body.get("type")
    if event_type is not None and event_type != CHECKOUT_SESSION_COMPLETED:
        return None

    obj = (body.get("data") or {}).get("object") or {}
    order_id = (obj.get("metadata") or {}).get("orderID")
    if not order_id:
        raise ValueError("payment-complete body has no data.object.metadata.orderID")

    payment_intent = obj.get("payment_intent")
    if isinstance(payment_intent, dict):
        payment_intent = payment_intent.get("id")
    amount_total = obj.get("amount_total")

    provider_event_id = body.get("id") or f"authorised:{order_id}"
    payload = {
        "type": event_type,
        "session_id": obj.get("id"),
        "source": "stripe" if body.get("id") else "ordelo_or_test",
    }
    return PaymentAuthorisedEvent(
        provider_event_id=provider_event_id,
        order_id=order_id,
        payment_intent_id=payment_intent,
        amount_pence=amount_total if isinstance(amount_total, int) else None,
        payload=payload,
    )


async def record_payment_authorised(evt: PaymentAuthorisedEvent) -> PaymentOutcome:
    """Apply ``evt`` at most once. Raises if the database call itself fails."""
    response = await asyncio.to_thread(
        lambda: client_ordelo.rpc(
            "record_payment_authorised",
            {
                "p_provider_event_id": evt.provider_event_id,
                "p_order_id": evt.order_id,
                "p_payment_intent_id": evt.payment_intent_id,
                "p_amount_pence": evt.amount_pence,
                "p_payload": evt.payload,
            },
        ).execute()
    )
    result = response.data or {}
    outcome = PaymentOutcome(
        outcome=result.get("outcome", ""),
        order=result.get("order"),
        payment_status=result.get("payment_status"),
    )
    logger.info(
        f"payment event {evt.provider_event_id} order={evt.order_id}: {outcome.outcome}"
        + (f" (payment_status={outcome.payment_status})" if outcome.payment_status else "")
    )
    return outcome


async def record_payment_capture(
    order_number: str,
    kind: str,
    operation_key: str,
    payload: Optional[dict[str, Any]] = None,
) -> CaptureRecordOutcome:
    """Record one capture step via the service-role RPC. Raises if the DB call fails."""
    response = await asyncio.to_thread(
        lambda: client_ordelo_service.rpc(
            "record_payment_capture",
            {
                "p_order_number": order_number,
                "p_kind": kind,
                "p_operation_key": operation_key,
                "p_payload": payload if payload is not None else {},
            },
        ).execute()
    )
    result = response.data or {}
    outcome = CaptureRecordOutcome(result=result.get("result", ""))
    logger.info(
        f"payment capture ledger order={order_number} kind={kind} key={operation_key}: {outcome.result}"
    )
    return outcome


async def payment_capture_state(order_number: str) -> CaptureState:
    """Read the order's capture state from the ledger via the service-role RPC."""
    response = await asyncio.to_thread(
        lambda: client_ordelo_service.rpc(
            "payment_capture_state",
            {"p_order_number": order_number},
        ).execute()
    )
    result = response.data or {}
    return CaptureState(
        result=result.get("result", ""),
        requested_at=result.get("requested_at"),
    )
