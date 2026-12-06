"""
Strict ORDELO_WA peer base URL lookup (S0.1, unwired).

Reads ONLY ordelo_config.config_key = 'ORDELO_WA_APP_URL'. Unlike
config.params.get_restaurant_base_url_async (restaurant tenants, alias map,
one-hour cache) this resolver:
  . never falls back to env, the legacy app_url table, ORDELO_APP_URL or a
    restaurant key
  . rejects a blank, absent, non-HTTPS, credentialed, query/fragment-bearing
    or host-less value (ValueError), and does not cache failures
  . caches a valid value for a bounded TTL (default 5 minutes) with an
    explicit reset for cutover

Functions:
  . get_ordelo_wa_app_url_async - strict lookup
  . reset_ordelo_wa_app_url_cache - drop the cached value

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
  . ordelo_config (table, ordelo_datamodels/core/ordelo_config.sql): reads, named in code (passed to a query helper)
(end of database objects)
"""

import asyncio
import time
from typing import Callable
from urllib.parse import urlsplit

from utils_common.ordelo_wa.keys import ORDELO_WA_APP_URL_CONFIG_KEY

ORDELO_WA_APP_URL_TTL_SECS = 5 * 60
_CACHE: tuple[str, float] | None = None


def _validate(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{ORDELO_WA_APP_URL_CONFIG_KEY} is blank")
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"{ORDELO_WA_APP_URL_CONFIG_KEY} is not a plain https base URL")
    return value


async def get_ordelo_wa_app_url_async(
    *, client=None, clock: Callable[[], float] = time.monotonic
) -> str:
    """Return the validated peer base URL; raise ValueError if absent or invalid."""
    global _CACHE
    now = clock()
    if _CACHE is not None and _CACHE[1] > now:
        return _CACHE[0]
    _CACHE = None

    if client is None:
        from config import client_ordelo as client

    resp = await asyncio.to_thread(
        lambda: client.table("ordelo_config")
        .select("config_value")
        .eq("config_key", ORDELO_WA_APP_URL_CONFIG_KEY)
        .limit(1)
        .execute()
    )
    data = getattr(resp, "data", None)
    if not data:
        raise ValueError(f"No config found for {ORDELO_WA_APP_URL_CONFIG_KEY} in ordelo_config")
    value = _validate(data[0].get("config_value"))
    _CACHE = (value, now + ORDELO_WA_APP_URL_TTL_SECS)
    return value


def reset_ordelo_wa_app_url_cache() -> int:
    """Drop the cached peer URL; returns 1 if an entry was removed."""
    global _CACHE
    existed = _CACHE is not None
    _CACHE = None
    return int(existed)
