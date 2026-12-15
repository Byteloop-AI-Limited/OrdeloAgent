"""Tests for Ordelo WhatsApp rider-location RPC wrappers, ticket route, and peer wakes."""

from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from utils_common.ordelo_wa import rider_location
from watomation.routers import customer_support_hooks


async def test_process_prompt_ticket_prompts_only_claimed(monkeypatch) -> None:
    ticket, request_id = uuid4(), uuid4()
    prompted = []

    async def _claim(_ticket):
        return rider_location.PromptClaim("claimed", request_id, "SFCS-1", 17, "447700900111")

    class _WaLocation:
        async def prompt_rider(self, *args, **kwargs):
            prompted.append((args, kwargs))

    monkeypatch.setattr(rider_location, "prompt_claim", _claim)
    monkeypatch.setattr("ordelo.wa_location.WaLocation", _WaLocation)
    assert await rider_location.process_prompt_ticket(ticket) == "claimed"
    assert prompted == [((request_id,), {"order_number": "SFCS-1", "dispatch_id": 17, "rider_id": "447700900111", "requested_by": "ordelo_wa"})]

    async def _missing(_ticket):
        return rider_location.PromptClaim("missing")

    monkeypatch.setattr(rider_location, "prompt_claim", _missing)
    assert await rider_location.process_prompt_ticket(ticket) == "missing"
    assert len(prompted) == 1


def test_rider_location_route_schedules_one_task_and_rejects_bad_header(monkeypatch) -> None:
    seen = []

    async def _process(ticket):
        seen.append(ticket)

    monkeypatch.setattr(customer_support_hooks, "process_prompt_ticket", _process)
    app = FastAPI()
    app.include_router(customer_support_hooks.router, prefix="/customer-support")
    client = TestClient(app)
    ticket = uuid4()
    assert client.post("/customer-support/rider-location", headers={"X-Ordelo-Location": str(ticket)}, json={}).status_code == 204
    assert client.post("/customer-support/rider-location", headers={"X-Ordelo-Location": "bad"}, json={}).status_code == 422
    assert seen == [ticket]


async def test_wake_posts_ticket_header(monkeypatch) -> None:
    ticket = uuid4()
    posted = {}

    async def _base(**_kwargs):
        return "https://peer.example"

    class _Response:
        def raise_for_status(self):
            return None

    class _Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, *, headers, json):
            posted.update(url=url, headers=headers, json=json)
            return _Response()

    monkeypatch.setattr(rider_location, "get_ordelo_wa_app_url_async", _base)
    monkeypatch.setattr(rider_location.httpx, "AsyncClient", _Client)
    await rider_location.wake_rider_location(ticket)
    assert posted == {
        "url": "https://peer.example/rider-location-wake",
        "headers": {"X-Ordelo-Location": str(ticket)},
        "json": {},
    }


async def test_wake_rider_locations_continues_after_one_failure(monkeypatch) -> None:
    tickets = [uuid4(), uuid4()]
    woken = []

    async def _unclaimed():
        return tickets

    async def _wake(ticket):
        if ticket == tickets[0]:
            raise RuntimeError("offline")
        woken.append(ticket)

    monkeypatch.setattr(rider_location, "unclaimed", _unclaimed)
    monkeypatch.setattr(rider_location, "wake_rider_location", _wake)
    assert await rider_location.wake_rider_locations() == 1
    assert woken == [tickets[1]]
