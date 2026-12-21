"""Tests for the operator CLI ordelo_ops.cli (failed-delivery)."""

from __future__ import annotations

import json

import pytest

from ordelo_ops import cli


class _Cursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    def __init__(self, row):
        self.row = row
        self.queries: list[tuple[str, tuple]] = []
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        return _Cursor(self.row)

    def commit(self):
        self.committed = True


def test_preview_is_read_only_and_prints_no_customer_data(capsys):
    conn = _FakeConn(("ELAS-TEST-1", 42, "pickedup", "assigned"))
    code = cli.run_failed_delivery(
        order_number="ELAS-TEST-1",
        dispatch_id=42,
        operator="ops",
        apply=False,
        connect=lambda: conn,
    )
    assert code == 0
    assert conn.committed is False
    assert "delivery_record_failed" not in conn.queries[0][0]
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "mode": "preview",
        "order_number": "ELAS-TEST-1",
        "dispatch_id": 42,
        "dispatch_status": "pickedup",
        "summary_status": "assigned",
    }


def test_preview_not_found_exits_nonzero(capsys):
    conn = _FakeConn(None)
    code = cli.run_failed_delivery(
        order_number="ELAS-MISS-1",
        dispatch_id=99,
        operator="ops",
        apply=False,
        connect=lambda: conn,
    )
    assert code == 1
    assert json.loads(capsys.readouterr().out)["result"] == "not_found"


@pytest.mark.parametrize("result, expected_code, expected_reconcile", [
    ("recorded", 0, 1),
    ("already_failed", 0, 1),
    ("already_completed", 1, 0),
    ("not_picked_up", 1, 0),
    ("invalid", 1, 0),
    ("disabled", 1, 0),
])
def test_apply_handles_each_rpc_result(capsys, result, expected_code, expected_reconcile):
    payload = {"result": result}
    if result in ("recorded", "already_failed"):
        payload["event_key"] = "delivery_failed:42"
    conn = _FakeConn((payload,))
    reconciled = []

    async def fake_reconcile():
        reconciled.append(1)
        return {"pending": 1, "customer_released": 1, "rider_closed": 1, "alerts": 0, "errors": 0}

    code = cli.run_failed_delivery(
        order_number="ELAS-TEST-1",
        dispatch_id=42,
        operator="ops",
        apply=True,
        connect=lambda: conn,
        reconcile=fake_reconcile,
    )
    assert code == expected_code
    assert conn.committed is True
    assert conn.queries[0][1] == ("ELAS-TEST-1", 42, "refused_by_customer", "ops")
    assert len(reconciled) == expected_reconcile
    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert lines[0] == payload
