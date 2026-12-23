"""Validate survey-backed simulated offer definitions; see docs/telegram-surveys.md ("Simulated offers").

The fixed question is consumed by t_survey_respond via ordelo_surveys.storage.
Rendering lives in render.py. No database or bot access occurs here.
"""

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re

OFFER_MESSAGE = {"id": "offer", "text": "(rendered at send time)", "options": [
    {"key": "accept", "label": "Accept"}, {"key": "decline", "label": "Decline"},
]}


def with_offer_message(data: dict) -> dict:
    result = deepcopy(data)
    messages = [m for m in (result.get("messages") or []) if not isinstance(m, dict) or m.get("id") != "offer"]
    result["messages"] = [*messages, deepcopy(OFFER_MESSAGE)]
    return result


def validate_sim_offer(data: dict) -> list[str]:
    sim = data.get("sim_offer")
    if not isinstance(sim, dict):
        return ["sim_offer must be an object"]
    errors = []
    if not isinstance(sim.get("order_number"), str) or not re.fullmatch(r"[A-Z]{2,5}-[A-Z0-9]{4}-\d{2}", sim["order_number"]):
        errors.append("order_number must match ^[A-Z]{2,5}-[A-Z0-9]{4}-\\d{2}$")
    offsets = sim.get("reminder_offsets_secs")
    valid_offsets = (isinstance(offsets, list) and 1 <= len(offsets) <= 10
                     and all(type(x) is int and x > 0 for x in offsets)
                     and all(a < b for a, b in zip(offsets, offsets[1:])))
    if not valid_offsets:
        errors.append("reminder_offsets_secs must contain 1-10 strictly ascending positive integers")
    close = sim.get("close_after_secs")
    if type(close) is not int or not valid_offsets or close <= offsets[-1]:
        errors.append("close_after_secs must be greater than the last reminder")
    flip = sim.get("accept_flip_secs")
    if type(flip) is not int or flip <= 0:
        errors.append("accept_flip_secs must be a positive integer")
    for key in ("payout", "distance_miles"):
        try:
            value = Decimal(str(sim.get(key)))
            if not value.is_finite() or value < 0:
                raise InvalidOperation
        except (InvalidOperation, ValueError):
            errors.append(f"{key} must be a non-negative decimal")
    pickup = sim.get("pickup_in_minutes")
    if type(pickup) is not int or not 1 <= pickup <= 180:
        errors.append("pickup_in_minutes must be between 1 and 180")
    for key in ("restaurant", "dropoff"):
        item = sim.get(key)
        for field in ("name", "address"):
            if not isinstance(item, dict) or not isinstance(item.get(field), str) or not item[field].strip():
                errors.append(f"{key}.{field} must not be blank")
    if not isinstance(sim.get("vehicle_type"), str) or not sim["vehicle_type"].strip():
        errors.append("vehicle_type must not be blank")
    return errors
