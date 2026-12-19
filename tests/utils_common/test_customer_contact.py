"""utils_common.order_management.customer_contact against a fake of the RPC contract.

FakeContactDb mimics the return shapes of rider_customer_contact, t_contact_reveal and t_contact_reveal_delivered
(ordelo_datamodels/ordering/customer_contact.sql, restaurant_admin/customer_contact_reveal.sql). The SQL itself is
proven in tests/sql/. Change this fake in the same commit whenever those RPCs change."""

from __future__ import annotations

import pytest

from utils_common.order_management import customer_contact as cc


class FakeContactDb:
    """Stands in for client_ordelo_service: .rpc(name, args).execute().data."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.rider_result = "ok"
        self.reveal_result = "ok"
        self.name: str | None = "Ada Customer"
        self.phone = "447700900123"
        self.source = "checkout"
        self.delivered: dict[int, bool] = {}
        self.fail_with: Exception | None = None
        self.raw = None  # when set, returned as-is

    def rpc(self, name, args):
        self.calls.append((name, args))
        db = self

        class Q:
            def execute(self):
                if db.fail_with:
                    raise db.fail_with
                return type("R", (), {"data": db._answer(name, args)})()

        return Q()

    def _answer(self, name, args):
        if self.raw is not None:
            return self.raw
        ok = {"name": self.name, "phone": self.phone, "phone_source": self.source}
        none = {"name": None, "phone": None, "phone_source": None}
        if name == "rider_customer_contact":
            r = self.rider_result
            if r == "ok":
                return {"result": "ok", "order_number": "ELAS-1", **ok}
            return {"result": r, "order_number": "ELAS-1" if r == "no_contact" else None, **none}
        if name == "t_contact_reveal":
            r = self.reveal_result
            return {"result": r, "audit_id": 41, **(ok if r == "ok" else none)}
        if name == "t_contact_reveal_delivered":
            self.delivered[args["p_audit_id"]] = args["p_delivered"]
            return {"result": "ok"}
        raise AssertionError(name)


@pytest.fixture
def contact_db(monkeypatch):
    db = FakeContactDb()
    monkeypatch.setattr(cc, "client_ordelo_service", db)
    return db


async def test_rider_ok_carries_contact_and_source(contact_db):
    out = await cc.rider_customer_contact(84217, "RIDER01")
    assert contact_db.calls == [("rider_customer_contact", {"p_dispatch_id": 84217, "p_rider_id": "RIDER01"})]
    assert out.result == "ok" and out.order_number == "ELAS-1"
    assert out.contact == cc.CustomerContact("Ada Customer", "447700900123", "checkout")


async def test_rider_ok_without_a_name(contact_db):
    contact_db.name, contact_db.source = None, "whatsapp_number"
    out = await cc.rider_customer_contact(1, "R")
    assert out.contact == cc.CustomerContact(None, "447700900123", "whatsapp_number")


@pytest.mark.parametrize("result", ["not_assigned", "no_contact", "not_found"])
async def test_rider_refusals_release_no_contact(contact_db, result):
    contact_db.rider_result = result
    out = await cc.rider_customer_contact(1, "R")
    assert out.result == result and out.contact is None


async def test_reveal_ok(contact_db):
    out = await cc.reveal_contact("rest_admin", 111, "ELAS-1")
    assert contact_db.calls == [("t_contact_reveal", {"p_bot_key": "rest_admin", "p_tg_user_id": 111, "p_order_number": "ELAS-1"})]
    assert out.result == "ok" and out.audit_id == 41
    assert out.contact == cc.CustomerContact("Ada Customer", "447700900123", "checkout")


@pytest.mark.parametrize("result", ["not_authorised", "not_ordelo", "no_receipt", "expired", "no_contact", "not_found"])
async def test_reveal_refusals_keep_the_audit_id_and_release_nothing(contact_db, result):
    contact_db.reveal_result = result
    out = await cc.reveal_contact("rest_admin", 111, "ELAS-1")
    assert out.result == result and out.audit_id == 41 and out.contact is None


@pytest.mark.parametrize("delivered", [True, False])
async def test_reveal_delivered_records_the_outcome(contact_db, delivered):
    assert await cc.reveal_delivered(41, delivered) is None
    assert contact_db.delivered == {41: delivered}
    assert contact_db.calls == [("t_contact_reveal_delivered", {"p_audit_id": 41, "p_delivered": delivered})]


@pytest.mark.parametrize("raw", [None, {}, {"result": "surprise"}, "ok"])
async def test_unexpected_payload_raises(contact_db, raw):
    contact_db.raw = raw if raw is not None else {"no": "result"}
    with pytest.raises(RuntimeError):
        await cc.reveal_contact("rest_admin", 1, "X")
    with pytest.raises(RuntimeError):
        await cc.rider_customer_contact(1, "R")


async def test_ok_without_a_phone_raises(contact_db):
    contact_db.raw = {"result": "ok", "audit_id": 1, "name": "A", "phone": None, "phone_source": "checkout"}
    with pytest.raises(RuntimeError) as exc:
        await cc.reveal_contact("rest_admin", 1, "X")
    assert "Ada" not in str(exc.value)


async def test_errors_never_carry_the_name_or_phone(contact_db):
    contact_db.raw = {"result": "surprise", "name": "Ada Secret", "phone": "447700900123"}
    with pytest.raises(RuntimeError) as exc:
        await cc.reveal_contact("rest_admin", 1, "X")
    assert "Secret" not in str(exc.value) and "4477" not in str(exc.value)


async def test_database_errors_propagate(contact_db):
    contact_db.fail_with = ConnectionError("down")
    with pytest.raises(ConnectionError):
        await cc.reveal_contact("rest_admin", 1, "X")
