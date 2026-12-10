"""validate_demo (ordelo_surveys/demo/restaurant/definition.py): the shipped file passes and every rule fails with a clear error."""

from __future__ import annotations

import pytest

from channels.telegram.callbacks import DemoTap
from ordelo_surveys.demo.common import MAX_CALLBACK_BYTES
from ordelo_surveys.demo.restaurant.definition import (
    MUST_SAY, POPUP_MAX, RESERVED_ACTIONS, STEP_ORDER, validate_demo,
)

from .conftest import RDEFN, fresh


def step(d, sid):
    return next(s for s in d["steps"] if s["id"] == sid)


def test_the_shipped_file_is_valid():
    assert validate_demo(RDEFN) == []


def test_the_shipped_file_has_the_agreed_shape():
    assert (RDEFN["slug"], RDEFN["kind"], RDEFN["bot_key"], RDEFN["audience"]) == (
        "restaurant-demo-v1", "guided_demo", "rest_admin", "restaurant_admin")
    assert tuple(s["id"] for s in RDEFN["steps"]) == STEP_ORDER == ("intro", "order", "pickup", "finding", "receipt", "pickedup")
    d = RDEFN["dummy"]
    assert (d["order_number"], d["rest_name"], d["restaurant_code"], d["rider_name"], d["customer_address"]) == (
        "DEMO-0001", "Demo Restaurant", "23", "Sam (demo rider)", "1 Demo Street, AB1 2CD")
    assert d["items"] == [{"qty": 2, "name": "Margherita Pizza", "line_total": "19.00"}] and d["total"] == "19.00"
    assert MUST_SAY in step(RDEFN, "receipt")["banner"]
    assert RDEFN["labels"] == {"next": "Next ▶", "replay": "🔁 Replay"}


def test_the_file_never_holds_a_real_backdoor_code_a_phone_number_or_an_order_callback():
    import json

    text = json.dumps(RDEFN, ensure_ascii=False)
    for bad in ("77", "44", "ord:", "+44"):
        assert bad not in text
    import re

    assert not re.search(r"\d{7,}", text)


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d.update(kind="survey"), 'kind must be "guided_demo"'),
    (lambda d: d.update(slug="X"), "slug must match"),
    (lambda d: d.update(bot_key="rider"), "bot_key must be rest_admin"),
    (lambda d: d.update(audience="rider"), "audience restaurant_admin"),
    (lambda d: d.update(run_ttl_minutes=0), "run_ttl_minutes"),
    (lambda d: d.update(run_ttl_minutes=1441), "run_ttl_minutes"),
    (lambda d: d.update(run_ttl_minutes=True), "run_ttl_minutes"),
    (lambda d: d.update(run_ttl_minutes=1.5), "run_ttl_minutes"),
    (lambda d: d.pop("dummy"), "dummy must be an object"),
    (lambda d: d.pop("labels"), "labels.next is required"),
    (lambda d: d["labels"].pop("replay"), "labels.replay is required"),
    (lambda d: d.update(steps=[]), "steps must be a non-empty list"),
    (lambda d: d.update(steps="x"), "steps must be a non-empty list"),
    (lambda d: d["steps"].reverse(), "steps must be exactly intro, order, pickup, finding, receipt, pickedup in that order"),
    (lambda d: d["steps"].pop(), "steps must be exactly"),
    (lambda d: step(d, "order").update(id="Order"), "id must match"),
    (lambda d: d["steps"][2].update(id="order"), "step ids must be unique"),
    (lambda d: d["steps"][1].update(id="order_with_long_id"), "id must match"),
    (lambda d: d.update(question="x"), "question must be an object"),
])
def test_top_level_rules(mutate, message):
    d = fresh()
    mutate(d)
    assert any(message in e for e in validate_demo(d)), validate_demo(d)


@pytest.mark.parametrize("key, value, message", [
    ("order_number", "ORD-1", "DEMO-"),
    ("order_number", "DEMO:1", "DEMO-"),
    ("order_type", "takeaway", 'must be "delivery"'),
    ("total", "19", "money text"),
    ("total", 19, "money text"),
    ("items", [], "dummy.items is required"),
    ("items", [{"qty": 0, "name": "x", "line_total": "1.00"}], "dummy.items 1"),
    ("items", [{"qty": True, "name": "x", "line_total": "1.00"}], "dummy.items 1"),
    ("items", [{"qty": 1, "name": "", "line_total": "1.00"}], "dummy.items 1"),
    ("items", [{"qty": 1, "name": "x", "line_total": 1.0}], "dummy.items 1"),
    ("items", "pizza", "dummy.items must be a non-empty list"),
    ("restaurant_code", "7", "exactly 2 digits"),
    ("restaurant_code", "123", "exactly 2 digits"),
    ("restaurant_code", 23, "exactly 2 digits"),
    ("restaurant_code", "77", "backdoor"),
    ("restaurant_code", "44", "backdoor"),
    ("rest_name", "", "dummy.rest_name is required"),
    ("rider_name", " ", "dummy.rider_name must be non-empty text"),
])
def test_dummy_rules(key, value, message):
    d = fresh()
    d["dummy"][key] = value
    assert any(message in e for e in validate_demo(d)), validate_demo(d)


@pytest.mark.parametrize("key", ["order_number", "rest_name", "order_type", "items", "total", "customer_address", "rider_name",
                                 "restaurant_code"])
def test_every_dummy_key_is_required(key):
    d = fresh()
    d["dummy"].pop(key)
    assert f"dummy.{key} is required" in validate_demo(d)


@pytest.mark.parametrize("sid, advance", [
    ("intro", {"tap": "next"}), ("order", {"tap": "accept", "wait_s": 5}), ("order", {"wait_s": 5}), ("pickup", {"tap": "next"}),
    ("finding", {"type_code": "restaurant_code"}), ("receipt", {"tap": "accept"}), ("pickedup", {"wait_s": 3}),
])
def test_advance_kinds_are_fixed_button_taps(sid, advance):
    d = fresh()
    step(d, sid)["advance"] = advance
    assert any(f"step {sid}: advance must be" in e for e in validate_demo(d)), validate_demo(d)


@pytest.mark.parametrize("sid, show", [
    ("order", {"card": "order", "status": "accepted"}), ("pickup", {"card": "order", "status": "awaiting"}),
    ("finding", {"card": "order"}), ("receipt", {"receipt": "picked_up"}), ("pickedup", {"receipt": "open"}),
])
def test_show_is_fixed(sid, show):
    d = fresh()
    step(d, sid)["show"] = show
    assert any(f"step {sid}: show must be" in e for e in validate_demo(d))


def test_intro_rules():
    d = fresh()
    step(d, "intro")["buttons"] = []
    step(d, "intro")["text"] = "<b>open"
    errors = validate_demo(d)
    assert any("buttons must be one" in e for e in errors) and any("unclosed HTML tag" in e for e in errors)


@pytest.mark.parametrize("sid, banner, message", [
    ("order", "🧪 DEMO · Step 1/5 · New order", "must start with"),                       # no <i>
    ("order", "<i>🧪 DEMO · Step 2/5 · New order</i>", "must start with"),                # wrong n for this step
    ("pickup", "<i>🧪 DEMO · Step 0/5 · Pickup</i>", "must start with"),                 # n 0 is the rider's intro only
    ("order", "<i>🧪 DEMO · Step 1/5 · New order", "must be wrapped in <i>"),            # not closed
    ("order", "<i>🧪 DEMO · Step 1/5 · <u>New</u> order</i>", "only <i> and <b>"),       # a tag Telegram allows but the rich form cannot copy
    ("order", "<i>🧪 DEMO · Step 1/5 · <b>New order</i>", "unbalanced HTML tag"),
    ("finding", "", "must be non-empty text"),
    ("pickedup", None, "must be non-empty text"),
])
def test_banner_rules(sid, banner, message):
    d = fresh()
    step(d, sid)["banner"] = banner
    assert any(message in e for e in validate_demo(d)), validate_demo(d)


def test_the_receipt_banner_must_hold_the_rider_and_code_sentence():
    d = fresh()
    step(d, "receipt")["banner"] = "<i>🧪 DEMO · Step 4/5 · Kitchen receipt\nA rider has accepted. Share the code.</i>"
    assert any(MUST_SAY in e for e in validate_demo(d))


def test_the_pickedup_step_needs_the_delivered_notice():
    d = fresh()
    step(d, "pickedup")["then"] = []
    assert any("then must be one" in e for e in validate_demo(d))
    d = fresh()
    step(d, "pickedup")["then"][0].update(notice="other", reply_to="card", banner="<i>🧪 DEMO · Step 4/5 · x</i>")
    errors = validate_demo(d)
    assert any('notice must be "delivered"' in e for e in errors) and any('reply_to must be "receipt"' in e for e in errors)
    assert any("then banner" in e and "must start with" in e for e in errors)


@pytest.mark.parametrize("sid, key", [("order", "decline"), ("receipt", "st")])
def test_popup_texts_are_required_and_at_most_200_characters(sid, key):
    d = fresh()
    step(d, sid)["taps"][key] = "x" * POPUP_MAX
    assert validate_demo(d) == []
    step(d, sid)["taps"][key] = "x" * (POPUP_MAX + 1)
    assert any("pop-up text is 201 characters" in e for e in validate_demo(d))
    step(d, sid)["taps"].pop(key)
    assert any("must be non-empty text" in e for e in validate_demo(d))
    del step(d, sid)["taps"]
    assert any("must be non-empty text" in e for e in validate_demo(d))


@pytest.mark.parametrize("where", ["banner", "decline", "dummy_name", "question_text", "reply"])
@pytest.mark.parametrize("bad, message", [
    ("Call 07700 900123 now", "phone-like"),
    ("Call 07700900123", "phone-like"),
    ("Call +44 7700 900123", "phone-like"),
    ("Ring 0770 090 0123", "phone-like"),
    ("Ring 123-4567", "phone-like"),
    ("447700900123", "phone-like"),
    ("tap ord:DEMO-0001:d:acc:0", '"ord:"'),
    ("code 77 please", "backdoor"),
    ("code 44.", "backdoor"),
])
def test_no_real_looking_data_anywhere(where, bad, message):
    d = fresh()
    if where == "banner":
        step(d, "pickup")["banner"] = step(d, "pickup")["banner"].replace("Choose", bad + " Choose")
    elif where == "decline":
        step(d, "order")["taps"]["decline"] = bad
    elif where == "dummy_name":
        d["dummy"]["rider_name"] = bad
    elif where == "question_text":
        d["question"]["text"] = bad
    else:
        d["question"]["options"][0]["reply"] = bad
    assert any(message in e for e in validate_demo(d)), validate_demo(d)


@pytest.mark.parametrize("fine", ["DEMO-0001", "AB1 2CD", "£19.00", "Step 4/5", "1 Demo Street", "code 23", "run 1234567x"[:9]])
def test_ordinary_numbers_are_not_phone_like(fine):
    d = fresh()
    d["question"]["text"] = f"Thanks {fine}"
    assert validate_demo(d) == []


def test_placeholders_are_limited_to_the_dummy_keys_admin_name_and_pickup_time():
    d = fresh()
    d["question"]["text"] = "Hello {admin_name}, {order_number} at {pickup_time}"
    assert validate_demo(d) == []
    d["question"]["text"] = "Hello {rider_phone}"
    assert "unknown placeholder {rider_phone}" in validate_demo(d)
    d["question"]["text"] = "Hello <NAME>"
    assert "unfilled placeholder <NAME>" in validate_demo(d)


@pytest.mark.parametrize("mutate, message", [
    (lambda q: q.update(id="Q-1"), "id must match"),
    (lambda q: q.update(banner="<i>🧪 DEMO · Step 5/5 · Recap</i>"), "question banner: must start with"),
    (lambda q: q.update(banner="<i>🧪 DEMO · All done"), "must be wrapped in <i>"),
    (lambda q: q.update(banner="<i>🧪 DEMO · All done <u>x</u></i>"), "only <i> and <b>"),
    (lambda q: q.update(options=q["options"][:1]), "needs 2-6 options"),
    (lambda q: q["options"][0].update(key="start"), "is reserved"),
    (lambda q: q["options"][0].update(key="next"), "is reserved"),
    (lambda q: q["options"][0].update(key="p15"), "pickup time action"),
    (lambda q: q["options"][0].update(key="n"), "duplicate option key"),
    (lambda q: q["options"][0].update(key="TOOLONGKEY"), "option key must match"),
    (lambda q: q["options"][1].update(alert_ops="yes"), "alert_ops must be true or false"),
    (lambda q: q["options"][1].update(replay_button=""), "replay_button must be non-empty text"),
])
def test_question_rules(mutate, message):
    d = fresh()
    mutate(d["question"])
    assert any(message in e for e in validate_demo(d)), validate_demo(d)


def test_the_longest_demo_callback_fits_in_64_bytes():
    longest = max(RESERVED_ACTIONS | {o["key"] for o in RDEFN["question"]["options"]}, key=len)
    packed = DemoTap(r=2**63 - 1, s="x" * 12, a=longest).pack()
    assert len(packed.encode()) <= MAX_CALLBACK_BYTES
    # the steps the adapter really uses, with the biggest run id Postgres can hold
    for sid in STEP_ORDER + ("question",):
        for action in RESERVED_ACTIONS:
            assert len(DemoTap(r=2**63 - 1, s=sid, a=action).pack().encode()) <= MAX_CALLBACK_BYTES


@pytest.mark.parametrize("junk", [None, 5, "x", [], [1], {}, {"steps": None}, {"steps": [None]}, {"steps": [{"id": 1}], "dummy": []},
                                  {"question": {"options": [None, 1]}}])
def test_malformed_input_returns_errors_and_never_raises(junk):
    assert validate_demo(junk) != []
