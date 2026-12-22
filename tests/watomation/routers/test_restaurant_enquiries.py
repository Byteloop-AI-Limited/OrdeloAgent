from unittest.mock import AsyncMock
import config
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from watomation.routers import web_hooks
from utils_common.web_ordering import enquiries

DATA = dict(restaurant="Example <Food>", town="Orpington", postcode="br60aa", name="Jane Smith",
            phone="07700900123", email="example@example.org", message="Hello\nTest")
PATH = "/web/restaurant-enquiries"
HEADERS = {"X-Ordelo-Web-Key": "k"*48, "X-Ordelo-Visitor-Hash": "a"*64}


@pytest.mark.parametrize("result,status", [("saved", 200), ("duplicate", 200), ("limited", 429)])
def test_enquiry(monkeypatch, result, status):
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(web_hooks.WebError)
    async def error(request, exc):
        return JSONResponse(exc.body, status_code=exc.status)

    monkeypatch.setenv("ORDELO_WEB_KEY", "k"*48)
    query = AsyncMock(side_effect=[[{"outcome": {"result": result, "id": "example-id"}}],
                                   [{"tcid": 42}, {"tcid": 43}]])
    monkeypatch.setattr(enquiries, "query", query)
    bot = AsyncMock()
    bot.send_message.side_effect = [RuntimeError(), None]
    monkeypatch.setattr(config, "rest_admin_bot", bot)
    client = TestClient(app)
    assert client.post(PATH, json=DATA).status_code == 401
    assert client.post(PATH, headers=HEADERS, json={**DATA, "postcode": "wrong"}).status_code == 422
    query.assert_not_called()
    assert client.post(PATH, headers=HEADERS, json=DATA).status_code == status
    sent = [call.kwargs for call in bot.send_message.await_args_list]
    assert [item["chat_id"] for item in sent] == ([42, 43] if result == "saved" else [])
    for item in sent:
        assert item["parse_mode"] is None and "reply_markup" not in item
        assert "BR6 0AA" in item["text"] and "+447700900123" in item["text"]
