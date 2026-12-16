"""
String configuration stored in the ``ordelo_config`` table.

Values are cached for 60 seconds. Missing values and failed lookups return None.

Functions:
  . config_str - async read of a single ordelo_config string value (None when unset)
  . reset_feature_flag_cache - clear the cache (tests, ops)

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . ordelo_config (table, ordelo_datamodels/core/ordelo_config.sql): reads, named in code (passed to a query helper)
(end of database objects)
"""

import asyncio
import time

from loguru import logger

from config.pg_setting import client_ordelo

_STR_CACHE_TTL_SECS = 60
# RESTAURANT_MENU_APP_URL is the storefront and web Stripe return-link base.
# When absent, payment-service defaults apply.
_STR_CACHE: dict[str, tuple[str | None, float]] = {}


def _read_str(key: str) -> str | None:
    response = (
        client_ordelo.table("ordelo_config")
        .select("config_value")
        .eq("config_key", key)
        .execute()
    )
    rows = response.data or []
    value = str(rows[0].get("config_value") or "").strip() if rows else ""
    return value or None


async def config_str(key: str) -> str | None:
    """A single ``ordelo_config`` value (cached 60 s). Missing/blank/failed lookup -> None."""
    cached = _STR_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[1] < _STR_CACHE_TTL_SECS:
        return cached[0]
    try:
        value = await asyncio.to_thread(_read_str, key)
    except Exception as err:  # noqa: BLE001 - a failed lookup means "not set"
        logger.warning(f"config {key}: lookup failed, treating as unset: {err}")
        value = None
    _STR_CACHE[key] = (value, now)
    return value


def reset_feature_flag_cache(key: str | None = None) -> int:
    """Clear one cached string, or all of them. Return how many were cleared."""
    if key is None:
        count = len(_STR_CACHE)
        _STR_CACHE.clear()
        return count
    return int(_STR_CACHE.pop(key, None) is not None)
