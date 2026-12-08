"""Guest saved-address return: browser routes use the web key, and the code is hashed as plain sha256 hex.

Fakes the browser RPC contract of ordering/ordelo_wa_profile_return.sql (utils_common/ordelo_wa/profile_return.py).
"""

import hashlib
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from utils_common.ordelo_wa import profile_return
from utils_common.web_ordering.common import WebError
from watomation.routers import peer_profile_hooks

KEY = "k" * 40
NONCE = "n" * 43
CHALLENGE = "00000000-0000-4000-8000-000000000001"


class Calls(list):
    replies: dict


@pytest.fixture
def calls(monkeypatch):
    seen = Calls()
    replies = {"verify": {"result": "invalid"}}

    async def fake_call(statement, params):
        name = statement.split("ordelo_wa_return_")[1].split("(")[0]
        seen.append((name, params))
        return replies.get(name)

    monkeypatch.setattr(profile_return, "_call", fake_call)
    monkeypatch.setenv("ORDELO_WEB_KEY", KEY)
    seen.replies = replies
    return seen


@pytest.fixture
def client():
    app = FastAPI()

    @app.exception_handler(WebError)
    async def web_error(_, exc):
        return JSONResponse(exc.body, status_code=exc.status)

    app.include_router(peer_profile_hooks.browser)
    return TestClient(app)


def verify(client, headers=None):
    body = {"browser_nonce": NONCE, "challenge_id": CHALLENGE, "code": "123456", "postcode": "br6 6dn"}
    return client.post("/web/profile/return/verify", json=body, headers=headers or {})


def test_browser_routes_need_the_web_key(calls, client, monkeypatch):
    assert verify(client).status_code == 401
    assert verify(client, {"X-Ordelo-Web-Key": "w" * 40}).status_code == 401
    assert verify(client, {"X-Ordelo-Profile-Browser-Key": KEY}).status_code == 401
    monkeypatch.delenv("ORDELO_WEB_KEY")
    monkeypatch.setattr("watomation.routers.web_hooks.agent_env", {})
    unavailable = verify(client, {"X-Ordelo-Web-Key": KEY})
    assert (unavailable.status_code, unavailable.json()) == (503, {"error": "web_unavailable"})
    assert calls == []


def test_signed_peer_command_route_is_gone(client):
    assert client.post("/internal/peer-commands", content=b"{}").status_code == 404


@pytest.mark.parametrize("reply", [
    {"result": "invalid"}, {"result": "expired"}, {"result": "locked"},
    {"result": "verified", "version": 3, "address": {"postcode": "BR6 6DN"}},
])
def test_verify_hashes_the_code_with_plain_sha256_and_relays_every_result(calls, client, reply):
    calls.replies["verify"] = reply
    response = verify(client, {"X-Ordelo-Web-Key": KEY})
    assert response.status_code == 200
    assert response.json() == reply
    assert response.headers["Cache-Control"] == "private, no-store"
    name, (challenge, browser, code, postcode) = calls[0]
    assert name == "verify" and challenge == UUID(CHALLENGE)
    assert browser == hashlib.sha256(NONCE.encode()).hexdigest()
    assert code == hashlib.sha256(b"123456").hexdigest()
    assert postcode == "BR6 6DN"


@pytest.mark.asyncio
async def test_start_expired_and_started(calls, monkeypatch):
    async def number(_):
        return "447700900000"

    monkeypatch.setattr(profile_return, "peer_number", number)
    assert await profile_return.start("c" * 43, NONCE) == {"result": "expired"}
    calls.replies["start"] = UUID(CHALLENGE)
    started = await profile_return.start("c" * 43, NONCE)
    assert started["result"] == "started" and started["challenge_id"] == CHALLENGE
    token = started["whatsapp_url"].split("ORDELO-RETURN-")[1]
    assert calls[-1][1] == (
        hashlib.sha256(b"c" * 43).hexdigest(), hashlib.sha256(NONCE.encode()).hexdigest(),
        hashlib.sha256(token.encode()).hexdigest(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [{"result": "confirmed", "address": {}}, {"result": "invalid"}, {"result": "expired"}])
async def test_confirm_relays_every_result(calls, reply):
    calls.replies["confirm"] = reply
    assert await profile_return.confirm(UUID(CHALLENGE), NONCE, 3) == reply


def test_checkout_binds_then_saves_snapshot(calls, client, monkeypatch):
    calls.replies["checkout"] = {"result": "bound", "address": {"postcode": "BR6 6DN"}}
    saved = []

    async def address(thread_id, cust_id, value, *, save):
        saved.append((thread_id, cust_id, value))
        calls.replies["checkout"] = {"result": "unchanged"}
        await save({"postcode": "BR6 6DN"})

    monkeypatch.setattr(peer_profile_hooks.web_checkout, "address", address)
    body = {"browser_nonce": NONCE, "challenge_id": CHALLENGE, "thread_id": "WEB-T1", "cust_id": "W1"}
    response = client.post("/web/profile/return/checkout", json=body, headers={"X-Ordelo-Web-Key": KEY})
    assert response.json() == {"result": "unchanged"}
    assert saved == [("WEB-T1", "W1", {"postcode": "BR6 6DN"})]
    assert [name for name, _ in calls] == ["checkout", "checkout"]
