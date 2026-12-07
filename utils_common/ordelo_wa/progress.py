"""Order-page invitations and peer wakeups.

SQL owns invitations, progress state, and delivery claims (notifications/ordelo_wa_progress.sql).
Wakeups pass a random delivery ticket; customer data stays in the peer's service-role RPC.
"""

import re
import secrets
from urllib.parse import urlencode

import httpx
import psycopg
from loguru import logger

from utils_common.ordelo_wa.app_url import get_ordelo_wa_app_url_async
from utils_common.web_ordering.common import WebError, one, query
from utils_common.web_ordering.order_access import digest, verify


async def available(order_number: str) -> bool:
    try:
        row = await one("SELECT public.ordelo_wa_progress_enabled(%s) AS enabled", (order_number,))
    except psycopg.errors.UndefinedFunction:
        return False  # compatible while the additive expansion is absent
    return bool(row and row["enabled"])


async def invite(order_number: str, page_token: str) -> str:
    grant = await verify(page_token, order_number)
    if grant["detail_level"] != "full":
        raise WebError("forbidden", 403)
    if not await available(order_number):
        raise WebError("whatsapp_updates_unavailable", 404)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{await get_ordelo_wa_app_url_async()}/web-chat")
            response.raise_for_status()
            number = response.json()["number"]
            if not isinstance(number, str) or not re.fullmatch(r"[1-9][0-9]{6,14}", number):
                raise ValueError("Invalid peer number")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise WebError("whatsapp_updates_unavailable", 503) from None
    token = secrets.token_urlsafe(32)
    row = await one(
        "SELECT public.ordelo_wa_issue_invitation(%s, %s, %s) AS issued",
        (order_number, digest(page_token), digest(token)),
    )
    if not row or not row["issued"]:
        raise WebError("whatsapp_updates_unavailable", 409)
    return f"https://wa.me/{number}?" + urlencode({"text": f"Get Ordelo updates ORDELO-INV-{token}"})


async def wake_pending(order_number: str | None = None) -> int:
    # A compatible backend can run before the expansion, with an empty queue.
    try:
        rows = await query("SELECT public.ordelo_wa_stage_progress(%s) AS ticket", (order_number,))
    except psycopg.errors.UndefinedFunction:
        return 0
    if not rows:
        return 0
    base = await get_ordelo_wa_app_url_async()
    async with httpx.AsyncClient(timeout=5.0) as client:
        for row in rows:
            try:
                response = await client.post(
                    f"{base}/progress-wake", headers={"X-Ordelo-Delivery": str(row["ticket"])}
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                logger.warning("ordelo wa: wake failed error_type={}", type(exc).__name__)
    return len(rows)
