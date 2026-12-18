"""ordelo_surveys/demo/rider/render.py: every dummy bubble carries the banner, and the part above the divider is what the REAL
TelegramRiderMessenger sends for the same data (offer_job / job_card / update_job_card / offer_closed)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from channels.telegram.callbacks import DemoTap, fits_callback_limit
from ordelo.offer_reminders import reminder_notice as real_notice
from ordelo.rider_messaging import tg_ref
from ordelo.rider_messaging.job_card import JobCardDetails, job_card_view
from ordelo.rider_messaging.offers import job_offer
from ordelo.rider_messaging.telegram import TelegramRiderMessenger
from ordelo_surveys.demo.rider import render
from tests.ordelo_surveys.demo.helpers import DEFN

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
PICKUP = NOW + timedelta(minutes=20)
RUN = 12
TCID = 111
CTX = render.Ctx(DEFN, "Sam", PICKUP)


def card_body(text: str) -> str:
    body, footer = text.split(f"\n{render.DIVIDER}\n", 1)
    help_text, action = footer.split("\n\n👉 ", 1)
    assert help_text.startswith("<i>🧪 DEMO · Step ") and help_text.endswith("</i>")
    assert action.strip()
    return body


def rows(markup):
    return [[b.text for b in row] for row in markup.inline_keyboard] if markup else None


def real_row():
    d = DEFN["dummy"]
    return {"pickup_time": PICKUP, "distance": d["distance"], "rider_payout": d["rider_payout"], "rest_name": d["rest_name"],
            "rest_address": d["rest_address"], "customer_name": d["customer_name"], "customer_address": d["customer_address"],
            "order_number": d["order_number"], "vehicle_type": d["vehicle_type"]}


def real_details(status, status_at=None):
    d = DEFN["dummy"]
    return JobCardDetails(dispatch_id=RUN, order_number=d["order_number"], dispatch_status=status, status_at=status_at,
                          pickup_time=PICKUP, rest_name=d["rest_name"], rest_address=d["rest_address"],
                          rider_payout=d["rider_payout"], distance=d["distance"], rider_name="Sam")


def test_local_reminder_notice_copy_equals_the_real_one():
    assert render.reminder_notice(1, 7) == real_notice(1, 7)
    assert render.reminder_notice(3, 9) == real_notice(3, 9)


async def test_offer_equals_the_real_offer_job(recording_bot):
    bot, session = recording_bot
    real = replace(job_offer(real_row(), RUN), notice=real_notice(1, 7))
    await TelegramRiderMessenger(bot, TCID).offer_job(real)
    sent = session.sends[-1]
    bubble = render.offer(CTX, RUN, real_notice)
    assert card_body(bubble.text) == sent.text
    assert rows(bubble.markup) == rows(sent.reply_markup) == [["✅ Accept", "❌ Decline"]]
    assert [b.callback_data for b in bubble.markup.inline_keyboard[0]] == [
        DemoTap(r=RUN, s="offer", a="accept").pack(), DemoTap(r=RUN, s="offer", a="decline").pack()]


async def test_offer_accepted_equals_the_real_closed_text(recording_bot):
    bot, session = recording_bot
    await TelegramRiderMessenger(bot, TCID).offer_closed(tg_ref(TCID, 5), "DEMO-0001", "accepted", job_offer(real_row(), RUN).header)
    assert card_body(render.offer_accepted(CTX)) == session.edited_texts[-1]


@pytest.mark.parametrize("phase,status", [("assigned", "assigned"), ("picked_up", "pickedup"), ("delivered", "completed")])
async def test_card_equals_the_real_job_card(recording_bot, phase, status):
    bot, session = recording_bot
    view = job_card_view(real_details(status, NOW if phase == "picked_up" else None), phase, now=NOW)
    messenger = TelegramRiderMessenger(bot, TCID)
    await messenger.job_card(view)
    await messenger.update_job_card(tg_ref(TCID, 7), view)
    sent, edited = session.sends[-1], session.edits[-1]
    bubble = render.card(CTX, RUN, phase, NOW)
    assert card_body(bubble.text) == sent.text == edited.text
    assert rows(bubble.markup) == rows(sent.reply_markup) == rows(edited.reply_markup)
    if phase == "delivered":
        assert bubble.markup is None
    else:
        assert all(b.callback_data == DemoTap(r=RUN, s="card", a=a).pack()
                   for row, arow in zip(bubble.markup.inline_keyboard, view.rows) for b, a in zip(row, [x.action for x in arow]))


def test_the_assigned_card_has_the_real_button_layout():
    assert rows(render.card(CTX, RUN, "assigned", NOW).markup) == [
        ["Pickup Location", "Dropoff Location"], ["Contact Customer"], ["🚫 Cancel job"]]
    assert rows(render.card(CTX, RUN, "picked_up", NOW).markup) == [["Dropoff Location", "Contact Customer"]]


def test_every_dummy_bubble_has_banner_and_divider():
    bubbles = [
        render.intro(CTX, RUN).text, render.offer(CTX, RUN).text, render.offer_accepted(CTX), render.card(CTX, RUN).text,
        render.card(CTX, RUN, "picked_up", NOW).text, render.card(CTX, RUN, "delivered", NOW).text, render.heads_up(CTX),
        render.pickup_reminder(CTX), render.dropoff_prompt(CTX), render.success(CTX, "pickup"), render.success(CTX, "dropoff"),
        render.question(CTX, RUN).text, render.wrong_code(CTX, "pickup"), render.wrong_code(CTX, "dropoff"),
        render.option_reply(CTX, RUN, "y").text, render.option_reply(CTX, RUN, "n").text,
    ]
    for text in bubbles:
        assert card_body(text)


def test_the_demo_codes_and_the_rider_name_are_filled_in():
    pickup, dropoff = render.pickup_reminder(CTX), render.dropoff_prompt(CTX)
    # the bold "type the code" line is the last thing in the bubble (owner, 9 Dec 2026)
    assert pickup.endswith("👉 <b>Restaurant code is 23.</b>\n<b>Type 23 and send it.</b>")
    assert dropoff.endswith("👉 <b>Customer code is 47.</b>\n<b>Type 47 and send it.</b>")
    assert card_body(render.success(CTX, "pickup")).endswith(
        "The restaurant confirmation code 23 is accepted. You have successfully picked up the food and are now on the way to "
        "the customer. Let me know if you need any further assistance.")
    assert card_body(render.success(CTX, "dropoff")).endswith(
        "The customer confirmation code 47 is accepted. The delivery is now completed. Thank you for your work! If you need "
        "anything else, just let me know.")
    assert "Sam, pickup for order <b>DEMO-0001</b> is in about 5 min (" in render.pickup_reminder(CTX)
    assert "Alex &amp; Co" in render.card(render.Ctx(DEFN, "Alex & Co", PICKUP), RUN).text  # names are HTML-escaped


def test_the_same_pickup_time_in_every_bubble():
    from utils_common.tz_utils import fmt_uk_time

    at = fmt_uk_time(PICKUP)
    for text in (render.offer(CTX, RUN).text, render.card(CTX, RUN).text, render.heads_up(CTX), render.pickup_reminder(CTX)):
        assert at in text


def test_question_and_replies():
    q = render.question(CTX, RUN)
    assert rows(q.markup) == [["✅ Yes, I understand"], ["❓ No, I don't"]]
    assert [b.callback_data for r in q.markup.inline_keyboard for b in r] == [
        DemoTap(r=RUN, s="question", a="y").pack(), DemoTap(r=RUN, s="question", a="n").pack()]
    yes, no = render.option_reply(CTX, RUN, "y"), render.option_reply(CTX, RUN, "n")
    assert yes.text.startswith("You're ready ✅") and yes.markup is None
    assert "contact the Byteloop team" in no.text and rows(no.markup) == [["🔁 Replay demo"]]
    assert no.markup.inline_keyboard[0][0].callback_data == DemoTap(r=RUN, s="question", a="replay").pack()
    assert render.option_reply(CTX, RUN, "zz") is None


def test_tap_texts():
    assert render.tap_text(DEFN, "offer", "decline").startswith("In a real offer, Decline passes the job")
    assert all(render.tap_text(DEFN, "card", a) for a in ("pk", "dr", "cc", "cx"))
    assert render.tap_text(DEFN, "card", "zz") is None


def test_every_button_fits_telegrams_callback_limit():
    items = render.storyboard(DEFN, "Alex", NOW, run_id=2**63 - 1)
    buttons = [b for it in items if it.markup for row in it.markup.inline_keyboard for b in row]
    assert buttons
    for b in buttons:
        assert len(b.callback_data.encode()) <= 64
        assert fits_callback_limit(DemoTap.unpack(b.callback_data))


def test_storyboard_covers_every_bubble_and_needs_no_database():
    items = render.storyboard(DEFN, "Alex", NOW)
    labels = " | ".join(i.label for i in items)
    for needle in ("intro", "job offer", "Decline pop-up", "edited to", "job card", "heads-up", "pickup reminder",
                   "wrong restaurant code", "right restaurant code", "drop-off prompt", "wrong customer code",
                   "right customer code", "question", "ops alert"):
        assert needle in labels, needle
    assert all(i.text for i in items)


def test_render_module_imports_no_config():
    import subprocess
    import sys

    code = ("import sys; import ordelo_surveys.demo.rider.render; "
            "print('config' in sys.modules, 'ordelo.offer_reminders' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "False False"
