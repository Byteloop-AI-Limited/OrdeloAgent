"""ordelo/rider_messaging: the RiderMessenger interface, both adapters and the channel choice (D43-D45, D49).

WhatsApp: the adapter must make exactly the pywa calls the agent and hooks make today (byte-identical text, same payload
JSON for offers, verbatim missed-offer text), so phase R3 can switch callers without changing a WhatsApp message.
Telegram: rendering (WhatsApp-style -> HTML), reply threading in the same chat only, reactions, offers with ro1 callbacks,
and offer_closed editing in place with the buttons removed and no new message.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import EditMessageText, SendContact, SendLocation, SendMessage, SendVenue, SetMessageReaction
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup

from channels.telegram.callbacks import RiderOffer, fits_callback_limit
from ordelo.rider_messaging import (
    ContactCard,
    DispatchChannel,
    JobOffer,
    LinkButton,
    Place,
    RiderMessenger,
    messenger_for,
    parse_tg_ref,
    tg_ref,
    use_messenger,
)
from ordelo.rider_messaging.job_card import JobCardDetails, JobCardView, job_card_view
from ordelo.rider_messaging.fake import RecordingRiderMessenger
from ordelo.rider_messaging.formatting import TELEGRAM_TEXT_LIMIT, wa_to_html
from ordelo.rider_messaging.telegram import CLOSED_TEXT, TelegramRiderMessenger, closed_html, offer_html
from ordelo.rider_messaging.whatsapp import WhatsAppRiderMessenger, missed_offer_text
from tests.channels.telegram.conftest import RecordingSession

PHONE = "447700900501"
OFFER = JobOffer(dispatch_id=84217, order_number="ELAS-CEKT-22", header="2.1 miles, £4.50, @12:30",
                 text="\n    Pickup time - *12:30*\n\nOrder number - *ELAS-CEKT-22*\n    ")


@pytest.fixture
def recording_bot():
    session = RecordingSession()
    return Bot(token="654321:TEST-rider", session=session), session


@pytest.mark.parametrize("reason", list(CLOSED_TEXT))
def test_closed_html_preserves_text_and_escapes_header(reason):
    original = CLOSED_TEXT[reason].format(order="X&amp;1")
    assert closed_html(reason, "X&1") == original
    first, sep, rest = original.partition("\n")
    assert closed_html(reason, "X&1", "2 < 3 & more") == (
        first + "\n2 &lt; 3 &amp; more" + (sep + rest if sep else "")
    )
    assert "<b></b>" not in closed_html(reason, "", None)


def test_offer_html_unchanged():
    expected = "<b>2.1 miles, £4.50, @12:30</b>\nPickup time - <b>12:30</b>\n\nOrder number - <b>ELAS-CEKT-22</b>"
    assert offer_html(OFFER) == expected
    assert offer_html(OFFER, "a & b") == "<i>a &amp; b</i>\n" + expected


# ---- refs ----------------------------------------------------------------------------------------------------------
def test_tg_refs_round_trip_and_reject_others():
    assert parse_tg_ref(tg_ref(-100123, 42)) == (-100123, 42)
    for other in (None, "", "wamid.HBgM", "tg:abc:1", "tg:12"):
        assert parse_tg_ref(other) is None


# ---- WhatsApp: same pywa calls as today ----------------------------------------------------------------------------
@pytest.fixture
def wa():
    client = MagicMock()
    for name in ("send_message", "send_location", "request_location", "send_contact", "send_reaction"):
        setattr(client, name, AsyncMock(return_value=MagicMock(id="wamid.SENT")))
    return client


async def test_wa_say_passes_text_through_and_returns_the_wamid(wa):
    m = WhatsAppRiderMessenger(wa, PHONE)
    ref = await m.say("Heads up *Sam*", reply_to="wamid.PREV")
    assert ref == "wamid.SENT"
    wa.send_message.assert_awaited_once_with(to=PHONE, text="Heads up *Sam*", reply_to_message_id="wamid.PREV")


async def test_wa_say_with_header_and_link_matches_the_live_tracking_call(wa):
    from pywa.types import ButtonUrl

    await WhatsAppRiderMessenger(wa, PHONE).say(
        "Please turn on the live tracking by clicking the link below.", header="Enable Live Tracking",
        reply_to="wamid.R", link=LinkButton("Start live tracking", "https://x/y"))
    wa.send_message.assert_awaited_once_with(
        to=PHONE, text="Please turn on the live tracking by clicking the link below.", reply_to_message_id="wamid.R",
        header="Enable Live Tracking", buttons=ButtonUrl(title="Start live tracking", url="https://x/y"))


async def test_wa_ignores_a_telegram_reply_target(wa):
    await WhatsAppRiderMessenger(wa, PHONE).say("x", reply_to=tg_ref(1, 2))
    assert wa.send_message.await_args.kwargs["reply_to_message_id"] is None


async def test_wa_place_contact_location_request_and_reaction(wa):
    m = WhatsAppRiderMessenger(wa, PHONE)
    await m.send_place(Place(51.07, -1.79, " ", "1 High St"), reply_to="wamid.R")
    wa.send_location.assert_awaited_once_with(to=PHONE, latitude=51.07, longitude=-1.79, name=" ", address="1 High St",
                                              reply_to_message_id="wamid.R")
    await m.request_location("Please share your current location.")
    wa.request_location.assert_awaited_once_with(to=PHONE, text="Please share your current location.")
    await m.send_contact(ContactCard("ELAS-CEKT-22", "447700900777"))
    contact = wa.send_contact.await_args.kwargs["contact"]
    assert contact.name.formatted_name == "ELAS-CEKT-22" and contact.phones[0].wa_id == "447700900777"
    assert contact.phones[0].phone == "+447700900777"                      # the number to dial; wa_id stays for a WhatsApp number
    assert contact.phones[0].type == "MOBILE"
    # A web-checkout phone is just a number: the WhatsApp contact object carries no wa_id.
    await m.send_contact(ContactCard("Ada · ELAS-1", "447700900123", phone_source="checkout"))
    web = wa.send_contact.await_args.kwargs["contact"].phones[0]
    assert web.phone == "+447700900123" and web.wa_id is None and web.type == "MOBILE"
    await m.mark("wamid.CODE", ok=False)
    wa.send_reaction.assert_awaited_once_with(to=PHONE, emoji="❌", message_id="wamid.CODE")


async def test_wa_offer_has_todays_payloads(wa):
    await WhatsAppRiderMessenger(wa, PHONE).offer_job(OFFER)
    kw = wa.send_message.await_args.kwargs
    assert (kw["to"], kw["header"], kw["text"], kw["footer"]) == (PHONE, OFFER.header, OFFER.text, "♾️ Byteloop AI")
    accept, decline = (json.loads(b.callback_data) for b in kw["buttons"])
    assert [b.title for b in kw["buttons"]] == ["Accept", "Decline"]
    assert accept == {"command": "/dispatchResponse", "order_number": "ELAS-CEKT-22", "dispatch_id": 84217,
                      "status": "accepted", "rider_id": PHONE}
    assert decline["status"] == "declined"


async def test_wa_offer_closed_sends_todays_text_only_when_taken(wa):
    m = WhatsAppRiderMessenger(wa, PHONE)
    await m.offer_closed("wamid.OFFER", "ELAS-CEKT-22", "expired")
    wa.send_message.assert_not_awaited()
    await m.offer_closed("wamid.OFFER", "ELAS-CEKT-22", "taken")
    wa.send_message.assert_awaited_once_with(to=PHONE, text=missed_offer_text("ELAS-CEKT-22"))


async def test_wa_job_card_matches_the_old_delivery_instructions(wa):
    """Byte-identical to agent_app_handlers._send_delivery_instructions before R3 (the '/riderLocationRequest' buttons)."""
    from utils_common.waba_utils.wa_senders import CallbackButtonData

    view = JobCardView(84217, "assigned", "🌟 ELAS-CEKT-22 🌟", "\nHi Sam, here are the Delivery details:\n", ())
    ref = await WhatsAppRiderMessenger(wa, PHONE).job_card(view)
    assert ref == "wamid.SENT"
    kw = wa.send_message.await_args.kwargs
    assert (kw["to"], kw["header"], kw["text"], kw["reply_to_message_id"]) == (
        PHONE, "🌟 ELAS-CEKT-22 🌟", "\nHi Sam, here are the Delivery details:\n", None)
    assert [b.title for b in kw["buttons"]] == ["Pickup Location", "Dropoff Location", "Contact Customer"]
    expected = [
        CallbackButtonData(action="/riderLocationRequest", recipient=PHONE, dispatch_id=84217, ai_msg="", human_msg=h,
                           response="").model_dump_json()
        for h in ("Send me the pickup location", "Send me the dropoff location",
                  "I cannot reach customer, please send me customer contact.")
    ]
    assert [b.callback_data for b in kw["buttons"]] == expected


def test_missed_text_is_verbatim_from_the_hook():
    from pathlib import Path

    hook = (Path(__file__).resolve().parents[2] / "watomation" / "routers" / "delivery_hooks.py").read_text()
    assert '''            _text = f"""
            Sorry, the order was picked up by another rider. Order number: *{order_number}*
            """''' in hook
    assert missed_offer_text("X") == "\n            Sorry, the order was picked up by another rider. Order number: *X*\n            "


# ---- Telegram ------------------------------------------------------------------------------------------------------
@pytest.fixture
def tg(recording_bot):
    bot, session = recording_bot
    return TelegramRiderMessenger(bot, 111), session


async def test_tg_say_renders_html_and_threads_in_the_same_chat(tg):
    m, session = tg
    ref = await m.say("Pickup *ELAS-1* at <12:30> & go", reply_to=tg_ref(111, 7), header="Heads up", footer="Byteloop")
    call = session.calls[-1]
    assert isinstance(call, SendMessage)
    assert call.text == "<b>Heads up</b>\nPickup <b>ELAS-1</b> at &lt;12:30&gt; &amp; go\n<i>Byteloop</i>"
    assert call.reply_parameters.message_id == 7
    assert parse_tg_ref(ref) == (111, session.next_message_id)


async def test_tg_reply_to_another_chat_or_whatsapp_is_dropped(tg):
    m, session = tg
    await m.say("a", reply_to=tg_ref(999, 7))
    await m.say("b", reply_to="wamid.X")
    assert all(c.reply_parameters is None for c in session.calls)


async def test_tg_link_button(tg):
    m, session = tg
    await m.say("Track", link=LinkButton("Start live tracking", "https://x/y"))
    kb = session.calls[-1].reply_markup
    assert isinstance(kb, InlineKeyboardMarkup) and kb.inline_keyboard[0][0].url == "https://x/y"


async def test_tg_places(tg):
    m, session = tg
    await m.send_place(Place(51.0, -1.0, "Elas - Pickup", "1 High St"))
    await m.send_place(Place(52.0, -2.0, " ", "2 Low St"))
    assert isinstance(session.calls[0], SendVenue) and session.calls[0].title == "Elas - Pickup"
    assert isinstance(session.calls[1], SendLocation) and session.calls[1].latitude == 52.0


async def test_tg_location_request_uses_the_one_tap_button(tg):
    m, session = tg
    await m.request_location("Please share your current location.")
    kb = session.calls[-1].reply_markup
    assert isinstance(kb, ReplyKeyboardMarkup) and kb.keyboard[0][0].request_location is True
    # The button sits under the message box, so the prompt says where to tap; a normal (notifying) send.
    text = session.calls[-1].text
    assert text.startswith("Please share your current location.") and "at the bottom of your screen" in text
    assert not session.calls[-1].disable_notification


async def test_tg_contact_and_reactions(tg):
    m, session = tg
    await m.send_contact(ContactCard("ELAS-1", "447700900777"))
    assert isinstance(session.calls[-1], SendContact) and session.calls[-1].phone_number == "+447700900777"
    await m.mark(tg_ref(111, 5), ok=True)
    await m.mark(tg_ref(111, 6), ok=False)
    await m.mark("wamid.X", ok=True)  # not ours: ignored
    reactions = [c for c in session.calls if isinstance(c, SetMessageReaction)]
    assert [(r.message_id, r.reaction[0].emoji) for r in reactions] == [(5, "👍"), (6, "👎")]


async def test_tg_offer_and_closed_edit_in_place(tg):
    m, session = tg
    ref = await m.offer_job(OFFER)
    send = session.calls[-1]
    assert send.text.startswith("<b>2.1 miles, £4.50, @12:30</b>\nPickup time - <b>12:30</b>")
    datas = [b.callback_data for row in send.reply_markup.inline_keyboard for b in row]
    assert datas == ["ro1:84217:a", "ro1:84217:d"]
    assert all(fits_callback_limit(RiderOffer.unpack(d)) for d in datas)
    sends_before = len(session.sends)
    await m.offer_closed(ref, "ELAS-CEKT-22", "taken")
    edit = session.calls[-1]
    assert isinstance(edit, EditMessageText) and edit.message_id == parse_tg_ref(ref)[1]
    assert edit.text == "❌ Taken by another rider · <b>ELAS-CEKT-22</b>" and edit.reply_markup is None
    assert len(session.sends) == sends_before  # no new message (D49)


def _details(**kw):
    base = dict(dispatch_id=84217, order_number="ELAS-CEKT-22", dispatch_status="assigned", status_at=None,
                pickup_time="2026-05-09T12:30:00+00:00", rest_name="Elas", rest_address="1 High St", rider_payout=5.5,
                distance=2.3, rider_name="Sam")
    return JobCardDetails(**{**base, **kw})


def _card(phase=None, **kw):
    return job_card_view(_details(), phase, **kw)


async def test_tg_job_card_has_job_buttons(tg):
    """Cancel is shown only with show_cancel (the card default is True since S5)."""
    m, session = tg
    view = JobCardView(84217, "assigned", "🌟 ELAS-CEKT-22 🌟", "\nHi Sam\n  ⏰ Pickup Time - *@12:30*\n    ",
                       job_card_view(_details(), "assigned", show_cancel=False).rows)
    ref = await m.job_card(view)
    send = session.calls[-1]
    assert isinstance(send, SendMessage) and send.chat_id == 111 and ref == tg_ref(111, parse_tg_ref(ref)[1])
    assert send.text == "<b>🌟 ELAS-CEKT-22 🌟</b>\nHi Sam\n  ⏰ Pickup Time - <b>@12:30</b>"
    buttons = [b for row in send.reply_markup.inline_keyboard for b in row]
    assert [b.text for b in buttons] == ["Pickup Location", "Dropoff Location", "Contact Customer"]
    assert [b.callback_data for b in buttons] == ["rj1:84217:pk", "rj1:84217:dr", "rj1:84217:cc"]
    await m.job_card(job_card_view(_details(), "assigned"))
    shown = [b.callback_data for row in session.calls[-1].reply_markup.inline_keyboard for b in row]
    assert shown[-1] == "rj1:84217:cx"


async def test_tg_update_job_card_edits_in_place(tg):
    m, session = tg
    ref = tg_ref(111, 77)
    out = await m.update_job_card(ref, _card("picked_up"))
    edit = session.calls[-1]
    assert out == ref and isinstance(edit, EditMessageText) and edit.message_id == 77 and edit.chat_id == 111
    assert edit.text.startswith("<b>🌟 ELAS-CEKT-22 🌟</b>\n<b>📦 Picked up")
    assert [b.callback_data for row in edit.reply_markup.inline_keyboard for b in row] == ["rj1:84217:dr", "rj1:84217:cc"]
    await m.update_job_card(ref, _card("delivered"))
    assert session.calls[-1].reply_markup is None


async def test_tg_update_job_card_not_modified_is_success(tg):
    m, session = tg
    session.fail = lambda method: TelegramBadRequest(method, "Bad Request: message is not modified: same")
    assert await m.update_job_card(tg_ref(111, 77), _card("picked_up"), resend=True) == tg_ref(111, 77)
    assert not [c for c in session.calls if isinstance(c, SendMessage)]


async def test_tg_update_job_card_gone_returns_none(tg):
    m, session = tg
    session.fail = lambda method: TelegramBadRequest(method, "Bad Request: message to edit not found")
    assert await m.update_job_card(tg_ref(111, 77), _card("picked_up")) is None
    assert not [c for c in session.calls if isinstance(c, SendMessage)]


async def test_tg_update_job_card_gone_with_resend_sends_new(tg):
    m, session = tg
    session.fail = lambda method: (
        TelegramBadRequest(method, "Bad Request: message to edit not found") if isinstance(method, EditMessageText) else None
    )
    out = await m.update_job_card(tg_ref(111, 77), _card("picked_up"), resend=True)
    sends = [c for c in session.calls if isinstance(c, SendMessage)]
    assert len(sends) == 1 and out == tg_ref(111, parse_tg_ref(out)[1]) and out != tg_ref(111, 77)


async def test_tg_update_job_card_foreign_ref_returns_none(tg):
    m, session = tg
    for ref in (None, "wamid.X", tg_ref(999, 5)):
        assert await m.update_job_card(ref, _card("picked_up")) is None
    assert session.calls == []


async def test_tg_update_job_card_retry_after_returns_none(tg):
    m, session = tg
    session.fail = lambda method: TelegramRetryAfter(method, "Flood", 5)
    assert await m.update_job_card(tg_ref(111, 77), _card("picked_up"), resend=True) is None


def _reasons(*pairs):
    return [type("R", (), {"code": c, "label": l})() for c, l in pairs]


async def test_wa_update_job_card_never_sends(wa):
    m = WhatsAppRiderMessenger(wa, PHONE)
    cancelled = job_card_view(_details(dispatch_status="declined"), "cancelled")
    for view in [cancelled] + [_card(p) for p in ("assigned", "picked_up", "reason_given", "delivered")]:
        assert await m.update_job_card("wamid.X", view) is None
        assert await m.update_job_card("wamid.X", view, resend=True) is None
    wa.send_message.assert_not_awaited()


async def test_wa_ask_cancel_reason_sends_the_list(wa):
    from pywa.types import SectionList

    m = WhatsAppRiderMessenger(wa, PHONE)
    reasons = _reasons(("vehicle", "Vehicle problem"), ("far", "Too far / wrong area"), ("restaurant_delay_long_code", "Restaurant delay"))
    assert await m.ask_cancel_reason(84217, "ELAS-CEKT-22", reasons) is None
    wa.send_message.assert_awaited_once()
    kw = wa.send_message.await_args.kwargs
    assert kw["to"] == PHONE and kw["text"] == "Why did you cancel *ELAS-CEKT-22*? Tap one:"
    sl = kw["buttons"]
    assert isinstance(sl, SectionList) and sl.button_title == "Choose a reason"
    rows = sl.sections[0].rows
    assert [r.title for r in rows] == ["Vehicle problem", "Too far / wrong area", "Restaurant delay"]
    payloads = [json.loads(r.callback_data) for r in rows]
    assert payloads[0] == {**payloads[0], "action": "/riderCancelReason", "dispatch_id": 84217, "code": "vehicle"}
    assert all(len(r.callback_data) <= 200 for r in rows)


async def test_wa_reason_list_is_capped_at_ten_rows_and_24_char_titles(wa):
    m = WhatsAppRiderMessenger(wa, PHONE)
    await m.ask_cancel_reason(84217, None, _reasons(*[(f"c{i}", "L" * 40) for i in range(12)]))
    kw = wa.send_message.await_args.kwargs
    assert kw["text"] == "Why did you cancel this job? Tap one:"
    rows = kw["buttons"].sections[0].rows
    assert len(rows) == 10 and all(len(r.title) <= 24 for r in rows)


async def test_tg_ask_cancel_reason_sends_a_new_message_with_five_buttons(tg):
    m, session = tg
    reasons = _reasons(("vehicle", "Vehicle problem"), ("far", "Too far"), ("personal", "Personal"), ("restaurant", "Restaurant"), ("other", "Other"))
    ref = await m.ask_cancel_reason(84217, "ELAS-CEKT-22", reasons)
    sent = session.calls[-1]
    assert sent.text == "Why did you cancel <b>ELAS-CEKT-22</b>? Tap one:"
    datas = [b.callback_data for row in sent.reply_markup.inline_keyboard for b in row]
    assert datas == [f"rr1:84217:{c}" for c in ("vehicle", "far", "personal", "restaurant", "other")]
    assert ref == tg_ref(111, ref and parse_tg_ref(ref)[1])


async def test_tg_ask_cancel_reason_leaves_out_a_button_over_64_bytes(tg):
    m, session = tg
    await m.ask_cancel_reason(84217, None, _reasons(("ok", "Fine"), ("z" * 60, "Too long")))
    datas = [b.callback_data for row in session.calls[-1].reply_markup.inline_keyboard for b in row]
    assert datas == ["rr1:84217:ok"]


async def test_fake_records_ask_cancel_reason():
    fake = RecordingRiderMessenger()
    await fake.ask_cancel_reason(10, "X-1", [])
    assert fake.calls[-1] == ("ask_cancel_reason", {"dispatch_id": 10, "order_number": "X-1", "reasons": []})


async def test_fake_records_job_card_calls():
    fake = RecordingRiderMessenger()
    view = _card("picked_up")
    assert await fake.update_job_card("fake:9", view) == "fake:9"
    assert fake.calls[-1] == ("update_job_card", {"ref": "fake:9", "view": view, "resend": False})
    assert await fake.update_job_card("fake:9", view, resend=True) != "fake:9"
    fake.card_editable = False
    assert await fake.update_job_card("fake:9", view) is None
    await fake.job_card(view)
    assert fake.calls[-1] == ("job_card", {"view": view})


@pytest.mark.parametrize("reason, text", [
    ("expired", "⌛ Offer expired · <b>X-1</b>"), ("cancelled", "🚫 Order cancelled · <b>X-1</b>"),
    ("assigned", "✅ The job is yours · <b>X-1</b>"), ("declined", "Declined · <b>X-1</b>"),
    ("accepted", "👍 Accepted · <b>X-1</b>\nWaiting for confirmation…"), ("gone", "This job is no longer available · <b>X-1</b>"),
])
async def test_tg_offer_closed_texts(tg, reason, text):
    m, session = tg
    await m.offer_closed(tg_ref(111, 5), "X-1", reason)
    assert session.calls[-1].text == text


async def test_tg_offer_closed_without_an_order_number_drops_the_empty_bold(tg):
    m, session = tg
    await m.offer_closed(tg_ref(111, 5), "", "gone")
    assert session.calls[-1].text == "This job is no longer available"


async def test_tg_offer_closed_without_a_telegram_ref_does_nothing(tg):
    m, session = tg
    await m.offer_closed("wamid.X", "ELAS-1", "taken")
    assert session.calls == []


# ---- formatting ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("wa_text, html", [
    ("*bold* and _it_ and ~gone~", "<b>bold</b> and <i>it</i> and <s>gone</s>"),
    ("2*3*4 stays", "2*3*4 stays"),
    ("snake_case_name stays", "snake_case_name stays"),
    ("* not bold *", "* not bold *"),
    ("a < b & c > d", "a &lt; b &amp; c &gt; d"),
    ("```code *x*```", "<pre>code *x*</pre>"),
    ("", ""),
])
def test_wa_to_html(wa_text, html):
    assert wa_to_html(wa_text) == html


def test_long_text_is_cut_to_telegram_limit():
    out = wa_to_html("&" * 5000)
    assert len(out) <= TELEGRAM_TEXT_LIMIT and out.endswith("…") and not out[:-1].endswith("&am")


# ---- channel choice ------------------------------------------------------------------------------------------------
def test_messenger_for_picks_by_channel(recording_bot):
    bot, _ = recording_bot
    wa = MagicMock()
    assert isinstance(messenger_for(PHONE, "whatsapp", None, wa_client=wa, tg_bot=bot), WhatsAppRiderMessenger)
    tgm = messenger_for(PHONE, "telegram", 111, wa_client=wa, tg_bot=bot)
    assert isinstance(tgm, TelegramRiderMessenger) and tgm.tcid == 111
    assert isinstance(tgm, RiderMessenger)


def test_telegram_without_tcid_falls_back_to_whatsapp(recording_bot):
    bot, _ = recording_bot
    m = messenger_for(PHONE, "telegram", None, wa_client=MagicMock(), tg_bot=bot)
    assert isinstance(m, WhatsAppRiderMessenger) and m.phone == PHONE


def test_telegram_without_a_configured_bot_falls_back_to_whatsapp(monkeypatch):
    import config

    monkeypatch.setattr(config, "rider_bot", None)
    m = messenger_for(PHONE, "telegram", 111, wa_client=MagicMock())
    assert isinstance(m, WhatsAppRiderMessenger)


async def test_for_rider_reads_rider_master(monkeypatch, recording_bot):
    from ordelo.rider_messaging import factory

    bot, _ = recording_bot
    query = MagicMock()
    query.select.return_value.eq.return_value.limit.return_value.execute.return_value = MagicMock(
        data=[{"channel": "telegram", "tcid": 111}])
    client = MagicMock()
    client.table.return_value = query
    monkeypatch.setattr("config.client_ordelo", client)
    monkeypatch.setattr("config.rider_bot", bot)
    m = await factory.for_rider(PHONE)
    assert isinstance(m, TelegramRiderMessenger) and m.tcid == 111
    client.table.assert_called_with("rider_master")
    query.select.return_value.eq.assert_called_with("rider_id", PHONE)


async def test_use_messenger_overrides_everything():
    from ordelo.rider_messaging import for_rider

    fake = RecordingRiderMessenger()
    with use_messenger(fake):
        m = await for_rider(PHONE)
        await m.say("hello")
    assert m is fake and fake.texts == ["hello"]
    assert isinstance(messenger_for(PHONE, "whatsapp", None, wa_client=MagicMock()), WhatsAppRiderMessenger)


# ---- per dispatch / per thread (R3, D44) ---------------------------------------------------------------------------
async def test_dispatch_channel_and_for_dispatch(monkeypatch, recording_bot, patch_supabase_client):
    from ordelo.rider_messaging import dispatch_channel, for_dispatch
    from tests.fixtures.fake_supabase import FakeSupabaseResponse

    bot, _ = recording_bot
    monkeypatch.setattr("config.rider_bot", bot)
    patch_supabase_client.register(table="delivery_dispatch", verb="select", response=FakeSupabaseResponse(data=[
        {"dispatch_id": 7, "rider_id": PHONE, "channel": "telegram", "channel_msg_ref": "tg:111:3", "order_number": "X-1",
         "status": "unassigned"}]))
    patch_supabase_client.register(table="rider_master", verb="select", response=FakeSupabaseResponse(data=[{"channel": "whatsapp", "tcid": 111}]))
    dc = await dispatch_channel(7)
    assert dc == DispatchChannel(7, PHONE, "telegram", 111, "tg:111:3", "X-1", "unassigned")
    # The dispatch's channel wins over the rider's current one (rider_master says whatsapp now).
    m = await for_dispatch(7)
    assert isinstance(m, TelegramRiderMessenger) and m.tcid == 111


async def test_for_dispatch_unknown_falls_back_to_whatsapp_or_raises(patch_supabase_client):
    from ordelo.rider_messaging import for_dispatch

    m = await for_dispatch(99, rider_id=PHONE, wa_client=MagicMock())
    assert isinstance(m, WhatsAppRiderMessenger) and m.phone == PHONE
    with pytest.raises(LookupError):
        await for_dispatch(99)


def test_for_thread_uses_the_threads_channel(monkeypatch, recording_bot):
    from ordelo.agents.rider_threads import RiderThread
    from ordelo.rider_messaging import for_thread

    bot, _ = recording_bot
    monkeypatch.setattr("config.rider_bot", bot)
    tg_m = for_thread(RiderThread("ORDELO-dispatch-7", PHONE, dispatch_id=7, channel="telegram", tcid=111))
    wa_m = for_thread(RiderThread("ORDELO-legacy", PHONE), wa_client=MagicMock())
    assert isinstance(tg_m, TelegramRiderMessenger) and isinstance(wa_m, WhatsAppRiderMessenger)

async def test_telegram_reminder_notice_and_delete(recording_bot):
    from dataclasses import replace
    from aiogram.methods import DeleteMessage
    bot, session = recording_bot
    messenger = TelegramRiderMessenger(bot, 123)
    await messenger.offer_job(replace(OFFER, notice='⏰ Still open · reminder 1 of 7'))
    sent = session.calls[-1]
    assert isinstance(sent, SendMessage)
    assert sent.text.startswith('<i>⏰ Still open · reminder 1 of 7</i>\n')
    await messenger.delete(tg_ref(456, 1))
    assert len(session.calls) == 1
    await messenger.delete(tg_ref(123, 1))
    assert isinstance(session.calls[-1], DeleteMessage)


async def test_whatsapp_delete_is_noop(wa):
    await WhatsAppRiderMessenger(wa, PHONE).delete('wamid.OLD')
    wa.send_message.assert_not_awaited()


async def test_cancel_confirmation_adapters(wa, recording_bot):
    from channels.telegram.callbacks import RiderCancelConfirm
    wa_messenger = WhatsAppRiderMessenger(wa, PHONE)
    await wa_messenger.confirm_cancel(84217, "12345678", "Confirm?")
    buttons = wa.send_message.await_args.kwargs["buttons"]
    assert [b.title for b in buttons] == ["Yes, cancel job", "No, keep it"]
    assert all(len(b.title) <= 20 for b in buttons)
    assert json.loads(buttons[0].callback_data)["action"] == "/riderCancelConfirm"
    assert json.loads(buttons[0].callback_data)["human_msg"] == "[cancel-confirm:12345678:yes]"
    bot, session = recording_bot
    await TelegramRiderMessenger(bot, 111).confirm_cancel(84217, "12345678", "Confirm?")
    message = next(c for c in session.calls if isinstance(c, SendMessage))
    yes, no = message.reply_markup.inline_keyboard[0]
    assert (yes.style, no.style) == ("danger", "success")
    assert len(yes.callback_data.encode()) <= 64
    assert RiderCancelConfirm.unpack(yes.callback_data).t == "12345678"
