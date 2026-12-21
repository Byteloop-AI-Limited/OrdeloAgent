"""Customer delivery-instruction updates: typed async wrappers over the claim, apply and mark-notified RPCs.

Phase 4 of the Ordelo WhatsApp support release. The peer (ordelo-wa-agent) calls rider_instruction_save,
the restaurant apps restaurant_rider_instruction_save; the database POSTs a
one-time ticket to /customer-support/rider-instructions (watomation/routers/customer_support_hooks.py), which calls these.
    . Supabase REST is synchronous, so each call runs in asyncio.to_thread over client_ordelo_service (service role).
    . Python function -> RPC:
        claim         -> rider_instruction_claim(p_ticket)
        apply         -> rider_instruction_apply(p_order_number, p_revision, p_notes, p_expected_kitchen)
        mark_notified -> rider_instruction_mark_notified(p_order_number, p_revision, p_dispatch_id)
    . claim returns {result: claimed, order_number, revision, text, kitchen_note, address, is_latest} | {result: not_found}.
      address is the order's checkout address JSON (with pin_precision), stored in web_order_request.address (keyed by
      order_number); null for orders without one. Python rebuilds notes with utils_common/web_ordering/delivery_notes.py.
    . inflight_dispatch_id reads delivery_inflight (table select, service role) so mark_notified records the dispatch the
      rider was shown; notify_rider only returns 'sent' | 'no_rider' | 'failed'.
    . Not wrapped here: rider_instruction_save (peer), restaurant_rider_instruction_save (restaurant apps), rider_instruction_acknowledge (rider Telegram callback ri1:).
    . Called by: watomation/routers/customer_support_hooks.py
  Classes/Functions:
    . InstructionClaim, claim, apply, mark_notified, inflight_dispatch_id

Database objects (ordelo_datamodels/ordering/rider_instruction_update.sql):
  . rider_instruction_update (table): one row per revision (read and written only through the RPCs)
  . rider_instruction_claim (function): claim -> {result: claimed|not_found, ...}
  . rider_instruction_apply (function): apply -> {result: applied|stale|kitchen_changed|too_late|not_found}
  . rider_instruction_mark_notified (function): mark_notified -> {result: marked|not_found}
  . delivery_inflight (table, dispatch/delivery_inflight.sql): read for the inflight dispatch id
(end of database objects)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from config import client_ordelo_service


@dataclass(frozen=True)
class InstructionClaim:
    result: str  # claimed | not_found
    order_number: str | None = None
    revision: int | None = None
    text: str = ""
    kitchen_note: str | None = None
    address: dict | None = None
    is_latest: bool = True

    @property
    def is_claimed(self) -> bool:
        return self.result == "claimed" and self.order_number is not None and self.revision is not None


async def _rpc(name: str, args: dict) -> Any:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    data = resp.data
    if not isinstance(data, dict) or "result" not in data:
        raise RuntimeError(f"unexpected {name} RPC response: {data!r}")
    return data


async def claim(ticket: str) -> InstructionClaim:
    """Claim the ticket once (the RPC clears it): the revision to apply and the parts of the notes."""
    d = await _rpc("rider_instruction_claim", {"p_ticket": ticket})
    if d["result"] != "claimed":
        return InstructionClaim(d["result"])
    return InstructionClaim(
        "claimed",
        order_number=d.get("order_number"),
        revision=int(d["revision"]) if d.get("revision") is not None else None,
        text=d.get("text") or "",
        kitchen_note=d.get("kitchen_note"),
        address=d.get("address") if isinstance(d.get("address"), dict) else None,
        is_latest=bool(d.get("is_latest", True)),
    )


async def apply(order_number: str, revision: int, notes: str, expected_kitchen: str | None) -> str:
    """Store the rebuilt notes; 'applied' | 'stale' | 'kitchen_changed' | 'too_late' | 'not_found'."""
    d = await _rpc(
        "rider_instruction_apply",
        {"p_order_number": order_number, "p_revision": revision, "p_notes": notes, "p_expected_kitchen": expected_kitchen},
    )
    return str(d["result"])


async def mark_notified(order_number: str, revision: int, dispatch_id: int | None) -> str:
    """Record that the rider was shown the revision; 'marked' | 'not_found'."""
    d = await _rpc(
        "rider_instruction_mark_notified",
        {"p_order_number": order_number, "p_revision": revision, "p_dispatch_id": dispatch_id},
    )
    return str(d["result"])


async def inflight_dispatch_id(order_number: str) -> int | None:
    """The dispatch currently inflight for the order, or None."""
    resp = await asyncio.to_thread(
        lambda: client_ordelo_service.table("delivery_inflight").select("dispatch_id").eq("order_number", order_number).limit(1).execute()
    )
    rows = resp.data or []
    return int(rows[0]["dispatch_id"]) if rows else None
