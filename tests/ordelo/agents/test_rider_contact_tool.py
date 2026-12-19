"""The rider's Contact Customer tool (rider_agent.send_customer_contact) against a faked rider_customer_contact RPC.

The real WhatsApp adapter runs over the fake pywa client, so the assertions are on the ACTUAL WhatsApp contact object:
a web-checkout phone has no wa_id; a WhatsApp customer's number keeps its wa_id (ADR 0025)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ordelo.agents import rider_agent
from ordelo.rider_messaging.fake import RecordingRiderMessenger
from tests.fixtures.fake_wa import FakeAsyncWhatsApp
from tests.utils_common.test_customer_contact import FakeContactDb
from utils_common.order_management import customer_contact as cc

from .test_rider_agent import _runtime

STATE = {"order_number": "ELAS-ABCD-1", "dispatch_id": 84217}


@pytest.fixture
def db(monkeypatch):
    fake = FakeContactDb()
    monkeypatch.setattr(cc, "client_ordelo_service", fake)
    return fake


@pytest.fixture
def wa():
    return FakeAsyncWhatsApp()


async def run(wa, state=STATE, recipient="RIDER01"):
    return await rider_agent.send_customer_contact(state, "tool-1", _runtime(client=None, wa=wa, recipient=recipient))


async def test_web_order_sends_name_and_order_with_a_plus_number_and_no_wa_id(db, wa):
    result = await run(wa)
    assert db.calls == [("rider_customer_contact", {"p_dispatch_id": 84217, "p_rider_id": "RIDER01"})]  # rider id + dispatch
    (sent,) = wa.sent
    assert sent.method == "send_contact"
    contact = sent.kwargs["contact"]
    assert contact.name.formatted_name == "Ada Customer · ELAS-ABCD-1"
    (phone,) = contact.phones
    assert phone.phone == "+447700900123" and phone.wa_id is None
    assert result.update["messages"][0].content == "Customer contact sent to rider."


async def test_web_order_without_a_usable_name_sends_the_order_number_alone(db, wa):
    db.name = None
    await run(wa)
    assert wa.sent[0].kwargs["contact"].name.formatted_name == "ELAS-ABCD-1"


async def test_whatsapp_customer_keeps_the_wa_id(db, wa):
    db.source, db.phone, db.name = "whatsapp_number", "447400000000", None
    await run(wa)
    (phone,) = wa.sent[0].kwargs["contact"].phones
    assert phone.phone == "+447400000000" and phone.wa_id == "447400000000"


@pytest.mark.parametrize("result", ["not_assigned", "no_contact", "not_found"])
async def test_refusals_say_contact_operations_and_send_no_card(db, wa, result):
    db.rider_result = result
    out = await run(wa)
    assert [s.method for s in wa.sent] == ["send_message"]
    text = wa.sent[0].kwargs["text"]
    assert "No customer phone number is on file" in text and "contact operations" in text
    assert out.update["messages"][-1].content.startswith("/dontRespond")


async def test_a_queued_request_from_a_reassigned_rider_gets_no_contact(db, wa):
    db.rider_result = "not_assigned"  # the RPC compares the rider id with the dispatch's current rider
    await run(wa, recipient="OLDRIDER")
    assert db.calls[0][1]["p_rider_id"] == "OLDRIDER" and [s.method for s in wa.sent] == ["send_message"]


async def test_a_database_failure_releases_nothing(db, wa):
    db.fail_with = ConnectionError("down")
    await run(wa)
    assert [s.method for s in wa.sent] == ["send_message"]


async def test_telegram_rider_gets_a_plus_number(db):
    m = RecordingRiderMessenger("telegram", rider_id="RIDER01")
    ctx = SimpleNamespace(context=SimpleNamespace(recipient="RIDER01", messenger=m, client_ordelo=None))
    await rider_agent.send_customer_contact(STATE, "tool-1", ctx)
    (card,) = [kw["contact"] for name, kw in m.calls if name == "send_contact"]
    assert card.phone == "447700900123" and card.phone_source == "checkout" and card.name == "Ada Customer · ELAS-ABCD-1"


async def test_without_an_order_number_nothing_is_looked_up(db, wa):
    await run(wa, state={"dispatch_id": 1})
    assert db.calls == [] and wa.sent == []
