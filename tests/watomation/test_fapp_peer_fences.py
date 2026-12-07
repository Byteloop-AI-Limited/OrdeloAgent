"""S0 fences on the sys-admin diagnostics in fapp_ordelo_agent: peer threads are never read or listed.

Key Functions:
  - test_debug_state_by_thread_refuses_a_peer_thread_before_any_read
  - test_threads_listing_omits_peer_rows
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException


@pytest.fixture
def fapp(monkeypatch):
    from config import waba_business_settings

    monkeypatch.setattr(waba_business_settings, "private_key_base64", "dGVzdA==")
    from watomation import fapp_ordelo_agent

    return fapp_ordelo_agent


@pytest.mark.parametrize("thread_id", [
    "ORDELO_WA-0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21",
    "ordelo_wa-malformed",
])
async def test_debug_state_by_thread_refuses_a_peer_thread_before_any_read(fapp, monkeypatch, thread_id) -> None:
    async def _no_pool():
        raise AssertionError("pool must not be touched for a peer thread")

    monkeypatch.setattr(fapp, "pg_settings", SimpleNamespace(get_pool=_no_pool))
    with pytest.raises(HTTPException) as err:
        await fapp.debug_state_by_thread_path(thread_id)
    assert err.value.status_code == 404


async def test_threads_listing_omits_peer_rows(fapp, monkeypatch) -> None:
    rows = [
        {"thread_id": "ORDELO-dispatch-1", "agent": "ORDELO", "dtts": "d1", "is_active": True},
        {"thread_id": "ORDELO_WA-0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21", "agent": "ORDELO_WA", "dtts": "d2", "is_active": True},
        {"thread_id": "ordelo_wa-odd", "agent": None, "dtts": "d3", "is_active": False},
        {"thread_id": "SFCS-legacy", "agent": "ORDELO_WA", "dtts": "d4", "is_active": False},
    ]

    class _Query:
        def __getattr__(self, name):
            return lambda *a, **k: self

        def execute(self):
            return SimpleNamespace(data=rows)

    monkeypatch.setattr(fapp, "client_ordelo", SimpleNamespace(table=lambda name: _Query()))
    out = await fapp.get_threads("447700900001")
    assert out == [{"thread_id": "ORDELO-dispatch-1", "dtts": "d1", "is_active": True}]
