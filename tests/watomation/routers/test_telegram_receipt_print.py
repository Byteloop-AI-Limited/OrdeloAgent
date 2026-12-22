"""Tests for watomation.routers.telegram_receipt_print using a minimal FastAPI app and a real signed link."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from channels.telegram.rest_admin.order_cards import OrderRef
from channels.telegram.rest_admin.receipts import Receipts
from channels.telegram.rest_admin.receipts.printing import PrintLinks
from tests.channels.telegram.test_receipt_model import snap
from watomation.routers import telegram_receipt_print

BASE = "https://testserver"
LINKS = PrintLinks("123456:TEST-token")
ORDER = OrderRef("ELAS-CEKT-22", "delivery")


class FakeStore:
    def __init__(self):
        self.result = snap()
        self.calls = []

    async def snapshot(self, order, dispatch_id):
        self.calls.append((order, dispatch_id))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def env():
    store = FakeStore()
    app = FastAPI()
    app.include_router(telegram_receipt_print.router)
    receipts = Receipts(None, "rest_admin", store=store, io=object(), print_links=LINKS)
    app.state.telegram_bots = {"rest_admin": SimpleNamespace(key="rest_admin", receipts=receipts)}
    return TestClient(app, base_url="https://testserver"), store, app


def test_signed_link_shows_the_receipt_and_prints(env):
    client, store, _ = env
    r = client.get(LINKS.url(ORDER, BASE))
    assert r.status_code == 200 and "window.print()" in r.text
    for part in ("ELAS-CEKT-22", "47", "DELIVERY", "1:00 PM", "2 x Chicken Shawarma", "£17.00", "extra garlic sauce",
                 "Small order fee", "£21.50", "Please ring the bell twice"):
        assert part in r.text, part
    assert "1 Test Street" not in r.text and "4474" not in r.text
    assert r.headers["cache-control"] == "private, no-store" and r.headers["referrer-policy"] == "no-referrer"
    assert store.calls == [(ORDER, None)]  # None = the job as it is now


def test_order_text_is_escaped(env):
    client, store, _ = env
    store.result = snap(notes="<script>alert(1)</script>")
    text = client.get(LINKS.url(ORDER, BASE)).text
    assert "&lt;script&gt;alert(1)" in text and "<script>alert(1)" not in text


def test_pay_at_restaurant_takeaway_tells_staff_to_collect(env):
    client, store, _ = env
    store.result = snap(order_type="takeaway", pay_at_restaurant=True)
    text = client.get(LINKS.url(OrderRef("ELAS-CEKT-22", "takeaway"), BASE)).text
    assert "COLLECTION" in text and "COLLECT £21.50" in text


@pytest.mark.parametrize("change", [("ELAS-CEKT-22", "ELAS-CEKT-23"), ("delivery", "takeaway"), ("sig=", "sig=0"), ("?exp=", "?x=")])
def test_a_link_that_was_not_signed_never_reads_the_order(env, change):
    client, store, _ = env
    r = client.get(LINKS.url(ORDER, BASE).replace(*change))
    assert r.status_code == 404 and "expired" in r.text and "window.print" not in r.text
    assert store.calls == []


@pytest.mark.parametrize("result", [None, snap("gone")])
def test_vanished_order_prints_nothing(env, result):
    client, store, _ = env
    store.result = result
    r = client.get(LINKS.url(ORDER, BASE))
    assert r.status_code == 404 and "window.print" not in r.text


def test_database_failure_and_missing_bot_ask_to_try_again(env):
    client, store, app = env
    store.result = RuntimeError("db down")
    r = client.get(LINKS.url(ORDER, BASE))
    assert r.status_code == 503 and "reload" in r.text and "db down" not in r.text
    app.state.telegram_bots = {}
    assert client.get(LINKS.url(ORDER, BASE)).status_code == 503


def test_the_app_mounts_the_route():
    """Importing the app needs the WhatsApp flow keys, so the wiring line is checked in the source (as in test_pause_hooks)."""
    src = (Path(telegram_receipt_print.__file__).parents[1] / "fapp_ordelo_agent.py").read_text()
    assert "app.include_router(telegram_receipt_print.router)" in src
