"""S6 postcode hints: the postcode a customer sent or pinned in the Ordelo chat, for the storefront's postcode box.

SQL owns the rules (ordelo_datamodels/ordering/ordelo_wa_hint.sql):
    read() -> ordelo_wa_hint_read    the postcode for a live 2-hour hint, else None
The peer creates hints (restaurant-agents apps/ordelo_agg inbound.py -> ordelo_wa_hint_create). The token and the
postcode are never logged.
"""

import re
from hashlib import sha256

import psycopg

from utils_common.web_ordering.common import one

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


async def read(token: str) -> str | None:
    if not TOKEN.fullmatch(token or ""):
        return None
    try:
        row = await one("SELECT public.ordelo_wa_hint_read(%s) AS postcode", (sha256(token.encode()).digest(),))
    except psycopg.errors.UndefinedFunction:
        return None  # the SQL is not applied yet
    return row["postcode"] if row else None
