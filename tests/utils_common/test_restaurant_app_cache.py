"""Fan-out of Ordelo's cache reset to the restaurant apps (utils_common/restaurant_app_cache.py)."""

from __future__ import annotations

import httpx
import pytest

from utils_common import restaurant_app_cache as cache


def test_refs_for_full_single_and_other_restaurants() -> None:
    assert cache.restaurant_app_refs(None) == ("ELAS", "SFCS", "BNAT")
    assert cache.restaurant_app_refs(" sfcs ") == ("SFCS",)
    assert cache.restaurant_app_refs("STRK") == ()


@pytest.mark.asyncio
async def test_each_app_is_reset_and_one_failure_does_not_stop_the_rest(monkeypatch) -> None:
    hosts = {"ELAS": "https://elas.example/", "SFCS": "https://sfcs.example", "BNAT": "https://bnat.example"}

    async def base_url(ref):
        return hosts[ref]

    monkeypatch.setattr("config.params.get_restaurant_base_url_async", base_url)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(404 if request.url.host == "bnat.example" else 200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(cache.httpx, "AsyncClient", lambda: real(transport=httpx.MockTransport(handler)))

    rows = await cache.reset_restaurant_app_caches()

    assert sorted(seen) == [
        "https://bnat.example/internal/cache/reset",
        "https://elas.example/internal/cache/reset",
        "https://sfcs.example/internal/cache/reset",
    ]
    assert {row["ref"]: row["result"] for row in rows} == {"ELAS": "ok", "SFCS": "ok", "BNAT": "failed"}


@pytest.mark.asyncio
async def test_a_missing_url_is_reported_not_raised(monkeypatch) -> None:
    async def base_url(ref):
        raise ValueError("no config")

    monkeypatch.setattr("config.params.get_restaurant_base_url_async", base_url)
    rows = await cache.reset_restaurant_app_caches("ELAS")
    assert rows == [{"ref": "ELAS", "result": "failed", "reason": "ValueError"}]
    assert await cache.reset_restaurant_app_caches("STRK") == []
