"""Customer-support overwatch alert: claim/record wrappers (fake RPC), text rendering, per-recipient sending, route."""

from __future__ import annotations

import re
import uuid

import pytest
from aiogram import Bot
from fastapi import FastAPI
from fastapi.testclient import TestClient

from channels.telegram import support_alerts
from utils_common.ordelo_wa import support
from watomation.routers import customer_support_hooks


class FakeSupportDb:
    """Mimics ordelo_wa_support_claim / _record: a ticket claims once."""

    def __init__(self):
        self.tickets: dict[str, dict] = {}
        self.cases: dict[str, dict] = {}
        self.rpc_names: list[str] = []

    def add(self, kind="raise", summary=None, order_number="ELAS-1", recipients=((("Ann"), 11), ("Bob", 22))):
        case_id, ticket = str(uuid.uuid4()), str(uuid.uuid4())
        self.cases[case_id] = {"ok": 0, "failed": 0}
        self.tickets[ticket] = {
            "case": {
                "case_id": case_id, "order_number": order_number, "category": "late_delivery", "summary": summary,
                "kind": kind, "raised_at": "2026-07-01T11:05:00+00:00", "last_reminder_at": None,
                "stage": "On its way", "restaurant": "Elas Kitchen" if order_number else None,
            },
            "recipients": [{"name": n, "tcid": t} for n, t in recipients],
        }
        return ticket, case_id

    def rpc(self, name, args):
        self.rpc_names.append(name)
        db = self

        class Q:
            def execute(self):
                if name == "ordelo_wa_support_claim":
                    row = db.tickets.pop(args["p_ticket"], None)
                    data = {"result": "not_found"} if row is None else {"result": "claimed", **row}
                elif name == "ordelo_wa_support_record":
                    c = db.cases.get(args["p_case_id"])
                    if c is None:
                        data = {"result": "not_found"}
                    else:
                        c["ok"] += args["p_ok"]
                        c["failed"] += args["p_failed"]
                        data = {"result": "recorded"}
                else:  # pragma: no cover
                    raise AssertionError(name)
                return type("R", (), {"data": data})()

        return Q()


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupportDb()
    monkeypatch.setattr(support, "client_ordelo_service", fake)
    return fake


async def test_claim_once_then_not_found(db):
    ticket, case_id = db.add()
    out = await support.claim(ticket)
    assert out.is_claimed and out.case.case_id == case_id and [r.tcid for r in out.recipients] == [11, 22]
    again = await support.claim(ticket)
    assert again.result == "not_found" and not again.is_claimed and again.recipients == ()


async def test_record_results(db):
    _, case_id = db.add()
    assert await support.record(case_id, 2, 1) == "recorded"
    assert db.cases[case_id] == {"ok": 2, "failed": 1}
    assert await support.record(str(uuid.uuid4()), 1, 0) == "not_found"


async def test_unexpected_payload_raises(monkeypatch):
    class Bad:
        def rpc(self, *a, **k):
            return type("Q", (), {"execute": lambda s: type("R", (), {"data": None})()})()

    monkeypatch.setattr(support, "client_ordelo_service", Bad())
    with pytest.raises(RuntimeError):
        await support.claim(str(uuid.uuid4()))


def _case(db, **kw):
    ticket, _ = db.add(**kw)
    return db.tickets[ticket]["case"], db.tickets[ticket]["recipients"]


async def test_render_raise_and_reminder(db):
    c, _ = _case(db, summary="Where is it?")
    base = dict(c)
    text = support_alerts.render_alert(support.SupportCase(**base))
    assert text.splitlines()[0] == "🆘 Customer support request"
    assert "Order: ELAS-1 · Elas Kitchen" in text and "Stage: On its way" in text
    assert "Category: Late delivery" in text and "Customer says: Where is it?" in text
    assert "Raised: 12:05 UK time" in text  # BST in July
    rem = support_alerts.render_alert(support.SupportCase(**{**base, "kind": "reminder"}))
    assert rem.splitlines()[0] == "⏰ Reminder: customer support request still open"


async def test_render_no_order_no_summary(db):
    c, _ = _case(db, order_number=None)
    text = support_alerts.render_alert(support.SupportCase(**{**c, "stage": None}))
    assert "Order: none given" in text and "Customer says" not in text and "Stage: unknown" in text


async def test_text_has_no_links_or_phone_numbers(db):
    c, _ = _case(db, summary="call me")
    text = support_alerts.render_alert(support.SupportCase(**c))
    assert not re.search(r"https?://|www\.|t\.me|wa\.me|\+?\d{7,}", text)


async def test_send_plain_text_per_recipient_markup_verbatim(db, recording_bot):
    bot, session = recording_bot
    c, rcp = _case(db, summary="<b>hi</b> *x* [a](http://e.com)")
    ok, failed = await support_alerts.send_alerts(
        bot, support.SupportCase(**c), [support.SupportRecipient(r["name"], r["tcid"]) for r in rcp]
    )
    assert (ok, failed) == (2, 0)
    assert [s.chat_id for s in session.sends] == [11, 22]
    assert all(s.parse_mode is None for s in session.sends)
    assert all("<b>hi</b> *x* [a]([removed]" in s.text and "e.com" not in s.text for s in session.sends)  # markup verbatim, link removed


async def test_per_recipient_failure_does_not_stop_others(db, recording_bot):
    bot, session = recording_bot
    session.fail = lambda m: RuntimeError("blocked") if m.chat_id == 11 else None
    c, rcp = _case(db)
    ok, failed = await support_alerts.send_alerts(
        bot, support.SupportCase(**c), [support.SupportRecipient(r["name"], r["tcid"]) for r in rcp]
    )
    assert (ok, failed) == (1, 1)


async def test_no_bot_counts_failures(db):
    c, _ = _case(db)
    assert await support_alerts.send_alerts(None, support.SupportCase(**c), [support.SupportRecipient("A", 1)]) == (0, 1)


def _client(monkeypatch, bot):
    monkeypatch.setattr(customer_support_hooks, "_rest_admin_bot", lambda: bot)
    app = FastAPI()
    app.include_router(customer_support_hooks.router, prefix="/customer-support")
    return TestClient(app)


def test_route_204_then_claim_send_record(db, recording_bot, monkeypatch):
    bot, session = recording_bot
    ticket, case_id = db.add(recipients=(("Ann", 11),))
    r = _client(monkeypatch, bot).post("/customer-support/overwatch-alert", headers={"X-Ordelo-Support": ticket}, json={})
    assert r.status_code == 204 and r.content == b""
    assert [s.chat_id for s in session.sends] == [11]
    assert db.cases[case_id] == {"ok": 1, "failed": 0}


@pytest.mark.parametrize("header", [None, "not-a-uuid", str(uuid.uuid4())])
def test_route_bad_or_unknown_ticket_still_204(db, recording_bot, monkeypatch, header):
    bot, session = recording_bot
    r = _client(monkeypatch, bot).post(
        "/customer-support/overwatch-alert", headers={"X-Ordelo-Support": header} if header else {}, json={}
    )
    assert r.status_code == 204 and session.sends == []


def test_route_replay_sends_once(db, recording_bot, monkeypatch):
    bot, session = recording_bot
    ticket, _ = db.add(recipients=(("Ann", 11),))
    c = _client(monkeypatch, bot)
    for _ in range(2):
        assert c.post("/customer-support/overwatch-alert", headers={"X-Ordelo-Support": ticket}, json={}).status_code == 204
    assert len(session.sends) == 1


def test_route_swallows_rpc_failure(db, recording_bot, monkeypatch):
    bot, session = recording_bot

    async def boom(_):
        raise RuntimeError("db down")

    monkeypatch.setattr(support, "claim", boom)
    r = _client(monkeypatch, bot).post("/customer-support/overwatch-alert", headers={"X-Ordelo-Support": str(uuid.uuid4())}, json={})
    assert r.status_code == 204 and session.sends == []


def test_summary_scrubbed_of_links_numbers_addresses():
    """Branch review 12 Dec: the summary may echo a door code, phone, postcode, email or link the customer typed."""
    from channels.telegram.support_alerts import scrub_summary
    out = scrub_summary("Gate 4821, call 07700 900123, BR6 6DN, a@b.co, see https://x.y/z about STRK-ZSGK-31 at 21:33")
    for secret in ("4821", "07700", "900123", "BR6 6DN", "a@b.co", "https://"):
        assert secret not in out
    assert "STRK-ZSGK-31" in out and "21:33" in out
    assert scrub_summary(None) == ""
