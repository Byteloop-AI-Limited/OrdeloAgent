"""ordelo/rider_job_card.py: load the dispatch, derive the phase, redraw through the messenger (fake REST + recording messenger)."""

from __future__ import annotations

import pytest

from ordelo import rider_job_card
from ordelo.rider_messaging.fake import RecordingRiderMessenger
from tests.fixtures.fake_supabase import FakeSupabaseResponse

DISPATCH = {"order_number": "ELAS-ABCD-1", "status": "assigned", "status_update_dtts": "2026-07-09T12:41:00",
            "rider_payout": 5.5, "distance": 2.3, "reason_for_decline": None}
SUMMARY = {"order_number": "ELAS-ABCD-1", "pickup_time": "2026-07-09T12:30:00+00:00", "rest_name": "Elai",
           "rest_address": "1 Test Street"}


@pytest.fixture
def db(patch_supabase_client):
    def put(dispatch=DISPATCH, summary=SUMMARY, **dispatch_overrides):
        rows = [{**dispatch, **dispatch_overrides}] if dispatch is not None else []
        patch_supabase_client.register(table="delivery_dispatch", verb="select", response=FakeSupabaseResponse(data=rows))
        patch_supabase_client.register(table="delivery_summary", verb="select",
                                       response=FakeSupabaseResponse(data=[summary] if summary else []))
        return patch_supabase_client

    put()
    return put


async def test_redraw_loads_details_and_updates_the_card(db):
    fake = RecordingRiderMessenger("telegram")
    out = await rider_job_card.redraw(fake, "fake:9", 10, rider_name="Bas")
    method, kw = fake.calls[-1]
    assert out == "fake:9" and method == "update_job_card" and kw["ref"] == "fake:9" and kw["resend"] is False
    view = kw["view"]
    assert view.phase == "assigned" and view.header == "🌟 ELAS-ABCD-1 🌟" and "Hi Bas" in view.text and "£5.5" in view.text
    assert "*@1:30 PM*" in view.text and "Elai" in view.text


async def test_redraw_follows_the_dispatch_status(db):
    fake = RecordingRiderMessenger()
    db(status="pickedup")
    await rider_job_card.redraw(fake, "fake:9", 10, resend=True)
    kw = fake.calls[-1][1]
    assert kw["view"].phase == "picked_up" and kw["resend"] is True and "Picked up 1:41 PM" in kw["view"].text
    db(status="declined", reason_for_decline="Too far")
    await rider_job_card.redraw(fake, "fake:9", 10)
    assert fake.calls[-1][1]["view"].phase == "reason_given"


async def test_redraw_unknown_dispatch_returns_none(db):
    db(dispatch=None)
    fake = RecordingRiderMessenger()
    assert await rider_job_card.redraw(fake, "fake:9", 404) is None
    assert fake.calls == []
    assert await rider_job_card.load_details(404) is None


async def test_redraw_never_raises(db, monkeypatch):
    fake = RecordingRiderMessenger()

    async def boom(*a, **k):
        raise RuntimeError("telegram down")

    monkeypatch.setattr(fake, "update_job_card", boom)
    assert await rider_job_card.redraw(fake, "fake:9", 10) is None

    def read_fails(dispatch_id):
        raise OSError("db down")

    monkeypatch.setattr(rider_job_card, "_read", read_fails)
    assert await rider_job_card.redraw(RecordingRiderMessenger(), "fake:9", 10) is None


async def test_confirm_only_while_assigned(db):
    fake = RecordingRiderMessenger()
    await rider_job_card.redraw(fake, "fake:9", 10, confirm_token="12345678")
    assert fake.calls[-1][1]["view"].phase == "confirm"
    db(status="pickedup")
    await rider_job_card.redraw(fake, "fake:9", 10, confirm_token="12345678")
    assert fake.calls[-1][1]["view"].phase == "picked_up"


async def test_redraw_cancelled_card_has_no_buttons_and_show_cancel_works(db):
    fake = RecordingRiderMessenger()
    db(status="declined")
    await rider_job_card.redraw(fake, "fake:9", 10)
    assert fake.calls[-1][1]["view"].phase == "cancelled" and fake.calls[-1][1]["view"].rows == ()
    db(status="assigned")
    await rider_job_card.redraw(fake, "fake:9", 10, show_cancel=True)
    assert fake.calls[-1][1]["view"].rows[-1][0].action == "cx"


async def test_redraw_keeps_the_customer_notes_without_the_kitchen_note(db, patch_supabase_client):
    patch_supabase_client.register(table="food_order", verb="select", response=FakeSupabaseResponse(data=[
        {"notes": "Make it spicy\nDelivery instructions: ring doorbell twice", "kitchen_note": "Make it spicy"}]))
    fake = RecordingRiderMessenger()
    db(status="pickedup")
    await rider_job_card.redraw(fake, "fake:9", 10)
    text = fake.calls[-1][1]["view"].text
    assert "Customer notes*\n  Delivery instructions: ring doorbell twice" in text and "spicy" not in text
    details = await rider_job_card.load_details(10)
    assert details.rider_note == "Delivery instructions: ring doorbell twice"


async def test_notes_read_failure_still_draws_the_card(db, patch_supabase_client):
    patch_supabase_client.register(table="food_order", verb="select", response=RuntimeError("food_order down"))
    fake = RecordingRiderMessenger()
    await rider_job_card.redraw(fake, "fake:9", 10)
    view = fake.calls[-1][1]["view"]
    assert view.phase == "assigned" and "Customer notes" not in view.text
