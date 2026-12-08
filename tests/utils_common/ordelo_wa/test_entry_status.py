"""One order at a time per chat (ADR 0030): utils_common/ordelo_wa/entry.py status(), peer HTTP contract faked."""

import asyncio
from hashlib import sha256

import httpx
import pytest
from loguru import logger

from utils_common.ordelo_wa import entry

TOKEN = "t" * 43
HASH = sha256(TOKEN.encode()).hexdigest()


class FakeClient:
    """Stands in for httpx.AsyncClient: answers POST /entry-status with a canned response or raises."""

    calls: list = []
    answer = None

    def __init__(self, timeout=None):
        FakeClient.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None):
        FakeClient.calls.append((url, json))
        answer = FakeClient.answer
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            return await answer()
        return answer


@pytest.fixture
def peer(monkeypatch):
    async def base():
        return "https://peer.test"

    FakeClient.calls, FakeClient.answer = [], None
    monkeypatch.setattr(entry, "get_ordelo_wa_app_url_async", base)
    monkeypatch.setattr(entry.httpx, "AsyncClient", FakeClient)
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG")
    yield lines
    logger.remove(sink)


def reply(status, body=None, text=None):
    request = httpx.Request("POST", "https://peer.test/entry-status")
    if text is not None:
        return httpx.Response(status, text=text, request=request)
    return httpx.Response(status, json=body, request=request)


def assert_private(lines):
    joined = "".join(lines)
    assert TOKEN not in joined and HASH not in joined and "447700900123" not in joined


async def test_in_progress_sends_only_the_hash_and_builds_the_chat_link(peer):
    FakeClient.answer = reply(200, {"result": "in_progress", "order_number": "STRK-ABCD-1", "chat_number": "447700900999"})
    result = await entry.status(TOKEN)
    assert result == entry.EntryStatus("in_progress", "STRK-ABCD-1", "https://wa.me/447700900999")
    assert result.as_dict() == {"result": "in_progress", "order_number": "STRK-ABCD-1",
                                "whatsapp_url": "https://wa.me/447700900999"}
    assert FakeClient.calls == [("https://peer.test/entry-status", {"token_hash": HASH})]
    assert FakeClient.timeout == 2.0
    assert any("ordelo_wa entry_status result=in_progress reason=ok" in line for line in peer)
    assert_private(peer)


async def test_in_progress_without_order_or_number_keeps_nulls(peer):
    FakeClient.answer = reply(200, {"result": "in_progress", "order_number": None, "chat_number": "not-digits"})
    assert (await entry.status(TOKEN)).as_dict() == {"result": "in_progress", "order_number": None, "whatsapp_url": None}


async def test_clear(peer):
    FakeClient.answer = reply(200, {"result": "clear"})
    assert (await entry.status(TOKEN)).as_dict() == {"result": "clear"}
    assert any("result=clear reason=ok" in line for line in peer)


@pytest.mark.parametrize("answer,reason", [
    (reply(500, {"detail": "boom"}), "http_500"),
    (reply(503, {"result": "in_progress"}), "http_503"),
    (reply(200, text="not json"), "bad_body"),
    (reply(200, {"result": "maybe"}), "bad_body"),
    (reply(200, ["in_progress"]), "bad_body"),
    (httpx.ConnectError("refused"), "ConnectError"),
    (httpx.ReadTimeout("slow"), "ReadTimeout"),
])
async def test_failures_fail_open(peer, answer, reason):
    FakeClient.answer = answer
    assert await entry.status(TOKEN) == entry.CLEAR
    assert any(f"ordelo_wa entry_status result=clear reason={reason}" in line for line in peer)
    assert_private(peer)


async def test_a_slow_peer_is_cut_at_the_budget(peer, monkeypatch):
    monkeypatch.setattr(entry, "TIMEOUT", 0.05)

    async def slow():
        await asyncio.sleep(1)

    FakeClient.answer = slow
    assert await entry.status(TOKEN) == entry.CLEAR
    assert any("reason=TimeoutError" in line for line in peer)


async def test_missing_peer_url_fails_open(peer, monkeypatch):
    async def missing():
        raise ValueError("ORDELO_WA_APP_URL is blank")

    monkeypatch.setattr(entry, "get_ordelo_wa_app_url_async", missing)
    assert await entry.status(TOKEN) == entry.CLEAR
    assert any("reason=ValueError" in line for line in peer)
