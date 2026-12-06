"""S0.1 contract: strict ORDELO_WA_APP_URL lookup (dead/missing peer config).

Key Functions:
  - test_reads_only_the_peer_key_and_caches_for_bounded_ttl
  - test_missing_or_invalid_config_raises_and_is_not_cached
  - test_reset_forces_a_fresh_read
"""

from __future__ import annotations

import pytest

from tests.fixtures.fake_supabase import FakeSupabaseClient, FakeSupabaseResponse
from utils_common.ordelo_wa import app_url


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _reset():
    app_url.reset_ordelo_wa_app_url_cache()
    yield
    app_url.reset_ordelo_wa_app_url_cache()


def client_with(value) -> FakeSupabaseClient:
    client = FakeSupabaseClient()
    data = [] if value is None else [{"config_value": value}]
    client.register(table="ordelo_config", verb="select", response=FakeSupabaseResponse(data=data))
    return client


def selects(client) -> list:
    return [c for c in client.calls if c.table == "ordelo_config" and c.verb == "select"]


async def test_reads_only_the_peer_key_and_caches_for_bounded_ttl() -> None:
    client, clock = client_with("https://ordelo-wa.example.com/"), Clock()

    assert await app_url.get_ordelo_wa_app_url_async(client=client, clock=clock) == "https://ordelo-wa.example.com"
    clock.now += app_url.ORDELO_WA_APP_URL_TTL_SECS - 1
    assert await app_url.get_ordelo_wa_app_url_async(client=client, clock=clock) == "https://ordelo-wa.example.com"
    assert len(selects(client)) == 1
    assert selects(client)[0].filters["eq:config_key"] == "ORDELO_WA_APP_URL"

    clock.now += 2
    await app_url.get_ordelo_wa_app_url_async(client=client, clock=clock)
    assert len(selects(client)) == 2


@pytest.mark.parametrize(
    "value",
    [
        None,  # row absent
        "",
        "   ",
        "http://ordelo-wa.example.com",
        "ordelo-wa.example.com",
        "https://",
        "https://user:pw@ordelo-wa.example.com",
        "https://ordelo-wa.example.com?next=x",
        "https://ordelo-wa.example.com#frag",
        "javascript:alert(1)",
    ],
)
async def test_missing_or_invalid_config_raises_and_is_not_cached(value) -> None:
    client, clock = client_with(value), Clock()
    with pytest.raises(ValueError):
        await app_url.get_ordelo_wa_app_url_async(client=client, clock=clock)
    with pytest.raises(ValueError):
        await app_url.get_ordelo_wa_app_url_async(client=client, clock=clock)
    assert len(selects(client)) == 2  # failures are never cached
    assert app_url.reset_ordelo_wa_app_url_cache() == 0


async def test_reset_forces_a_fresh_read() -> None:
    client, clock = client_with("https://ordelo-wa.example.com"), Clock()
    await app_url.get_ordelo_wa_app_url_async(client=client, clock=clock)
    assert app_url.reset_ordelo_wa_app_url_cache() == 1
    await app_url.get_ordelo_wa_app_url_async(client=client, clock=clock)
    assert len(selects(client)) == 2
