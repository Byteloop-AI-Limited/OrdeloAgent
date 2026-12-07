"""S1a backend wrapper and routes (utils_common/ordelo_wa/profile.py, /web/profile/*); SQL contract faked."""

import re
from hashlib import sha256
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from utils_common.ordelo_wa import profile
from utils_common.web_ordering.common import WebError
from watomation.routers import web_hooks


class FakeSql:
    """Answers the ordelo_wa_profile_* RPCs by name, recording the parameters."""

    def __init__(self, **results):
        self.results, self.calls = results, []

    async def __call__(self, sql, params=()):
        name = re.search(r"ordelo_wa_profile_(\w+)\(", sql)[1]
        self.calls.append((name, params))
        value = self.results[name]
        if isinstance(value, Exception):
            raise value
        return {"enabled": value} if name == "enabled" else {"result": value}


@pytest.fixture
def peer(monkeypatch):
    monkeypatch.setattr(profile, "peer_number", AsyncMock(return_value="447700900999"))


async def test_start_returns_prefill_and_stores_only_the_hash(monkeypatch, peer):
    sql = FakeSql(enabled=True, check_start=True)
    monkeypatch.setattr(profile, "one", sql)
    url = await profile.start("WEB-T1", "W1")
    text = parse_qs(urlparse(url).query)["text"][0]
    assert url.startswith("https://wa.me/447700900999?")
    token = re.fullmatch(r"Use my Ordelo saved details ORDELO-ME-([A-Za-z0-9_-]{43})", text)[1]
    assert sql.calls[1] == ("check_start", ("WEB-T1", "W1", sha256(token.encode()).digest()))
    assert token not in repr(sql.calls)


@pytest.mark.parametrize("results,error,status", [
    ({"enabled": False}, "saved_details_unavailable", 404),
    ({"enabled": True, "check_start": False}, "saved_details_limit", 429),
])
async def test_start_refusals(monkeypatch, peer, results, error, status):
    monkeypatch.setattr(profile, "one", FakeSql(**results))
    with pytest.raises(WebError) as raised:
        await profile.start("WEB-T1", "W1")
    assert (raised.value.status, raised.value.body["error"]) == (status, error)


async def test_sql_not_applied_is_unavailable(monkeypatch):
    missing = psycopg.errors.UndefinedFunction("missing")
    monkeypatch.setattr(profile, "one", FakeSql(enabled=missing, read=missing))
    assert await profile.available("WEB-T1", "W1") is False
    with pytest.raises(WebError) as raised:
        await profile.read("WEB-T1", "W1")
    assert raised.value.status == 404


async def test_verify_hashes_the_code_and_rejects_malformed_without_sql(monkeypatch):
    sql = FakeSql(check_verify={"result": "verified", "version": 1, "has_address": False})
    monkeypatch.setattr(profile, "one", sql)
    assert await profile.verify("WEB-T1", "W1", "12a456") == {"result": "wrong_code"}
    assert sql.calls == []
    assert (await profile.verify("WEB-T1", "W1", "123456"))["result"] == "verified"
    assert sql.calls == [("check_verify", ("WEB-T1", "W1", sha256(b"123456").digest()))]


def client(monkeypatch):
    monkeypatch.setenv("ORDELO_WEB_KEY", "k" * 32)
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(WebError)
    async def _error(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(exc.body, status_code=exc.status)

    return TestClient(app, headers={"X-Ordelo-Web-Key": "k" * 32})


def test_routes(monkeypatch, peer):
    sql = FakeSql(enabled=True, read={"result": "ok", "version": 2, "has_address": True},
                  remember={"result": "saved", "version": 3}, forget={"result": "stale", "version": 3})
    monkeypatch.setattr(profile, "one", sql)
    api = client(monkeypatch)
    body = {"thread_id": "WEB-T1", "cust_id": "W1"}
    assert api.post("/web/profile/status", json=body).json() == {"available": True, "result": "ok", "version": 2,
                                                                  "has_address": True}
    assert api.post("/web/profile/remember", json=body).status_code == 422  # a write needs the expected version
    assert api.post("/web/profile/remember", json={**body, "version": 2}).json() == {"result": "saved", "version": 3}
    assert api.post("/web/profile/forget", json={**body, "version": 2}).json()["result"] == "stale"
    assert api.post("/web/profile/status", json=body).headers["cache-control"] == "private, no-store"
    sql.results["enabled"] = False
    assert api.post("/web/profile/status", json=body).json() == {"available": False}
