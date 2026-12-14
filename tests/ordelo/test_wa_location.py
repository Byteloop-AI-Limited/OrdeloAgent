"""Focused WaLocation contract tests for SQL demand mapping, prompts, and routing."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from config.pg_setting import PgSetting
from ordelo.rider_messaging.whatsapp import WhatsAppRiderMessenger
from ordelo.wa_location import (
    WaLocation,
    WaLocationCallbackDeliveryFailed,
    WaLocationConflict,
    WaLocationForbidden,
    WaLocationNotFound,
    _DeliveryContext,
)
from ordelo_datamodels.wa_location_pymodels import WaLocationDemand


def _context(*, status: str = "pickedup") -> _DeliveryContext:
    return _DeliveryContext(
        order_number="SFCS-123",
        customer_id="447700900000",
        dispatch_id=17,
        rider_id="447700900111",
        dispatch_status=status,
        admins=["447700900222"],
    )


def test_demand_requires_credential_free_https_callback() -> None:
    demand = WaLocationDemand(
        rest_ref="SFCS",
        order_number="SFCS-123",
        location_requested_by="customer",
        requester_id="447700900000",
        callback_url="https://service.example.com/wa-location",
    )

    assert demand.callback_url == "https://service.example.com/wa-location"
    with pytest.raises(ValueError, match="callback_url_must_be_public_https"):
        WaLocationDemand(
            rest_ref="SFCS",
            order_number="SFCS-123",
            location_requested_by="customer",
            requester_id="447700900000",
            callback_url="http://service.example.com/wa-location",
        )
    with pytest.raises(ValueError, match="callback_url_must_be_public_https"):
        WaLocationDemand(
            rest_ref="SFCS",
            order_number="SFCS-123",
            location_requested_by="customer",
            requester_id="447700900000",
            callback_url="https://user:pass@service.example.com/wa-location",
        )


async def test_private_callback_destination_is_rejected(monkeypatch) -> None:
    class _Loop:
        async def getaddrinfo(self, *_args, **_kwargs):
            return [(None, None, None, None, ("127.0.0.1", 443))]

    monkeypatch.setattr("ordelo.wa_location.asyncio.get_running_loop", lambda: _Loop())
    service = WaLocation(wa_client=SimpleNamespace())

    with pytest.raises(WaLocationForbidden, match="callback_url_not_public"):
        await service._validate_public_callback_url("https://service.example.com/wa-location")


async def test_exact_inflight_query_never_uses_rider_id_alone() -> None:
    executed: list[tuple[str, tuple]] = []

    class _Cursor:
        async def execute(self, sql, params):
            executed.append((sql, params))

        async def fetchone(self):
            return {"?column?": 1}

    service = WaLocation(wa_client=SimpleNamespace())
    assert await service._exact_inflight_assignment_exists_in_cursor(_Cursor(), _context())
    assert "order_number = %s AND dispatch_id = %s AND rider_id = %s" in executed[0][0]
    assert executed[0][1] == ("SFCS-123", 17, "447700900111")


@pytest.mark.parametrize(
    "stored, wire",
    [
        ("whatsapp_current", "whatsapp_current"),
        # R5 (D50): a Telegram share is the rider's current GPS; requesters keep the two-value vocabulary.
        ("telegram_current", "whatsapp_current"),
        ("restaurant_confirmation", "restaurant_confirmation"),
    ],
)
async def test_fulfilled_request_posts_open_callback_before_marking_delivered(
    monkeypatch, stored, wire
) -> None:
    request_id = uuid4()
    row = {
        "request_id": request_id,
        "order_number": "SFCS-123",
        "dispatch_id": 17,
        "rider_id": "447700900111",
        "requester_id": "447700900000",
        "location_requested_by": "customer",
        "callback_url": "https://service.example.com/wa-location",
        "customer_id": "447700900000",
        "latitude": 51.5,
        "longitude": -0.12,
        "source": stored,
        "observed_at": datetime.now(timezone.utc),
    }

    class _Cursor:
        async def execute(self, *_args, **_kwargs):
            return None

        async def fetchone(self):
            return row

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Connection:
        def cursor(self, *_args, **_kwargs):
            return _Cursor()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Pool:
        def connection(self):
            return _Connection()

    callback = {}

    class _Response:
        def raise_for_status(self):
            return None

    class _Client:
        def __init__(self, **kwargs):
            callback["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, *, json):
            callback["url"] = url
            callback["payload"] = json
            return _Response()

    service = WaLocation(wa_client=SimpleNamespace())

    async def _pool(_self):
        return _Pool()

    async def _public_url(_url):
        return None

    async def _inflight(_context):
        return True

    delivered = []

    async def _mark_delivered(value):
        delivered.append(value)

    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr(service, "_validate_public_callback_url", _public_url)
    monkeypatch.setattr(service, "_exact_inflight_assignment_exists", _inflight)
    monkeypatch.setattr(service, "_mark_delivered", _mark_delivered)
    monkeypatch.setattr("ordelo.wa_location.httpx.AsyncClient", _Client)

    assert await service.route_fulfilled_request(request_id) == "delivered"

    assert callback["url"] == "https://service.example.com/wa-location"
    assert callback["payload"]["requester_id"] == "447700900000"
    assert callback["payload"]["location"]["latitude"] == 51.5
    assert callback["payload"]["location"]["source"] == wire
    assert callback["client_kwargs"]["follow_redirects"] is False
    assert delivered == [request_id]


async def test_ordelo_wa_fulfilled_request_wakes_peer_without_callback_or_delivery_mark(monkeypatch) -> None:
    request_id = uuid4()
    row = {
        "request_id": request_id,
        "order_number": "SFCS-123",
        "dispatch_id": 17,
        "rider_id": "447700900111",
        "requester_id": "447700900000",
        "location_requested_by": "ordelo_wa",
        "callback_url": None,
        "customer_id": "447700900000",
        "latitude": 51.5,
        "longitude": -0.12,
        "source": "whatsapp_current",
        "observed_at": datetime.now(timezone.utc),
    }

    class _Cursor:
        async def execute(self, *_args, **_kwargs):
            return None

        async def fetchone(self):
            return row

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Connection:
        def cursor(self, *_args, **_kwargs):
            return _Cursor()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Pool:
        def connection(self):
            return _Connection()

    async def _pool(_self):
        return _Pool()

    woken, delivered = [], []

    async def _wake(ticket):
        woken.append(ticket)

    async def _delivered(ticket):
        delivered.append(ticket)

    async def _unexpected(*_args, **_kwargs):
        raise AssertionError("ordelo_wa tickets must not validate callbacks or recheck inflight here")

    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr("utils_common.ordelo_wa.rider_location.wake_rider_location", _wake)
    monkeypatch.setattr(WaLocation, "_mark_delivered", _delivered)
    service = WaLocation()
    monkeypatch.setattr(service, "_validate_public_callback_url", _unexpected)
    monkeypatch.setattr(service, "_exact_inflight_assignment_exists", _unexpected)
    assert await service.route_fulfilled_request(request_id) == "woken"
    assert woken == [request_id]
    assert delivered == []


async def test_prompt_rider_builds_context_and_uses_shared_prompt_path(monkeypatch) -> None:
    request_id = uuid4()
    captured = []

    async def _prompt(_self, received_id, context, requested_by):
        captured.append((received_id, context, requested_by))

    monkeypatch.setattr(WaLocation, "_prompt_rider_via_agent", _prompt)
    await WaLocation().prompt_rider(
        request_id,
        order_number="SFCS-123",
        dispatch_id=17,
        rider_id="447700900111",
        requested_by="ordelo_wa",
    )
    assert captured[0][0] == request_id
    assert captured[0][1].order_number == "SFCS-123"
    assert captured[0][1].dispatch_id == 17
    assert captured[0][2] == "ordelo_wa"


def test_migration_expires_matching_requests_when_inflight_ends() -> None:
    migration = Path("ordelo_datamodels/migrations/create_wa_location_tables.sql").read_text()

    assert "AFTER DELETE ON public.delivery_inflight" in migration
    assert "order_number = OLD.order_number" in migration
    assert "dispatch_id = OLD.dispatch_id" in migration
    assert "rider_id = OLD.rider_id" in migration


def test_migrations_store_callback_url_for_new_and_existing_installations() -> None:
    initial = Path("ordelo_datamodels/migrations/create_wa_location_tables.sql").read_text()
    forward = Path("ordelo_datamodels/migrations/add_wa_location_request_callback_url.sql").read_text()

    assert "callback_url TEXT NOT NULL" in initial
    assert "ADD COLUMN IF NOT EXISTS callback_url TEXT" in forward


async def test_record_prompt_sent_and_mark_prompt_failed_coerce_string_request_id(
    monkeypatch,
) -> None:
    """wa_location_request_id round-trips through LangGraph state as a str;
    the DB helpers must not pass that straight through as the request_id
    parameter without coercing it back to a UUID."""
    request_id = uuid4()
    saved = []
    failed = []

    async def _save(_self, req_id, message_id):
        saved.append((req_id, message_id))

    async def _fail(_self, req_id, reason):
        failed.append((req_id, reason))

    service = WaLocation(wa_client=SimpleNamespace())
    monkeypatch.setattr(WaLocation, "_save_prompt_message_id", _save)
    monkeypatch.setattr(WaLocation, "_mark_prompt_failed", _fail)

    await service.record_prompt_sent(str(request_id), "wamid.1")
    await service.mark_prompt_failed(str(request_id), "boom")

    assert saved == [(request_id, "wamid.1")]
    assert isinstance(saved[0][0], type(request_id))
    assert failed == [(request_id, "boom")]


def _demand(**overrides) -> WaLocationDemand:
    payload = dict(
        rest_ref="SFCS",
        order_number="SFCS-123",
        location_requested_by="customer",
        requester_id="447700900000",
        callback_url="https://service.example.com/wa-location",
    )
    payload.update(overrides)
    return WaLocationDemand(**payload)


def _demand_pool(decision: dict):
    class _Cursor:
        async def execute(self, *_args, **_kwargs):
            return None

        async def fetchone(self):
            return {"decision": decision}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Transaction:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Connection:
        def cursor(self, *_args, **_kwargs):
            return _Cursor()

        def transaction(self):
            return _Transaction()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Pool:
        def connection(self):
            return _Connection()

    return _Pool()


@pytest.mark.parametrize(
    ("decision", "expected_status", "error"),
    [
        ({"result": "not_found"}, None, WaLocationNotFound),
        ({"result": "forbidden", "code": "customer_order_mismatch"}, None, WaLocationForbidden),
        ({"result": "conflict", "code": "food_not_picked_up"}, None, WaLocationConflict),
        ({"result": "replay", "request_id": str(uuid4()), "status": "fulfilled"}, "location_available", None),
        ({"result": "replay", "request_id": str(uuid4()), "status": "failed"}, "waiting_for_rider", None),
        ({"result": "waiting", "request_id": str(uuid4())}, "waiting_for_rider", None),
        ({"result": "limit_reached", "request_id": str(uuid4())}, "waiting_for_rider", None),
    ],
)
async def test_request_maps_wa_location_demand_results(monkeypatch, decision, expected_status, error):
    async def _pool(_self):
        return _demand_pool(decision)

    async def _public_url(_url):
        return None

    service = WaLocation()
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr(service, "_validate_public_callback_url", _public_url)

    if error:
        with pytest.raises(error):
            await service.request(_demand())
    else:
        assert (await service.request(_demand())).status == expected_status


async def test_request_maps_pin_and_prompt_results(monkeypatch):
    request_id = uuid4()
    decision = {
        "result": "pin",
        "request_id": str(request_id),
        "observation_id": str(uuid4()),
        "source": "telegram_current",
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }

    async def _pool(_self):
        return _demand_pool(decision)

    async def _public_url(_url):
        return None

    async def _route(_request_id):
        return "delivered"

    service = WaLocation()
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr(service, "_validate_public_callback_url", _public_url)
    monkeypatch.setattr(service, "route_fulfilled_request", _route)
    outcome = await service.request(_demand())
    assert outcome.status == "location_available" and outcome.source == "whatsapp_current"

    async def _expired(_request_id):
        return "expired"

    monkeypatch.setattr(service, "route_fulfilled_request", _expired)
    with pytest.raises(WaLocationConflict, match="delivery_not_inflight"):
        await service.request(_demand())

    async def _failed(_request_id):
        return "failed"

    monkeypatch.setattr(service, "route_fulfilled_request", _failed)
    with pytest.raises(WaLocationCallbackDeliveryFailed):
        await service.request(_demand())

    decision.update({"result": "prompt", "dispatch_id": 17, "rider_id": "447700900111"})
    prompted = []

    async def _inflight(_context):
        return True

    async def _prompt(*args, **kwargs):
        prompted.append((args, kwargs))

    monkeypatch.setattr(service, "_exact_inflight_assignment_exists", _inflight)
    monkeypatch.setattr(service, "prompt_rider", _prompt)
    outcome = await service.request(_demand())
    assert outcome.status == "waiting_for_rider"
    assert prompted[0][1]["requested_by"] == "customer"


async def test_request_schedules_prompt_via_background_task_and_returns_waiting(
    monkeypatch,
) -> None:
    request_id = uuid4()
    async def _pool(_self):
        return _demand_pool(
            {"result": "prompt", "request_id": str(request_id), "dispatch_id": 17, "rider_id": "447700900111"}
        )

    async def _no_dns_check(_url):
        return None

    scheduled = []

    def _schedule(func, *args, **kwargs):
        scheduled.append((func, args, kwargs))

    called_with = []

    async def _fake_prompt(_self, req_id, **kwargs):
        called_with.append((req_id, kwargs))

    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr(WaLocation, "prompt_rider", _fake_prompt)

    service = WaLocation(wa_client=SimpleNamespace())
    monkeypatch.setattr(service, "_validate_public_callback_url", _no_dns_check)

    demand = _demand(location_requested_by="restaurant_admin", requester_id="447700900222")

    outcome = await service.request(demand, schedule=_schedule)

    assert outcome.status == "waiting_for_rider"
    assert outcome.request_id == request_id
    assert scheduled[0][0] == service.prompt_rider

    # Invoking exactly as BackgroundTasks.add_task would must run the prompt.
    func, args, kwargs = scheduled[0]
    await func(*args, **kwargs)
    assert called_with == [(request_id, {"order_number": "SFCS-123", "dispatch_id": 17, "rider_id": "447700900111", "requested_by": "restaurant_admin"})]


async def test_prompt_rider_via_agent_falls_back_to_direct_send_when_thread_inactive(
    monkeypatch,
) -> None:
    request_id = uuid4()
    context = _context()
    demand = _demand()

    sent_calls = []

    class _FakeWa:
        async def request_location(self, **kwargs):
            sent_calls.append(kwargs)
            return SimpleNamespace(id="wamid.fallback.1")

    async def _resolve(_recipient, **_kwargs):  # agent_runner.resolve_rider_thread (R2)
        return None

    async def _pool(_self):
        return object()

    recorded = []

    async def _record(_self, req_id, message_id):
        recorded.append((req_id, message_id))

    service = WaLocation(wa_client=_FakeWa())

    async def _for_dispatch(dispatch_id, *, rider_id=None, wa_client=None):
        assert dispatch_id == context.dispatch_id
        return WhatsAppRiderMessenger(wa_client, rider_id)  # a WhatsApp-channel dispatch (D44)

    monkeypatch.setattr("ordelo.rider_messaging.for_dispatch", _for_dispatch)
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr("ordelo.agents.agent_runner.resolve_rider_thread", _resolve)
    monkeypatch.setattr(WaLocation, "record_prompt_sent", _record)

    await service._prompt_rider_via_agent(request_id, context, demand.location_requested_by)

    assert sent_calls[0]["to"] == context.rider_id
    assert recorded == [(request_id, "wamid.fallback.1")]


async def test_direct_send_failure_does_not_create_a_thread_to_clear_state(
    monkeypatch,
) -> None:
    """When the rider has no active thread and the direct-send fallback itself
    raises, the failure handler must not call clear_wa_location_request --
    that runs get_or_create_thread() and would spawn a thread purely to clear
    state nothing ever wrote to, undoing the reason the fallback exists."""
    request_id = uuid4()
    context = _context()
    demand = _demand()

    class _FakeWa:
        async def request_location(self, **_kwargs):
            raise RuntimeError("wa down")

    async def _resolve(_recipient, **_kwargs):  # agent_runner.resolve_rider_thread (R2)
        return None

    async def _pool(_self):
        return object()

    failed = []

    async def _mark_failed(_self, req_id, reason):
        failed.append((req_id, reason))

    async def _clear(recipient, **_kwargs):
        raise AssertionError("clear_wa_location_request must not run a thread was never used")

    service = WaLocation(wa_client=_FakeWa())

    async def _for_dispatch(dispatch_id, *, rider_id=None, wa_client=None):
        assert dispatch_id == context.dispatch_id
        return WhatsAppRiderMessenger(wa_client, rider_id)  # a WhatsApp-channel dispatch (D44)

    monkeypatch.setattr("ordelo.rider_messaging.for_dispatch", _for_dispatch)
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr("ordelo.agents.agent_runner.resolve_rider_thread", _resolve)
    monkeypatch.setattr(WaLocation, "mark_prompt_failed", _mark_failed)
    monkeypatch.setattr("ordelo.agents.agent_runner.clear_wa_location_request", _clear)

    await service._prompt_rider_via_agent(request_id, context, demand.location_requested_by)

    assert failed == [(request_id, "RuntimeError")]


@pytest.mark.parametrize(
    ("requested_by", "label"),
    [("customer", "customer"), ("ordelo_wa", "customer"), ("restaurant_admin", "restaurant")],
)
async def test_prompt_rider_via_agent_runs_graph_and_names_requester(monkeypatch, requested_by, label) -> None:
    request_id = uuid4()
    context = _context()

    async def _resolve(_recipient, **_kwargs):  # agent_runner.resolve_rider_thread (R2)
        return {"thread_id": "t1"}

    async def _pool(_self):
        return object()

    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    async def _prompt_message_id(_self, _request_id):
        return "wamid.agent.1"

    service = WaLocation(wa_client=SimpleNamespace())
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr("ordelo.agents.agent_runner.resolve_rider_thread", _resolve)
    monkeypatch.setattr(
        "ordelo.agents.agent_runner.run_rider_agent_w_custom_msg", _fake_run
    )
    monkeypatch.setattr(WaLocation, "_prompt_message_id", _prompt_message_id)

    await service._prompt_rider_via_agent(request_id, context, requested_by)

    assert len(calls) == 1
    assert calls[0]["recipient"] == context.rider_id
    assert label in calls[0]["system_msg"]
    assert calls[0]["state_update_dict"] == {"wa_location_request_id": str(request_id)}


async def test_prompt_rider_via_agent_retries_deterministically_then_marks_failed(
    monkeypatch,
) -> None:
    request_id = uuid4()
    context = _context()
    demand = _demand()

    async def _resolve(_recipient, **_kwargs):  # agent_runner.resolve_rider_thread (R2)
        return {"thread_id": "t1"}

    async def _pool(_self):
        return object()

    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    async def _always_none(_self, _request_id):
        return None

    async def _still_pending(_self, _request_id):
        return "pending"

    failed = []

    async def _mark_failed(_self, req_id, reason):
        failed.append((req_id, reason))

    cleared = []

    async def _clear(recipient, **_kwargs):
        cleared.append(recipient)

    service = WaLocation(wa_client=SimpleNamespace())
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr("ordelo.agents.agent_runner.resolve_rider_thread", _resolve)
    monkeypatch.setattr(
        "ordelo.agents.agent_runner.run_rider_agent_w_custom_msg", _fake_run
    )
    monkeypatch.setattr("ordelo.agents.agent_runner.clear_wa_location_request", _clear)
    monkeypatch.setattr(WaLocation, "_prompt_message_id", _always_none)
    monkeypatch.setattr(WaLocation, "_request_status", _still_pending)
    monkeypatch.setattr(WaLocation, "mark_prompt_failed", _mark_failed)

    await service._prompt_rider_via_agent(request_id, context, demand.location_requested_by)

    # First call is the LLM cue, second is the forced deterministic retry.
    assert len(calls) == 2
    assert calls[1]["state_update_dict"] == {"force_wa_location_prompt": True}
    assert failed == [(request_id, "prompt_not_sent")]
    assert cleared == [context.rider_id]


async def test_prompt_rider_via_agent_skips_retry_when_tool_already_marked_failed(
    monkeypatch,
) -> None:
    """The request_rider_current_location tool marks a send failure itself and
    clears wa_location_request_id. The retry can't fire in that state (its
    forced tool call needs wa_location_request_id set), so it must be skipped
    rather than overwrite the tool's real failure reason with 'prompt_not_sent'."""
    request_id = uuid4()
    context = _context()
    demand = _demand()

    async def _resolve(_recipient, **_kwargs):  # agent_runner.resolve_rider_thread (R2)
        return {"thread_id": "t1"}

    async def _pool(_self):
        return object()

    calls = []

    async def _fake_run(**kwargs):
        calls.append(kwargs)

    async def _always_none(_self, _request_id):
        return None

    async def _already_failed(_self, _request_id):
        return "failed"

    async def _mark_failed(_self, req_id, reason):
        raise AssertionError("mark_prompt_failed must not run again")

    cleared = []

    async def _clear(recipient, **_kwargs):
        cleared.append(recipient)

    service = WaLocation(wa_client=SimpleNamespace())
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr("ordelo.agents.agent_runner.resolve_rider_thread", _resolve)
    monkeypatch.setattr(
        "ordelo.agents.agent_runner.run_rider_agent_w_custom_msg", _fake_run
    )
    monkeypatch.setattr("ordelo.agents.agent_runner.clear_wa_location_request", _clear)
    monkeypatch.setattr(WaLocation, "_prompt_message_id", _always_none)
    monkeypatch.setattr(WaLocation, "_request_status", _already_failed)
    monkeypatch.setattr(WaLocation, "mark_prompt_failed", _mark_failed)

    await service._prompt_rider_via_agent(request_id, context, demand.location_requested_by)

    # Only the initial LLM-cue call runs; no forced retry, no re-marking.
    assert len(calls) == 1
    assert cleared == []


async def test_prompt_rider_via_agent_contains_graph_failures(monkeypatch) -> None:
    request_id = uuid4()
    context = _context()
    demand = _demand()

    async def _resolve(_recipient, **_kwargs):  # agent_runner.resolve_rider_thread (R2)
        return {"thread_id": "t1"}

    async def _pool(_self):
        return object()

    async def _boom(**_kwargs):
        raise RuntimeError("llm timeout")

    failed = []

    async def _mark_failed(_self, req_id, reason):
        failed.append((req_id, reason))

    cleared = []

    async def _clear(recipient, **_kwargs):
        cleared.append(recipient)

    service = WaLocation(wa_client=SimpleNamespace())
    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr("ordelo.agents.agent_runner.resolve_rider_thread", _resolve)
    monkeypatch.setattr(
        "ordelo.agents.agent_runner.run_rider_agent_w_custom_msg", _boom
    )
    monkeypatch.setattr("ordelo.agents.agent_runner.clear_wa_location_request", _clear)
    monkeypatch.setattr(WaLocation, "mark_prompt_failed", _mark_failed)

    await service._prompt_rider_via_agent(request_id, context, demand.location_requested_by)

    assert failed == [(request_id, "RuntimeError")]
    assert cleared == [context.rider_id]


@pytest.mark.parametrize("source", ["whatsapp_current", "telegram_current"])
async def test_receive_current_location_stores_the_receipts_source(monkeypatch, source) -> None:
    """R5 (D50): one code path for both apps; the observation row carries where the share came from."""
    from ordelo_datamodels.wa_location_pymodels import WhatsAppLocationReceipt

    request_id, observation_id = uuid4(), uuid4()
    executed: list[tuple[str, tuple]] = []
    answers = iter([
        {"request_id": request_id, "order_number": "SFCS-123", "dispatch_id": 17, "rider_id": "447700900111"},  # correlated
        {"observation_id": observation_id},  # INSERT ... RETURNING
    ])

    class _Cursor:
        async def execute(self, sql, params=()):
            executed.append((" ".join(sql.split()), params))

        async def fetchone(self):
            return next(answers)

        async def fetchall(self):
            return [{"request_id": request_id}]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Tx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Connection:
        def cursor(self, *_args, **_kwargs):
            return _Cursor()

        def transaction(self):
            return _Tx()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Pool:
        def connection(self):
            return _Connection()

    async def _pool(_self):
        return _Pool()

    service = WaLocation()
    routed = []

    async def _inflight(_cur, _context):
        return True

    async def _route(rid):
        routed.append(rid)
        return "delivered"

    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr(service, "_exact_inflight_assignment_exists_in_cursor", _inflight)
    monkeypatch.setattr(service, "route_fulfilled_request", _route)
    receipt = WhatsAppLocationReceipt(
        rider_id="447700900111", latitude=51.07, longitude=-1.79, observed_at=datetime.now(timezone.utc),
        inbound_message_id="tg:111:42" if source == "telegram_current" else "wamid.X",
        reply_to_message_id="tg:111:40" if source == "telegram_current" else "wamid.P", source=source,
    )
    assert await service.receive_current_location(receipt) == 1
    insert_sql, insert_params = next(e for e in executed if e[0].startswith("INSERT INTO wa_location_observation"))
    assert insert_params[5] == source and insert_params[7] == receipt.inbound_message_id
    assert executed[0][1] == (receipt.reply_to_message_id, "447700900111")  # correlation by the prompt's MsgRef first
    assert routed == [request_id]
    # The WhatsApp entry point keeps its name and defaults to whatsapp_current.
    assert WhatsAppLocationReceipt(rider_id="1", latitude=0, longitude=0, observed_at=datetime.now(timezone.utc),
                                   inbound_message_id="w").source == "whatsapp_current"


@pytest.mark.parametrize(
    ("second_dispatch", "expected"),
    [(17, 2), (18, 0)],
    ids=["two-rows-one-job-fulfils-both", "rows-on-two-jobs-are-ambiguous"],
)
async def test_a_button_share_without_reply_to_matches_several_pending_rows_on_one_job(
    monkeypatch, second_dispatch, expected
) -> None:
    """A Telegram button share is never a reply. A prompt plus a coalesced "already asked" demand
    on the same job are one match (both fulfilled); pending rows on two different jobs stay ambiguous."""
    from ordelo_datamodels.wa_location_pymodels import WhatsAppLocationReceipt

    first, second, observation_id = uuid4(), uuid4(), uuid4()
    candidates = [
        {"request_id": first, "order_number": "SFCS-123", "dispatch_id": 17, "rider_id": "447700900111"},
        {"request_id": second, "order_number": "SFCS-123" if second_dispatch == 17 else "SFCS-124",
         "dispatch_id": second_dispatch, "rider_id": "447700900111"},
    ]
    fetchone = iter([None, {"observation_id": observation_id}])  # no reply-to match; INSERT ... RETURNING
    fetchall = iter([candidates, [{"request_id": first}, {"request_id": second}]])
    executed: list[str] = []

    class _Cursor:
        async def execute(self, sql, params=()):
            executed.append(" ".join(sql.split()))

        async def fetchone(self):
            return next(fetchone)

        async def fetchall(self):
            return next(fetchall)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Ctx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class _Connection(_Ctx):
        def cursor(self, *_args, **_kwargs):
            return _Cursor()

        def transaction(self):
            return _Ctx()

    class _Pool:
        def connection(self):
            return _Connection()

    async def _pool(_self):
        return _Pool()

    service = WaLocation()
    routed = []

    async def _inflight(_cur, _context):
        return True

    async def _route(rid):
        routed.append(rid)
        return "woken"

    monkeypatch.setattr(PgSetting, "get_pool", _pool)
    monkeypatch.setattr(service, "_exact_inflight_assignment_exists_in_cursor", _inflight)
    monkeypatch.setattr(service, "route_fulfilled_request", _route)
    receipt = WhatsAppLocationReceipt(
        rider_id="447700900111", latitude=51.07, longitude=-1.79, observed_at=datetime.now(timezone.utc),
        inbound_message_id="tg:111:42", reply_to_message_id=None, source="telegram_current",
    )
    assert await service.receive_current_location(receipt) == expected
    assert routed == ([first, second] if expected else [])
    assert any(s.startswith("INSERT INTO wa_location_observation") for s in executed) == bool(expected)
