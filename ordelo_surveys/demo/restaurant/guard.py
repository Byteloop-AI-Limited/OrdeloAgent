"""
Restaurant guided demo live-work guard: is any order of this admin's restaurants still waiting for Accept or Decline?
    . /demo is refused, and a run in progress ends at its next tap, while this says 'awaiting' (plan decision 6). Orders already
      accepted or cooking do not block. The guard is a courtesy, not a lock: a real order can arrive between the check and the
      next bubble (every demo bubble carries a banner and uses dm1 buttons, never ord).
    . The rule lives in the database: t_admin_awaiting_order(p_tuid) reads delivery_summary and takeaway_summary for every
      restaurant on the admin's roster and uses the same public.t_order_card_status() the order card uses, within the last 60
      minutes. Read-only. This wrapper only shows the result.
    . RPC is DEFINED in: ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql
      (keep this list and that file's header in sync whenever either changes)
    . Python function -> RPC it calls:
        awaiting_order -> t_admin_awaiting_order(p_tuid)
    . Results: awaiting (count >= 1) | none | not_linked. Any other answer raises RuntimeError: a changed contract must be loud.
      The caller (ordelo_surveys/demo/restaurant/router.py) lets an error through, so the engine fails CLOSED: the person is told
      "Sorry, something went wrong" and nothing moves.
    . Uses client_ordelo_service: the RPC is service-role only (anon and authenticated are denied)
    . Supabase REST is synchronous, so the call runs in asyncio.to_thread (CLAUDE.md rule)
  Classes/Functions:
    . AwaitingOutcome
    . awaiting_order

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . t_admin_awaiting_order (function, ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql): calls (name passed to a helper)
(end of database objects)
"""

import asyncio
from dataclasses import dataclass
from typing import Any

from config import client_ordelo_service

AWAITING_RESULTS = frozenset({"awaiting", "none", "not_linked"})


@dataclass(frozen=True)
class AwaitingOutcome:
    result: str  # awaiting | none | not_linked
    count: int = 0  # orders awaiting a decision (0 unless result is awaiting)


def _outcome(data: Any) -> AwaitingOutcome:
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, str) or result not in AWAITING_RESULTS:
        raise RuntimeError(f"unexpected t_admin_awaiting_order RPC response: {data!r}")
    return AwaitingOutcome(result, int(data.get("count") or 0))


async def awaiting_order(tuid: int) -> AwaitingOutcome:
    resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc("t_admin_awaiting_order", {"p_tuid": tuid}).execute())
    return _outcome(resp.data)
