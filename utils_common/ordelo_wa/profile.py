"""Saved details (S1a) for every delivery checkout; a claimed chat link proves the chat (ADR 0031).

A checkout that claimed an Ordelo WhatsApp link (ordering/ordelo_wa_entry.sql ordelo_wa_entry_checkout) gets the
chat's saved address with no code (read() answers proof "link"); any other delivery checkout proves the chat
with the WhatsApp code check (proof "code"; "not_verified" until then).

SQL owns every rule (ordelo_datamodels/ordering/ordelo_wa_profile.sql):
    available()  -> ordelo_wa_profile_enabled       any live delivery checkout (no switch)
    start()      -> ordelo_wa_profile_check_start   returns the wa.me link; only the token's hash is stored
    verify()     -> ordelo_wa_profile_check_verify  the 6-digit code the peer sent to the chat
    read()       -> ordelo_wa_profile_read          every result carries "proof": "link" | "code"
    remember()   -> ordelo_wa_profile_remember      saves the checkout's validated address draft
    forget()     -> ordelo_wa_profile_forget
The peer claims the check and sends the code (restaurant-agents apps/ordelo_agg progress.py ->
ordelo_wa_profile_check_claim). Tokens and codes are never logged.
"""

import re
import secrets
from hashlib import sha256
from urllib.parse import urlencode

import psycopg

from utils_common.ordelo_wa.progress import peer_number
from utils_common.web_ordering.common import WebError, one

PREFIX = "ORDELO-ME-"
CODE = re.compile(r"[0-9]{6}")


async def _call(sql: str, params: tuple):
    try:
        row = await one(sql, params)
    except psycopg.errors.UndefinedFunction:
        raise WebError("saved_details_unavailable", 404) from None  # the SQL is not applied yet
    return row["result"] if row else None


async def available(thread_id: str, cust_id: str) -> bool:
    try:
        row = await one("SELECT public.ordelo_wa_profile_enabled(%s, %s) AS enabled", (thread_id, cust_id))
    except psycopg.errors.UndefinedFunction:
        return False
    return bool(row and row["enabled"])


async def start(thread_id: str, cust_id: str) -> str:
    if not await available(thread_id, cust_id):
        raise WebError("saved_details_unavailable", 404)
    number = await peer_number("saved_details_unavailable")
    token = secrets.token_urlsafe(32)
    ok = await _call("SELECT public.ordelo_wa_profile_check_start(%s, %s, %s) AS result",
                     (thread_id, cust_id, sha256(token.encode()).digest()))
    if not ok:
        raise WebError("saved_details_limit", 429)
    return f"https://wa.me/{number}?" + urlencode({"text": f"Use my Ordelo saved details {PREFIX}{token}"})


async def verify(thread_id: str, cust_id: str, code: str) -> dict:
    if not CODE.fullmatch(code or ""):
        return {"result": "wrong_code"}
    return await _call("SELECT public.ordelo_wa_profile_check_verify(%s, %s, %s) AS result",
                       (thread_id, cust_id, sha256(code.encode()).digest()))


async def read(thread_id: str, cust_id: str) -> dict:
    return await _call("SELECT public.ordelo_wa_profile_read(%s, %s) AS result", (thread_id, cust_id))


async def remember(thread_id: str, cust_id: str, version: int) -> dict:
    return await _call("SELECT public.ordelo_wa_profile_remember(%s, %s, %s) AS result", (thread_id, cust_id, version))


async def forget(thread_id: str, cust_id: str, version: int) -> dict:
    return await _call("SELECT public.ordelo_wa_profile_forget(%s, %s, %s) AS result", (thread_id, cust_id, version))
