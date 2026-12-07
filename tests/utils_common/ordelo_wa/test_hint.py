"""S6 backend hint reader (utils_common/ordelo_wa/hint.py, POST /web/hint); SQL contract faked."""

from hashlib import sha256
from unittest.mock import AsyncMock

import psycopg

from tests.utils_common.ordelo_wa.test_profile import client
from utils_common.ordelo_wa import hint


async def test_read_hashes_the_token_and_ignores_malformed(monkeypatch):
    one = AsyncMock(return_value={"postcode": "BR6 6DN"})
    monkeypatch.setattr(hint, "one", one)
    assert await hint.read("short") is None
    one.assert_not_awaited()
    token = "a" * 43
    assert await hint.read(token) == "BR6 6DN"
    assert one.await_args.args[1] == (sha256(token.encode()).digest(),)


async def test_missing_sql_reads_as_no_hint(monkeypatch):
    monkeypatch.setattr(hint, "one", AsyncMock(side_effect=psycopg.errors.UndefinedFunction("missing")))
    assert await hint.read("a" * 43) is None


def test_route(monkeypatch):
    monkeypatch.setattr(hint, "one", AsyncMock(return_value={"postcode": None}))
    response = client(monkeypatch).post("/web/hint", json={"token": "a" * 43})
    assert response.json() == {"postcode": None} and response.headers["cache-control"] == "private, no-store"
