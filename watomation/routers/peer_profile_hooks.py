"""S1a guest browser saved-address return endpoints (/web/profile/return/{start,verify,confirm,checkout}).

They authenticate exactly like the other web ordering routes (X-Ordelo-Web-Key / ORDELO_WEB_KEY,
watomation.routers.web_hooks.require_key). The peer's issue and code-claim steps do not come through here: the
peer calls ordelo_wa_return_issue and ordelo_wa_return_challenge_claim directly (utils_common/ordelo_wa/profile_return.py).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from utils_common.ordelo_wa import profile_return
from utils_common.web_ordering import web_checkout
from watomation.routers.web_hooks import require_key

PRIVATE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow"}
Opaque = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]

browser = APIRouter(prefix="/web/profile/return", dependencies=[Depends(require_key)], include_in_schema=False)


class BrowserStart(BaseModel):
    browser_nonce: Opaque
    continuation: Opaque


class Challenge(BaseModel):
    browser_nonce: Opaque
    challenge_id: UUID


class BrowserVerify(Challenge):
    code: str = Field(pattern=r"^[0-9]{6}$")
    postcode: str = Field(min_length=5, max_length=10)


class BrowserConfirm(Challenge):
    version: int = Field(ge=1)


class BrowserCheckout(Challenge):
    thread_id: str = Field(max_length=150)
    cust_id: str = Field(max_length=30)


@browser.post("/start")
async def profile_start(body: BrowserStart):
    return JSONResponse(await profile_return.start(body.continuation, body.browser_nonce), headers=PRIVATE)


@browser.post("/verify")
async def profile_verify(body: BrowserVerify):
    return JSONResponse(
        await profile_return.verify(body.challenge_id, body.browser_nonce, body.code, body.postcode), headers=PRIVATE
    )


@browser.post("/confirm")
async def profile_confirm(body: BrowserConfirm):
    return JSONResponse(await profile_return.confirm(body.challenge_id, body.browser_nonce, body.version), headers=PRIVATE)


@browser.post("/checkout")
async def profile_checkout(body: BrowserCheckout):
    result = await profile_return.checkout(body.challenge_id, body.browser_nonce, body.thread_id, body.cust_id)
    if result["result"] == "bound":
        async def save(snapshot):
            nonlocal result
            result = await profile_return.checkout(
                body.challenge_id, body.browser_nonce, body.thread_id, body.cust_id, snapshot=snapshot
            )

        await web_checkout.address(body.thread_id, body.cust_id, result["address"], save=save)
    return JSONResponse(result, headers=PRIVATE)
