"""The backend sends opaque order-event tickets to the WhatsApp peer."""

from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from utils_common.ordelo_wa import progress


@pytest.mark.parametrize("order_number", ["STRK-TEST-1", None])
async def test_wake_pending_posts_order_event_tickets(monkeypatch, order_number):
    tickets = [uuid4(), uuid4()]
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(503 if len(requests) == 1 else 204)

    fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(progress.httpx, "AsyncClient", lambda **kwargs: fake_client)
    stage = AsyncMock(return_value=[{"ticket": ticket} for ticket in tickets])
    monkeypatch.setattr(progress, "query", stage)
    monkeypatch.setattr(progress, "get_ordelo_wa_app_url_async", AsyncMock(return_value="https://peer.example"))

    assert await progress.wake_pending(order_number) == 2
    stage.assert_awaited_once_with("SELECT public.ordelo_wa_stage_order_events(%s) AS ticket", (order_number,))
    assert [(str(req.url), req.method, req.headers["X-Ordelo-Event"], req.content) for req in requests] == [
        ("https://peer.example/order-event-wake", "POST", str(ticket), b"") for ticket in tickets
    ]
