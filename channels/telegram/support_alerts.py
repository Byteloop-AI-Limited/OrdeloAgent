"""Overwatch alert for a customer-support case, sent with the restaurant-admin bot (@OrdeloRestaurantBot, key "rest_admin").
    . render_alert: the plain-text message (no links, phone numbers, addresses, codes or transcript).
    . send_alerts: one message per recipient; returns (ok, failed); never raises.
    . Plain text on purpose (parse_mode=None overrides the bot's default), so customer text cannot inject markup.
    . Called by: watomation/routers/customer_support_hooks.py
    . Data comes from utils_common/ordelo_wa/support.py (ordelo_datamodels/notifications/ordelo_wa_support_case.sql)
  Classes/Functions:
    . render_alert, send_alerts
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot
from loguru import logger

from utils_common.ordelo_wa.support import SupportCase, SupportRecipient

_UK = ZoneInfo("Europe/London")
_SEND_TIMEOUT = 15

CATEGORY_WORDS = {
    "human_request": "Customer asked for a person",
    "cancellation_request": "Cancellation request",
    "missing_delivery": "Missing delivery",
    "late_delivery": "Late delivery",
    "wrong_or_missing_items": "Wrong or missing items",
    "food_quality": "Food quality",
    "address_change": "Address change",
    "refund_request": "Refund request",
    "refused_delivery": "Customer refused the delivery",
    "payment_issue": "Payment issue",
    "restaurant_unreachable": "Restaurant unreachable",
    "other": "Other",
}


def _uk_time(raised_at: str | None) -> str:
    try:
        dt = datetime.fromisoformat(str(raised_at).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("UTC"))
        return dt.astimezone(_UK).strftime("%H:%M")
    except (TypeError, ValueError):
        return "unknown"


def render_alert(case: SupportCase) -> str:
    title = (
        "⏰ Reminder: customer support request still open"
        if case.kind == "reminder"
        else "🆘 Customer support request"
    )
    if case.order_number:
        order = f"Order: {case.order_number}" + (f" · {case.restaurant}" if case.restaurant else "")
    else:
        order = "Order: none given"
    lines = [
        title,
        "",
        order,
        f"Stage: {case.stage or 'unknown'}",
        f"Category: {CATEGORY_WORDS.get(case.category, case.category)}",
    ]
    summary = scrub_summary(case.summary)
    if summary:
        lines.append(f"Customer says: {summary}")
    lines.append(f"Raised: {_uk_time(case.raised_at)} UK time")
    return "\n".join(lines)


_LINK = re.compile(r"(?i)\b(?:https?://|www\.)\S+")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_DIGITS = re.compile(r"(?:\+?\d[\d\s().-]{2,}\d)")  # phone numbers, door/gate codes, card or account numbers
_POSTCODE = re.compile(r"(?i)\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b")


def scrub_summary(summary: str | None) -> str:
    """The model-written summary can echo what the customer typed (a door code, an address, a link). The alert carries
    no links, numbers or addresses (branch review 12 Dec), so those become [removed]; the order line names the order."""
    text = " ".join((summary or "").split())
    for pattern in (_LINK, _EMAIL, _POSTCODE, _DIGITS):
        text = pattern.sub("[removed]", text)
    return text


async def send_alerts(bot: Bot | None, case: SupportCase, recipients: list[SupportRecipient] | tuple[SupportRecipient, ...]) -> tuple[int, int]:
    """One plain-text message per recipient. Returns (ok, failed); never raises."""
    if bot is None:
        logger.error("support alert: restaurant-admin bot is not configured")
        return 0, len(recipients)
    text = render_alert(case)
    ok = failed = 0
    for r in recipients:
        try:
            await asyncio.wait_for(
                bot.send_message(chat_id=r.tcid, text=text, parse_mode=None),
                timeout=_SEND_TIMEOUT,
            )
            ok += 1
        except Exception:
            failed += 1
            logger.exception(f"support alert: send failed (case {case.case_id}, recipient …{str(r.tcid)[-3:]})")
    return ok, failed
