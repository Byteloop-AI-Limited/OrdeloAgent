"""Rebuild food_order.notes after the customer updates delivery instructions (WhatsApp support phase 4).

Web checkout writes notes = kitchen note, "Delivery instructions: <text>", map-pin note, joined by newlines
(web_checkout.py, create order). rebuild_notes writes the same shape from the parts, never by parsing existing notes, so
repeated revisions replace the instruction and never stack. The rider card shows notes minus the kitchen note, capped at
300 characters (ordelo/rider_messaging/job_card.rider_note); when it would not fit, only the instruction is cut (with "…").

Database objects (none; rider_instruction_claim supplies the parts, rider_instruction_apply stores the result)
(end of database objects)
  Classes/Functions:
    . rebuild_notes - kitchen note + instruction + pin line, instruction cut to fit the rider card
Called by: watomation/routers/customer_support_hooks.py
"""

from __future__ import annotations

from ordelo.rider_messaging.job_card import RIDER_NOTE_LIMIT
from utils_common.web_ordering.web_checkout import pin_note

INSTRUCTION_PREFIX = "Delivery instructions: "
UPDATE_PREFIX = "Update from customer: "  # under the checkout's own instructions
_MARKUP = str.maketrans("", "", "*_~`")


def _clean(text: str) -> str:
    """One line, no markup characters: the way the rider card shows it, so the budget below is exact."""
    return " ".join(text.translate(_MARKUP).split())


def rebuild_notes(kitchen_note: str | None, instruction: str, address: dict | None) -> str:
    """kitchen note, the checkout's own address instructions (kept: e.g. the flat number), the latest chat
    instruction, pin line. Only the chat instruction is cut to fit the rider card."""
    pin = pin_note(address)
    checkout = _clean(str((address or {}).get("instructions") or ""))
    checkout_line = f"{INSTRUCTION_PREFIX}{checkout}" if checkout else None
    prefix = UPDATE_PREFIX if checkout_line else INSTRUCTION_PREFIX
    text = _clean(instruction or "")
    budget = RIDER_NOTE_LIMIT - len(prefix) - (len(pin) + 1 if pin else 0) - (len(checkout_line) + 1 if checkout_line else 0)
    if len(text) > budget:
        text = text[: max(budget - 1, 1)].rstrip() + "…"
    parts = [kitchen_note, checkout_line, f"{prefix}{text}" if text else None, pin]
    return "\n".join(filter(None, parts))
