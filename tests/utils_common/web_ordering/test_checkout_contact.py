"""Customer contact on web checkout (ADR 0025): create() validation, customer_master write, idempotency
fingerprint, flag behaviour, start() prefill, pending_quote() contact and the HTTP contract.

FakeCheckoutDb answers create()'s SQL by statement, keeping web_order_request rows by key like the database.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from tests.utils_common.web_ordering.test_payment_routing_compatibility import request
from utils_common.web_ordering import web_checkout as checkout
from utils_common.web_ordering.common import WebError
from utils_common.web_ordering.contact import Contact
from watomation.routers import web_hooks

META = {"thread_id": "WEB-t", "cust_id": "W-KEY", "rest_ref": "ELAS", "mode": "collection", "town_slug": "salisbury", "address": None}
ANN = {"name": "  Ann  ", "phone": "07700 900123"}
ANN_INTL = {"name": "Ann", "phone": "+44 7700 900123"}
BOB = {"name": "Bob", "phone": "+353 85 123 4567"}


class FakeCheckoutDb:
    def __init__(self):
        self.requests, self.customers, self.payment_status = {}, [], "requires_payment"
        self.sql = ""

    def cursor(self):
        db = self

        class Cursor:
            async def execute(self, sql, params=()):
                db.sql = sql
                if "INSERT INTO customer_master" in sql:
                    db.customers.append(params)
                elif "INSERT INTO web_order_request" in sql:
                    key, thread, body_hash, order_number = params[:4]
                    db.requests[key] = {"thread_id": thread, "body_hash": body_hash, "order_number": order_number, "quote": None}
                elif "UPDATE web_order_request SET quote" in sql:
                    db.requests[params[1]]["quote"] = params[0].obj
                elif "FROM web_order_request WHERE idempotency_key" in sql:
                    db.found = db.requests.get(params[0])
                db.params = params

            async def fetchone(self):
                s = db.sql
                if "FROM web_order_request WHERE idempotency_key" in s:
                    return db.found
                if "SELECT quote" in s:
                    return {"quote": db.requests[db.params[0]]["quote"]}
                if "payment_status FROM food_order" in s:
                    return {"payment_status": db.payment_status}
                if "count(*)" in s:
                    return {"n": len(db.requests)}
                if "get_next_daily_seq" in s:
                    return {"seq": len(db.requests) + 1}
                if "ordelo_wa_checkout_preferences" in s:
                    return {"result": {"result": "saved", "preferences": {"revision": 1}}}
                if "order_dtts+interval" in s:
                    return {"at": datetime(2026, 12, 19, 13, tzinfo=timezone.utc)}
                return None

        return Cursor()


@pytest.fixture
def db(monkeypatch):
    db = FakeCheckoutDb()

    @asynccontextmanager
    async def context(value=None, **kwargs):
        yield value

    conn = SimpleNamespace(transaction=lambda: context(), cursor=lambda **kwargs: context(db.cursor()))
    pool = SimpleNamespace(connection=lambda: context(conn))
    monkeypatch.setattr(checkout, "pg_settings", SimpleNamespace(get_pool=AsyncMock(return_value=pool)))
    monkeypatch.setattr(checkout, "session", AsyncMock(return_value=META))
    monkeypatch.setattr(checkout.availability, "available", AsyncMock(return_value={}))
    monkeypatch.setattr(checkout.order_access, "issue", AsyncMock(return_value="token"))
    monkeypatch.setattr(checkout, "web_return_urls", AsyncMock(return_value={}))
    food = SimpleNamespace(order_number="ELAS-X-1", order_id="X-1", final_order_value=3, action="takeaway",
                           service_charge=0, delivery_fee=0, small_order_fee=0, uses_test_payment=True)
    monkeypatch.setattr(checkout, "FoodOrder", SimpleNamespace(from_order_number=lambda number: food))
    monkeypatch.setattr(checkout, "generate_takeaway_manual_payment_url", AsyncMock(return_value="https://pay"))
    monkeypatch.delenv("WEB_CONTACT_REQUIRED", raising=False)
    return db


def order(contact=None, **extra):
    return request(**({"contact": contact} if contact else {}), **extra)


async def test_contact_is_written_to_the_w_id_customer_row(db):
    quote = await checkout.create(order(ANN), "key-1")
    cust_id, cust_name, cust_phone = db.customers[0][:3]
    assert cust_id.startswith("W") and (cust_name, cust_phone) == ("Ann", "447700900123")  # the key stays the W-id
    assert quote["order_number"] == "ELAS-X-1" and quote["_replayed"] is False


async def test_no_contact_keeps_the_placeholder_name_and_no_phone(db):
    await checkout.create(order(), "key-1")
    cust_id, cust_name, cust_phone = db.customers[0][:3]
    assert cust_name == cust_id and cust_phone is None


async def test_two_tabs_with_distinct_contacts_make_two_orders_with_their_own_contact(db):
    await checkout.create(order(ANN), "tab-a-key-0001")
    await checkout.create(order(BOB), "tab-b-key-0001")
    assert [(c[1], c[2]) for c in db.customers] == [("Ann", "447700900123"), ("Bob", "353851234567")]
    assert db.customers[0][0] != db.customers[1][0]
    assert len(db.requests) == 2


async def test_lost_response_replay_returns_the_same_order_without_a_second_customer(db):
    first = await checkout.create(order(ANN), "key-1")
    again = await checkout.create(order(ANN_INTL), "key-1")  # same contact, typed differently
    assert again["_replayed"] is True and again["order_number"] == first["order_number"]
    assert len(db.customers) == 1


async def test_contact_edit_under_the_same_key_is_a_conflict(db):
    await checkout.create(order(ANN), "key-1")
    for changed in ({"name": "Anne", "phone": "07700 900123"}, {"name": "Ann", "phone": "07700 900124"}):
        with pytest.raises(WebError) as caught:
            await checkout.create(order(changed), "key-1")
        assert (caught.value.status, caught.value.body) == (409, {"error": "idempotency_conflict"})
    with pytest.raises(WebError) as dropped:
        await checkout.create(order(), "key-1")
    assert dropped.value.body == {"error": "idempotency_conflict"}


def test_fingerprint_uses_the_normalised_contact_and_no_contact_is_the_legacy_hash():
    legacy = checkout.fingerprint(request(), None)
    assert checkout.fingerprint(order(ANN), None, Contact("Ann", "447700900123")) != legacy
    assert checkout.fingerprint(order(ANN), None, Contact("Ann", "447700900123")) == \
        checkout.fingerprint(order(ANN_INTL), None, Contact("Ann", "447700900123"))
    assert checkout.fingerprint(request(), None, None) == legacy
    assert checkout.fingerprint_matches(legacy, request(), None)
    assert not checkout.fingerprint_matches(legacy, order(ANN), None, Contact("Ann", "447700900123"))


async def test_pre_feature_unpaid_retry_still_replays_after_the_flag_flips(db, monkeypatch):
    first = await checkout.create(order(), "key-1")  # made before the requirement: no contact
    monkeypatch.setenv("WEB_CONTACT_REQUIRED", "true")
    again = await checkout.create(order(), "key-1")
    assert again["_replayed"] is True and again["order_number"] == first["order_number"]
    assert len(db.customers) == 1


async def test_pre_feature_attempt_that_was_paid_is_not_replayed_after_the_flag_flips(db, monkeypatch):
    await checkout.create(order(), "key-1")
    db.payment_status = "authorised"
    monkeypatch.setenv("WEB_CONTACT_REQUIRED", "1")
    with pytest.raises(WebError) as caught:
        await checkout.create(order(), "key-1")
    assert caught.value.body == {"error": "payment_already_processed"}


async def test_flag_on_refuses_a_new_order_without_contact(db, monkeypatch):
    monkeypatch.setenv("WEB_CONTACT_REQUIRED", "true")
    with pytest.raises(WebError) as caught:
        await checkout.create(order(), "key-2")
    assert (caught.value.status, caught.value.body) == (422, {"error": "contact_required"})
    assert db.customers == [] and db.requests == {}


async def test_flag_on_accepts_a_contact_and_flag_off_accepts_none(db, monkeypatch):
    await checkout.create(order(), "key-off")  # default: flag off
    monkeypatch.setenv("WEB_CONTACT_REQUIRED", "true")
    await checkout.create(order(ANN), "key-on")
    assert len(db.customers) == 2


@pytest.mark.parametrize("value", ["", "false", "0", "no"])
async def test_flag_values_that_mean_off(db, monkeypatch, value):
    monkeypatch.setenv("WEB_CONTACT_REQUIRED", value)
    await checkout.create(order(), "key-1")


@pytest.mark.parametrize("flag", [None, "true"])
async def test_invalid_contact_is_refused_whatever_the_flag(db, monkeypatch, flag):
    if flag:
        monkeypatch.setenv("WEB_CONTACT_REQUIRED", flag)
    with pytest.raises(WebError) as caught:
        await checkout.create(order({"name": "12345", "phone": "12"}), "key-1")
    assert (caught.value.status, caught.value.body) == (
        422, {"error": "invalid_contact", "fields": {"name": "invalid", "phone": "invalid"}})
    assert db.customers == []


def test_contact_object_rejects_unknown_fields():
    with pytest.raises(Exception):
        order({"name": "Ann", "phone": "07700 900123", "email": "a@b.c"})


# --- start(): prefill_phone (D10) -------------------------------------------------------------------------------

@pytest.fixture
def start_db(monkeypatch):
    monkeypatch.setattr(checkout.availability, "available", AsyncMock(return_value={}))
    monkeypatch.setattr(checkout, "query", AsyncMock())
    monkeypatch.setattr(checkout.entry_status, "status", AsyncMock(return_value=SimpleNamespace(result="clear")))
    answers = {"claimed": True, "prefill": {"result": "ok", "phone": "447700900123"}}

    async def one(sql, params=()):
        if "create_thread" in sql:
            return {"thread_id": "WEB-new"}
        if "ordelo_wa_entry_claim" in sql:
            return {"claimed": answers["claimed"]}
        if "ordelo_wa_entry_prefill" in sql:
            assert params == ("WEB-new",)
            if isinstance(answers["prefill"], Exception):
                raise answers["prefill"]
            return {"result": answers["prefill"]}

    monkeypatch.setattr(checkout, "one", one)
    return answers


async def _start(**extra):
    return await checkout.start("ELAS", "collection", "salisbury", "visitor", basket="a" * 32, entry="e" * 43, **extra)


async def test_start_returns_the_claimed_chat_number_as_prefill(start_db):
    result = await _start()
    assert result["prefill_phone"] == "447700900123" and result["wa_chat"] is True


@pytest.mark.parametrize("claimed,prefill", [
    (True, {"result": "none", "phone": None}),  # expired entry
    (True, psycopg.errors.UndefinedFunction("missing")),
    (False, {"result": "ok", "phone": "447700900123"}),  # claim refused: never read the prefill
])
async def test_start_without_a_claimed_unexpired_entry_has_no_prefill(start_db, claimed, prefill):
    start_db.update(claimed=claimed, prefill=prefill)
    assert (await _start())["prefill_phone"] is None


async def test_start_without_entry_has_null_prefill(start_db):
    result = await checkout.start("ELAS", "collection", "salisbury", "visitor")
    assert result["prefill_phone"] is None and result["wa_chat"] is False


# --- pending_quote(): contact -----------------------------------------------------------------------------------

def _pending(monkeypatch, row):
    class Cursor:
        async def execute(self, sql, params=()):
            self.sql = sql

        async def fetchone(self):
            if "order_dtts+interval" in self.sql:
                return {"at": datetime(2999, 1, 1, tzinfo=timezone.utc)}
            return row

    @asynccontextmanager
    async def context(value=None, **kwargs):
        yield value

    conn = SimpleNamespace(transaction=lambda: context(), cursor=lambda **kwargs: context(Cursor()))
    monkeypatch.setattr(checkout, "pg_settings", SimpleNamespace(get_pool=AsyncMock(
        return_value=SimpleNamespace(connection=lambda: context(conn)))))
    monkeypatch.setattr(checkout, "session", AsyncMock(return_value=META))
    return checkout.pending_quote("WEB-t", "W-KEY", "ELAS-X-1")


BASE_ROW = {"quote": {"order_number": "ELAS-X-1", "payment_url": "https://pay"}, "payment_status": "requires_payment",
            "preferences": {"revision": 1}}


async def test_pending_quote_returns_the_orders_contact_with_a_plus(monkeypatch):
    quote = await _pending(monkeypatch, BASE_ROW | {"contact": {"name": "Ann", "phone": "447700900123"}})
    assert quote["contact"] == {"name": "Ann", "phone": "+447700900123"}


@pytest.mark.parametrize("row", [BASE_ROW | {"contact": None}, BASE_ROW])
async def test_pending_quote_without_a_stored_contact_is_null(monkeypatch, row):
    assert (await _pending(monkeypatch, row))["contact"] is None


# --- HTTP contract ----------------------------------------------------------------------------------------------

def api(monkeypatch):
    monkeypatch.setenv("ORDELO_WEB_KEY", "k" * 48)
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(WebError)
    async def error(request, exc):
        return JSONResponse(exc.body, status_code=exc.status)

    return TestClient(app, headers={"X-Ordelo-Web-Key": "k" * 48})


def body(**extra):
    return {"thread_id": "WEB-t", "cust_id": "W-KEY", "rest_ref": "ELAS",
            "order_items": [{"sku": "food", "product_name": "TEST3100", "price": 3, "quantity": 1}], **extra}


def test_orders_route_accepts_contact_and_passes_it_to_create(monkeypatch):
    create = AsyncMock(return_value={"order_number": "ELAS-X-1"})
    monkeypatch.setattr(checkout, "create", create)
    response = api(monkeypatch).post("/web/orders", json=body(contact=ANN), headers={"Idempotency-Key": "a" * 16})
    assert response.status_code == 201
    sent = create.await_args.args[0]
    assert (sent.contact.name, sent.contact.phone) == ("  Ann  ", "07700 900123")


def test_orders_route_without_contact_still_works_and_extra_fields_stay_forbidden(monkeypatch):
    monkeypatch.setattr(checkout, "create", AsyncMock(return_value={"order_number": "ELAS-X-1"}))
    client = api(monkeypatch)
    headers = {"Idempotency-Key": "a" * 16}
    assert client.post("/web/orders", json=body(), headers=headers).status_code == 201
    assert client.post("/web/orders", json=body(surprise=1), headers=headers).status_code == 422


@pytest.mark.parametrize("error", [
    WebError("contact_required"),
    WebError("invalid_contact", 422, fields={"name": "too_long", "phone": "required"}),
])
def test_orders_route_returns_the_contact_errors_verbatim(monkeypatch, error):
    monkeypatch.setattr(checkout, "create", AsyncMock(side_effect=error))
    response = api(monkeypatch).post("/web/orders", json=body(contact=ANN), headers={"Idempotency-Key": "a" * 16})
    assert (response.status_code, response.json()) == (422, error.body)


def test_checkout_sessions_response_carries_prefill_phone(monkeypatch):
    start = AsyncMock(return_value={"thread_id": "WEB-n", "cust_id": "W1", "expires_at": "x", "wa_chat": True,
                                    "prefill_phone": "447700900123"})
    monkeypatch.setattr(checkout, "start", start)
    monkeypatch.setattr(web_hooks, "query", AsyncMock(return_value=[{"attempts": 1}]))
    response = api(monkeypatch).post(
        "/web/checkout-sessions", headers={"X-Ordelo-Visitor-Hash": "a" * 64},
        json={"rest_ref": "elas", "mode": "collection", "town_slug": "salisbury", "visitor_id": "v"})
    assert response.status_code == 201 and response.json()["prefill_phone"] == "447700900123"


def test_quote_route_returns_contact(monkeypatch):
    monkeypatch.setattr(web_hooks.order_access, "verify", AsyncMock(return_value={"detail_level": "full"}))
    monkeypatch.setattr(checkout, "pending_quote", AsyncMock(return_value={
        "order_number": "ELAS-X-1", "contact": {"name": "Ann", "phone": "+447700900123"}}))
    monkeypatch.setattr(web_hooks.customer_order_view, "get_view", AsyncMock(return_value={"page_path": "/p", "items": []}))
    response = api(monkeypatch).post("/web/orders/ELAS-X-1/quote", json={"thread_id": "WEB-t", "cust_id": "W-KEY"},
                                     headers={"X-Order-Access": "tok"})
    assert response.json()["contact"] == {"name": "Ann", "phone": "+447700900123"}
