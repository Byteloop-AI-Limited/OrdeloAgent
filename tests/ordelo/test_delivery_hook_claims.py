"""Tests for ordelo/delivery_hook_claims.py: the claim_delivery_hook RPC wrapper.

Fakes the RPC contract of ordelo_datamodels/delivery/delivery_hook_claim.sql ({result: claimed | duplicate | bad_input})
and covers every result value plus the fail-open paths (RPC error, unexpected shape).
"""

from __future__ import annotations

import pytest

from ordelo import delivery_hook_claims as claims


class _Resp:
    def __init__(self, data):
        self.data = data


class _FakeRpcClient:
    def __init__(self, data=None, error: Exception | None = None):
        self.data, self.error, self.calls = data, error, []

    def rpc(self, name, params):
        self.calls.append((name, params))
        client = self

        class _Call:
            def execute(self_inner):
                if client.error is not None:
                    raise client.error
                return _Resp(client.data)

        return _Call()


@pytest.mark.parametrize(
    "data, result, should_run",
    [
        ({"result": "claimed"}, "claimed", True),
        ({"result": "duplicate"}, "duplicate", False),
        ({"result": "bad_input"}, "bad_input", True),
        ({"result": "something_new"}, "error", True),
        (None, "error", True),
    ],
)
async def test_claim_delivery_hook_maps_every_result(monkeypatch, data, result, should_run):
    fake = _FakeRpcClient(data=data)
    monkeypatch.setattr(claims, "client_ordelo_service", fake)

    claim = await claims.claim_delivery_hook("ELAS-GKSH-28", claims.NO_RIDER_FOUND)

    assert (claim.result, claim.should_run) == (result, should_run)
    assert fake.calls == [("claim_delivery_hook", {"p_order_number": "ELAS-GKSH-28", "p_hook": "no_rider_found"})]


async def test_claim_delivery_hook_fails_open_on_rpc_error(monkeypatch):
    monkeypatch.setattr(claims, "client_ordelo_service", _FakeRpcClient(error=RuntimeError("down")))

    claim = await claims.claim_delivery_hook("ELAS-GKSH-28", claims.NO_RIDER_FOUND)

    assert claim.result == "error" and claim.should_run
