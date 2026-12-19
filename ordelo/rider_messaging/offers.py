"""
The job offer a rider sees, built from one offer row (the bulk_dispatch item of delivery_dispatch_whook_statement() in
ordelo_datamodels/dispatch/delivery_dispatch.sql, or the 'offer' object of rider_offer_reminder_snapshot() in
ordelo_datamodels/dispatch/rider_offer_alert.sql; same keys, same JSON types).
    . job_offer(row, dispatch_id=None) -> JobOffer: header "<distance> miles, £<payout>, @<pickup>" and the WhatsApp-style
      body. An offer goes to several riders before one accepts, so it never shows the customer name (ADR 0025 D14):
      "Drop off location - *<customer_postcode>*" plus the street address, or a neutral "*Drop off*" label for an old payload
      (or a null postcode). Name and phone reach only the assigned rider, through Contact Customer. The postcode is not
      printed twice when the address already ends with it. Golden tests: tests/ordelo/test_rider_offers_golden.py.
  Classes/Functions:
    . job_offer
"""

from __future__ import annotations

from typing import Any, Mapping

from loguru import logger

from utils_common.tz_utils import fmt_uk_time

from .models import JobOffer


async def offer_header(dispatch_id: int) -> str | None:
    """Best-effort header from the existing reminder snapshot RPC."""
    try:
        from ordelo.offer_reminders import SupabaseOfferReminderStore

        snap = await SupabaseOfferReminderStore().snapshot(dispatch_id)
        return job_offer(snap.offer, dispatch_id).header if snap.offer is not None else None
    except Exception:
        logger.exception(f"offer {dispatch_id}: header lookup failed")
        return None


NEUTRAL_DROP_OFF = "Drop off"


def _drop_off(row: Mapping[str, Any]) -> tuple[str, str]:
    """(label, address line) for the Drop off block. Reads customer_postcode and customer_address only, never the name."""
    postcode = " ".join(str(row.get("customer_postcode") or "").split())
    address = str(row.get("customer_address") or "").strip()
    if not postcode:
        return NEUTRAL_DROP_OFF, address
    squashed = lambda t: "".join(t.split()).upper()  # noqa: E731
    if squashed(address).endswith(squashed(postcode)):
        # Cut the postcode off the end of the address (the label carries it); spacing in the address may differ.
        kept, tail = address, ""
        while kept and squashed(tail) != squashed(postcode):
            kept, tail = kept[:-1], kept[-1] + tail
        address = kept.rstrip(" ,")
    return postcode, address


def job_offer(row: Mapping[str, Any], dispatch_id: int | None = None) -> JobOffer:
    pickup_time = fmt_uk_time(row["pickup_time"])
    header_text = f"{row['distance']} miles, £{row['rider_payout']}, @{pickup_time}"
    drop_label, drop_address = _drop_off(row)
    drop_lines = f"Drop off location - *{drop_label}*" + (f"\n{drop_address}" if drop_address else "")
    wa_text = f"""
    Pickup time - *{pickup_time}*

Pickup location - *{row["rest_name"]}*
{row["rest_address"]}

{drop_lines}

Order number - *{row["order_number"]}*

Vehicle type - *{row["vehicle_type"]}*
    """
    return JobOffer(
        dispatch_id=dispatch_id if dispatch_id is not None else int(row["dispatch_id"]),
        order_number=row["order_number"],
        header=header_text,
        text=wa_text,
    )
