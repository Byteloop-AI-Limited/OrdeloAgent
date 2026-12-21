"""Customer-support escalation: typed async wrappers over the claim and record RPCs.

Phase 3 of the Ordelo WhatsApp support release (owner decision 4: Telegram only, restaurant-admin bot).
The peer (ordelo-wa-agent) raises a case through ordelo_wa_support_raise and the restaurant apps (ELAS, SFCS, BNAT)
through restaurant_support_raise, with one shared case rule; the database POSTs a one-time ticket to
/customer-support/overwatch-alert (watomation/routers/customer_support_hooks.py), which calls these wrappers.
    . Supabase REST is synchronous, so each call runs in asyncio.to_thread over client_ordelo_service (service role).
    . The ticket is the only authority; it claims once (the RPC clears it), so a replayed call finds nothing.
    . Python function -> RPC:
        claim  -> ordelo_wa_support_claim(p_ticket)
        record -> ordelo_wa_support_record(p_case_id, p_ok, p_failed)
    . Not wrapped here (app or operator SQL): ordelo_wa_support_raise, restaurant_support_raise, ordelo_wa_support_close, ordelo_wa_support_purge.
    . Called by: watomation/routers/customer_support_hooks.py
  Classes/Functions:
    . SupportRecipient, SupportCase, ClaimOutcome, claim, record

Database objects (ordelo_datamodels/notifications/ordelo_wa_support_case.sql):
  . ordelo_wa_support_case (table): the case rows (read and written only through the RPCs)
  . ordelo_wa_support_claim (function): claim -> {result: claimed|not_found, case, recipients}
  . ordelo_wa_support_record (function): record -> {result: recorded|not_found}
(end of database objects)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from config import client_ordelo_service


@dataclass(frozen=True)
class SupportRecipient:
    name: str | None
    tcid: int


@dataclass(frozen=True)
class SupportCase:
    case_id: str
    order_number: str | None
    category: str
    summary: str | None
    kind: str  # raise | reminder
    raised_at: str | None
    last_reminder_at: str | None
    stage: str | None
    restaurant: str | None


@dataclass(frozen=True)
class ClaimOutcome:
    result: str  # claimed | not_found
    case: SupportCase | None = None
    recipients: tuple[SupportRecipient, ...] = ()

    @property
    def is_claimed(self) -> bool:
        return self.result == "claimed" and self.case is not None


async def _rpc(name: str, args: dict) -> Any:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    data = resp.data
    if not isinstance(data, dict) or "result" not in data:
        raise RuntimeError(f"unexpected {name} RPC response: {data!r}")
    return data


async def claim(ticket: str) -> ClaimOutcome:
    """Claim the alert ticket once: the case to announce and the overwatch Telegram recipients."""
    data = await _rpc("ordelo_wa_support_claim", {"p_ticket": ticket})
    if data["result"] != "claimed":
        return ClaimOutcome(data["result"])
    c = data.get("case") or {}
    case = SupportCase(
        case_id=str(c["case_id"]),
        order_number=c.get("order_number"),
        category=c.get("category") or "other",
        summary=c.get("summary"),
        kind=c.get("kind") or "raise",
        raised_at=c.get("raised_at"),
        last_reminder_at=c.get("last_reminder_at"),
        stage=c.get("stage"),
        restaurant=c.get("restaurant"),
    )
    recipients = tuple(
        SupportRecipient(r.get("name"), int(r["tcid"])) for r in (data.get("recipients") or []) if r.get("tcid") is not None
    )
    return ClaimOutcome("claimed", case, recipients)


async def record(case_id: str, ok: int, failed: int) -> str:
    """Add the send counts to the case; returns the RPC result ('recorded' | 'not_found')."""
    data = await _rpc("ordelo_wa_support_record", {"p_case_id": case_id, "p_ok": ok, "p_failed": failed})
    return str(data["result"])
