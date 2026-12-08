"""Guest saved-address return RPCs in ordelo_datamodels/ordering/ordelo_wa_profile_return.sql.

Browser side (this module, called by watomation/routers/peer_profile_hooks.py under the ORDELO_WEB_KEY check), each
run as the scoped ordelo_wa_return_browser_role on the async pool:
  start    -> ordelo_wa_return_start
  verify   -> ordelo_wa_return_verify (the typed code is hashed as plain sha256 lowercase hex)
  confirm  -> ordelo_wa_return_confirm
  checkout -> ordelo_wa_return_checkout

Peer side (not in this repo): restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/profile_return.py calls
ordelo_wa_return_issue and ordelo_wa_return_challenge_claim directly with its service-role REST client. It generates
the continuation token and the 6-digit code itself and sends only their sha256 hex digests.
"""

import hashlib
import secrets
from urllib.parse import urlencode

from config.pg_setting import pg_settings
from psycopg.types.json import Jsonb
from utils_common.ordelo_wa.progress import peer_number
from utils_common.web_ordering.common import normalise_postcode


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def _call(statement: str, params: tuple):
    pool = await pg_settings.get_pool()
    async with pool.connection(timeout=3) as connection, connection.transaction():
        await connection.execute("SET LOCAL ROLE ordelo_wa_return_browser_role")
        await connection.execute("SET LOCAL statement_timeout = '3s'")
        await connection.execute("SET LOCAL lock_timeout = '2s'")
        cursor = await connection.execute(statement, params)
        row = await cursor.fetchone()
        return row[0] if row else None


async def start(continuation: str, browser_nonce: str) -> dict:
    number = await peer_number("saved_details_unavailable")
    token = secrets.token_urlsafe(32)
    challenge = await _call(
        "SELECT public.ordelo_wa_return_start(%s, %s, %s)",
        (_digest(continuation), _digest(browser_nonce), _digest(token)),
    )
    if not challenge:
        return {"result": "expired"}
    prefill = urlencode({"text": f"Review my Ordelo saved delivery details ORDELO-RETURN-{token}"})
    return {"result": "started", "challenge_id": str(challenge), "whatsapp_url": f"https://wa.me/{number}?{prefill}"}


async def verify(challenge_id, browser_nonce: str, code: str, postcode: str) -> dict:
    exact = normalise_postcode(postcode)
    if not exact:
        return {"result": "invalid"}
    return await _call(
        "SELECT public.ordelo_wa_return_verify(%s, %s, %s, %s)",
        (challenge_id, _digest(browser_nonce), _digest(code), exact),
    )


async def confirm(challenge_id, browser_nonce: str, version: int) -> dict:
    return await _call(
        "SELECT public.ordelo_wa_return_confirm(%s, %s, %s)",
        (challenge_id, _digest(browser_nonce), version),
    )


async def checkout(challenge_id, browser_nonce: str, thread_id: str, cust_id: str, *, snapshot=None) -> dict:
    return await _call(
        "SELECT public.ordelo_wa_return_checkout(%s, %s, %s, %s, %s)",
        (challenge_id, _digest(browser_nonce), thread_id, cust_id, Jsonb(snapshot) if snapshot else None),
    )
