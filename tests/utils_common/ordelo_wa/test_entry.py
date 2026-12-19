"""Chat-started orders get updates by default: backend half (web_checkout start/create, view flag)."""

from contextlib import asynccontextmanager
from hashlib import sha256
from unittest.mock import AsyncMock

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from utils_common.ordelo_wa.entry import EntryStatus
from utils_common.web_ordering import web_checkout
from utils_common.web_ordering.common import WebError
from utils_common.web_ordering.web_checkout import OrderInput

ITEM = {"sku": "1", "quantity": 2, "price": 9.5, "product_name": "TEST3100"}


def req(**kw):
    return OrderInput(thread_id="WEB-1", cust_id="W1", rest_ref="STRK", order_items=[ITEM], **kw)


def test_whatsapp_choice_is_not_part_of_the_order_fingerprint():
    assert web_checkout.fingerprint(req(), None) == web_checkout.fingerprint(req(whatsapp_updates=False), None)
    assert req().whatsapp_updates is True


async def test_claim_hashes_the_entry_and_tolerates_missing_sql(monkeypatch):
    one = AsyncMock(return_value={"claimed": True})
    monkeypatch.setattr(web_checkout, "one", one)
    assert await web_checkout._claim_entry("e" * 43, "WEB-1") is True
    assert one.await_args.args[1] == (sha256(("e" * 43).encode()).digest(), "WEB-1")
    monkeypatch.setattr(web_checkout, "one", AsyncMock(side_effect=psycopg.errors.UndefinedFunction("x")))
    assert await web_checkout._claim_entry("e" * 43, "WEB-1") is False


class Cur:
    def __init__(self, error=None):
        self.error, self.calls = error, []
        cur = self

        class Conn:
            @asynccontextmanager
            async def transaction(self):
                cur.calls.append("savepoint")
                yield

        self.connection = Conn()

    async def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if self.error:
            raise self.error


async def test_subscribe_runs_in_a_savepoint_and_never_raises():
    ok = Cur()
    await web_checkout._subscribe_chat(ok, "STRK-TEST-1", "WEB-1")
    assert ok.calls == ["savepoint", ("SELECT public.ordelo_wa_entry_subscribe(%s,%s)", ("STRK-TEST-1", "WEB-1"))]
    await web_checkout._subscribe_chat(Cur(psycopg.errors.UndefinedFunction("x")), "STRK-TEST-1", "WEB-1")


# --- One order at a time per chat (ADR 0030) and every checkout claims (D5) ---

ENTRY = "e" * 43


@pytest.fixture
def start_db(monkeypatch):
    """Fakes start()'s collaborators: availability, create_thread, the session insert and the claim RPC."""
    calls = []
    threads = iter(["WEB-A", "WEB-B", "WEB-C"])

    async def one(sql, params=()):
        calls.append((sql, params))
        if "create_thread" in sql:
            return {"thread_id": next(threads)}
        if "ordelo_wa_entry_claim" in sql:
            return {"claimed": True}  # D5: the SQL lets every checkout with a live link claim
        if "ordelo_wa_entry_prefill" in sql:
            return {"result": {"result": "ok", "phone": "447700900123"}}  # D10 phone prefill
        raise AssertionError(sql)

    async def query(sql, params=()):
        calls.append((sql, params))
        return []

    monkeypatch.setattr(web_checkout.availability, "available", AsyncMock(return_value={}))
    monkeypatch.setattr(web_checkout, "one", one)
    monkeypatch.setattr(web_checkout, "query", query)
    status = AsyncMock(return_value=EntryStatus("clear"))
    monkeypatch.setattr(web_checkout.entry_status, "status", status)
    return calls, status


async def go(basket="a" * 32, entry=ENTRY):
    return await web_checkout.start("STRK", "delivery", "orpington", "v1", "BR6", "BR6 0AA", basket=basket, entry=entry)


async def test_a_second_checkout_with_the_same_link_also_claims(start_db):
    calls, status = start_db
    first, second = await go(), await go()
    assert first["wa_chat"] is True and second["wa_chat"] is True
    claims = [params for sql, params in calls if "ordelo_wa_entry_claim" in sql]
    assert claims == [(sha256(ENTRY.encode()).digest(), "WEB-A"), (sha256(ENTRY.encode()).digest(), "WEB-B")]
    assert status.await_count == 2


async def test_start_refuses_while_the_chat_has_an_order_in_progress(start_db):
    calls, status = start_db
    status.return_value = EntryStatus("in_progress", "STRK-ABCD-1", "https://wa.me/447700900999")
    with pytest.raises(WebError) as raised:
        await go()
    assert raised.value.status == 409
    assert raised.value.body == {"error": "order_in_progress", "order_number": "STRK-ABCD-1",
                                 "whatsapp_url": "https://wa.me/447700900999"}
    assert calls == []  # no thread, no web_session_meta row, no claim
    status.assert_awaited_once_with(ENTRY)


@pytest.mark.parametrize("basket,entry", [(None, ENTRY), ("a" * 32, None)])
async def test_only_chat_link_checkouts_are_checked(start_db, basket, entry):
    calls, status = start_db
    result = await go(basket=basket, entry=entry)
    assert result["wa_chat"] is False
    status.assert_not_awaited()
    assert not any("ordelo_wa_entry_claim" in sql for sql, _ in calls)


def test_checkout_route_returns_the_409_body_the_storefront_maps(start_db, monkeypatch):
    from watomation.routers import web_hooks

    calls, status = start_db
    status.return_value = EntryStatus("in_progress", "STRK-ABCD-1", "https://wa.me/447700900999")
    monkeypatch.setenv("ORDELO_WEB_KEY", "k" * 48)
    monkeypatch.setattr(web_hooks, "query", AsyncMock(return_value=[{"attempts": 1}]))  # rate limit row
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(WebError)
    async def error(request, exc):
        return JSONResponse(exc.body, status_code=exc.status)

    response = TestClient(app).post(
        "/web/checkout-sessions",
        json={"rest_ref": "STRK", "mode": "delivery", "town_slug": "orpington", "basket": "a" * 32,
              "visitor_id": "v1", "postcode_district": "BR6", "postcode": "BR6 0AA", "entry": ENTRY},
        headers={"X-Ordelo-Web-Key": "k" * 48, "X-Ordelo-Visitor-Hash": "a" * 64},
    )
    assert response.status_code == 409
    assert response.json() == {"error": "order_in_progress", "order_number": "STRK-ABCD-1",
                               "whatsapp_url": "https://wa.me/447700900999"}
    assert calls == []
