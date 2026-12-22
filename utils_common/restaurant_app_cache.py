"""
Reset the operational caches of the restaurant apps (ELAS, SFCS, BNAT) from Ordelo's own reset endpoint.
  . Why: the restaurant apps cache ordelo_config values for an hour (for example RESTAURANT_MENU_APP_URL, which they put in
    the menu link). `SELECT * FROM ordelo_post('ORDELO_APP_URL', '/internal/cache/reset')` reaches only this backend, so the
    apps kept sending the old menu host after the stack switch (found 21 Dec 2026).
  . What: POST `<REF>_APP_URL>/internal/cache/reset` (scope all) to each app. Best effort: one failing app is reported in the
    result and never raises, and an app without the route (legacy elai) shows as failed.
  . Called by: watomation/fapp_ordelo_agent.py `reset_restaurant_base_url_cache_endpoint` (POST /internal/cache/reset).
  Functions:
    . restaurant_app_refs, reset_restaurant_app_caches
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from loguru import logger

RESTAURANT_APP_REFS = ("ELAS", "SFCS", "BNAT")
RESET_PATH = "/internal/cache/reset"
TIMEOUT_SECONDS = 5.0


def restaurant_app_refs(rest_ref: str | None) -> tuple[str, ...]:
    """Every restaurant app for a full reset; just that app for a known rest_ref; none for any other restaurant."""
    if rest_ref is None:
        return RESTAURANT_APP_REFS
    ref = rest_ref.strip().upper()
    return (ref,) if ref in RESTAURANT_APP_REFS else ()


async def _reset_one(client: httpx.AsyncClient, ref: str) -> dict[str, Any]:
    from config.params import get_restaurant_base_url_async

    try:
        base = (await get_restaurant_base_url_async(ref)).rstrip("/")
        response = await client.post(base + RESET_PATH, timeout=TIMEOUT_SECONDS, follow_redirects=False)
        ok = 200 <= response.status_code < 300
        return {"ref": ref, "host": base, "http_status": response.status_code, "result": "ok" if ok else "failed"}
    except Exception as exc:  # noqa: BLE001 - best effort: report, never raise
        logger.warning(f"restaurant app cache reset failed for {ref}: {type(exc).__name__}")
        return {"ref": ref, "result": "failed", "reason": type(exc).__name__}


async def reset_restaurant_app_caches(rest_ref: str | None = None) -> list[dict[str, Any]]:
    """Reset the cache of each restaurant app concurrently and return one result row per app."""
    refs = restaurant_app_refs(rest_ref)
    if not refs:
        return []
    async with httpx.AsyncClient() as client:
        return list(await asyncio.gather(*(_reset_one(client, ref) for ref in refs)))
