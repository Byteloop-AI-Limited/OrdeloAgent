"""ordelo/rider_messaging/job_card.py: the pure job-card view (plan section 3.3, 4.1). No I/O."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ordelo.rider_messaging.formatting import wa_to_html
from ordelo.rider_messaging.job_card import JobCardDetails, job_card_view, phase_of

# The delivery instructions exactly as agent_app_handlers._send_delivery_instructions built them before the view existed.
TODAYS_TEXT = """
Hi Bas, here are the Delivery details:
  ⏰ Pickup Time - *@1:30 PM*
  🏠 Pickup location - *Elai* 1 Test Street

  💰 Earning - *£5.5*
  🛣️ Distance - *2.3 miles*

🔑 After pickup, send me the 2-digit *Restaurant* confirmation code

🔑 After dropoff, send me the 2-digit *Customer* confirmation code

👨‍💻 Please let me know if you have any questions during the delivery process.
    """
REASONS = [SimpleNamespace(code="vehicle", label="Vehicle problem"), SimpleNamespace(code="far", label="Too far / wrong area"),
           SimpleNamespace(code="other", label="Something else")]


def details(**kw) -> JobCardDetails:
    base = dict(dispatch_id=84217, order_number="ELAS-ABCD-1", dispatch_status="assigned", status_at=None,
                pickup_time=datetime(2026, 7, 9, 12, 30, tzinfo=timezone.utc), rest_name="Elai", rest_address="1 Test Street",
                rider_payout=5.5, distance=2.3, rider_name="Bas")
    return JobCardDetails(**{**base, **kw})


def titles(view):
    return [[b.title for b in row] for row in view.rows]


def test_assigned_text_is_byte_identical_to_todays_instructions():
    view = job_card_view(details(), "assigned")
    assert view.text == TODAYS_TEXT
    assert view.header == "🌟 ELAS-ABCD-1 🌟" and view.phase == "assigned"


@pytest.mark.parametrize("status, extra, phase, status_line, rows", [
    ("assigned", {}, "assigned", None, [["Pickup Location", "Dropoff Location"], ["Contact Customer"], ["🚫 Cancel job"]]),
    ("pickedup", {}, "picked_up", "*📦 Picked up", [["Dropoff Location", "Contact Customer"]]),
    ("declined", {}, "cancelled", "*🚫 You cancelled this job*", []),
    ("declined", {"reason_for_decline": "Too far"}, "reason_given", "*🚫 You cancelled · Too far*", []),
    ("completed", {}, "delivered", "*✅ Delivered", []),
])
def test_buttons_per_phase(status, extra, phase, status_line, rows):
    view = job_card_view(details(dispatch_status=status, **extra), now=datetime(2026, 7, 9, 13, 0, tzinfo=timezone.utc))
    assert view.phase == phase and titles(view) == rows
    if status_line:
        assert view.text.startswith(status_line)


def test_cancel_hidden_unless_show_cancel():
    """Since S5 Cancel is on by default; show_cancel=False builds a card without it."""
    on = job_card_view(details(), "assigned")
    assert titles(on)[-1] == ["🚫 Cancel job"] and on.rows[-1][0].action == "cx"
    assert titles(job_card_view(details(), "assigned", show_cancel=False)) == [["Pickup Location", "Dropoff Location"], ["Contact Customer"]]
    assert on.text == TODAYS_TEXT


def test_confirm_overlay_carries_the_token():
    view = job_card_view(details(), "confirm", token="12345678")
    assert view.text.startswith("*Cancel this job? It will go to other riders.*\n")
    assert view.text.endswith(TODAYS_TEXT)
    (yes, no), = view.rows
    assert (yes.action, yes.value, yes.title) == ("cy", "12345678", "Yes, cancel job")
    assert (no.action, no.value, no.title) == ("cn", "12345678", "No, keep it")
    with pytest.raises(ValueError):
        job_card_view(details(), "confirm")


def test_picked_up_has_no_cancel_and_shows_the_pickup_time():
    view = job_card_view(details(dispatch_status="pickedup", status_at=datetime(2026, 7, 9, 12, 41)), show_cancel=True)
    assert all(b.action in ("dr", "cc") for row in view.rows for b in row)
    assert "*📦 Picked up 1:41 PM*" in view.text
    assert "confirmation code" not in view.text and "Hi Bas" not in view.text
    assert "  ⏰ Pickup Time - *@1:30 PM*" in view.text and "£5.5" in view.text and "2.3 miles" in view.text


def test_picked_up_without_a_stamp_has_no_clock():
    assert job_card_view(details(dispatch_status="pickedup")).text.startswith("*📦 Picked up*\n")


def test_status_at_is_naive_utc_shown_in_uk_time_in_bst():
    """R15: 12:30Z is 13:30 in July (BST) and 12:30 in January (GMT)."""
    july = job_card_view(details(dispatch_status="pickedup", status_at=datetime(2026, 7, 9, 12, 30)))
    jan = job_card_view(details(dispatch_status="pickedup", status_at=datetime(2026, 1, 9, 12, 30)))
    aware = job_card_view(details(dispatch_status="pickedup", status_at=datetime(2026, 7, 9, 12, 30, tzinfo=timezone.utc)))
    assert "Picked up 1:30 PM" in july.text and "Picked up 12:30 PM" in jan.text and "Picked up 1:30 PM" in aware.text


def test_cancelled_card_has_no_buttons_and_no_reason_prompt():
    view = job_card_view(details(dispatch_status="declined"))
    assert view.rows == () and view.text.startswith("*🚫 You cancelled this job*\n\n")
    assert "Why" not in view.text and "Tap one" not in view.text


def test_reason_given_shows_the_stored_text():
    view = job_card_view(details(dispatch_status="declined", reason_for_decline="Flat tyre on my bike"))
    assert view.text.startswith("*🚫 You cancelled · Flat tyre on my bike*") and view.rows == ()


@pytest.mark.parametrize("stamp", ["not given (next job started)", "Not given", "", None, "   "])
def test_not_given_stamp_counts_as_no_reason(stamp):
    d = details(dispatch_status="declined", reason_for_decline=stamp)
    assert phase_of(d) == "cancelled"


def test_delivered_uses_now_and_has_no_buttons():
    view = job_card_view(details(dispatch_status="completed"), now=datetime(2026, 7, 9, 18, 5, tzinfo=timezone.utc))
    assert view.text.startswith("*✅ Delivered 7:05 PM*") and view.rows == ()


def test_failed_is_terminal_and_has_no_buttons():
    view = job_card_view(details(dispatch_status="failed"))
    assert view.phase == "failed" and view.text.startswith("*⚠️ Delivery not completed*") and view.rows == ()


@pytest.mark.parametrize("status, phase", [
    ("assigned", "assigned"), ("pickedup", "picked_up"), ("completed", "delivered"), ("failed", "failed"),
    ("declined", "cancelled"), ("unassigned", "assigned"),
])
def test_phase_of_each_dispatch_status(status, phase):
    assert phase_of(details(dispatch_status=status)) == phase
    assert phase_of(details(dispatch_status="declined", reason_for_decline="Too far")) == "reason_given"


def test_html_escaping_of_restaurant_and_address():
    view = job_card_view(details(rest_name="Fish & <Chips>", rest_address="1 <b>High</b> St"), "assigned")
    html = wa_to_html(view.text)
    assert "Fish &amp; &lt;Chips&gt;" in html and "&lt;b&gt;High&lt;/b&gt;" in html and "<b>High</b>" not in html


# --- Customer notes for the rider (ADR 0022 correction, 11 Dec 2026) -------------------------------------------------------
from ordelo.rider_messaging.job_card import RIDER_NOTE_LIMIT, rider_note  # noqa: E402

WEB_NOTES = "Make it spicy\nDelivery instructions: ring doorbell twice"


@pytest.mark.parametrize("notes, kitchen, expected", [
    (WEB_NOTES, "Make it spicy", "Delivery instructions: ring doorbell twice"),
    ("Make it spicy", "Make it spicy", None),
    ("Delivery instructions: gate code 12", None, "Delivery instructions: gate code 12"),
    ("Leave at door, no chilli", None, "Leave at door, no chilli"),  # direct order: kitchen_note is null, notes kept whole
    ("Other text first\nDelivery instructions: x", "Make it spicy", "Other text first\nDelivery instructions: x"),
    (None, None, None),
    ("   ", "", None),
    ("No onions\nDelivery instructions: *flat 2* _side_ ~door~ `x`", "No onions", "Delivery instructions: flat 2 side door x"),
])
def test_rider_note(notes, kitchen, expected):
    assert rider_note(notes, kitchen) == expected


def test_rider_note_is_capped():
    out = rider_note("Delivery instructions: " + "a" * 1000, None)
    assert len(out) == RIDER_NOTE_LIMIT and out.endswith("…")


NOTE = "Delivery instructions: ring doorbell twice\nAddress not verified: map pin is on the street, not the door. Use the address text."


@pytest.mark.parametrize("status, phase, shown", [
    ("assigned", "assigned", True),
    ("assigned", "confirm", True),
    ("pickedup", "picked_up", True),
    ("declined", "cancelled", False),
    ("completed", "delivered", False),
])
def test_rider_note_shows_while_the_job_is_open(status, phase, shown):
    view = job_card_view(details(dispatch_status=status, rider_note=NOTE), phase, token="12345678",
                         now=datetime(2026, 7, 9, 13, 0, tzinfo=timezone.utc))
    assert ("📝 *Customer notes*\n  Delivery instructions: ring doorbell twice\n  Address not verified" in view.text) is shown


def test_assigned_text_with_a_note_adds_one_block_after_the_distance():
    text = job_card_view(details(rider_note="Delivery instructions: ring doorbell twice"), "assigned").text
    assert text == TODAYS_TEXT.replace(
        "  🛣️ Distance - *2.3 miles*\n",
        "  🛣️ Distance - *2.3 miles*\n\n  📝 *Customer notes*\n  Delivery instructions: ring doorbell twice\n")
    assert "<b>Customer notes</b>" in wa_to_html(text)


def test_rider_note_html_is_escaped_for_telegram():
    note = rider_note("Delivery instructions: flat <2> & back door", None)
    html = wa_to_html(job_card_view(details(rider_note=note), "assigned").text)
    assert "flat &lt;2&gt; &amp; back door" in html
