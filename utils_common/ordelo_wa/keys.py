"""
ORDELO_WA identifiers: app key, peer thread IDs and scoped profile keys (S0.1).

The peer app key is the exact literal ``ORDELO_WA`` (uppercase, underscore).
It is an app identity, never a restaurant reference: it does not fit
``restaurant_master.rest_ref varchar(4)`` and must never be passed to the
restaurant URL lookup (config.params.get_restaurant_base_url_async).

Peer thread IDs are ``ORDELO_WA-<uuid>``. Parsing splits on the FIRST hyphen
only, so the underscore survives, and the suffix must be a canonical
lowercase UUID. Bare UUIDs, legacy prefixed IDs (``SFCS-<uuid>``), other
cases and NULL agents are not peer threads.

A scoped Ordelo profile key (customer_master key for the dedicated Ordelo
profile, plan section 3a) is 'P' + 11 base32 characters: 12 characters, so it
fits varchar(12), and it is neither a phone number nor a W-id. It must never
become a message recipient; ``require_message_recipient`` is the positive
guard that only admits a WhatsApp number.

Functions:
  . format_peer_thread_id - build ORDELO_WA-<uuid>
  . parse_peer_thread_id - strict parse, raises ValueError
  . is_peer_thread_id - non-raising check
  . is_peer_namespace - broad namespace check used by legacy-path fences
  . new_profile_key / is_profile_key - scoped profile key mint/recognise
  . require_message_recipient - admit only a WhatsApp number

Database objects: none.
"""

import re
import secrets
import uuid

ORDELO_WA_APP_KEY = "ORDELO_WA"
ORDELO_WA_APP_URL_CONFIG_KEY = "ORDELO_WA_APP_URL"

_BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_PROFILE_KEY_RE = re.compile(r"P[A-Z2-7]{11}")
# Digits only (no '+'), E.164 length; recipient columns are varchar(12) today,
# which callers check separately without truncating.
_WA_NUMBER_RE = re.compile(r"[1-9][0-9]{7,14}")


def format_peer_thread_id(thread_uuid: uuid.UUID) -> str:
    """Return ``ORDELO_WA-<uuid>`` for a peer conversation thread."""
    if not isinstance(thread_uuid, uuid.UUID):
        raise TypeError("thread_uuid must be a uuid.UUID")
    return f"{ORDELO_WA_APP_KEY}-{thread_uuid}"


def parse_peer_thread_id(thread_id: str | None) -> uuid.UUID:
    """Return the UUID of an exact ``ORDELO_WA-<uuid>`` ID; raise ValueError otherwise."""
    if not isinstance(thread_id, str) or "-" not in thread_id:
        raise ValueError("not an ORDELO_WA thread id")
    prefix, suffix = thread_id.split("-", 1)
    if prefix != ORDELO_WA_APP_KEY:
        raise ValueError("not an ORDELO_WA thread id")
    try:
        parsed = uuid.UUID(suffix)
    except ValueError:
        raise ValueError("ORDELO_WA thread id has an invalid uuid suffix") from None
    if str(parsed) != suffix:
        raise ValueError("ORDELO_WA thread id uuid suffix is not canonical")
    return parsed


def is_peer_thread_id(thread_id: str | None) -> bool:
    """True only for an exact, canonical ``ORDELO_WA-<uuid>`` ID."""
    try:
        parse_peer_thread_id(thread_id)
    except ValueError:
        return False
    return True


def is_peer_namespace(thread_id: str | None) -> bool:
    """True for any ID in the ORDELO_WA namespace, canonical or not.

    Fences use this broader check: a malformed ``ordelo_wa-...`` ID is still
    refused by legacy operations and restaurant paths, never treated as theirs.
    """
    if not isinstance(thread_id, str):
        return False
    return thread_id.strip().partition("-")[0].upper() == ORDELO_WA_APP_KEY


def new_profile_key() -> str:
    """Mint a scoped Ordelo profile key: 'P' + 11 base32 characters."""
    return "P" + "".join(secrets.choice(_BASE32_ALPHABET) for _ in range(11))


def is_profile_key(value: str | None) -> bool:
    """True for a scoped Ordelo profile key."""
    return isinstance(value, str) and _PROFILE_KEY_RE.fullmatch(value) is not None


def require_message_recipient(value: str | None) -> str:
    """Return ``value`` only if it is a WhatsApp number; raise ValueError otherwise.

    Positive guard: anything that is not a plain digit string (a W-id, a
    scoped profile key, a thread ID, blank) is refused, so a profile key can
    never become a recipient.
    """
    if not isinstance(value, str) or _WA_NUMBER_RE.fullmatch(value) is None:
        raise ValueError("not a WhatsApp message recipient")
    return value
