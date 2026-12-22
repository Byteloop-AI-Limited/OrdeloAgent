"""submit → restaurant_admin/restaurant_enquiries.sql submit_restaurant_enquiry.
notify → restaurant_admin/restaurant_enquiries.sql restaurant_enquiry_recipients.
Called by watomation/routers/web_hooks.py after the frontend verifies Turnstile.
"""
import asyncio

from loguru import logger
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from .common import WebError, normalise_postcode, query
from .contact import normalise_contact


class Enquiry(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    restaurant: str = Field(min_length=1, max_length=120)
    town: str = Field(min_length=1, max_length=80)
    postcode: str = Field(min_length=5, max_length=10)
    name: str = Field(min_length=1, max_length=60)
    phone: str = Field(min_length=7, max_length=25)
    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    message: str = Field(default="", max_length=800)


async def submit(body: Enquiry, identity: str) -> str | None:
    contact = normalise_contact(body.name, body.phone)
    code = normalise_postcode(body.postcode)
    if not code:
        raise WebError("invalid_postcode", 422)
    body.postcode = code
    body.name, body.phone = contact.name, contact.phone
    rows = await query("SELECT public.submit_restaurant_enquiry(%s, %s) AS outcome",
                       (identity, Jsonb(body.model_dump())))
    outcome = rows[0]["outcome"]
    if outcome["result"] == "limited":
        raise WebError("rate_limited", 429)
    if outcome["result"] == "duplicate":
        return None
    if outcome["result"] != "saved":
        raise WebError("unavailable", 503)
    return outcome["id"]


async def notify(ref: str, body: Enquiry) -> None:
    """Best effort after commit. Never log form contents or Telegram exception bodies."""
    try:
        from config import rest_admin_bot
        recipients = await query("SELECT tcid FROM public.restaurant_enquiry_recipients()")
        if not recipients or rest_admin_bot is None:
            logger.error("Enquiry {} has no available Telegram destination", ref)
            return
        fields = {"Restaurant": body.restaurant, "Location": f"{body.town}, {body.postcode}",
                  "Contact": body.name, "Phone": "+" + body.phone, "Email": body.email,
                  "Message": body.message}
        text = "\n".join([f"🏪 New restaurant enquiry · {ref[:8]}", ""] + [
            f"{label}: {' '.join(value.split())}" for label, value in fields.items() if value
        ])
        for row in recipients:
            try:
                await asyncio.wait_for(rest_admin_bot.send_message(
                    chat_id=row["tcid"], text=text, parse_mode=None, disable_web_page_preview=True
                ), timeout=10)
            except Exception:
                logger.error("Enquiry {} Telegram send failed", ref)
    except Exception:
        logger.error("Enquiry {} Telegram lookup failed", ref)
