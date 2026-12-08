"""One order at a time per chat: is the chat behind a shopping link busy with an order? (ADR 0030)

status(entry) is the only function. It hashes the link's entry token (sha256 hex) and asks the Ordelo WA peer:

    status() -> peer POST {ORDELO_WA_APP_URL}/entry-status {"token_hash": "<64 hex>"}
             -> restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/app.py entry_status()
             -> SQL ordelo_wa_entry_destination(text) (ordelo_datamodels/ordering/ordelo_wa_entry.sql)
             -> the peer's own thread state (retain_thread), never order rows (D2).

OrdeloAgent never reads peer checkpoints and the customer's phone number never leaves the database or the peer.
Fail open (D4): any exception, a non-200 answer or a malformed body is "clear", logged with the error type only.
The token and its hash are never logged.

Callers: watomation/routers/web_hooks.py POST /web/entry/status (the storefront's link-open check) and
utils_common/web_ordering/web_checkout.py start() (the 409 order_in_progress gate).
"""

import asyncio
import re
from dataclasses import asdict, dataclass
from hashlib import sha256

import httpx
from loguru import logger

from utils_common.ordelo_wa.app_url import get_ordelo_wa_app_url_async

TIMEOUT = 2.0
_DIGITS = re.compile(r"[1-9][0-9]{6,14}")


@dataclass(frozen=True)
class EntryStatus:
    result: str  # "in_progress" | "clear"
    order_number: str | None = None
    whatsapp_url: str | None = None

    def as_dict(self) -> dict:
        return {"result": "clear"} if self.result != "in_progress" else asdict(self)


CLEAR = EntryStatus("clear")


async def _ask(token_hash: str) -> tuple[EntryStatus, str]:
    base = await get_ordelo_wa_app_url_async()
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.post(f"{base}/entry-status", json={"token_hash": token_hash})
    if response.status_code != 200:
        return CLEAR, f"http_{response.status_code}"
    try:
        body = response.json()
    except ValueError:
        return CLEAR, "bad_body"
    if not isinstance(body, dict) or body.get("result") not in ("in_progress", "clear"):
        return CLEAR, "bad_body"
    if body["result"] == "clear":
        return CLEAR, "ok"
    order_number, number = body.get("order_number"), body.get("chat_number")
    return EntryStatus(
        "in_progress",
        order_number if isinstance(order_number, str) and order_number else None,
        f"https://wa.me/{number}" if isinstance(number, str) and _DIGITS.fullmatch(number) else None,
    ), "ok"


async def status(entry: str) -> EntryStatus:
    """Return in_progress (with the order number and the chat's wa.me link) or clear; never raises."""
    try:
        # The whole check, URL lookup included, stays inside the 2 s budget.
        result, reason = await asyncio.wait_for(_ask(sha256(entry.encode()).hexdigest()), TIMEOUT)
    except Exception as exc:  # fail open: the customer is let through
        result, reason = CLEAR, type(exc).__name__
    log = logger.info if reason == "ok" else logger.warning
    log("ordelo_wa entry_status result={} reason={}", result.result, reason)
    return result
