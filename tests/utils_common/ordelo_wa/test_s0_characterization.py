"""S0.1 characterization: current behaviour the ORDELO_WA peer must not disturb.

These tests PIN today's behaviour (they pass now). Several pin a hazard that a
later slice must replace; the docstring of each says which.

Key Functions:
  - test_generic_restaurant_lookup_would_serve_the_peer_url (hazard)
  - test_old_dispatcher_terminally_skips_a_whatsapp_agg_row (mixed worker)
  - test_sweep_fans_out_only_to_supported_channels_without_a_start_boundary
  - test_origin_seeding_never_creates_a_whatsapp_agg_subscription
  - test_ordelo_thread_handler_passes_agent_verbatim
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
import respx

from config import params
from tests.fixtures.fake_supabase import FakeSupabaseResponse
from utils_common.notify import customer_notifier as n
from utils_common.ordelo_wa.keys import format_peer_thread_id, new_profile_key
from utils_common.thread_management.thread_handler import ThreadHandler

PEER_THREAD = format_peer_thread_id(uuid.UUID("0b5d6f0e-3c1a-4b8e-9f2d-7a6c5e4d3b21"))


@pytest.fixture(autouse=True)
def clear_param_caches():
    params.reset_restaurant_base_url_cache()
    yield
    params.reset_restaurant_base_url_cache()


# --- config/params --------------------------------------------------------


def test_ordelo_wa_is_not_a_restaurant_tenant() -> None:
    assert params._resolve_rest_ref("ordelo_wa") == "ORDELO_WA"
    assert params.is_onboarded_rest_ref("ORDELO_WA") is False
    assert "ORDELO_WA" not in params._REST_REF_ALIAS_MAP.values()


async def test_generic_restaurant_lookup_would_serve_the_peer_url(patch_supabase_client) -> None:
    """HAZARD: once ORDELO_WA_APP_URL is seeded, the tenant lookup returns it.

    Peer callers must use utils_common.ordelo_wa.app_url instead; restaurant
    callers must never be handed 'ORDELO_WA' as a rest_ref.
    """
    patch_supabase_client.register(
        table="ordelo_config",
        verb="select",
        response=FakeSupabaseResponse(data=[{"config_value": "https://ordelo-wa.example.com"}]),
    )
    assert await params.get_restaurant_base_url_async("ordelo_wa") == "https://ordelo-wa.example.com"
    select = [c for c in patch_supabase_client.calls if c.table == "ordelo_config"][0]
    assert select.filters["eq:config_key"] == "ORDELO_WA_APP_URL"


async def test_generic_restaurant_lookup_raises_while_peer_key_is_absent(patch_supabase_client) -> None:
    with pytest.raises(ValueError, match="ORDELO_WA_APP_URL"):
        await params.get_restaurant_base_url_async("ORDELO_WA")


def test_legacy_prefix_split_reads_the_full_app_key_from_a_peer_thread() -> None:
    # dispatch() derives rest_ref with split('-')[0]; the underscore survives.
    assert PEER_THREAD.split("-")[0] == "ORDELO_WA"
    assert len(PEER_THREAD) == 46


# --- customer notifier: mixed-worker fixtures -------------------------------


def _agg_row(**changes):
    return {
        "order_number": "SFCS-ASDF-20",
        "data": {"webhook_type": "order-payment-complete", "payload": {}},
        "channel": "whatsapp_agg",
        "active": True,
        "origin_channel": "web",
        "recipient": "W7K2M9QX4TPA",
        "destination": "447400000000",
        "detail_level": "full",
    } | changes


@respx.mock
async def test_old_dispatcher_terminally_skips_a_whatsapp_agg_row(monkeypatch) -> None:
    """MIXED WORKER: today's dispatcher claims, then writes a terminal 'skipped'.

    The row is lost for a later capable worker, so every claimer must be
    capable or fenced before the first aggregator bind.
    """
    monkeypatch.setattr(n, "_claim", AsyncMock(return_value=_agg_row()))
    webhook = AsyncMock()
    monkeypatch.setattr(n, "get_restaurant_webhook_url_async", webhook)
    finish = AsyncMock()
    monkeypatch.setattr(n, "_finish", finish)

    await n.dispatch(1)

    finish.assert_awaited_once_with(1, "skipped", "Channel adapter unavailable until R4")
    webhook.assert_not_awaited()
    assert len(respx.calls) == 0


async def test_old_claim_has_no_channel_predicate(patch_pg_pool) -> None:
    """MIXED WORKER: _claim takes any pending row, whatever its channel."""
    await n._claim(1)
    claim_sql = next(q.sql for q in patch_pg_pool.all_executes if "UPDATE notification_outbox" in q.sql)
    assert "channel" not in claim_sql


async def test_sweep_fans_out_only_to_supported_channels_without_a_start_boundary(monkeypatch, patch_pg_pool) -> None:
    """S1 fence: only channels this worker can send get outbox rows.

    Still a HAZARD for S3: there is no per-subscription start boundary, so a
    late bind would receive old events once whatsapp_agg is supported.
    """
    monkeypatch.setattr(n, "dispatch", AsyncMock())
    await n.sweep_pending()
    outbox_insert = next(q.sql for q in patch_pg_pool.all_executes if "INSERT INTO notification_outbox" in q.sql)
    assert "s.channel IN ('web_page','whatsapp_restaurant')" in outbox_insert
    assert "whatsapp_agg" not in outbox_insert
    assert "created_at" not in outbox_insert


async def test_live_publish_fans_out_only_to_supported_channels(patch_pg_pool) -> None:
    patch_pg_pool.register_sql(
        "SELECT order_number, recipient, origin_channel",
        [{"order_number": "SFCS-ASDF-20", "recipient": "W7K2M9QX4TPA", "origin_channel": "web"}],
    )
    patch_pg_pool.register_sql("SELECT id FROM order_customer_event", [{"id": 7}])
    await n._record("SFCS-ASDF-20", n.CustomerOrderEvent("payment_authorised", "payment_authorised", "order-payment-complete"))
    outbox_insert = next(q.sql for q in patch_pg_pool.all_executes if "INSERT INTO notification_outbox" in q.sql)
    assert "channel IN ('web_page','whatsapp_restaurant')" in outbox_insert


class _Cur:
    def __init__(self) -> None:
        self.params: list = []

    async def execute(self, sql, params=None):
        self.params.append(params)


@pytest.mark.parametrize(
    ("order", "channel", "destination"),
    [
        ({"origin_channel": "whatsapp", "recipient": "447400000000"}, "whatsapp_restaurant", "447400000000"),
        ({"origin_channel": "web", "recipient": "W7K2M9QX4TPA"}, "web_page", None),
        ({"recipient": "W7K2M9QX4TPA"}, "web_page", None),  # legacy row, no origin
        ({"origin_channel": "whatsapp", "recipient": "W7K2M9QX4TPA"}, "web_page", None),
    ],
)
async def test_origin_seeding_never_creates_a_whatsapp_agg_subscription(order, channel, destination) -> None:
    cur = _Cur()
    await n._ensure_origin_subscription(cur, {"order_number": "SFCS-ASDF-20"} | order)
    assert cur.params == [("SFCS-ASDF-20", channel, destination)]


async def test_profile_key_on_a_whatsapp_order_would_become_a_restaurant_destination() -> None:
    """HAZARD: seeding admits any non-W recipient. A scoped profile key must
    never reach food_order.recipient; boundaries need require_message_recipient."""
    profile_key = new_profile_key()
    cur = _Cur()
    await n._ensure_origin_subscription(
        cur, {"order_number": "SFCS-ASDF-20", "origin_channel": "whatsapp", "recipient": profile_key}
    )
    assert cur.params == [("SFCS-ASDF-20", "whatsapp_restaurant", profile_key)]


async def test_notify_address_forwards_a_profile_key_to_the_restaurant_hook(monkeypatch) -> None:
    """HAZARD: only W-ids are skipped before the restaurant address hook."""
    send = AsyncMock()
    monkeypatch.setattr(n.RestaurantAppWebhookAdapter, "send", send)
    profile_key = new_profile_key()
    await n.notify_address("SFCS", profile_key, {})
    assert send.await_args.args[1]["path_suffix"] == f"/{profile_key}"


async def test_sweep_seeding_sql_only_knows_two_channels(monkeypatch, patch_pg_pool) -> None:
    monkeypatch.setattr(n, "dispatch", AsyncMock())
    await n.sweep_pending()
    seed = next(q.sql for q in patch_pg_pool.all_executes if "INSERT INTO order_notification_subscription" in q.sql)
    assert "'web_page'" in seed and "'whatsapp_restaurant'" in seed
    assert "whatsapp_agg" not in seed


# --- thread handler -----------------------------------------------------------


async def test_ordelo_thread_handler_passes_agent_verbatim(fake_pool) -> None:
    """OrdeloAgent's handler does not normalise case (the restaurant one uppercases)."""
    fake_pool.register_sql("get_or_create_thread", [{"thread_id": PEER_THREAD, "was_created": True}])
    handler = ThreadHandler(fake_pool, agent="ordelo_wa")
    await handler.get_or_create_thread("447400000000")
    assert fake_pool.all_executes[-1].params == ("ordelo_wa", "447400000000")


def test_ordelo_thread_handler_defaults_to_project_rest_ref(fake_pool) -> None:
    from config import project_settings

    assert ThreadHandler(fake_pool).agent == project_settings.rest_ref
