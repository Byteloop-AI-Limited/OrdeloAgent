"""S3 order details in the linked chat: backend half (utils_common/ordelo_wa/progress.py); SQL and peer faked."""

from decimal import Decimal
from hashlib import sha256
from unittest.mock import AsyncMock

import pytest

from utils_common.ordelo_wa import progress
from utils_common.web_ordering.common import WebError

TOKEN = "a" * 43
VIEW = {"restaurant": {"name": "Strikers Sports Bar", "phone": "01689000000", "address": "secret street"},
        "items": [{"name": "TEST3100", "quantity": 2, "price": Decimal("9.50"), "modifications": ["x"]}],
        "charges": {"total": Decimal("19.00"), "delivery_fee": 0}, "address": {"street": "Waring Drive"}}


@pytest.fixture
def full(monkeypatch):
    monkeypatch.setattr(progress, "verify", AsyncMock(return_value={"detail_level": "full"}))
    monkeypatch.setattr(progress.customer_order_view, "get_view", AsyncMock(return_value=VIEW))
    wake = AsyncMock()
    monkeypatch.setattr(progress, "_wake_details", wake)
    return wake


async def test_verify_stores_only_items_total_and_phone_then_wakes_the_summary(monkeypatch, full):
    one = AsyncMock(return_value={"result": {"result": "verified", "ticket": "T1"}})
    monkeypatch.setattr(progress, "one", one)
    assert await progress.details_verify("STRK-TEST-1", TOKEN, "123456") == {"result": "verified"}
    params = one.await_args.args[1]
    assert params[2] == sha256(b"123456").digest()
    assert params[3].obj == {"restaurant": "Strikers Sports Bar", "phone": "01689000000",
                             "items": [{"name": "TEST3100", "quantity": 2}], "total": 19.0}  # no address, no prices
    full.assert_awaited_once_with("T1")


async def test_wrong_code_does_not_wake_and_malformed_skips_sql(monkeypatch, full):
    one = AsyncMock(return_value={"result": {"result": "wrong_code", "attempts_left": 3}})
    monkeypatch.setattr(progress, "one", one)
    assert await progress.details_verify("STRK-TEST-1", TOKEN, "12a456") == {"result": "wrong_code"}
    one.assert_not_awaited()
    assert (await progress.details_verify("STRK-TEST-1", TOKEN, "000000"))["attempts_left"] == 3
    full.assert_not_awaited()


async def test_start_needs_full_access_and_a_ticket(monkeypatch, full):
    monkeypatch.setattr(progress, "verify", AsyncMock(return_value={"detail_level": "status_only"}))
    with pytest.raises(WebError) as raised:
        await progress.details_start("STRK-TEST-1", TOKEN)
    assert raised.value.status == 403
    monkeypatch.setattr(progress, "verify", AsyncMock(return_value={"detail_level": "full"}))
    monkeypatch.setattr(progress, "one", AsyncMock(return_value={"ticket": None}))
    with pytest.raises(WebError) as raised:
        await progress.details_start("STRK-TEST-1", TOKEN)
    assert raised.value.status == 409
    monkeypatch.setattr(progress, "one", AsyncMock(return_value={"ticket": "T2"}))
    await progress.details_start("STRK-TEST-1", TOKEN)
    full.assert_awaited_once_with("T2")
