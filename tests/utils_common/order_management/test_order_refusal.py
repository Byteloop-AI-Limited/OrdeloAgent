"""create_food_order_with_items refusals (order_intake_block) reach the WhatsApp order path as typed errors."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from postgrest.exceptions import APIError

from utils_common.order_management import order_service
from utils_common.order_management.order_service import order_refusal


@pytest.mark.parametrize("msg, code", [
    ("{'code': 'P0C01', 'message': 'order_refused: closed_date'}", "restaurant_closed"),
    ("order_refused: hidden_items DETAIL ...", "items_unavailable"),
    ("{'code': 'P0C02'}", "items_unavailable"),
    ("duplicate key value violates unique constraint", None),
])
def test_order_refusal(msg, code):
    assert order_refusal(msg) == code


async def test_insert_maps_the_refusal(monkeypatch):
    class Client:
        def rpc(self, name, args):
            def boom():
                raise RuntimeError("{'code': 'P0C02', 'message': 'order_refused: hidden_items'}")
            return SimpleNamespace(execute=boom)

    monkeypatch.setattr(order_service, "client_ordelo", Client())
    out = await order_service._insert_order_rpc({"order_id": "X"}, [])
    assert out == {"success": False, "error": "items_unavailable",
                   "details": order_service.REFUSAL_MESSAGES["items_unavailable"], "duplicate_order_id": False}


@pytest.mark.parametrize("detail, code, mode_refusal, should_alert, alert_fails", [
    (json.dumps({"result": "closed_date"}), "P0C01", False, False, False),
    (json.dumps({"result": "mode_closed"}), "P0C01", True, False, False),
    (json.dumps({"result": "test_only"}), "P0C01", True, False, False),
    (json.dumps({"result": "mode_check_failed"}), "P0C01", True, True, False),
    (json.dumps({"result": "mode_check_failed"}), "P0C01", True, True, True),
    (json.dumps({"result": "mode_check_failed"}), "P0C02", False, False, False),
    (None, "P0C01", False, False, False),
    ("invalid JSON", "P0C01", False, False, False),
    ("[]", "P0C01", False, False, False),
    ('{"result": ["mode_check_failed"]}', "P0C01", False, False, False),
])
async def test_insert_uses_structured_refusal_detail(monkeypatch, detail, code, mode_refusal, should_alert, alert_fails):
    def boom():
        raise APIError({"code": code, "message": "order_refused", "details": detail})

    client = SimpleNamespace(rpc=lambda *_: SimpleNamespace(execute=boom))
    monkeypatch.setattr(order_service, "client_ordelo", client)
    alert = AsyncMock(side_effect=RuntimeError("sender down") if alert_fails else None)
    monkeypatch.setattr(order_service.ops_alerts, "alert_ops", alert)

    out = await order_service._insert_order_rpc({"order_id": "X", "order_number": "ELAS-X"}, [])

    refusal = "restaurant_closed" if code == "P0C01" else "items_unavailable"
    message = (
        "Sorry, the restaurant is not taking orders right now."
        if mode_refusal else order_service.REFUSAL_MESSAGES[refusal]
    )
    assert out == {"success": False, "error": refusal, "details": message, "duplicate_order_id": False}
    if should_alert:
        alert.assert_awaited_once_with("Order intake refused for ELAS: mode_check_failed")
    else:
        alert.assert_not_called()
