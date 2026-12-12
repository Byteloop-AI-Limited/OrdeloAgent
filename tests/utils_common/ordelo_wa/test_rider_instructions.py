"""Delivery-instruction updates: notes rebuild, claim/apply/mark wrappers (fake RPC), and the ticket route."""

from __future__ import annotations

import sys
import types
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ordelo.rider_messaging.job_card import rider_note
from utils_common.ordelo_wa import instructions
from utils_common.web_ordering.delivery_notes import rebuild_notes
from watomation.routers import customer_support_hooks

STREET = {"pin_precision": "street"}
PIN = "Address not verified: map pin is on the street, not the door. Use the address text."


def test_rebuild_matches_checkout_shape():
    assert rebuild_notes("no onions", "Ring bell 2", STREET) == f"no onions\nDelivery instructions: Ring bell 2\n{PIN}"


def test_rebuild_none_address_and_no_kitchen_note():
    assert rebuild_notes(None, "Leave at door", None) == "Delivery instructions: Leave at door"


def test_rebuild_pin_line_kept_and_long_instruction_cut():
    notes = rebuild_notes("k", "x" * 500, STREET)
    assert notes.splitlines()[0] == "k"
    assert notes.endswith(PIN)
    shown = rider_note(notes, "k")
    assert len(shown) <= 300 and shown.endswith(PIN)
    assert "…" in notes.splitlines()[1]


def test_rebuild_short_instruction_not_cut():
    assert "…" not in rebuild_notes(None, "x" * 100, STREET)


def test_rebuild_repeated_revisions_do_not_duplicate():
    first = rebuild_notes("k", "first", STREET)
    second = rebuild_notes("k", "second", STREET)
    assert first.count("Delivery instructions:") == 1 and second.count("Delivery instructions:") == 1
    assert "first" not in second and second.count(PIN) == 1


def test_rebuild_kitchen_note_preserved_with_multiline_instruction():
    notes = rebuild_notes("extra *spicy*", "line one\n  line two", None)
    assert notes == "extra *spicy*\nDelivery instructions: line one line two"


class FakeDb:
    def __init__(self):
        self.tickets, self.calls, self.apply_result, self.inflight = {}, [], "applied", []

    def add(self, **over):
        t = str(uuid.uuid4())
        self.tickets[t] = {"order_number": "ELAS-1", "revision": 2, "text": "Ring 2", "kitchen_note": "k", "address": STREET, "is_latest": True, **over}
        return t

    def rpc(self, name, args):
        self.calls.append((name, args))
        db = self

        class Q:
            def execute(self):
                if name == "rider_instruction_claim":
                    row = db.tickets.pop(args["p_ticket"], None)
                    data = {"result": "not_found"} if row is None else {"result": "claimed", **row}
                elif name == "rider_instruction_apply":
                    data = {"result": db.apply_result}
                elif name == "rider_instruction_mark_notified":
                    data = {"result": "marked"}
                else:  # pragma: no cover
                    raise AssertionError(name)
                return type("R", (), {"data": data})()

        return Q()

    def table(self, name):
        assert name == "delivery_inflight"
        db = self

        class T:
            def select(self, *_):
                return self

            def eq(self, *_):
                return self

            def limit(self, *_):
                return self

            def execute(self):
                return type("R", (), {"data": db.inflight})()

        return T()


@pytest.fixture
def db(monkeypatch):
    d = FakeDb()
    monkeypatch.setattr(instructions, "client_ordelo_service", d)
    return d


@pytest.fixture
def notify(monkeypatch):
    calls = []
    answer = {"v": "sent"}

    async def notify_rider(order, revision):
        calls.append((order, revision))
        return answer["v"]

    mod = types.ModuleType("ordelo.rider_instructions")
    mod.notify_rider = notify_rider
    monkeypatch.setitem(sys.modules, "ordelo.rider_instructions", mod)
    return calls, answer


async def test_claim_once_and_not_found(db):
    t = db.add()
    c = await instructions.claim(t)
    assert c.is_claimed and c.order_number == "ELAS-1" and c.revision == 2 and c.address == STREET
    again = await instructions.claim(t)
    assert not again.is_claimed and again.result == "not_found"


async def test_unexpected_response_raises(db, monkeypatch):
    monkeypatch.setattr(db, "rpc", lambda n, a: type("Q", (), {"execute": lambda s: type("R", (), {"data": None})()})())
    with pytest.raises(RuntimeError):
        await instructions.apply("O", 1, "n", None)


@pytest.mark.parametrize("result", ["applied", "stale", "kitchen_changed"])
async def test_apply_every_result(db, result):
    db.apply_result = result
    assert await instructions.apply("ELAS-1", 2, "n", "k") == result
    assert db.calls[-1][1] == {"p_order_number": "ELAS-1", "p_revision": 2, "p_notes": "n", "p_expected_kitchen": "k"}


async def test_inflight_lookup(db):
    assert await instructions.inflight_dispatch_id("ELAS-1") is None
    db.inflight = [{"dispatch_id": 77}]
    assert await instructions.inflight_dispatch_id("ELAS-1") == 77


async def test_process_applied_and_sent_leaves_the_stamp_to_notify_rider(db, notify):
    calls, _ = notify
    db.inflight = [{"dispatch_id": 77}]
    await customer_support_hooks.process_instruction_ticket(db.add())
    names = [n for n, _ in db.calls]
    assert names == ["rider_instruction_claim", "rider_instruction_apply"]  # one writer: notify_rider stamps notified_at
    assert db.calls[1][1]["p_notes"] == f"k\nDelivery instructions: Ring 2\n{PIN}" and db.calls[1][1]["p_expected_kitchen"] == "k"
    assert calls == [("ELAS-1", 2)]


@pytest.mark.parametrize("answer", ["no_rider", "failed"])
async def test_process_not_sent_does_not_mark(db, notify, answer):
    calls, ans = notify
    ans["v"] = answer
    await customer_support_hooks.process_instruction_ticket(db.add())
    assert "rider_instruction_mark_notified" not in [n for n, _ in db.calls] and calls


@pytest.mark.parametrize("result", ["stale", "kitchen_changed"])
async def test_process_not_applied_skips_rider(db, notify, result):
    calls, _ = notify
    db.apply_result = result
    await customer_support_hooks.process_instruction_ticket(db.add())
    assert calls == [] and [n for n, _ in db.calls] == ["rider_instruction_claim", "rider_instruction_apply"]


async def test_process_unknown_ticket_and_notify_error_never_raise(db, notify, monkeypatch):
    await customer_support_hooks.process_instruction_ticket(str(uuid.uuid4()))
    assert [n for n, _ in db.calls] == ["rider_instruction_claim"]

    async def boom(*a):
        raise RuntimeError("x")

    sys.modules["ordelo.rider_instructions"].notify_rider = boom
    await customer_support_hooks.process_instruction_ticket(db.add())


def test_route_204_and_background(monkeypatch):
    seen = []

    async def fake(ticket):
        seen.append(ticket)

    monkeypatch.setattr(customer_support_hooks, "process_instruction_ticket", fake)
    app = FastAPI()
    app.include_router(customer_support_hooks.router, prefix="/customer-support")
    c = TestClient(app)
    t = str(uuid.uuid4())
    assert c.post("/customer-support/rider-instructions", headers={"X-Ordelo-Instructions": t}, json={}).status_code == 204
    assert c.post("/customer-support/rider-instructions", json={}).status_code == 204
    assert c.post("/customer-support/rider-instructions", headers={"X-Ordelo-Instructions": "nope"}, json={}).status_code == 204
    assert seen == [t]


def test_rebuild_keeps_the_checkout_address_instructions():
    """Review 12 Dec: an update must not drop what the customer typed at checkout (e.g. the flat number)."""
    from utils_common.web_ordering.delivery_notes import rebuild_notes
    addr = {"pin_precision": "exact", "instructions": "Flat 2, side door"}
    assert rebuild_notes(None, "Knock, don't ring", addr) == (
        "Delivery instructions: Flat 2, side door\nUpdate from customer: Knock, don't ring")
    long = rebuild_notes("k", "x" * 400, addr)
    assert "Delivery instructions: Flat 2, side door" in long and long.endswith("…") and len(long) - len("k\n") <= 300
