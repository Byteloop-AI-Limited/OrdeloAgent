"""S1 fences that must hold before the first ORDELO_WA peer thread or bind.

Written as strict xfails in S0.1 and turned on in S1. See
plans/archive/ordelo-whatsapp-aggregator/technical-implementation.md "Fence before
first peer thread write".

Key Functions:
  - test_close_threads_never_touches_a_peer_thread_without_agent
  - test_run_system_message_refuses_a_peer_thread
  - test_debug_state_by_thread_refuses_a_malformed_peer_id
  - test_sweep_only_fans_out_to_channels_this_worker_supports
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request, Response

from utils_common.notify import customer_notifier as n
from utils_common.ordelo_wa.keys import format_peer_thread_id
from watomation.routers import delivery_hooks, thread_hooks

PEER_THREAD = format_peer_thread_id(uuid.UUID("0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21"))
SAME_PHONE = "447400000000"

class _JsonRequest:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


async def test_close_threads_never_touches_a_peer_thread_without_agent(monkeypatch, patch_pg_pool, fake_async_wa) -> None:
    """job_close_thread's payload omits 'agent'. A peer row must cause no
    phone-wide inactivation and no operations goodbye, even when the same
    phone also has legacy threads."""
    monkeypatch.setattr(delivery_hooks, "_async_wa_client", fake_async_wa)
    monkeypatch.setattr(delivery_hooks.rider_threads, "describe", AsyncMock(return_value=None))
    made_inactive = []

    class _Handler:
        def __init__(self, pool):
            pass

        async def make_threads_inactive(self, recipient):
            made_inactive.append(recipient)

    monkeypatch.setattr("utils_common.thread_management.ThreadHandler", _Handler)

    await delivery_hooks.close_threads(_JsonRequest([{"thread_id": PEER_THREAD, "recipient": SAME_PHONE}]))

    assert made_inactive == []
    assert fake_async_wa.sent == []


async def test_run_system_message_refuses_a_peer_thread(monkeypatch) -> None:
    run = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(thread_hooks, "run_rider_agent_w_custom_msg", run)
    request = thread_hooks.RunSystemMessageRequest(thread_id=PEER_THREAD, recipient=SAME_PHONE, update_message="wake")
    with pytest.raises(HTTPException):
        await thread_hooks.run_system_message(request)
    run.assert_not_awaited()


async def test_debug_state_by_thread_refuses_a_malformed_peer_id(monkeypatch, patch_supabase_client) -> None:
    """Malformed peer IDs never fall through to a local checkpoint or reach the peer."""
    def _no_client(**kwargs):
        pytest.fail("Malformed peer IDs must not initiate an HTTP request")

    monkeypatch.setattr(thread_hooks.httpx, "AsyncClient", _no_client)
    request = Request({"type": "http", "client": ("127.0.0.1", 12345), "headers": [(b"host", b"localhost:3100")]})
    result = await thread_hooks.debug_state_by_thread_path("ordelo_wa-malformed", request, Response())

    assert result.status_code == 404
    assert patch_supabase_client.calls == []


async def test_sweep_only_fans_out_to_channels_this_worker_supports(monkeypatch, patch_pg_pool) -> None:
    """Old workers must not claim whatsapp_agg rows they would terminally skip."""
    monkeypatch.setattr(n, "dispatch", AsyncMock())
    await n.sweep_pending()
    outbox_insert = next(q.sql for q in patch_pg_pool.all_executes if "INSERT INTO notification_outbox" in q.sql)
    assert "s.channel" in outbox_insert


async def test_close_threads_still_closes_legacy_threads_for_the_same_phone(monkeypatch, patch_pg_pool, fake_async_wa) -> None:
    monkeypatch.setattr(delivery_hooks, "_async_wa_client", fake_async_wa)
    monkeypatch.setattr(delivery_hooks.rider_threads, "describe", AsyncMock(return_value=None))
    made_inactive = []

    class _Handler:
        def __init__(self, pool):
            pass

        async def make_threads_inactive(self, recipient):
            made_inactive.append(recipient)

    monkeypatch.setattr("utils_common.thread_management.ThreadHandler", _Handler)
    out = await delivery_hooks.close_threads(_JsonRequest([
        {"thread_id": PEER_THREAD, "recipient": SAME_PHONE},
        {"thread_id": "SFCS-legacy", "recipient": SAME_PHONE},
        {"thread_id": "ordelo_wa-malformed", "recipient": SAME_PHONE},
    ]))
    assert out == {"status": "success", "processed_count": 3}
    assert made_inactive == [SAME_PHONE]
    assert len(fake_async_wa.sent) == 1


async def test_run_system_message_still_runs_legacy_threads(monkeypatch) -> None:
    run = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(thread_hooks, "run_rider_agent_w_custom_msg", run)
    request = thread_hooks.RunSystemMessageRequest(thread_id="ORDELO-dispatch-9", recipient="RIDER01", update_message="wake")
    await thread_hooks.run_system_message(request)
    run.assert_awaited_once()
