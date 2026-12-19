"""P7 wa_senders uncovered path coverage."""
from __future__ import annotations
from types import SimpleNamespace

import pytest

from tests.fixtures.fake_wa import FakeAsyncWhatsApp
from utils_common.waba_utils import wa_senders


async def test_send_postcode_search_flow(patch_async_wa_client: FakeAsyncWhatsApp):
    await wa_senders.send_postcode_search_flow("4474", customer_name="Bas", postcode_init="BR6")
    s = patch_async_wa_client.sent[-1]
    assert s.kwargs["to"] == "4474"
    assert s.kwargs["buttons"].flow_name == "PostcodeSearchElai"


async def test_send_reservation_link(fake_async_wa: FakeAsyncWhatsApp):
    await wa_senders.send_reservation_link("4474", "Bas", "RES-1", _async_wa_client=fake_async_wa)
    s = fake_async_wa.sent[-1]
    assert s.method == "send_template"
    assert s.kwargs["name"] == "send_reservation_link"


async def test_send_delayed_text(patch_async_wa_client: FakeAsyncWhatsApp, monkeypatch):
    import asyncio
    async def _s(d): return None
    monkeypatch.setattr(asyncio, "sleep", _s)
    await wa_senders.send_delayed_text("4474", "hello", wait_time=0)
    s = patch_async_wa_client.sent[-1]
    assert s.kwargs["to"] == "4474"


async def test_send_product_sections(patch_async_wa_client: FakeAsyncWhatsApp, monkeypatch):
    monkeypatch.setattr(
        wa_senders, "waba_cat_settings", type("C", (), {"cat_id": "cat1"})(), raising=False
    )
    await wa_senders.send_product_sections("4474", "burger", [], _async_wa_client=patch_async_wa_client)
    s = patch_async_wa_client.sent[-1]
    assert s.method == "send_products"


async def test_enquire_shift_availability_non_template(patch_async_wa_client: FakeAsyncWhatsApp):
    from tests.fixtures.fake_wa import FakeMessage
    msg = FakeMessage(sender="4474", text="hello")
    await wa_senders.enquire_shift_availability_non_template(patch_async_wa_client, msg)
    s = patch_async_wa_client.sent[-1]
    assert s.kwargs["header"] == "🌟 Shift Availability 🌟"


async def test_admin_auto_accept_notice_sends_delivery_hold_to_each_admin(patch_async_wa_client: FakeAsyncWhatsApp):
    await wa_senders.admin_auto_accept_notice(["A1", "A2"], "ELAS-ABCD-1", "11:30 AM", 30)
    assert [(s.kwargs["to"], s.kwargs["text"]) for s in patch_async_wa_client.sent] == [
        ("A1", "Order ELAS-ABCD-1 auto-accepted due to confirmation timeout. Pickup time set to 11:30 AM (30 mins from order time).\n*⏳ Don't start cooking yet — we're finding a rider.*\nStart when the kitchen receipt arrives."),
        ("A2", "Order ELAS-ABCD-1 auto-accepted due to confirmation timeout. Pickup time set to 11:30 AM (30 mins from order time).\n*⏳ Don't start cooking yet — we're finding a rider.*\nStart when the kitchen receipt arrives."),
    ]


async def test_admin_auto_accept_notice_one_bad_contact_does_not_cost_the_others(patch_async_wa_client: FakeAsyncWhatsApp, monkeypatch):
    sent = []

    async def send(**kw):
        if kw["to"] == "BAD":
            raise RuntimeError("no such number")
        sent.append(kw["to"])

    monkeypatch.setattr(patch_async_wa_client, "send_message", send)
    await wa_senders.admin_auto_accept_notice(["BAD", "A2"], "ELAS-ABCD-1", "11:30 AM", 30)
    assert sent == ["A2"]


async def test_takeaway_auto_accept_never_holds(patch_async_wa_client):
    await wa_senders.admin_auto_accept_notice(["A1"], "ELAS-TK-1", "11:30 AM", 30, order_type="takeaway")
    assert patch_async_wa_client.sent[-1].kwargs["text"] == (
        "Order ELAS-TK-1 auto-accepted due to confirmation timeout. Pickup time set to 11:30 AM (30 mins from order time).")


async def test_no_rider_notice_is_a_reply_and_survives_a_bad_contact(patch_async_wa_client, monkeypatch):
    sent = []

    async def send(**kw):
        if kw["to"] == "BAD":
            raise RuntimeError("no such number")
        sent.append(kw)

    monkeypatch.setattr(patch_async_wa_client, "send_message", send)
    await wa_senders.admin_no_rider_notice(["BAD", "A2"], "ELAS-ABCD-1", restaurant_msg_id="wamid.card")
    assert sent == [{"to": "A2", "text": "*❌ No rider found for ELAS-ABCD-1.*\n"
                    "The order is cancelled — please don't prepare it.", "reply_to_message_id": "wamid.card"}]


@pytest.mark.parametrize("order_type", ["delivery", "takeaway"])
async def test_kitchen_receipt_starts_with_instruction_then_order_number(order_type, patch_async_wa_client, monkeypatch):
    from utils_common.order_management.food_order_pymodel import FoodOrder
    from utils_common.order_management import food_order_reciept

    food = FoodOrder.model_construct(order_id="ABCD-1", order_number="ELAS-ABCD-1", recipient="4474",
                                     total_price=60, small_order_fee=0, notes=None)
    async def disclosure(_):
        return SimpleNamespace(
            customer_owner="restaurant", customer_label=None, notes=None,
            location_url_allowed=True,
        )

    monkeypatch.setattr(wa_senders, "restaurant_customer_disclosure", disclosure)
    monkeypatch.setattr(wa_senders.FoodOrder, "from_order_id", lambda _: food)
    # Eight items exercise a substantial receipt using the real food receipt formatter.
    monkeypatch.setattr(food_order_reciept, "_fetch_order_items", lambda _: [
        {"quantity": 1, "product_name": f"Chicken Shawarma {i}", "price": 7.5, "modifications": []} for i in range(8)])
    monkeypatch.setattr(wa_senders.RestaurantMaster, "from_rest_ref", lambda _: SimpleNamespace(
        rest_name="Elai", get_admins=lambda: ["A1"]))

    async def base_url(**kw):
        return "https://rider.example.com"

    monkeypatch.setattr(wa_senders, "get_restaurant_base_url_async", base_url)
    pickup = "2026-11-17T23:14:00Z"
    if order_type == "delivery":
        await wa_senders.admin_order_reciept(SimpleNamespace(
            order_number=food.order_number, rest_ref="ELAS", pickup_time=pickup, rest_confirmation_code=47,
            customer_address="1 Test Street", customer_id="4474", restaurant_msg_id="wamid.card"),
            {"rider_name": "Sam", "rider_id": "RIDER01"})
        detail = "Rider found · ready for pickup at 11:14 PM"
    else:
        await wa_senders.takeaway_admin_order_receipt(food.order_number, pickup, "Elai", ["A1"], "wamid.card", "ELAS")
        detail = "Ready for collection at 11:14 PM"
    sent = patch_async_wa_client.sent[-1].kwargs
    assert sent["header"] == "🍳 Please start preparing now" and len(sent["header"]) <= 60
    assert sent["text"].startswith(f"*{detail}*\nOrder #ELAS-ABCD-1 (Kitchen)\n")
    assert sent["reply_to_message_id"] == "wamid.card"
    assert len(sent["text"]) <= 1024, len(sent["text"])
    assert sent["text"].count("Chicken Shawarma") == 8


@pytest.mark.parametrize("owner", ["restaurant", "ordelo"])
async def test_delivery_receipt_customer_disclosure(owner, patch_async_wa_client, monkeypatch):
    from utils_common.order_management.food_order_pymodel import FoodOrder
    from utils_common.order_management import food_order_reciept

    food = FoodOrder.model_construct(
        order_id="ABCD-1", order_number="ELAS-ABCD-1", recipient="447400000000",
        total_price=10, small_order_fee=0, notes="Kitchen note; leave at secret door",
    )
    calls = []

    async def disclosure(order_number):
        calls.append(order_number)
        return SimpleNamespace(
            customer_owner=owner,
            customer_label="BR6" if owner == "ordelo" else None,  # ADR 0026: the outward postcode only
            location_url_allowed=owner == "restaurant",
            notes="Kitchen note; leave at secret door" if owner == "restaurant" else "Kitchen note",
        )

    async def base_url(**kwargs):
        return "https://rider.example.com"

    monkeypatch.setattr(wa_senders, "restaurant_customer_disclosure", disclosure)
    monkeypatch.setattr(wa_senders, "get_restaurant_base_url_async", base_url)
    monkeypatch.setattr(wa_senders.FoodOrder, "from_order_id", lambda _: food)
    monkeypatch.setattr(food_order_reciept, "_fetch_order_items", lambda _: [
        {"quantity": 1, "product_name": "Burger", "price": 10, "modifications": []}
    ])
    monkeypatch.setattr(wa_senders.RestaurantMaster, "from_rest_ref", lambda _: SimpleNamespace(
        rest_name="Elai", get_admins=lambda: ["A1", "A2"],
    ))
    pickup = "2026-11-17T23:14:00Z"
    await wa_senders.admin_order_reciept(
        SimpleNamespace(
            order_number=food.order_number, rest_ref="ELAS", pickup_time=pickup,
            rest_confirmation_code=47, customer_address="1 Secret Street",
            customer_id="447400000000", restaurant_msg_id="wamid.card",
        ),
        {"rider_name": "Sam", "rider_id": "RIDER01"},
    )

    assert calls == ["ELAS-ABCD-1"]
    assert food.notes == "Kitchen note; leave at secret door"
    text = patch_async_wa_client.sent[-1].kwargs["text"]
    if owner == "restaurant":
        expected_delivery = """
Delivery Details:
  ⏰ Pickup Time - *@11:14 PM*
  💰 Rider - *Sam - RIDER01*
  🛣️ Confirmation Code - *47*
  🏠 Customer - *1 Secret Street* - *447400000000*
    Live Location (once order picked up):
    https://rider.example.com/location-hooks/live-location-map/ELAS-ABCD-1
    """
        header, body = food_order_reciept.build_wa_order_reciept_for_rest(food_order=food)
        go = wa_senders.kitchen_instructions.start("delivery", pickup)
        assert text == f"*{go.detail}*\n{header}\n{body}\n{expected_delivery}"
        assert "_Kitchen note; leave at secret door_" in text
    else:
        assert "1 Secret Street" not in text
        assert "447400000000" not in text
        assert "live-location-map" not in text
        assert "🏠 Customer: BR6" in text
        assert "W-123" not in text and "Zed Secret" not in text  # no W-id, no customer name
        assert "🛵 Delivered by Ordelo rider" in text
        assert "_Kitchen note_" in text
        assert "leave at secret door" not in text


@pytest.mark.parametrize("owner", ["restaurant", "ordelo"])
async def test_takeaway_receipt_callback_disclosure(owner, patch_async_wa_client, monkeypatch):
    import json
    from utils_common.order_management.food_order_pymodel import FoodOrder
    from utils_common.order_management import food_order_reciept

    food = FoodOrder.model_construct(
        order_id="ABCD-1", order_number="ELAS-ABCD-1", recipient="447400000000",
        total_price=10, small_order_fee=0, notes="Kitchen note; secret delivery note",
    )
    calls = []

    async def disclosure(order_number):
        calls.append(order_number)
        return SimpleNamespace(
            customer_owner=owner,
            customer_label="BR6" if owner == "ordelo" else None,  # ADR 0026: the outward postcode only
            notes="Kitchen note; secret delivery note" if owner == "restaurant" else "Kitchen note",
        )

    monkeypatch.setattr(wa_senders, "restaurant_customer_disclosure", disclosure)
    monkeypatch.setattr(wa_senders.FoodOrder, "from_order_id", lambda _: food)
    monkeypatch.setattr(food_order_reciept, "_fetch_order_items", lambda _: [
        {"quantity": 1, "product_name": "Burger", "price": 10, "modifications": []}
    ])
    await wa_senders.takeaway_admin_order_receipt(
        food.order_number, "2026-11-17T23:14:00Z", "Elai", ["A1"], "wamid.card", "ELAS",
    )
    assert calls == [food.order_number]
    assert food.notes == "Kitchen note; secret delivery note"
    sent = patch_async_wa_client.sent[-1].kwargs
    callback = json.loads(sent["buttons"][0].callback_data)
    assert callback["action"] == "/AdminTakeawayReady"
    assert callback["order_number"] == food.order_number
    assert callback["rest_ref"] == "ELAS"
    if owner == "restaurant":
        assert sent["buttons"][0].callback_data == (
            '{"action":"/AdminTakeawayReady","recipient":"447400000000",'
            '"order_number":"ELAS-ABCD-1","rest_ref":"ELAS"}'
        )
        header, body = food_order_reciept.build_wa_order_reciept_for_rest(food_order=food)
        go = wa_senders.kitchen_instructions.start("takeaway", "2026-11-17T23:14:00Z")
        legacy_details = """
Takeaway Details:
  🍽️ Restaurant - *Elai*
  ⏰ Pickup Time - *@11:14 PM*
    """
        assert sent["text"] == f"*{go.detail}*\n{header}\n{body}\n{legacy_details}"
        assert "_Kitchen note; secret delivery note_" in sent["text"]
    else:
        assert "recipient" not in callback
        assert "🏠 Customer: BR6" in sent["text"]
        assert "W-123" not in sent["text"] and "Zed Secret" not in sent["text"]
        assert "_Kitchen note_" in sent["text"]
        assert "secret delivery note" not in sent["text"]


async def test_admin_delivery_completed_messages_the_restaurants_admins(patch_async_wa_client: FakeAsyncWhatsApp, monkeypatch):
    monkeypatch.setattr(wa_senders.RestaurantMaster, "get_admins_for", classmethod(lambda cls, rest_ref: ["A1", "A2"] if rest_ref == "ELAS" else []))
    await wa_senders.admin_delivery_completed("ELAS-ABCD-1", "ELAS")
    assert [(s.kwargs["to"], s.kwargs["text"]) for s in patch_async_wa_client.sent] == [
        ("A1", "✅ Delivery completed for ELAS-ABCD-1."),
        ("A2", "✅ Delivery completed for ELAS-ABCD-1."),
    ]


def test_rider_alert_text_wording_for_each_case():
    assert wa_senders.rider_alert_text("awaiting_pickup", "ELAS-1", 7, "1:00 PM", "Ada") == (
        "⏰ Order *ELAS-1*: rider Ada has not yet collected — 7 min past the 1:00 PM pickup time.")
    assert wa_senders.rider_alert_text("awaiting_pickup", "ELAS-1", -10, "1:00 PM", "Ada") == (
        "🛵 Order *ELAS-1*: rider Ada is due to collect at 1:00 PM (in ~10 min). Please have it ready.")
    assert wa_senders.rider_alert_text("picked_up", "ELAS-1", 30, "1:00 PM", "Ada") == (
        "🛵 Order *ELAS-1*: rider Ada collected but has not delivered — 30 min past the 1:00 PM pickup time.")
