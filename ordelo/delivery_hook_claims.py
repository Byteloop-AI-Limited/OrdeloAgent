"""
Once-per-order claims for delivery webhooks that the database may fire more than once.
    . Thin async wrapper over the SQL function (RPC). The logic lives in the database, not here.
    . RPC and table are DEFINED in: ordelo_datamodels/delivery/delivery_hook_claim.sql
      (keep this list and that file's header in sync whenever either changes)
    . Python function -> RPC it calls:
        claim_delivery_hook -> claim_delivery_hook(p_order_number, p_hook)   {result: claimed | duplicate | bad_input}
    . Why: trigger_delivery_summary_timedout POSTs with a synchronous http_post inside the process_delivery cron
      transaction. A slow answer rolls that transaction back and the next tick re-fires the webhook, while the app
      still finishes the earlier request (ELAS-GKSH-28, 2026-12-11: "No rider found" sent 12 times).
    . Fails open: if the RPC call errors, the claim reports should_run=True (a duplicate notice is better than a
      kitchen that is never told the order is cancelled). bad_input also runs, for the same reason.
    . Called by: watomation/routers/delivery_hooks.py (handle_no_rider_found)
    . Uses client_ordelo_service: the RPC is service-role only (anon is denied)
    . Supabase REST is synchronous, so the call runs in asyncio.to_thread (CLAUDE.md rule)
  Classes/Functions:
    . HookClaim
    . claim_delivery_hook

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . claim_delivery_hook (function, ordelo_datamodels/delivery/delivery_hook_claim.sql): calls (name passed to a helper)
(end of database objects)
"""

import asyncio
from dataclasses import dataclass

from config import client_ordelo_service, logger

NO_RIDER_FOUND = "no_rider_found"


@dataclass(frozen=True)
class HookClaim:
    result: str  # claimed | duplicate | bad_input | error (the RPC call failed)

    @property
    def should_run(self) -> bool:
        """Only a confirmed duplicate is skipped; every other outcome runs (fail open)."""
        return self.result != "duplicate"


async def claim_delivery_hook(order_number: str, hook: str) -> HookClaim:
    def _call():
        return client_ordelo_service.rpc(
            "claim_delivery_hook", {"p_order_number": order_number, "p_hook": hook}
        ).execute()

    try:
        data = (await asyncio.to_thread(_call)).data
        result = data.get("result") if isinstance(data, dict) else None
    except Exception:
        logger.exception(f"claim_delivery_hook({order_number}, {hook}) failed; running anyway")
        return HookClaim("error")
    if result not in ("claimed", "duplicate", "bad_input"):
        logger.error(f"claim_delivery_hook({order_number}, {hook}) returned {data!r}; running anyway")
        return HookClaim("error")
    return HookClaim(result)
