"""The signed Print link (PrintLinks) and what goes on the paper. Pure: no database, no Telegram."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from freezegun import freeze_time

from channels.telegram.rest_admin.order_cards.model import OrderRef
from channels.telegram.rest_admin.receipts.model import Receipt
from channels.telegram.rest_admin.receipts.printing import LINK_TTL_SECS, PrintLinks, paper

from .test_receipt_model import snap

ORDER = OrderRef("ELAS-CEKT-22", "delivery")
BASE = "https://agent.example.com"
LINKS = PrintLinks("123456:TEST-token")


def parts(url):
    query = parse_qs(urlsplit(url).query)
    return int(query["exp"][0]), query["sig"][0]


@pytest.mark.parametrize("base", [BASE, BASE + "/"])
def test_link_opens_the_print_route_and_is_valid(base):
    url = LINKS.url(ORDER, base)
    assert url.startswith("https://agent.example.com/telegram/rest-admin/receipts/delivery/ELAS-CEKT-22/print?exp=")
    assert LINKS.is_valid(ORDER, *parts(url))
    assert "TEST-token" not in url


@pytest.mark.parametrize("base", ["", "http://localhost:3100"])
def test_no_link_without_a_public_https_address(base):
    assert LINKS.url(ORDER, base) is None


def test_link_expires():
    with freeze_time("2026-10-15 12:00:00") as clock:
        expires, sig = parts(LINKS.url(ORDER, BASE))
        clock.tick(LINK_TTL_SECS - 1)
        assert LINKS.is_valid(ORDER, expires, sig)
        clock.tick(1)
        assert not LINKS.is_valid(ORDER, expires, sig)


def test_link_is_only_good_for_its_own_order_expiry_and_bot():
    expires, sig = parts(LINKS.url(ORDER, BASE))
    assert not LINKS.is_valid(OrderRef("ELAS-CEKT-23", "delivery"), expires, sig)
    assert not LINKS.is_valid(OrderRef("ELAS-CEKT-22", "takeaway"), expires, sig)
    assert not LINKS.is_valid(ORDER, expires + 1, sig)
    assert not LINKS.is_valid(ORDER, expires, "é")
    assert not PrintLinks("654321:OTHER").is_valid(ORDER, expires, sig)


def test_paper_has_every_item_and_the_full_notes_but_no_customer_details():
    items = [{"qty": 1, "name": f"Item {n} " + "x" * 80, "line_total": 1.0, "mods": []} for n in range(100)]
    p = paper(Receipt.from_snapshot(snap(items=items, notes="n" * 2000)))
    assert len(p["items"]) == 100 and len(p["notes"]) == 2000
    assert (p["kind"], p["time_label"], p["time"], p["code"], p["total"]) == ("Delivery", "Pickup", "1:00 PM", 47, "£21.50")
    assert "1 Test Street" not in str(p) and "4474" not in str(p)


def test_paper_copes_with_missing_values():
    p = paper(Receipt.from_snapshot(snap(order_type="takeaway", rest_code=None, pickup_at=None, total=None,
                                         small_order_fee=None, notes=None, items=[])))
    assert (p["kind"], p["time"], p["total"], p["code"], p["notes"]) == ("Collection", "—", "—", None, "")
