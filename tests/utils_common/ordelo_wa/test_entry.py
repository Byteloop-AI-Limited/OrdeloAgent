"""Chat-started orders get updates by default: backend half (web_checkout start/create, view flag)."""

from contextlib import asynccontextmanager
from hashlib import sha256
from unittest.mock import AsyncMock

import psycopg

from utils_common.web_ordering import web_checkout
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
