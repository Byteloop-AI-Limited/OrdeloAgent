"""Customer contact (name + phone) validation for web checkout and saved details (ADR 0025).

normalise_contact() is pure. It mirrors the storefront's parseContact (restaurant-frontend lib/web/contact.ts);
the backend is the authority. The phone is stored as digits-only E.164 (e.g. 447700900123), matching
customer_master.cust_phone and the profile contact (CHECK '^[1-9][0-9]{6,14}$' in ordelo_datamodels/core/
customer_master.sql and ordering/ordelo_wa_profile.sql). Errors are WebError 422 invalid_contact with per-field codes.

Callers: utils_common/web_ordering/web_checkout.py create() and watomation/routers/web_hooks.py profile_remember().
"""

import re
from dataclasses import dataclass

import phonenumbers

from .common import WebError

NAME_MAX = 60
_PHONE_CHARS = re.compile(r"[\d\s+\-().]+")
_PHONE_OUT = re.compile(r"[1-9][0-9]{6,14}")
_NAME_PUNCT = re.compile(r"[\d\s+\-().]+")
_NAME_URL = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.(com|net|org|io|co|uk)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Contact:
    name: str
    phone: str  # digits-only E.164, no '+'

    def as_rpc(self) -> dict:
        """The {"name","phone"} object the profile RPC and customer_master take."""
        return {"name": self.name, "phone": self.phone}


def _accepted(number):
    return phonenumbers.is_valid_number(number) or phonenumbers.is_possible_number(number)


def _parse(text, region):
    try:
        number = phonenumbers.parse(text, region)
    except phonenumbers.NumberParseException:
        return None
    return number if _accepted(number) else None


def _phone_digits(raw: str, region: str) -> str | None:
    text = raw.strip()
    if not text or not _PHONE_CHARS.fullmatch(text):
        return None
    digits = re.sub(r"\D", "", text)
    if text.startswith("+"):
        number = _parse("+" + digits, None)
    elif text.startswith("00"):
        number = _parse("+" + digits[2:], None)
    elif text.startswith("0"):
        number = _parse(text, region)
    else:
        number = _parse(text, region) or _parse("+" + digits, None)
    if number is None:
        return None
    out = f"{number.country_code}{number.national_number}"
    return out if _PHONE_OUT.fullmatch(out) else None


def _name(raw: str):
    """Return (name, None) or (None, error code)."""
    name = " ".join((raw or "").split())
    if not name:
        return None, "required"
    if len(name) > NAME_MAX:
        return None, "too_long"
    if _NAME_PUNCT.fullmatch(name) or _NAME_URL.search(name):
        return None, "invalid"
    return name, None


def normalise_contact(name, phone, region: str = "GB") -> Contact:
    """Validate a contact; return the stored form or raise WebError("invalid_contact", fields={...})."""
    fields = {}
    clean_name, name_error = _name(name if isinstance(name, str) else "")
    if name_error:
        fields["name"] = name_error
    raw_phone = phone if isinstance(phone, str) else ""
    digits = _phone_digits(raw_phone, region)
    if digits is None:
        fields["phone"] = "required" if not raw_phone.strip() else "invalid"
    if fields:
        raise WebError("invalid_contact", 422, fields=fields)
    return Contact(clean_name, digits)
