"""Tests for thread webhook router helpers.

Thread hook tests cover system-message execution, debug
endpoint delegation, and state-by-thread graph inspection using patched graph and
Supabase fakes. Stale-thread selection and restaurant dispatch now live entirely
in the scheduled PostgreSQL function.

Key Functions:
  - test_run_system_message_uses_recipient_or_fetches_active_thread
  - test_run_system_message_raises_when_thread_missing
  - test_debug_endpoint_wrappers_delegate_to_agent_runner
  - test_debug_state_by_thread_path_builds_graph_config
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from langchain_core.messages import HumanMessage

from tests.fixtures.fake_supabase import FakeSupabaseResponse
from watomation.routers import thread_hooks

LOCAL_URL = "http://localhost:3100"
DEBUG_PATH = "/thread-hooks/debug-state-by-thread"
DEBUG_THREAD_PATHS = (DEBUG_PATH, "/thread-hooks/debug-thread")
PEER_THREAD_ID = "ORDELO_WA-0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21"


def _thread_app():
    app = FastAPI()
    app.include_router(thread_hooks.router, prefix="/thread-hooks")
    return app


async def test_run_system_message_uses_recipient_or_fetches_active_thread(
    monkeypatch, patch_supabase_client
) -> None:
    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(thread_hooks, "run_rider_agent_w_custom_msg", _fake_run)
    request = thread_hooks.RunSystemMessageRequest(
        thread_id="thread-1",
        recipient="RIDER01",
        update_message="wake",
        state_update_dict={"x": 1},
    )

    result = await thread_hooks.run_system_message(request)
    assert result["recipient"] == "RIDER01"
    assert calls[-1] == {
        "recipient": "RIDER01",
        "system_msg": "wake",
        "state_update_dict": {"x": 1},
        "thread_id": "thread-1",  # R2: exactly the named thread, not "the rider's thread"
    }

    patch_supabase_client.register(
        table="thread",
        verb="select",
        response=FakeSupabaseResponse(
            data=[{"thread_id": "thread-2", "recipient": "RIDER02"}]
        ),
    )
    request = thread_hooks.RunSystemMessageRequest(
        thread_id="thread-2", update_message="wake"
    )
    result = await thread_hooks.run_system_message(request)
    assert result["recipient"] == "RIDER02"


async def test_run_system_message_404_when_the_named_thread_is_closed(monkeypatch) -> None:
    async def _closed(**kwargs):
        return None  # run_rider_agent_w_custom_msg never creates a thread; a closed one gives None

    monkeypatch.setattr(thread_hooks, "run_rider_agent_w_custom_msg", _closed)
    request = thread_hooks.RunSystemMessageRequest(thread_id="ORDELO-dispatch-9", recipient="RIDER01", update_message="wake")
    with pytest.raises(thread_hooks.HTTPException) as exc:
        await thread_hooks.run_system_message(request)
    assert exc.value.status_code == 404


async def test_run_system_message_raises_when_thread_missing(
    patch_supabase_client,
) -> None:
    patch_supabase_client.register(
        table="thread", verb="select", response=FakeSupabaseResponse(data=[])
    )

    with pytest.raises(HTTPException) as missing:
        await thread_hooks.run_system_message(
            thread_hooks.RunSystemMessageRequest(
                thread_id="missing", update_message="wake"
            )
        )
    assert missing.value.status_code == 404


async def test_debug_endpoint_wrappers_delegate_to_agent_runner(monkeypatch) -> None:
    async def _values(recipient):
        return {"recipient": recipient, "values": True}

    async def _state(recipient):
        return {"recipient": recipient, "state": True}

    monkeypatch.setattr(thread_hooks, "debug_state_values", _values)
    monkeypatch.setattr(thread_hooks, "debug_state", _state)

    assert await thread_hooks.debug_state_values_path("RIDER01") == {
        "recipient": "RIDER01",
        "values": True,
    }
    assert await thread_hooks.debug_state_path("RIDER01") == {
        "recipient": "RIDER01",
        "state": True,
    }
    assert await thread_hooks.debug_admin_state_path("ADMIN01") == {
        "recipient": "ADMIN01",
        "state": True,
    }
@pytest.mark.parametrize("route", DEBUG_THREAD_PATHS)
async def test_debug_state_by_thread_path_builds_graph_config(
    monkeypatch, patch_supabase_client, patch_pg_pool, route,
) -> None:
    patch_supabase_client.register(
        table="thread",
        verb="select",
        response=FakeSupabaseResponse(
            data=[{"thread_id": "thread-1", "recipient": "RIDER01"}]
        ),
    )
    seen = {}

    class _Graph:
        async def aget_state(self, config):
            seen["config"] = config
            return SimpleNamespace(values={"messages": [HumanMessage(content="hello")], "dispatch_id": 10})

    class _Builder:
        def compile(self, checkpointer=None):
            seen["checkpointer"] = checkpointer
            return _Graph()

    monkeypatch.setattr(thread_hooks, "builder", _Builder())
    monkeypatch.setattr(
        thread_hooks, "AsyncPostgresSaver", lambda pool: SimpleNamespace(pool=pool)
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_thread_app()), base_url=LOCAL_URL) as client:
        result = await client.get(route, params={"thread_id": "thread-1"})

    assert seen["config"] == {
        "configurable": {"thread_id": "thread-1", "recipient": "RIDER01"}
    }
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert result.json() == {
        "dispatch_id": 10,
        "messages": [{"HumanMessage": {"content": "hello", "additional_kwargs": {}}}],
    }


@pytest.mark.parametrize("route", DEBUG_THREAD_PATHS)
@pytest.mark.parametrize(
    "client_host,base_url,headers",
    [
        ("203.0.113.1", LOCAL_URL, {}),
        ("127.0.0.1", "https://rider-agent-test.ordelo.app", {}),
        ("127.0.0.1", LOCAL_URL, {"CF-Ray": "test"}),
        ("127.0.0.1", LOCAL_URL, {"X-Forwarded-For": "127.0.0.1"}),
    ],
)
async def test_debug_state_by_thread_refuses_remote_and_proxied_requests(
    monkeypatch, patch_supabase_client, client_host, base_url, headers, route,
) -> None:
    async def _no_peer(*args):
        pytest.fail("Remote requests must not reach the peer")

    monkeypatch.setattr(thread_hooks, "_read_peer_debug_state", _no_peer)
    transport = httpx.ASGITransport(app=_thread_app(), client=(client_host, 54321))
    async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
        result = await client.get(route, params={"thread_id": PEER_THREAD_ID}, headers=headers)

    assert result.status_code == 403
    assert "http://localhost:3100/docs" in result.json()["detail"]
    assert patch_supabase_client.calls == []


@pytest.mark.parametrize("route", DEBUG_THREAD_PATHS)
@pytest.mark.parametrize("peer_status,expected_status", [(200, 200), (404, 404), (503, 503), (None, 503)])
async def test_debug_state_by_thread_delegates_a_local_peer_thread(
    monkeypatch, patch_supabase_client, peer_status, expected_status, route,
) -> None:
    payload = {"thread_id": PEER_THREAD_ID, "is_active": False, "state": {"messages": ["saved message"]}}
    app_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=_thread_app()), base_url=LOCAL_URL)

    def _peer_response(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        assert request.url.port == 3101
        assert request.url.path == DEBUG_PATH
        assert dict(request.url.params) == {"thread_id": PEER_THREAD_ID}
        assert "cookie" not in request.headers
        if peer_status is None:
            raise httpx.ConnectError("peer offline", request=request)
        return httpx.Response(peer_status, json=payload)

    def _peer_client(**kwargs):
        assert kwargs["trust_env"] is False
        return async_client(transport=httpx.MockTransport(_peer_response), **kwargs)

    async_client = httpx.AsyncClient
    monkeypatch.setattr(thread_hooks.httpx, "AsyncClient", _peer_client)
    async with app_client:
        result = await app_client.get(route, params={"thread_id": PEER_THREAD_ID}, headers={"Cookie": "local=1"})

    assert result.status_code == expected_status
    if expected_status == 200:
        assert result.json() == payload
        assert result.headers["cache-control"] == "no-store"
    else:
        assert "state" not in result.json()
    assert patch_supabase_client.calls == []


@pytest.mark.parametrize("rows", [[], [{"recipient": "RIDER01", "agent": "ORDELO_WA"}]])
async def test_debug_state_by_thread_reports_missing_and_peer_owned_rows(monkeypatch, patch_supabase_client, rows):
    patch_supabase_client.register(table="thread", verb="select", response=FakeSupabaseResponse(data=rows))

    async def _no_pool():
        pytest.fail("Cannot read a checkpoint for a missing or peer-owned thread")

    monkeypatch.setattr(thread_hooks, "pg_settings", SimpleNamespace(get_pool=_no_pool))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_thread_app()), base_url=LOCAL_URL) as client:
        result = await client.get(DEBUG_PATH, params={"thread_id": "thread-1"})

    assert result.status_code == 404
    assert result.json() == {"detail": "Thread not found"}
