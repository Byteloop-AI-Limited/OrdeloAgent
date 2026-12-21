"""Tests for utils_common/notify/failed_delivery.py and the unmapped delivery-failed-recorded outbox row."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from config.params import WEBHOOK_PATHS, _resolve_rest_ref
from utils_common.notify import customer_notifier, failed_delivery

FIXTURE = json.loads((Path(__file__).resolve().parents[2] / "fixtures" / "delivery_failed.json").read_text())


def _row(**overrides):
    base = {
        "event_key": "delivery_failed:4242",
        "order_number": "ELAS-TEST-01",
        "dispatch_id": 4242,
        "reason": "refused_by_customer",
        "web": False,
        "customer_released_at": None,
        "customer_notice_status": "pending",
        "rider_closed_at": None,
        "rider_notice_status": "pending",
        "rider_id": "R1",
        "thread_id": "ORDELO-dispatch-4242",
        "delivery_summary": {k: v for k, v in FIXTURE.items() if k not in ("dispatch_id", "event_key", "reason")},
    }
    base.update(overrides)
    return base


class _FakeHttpClient:
    def __init__(self, responses, calls):
        self._responses = responses
        self._calls = calls

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None):
        self._calls.append((url, json))
        resp = self._responses.pop(0) if isinstance(self._responses, list) else self._responses
        if isinstance(resp, Exception):
            raise resp
        return resp


def _resp(status: int, body: dict | None = None):
    return SimpleNamespace(status_code=status, json=(lambda: body if body is not None else {}))


def _patch_rpcs(monkeypatch, *, rows=(), mark_result="marked", claim_result="claimed", alerts=()):
    calls = []

    async def fake_rpc(name, params=None):
        calls.append((name, params or {}))
        if name == "delivery_failure_pending":
            return list(rows)
        if name == "delivery_failure_mark":
            return {"result": mark_result}
        if name == "delivery_failure_claim_notice":
            return {"result": claim_result}
        if name == "delivery_failure_finish_notice":
            return {"result": "finished"}
        if name == "delivery_failure_claim_alerts":
            return list(alerts)
        raise AssertionError(f"unexpected RPC {name}")

    monkeypatch.setattr(failed_delivery, "_rpc", fake_rpc)
    return calls


def _patch_rider_side(monkeypatch, *, agent_result="Done", close_error=None):
    events = []

    async def fake_agent(**kw):
        events.append(("agent", kw))
        if isinstance(agent_result, Exception):
            raise agent_result
        return agent_result

    async def fake_card_state(thread_id):
        return "tg:1:2", "Sam"

    async def fake_for_dispatch(dispatch_id, rider_id=None):
        return object()

    async def fake_redraw(messenger, ref, dispatch_id, rider_name=None):
        events.append(("redraw", dispatch_id))

    async def fake_menu(rider_id):
        events.append(("menu", rider_id))

    async def fake_close(thread_id):
        events.append(("close", thread_id))
        if close_error is not None:
            raise close_error
        return True

    monkeypatch.setattr(failed_delivery, "_read_card_state", fake_card_state)
    monkeypatch.setattr("ordelo.agents.agent_runner.run_rider_agent_w_custom_msg", fake_agent)
    monkeypatch.setattr("ordelo.rider_messaging.for_dispatch", fake_for_dispatch)
    monkeypatch.setattr("ordelo.rider_job_card.redraw", fake_redraw)
    monkeypatch.setattr("channels.telegram.rider.commands.sync_rider_menu", fake_menu)
    monkeypatch.setattr("ordelo.agents.rider_threads.close", fake_close)
    return events


async def test_customer_released_then_not_retained_and_chks_maps_to_elas(monkeypatch):
    http_calls = []
    responses = [_resp(200, {"result": "released"}), _resp(200, {"result": "not_retained"})]
    monkeypatch.setattr(
        failed_delivery.httpx, "AsyncClient", lambda **kw: _FakeHttpClient(responses, http_calls)
    )

    async def fake_url(rest_ref, webhook_type):
        assert webhook_type == "delivery-failed"
        resolved = _resolve_rest_ref(rest_ref)
        return f"https://app.example/{WEBHOOK_PATHS[webhook_type].format(rest_ref=resolved)}"

    monkeypatch.setattr(failed_delivery, "get_restaurant_webhook_url_async", fake_url)
    rpc_calls = _patch_rpcs(monkeypatch, rows=[_row(order_number="CHKS-TEST-01", rider_closed_at="2026-12-21T10:00:00Z")])

    first = await failed_delivery.reconcile_failed_deliveries()
    assert first["customer_released"] == 0
    assert ("delivery_failure_mark", {"p_event_key": "delivery_failed:4242", "p_step": "customer_released"}) not in rpc_calls

    rpc_calls.clear()
    second = await failed_delivery.reconcile_failed_deliveries()
    assert second["customer_released"] == 1
    assert ("delivery_failure_mark", {"p_event_key": "delivery_failed:4242", "p_step": "customer_released"}) in rpc_calls
    assert http_calls[0][0] == "https://app.example/rider-event-hooks/ELAS/delivery-failed"
    assert http_calls[0][1]["dispatch_id"] == 4242
    assert http_calls[0][1]["event_key"] == "delivery_failed:4242"
    assert http_calls[0][1]["reason"] == "refused_by_customer"


@pytest.mark.parametrize("resp", [_resp(404), _resp(409, {"result": "not_recorded"}), _resp(500), httpx.ReadTimeout("timeout")])
async def test_customer_non_final_responses_stay_pending(monkeypatch, resp):
    http_calls = []
    monkeypatch.setattr(
        failed_delivery.httpx, "AsyncClient", lambda **kw: _FakeHttpClient(resp, http_calls)
    )

    async def fake_url(rest_ref, webhook_type):
        return f"https://app.example/rider-event-hooks/{rest_ref}/delivery-failed"

    monkeypatch.setattr(failed_delivery, "get_restaurant_webhook_url_async", fake_url)
    rpc_calls = _patch_rpcs(monkeypatch, rows=[_row(rider_closed_at="2026-12-21T10:00:00Z")])

    summary = await failed_delivery.reconcile_failed_deliveries()
    assert summary["customer_released"] == 0
    assert not [c for c in rpc_calls if c[0] == "delivery_failure_mark"]


async def test_web_row_skips_customer_http_and_closes_rider(monkeypatch):
    async def no_http(*a, **kw):
        raise AssertionError("web order must not POST to a restaurant app")

    monkeypatch.setattr(failed_delivery, "get_restaurant_webhook_url_async", no_http)
    rpc_calls = _patch_rpcs(monkeypatch, rows=[_row(web=True)])
    events = _patch_rider_side(monkeypatch)

    summary = await failed_delivery.reconcile_failed_deliveries()
    assert summary["customer_released"] == 0 and summary["rider_closed"] == 1
    assert ("delivery_failure_mark", {"p_event_key": "delivery_failed:4242", "p_step": "rider_closed"}) in rpc_calls
    assert ("close", "ORDELO-dispatch-4242") in events


async def test_no_thread_just_marks_rider_closed(monkeypatch):
    rpc_calls = _patch_rpcs(monkeypatch, rows=[_row(web=True, thread_id=None)])
    summary = await failed_delivery.reconcile_failed_deliveries()
    assert summary["rider_closed"] == 1
    assert not [c for c in rpc_calls if c[0] == "delivery_failure_claim_notice"]
    assert ("delivery_failure_mark", {"p_event_key": "delivery_failed:4242", "p_step": "rider_closed"}) in rpc_calls


async def test_failed_agent_turn_still_finishes_false_and_closes_thread(monkeypatch):
    rpc_calls = _patch_rpcs(monkeypatch, rows=[_row(web=True)])
    events = _patch_rider_side(monkeypatch, agent_result=RuntimeError("llm down"))

    summary = await failed_delivery.reconcile_failed_deliveries()
    assert summary["rider_closed"] == 1
    assert ("delivery_failure_finish_notice", {"p_event_key": "delivery_failed:4242", "p_notice": "rider", "p_ok": False}) in rpc_calls
    assert ("redraw", 4242) in events
    assert ("menu", "R1") in events
    assert ("close", "ORDELO-dispatch-4242") in events


async def test_already_claimed_rider_notice_skips_agent_but_closes_thread(monkeypatch):
    rpc_calls = _patch_rpcs(monkeypatch, rows=[_row(web=True)], claim_result="already_claimed")
    events = _patch_rider_side(monkeypatch)

    summary = await failed_delivery.reconcile_failed_deliveries()
    assert summary["rider_closed"] == 1
    assert not [e for e in events if e[0] == "agent"]
    assert not [c for c in rpc_calls if c[0] == "delivery_failure_finish_notice"]
    assert ("close", "ORDELO-dispatch-4242") in events


async def test_thread_close_failure_leaves_row_pending(monkeypatch):
    rpc_calls = _patch_rpcs(monkeypatch, rows=[_row(web=True)])
    _patch_rider_side(monkeypatch, close_error=RuntimeError("pg down"))

    summary = await failed_delivery.reconcile_failed_deliveries()
    assert summary["rider_closed"] == 0 and summary["errors"] == 1
    assert not [c for c in rpc_calls if c[0] == "delivery_failure_mark"]


async def test_bad_row_does_not_stop_later_rows_or_alerts(monkeypatch):
    rows = [
        _row(event_key="delivery_failed:1", dispatch_id=1, order_number="ELAS-BAD-1", web=True, thread_id="ORDELO-dispatch-1"),
        _row(event_key="delivery_failed:2", dispatch_id=2, order_number="ELAS-OK-2", web=True, thread_id=None),
    ]
    alerts = [{"event_key": "delivery_failed:9", "order_number": "ELAS-OLD-9", "dispatch_id": 9, "kind": "customer_release"}]
    rpc_calls = _patch_rpcs(monkeypatch, rows=rows, alerts=alerts)

    async def selective_close(thread_id):
        if thread_id == "ORDELO-dispatch-1":
            raise RuntimeError("boom")
        return True

    _patch_rider_side(monkeypatch)
    monkeypatch.setattr("ordelo.agents.rider_threads.close", selective_close)

    ops_alerts = []

    async def fake_alert(text):
        ops_alerts.append(text)

    monkeypatch.setattr(failed_delivery, "alert_ops", fake_alert)

    summary = await failed_delivery.reconcile_failed_deliveries()
    assert summary == {"pending": 2, "customer_released": 0, "rider_closed": 1, "alerts": 1, "errors": 1}
    assert ("delivery_failure_mark", {"p_event_key": "delivery_failed:2", "p_step": "rider_closed"}) in rpc_calls
    assert len(ops_alerts) == 1
    assert "ELAS-OLD-9" in ops_alerts[0] and "customer_release" in ops_alerts[0] and "dispatch 9" in ops_alerts[0]


async def test_customer_notifier_skips_unmapped_delivery_failed_recorded(monkeypatch):
    assert "delivery-failed-recorded" not in WEBHOOK_PATHS
    finished = []

    async def fake_claim(outbox_id):
        return {
            "order_number": "ELAS-TEST-01",
            "active": True,
            "channel": "whatsapp_restaurant",
            "origin_channel": "whatsapp",
            "recipient": "447700900111",
            "destination": "447700900111",
            "detail_level": "full",
            "data": {"webhook_type": "delivery-failed-recorded", "payload": {"dispatch_id": 4242}},
        }

    async def fake_finish(outbox_id, status, error=None):
        finished.append((outbox_id, status, error))

    async def no_http(*a, **kw):
        raise AssertionError("unmapped webhook_type must not make an HTTP call")

    monkeypatch.setattr(customer_notifier, "_claim", fake_claim)
    monkeypatch.setattr(customer_notifier, "_finish", fake_finish)
    monkeypatch.setattr(customer_notifier.RestaurantAppWebhookAdapter, "send", no_http)

    await customer_notifier.dispatch(77)
    assert finished == [(77, "skipped", "No restaurant-app webhook for this event")]
