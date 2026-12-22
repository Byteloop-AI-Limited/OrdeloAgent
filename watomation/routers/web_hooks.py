"""Authenticated R3 web checkout and token-protected, read-only status API.

Browser requests arrive through Next.js. Secrets and customer IDs never enter
browser bodies. Each order status/token operation checks its grant separately.

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . discovery_public (fn, ordelo_datamodels/ordering/search_discovery.sql): reads via discovery.published
  . web_order_lookup (fn, ordelo_datamodels/ordering/web_order_lookup.sql): reads via order_lookup
  . web_order_unlock (fn, ordelo_datamodels/ordering/web_order_lookup.sql): writes via order_lookup
  . web_rate_limit (table, ordelo_datamodels/ordering/web_rate_limit.sql): writes (SQL)
(end of database objects)
"""

import hashlib
import os
import re
import secrets
from datetime import date, datetime, time
from typing import Literal
from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from aws_setting import agent_env
from utils_common.web_ordering import (
    availability,
    discovery,
    enquiries,
    order_access,
    order_lookup,
    web_checkout,
    customer_order_view,
)
from utils_common.ordelo_wa import entry as entry_status, hint, profile, progress
from utils_common.payment_ms.return_urls import order_link, storefront_base
from utils_common.web_ordering.contact import normalise_contact
from utils_common.web_ordering.common import WebError, query, RESTAURANTS, iso


async def require_key(request: Request):
    expected = os.environ.get("ORDELO_WEB_KEY") or agent_env.get("ordelo_web_key", "")
    supplied = request.headers.get("X-Ordelo-Web-Key", "")
    if len(expected) < 32:
        raise WebError("web_unavailable", 503)
    if not secrets.compare_digest(supplied, expected):
        raise WebError("unauthorised", 401)


router = APIRouter(tags=["web"], dependencies=[Depends(require_key)])
PRIVATE = {
    "Cache-Control": "private, no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}


class Eligibility(BaseModel):
    postcode: str = Field(min_length=5, max_length=10)
    mode: Literal["delivery", "collection"] = "delivery"
    rest_refs: list[str] = Field(max_length=20)


@router.post("/eligibility")
async def eligibility(body: Eligibility):
    postcode = body.postcode.strip().upper().replace(" ", "")
    if not re.fullmatch(r"[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}", postcode):
        raise WebError("invalid_postcode", 400)
    postcode = postcode[:-3] + " " + postcode[-3:]
    refs = [ref.upper() for ref in body.rest_refs if ref.upper() in RESTAURANTS]
    return JSONResponse(
        await availability.eligibility(postcode, body.mode, refs), headers=PRIVATE
    )


class Session(BaseModel):
    rest_ref: str = Field(min_length=4, max_length=4)
    mode: Literal["delivery", "collection"]
    town_slug: str = Field(max_length=80)
    basket: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    visitor_id: str = Field(min_length=1, max_length=80)
    postcode_district: str | None = Field(default=None, max_length=5)
    postcode: str | None = Field(default=None, max_length=10)
    # The Ordelo chat link's entry token (ordering/ordelo_wa_entry.sql). Only ?via=wa checkouts claim it; the
    # in-progress check (utils_common/ordelo_wa/entry.py) also runs on link open via /entry/status, with no basket.
    entry: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{43}$")


@router.post("/checkout-sessions", status_code=201)
async def start(body: Session, request: Request):
    identity = visitor_hash(request)
    rows = await query(
        """INSERT INTO web_rate_limit(identity_hash,window_start) VALUES (%s,date_trunc('hour',now()))
        ON CONFLICT(identity_hash,window_start) DO UPDATE SET attempts=web_rate_limit.attempts+1 RETURNING attempts""",
        (identity,),
    )
    if rows[0]["attempts"] > 20:
        raise WebError("rate_limited", 429)
    return JSONResponse(
        await web_checkout.start(
            body.rest_ref.upper(),
            body.mode,
            body.town_slug,
            body.visitor_id,
            body.postcode_district,
            postcode=body.postcode,
            basket=body.basket,
            entry=body.entry,
        ),
        201,
        headers=PRIVATE,
    )


class Address(BaseModel):
    thread_id: str = Field(max_length=150)
    cust_id: str = Field(max_length=30)
    address: dict


class ResumeSession(BaseModel):
    thread_id: str = Field(min_length=1, max_length=150)
    cust_id: str = Field(min_length=1, max_length=30)


@router.post("/checkout-sessions/resume")
async def resume(body: ResumeSession):
    await web_checkout.resume(body.thread_id, body.cust_id)
    return JSONResponse({"ok": True}, headers=PRIVATE)


@router.post("/address")
async def address(body: Address):
    if len(str(body.address)) > 2000:
        raise WebError("invalid_address")
    return JSONResponse(
        await web_checkout.address(body.thread_id, body.cust_id, body.address),
        headers=PRIVATE,
    )


@router.post("/orders", status_code=201)
async def create(
    body: web_checkout.OrderInput,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
):
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,100}", idempotency_key):
        raise WebError("invalid_request", 400)
    try:
        result = await web_checkout.create(
            body, idempotency_key, apex=request.headers.get("X-Ordelo-Storefront") == "ordelo.app"
        )
    except WebError as exc:
        if exc.body.get("error") == "stale_preferences":
            return JSONResponse({"detail": exc.body}, status_code=409, headers=PRIVATE)
        raise
    replayed = result.pop("_replayed", False)
    return JSONResponse(result, 200 if replayed else 201, headers=PRIVATE)


def visitor_hash(request: Request) -> str:
    """Validate the opaque network identity supplied by Next."""
    identity = request.headers.get("X-Ordelo-Visitor-Hash", "")
    if not re.fullmatch(r"[a-f0-9]{64}", identity):
        raise WebError("invalid_request", 400)
    return identity


class OrderFind(BaseModel):
    postcode: str = Field(max_length=20)
    rest_ref: str = Field(max_length=20)


class OrderUnlock(BaseModel):
    postcode: str = Field(max_length=20)
    house: str = Field(max_length=200)


@router.post("/orders/find")
async def find_orders(body: OrderFind, request: Request):
    return JSONResponse(await order_lookup.find(body.postcode, body.rest_ref, visitor_hash(request)), headers=PRIVATE)


@router.post("/orders/{order_number}/unlock", status_code=201)
async def unlock_order(order_number: str, body: OrderUnlock, request: Request):
    identity = visitor_hash(request)
    if not re.fullmatch(r"[A-Z0-9]+-[A-Z]{4}-\d+", order_number):
        raise WebError("not_found", 404)
    return JSONResponse(await order_lookup.unlock(order_number, body.postcode, body.house, identity), 201, headers=PRIVATE)


@router.post("/orders/{order_number}/quote")
async def pending_quote(order_number: str, body: ResumeSession, request: Request, handoff: bool = False):
    grant = await order_access.verify(request.headers.get("X-Order-Access", ""), order_number)
    if grant["detail_level"] != "full":
        raise WebError("forbidden", 403)
    quote = await web_checkout.pending_quote(
        body.thread_id, body.cust_id, order_number, start_payment=handoff
    )
    if handoff:
        return JSONResponse({"payment_url": quote["payment_url"]}, headers=PRIVATE)
    view = await customer_order_view.get_view(order_number)
    return JSONResponse({**quote, "page_path": view["page_path"], "items": view["items"]}, headers=PRIVATE)


@router.get("/orders/{order_number}")
async def view(order_number: str, request: Request):
    grant = await order_access.verify(
        request.headers.get("X-Order-Access", ""), order_number
    )
    result = await customer_order_view.get_view(order_number, grant["detail_level"])
    if grant["detail_level"] == "full" and await progress.available(order_number):
        terminal = result["display_status"] in {"cancelled", "delivered", "collected", "payment_not_completed"}
        if await progress.linked(order_number):
            result["whatsapp_linked"] = True  # a chat already gets updates (chat-started order or a Send)
        elif not terminal:
            result["whatsapp_progress"] = True  # a new invitation only before a terminal state
        # The chat check for the private link stays open while a binding is live, terminal or not (ADR-0027);
        # a link the chat itself received cannot start another check.
        if not grant.get("chat_issued") and await progress.details_offered(order_number):
            result["whatsapp_details"] = True
    etag = '"' + hashlib.sha256(str(result).encode()).hexdigest() + '"'
    if request.headers.get("If-None-Match") == etag:
        return Response(status_code=304, headers=PRIVATE | {"ETag": etag})
    return JSONResponse(result, headers=PRIVATE | {"ETag": etag})


@router.post("/orders/{order_number}/whatsapp-progress", status_code=201)
async def whatsapp_progress(order_number: str, request: Request):
    url = await progress.invite(order_number, request.headers.get("X-Order-Access", ""))
    return JSONResponse({"url": url}, status_code=201, headers=PRIVATE)


class HintRequest(BaseModel):
    token: str = Field(min_length=1, max_length=64)


# S6: the postcode a customer sent or pinned in the Ordelo chat (utils_common/ordelo_wa/hint.py).
@router.post("/hint")
async def postcode_hint(body: HintRequest):
    return JSONResponse({"postcode": await hint.read(body.token)}, headers=PRIVATE)


class EntryStatusRequest(BaseModel):
    entry: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


# One order at a time per chat (ADR 0030): the storefront asks when a chat link opens (utils_common/ordelo_wa/entry.py).
# Always 200: clear, or in_progress with the order number and the chat's wa.me link; the peer failing reads as clear.
@router.post("/entry/status")
async def entry_status_check(body: EntryStatusRequest):
    return JSONResponse((await entry_status.status(body.entry)).as_dict(), headers=PRIVATE)


class ProfileRequest(BaseModel):
    thread_id: str = Field(min_length=1, max_length=150)
    cust_id: str = Field(min_length=1, max_length=30)
    code: str | None = Field(default=None, max_length=6)
    version: int | None = Field(default=None, ge=1)
    # remember: the contact typed in the Details step; forget: what to clear (default the address, as before).
    contact: web_checkout.ContactInput | None = None
    scope: Literal["address", "contact", "all"] = "address"


# S1a saved details (utils_common/ordelo_wa/profile.py; rules in ordering/ordelo_wa_profile.sql).
# status passes read()'s "proof" through: "link" (a claimed chat link, no code) or "code" (the WhatsApp code check).
@router.post("/profile/status")
async def profile_status(body: ProfileRequest):
    if not await profile.available(body.thread_id, body.cust_id):
        return JSONResponse({"available": False}, headers=PRIVATE)
    return JSONResponse({"available": True, **await profile.read(body.thread_id, body.cust_id)}, headers=PRIVATE)


@router.post("/profile/check", status_code=201)
async def profile_check(body: ProfileRequest):
    return JSONResponse({"url": await profile.start(body.thread_id, body.cust_id)}, status_code=201, headers=PRIVATE)


@router.post("/profile/verify")
async def profile_verify(body: ProfileRequest):
    return JSONResponse(await profile.verify(body.thread_id, body.cust_id, body.code or ""), headers=PRIVATE)


@router.post("/profile/remember")
async def profile_remember(body: ProfileRequest):
    if body.version is None:
        raise WebError("invalid_request")
    contact = normalise_contact(body.contact.name, body.contact.phone) if body.contact else None  # invalid_contact 422
    return JSONResponse(await profile.remember(body.thread_id, body.cust_id, body.version, contact=contact), headers=PRIVATE)


@router.post("/profile/forget")
async def profile_forget(body: ProfileRequest):
    if body.version is None:
        raise WebError("invalid_request")
    return JSONResponse(await profile.forget(body.thread_id, body.cust_id, body.version, scope=body.scope), headers=PRIVATE)


class DetailsCode(BaseModel):
    code: str = Field(default="", max_length=6)


# S3: order details in the linked chat, unlocked by a code Ordelo sends there (utils_common/ordelo_wa/progress.py).
@router.post("/orders/{order_number}/whatsapp-details", status_code=202)
async def whatsapp_details(order_number: str, request: Request):
    await progress.details_start(order_number, request.headers.get("X-Order-Access", ""))
    return JSONResponse({"ok": True}, status_code=202, headers=PRIVATE)


@router.post("/orders/{order_number}/whatsapp-details/verify")
async def whatsapp_details_verify(order_number: str, body: DetailsCode, request: Request):
    return JSONResponse(
        await progress.details_verify(order_number, request.headers.get("X-Order-Access", ""), body.code),
        headers=PRIVATE,
    )


@router.post("/access/exchange")
async def exchange(request: Request):
    # Raw secret arrives in a header; never a path/query/access log.
    grant = await order_access.verify(request.headers.get("X-Order-Access", ""))
    ref = grant["order_number"].split("-")[0]
    return JSONResponse(
        {
            "order_number": grant["order_number"],
            "page_path": f"/town/{RESTAURANTS[ref]['town']}/orders/{grant['order_number']}",
            "chat_issued": bool(grant.get("chat_issued")),  # the browser keeps its checkout access (ADR-0027)
        },
        headers=PRIVATE,
    )


class WhatsAppLink(BaseModel):
    order_number: str = Field(pattern=r"^[A-Z0-9]+-[A-Z]{4}-\d+$")
    recipient: str = Field(min_length=5, max_length=32)


@router.post("/access/whatsapp-link")
async def whatsapp_link(body: WhatsAppLink):
    """Mint a private order-page link for a paid WhatsApp order (restaurant app, receipt time).

    The raw token is returned once and never logged or stored.
    """
    base = await storefront_base()
    if not base:  # check before minting: no orphan grants
        raise WebError("link_unavailable", 503)
    token, expires_at = await order_access.issue_for_whatsapp(
        body.order_number, body.recipient
    )
    return JSONResponse(
        {"url": order_link(base, token), "expires_at": iso(expires_at)},
        status_code=201,
        headers=PRIVATE,
    )


class CollectionEligibility(BaseModel):
    rest_refs: list[str] = Field(max_length=20)


@router.post("/availability")
async def collection_availability(body: CollectionEligibility):
    refs = [ref.upper() for ref in body.rest_refs if ref.upper() in RESTAURANTS]
    return JSONResponse(
        await availability.eligibility("", "collection", refs), headers=PRIVATE
    )


class DatedHours(BaseModel):
    rest_ref: str = Field(pattern=r"^[A-Z0-9]{4}$")
    local_date: date
    local_time: time | None = None
    instant: datetime | None = None
    mode: Literal["delivery", "collection"] | None = None


@router.post("/opening-hours")
async def opening_hours(body: DatedHours):
    """Project a single allowlisted branch's public London service schedule."""
    result = await availability.dated_hours(
        body.rest_ref, body.local_date, local_time=body.local_time, instant=body.instant, mode=body.mode
    )
    return JSONResponse(result, headers=PRIVATE)


@router.post("/restaurant-enquiries")
async def restaurant_enquiry(body: enquiries.Enquiry, request: Request, background: BackgroundTasks):
    ref = await enquiries.submit(body, visitor_hash(request))
    if ref:
        background.add_task(enquiries.notify, ref, body)
    return JSONResponse({"ok": True}, headers=PRIVATE)


@router.post("/discovery")
async def discovery_content(body: discovery.DiscoveryRequest):
    """Published search-discovery content (public data); POST /web/discovery."""
    return JSONResponse(await discovery.published(body.town, body.rest_ref, body.paths_only), headers=PRIVATE)
