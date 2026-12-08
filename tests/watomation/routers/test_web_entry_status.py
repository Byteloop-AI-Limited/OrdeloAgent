"""POST /web/entry/status (ADR 0030): web key required, entry pattern validated, private headers, wrapper passthrough."""
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from utils_common.ordelo_wa.entry import EntryStatus
from utils_common.web_ordering.common import WebError
from watomation.routers import web_hooks

KEY = "k" * 48
ENTRY = "A" * 20 + "_-" + "b" * 21


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("ORDELO_WEB_KEY", KEY)
    status = AsyncMock(return_value=EntryStatus("in_progress", "STRK-ABCD-1", "https://wa.me/447700900999"))
    monkeypatch.setattr(web_hooks.entry_status, "status", status)
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(WebError)
    async def error(request, exc):
        return JSONResponse(exc.body, status_code=exc.status)

    return TestClient(app), status


def test_key_required(api):
    client, status = api
    assert client.post("/web/entry/status", json={"entry": ENTRY}).status_code == 401
    assert client.post("/web/entry/status", json={"entry": ENTRY}, headers={"X-Ordelo-Web-Key": "x" * 48}).status_code == 401
    status.assert_not_awaited()


@pytest.mark.parametrize("entry", ["A" * 42, "A" * 44, "A" * 42 + "=", "A" * 42 + "/", "", None])
def test_entry_pattern(api, entry):
    client, status = api
    assert client.post("/web/entry/status", json={"entry": entry}, headers={"X-Ordelo-Web-Key": KEY}).status_code == 422
    status.assert_not_awaited()


def test_in_progress_and_clear(api):
    client, status = api
    response = client.post("/web/entry/status", json={"entry": ENTRY}, headers={"X-Ordelo-Web-Key": KEY})
    assert response.status_code == 200
    assert response.json() == {"result": "in_progress", "order_number": "STRK-ABCD-1",
                               "whatsapp_url": "https://wa.me/447700900999"}
    status.assert_awaited_once_with(ENTRY)
    for k, v in web_hooks.PRIVATE.items():
        assert response.headers[k] == v
    status.return_value = EntryStatus("clear")
    assert client.post("/web/entry/status", json={"entry": ENTRY},
                       headers={"X-Ordelo-Web-Key": KEY}).json() == {"result": "clear"}
