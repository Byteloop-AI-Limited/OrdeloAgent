"""Pure Telegram offer rendering, shared with the real rider messenger.

Definition checks: definition.py. Keyboard callbacks: channels.telegram.callbacks.SimOfferTap.
See docs/telegram-surveys.md ("Simulated offers"); no transport or database access here.
"""

from datetime import datetime, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from channels.telegram.callbacks import SimOfferTap
from channels.telegram.keyboards import rider_offer_kb
from ordelo.rider_messaging.offers import job_offer
from ordelo.rider_messaging.telegram import closed_html, offer_html


def offer_row(sim: dict, sent_at: datetime) -> dict:
    if sent_at.tzinfo is None or sent_at.utcoffset() is None:
        raise ValueError("sent_at must be timezone-aware")
    return {
        "pickup_time": sent_at + timedelta(minutes=sim["pickup_in_minutes"]),
        "distance": sim["distance_miles"], "rider_payout": sim["payout"],
        "rest_name": sim["restaurant"]["name"], "rest_address": sim["restaurant"]["address"],
        "customer_name": sim["dropoff"]["name"], "customer_address": sim["dropoff"]["address"],
        "order_number": sim["order_number"], "vehicle_type": sim["vehicle_type"],
    }


def sim_job_offer(sim: dict, sent_at: datetime):
    return job_offer(offer_row(sim, sent_at), 0)


def card_html(sim: dict, sent_at: datetime, notice: str | None = None) -> str:
    return offer_html(sim_job_offer(sim, sent_at), notice)


def closed_card_html(sim: dict, sent_at: datetime, reason: str) -> str:
    offer = sim_job_offer(sim, sent_at)
    return closed_html(reason, offer.order_number, offer.header)


def sim_offer_kb(survey_id: int) -> InlineKeyboardMarkup:
    real = rider_offer_kb(survey_id)
    actions = iter(("a", "d"))
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=button.text, callback_data=SimOfferTap(survey_id=survey_id, a=next(actions)).pack())
         for button in row] for row in real.inline_keyboard
    ])
