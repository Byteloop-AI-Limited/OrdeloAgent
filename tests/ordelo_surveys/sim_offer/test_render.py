from datetime import datetime, timezone

from channels.telegram.callbacks import SimOfferTap
from ordelo.rider_messaging.offers import job_offer
from ordelo.rider_messaging.telegram import offer_html
from ordelo_surveys.sim_offer.render import card_html, closed_card_html, offer_row, sim_job_offer, sim_offer_kb


def test_render_matches_real():
    sim = {"order_number": "BNAT-AB12-07", "restaurant": {"name": "A&B", "address": "a"},
           "dropoff": {"name": "C", "address": "b"}, "distance_miles": "0.45", "payout": "7.25",
           "pickup_in_minutes": 25, "vehicle_type": "car"}
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    assert card_html(sim, now, "notice") == offer_html(job_offer(offer_row(sim, now), 0), "notice")
    assert sim_job_offer(sim, now).header in closed_card_html(sim, now, "taken")
    buttons = [b for row in sim_offer_kb(42).inline_keyboard for b in row]
    assert [SimOfferTap.unpack(b.callback_data).a for b in buttons] == ["a", "d"]
