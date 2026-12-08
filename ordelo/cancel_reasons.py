"""
Rider cancel reasons (plans/telegram-rider-cancel-job-card-plan.md D4, D5, D7d).
    . Typed wrapper over two SQL functions (RPC pattern, CLAUDE.md). The rules live in the database; a reason is chosen from
      fixed buttons, never free text, and is recorded after the cancel, with no agent and no thread.
    . RPCs are DEFINED in: ordelo_datamodels/dispatch/rider_cancel_reason.sql
      (keep this list and that file's header in sync whenever either changes)
    . Python function -> RPC it calls:
        reasons -> rider_cancel_reasons()                                          the reasons in display order
        record  -> rider_cancel_reason_set(p_dispatch_id, p_rider_id, p_code)      store the chosen label, first reason wins
    . Config behind reasons(): ordelo_config key RIDER_CANCEL_REASONS (JSON object code -> label); a missing key behaves
      like the seed in the SQL file. reasons() never raises: if the RPC fails it returns DEFAULT_REASONS so the buttons draw.
    . record() raises when the RPC fails or answers without a "result" (callers map that to their "trouble" text). On RECORDED
      only, it sends the overwatch follow-up line (D7d, R22); a repeated tap (ALREADY_SET) sends nothing.
    . Called by: channels/telegram/rider/jobs.py (rr1 reason taps), watomation/on_callback_wa_handler.py (WhatsApp list reply),
      ordelo/rider_job_card.py (reason buttons)
    . Uses client_ordelo_service (service-role only RPCs) inside asyncio.to_thread
    . Tests: tests/ordelo/test_cancel_reasons.py (fake: tests/ordelo/fake_cancel_reasons.py), tests/sql/test_rider_cancel_reason_sql.py
  Classes/Functions:
    . CancelReason, ReasonOutcome, CancelReasonStore, SupabaseCancelReasonStore
    . reasons, record
    . DEFAULT_REASONS
    . RECORDED, ALREADY_SET, NOT_YOURS, NOT_CANCELLED, UNKNOWN_CODE, NOT_FOUND (results of record)

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . rider_cancel_reasons (function, ordelo_datamodels/dispatch/rider_cancel_reason.sql): calls (name passed to a helper)
  . rider_cancel_reason_set (function, ordelo_datamodels/dispatch/rider_cancel_reason.sql): calls (name passed to a helper)
(end of database objects)
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from loguru import logger

from channels.telegram.ops_alerts import alert_ops, mask
from config import client_ordelo_service

# record results: recorded | already_set | not_yours | not_cancelled | unknown_code | not_found
RECORDED, ALREADY_SET, NOT_YOURS, NOT_CANCELLED, UNKNOWN_CODE, NOT_FOUND = (
    "recorded", "already_set", "not_yours", "not_cancelled", "unknown_code", "not_found")


@dataclass(frozen=True)
class CancelReason:
    code: str
    label: str


@dataclass(frozen=True)
class ReasonOutcome:
    result: str
    dispatch_id: int
    order_number: str | None = None
    code: str | None = None
    label: str | None = None


# The D4 list, the same as the default inside rider_cancel_reasons(). Used only when the RPC fails.
DEFAULT_REASONS: tuple[CancelReason, ...] = (
    CancelReason("vehicle", "Vehicle problem"),
    CancelReason("far", "Too far / wrong area"),
    CancelReason("personal", "Personal emergency"),
    CancelReason("restaurant", "Restaurant delay"),
    CancelReason("other", "Something else"),
)


class CancelReasonStore(Protocol):
    async def reasons(self) -> list[CancelReason]: ...

    async def record(self, dispatch_id: int, rider_id: str, code: str) -> ReasonOutcome: ...


class SupabaseCancelReasonStore:
    """The two RPCs through client_ordelo_service (Supabase REST is synchronous, so each call runs in a thread)."""

    async def _rpc(self, name: str, args: dict) -> Any:
        resp = await asyncio.to_thread(lambda: client_ordelo_service.rpc(name, args).execute())
        return resp.data

    async def reasons(self) -> list[CancelReason]:
        data = await self._rpc("rider_cancel_reasons", {})
        if not isinstance(data, list):
            raise RuntimeError(f"unexpected rider_cancel_reasons response: {data!r}")
        return [CancelReason(str(r["code"]), str(r["label"])) for r in data]

    async def record(self, dispatch_id: int, rider_id: str, code: str) -> ReasonOutcome:
        data = await self._rpc("rider_cancel_reason_set",
                               {"p_dispatch_id": dispatch_id, "p_rider_id": rider_id, "p_code": code})
        if not isinstance(data, dict) or "result" not in data:
            raise RuntimeError(f"unexpected rider_cancel_reason_set response: {data!r}")
        return ReasonOutcome(data["result"], int(data.get("dispatch_id", dispatch_id)), data.get("order_number"),
                             data.get("code"), data.get("label"))


async def reasons(store: CancelReasonStore | None = None) -> list[CancelReason]:
    """The reasons in display order. Never raises: on any failure (or an empty answer) the default list is returned."""
    try:
        got = await (store or SupabaseCancelReasonStore()).reasons()
        if got:
            return got
    except Exception:
        logger.exception("cancel reasons: could not read the list, using the defaults")
    return list(DEFAULT_REASONS)


async def record(dispatch_id: int, rider_id: str, code: str, *, store: CancelReasonStore | None = None,
                 alert: Callable[[str], Awaitable[None]] | None = None) -> ReasonOutcome:
    """Record the rider's chosen reason. Raises if the RPC fails. The overwatch line goes out on RECORDED only."""
    out = await (store or SupabaseCancelReasonStore()).record(dispatch_id, rider_id, code)
    if out.result == RECORDED:
        text = (f"📝 Cancel reason · order {out.order_number} · dispatch {out.dispatch_id} · {mask(rider_id)}: {out.label}")
        try:
            await (alert or alert_ops)(text)
        except Exception:
            logger.exception(f"cancel reasons: ops alert failed: {text}")
    return out
