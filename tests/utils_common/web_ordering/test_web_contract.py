"""R3 negative-path, access, payment-state and WhatsApp coexistence contracts.
    . The page view is an adapter over SQL order_progress(): _view_projection fakes that one call; the
      projection rules themselves are tested in tests/sql/test_order_progress_sql.py.
    . Detail-level gating stays proven here: status_only redaction, recovered vs full, the handover-code
      guard, restaurant contact, support and page_path, and a missing projection is not_found.
  Key helpers/tests
    . _view_projection, _view_one, _confirmation_view_fakes
    . test_status_only_view_redacts_before_return, test_view_copies_only_page_keys_and_adds_contact,
      test_view_without_a_projection_is_not_found, test_handover_code_needs_the_current_assignment
"""

from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import psycopg
import pytest
from psycopg.pq import DiagnosticField

from channels.telegram import ops_alerts
from pydantic import ValidationError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.fixtures.fake_supabase import FakeSupabaseResponse
from utils_common.web_ordering import (
    availability,
    order_access,
    customer_order_view,
    web_checkout,
    lifecycle,
)
from utils_common.web_ordering import common
from utils_common.web_ordering.common import RESTAURANTS, WebError
from watomation.routers import web_hooks, takeaway_hooks
from ordelo.agents import rider_agent
from tests.ordelo.agents.test_rider_agent import _runtime
from tests.watomation.routers.test_takeaway_hooks import _takeaway_summary_row

NOW = datetime(2026, 10, 2, 12, tzinfo=timezone.utc)
FOOD = {"action": "delivery", "payment_status": "requires_payment", "order_dtts": NOW}
KEY = "a" * 43


def test_registry_towns_and_phones():
    for entry in RESTAURANTS.values():
        assert entry["town"]
        assert entry["phone"]
    assert RESTAURANTS["CRMS"] == {"town": "orpington", "phone": "01689838792"}
    assert RESTAURANTS["BNAT"] == {"town": "orpington", "phone": "01689637476"}
    assert RESTAURANTS["CRDO"] == {"town": "orpington", "phone": "01689332664"}
    assert RESTAURANTS["CHAI"] == {"town": "orpington", "phone": "01689497910"}


@pytest.mark.parametrize("rest_refs", [("BNAT", "CRMS"), ("CRMS", "BNAT"), ("CHAI", "CRDO")])
async def test_orpington_delivery_eligibility(monkeypatch, rest_refs):
    monkeypatch.setattr(
        availability, "geocode", AsyncMock(return_value={"lat": 51.37, "lng": 0.10})
    )
    monkeypatch.setattr(
        availability,
        "available",
        AsyncMock(side_effect=lambda ref, mode: {"rest_ref": ref}),
    )
    monkeypatch.setattr(
        availability,
        "pricing",
        AsyncMock(return_value={"minimum_order_value": 10, "delivery_fee": 2.5}),
    )

    result = await availability.eligibility("BR6 0TW", "delivery", rest_refs)

    assert result["town_slug"] == "orpington"
    assert [row["rest_ref"] for row in result["restaurants"]] == list(rest_refs)
    assert all(row["status"] == "deliverable" for row in result["restaurants"])
    # The empty-basket quote has no real fee, so eligibility publishes only the minimum.
    assert all(
        set(row) == {"rest_ref", "status", "min_order_value"}
        for row in result["restaurants"]
    )


@pytest.mark.parametrize("minutes,expected", [(0, True), (59, True), (60, False)])
def test_new_order_cutoff(minutes, expected):
    at = datetime(
        2026, 10, 2, 21, minutes if minutes < 60 else 0, tzinfo=availability.UK
    )
    if minutes == 60:
        at += timedelta(hours=1)
    # Closes 22:15, order cutoff is 22:00.
    assert availability.opening({"fri": [["21:00", "22:15"]]}, at, 15)[0] is expected


def test_overnight_cutoff_and_weekend_next_open():
    hours = {"fri": [["23:00", "25:00"]]}
    assert availability.opening(
        hours, datetime(2026, 10, 3, 0, 44, tzinfo=availability.UK), 15
    )[0]
    assert not availability.opening(
        hours, datetime(2026, 10, 3, 0, 45, tzinfo=availability.UK), 15
    )[0]
    assert availability.opening(
        hours, datetime(2026, 10, 3, 3, tzinfo=availability.UK), 15
    )[1].startswith("2026-10-09T23:00")


def test_cutoff_does_not_apply_at_a_midnight_seam():
    """Open all night (Mon 10:00-24:00 then Tue 00:00-24:00) is continuous: no cutoff at 23:52."""
    hours = {"mon": [["10:00", "24:00"]], "tue": [["00:00", "24:00"]]}
    at = datetime(2026, 11, 16, 23, 52, tzinfo=availability.UK)  # a Monday
    accepting, next_open = availability.opening(hours, at, 15)
    assert accepting
    # The next real closure is Tue 24:00, so the cutoff bites at 23:45 Tuesday.
    assert availability.opening(hours, datetime(2026, 11, 17, 23, 44, tzinfo=availability.UK), 15)[0]
    assert not availability.opening(hours, datetime(2026, 11, 17, 23, 46, tzinfo=availability.UK), 15)[0]


def test_overnight_close_running_into_next_day_opening_is_continuous():
    hours = {"fri": [["18:00", "25:00"]], "sat": [["01:00", "23:00"]]}
    assert availability.opening(hours, datetime(2026, 10, 3, 0, 50, tzinfo=availability.UK), 15)[0]


@pytest.mark.asyncio
async def test_dated_hours_distinguishes_override_closure_unknown_and_overnight(monkeypatch):
    now = datetime(2026, 10, 2, 23, 50, tzinfo=availability.UK)
    monkeypatch.setattr(availability, "utcnow", lambda: now)
    row = {"service_hours_json": {"fri": [["20:00", "26:00"]], "sat": [["12:00", "14:00"]]}}
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))
    paused = AsyncMock(return_value=False)
    monkeypatch.setattr(availability, "flag_enabled", paused)
    saturday = (now + timedelta(days=1)).date()

    scheduled = await availability.dated_hours("STRK", saturday, mode="delivery")
    assert scheduled["local_intervals"] == [
        ["2026-10-03T00:00:00+01:00", "2026-10-03T02:00:00+01:00"],
        ["2026-10-03T12:00:00+01:00", "2026-10-03T14:00:00+01:00"],
    ]
    assert "online_order_state" not in scheduled
    assert scheduled["scheduled_order_state"] == "open"
    assert scheduled["next_open_at"] == "2026-10-03T00:00:00+01:00"
    paused.assert_not_awaited()
    current = await availability.dated_hours("STRK", now.date(), mode="delivery")
    assert current["online_order_state"] == "accepting"
    assert current["cutoff_minutes"] == 15
    assert current["next_open_at"] == "2026-10-03T12:00:00+01:00"
    assert "scheduled_order_state" not in current

    row["service_hours_json"]["dates"] = {saturday.isoformat(): []}
    override = await availability.dated_hours("STRK", saturday)
    assert (override["venue_state"], override["schedule_source"], override["local_intervals"]) == (
        "closed", "override", [],
    )
    assert "scheduled_order_state" not in override
    overridden = await availability.dated_hours("STRK", saturday, local_time=time(0, 30), mode="collection")
    assert overridden["scheduled_order_state"] == "closed"
    assert overridden["next_open_at"] == "2026-10-09T20:00:00+01:00"
    row["service_hours_json"]["dates"][saturday.isoformat()] = None
    unknown = await availability.dated_hours("STRK", saturday, mode="delivery")
    assert unknown["venue_state"] == unknown["scheduled_order_state"] == "unknown"
    assert "next_open_at" not in unknown


async def test_exact_hours_forecast_uses_mode_cutoff_independently_of_live_pause(monkeypatch):
    now = datetime(2026, 10, 2, 23, 40, tzinfo=availability.UK)
    monkeypatch.setattr(availability, "utcnow", lambda: now)
    row = {
        "service_hours_json": {"fri": [["20:00", "25:00"]], "sat": [["12:00", "14:00"]]},
        "delivery_order_cutoff_minutes": 45,
        "takeaway_order_cutoff_minutes": 10,
    }
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))
    paused = AsyncMock(return_value=True)
    monkeypatch.setattr(availability, "flag_enabled", paused)
    tomorrow = now.date() + timedelta(days=1)

    for mode, state, cutoff in (("delivery", "closed", 45), ("collection", "open", 15)):
        result = await availability.dated_hours("STRK", tomorrow, local_time=time(0, 15), mode=mode)
        assert result["venue_state"] == "open"
        assert result["scheduled_order_state"] == state
        assert result["cutoff_minutes"] == cutoff
        assert result["next_open_at"] == "2026-10-03T12:00:00+01:00"
        assert "online_order_state" not in result

    same_day = await availability.dated_hours("STRK", now.date(), local_time=time(23, 55), mode="delivery")
    assert same_day["scheduled_order_state"] == "open"
    paused.assert_not_awaited()

    live = await availability.dated_hours("STRK", now.date(), mode="collection")
    assert live["online_order_state"] == "paused"
    assert not {"scheduled_order_state", "cutoff_minutes", "next_open_at"} & live.keys()
    paused.assert_awaited_once_with("STRK_WEB_ORDERING_PAUSED")


async def test_date_only_forecast_skips_service_windows_consumed_by_cutoff(monkeypatch):
    monkeypatch.setattr(availability, "utcnow", lambda: NOW)
    row = {"service_hours_json": {"sat": [["12:00", "12:15"]], "sun": [["12:00", "14:00"]]}}
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))
    saturday = NOW.date() + timedelta(days=1)
    result = await availability.dated_hours("STRK", saturday, mode="collection")
    assert result["venue_state"] == "scheduled"
    assert result["scheduled_order_state"] == "closed"
    assert result["next_open_at"] == "2026-10-04T12:00:00+01:00"


@pytest.mark.parametrize("day", ["2026-03-29", "2026-10-25"])
async def test_dated_hours_reports_clock_change_wall_times_as_unknown(monkeypatch, day):
    day = datetime.fromisoformat(day).date()
    monkeypatch.setattr(availability, "utcnow", lambda: datetime.combine(day, time(), timezone.utc))
    row = {"service_hours_json": {"sun": [["00:00", "04:00"]]}}
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))

    for fold in (0, 1):
        result = await availability.dated_hours("STRK", day, local_time=time(1, 30, fold=fold), mode="delivery")
        assert result["venue_state"] == result["scheduled_order_state"] == "unknown"
        assert not {"cutoff_minutes", "next_open_at", "online_order_state"} & result.keys()

    result = await availability.dated_hours("STRK", day, local_time=time(2, 30), mode="delivery")
    assert result["venue_state"] == result["scheduled_order_state"] == "open"


async def test_date_only_forecast_does_not_claim_a_window_in_the_spring_gap(monkeypatch):
    now = datetime(2026, 3, 28, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(availability, "utcnow", lambda: now)
    row = {"service_hours_json": {"sun": [["01:00", "01:30"]]}}
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))

    sunday = now.date() + timedelta(days=1)
    result = await availability.dated_hours("STRK", sunday, mode="collection")
    assert result["scheduled_order_state"] == "unknown"
    assert "next_open_at" not in result


@pytest.mark.parametrize("token", ["", "short", "a" * 42, "a" * 44, "!" * 43])
def test_malformed_access_rejected(token):
    with pytest.raises(WebError) as caught:
        order_access.digest(token)
    assert caught.value.status == 401


async def test_order_token_cannot_open_another_order(monkeypatch):
    monkeypatch.setattr(
        order_access,
        "one",
        AsyncMock(return_value={"order_number": "ELAS-A-1", "detail_level": "full"}),
    )
    with pytest.raises(WebError) as caught:
        await order_access.verify(KEY, "ELAS-B-2")
    assert caught.value.status == 403


async def test_expired_or_unknown_token_rejected(monkeypatch):
    monkeypatch.setattr(order_access, "one", AsyncMock(return_value=None))
    with pytest.raises(WebError) as caught:
        await order_access.verify(KEY, "ELAS-A-1")
    assert caught.value.status == 401


@pytest.mark.parametrize(
    "value",
    [
        {"quantity": 0},
        {"quantity": 1.5},
        {"price": -1},
        {"price": "NaN"},
        {"price": "Infinity"},
        {"price": "1.001"},
    ],
)
def test_invalid_order_item_never_accepted(value):
    with pytest.raises(ValidationError):
        web_checkout.Item(
            **({"sku": "s", "product_name": "Item", "price": 1, "quantity": 1} | value)
        )


def test_all_accepted_lines_retained_and_limit_enforced():
    body = {
        "thread_id": "WEB-1",
        "cust_id": "WTEST",
        "rest_ref": "ELAS",
        "order_items": [
            {"sku": str(i), "product_name": "Item", "price": 1, "quantity": 1}
            for i in range(20)
        ],
    }
    assert len(web_checkout.OrderInput(**body).order_items) == 20
    body["order_items"].append(body["order_items"][0])
    with pytest.raises(ValidationError):
        web_checkout.OrderInput(**body)


async def test_status_only_grant_cannot_resume_quote(monkeypatch):
    verify = AsyncMock(return_value={"detail_level": "status_only"})
    lookup = AsyncMock()
    monkeypatch.setattr(order_access, "verify", verify)
    monkeypatch.setattr(web_checkout, "pending_quote", lookup)
    request = SimpleNamespace(headers={"X-Order-Access": "token"})
    session = web_hooks.ResumeSession(thread_id="checkout", cust_id="customer")

    with pytest.raises(WebError) as exc:
        await web_hooks.pending_quote("BNAT-TEST-1", session, request)

    assert exc.value.status == 403
    lookup.assert_not_awaited()


async def test_web_rider_contact_never_sends_invalid_card(
    patch_supabase_client, fake_async_wa
):
    patch_supabase_client.register(
        table="delivery_summary",
        verb="select",
        response=FakeSupabaseResponse(data=[{"customer_id": "W7K2M9QX4TPA"}]),
    )
    result = await rider_agent.send_customer_contact(
        {"order_number": "ELAS-ABCD-1"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )
    assert [s.method for s in fake_async_wa.sent] == ["send_message"]
    assert "No customer phone number" in fake_async_wa.sent[0].kwargs["text"]
    assert result.update["messages"][-1].content.startswith("/dontRespond")


async def test_whatsapp_rider_contact_still_sends_card(
    patch_supabase_client, fake_async_wa
):
    patch_supabase_client.register(
        table="delivery_summary",
        verb="select",
        response=FakeSupabaseResponse(data=[{"customer_id": "447400000000"}]),
    )
    await rider_agent.send_customer_contact(
        {"order_number": "ELAS-ABCD-1"},
        "tool-1",
        _runtime(client=patch_supabase_client, wa=fake_async_wa),
    )
    assert [s.method for s in fake_async_wa.sent] == ["send_contact"]


async def test_web_takeaway_decline_does_not_whatsapp_customer(
    monkeypatch, patch_supabase_client, fake_async_wa
):
    monkeypatch.setattr(takeaway_hooks, "_async_wa_client", fake_async_wa)
    monkeypatch.setattr(takeaway_hooks, "cancel_payment", AsyncMock(return_value=None))
    publish = AsyncMock()
    monkeypatch.setattr(takeaway_hooks.customer_notifier, "publish", publish)
    release = AsyncMock()
    monkeypatch.setattr(lifecycle, "query", release)
    summary = takeaway_hooks.TakeawaySummaryData(
        **_takeaway_summary_row(customer_id="W7K2M9QX4TPA")
    )
    food = takeaway_hooks.FoodOrder(
        order_id="ABCD-1",
        order_number="ELAS-ABCD-1",
        recipient=summary.customer_id,
        thread_id="WEB-1",
        action="takeaway",
        total_price=10,
        payment_status="requires_capture",
    )
    await takeaway_hooks._handle_restaurant_decline(summary, food)
    assert not fake_async_wa.sent
    assert publish.await_args.args[1].payload["payment_cancelled"] is False
    # The unconfirmed cancellation is queued for recovery (always on since R3.1).
    assert release.await_args.args[1] == ("ELAS-ABCD-1", "restaurant_declined")


async def test_unknown_restaurant_never_contacts_payments():
    with pytest.raises(WebError):
        await availability.restaurant("WREN")


ALWAYS_OPEN = {day: [["00:00", "48:00"]] for day in availability.DAYS}


async def test_registry_restaurant_is_open_with_no_config_rows(monkeypatch, feature_flags):
    """R3.1 (D35): no allowlist or rollout rows; being in the registry is enough."""
    row = {"rest_ref": "ELAS", "service_hours_json": ALWAYS_OPEN}
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))

    assert await availability.available("ELAS", "delivery") == row
    assert await availability.available("ELAS", "collection") == row


async def test_emergency_pause_stops_new_web_orders(monkeypatch, feature_flags):
    row = {"rest_ref": "ELAS", "service_hours_json": ALWAYS_OPEN}
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))
    feature_flags.add("ELAS_WEB_ORDERING_PAUSED")

    with pytest.raises(WebError) as caught:
        await availability.available("ELAS", "collection")
    assert (caught.value.status, caught.value.body["error"]) == (503, "ordering_paused")
    # Tracking an existing order is never paused.
    assert await availability.available("ELAS", "collection", new_order=False) == row


@pytest.mark.parametrize("sqlstate, detail, should_alert, alert_fails", [
    ("P0C01", '{"result":"closed_date"}', False, False),
    ("P0C01", '{"result":"mode_closed"}', False, False),
    ("P0C01", '{"result":"test_only"}', False, False),
    ("P0C01", '{"result":"mode_check_failed"}', True, False),
    ("P0C01", '{"result":"mode_check_failed"}', True, True),
    ("P0C01", None, False, False),
    ("P0C01", "not JSON", False, False),
    ("P0C02", '{"result":"hidden_items","hidden":["naan"]}', False, False),
])
async def test_checkout_maps_intake_refusals(monkeypatch, sqlstate, detail, should_alert, alert_fails):
    class IntakeError(psycopg.Error):
        pass

    IntakeError.sqlstate = sqlstate
    released = rolled_back = False

    async def execute(sql, params=()):
        if "create_food_order_with_items" in sql:
            raise IntakeError(
                "order_refused",
                info={DiagnosticField.MESSAGE_DETAIL: detail.encode()} if detail is not None else None,
            )

    cur = SimpleNamespace(execute=AsyncMock(side_effect=execute),
                          fetchone=AsyncMock(side_effect=[None, {"n": 0}, {"seq": 1}]))

    @asynccontextmanager
    async def cursor(**kwargs):
        yield cur

    @asynccontextmanager
    async def transaction():
        nonlocal rolled_back
        try:
            yield
        except WebError:
            rolled_back = True
            raise

    @asynccontextmanager
    async def connection():
        nonlocal released
        try:
            yield SimpleNamespace(cursor=cursor, transaction=transaction)
        finally:
            released = True

    alert_states = []

    async def send_alert(text):
        alert_states.append((released, rolled_back))
        if alert_fails:
            raise RuntimeError("sender down")

    alert = AsyncMock(side_effect=send_alert)
    monkeypatch.setattr(ops_alerts, "alert_ops", alert)
    monkeypatch.setattr(web_checkout, "pg_settings", SimpleNamespace(
        get_pool=AsyncMock(return_value=SimpleNamespace(connection=connection)),
    ))
    monkeypatch.setattr(web_checkout, "session", AsyncMock(return_value={"mode": "collection", "rest_ref": "ELAS"}))
    monkeypatch.setattr(availability, "available", AsyncMock())
    issue = AsyncMock()
    monkeypatch.setattr(order_access, "issue", issue)
    req = web_checkout.OrderInput(
        thread_id="thread", cust_id="customer", rest_ref="ELAS",
        order_items=[{"sku": "naan", "product_name": "Naan", "quantity": 1, "price": 4}],
    )

    with pytest.raises(WebError) as caught:
        await web_checkout.create(req, KEY)

    assert released and rolled_back
    issue.assert_not_called()
    if sqlstate == "P0C01":
        assert caught.value.body == {"error": "restaurant_closed"}
    else:
        assert caught.value.status == 409
        assert caught.value.body == {"error": "items_unavailable", "items": ["naan"]}
    if should_alert:
        alert.assert_awaited_once_with("Order intake refused for ELAS: mode_check_failed")
        assert alert_states == [(True, True)]
    else:
        alert.assert_not_called()


def _view_projection(fake):
    """Supply a SQL projection to page adapter tests; SQL behavior has its own tests."""
    async def one(sql, params=()):
        if 'public.order_progress' not in sql:
            return await fake(sql, params)
        food = await fake("FROM food_order WHERE origin_channel IN ('web','whatsapp')", params)
        summary = await fake('FROM ' + ('delivery_summary' if food['action'] == 'delivery' else 'takeaway_summary'), params) or {}
        dispatch = await fake('FROM delivery_dispatch', params) or {}
        policy = await fake('restaurant_confirmation_policy', params) or {}
        confirmation = summary.get('restaurant_confirmation_status')
        status = ('on_its_way' if dispatch.get('status') == 'pickedup' else
                  'rider_assigned' if dispatch.get('status') == 'assigned' else
                  'preparing' if confirmation == 'restaurant_accept' else 'waiting_for_restaurant')
        value = {'order_number': params[0], 'origin_channel': food['origin_channel'],
                 'mode': 'delivery' if food['action'] == 'delivery' else 'collection',
                 'display_status': status, 'payment': {'state': 'authorised', 'captured': False},
                 'last_event_id': 0, 'updated_at': NOW.isoformat(), 'placed_at': NOW.isoformat(), 'timeline': []}
        if summary.get('pickup_time'):
            value['pickup_time'] = {'at': summary['pickup_time'].isoformat(), 'is_estimate': True, 'updated': False}
        if status == 'waiting_for_restaurant' and confirmation == 'restaurant_unconfirmed' and summary.get('dtts') and policy.get('timeout_action') == 'decline':
            value['confirmation'] = {'deadline_at': (summary['dtts'] + timedelta(minutes=float(policy['timeout_minutes']))).isoformat(), 'on_timeout': 'decline'}
        return {'progress': value}
    return one


async def test_status_only_view_redacts_before_return(monkeypatch):
    async def one(sql, params=()):
        if "FROM food_order" in sql:
            return FOOD | {
                "order_number": "ELAS-ABCD-1",
                "order_id": "ABCD-1",
                "total_price": 10,
                "origin_channel": "web",
            }
        if "FROM restaurant_master" in sql:
            return {"rest_name": "Elai"}
        if "FROM delivery_summary" in sql:
            return {"customer_address": "private", "cust_confirmation_code": 22}
        return None

    monkeypatch.setattr(customer_order_view, "one", _view_projection(one))
    monkeypatch.setattr(customer_order_view, "query", AsyncMock(return_value=[]))
    view = await customer_order_view.get_view("ELAS-ABCD-1", "status_only")
    assert not {"delivery", "items", "charges", "notes"} & view.keys()


def _confirmation_view_fakes(monkeypatch, summary, policy):
    async def one(sql, params=()):
        if "FROM food_order" in sql:
            return FOOD | {"order_number": "ELAS-ABCD-1", "order_id": "ABCD-1", "total_price": 10, "origin_channel": "web"}
        if "FROM restaurant_master" in sql:
            return {"rest_name": "Elai"}
        if "FROM delivery_summary" in sql:
            return summary
        if "restaurant_confirmation_policy" in sql:
            return policy
        return None

    event = {"id": 1, "event_type": "payment_authorised", "occurred_at": NOW, "data": {}}
    monkeypatch.setattr(customer_order_view, "one", _view_projection(one))
    monkeypatch.setattr(customer_order_view, "query", AsyncMock(side_effect=lambda sql, params=(): [] if "order_item" in sql else [event]))


@pytest.mark.parametrize("detail", ["full", "status_only"])
async def test_view_has_absolute_confirmation_deadline_for_decline_policy(monkeypatch, detail):
    placed = NOW + timedelta(minutes=1)
    summary = {"dtts": placed, "restaurant_confirmation_status": "restaurant_unconfirmed", "customer_address": "x"}
    _confirmation_view_fakes(monkeypatch, summary, {"timeout_minutes": 2, "timeout_action": "decline"})
    view = await customer_order_view.get_view("ELAS-ABCD-1", detail)
    assert view["display_status"] == "waiting_for_restaurant"
    assert view["confirmation"] == {"deadline_at": (placed + timedelta(minutes=2)).isoformat(), "on_timeout": "decline"}
    # The ETag covers the whole view, so the deadline must not move between two reads.
    again = await customer_order_view.get_view("ELAS-ABCD-1", detail)
    assert again["confirmation"] == view["confirmation"]


async def test_view_has_no_countdown_when_silence_means_accept(monkeypatch):
    summary = {"dtts": NOW, "restaurant_confirmation_status": "restaurant_unconfirmed", "customer_address": "x"}
    _confirmation_view_fakes(monkeypatch, summary, {"timeout_minutes": 5, "timeout_action": "accept"})
    assert "confirmation" not in await customer_order_view.get_view("ELAS-ABCD-1", "full")


async def test_view_has_no_countdown_once_the_restaurant_answered(monkeypatch):
    summary = {"dtts": NOW, "restaurant_confirmation_status": "restaurant_accept", "customer_address": "x"}
    _confirmation_view_fakes(monkeypatch, summary, {"timeout_minutes": 3, "timeout_action": "decline"})
    assert "confirmation" not in await customer_order_view.get_view("ELAS-ABCD-1", "full")


async def test_release_recovery_does_not_repeat_confirmed_cancellation(monkeypatch):
    from watomation.routers import delivery_hooks

    monkeypatch.setattr(lifecycle, "one", AsyncMock(return_value={"exists": 1}))
    persist = AsyncMock()
    cancel = AsyncMock()
    monkeypatch.setattr(lifecycle, "query", persist)
    monkeypatch.setattr(delivery_hooks, "cancel_payment", cancel)
    await lifecycle.release("ELAS-ABCD-1")
    cancel.assert_not_awaited()
    assert "completed_at=now()" in persist.await_args.args[0]


async def test_failed_web_cancellation_queues_durable_recovery(monkeypatch, feature_flags):
    """R3.1: no WEB_LATE_PAYMENT_GUARD_ENABLED row; recovery is always queued."""
    persist = AsyncMock()
    monkeypatch.setattr(lifecycle, "query", persist)
    await lifecycle.queue_release("ELAS-ABCD-1", "no_rider_found")
    assert persist.await_args.args[1] == ("ELAS-ABCD-1", "no_rider_found")
    assert "ON CONFLICT DO NOTHING" in persist.await_args.args[0]


def test_new_web_routes_require_server_secret(monkeypatch):
    monkeypatch.setenv("ORDELO_WEB_KEY", "x" * 48)
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(WebError)
    async def errors(request, exc):
        return web_hooks.JSONResponse(exc.body, exc.status)

    client = TestClient(app)
    assert client.get("/web/orders/ELAS-ABCD-1").status_code == 401
    assert (
        client.post(
            "/web/access/exchange", headers={"X-Ordelo-Web-Key": "wrong"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/web/access/whatsapp-link",
            json={"order_number": "ELAS-ABCD-1", "recipient": "447700900123"},
        ).status_code
        == 401
    )


@pytest.mark.parametrize(
    "body,error",
    [
        (
            {
                "delivery_options": [
                    {"vehicle_type": "car", "minimum_order_value": None}
                ]
            },
            "pricing_unavailable",
        ),
        (
            {"delivery_options": [{"vehicle_type": "car", "minimum_order_value": "2"}]},
            "pricing_unavailable",
        ),
        (
            {
                "delivery_options": [
                    {"vehicle_type": "car", "minimum_order_value": float("nan")}
                ]
            },
            "pricing_unavailable",
        ),
        (
            {"delivery_options": [{"vehicle_type": "car", "minimum_order_value": -1}]},
            "out_of_range",
        ),
        ({"delivery_options": []}, "out_of_range"),
        ({"delivery_options": "bad"}, "pricing_unavailable"),
    ],
)
async def test_pricing_failure_distinguished_from_range(monkeypatch, body, error):
    monkeypatch.setattr(availability, "_call_pricing_service", lambda payload: body)
    with pytest.raises(WebError) as caught:
        await availability.pricing(
            {"rest_ref": "ELAS", "lat": 51, "lon": 0}, {"lat": 51, "lng": 0}
        )
    assert caught.value.body["error"] == error


async def test_pricing_quotes_an_empty_basket_without_a_fee(monkeypatch):
    payloads = []
    car = {
        "vehicle_type": "car",
        "minimum_order_value": 12.0,
        "breakdown": None,
        "message": "Minimum order value for car is £12.00.",
    }

    def fake(payload):
        payloads.append(payload)
        return {"delivery_options": [car]}

    monkeypatch.setattr(availability, "_call_pricing_service", fake)
    option = await availability.pricing(
        {"rest_ref": "STRK", "lat": 51, "lon": 0}, {"lat": 51, "lng": 0}
    )
    assert option["minimum_order_value"] == 12.0
    assert "delivery_fee" not in option
    assert payloads[0]["total_food_value"] == 0.0


async def test_late_guard_never_interferes_with_whatsapp(monkeypatch, feature_flags):
    monkeypatch.setattr(
        lifecycle, "one", AsyncMock(return_value=FOOD | {"origin_channel": "whatsapp"})
    )
    assert await lifecycle.reject_late(SimpleNamespace(order_id="1")) is None


async def test_late_web_authorisation_is_durably_rejected(monkeypatch, patch_pg_pool, feature_flags):
    """R3.1: no WEB_LATE_PAYMENT_GUARD_ENABLED row needed."""
    monkeypatch.setattr(lifecycle, "utcnow", lambda: NOW + timedelta(minutes=36))
    monkeypatch.setattr(
        lifecycle,
        "one",
        AsyncMock(
            side_effect=[
                FOOD
                | {
                    "origin_channel": "web",
                    "order_number": "ELAS-A-1",
                    "thread_id": "WEB-1",
                },
                None,
            ]
        ),
    )
    patch_pg_pool.register_sql(
        "SELECT payment_status", [{"payment_status": "requires_payment"}]
    )
    patch_pg_pool.register_sql("INSERT INTO payment_event", [{"id": 1}])
    event = SimpleNamespace(
        order_id="A-1",
        provider_event_id="evt_1",
        payment_intent_id="pi_1",
        amount_pence=1000,
    )
    assert await lifecycle.reject_late(event) == "late_rejected"
    sql = " ".join(rec.sql for rec in patch_pg_pool.all_executes)
    assert "INSERT INTO web_payment_release" in sql
    assert "UPDATE thread SET is_active=false" in sql
    assert "init_delivery" not in sql and "requires_capture" not in sql


@pytest.mark.parametrize(
    "price,menu,discount,expected",
    [
        (10, 10, 0, False),
        (9.99, 10, 0, False),
        (9, 10, 0, True),
        (8, 10, 20, False),
        (7.90, 10, 20, True),
    ],
)
def test_price_floor_allows_rounding_and_configured_discount(
    price, menu, discount, expected
):
    from utils_common.web_ordering.monitoring import below_floor

    assert below_floor(price, menu, discount) is expected


async def test_price_audit_runs_without_a_switch(monkeypatch, feature_flags):
    """R3.1: no WEB_PRICE_MONITOR_ENABLED row; the daily audit claims its run."""
    from utils_common.web_ordering import monitoring

    claim = AsyncMock(return_value=[])  # another worker already claimed today
    monkeypatch.setattr(monitoring, "query", claim)
    await monitoring.sweep()
    assert "INSERT INTO web_monitor_run" in claim.await_args.args[0]


def _google_reply(monkeypatch, postcode, **extra):
    """Stub the Google geocode call; no network or API key involved."""
    import sys

    monkeypatch.setitem(
        sys.modules,
        "utils_common.maps_service.address_resolver",
        SimpleNamespace(API_KEY="test"),
    )
    result = {
        "geometry": {"location": {"lat": 51.07, "lng": -1.79}},
        "address_components": [{"long_name": postcode, "types": ["postal_code"]}],
        **extra,
    }
    reply = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {"status": "OK", "results": [result]},
    )
    monkeypatch.setattr(availability.requests, "get", lambda *a, **k: reply)


@pytest.mark.parametrize(
    "typed, found",
    [("SP1 3TA", "SP1 3UE"), ("SP13TA", "SP1 3TA"), ("sp1 3ta", "SP1 3TA")],
)
async def test_geocode_accepts_postcode_within_same_sector(monkeypatch, typed, found):
    _google_reply(monkeypatch, found)
    location = await availability.geocode("1 Mill Stream Approach", expected_postcode=typed)
    assert location == {"lat": 51.07, "lng": -1.79}


@pytest.mark.parametrize("found", ["SP2 8AB", "BR6 6DN", ""])
async def test_geocode_rejects_postcode_outside_sector(monkeypatch, found):
    _google_reply(monkeypatch, found)
    with pytest.raises(WebError) as error:
        await availability.geocode("1 Mill Stream Approach", expected_postcode="SP1 3TA")
    assert error.value.body["error"] == "invalid_address"


ADDRESS = {"house_number": "1", "street": "Mill Stream Approach", "town": "Salisbury"}
CENTROID = {"lat": 51.0657, "lng": -1.7885}
PIN = {"lat": 51.0650, "lng": -1.7890}
LOCATED = {"centroid": CENTROID, "pin": PIN, "precision": "street"}


def _address_session(monkeypatch, mode="delivery", postcode="SP1 2AB"):
    meta = {"mode": mode, "postcode_district": "SP1", "postcode": postcode}
    monkeypatch.setattr(web_checkout, "session", AsyncMock(return_value=meta))
    locate = AsyncMock(return_value=LOCATED)
    monkeypatch.setattr(availability, "locate", locate)
    monkeypatch.setattr(web_checkout, "query", AsyncMock())
    return locate


def _saved_postcode():
    return web_checkout.query.await_args.args[1][0].obj["postcode"]


@pytest.mark.parametrize("sent", ["SP1 2AB", "sp12ab", "SP1 2ZZ", None])
async def test_address_uses_stored_postcode_inside_sector(monkeypatch, sent):
    _address_session(monkeypatch)
    value = {**ADDRESS, **({"postcode": sent} if sent else {})}
    assert await web_checkout.address("t", "W1", value) == {"ok": True}
    assert _saved_postcode() == "SP1 2AB"  # the server's postcode, not the request's


@pytest.mark.parametrize("sent", ["SP1 3TA", "SP2 8AB", "SP10 1AA", "BR6 0TW"])
async def test_address_rejects_postcode_outside_checkout_sector(monkeypatch, sent):
    locate = _address_session(monkeypatch)
    with pytest.raises(WebError) as error:
        await web_checkout.address("t", "W1", {**ADDRESS, "postcode": sent})
    assert error.value.body["error"] == "postcode_mismatch"
    locate.assert_not_awaited()


@pytest.mark.parametrize("stored", [None, ""])
async def test_address_fails_closed_without_stored_postcode(monkeypatch, stored):
    locate = _address_session(monkeypatch, postcode=stored)
    with pytest.raises(WebError) as error:
        await web_checkout.address("t", "W1", {**ADDRESS, "postcode": "SP1 2AB"})
    assert (error.value.status, error.value.body["error"]) == (409, "checkout_restart_required")
    locate.assert_not_awaited()


@pytest.mark.parametrize("mode, sent", [("delivery", "nonsense"), ("delivery", "SP1"), ("collection", None), ("collection", "x")])
async def test_address_rejects_malformed_postcode(monkeypatch, mode, sent):
    locate = _address_session(monkeypatch, mode=mode)
    value = {**ADDRESS, **({"postcode": sent} if sent else {})}
    with pytest.raises(WebError) as error:
        await web_checkout.address("t", "W1", value)
    assert error.value.body["error"] == "invalid_address"
    locate.assert_not_awaited()


async def test_collection_address_needs_no_stored_postcode(monkeypatch):
    _address_session(monkeypatch, mode="collection", postcode=None)
    assert await web_checkout.address("t", "W1", {**ADDRESS, "postcode": "BR6 0TW"}) == {"ok": True}


# ADR 0008: the address never blocks checkout. The locked postcode's centroid
# prices the minimum; Google's result is only the rider pin when it stays in
# the postcode sector, otherwise the pin falls back to the centroid.


def _google_replies(monkeypatch, replies):
    """Stub Google per address text: replies maps a substring to (status, result)."""
    import sys

    monkeypatch.setitem(
        sys.modules,
        "utils_common.maps_service.address_resolver",
        SimpleNamespace(API_KEY="test"),
    )

    calls = []

    def get(url, params, timeout):
        calls.append(params["address"])
        status, result = next(v for k, v in replies.items() if k in params["address"])
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"status": status, "results": [result] if result else []},
        )

    monkeypatch.setattr(availability.requests, "get", get)
    return calls


def _result(lat, postcode, types, partial=None):
    result = {
        "geometry": {"location": {"lat": lat, "lng": -1.79}},
        "address_components": [{"long_name": postcode, "types": ["postal_code"]}],
        "types": types,
    }
    if partial:
        result["partial_match"] = True
    return result


POSTCODE_REPLY = ("OK", _result(51.0657, "SP1 2AB", ["postal_code"]))


@pytest.mark.parametrize(
    "types, partial, precision",
    [
        (["street_address"], None, "exact"),
        (["premise"], None, "exact"),
        (["route"], True, "street"),  # "Rose Cottage, Churchill Way East"
        (["route"], None, "street"),
    ],
)
async def test_locate_uses_google_pin_inside_sector(monkeypatch, types, partial, precision):
    _google_replies(
        monkeypatch,
        {"Churchill": ("OK", _result(51.0650, "SP1 2AB", types, partial)), "SP1 2AB": POSTCODE_REPLY},
    )
    located = await availability.locate("Rose Cottage, Churchill Way East, Salisbury, SP1 2AB", "SP1 2AB")
    assert located == {
        "centroid": {"lat": 51.0657, "lng": -1.79},
        "pin": {"lat": 51.0650, "lng": -1.79},
        "precision": precision,
    }


@pytest.mark.parametrize(
    "reply",
    [
        ("OK", _result(51.07, "SP1 1HZ", ["street_address"])),  # other sector
        ("OK", _result(51.07, "SP2 8AB", ["route"], True)),  # other district
        ("OK", _result(51.07, "", ["locality"], True)),  # town only
        ("OK", _result(51.07, "SP1 2AB", ["postal_code"], True)),  # postcode only
        ("ZERO_RESULTS", None),
        ("OVER_QUERY_LIMIT", None),
    ],
)
async def test_locate_falls_back_to_postcode_centroid(monkeypatch, reply):
    _google_replies(monkeypatch, {"Churchill": reply, "SP1 2AB": POSTCODE_REPLY})
    located = await availability.locate("1 Churchill Way E, Salisbury, SP1 2AB", "SP1 2AB")
    assert located["pin"] == located["centroid"] == {"lat": 51.0657, "lng": -1.79}
    assert located["precision"] == "postcode"


async def test_locate_needs_the_locked_postcode_to_price(monkeypatch):
    _google_replies(monkeypatch, {"Churchill": POSTCODE_REPLY, "SP1 2AB": ("ZERO_RESULTS", None)})
    with pytest.raises(WebError) as error:
        await availability.locate("Churchill Way E, Salisbury, SP1 2AB", "SP1 2AB")
    assert error.value.body["error"] == "invalid_address"


@pytest.mark.parametrize(
    "premises",
    [{}, {"building": "Rose Cottage"}, {"house_number": "1"}, {"flat": "2"}],
)
async def test_address_saves_without_house_number_and_keeps_pin_and_centroid(monkeypatch, premises):
    _address_session(monkeypatch)
    value = {"street": "Churchill Way East", "town": "Salisbury", "postcode": "SP1 2AB", **premises}
    assert await web_checkout.address("t", "W1", value) == {"ok": True}
    snapshot = web_checkout.query.await_args.args[1][0].obj
    assert snapshot["street"] == "Churchill Way East"  # the customer's text wins
    assert (snapshot["latitude"], snapshot["longitude"]) == (PIN["lat"], PIN["lng"])
    assert (snapshot["postcode_latitude"], snapshot["postcode_longitude"]) == (CENTROID["lat"], CENTROID["lng"])
    assert snapshot["pin_precision"] == "street"
    availability.locate.assert_awaited_once_with(
        web_checkout.address_display(value | {"postcode": "SP1 2AB"}),
        "SP1 2AB",
        street_address="Churchill Way East, Salisbury, SP1 2AB",
    )


@pytest.mark.parametrize("missing", ["street", "town"])
async def test_address_still_needs_street_and_town(monkeypatch, missing):
    locate = _address_session(monkeypatch)
    value = {**ADDRESS, "postcode": "SP1 2AB", missing: " "}
    with pytest.raises(WebError) as error:
        await web_checkout.address("t", "W1", value)
    assert error.value.body["error"] == "invalid_address"
    locate.assert_not_awaited()


def test_minimum_is_priced_from_postcode_centroid():
    addr = {"latitude": 1.0, "longitude": 2.0, "postcode_latitude": 3.0, "postcode_longitude": 4.0}
    assert web_checkout.pricing_location(addr) == {"lat": 3.0, "lng": 4.0}
    # Snapshots saved before ADR 0008 have only the geocoded address point.
    assert web_checkout.pricing_location({"latitude": 1.0, "longitude": 2.0}) == {"lat": 1.0, "lng": 2.0}


@pytest.mark.parametrize(
    "precision, note",
    [
        ("exact", None),
        (None, None),
        ("street", "Address not verified: map pin is on the street, not the door. Use the address text."),
        ("postcode", "Address not verified: map pin is the postcode centre. Use the address text."),
    ],
)
def test_rider_is_told_when_the_pin_is_approximate(precision, note):
    assert web_checkout.pin_note({"pin_precision": precision}) == note


FULL = "1, Churchill Way East, Salisbury, SP1 2AB"
STREET = "Churchill Way East, Salisbury, SP1 2AB"
OTHER_SECTOR = ("OK", _result(51.07, "SP1 1HZ", ["street_address"]))  # Google's interpolated door guess


async def test_locate_retries_street_only_when_door_lands_outside_sector(monkeypatch):
    calls = _google_replies(
        monkeypatch,
        {"1, Churchill": OTHER_SECTOR, "Churchill": ("OK", _result(51.0650, "SP1 2AB", ["route"])), "SP1 2AB": POSTCODE_REPLY},
    )
    located = await availability.locate(FULL, "SP1 2AB", street_address=STREET)
    assert located["precision"] == "street"
    assert located["pin"] == {"lat": 51.0650, "lng": -1.79}
    assert calls == ["SP1 2AB", FULL, STREET]


async def test_locate_retry_is_never_better_than_street(monkeypatch):
    _google_replies(
        monkeypatch,
        {"1, Churchill": OTHER_SECTOR, "Churchill": ("OK", _result(51.0650, "SP1 2AB", ["street_address"])), "SP1 2AB": POSTCODE_REPLY},
    )
    located = await availability.locate(FULL, "SP1 2AB", street_address=STREET)
    assert located["precision"] == "street"


async def test_locate_retries_when_full_address_not_found(monkeypatch):
    _google_replies(
        monkeypatch,
        {"1, Churchill": ("ZERO_RESULTS", None), "Churchill": ("OK", _result(51.0650, "SP1 2AB", ["route"])), "SP1 2AB": POSTCODE_REPLY},
    )
    assert (await availability.locate(FULL, "SP1 2AB", street_address=STREET))["precision"] == "street"


async def test_locate_uses_centroid_when_retry_is_outside_sector_too(monkeypatch):
    _google_replies(
        monkeypatch,
        {"1, Churchill": OTHER_SECTOR, "Churchill": ("OK", _result(51.07, "SP1 1HZ", ["route"])), "SP1 2AB": POSTCODE_REPLY},
    )
    located = await availability.locate(FULL, "SP1 2AB", street_address=STREET)
    assert located["precision"] == "postcode"
    assert located["pin"] == located["centroid"]


async def test_locate_skips_retry_without_premises(monkeypatch):
    calls = _google_replies(monkeypatch, {"Churchill": OTHER_SECTOR, "SP1 2AB": POSTCODE_REPLY})
    located = await availability.locate(STREET, "SP1 2AB", street_address=STREET)
    assert located["precision"] == "postcode"
    assert calls == ["SP1 2AB", STREET]


async def test_locate_skips_retry_on_provider_error(monkeypatch):
    calls = _google_replies(
        monkeypatch,
        {"Churchill": ("OVER_QUERY_LIMIT", None), "SP1 2AB": POSTCODE_REPLY},
    )
    located = await availability.locate(FULL, "SP1 2AB", street_address=STREET)
    assert located["precision"] == "postcode"
    assert calls == ["SP1 2AB", FULL]


@pytest.mark.parametrize(
    "value, expected",
    [("SP1 2AB", "SP1 2AB"), ("sp12ab", "SP1 2AB"), (" sp1  2ab ", "SP1 2AB"), ("BR6 0TW", "BR6 0TW"),
     ("W1A 1AA", "W1A 1AA"), ("SP1", None), ("", None), (None, None), ("12345", None)],
)
def test_normalise_postcode(value, expected):
    assert common.normalise_postcode(value) == expected


@pytest.mark.parametrize(
    "value, sector",
    [("SP1 2AB", "SP12"), ("sp12zz", "SP12"), ("SP10 1AA", "SP101"), ("SP1", ""), (None, "")],
)
def test_postcode_sector(value, sector):
    assert common.postcode_sector(value) == sector


def _start_session(monkeypatch):
    monkeypatch.setattr(availability, "available", AsyncMock())
    monkeypatch.setattr(web_checkout, "one", AsyncMock(return_value={"thread_id": "T1"}))
    monkeypatch.setattr(web_checkout, "query", AsyncMock())


async def test_start_stores_normalised_postcode(monkeypatch):
    _start_session(monkeypatch)
    await web_checkout.start("ELAS", "delivery", "salisbury", "v1", "SP1", postcode="sp12ab")
    params = web_checkout.query.await_args.args[1]
    assert "SP1 2AB" in params and "SP1" in params


async def test_start_rejects_postcode_outside_its_district(monkeypatch):
    _start_session(monkeypatch)
    with pytest.raises(WebError) as error:
        await web_checkout.start("ELAS", "delivery", "salisbury", "v1", "SP1", postcode="SP2 8AB")
    assert error.value.body["error"] == "postcode_mismatch"
    web_checkout.query.assert_not_awaited()


@pytest.mark.parametrize("mode, postcode", [("delivery", None), ("delivery", "nonsense"), ("collection", "SP1 2AB")])
async def test_start_stores_null_without_a_usable_delivery_postcode(monkeypatch, mode, postcode):
    _start_session(monkeypatch)
    await web_checkout.start("ELAS", mode, "salisbury", "v1", "SP1", postcode=postcode)
    assert "SP1 2AB" not in web_checkout.query.await_args.args[1]
    assert None in web_checkout.query.await_args.args[1]


# --- WhatsApp order page: link minting and view ---------------------------------

WA_ORDER = {
    "origin_channel": "whatsapp",
    "recipient": "447700900123",
    "payment_status": "authorised",
}


def _wa_one(monkeypatch, row):
    monkeypatch.setattr(order_access, "one", AsyncMock(return_value=row))


async def test_issue_for_whatsapp_inserts_grant_and_returns_token(monkeypatch):
    _wa_one(monkeypatch, WA_ORDER)
    expires = NOW + timedelta(days=30)
    run = AsyncMock(return_value=[{"id": 1, "expires_at": expires}])
    monkeypatch.setattr(order_access, "query", run)
    token, got = await order_access.issue_for_whatsapp("ELAS-ABCD-1", "447700900123")
    assert len(token) == 43 and got == expires
    sql = run.await_args.args[0]
    assert "origin_channel='whatsapp'" in sql and "recipient=%s" in sql
    assert "payment_status<>'requires_payment'" in sql
    assert token not in str(run.await_args.args[1])  # only the hash is stored


@pytest.mark.parametrize(
    "order_number,row,recipient,status,error",
    [
        ("ELAS-ABCD-1", None, "447700900123", 404, "not_found"),
        ("ZZZZ-ABCD-1", WA_ORDER, "447700900123", 404, "not_found"),
        ("ELAS-ABCD-1", WA_ORDER | {"origin_channel": "web"}, "447700900123", 409, "web_order"),
        ("ELAS-ABCD-1", WA_ORDER | {"payment_status": "requires_payment"}, "447700900123", 409, "not_paid"),
        ("ELAS-ABCD-1", WA_ORDER, "447700900999", 403, "forbidden"),
    ],
)
async def test_issue_for_whatsapp_refusals_never_insert(
    monkeypatch, order_number, row, recipient, status, error
):
    _wa_one(monkeypatch, row)
    run = AsyncMock(return_value=[])
    monkeypatch.setattr(order_access, "query", run)
    with pytest.raises(WebError) as caught:
        await order_access.issue_for_whatsapp(order_number, recipient)
    assert (caught.value.status, caught.value.body["error"]) == (status, error)
    run.assert_not_awaited()


def _link_client(monkeypatch):
    monkeypatch.setenv("ORDELO_WEB_KEY", "x" * 48)
    app = FastAPI()
    app.include_router(web_hooks.router, prefix="/web")

    @app.exception_handler(WebError)
    async def errors(request, exc):
        return web_hooks.JSONResponse(exc.body, exc.status)

    return TestClient(app)


LINK_REQ = {"order_number": "ELAS-ABCD-1", "recipient": "447700900123"}
LINK_HEADERS = {"X-Ordelo-Web-Key": "x" * 48}


def test_whatsapp_link_503_without_storefront_url_and_no_grant(monkeypatch):
    mint = AsyncMock()
    monkeypatch.setattr(web_hooks.order_access, "issue_for_whatsapp", mint)
    monkeypatch.setattr(web_hooks, "storefront_base", AsyncMock(return_value=None))
    r = _link_client(monkeypatch).post("/web/access/whatsapp-link", json=LINK_REQ, headers=LINK_HEADERS)
    assert r.status_code == 503 and r.json()["error"] == "link_unavailable"
    mint.assert_not_awaited()


def test_whatsapp_link_returns_private_url(monkeypatch):
    token = "a" * 43
    monkeypatch.setattr(
        web_hooks.order_access,
        "issue_for_whatsapp",
        AsyncMock(return_value=(token, NOW + timedelta(days=30))),
    )
    monkeypatch.setattr(
        web_hooks, "storefront_base", AsyncMock(return_value="https://restaurant.ordelo.app")
    )
    r = _link_client(monkeypatch).post("/web/access/whatsapp-link", json=LINK_REQ, headers=LINK_HEADERS)
    assert r.status_code == 201
    assert r.json()["url"] == f"https://restaurant.ordelo.app/o/{token}"
    assert r.headers["cache-control"] == "private, no-store"


def test_whatsapp_link_rejects_bad_order_number(monkeypatch):
    r = _link_client(monkeypatch).post(
        "/web/access/whatsapp-link",
        json=LINK_REQ | {"order_number": "bad"},
        headers=LINK_HEADERS,
    )
    assert r.status_code == 422


def _view_one(origin, action="delivery"):
    async def one(sql, params=()):
        if "FROM food_order" in sql:
            assert "'whatsapp'" in sql
            return FOOD | {
                "order_number": "ELAS-ABCD-1",
                "order_id": "ABCD-1",
                "total_price": 10,
                "origin_channel": origin,
                "action": action,
                "payment_status": "authorised",
            }
        if "FROM restaurant_master" in sql:
            return {"rest_name": "Elai"}
        if "FROM delivery_summary" in sql:
            return {"customer_address": "1 High St, Salisbury"}
        if "FROM takeaway_summary" in sql:
            return {"pickup_time": NOW}
        if "FROM web_order_request" in sql:
            assert origin == "web"
            return {"address": {"display": "snapshot", "instructions": "ring"}}
        return None

    return one


async def test_whatsapp_delivery_view(monkeypatch):
    monkeypatch.setattr(customer_order_view, "one", _view_projection(_view_one("whatsapp")))
    monkeypatch.setattr(customer_order_view, "query", AsyncMock(return_value=[]))
    view = await customer_order_view.get_view("ELAS-ABCD-1")
    assert view["origin_channel"] == "whatsapp"
    assert view["delivery"]["address"] == "1 High St, Salisbury"
    assert view["support"]["whatsapp_available"] is True
    assert view["support"]["whatsapp_url"] == "https://wa.me/message/AIDICBLAE4KZH1"


async def test_whatsapp_takeaway_view_reads_takeaway_summary(monkeypatch):
    monkeypatch.setattr(customer_order_view, "one", _view_projection(_view_one("whatsapp", "takeaway")))
    monkeypatch.setattr(customer_order_view, "query", AsyncMock(return_value=[]))
    view = await customer_order_view.get_view("ELAS-ABCD-1")
    assert view["mode"] == "collection" and "pickup_time" in view


async def test_view_copies_only_page_keys_and_adds_contact(monkeypatch):
    """The adapter copies the page keys of order_progress and adds contact, support and page_path in Python."""
    fake = _view_projection(_view_one("web"))

    async def one(sql, params=()):
        row = await fake(sql, params)
        if "public.order_progress" in sql:
            row["progress"] |= {"milestone": {"state": "preparing"}, "timing": {"placed_at": NOW.isoformat()}}
        return row

    monkeypatch.setattr(customer_order_view, "one", one)
    monkeypatch.setattr(customer_order_view, "query", AsyncMock(return_value=[]))
    view = await customer_order_view.get_view("ELAS-ABCD-1", "status_only")
    assert "milestone" not in view and "timing" not in view
    assert view["detail_level"] == "status_only"
    assert view["page_path"] == f"/town/{RESTAURANTS['ELAS']['town']}/orders/ELAS-ABCD-1"
    assert view["restaurant"]["phone"] == RESTAURANTS["ELAS"]["phone"]
    assert view["support"]["call_restaurant"] == "tel:" + RESTAURANTS["ELAS"]["phone"]


async def test_view_without_a_projection_is_not_found(monkeypatch):
    fake = _view_one("web")

    async def one(sql, params=()):
        return {"progress": None} if "public.order_progress" in sql else await fake(sql, params)

    monkeypatch.setattr(customer_order_view, "one", one)
    monkeypatch.setattr(customer_order_view, "query", AsyncMock(return_value=[]))
    with pytest.raises(WebError) as error:
        await customer_order_view.get_view("ELAS-ABCD-1")
    assert error.value.status == 404


async def test_web_view_still_has_no_whatsapp_support(monkeypatch):
    monkeypatch.setattr(customer_order_view, "one", _view_projection(_view_one("web")))
    monkeypatch.setattr(customer_order_view, "query", AsyncMock(return_value=[]))
    view = await customer_order_view.get_view("ELAS-ABCD-1")
    assert view["origin_channel"] == "web"
    assert view["support"]["whatsapp_available"] is False
    assert "whatsapp_url" not in view["support"]


@pytest.mark.parametrize('detail,has_details,has_code', [('full', True, True), ('recovered', True, False), ('status_only', False, False)])
async def test_lookup_detail_levels_are_redacted_server_side(monkeypatch, detail, has_details, has_code):
    async def one(sql, params=()):
        if 'FROM food_order' in sql:
            return FOOD | {'payment_status': 'authorised', 'origin_channel': 'web', 'order_number': 'ELAS-ABCD-1', 'order_id': '1', 'total_price': 10}
        if 'FROM restaurant_master' in sql:
            return {'rest_name': 'Elai'}
        if 'FROM delivery_summary' in sql:
            return {'status': 'assigned', 'restaurant_confirmation_status': 'restaurant_accept', 'customer_address': 'private', 'cust_confirmation_code': 22}
        if 'FROM delivery_dispatch' in sql:
            return {'status': 'assigned', 'rider_id': 'R1'}
        if 'FROM rider_master' in sql:
            return {'rider_name': 'Alex Private'}
        if 'FROM web_order_request' in sql:
            return {'address': {'instructions': 'private'}}
        return None

    async def query(sql, params=()):
        return [{'product_name': 'Meal', 'quantity': 1, 'price': 10}] if 'order_item' in sql else []

    monkeypatch.setattr(customer_order_view, 'one', _view_projection(one))
    monkeypatch.setattr(customer_order_view, 'query', query)
    view = await customer_order_view.get_view('ELAS-ABCD-1', detail)
    assert view['display_status'] == 'rider_assigned'
    assert ('items' in view) is has_details
    assert ('charges' in view) is has_details
    assert ('delivery' in view) is has_details
    assert ('customer_code' in view.get('delivery', {})) is has_code
    if has_details:
        assert view['delivery']['rider_first_name'] == 'Alex'


async def test_unknown_detail_level_rejected():
    with pytest.raises(ValueError):
        await customer_order_view.get_view('ELAS-ABCD-1', 'other')


# ---- one-date overrides in service_hours_json["dates"] (restaurant_admin/restaurant_service_hours.sql rule) -------------
_WEEK = {d: [["12:00", "22:00"]] for d in ("mon", "tue", "wed", "thu", "sun")}
_WEEK.update({"fri": [["12:00", "25:00"]], "sat": [["12:00", "23:00"]]})


def test_all_day_holiday_closes_the_date_and_blocks_the_overnight_spill():
    hours = {**_WEEK, "dates": {"2026-12-05": [["00:00", "00:01"]]}}
    at = lambda h, m, d=5: datetime(2026, 12, d, h, m, tzinfo=availability.UK)  # noqa: E731
    assert availability.opening(hours, at(15, 0), 15)[0] is False
    assert availability.opening(hours, at(0, 5), 15)[0] is False              # Friday's 25:00 does not spill in
    assert availability.opening(_WEEK, at(0, 5), 15)[0] is True               # ...without the override it does
    accepting, nxt = availability.opening(hours, at(15, 0), 15)
    assert nxt.startswith("2026-12-06T12:00")                                  # next opening skips the closed date
    assert availability.opening(hours, at(23, 0, 4), 15)[0] is True            # Friday itself is normal until midnight
    assert availability.opening(hours, at(23, 50, 4), 15)[0] is False          # ...and its cutoff now falls at 23:45


def test_early_close_and_special_hours():
    hours = {**_WEEK, "dates": {"2026-12-03": [["12:00", "18:00"]], "2026-12-06": [["10:00", "26:00"]]}}
    assert availability.opening(hours, datetime(2026, 12, 3, 17, 40, tzinfo=availability.UK), 15)[0] is True
    assert availability.opening(hours, datetime(2026, 12, 3, 17, 50, tzinfo=availability.UK), 15)[0] is False
    assert availability.opening(hours, datetime(2026, 12, 7, 1, 30, tzinfo=availability.UK), 15)[0] is True


def test_dates_key_is_ignored_on_other_days():
    hours = {**_WEEK, "dates": {"2027-01-01": []}}
    assert availability.opening(hours, datetime(2026, 12, 3, 13, 0, tzinfo=availability.UK), 15)[0] is True


@pytest.mark.parametrize('summary_status,dispatch_status,has_code', [
    ('assigned', 'assigned', True), ('assigned', 'pickedup', True),
    ('unassigned', 'assigned', False),   # redispatch reopened the summary: a historical assignment is not enough
])
async def test_handover_code_needs_the_current_assignment(monkeypatch, summary_status, dispatch_status, has_code):
    async def one(sql, params=()):
        if 'FROM food_order' in sql:
            return FOOD | {'payment_status': 'authorised', 'origin_channel': 'web', 'order_number': 'ELAS-ABCD-1', 'order_id': '1', 'total_price': 10}
        if 'FROM restaurant_master' in sql:
            return {'rest_name': 'Elai'}
        if 'FROM delivery_summary' in sql:
            return {'status': summary_status, 'restaurant_confirmation_status': 'restaurant_accept', 'customer_address': 'private', 'cust_confirmation_code': 22}
        if 'FROM delivery_dispatch' in sql:
            return {'status': dispatch_status, 'rider_id': 'R1'}
        if 'FROM rider_master' in sql:
            return {'rider_name': 'Alex Private'}
        return None

    async def query(sql, params=()):
        return []

    monkeypatch.setattr(customer_order_view, 'one', _view_projection(one))
    monkeypatch.setattr(customer_order_view, 'query', query)
    view = await customer_order_view.get_view('ELAS-ABCD-1', 'full')
    assert view['display_status'] in ('rider_assigned', 'on_its_way')
    assert ('customer_code' in view.get('delivery', {})) is has_code


async def test_dated_hours_uses_the_instant_for_both_occurrences_of_repeated_hour(monkeypatch):
    now = datetime(2026, 10, 25, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(availability, "utcnow", lambda: now)
    row = {"service_hours_json": {"sun": [["00:00", "01:45"]]}}
    monkeypatch.setattr(availability, "restaurant", AsyncMock(return_value=row))
    first = await availability.dated_hours(
        "STRK", now.date(), instant=now.replace(minute=15), mode="collection"
    )
    second = await availability.dated_hours(
        "STRK", now.date(), instant=now.replace(hour=1, minute=15), mode="collection"
    )
    assert (first["venue_state"], first["scheduled_order_state"]) == ("open", "open")
    assert (second["venue_state"], second["scheduled_order_state"]) == ("closed", "closed")
