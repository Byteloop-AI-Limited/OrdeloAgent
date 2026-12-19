"""Goldens for the rider job offer (ordelo/rider_messaging/offers.py).

An offer goes to several riders before one accepts, so it never carries the customer name (ADR 0025 D14). It shows the
delivery postcode and the street address; an old payload (no customer_postcode) gets a neutral label."""

from unittest.mock import AsyncMock, MagicMock

from ordelo.rider_messaging import job_offer
from ordelo.rider_messaging.telegram import offer_html
from ordelo.rider_messaging.whatsapp import WhatsAppRiderMessenger
from .test_offer_reminders import ROW

NAME = "Test Customer"
NEW = {**ROW, "customer_postcode": "BR6 7AB"}


def body(label, address="1 Test Street"):
    return f'''
    Pickup time - *7:30 PM*

Pickup location - *Strk Kitchen*
40b The Walnuts

Drop off location - *{label}*
{address}

Order number - *STRK-TEST-101500*

Vehicle type - *bicycle*
    '''


def test_old_payload_gets_a_neutral_label_never_the_name():
    offer = job_offer(ROW)  # ROW still carries customer_name, as the database payload did before stage 3
    assert offer.header == '1.5 miles, £5, @7:30 PM'
    assert offer.text == body("Drop off")
    assert NAME not in offer.text


def test_new_payload_shows_the_postcode_and_the_street_address_but_not_the_name():
    offer = job_offer(NEW)
    assert offer.text == body("BR6 7AB")
    assert NAME not in offer.text


def test_a_null_or_blank_postcode_falls_back_to_the_neutral_label():
    assert job_offer({**ROW, "customer_postcode": None}).text == body("Drop off")
    assert job_offer({**ROW, "customer_postcode": "  "}).text == body("Drop off")


def test_the_postcode_is_not_printed_twice_when_the_address_already_ends_with_it():
    for address in ("1 Test Street, Orpington BR6 7AB", "1 Test Street, Orpington, br67ab", "1 Test Street, Orpington BR6  7AB"):
        offer = job_offer({**NEW, "customer_address": address})
        assert offer.text == body("BR6 7AB", "1 Test Street, Orpington"), address
        assert offer.text.upper().replace(" ", "").count("BR67AB") == 1


def test_an_address_that_is_only_the_postcode_leaves_no_blank_address_line():
    offer = job_offer({**NEW, "customer_address": "BR6 7AB"})
    assert "Drop off location - *BR6 7AB*\n\nOrder number" in offer.text


def test_a_postcode_in_the_middle_of_the_address_is_left_alone():
    offer = job_offer({**NEW, "customer_address": "BR6 7AB Annex, 1 Test Street"})
    assert offer.text == body("BR6 7AB", "BR6 7AB Annex, 1 Test Street")


def test_reminder_and_first_offer_render_the_same_drop_off_on_telegram():
    offer = job_offer(NEW)
    for notice in (None, "⏰ Still open · reminder 2 of 7"):
        html = offer_html(offer, notice)
        assert "Drop off location - <b>BR6 7AB</b>\n1 Test Street" in html
        assert NAME not in html
        assert (notice is None) == (not html.startswith("<i>"))
    old = offer_html(job_offer(ROW), "⏰ Still open · reminder 2 of 7")
    assert "Drop off location - <b>Drop off</b>\n1 Test Street" in old and NAME not in old


async def test_whatsapp_offer_text_has_the_postcode_and_no_name_for_first_offer_and_reminder():
    wa = MagicMock()
    wa.send_message = AsyncMock(return_value=MagicMock(id="wamid.SENT"))
    for row, label in ((NEW, "BR6 7AB"), (ROW, "Drop off")):
        await WhatsAppRiderMessenger(wa, "447700900001").offer_job(job_offer(row, 41))
        text = wa.send_message.await_args.kwargs["text"]
        assert f"Drop off location - *{label}*\n1 Test Street" in text and NAME not in text
