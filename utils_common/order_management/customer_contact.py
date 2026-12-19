"""
Customer contact for Ordelo orders: the rider's Contact Customer button and the restaurant's audited Contact reveal.
    . Thin async wrapper over the SQL functions (RPCs). The rules (who may see it, where the phone came from, the
      24 h window, the audit) live in the database, not here (ADR 0025, ADR 0026).
    . RPCs are DEFINED in:
        ordelo_datamodels/ordering/customer_contact.sql                       (rider_customer_contact, order_customer_contact)
        ordelo_datamodels/restaurant_admin/customer_contact_reveal.sql        (t_contact_reveal, t_contact_reveal_delivered)
      (keep this list and those files' headers in sync whenever either changes)
    . Python function -> RPC it calls:
        rider_customer_contact -> rider_customer_contact(p_dispatch_id, p_rider_id)
                                  result ok | not_assigned | no_contact | not_found
        reveal_contact         -> t_contact_reveal(p_bot_key, p_tg_user_id, p_order_number)
                                  result ok | not_authorised | not_ordelo | no_receipt | expired | no_contact | not_found;
                                  writes one audit row on every call and returns its audit_id
        reveal_delivered       -> t_contact_reveal_delivered(p_audit_id, p_delivered)
                                  records whether the private message carrying a revealed contact was delivered
    . Called by: ordelo/agents/rider_agent.py (Contact Customer tool), channels/telegram/rest_admin/receipts (Receipts.reveal)
    . Uses client_ordelo_service: all three RPCs are service-role only (anon is denied)
    . Supabase REST is synchronous, so every call runs in asyncio.to_thread (CLAUDE.md rule)
    . phone is E.164 digits without '+'; phone_source says where it came from ('checkout' or 'whatsapp_number')
  Classes/Functions:
    . CustomerContact
    . RiderContactOutcome
    . RevealOutcome
    . rider_customer_contact
    . reveal_contact
    . reveal_delivered

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . rider_customer_contact (function, ordelo_datamodels/ordering/customer_contact.sql): calls (name passed to a helper)
  . t_contact_reveal (function, ordelo_datamodels/restaurant_admin/customer_contact_reveal.sql): calls (name passed to a helper)
  . t_contact_reveal_delivered (function, ordelo_datamodels/restaurant_admin/customer_contact_reveal.sql): calls (name passed to a helper)
(end of database objects)
"""

import asyncio
from dataclasses import dataclass
from typing import Any, Literal

from config import client_ordelo_service

PhoneSource = Literal["checkout", "whatsapp_number"]

RIDER_RESULTS = frozenset({"ok", "not_assigned", "no_contact", "not_found"})
REVEAL_RESULTS = frozenset({"ok", "not_authorised", "not_ordelo", "no_receipt", "expired", "no_contact", "not_found"})


@dataclass(frozen=True)
class CustomerContact:
    name: str | None
    phone: str  # E.164 digits, no '+'
    phone_source: PhoneSource


@dataclass(frozen=True)
class RiderContactOutcome:
    result: str
    order_number: str | None = None
    contact: CustomerContact | None = None  # set only when result == 'ok'


@dataclass(frozen=True)
class RevealOutcome:
    result: str
    audit_id: int | None = None
    contact: CustomerContact | None = None  # set only when result == 'ok'


async def _rpc(name: str, args: dict) -> Any:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
    return resp.data


def _checked(data: Any, allowed: frozenset[str], rpc: str) -> dict:
    if not isinstance(data, dict) or data.get("result") not in allowed:
        # Never put the payload in the message: it can hold a name and phone, and errors reach the logs.
        got = data.get("result") if isinstance(data, dict) else type(data).__name__
        raise RuntimeError(f"unexpected {rpc} RPC response (result={got!r})")
    return data


def _contact(data: dict) -> CustomerContact:
    phone = data.get("phone")
    if not phone:
        raise RuntimeError("contact RPC said ok without a phone")
    return CustomerContact(data.get("name") or None, str(phone), data.get("phone_source") or "whatsapp_number")


async def rider_customer_contact(dispatch_id: int, rider_id: str) -> RiderContactOutcome:
    data = _checked(
        await _rpc("rider_customer_contact", {"p_dispatch_id": dispatch_id, "p_rider_id": rider_id}),
        RIDER_RESULTS, "rider_customer_contact",
    )
    return RiderContactOutcome(
        data["result"], data.get("order_number"), _contact(data) if data["result"] == "ok" else None
    )


async def reveal_contact(bot_key: str, tg_user_id: int, order_number: str) -> RevealOutcome:
    data = _checked(
        await _rpc("t_contact_reveal", {"p_bot_key": bot_key, "p_tg_user_id": tg_user_id, "p_order_number": order_number}),
        REVEAL_RESULTS, "t_contact_reveal",
    )
    return RevealOutcome(data["result"], data.get("audit_id"), _contact(data) if data["result"] == "ok" else None)


async def reveal_delivered(audit_id: int, delivered: bool) -> None:
    await _rpc("t_contact_reveal_delivered", {"p_audit_id": audit_id, "p_delivered": delivered})
