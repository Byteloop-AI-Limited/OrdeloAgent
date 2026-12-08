"""Order-page invitations, S3 order-details unlock and peer wakeups.

Database objects (ordelo_datamodels/notifications/ordelo_wa_progress.sql):
    available -> ordelo_wa_progress_enabled
    invite -> ordelo_wa_issue_invitation
    wake_pending -> ordelo_wa_stage_order_events
    details_offered -> ordelo_wa_rich_offer
    details_start -> ordelo_wa_rich_start
    details_verify -> ordelo_wa_rich_verify
Database objects (ordelo_datamodels/ordering/ordelo_wa_entry.sql):
    linked -> ordelo_wa_progress_linked
(end of database objects)
S3: details_offered() -> ordelo_wa_rich_offer, details_start() -> ordelo_wa_rich_start (then POST peer
/details-wake with the ticket: the peer sends a code to the linked chat), details_verify() -> ordelo_wa_rich_verify
(the typed code plus a snapshot of items, total and restaurant phone; then the peer sends a one-time summary).
Private access (ADR-0027): the check is bound to the full grant that started it, and a verified check commits proof
in the same transaction. The same wake ticket then lets the peer mint the chat's own full order-page link
(ordelo_wa_private_link_claim; the raw token exists only in the peer's send) and release the delivery handover code
for the current assignment (ordelo_wa_handover_claim, also tried after each order-event claim). "verified" means
the proof committed; whether WhatsApp accepted the messages is a separate, peer-side result.
Wakeups pass a random order-event ticket; customer data stays in the peer's service-role RPC.
wake_pending is for the minute sweep only (watomation/routers/sweep_hooks.py customer_outbox_sweep): the
database change signal (ordelo_datamodels/notifications/order_progress.sql, order_progress_changed, ADR 0020)
stages and wakes at commit, and customer_notifier.publish no longer calls it.
"""

import hashlib
import re
import secrets
from urllib.parse import urlencode

import httpx
import psycopg
from loguru import logger
from psycopg.types.json import Jsonb

from utils_common.ordelo_wa.app_url import get_ordelo_wa_app_url_async
from utils_common.web_ordering.common import WebError, one, query
from utils_common.web_ordering import customer_order_view
from utils_common.web_ordering.order_access import digest, verify


async def available(order_number: str) -> bool:
    try:
        row = await one("SELECT public.ordelo_wa_progress_enabled(%s) AS enabled", (order_number,))
    except psycopg.errors.UndefinedFunction:
        return False  # compatible while the additive expansion is absent
    return bool(row and row["enabled"])


async def peer_number(unavailable: str) -> str:
    """The Ordelo chat's public number from the peer (GET /web-chat); WebError(unavailable, 503) otherwise."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{await get_ordelo_wa_app_url_async()}/web-chat")
            response.raise_for_status()
            number = response.json()["number"]
            if not isinstance(number, str) or not re.fullmatch(r"[1-9][0-9]{6,14}", number):
                raise ValueError("Invalid peer number")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise WebError(unavailable, 503) from None
    return number


async def invite(order_number: str, page_token: str) -> str:
    grant = await verify(page_token, order_number)
    if grant["detail_level"] != "full":
        raise WebError("forbidden", 403)
    if not await available(order_number):
        raise WebError("whatsapp_updates_unavailable", 404)
    number = await peer_number("whatsapp_updates_unavailable")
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
        rows = await query("SELECT public.ordelo_wa_stage_order_events(%s) AS ticket", (order_number,))
    except psycopg.errors.UndefinedFunction:
        return 0
    if not rows:
        return 0
    base = await get_ordelo_wa_app_url_async()
    async with httpx.AsyncClient(timeout=5.0) as client:
        for row in rows:
            try:
                response = await client.post(
                    f"{base}/order-event-wake", headers={"X-Ordelo-Event": str(row["ticket"])}
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                logger.warning("ordelo wa: wake failed error_type={}", type(exc).__name__)
    return len(rows)


async def linked(order_number: str) -> bool:
    """A chat already gets this order's updates (ordering/ordelo_wa_entry.sql: ordelo_wa_progress_linked)."""
    try:
        row = await one("SELECT public.ordelo_wa_progress_linked(%s) AS linked", (order_number,))
    except psycopg.errors.UndefinedFunction:
        return False
    return bool(row and row["linked"])


async def details_offered(order_number: str) -> bool:
    try:
        row = await one("SELECT public.ordelo_wa_rich_offer(%s) AS offered", (order_number,))
    except psycopg.errors.UndefinedFunction:
        return False
    return bool(row and row["offered"])


async def _wake_details(ticket) -> None:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(f"{await get_ordelo_wa_app_url_async()}/details-wake",
                                         headers={"X-Ordelo-Details": str(ticket)})
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("ordelo wa: details wake failed error_type={}", type(exc).__name__)
        raise WebError("whatsapp_details_unavailable", 503) from None


async def _full(order_number: str, page_token: str) -> bytes:
    grant = await verify(page_token, order_number)
    if grant["detail_level"] != "full":
        raise WebError("forbidden", 403)
    return digest(page_token)


async def details_start(order_number: str, page_token: str) -> None:
    """Ask Ordelo to send a 6-digit code to the order's linked chat."""
    page_hash = await _full(order_number, page_token)
    try:
        row = await one("SELECT public.ordelo_wa_rich_start(%s, %s, true) AS ticket", (order_number, page_hash))
    except psycopg.errors.UndefinedFunction:
        raise WebError("whatsapp_details_unavailable", 404) from None
    if not row or not row["ticket"]:
        raise WebError("whatsapp_details_unavailable", 409)
    await _wake_details(row["ticket"])


async def details_verify(order_number: str, page_token: str, code: str) -> dict:
    page_hash = await _full(order_number, page_token)
    if not re.fullmatch(r"[0-9]{6}", code or ""):
        return {"result": "wrong_code"}
    view = await customer_order_view.get_view(order_number, "full")
    details = {
        "restaurant": view["restaurant"]["name"],
        "phone": view["restaurant"]["phone"],
        "items": [{"name": i["name"], "quantity": int(i["quantity"])} for i in view.get("items", [])][:30],
        "total": float((view.get("charges") or {}).get("total") or 0),
    }
    try:
        row = await one(
            "SELECT public.ordelo_wa_rich_verify(%s, %s, %s, %s) AS result",
            (order_number, page_hash, hashlib.sha256(code.encode()).digest(), Jsonb(details)),
        )
    except psycopg.errors.UndefinedFunction:
        raise WebError("whatsapp_details_unavailable", 404) from None
    result = dict(row["result"]) if row else {"result": "unavailable"}
    if result.get("result") == "verified":
        ticket = result.pop("ticket")
        try:
            await _wake_details(ticket)  # the one-time summary; the details are stored either way
        except WebError:
            pass
    return result
