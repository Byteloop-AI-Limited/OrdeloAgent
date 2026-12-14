"""Restaurant demo bubbles (ordelo_surveys/demo/restaurant/render.py) against the REAL order card and kitchen receipt builders.
    . Most important test: no demo button carries an `ord:` callback (OrderCards.tap / Receipts.tap would act on a real order
      number); every callback of every bubble of every step starts with dm1:, found by a recursive walk of keyboards and rich
      messages.
    . The receipt tests also pin the demo event times passed to ReceiptFacts: acceptance, and actual pickup only while picked up.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from html import escape
from re import sub
from types import SimpleNamespace

import pytest
from aiogram.types import (
    InlineKeyboardMarkup, InputRichBlockButtons, InputRichBlockDetails, InputRichBlockDivider, InputRichBlockParagraph,
    RichTextItalic,
)

from channels.telegram.callbacks import DemoTap, OrderAction
from channels.telegram.rest_admin.order_cards.model import (
    PICKUP_MINUTES, Accepted, Actor, Card, Facts, PickupChosen, Viewer,
)
from channels.telegram.rest_admin.receipts.model import Line, Receipt, ReceiptFacts
from ordelo_surveys.demo.common import DIVIDER
from ordelo_surveys.demo.restaurant import builders, render
from tests.channels.telegram.rich_view import rich_buttons_of, rich_text
from utils_common.order_management import kitchen_instructions
from utils_common.tz_utils import fmt_uk_time

from .conftest import RDEFN, fresh

PHONE = "447700900101"
ORDERED = datetime(2026, 12, 10, 9, 44, tzinfo=timezone.utc)
PICKUP = ORDERED + timedelta(minutes=15)
ACCEPTED_AT = ORDERED + timedelta(minutes=1)
PICKED_UP_AT = PICKUP + timedelta(minutes=1)
RUN = 7


def ctx(**kw):
    return render.Ctx(**{"defn": RDEFN, "name": "Ada", "phone": PHONE, "ordered": ORDERED, "pickup": PICKUP,
                         "now": ORDERED + timedelta(minutes=30), "accepted_at": ACCEPTED_AT,
                         "rider_picked_up_at": PICKED_UP_AT, **kw})


def card_body(text: str) -> str:
    body, footer = text.split("\n" + DIVIDER + "\n", 1)
    help_text, action = footer.split("\n\n👉 ", 1)
    assert help_text.startswith("<i>🧪 DEMO") and help_text.endswith("</i>")
    assert action.strip()
    return body


def callbacks_in(value) -> list[str]:
    """Every callback_data anywhere inside a keyboard, a rich message or a list of them (a recursive walk of the dumped tree)."""
    found: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("callback_data") is not None:
                found.append(node["callback_data"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    walk(value)
    return found


def real_facts():
    d = RDEFN["dummy"]
    return Facts(d["order_number"], d["order_type"], d["rest_name"], "£19.00", ("2x Margherita Pizza",), ORDERED)


# ---- order card: equality with the real builder -------------------------------------------------------------------------
def test_the_new_order_card_text_equals_the_real_card_above_the_help():
    real = Card(real_facts()).view(Viewer(PHONE))
    bubble = render.order_card(ctx(), RUN, "order")
    assert card_body(bubble.text) == real.text
    assert bubble.text.endswith("👉 Tap <b>Accept</b> to take the practice order.")
    assert "🔔 New order — accept or decline" in bubble.text and "<b>DEMO-0001</b> · £19.00 · 🚚 Delivery" in bubble.text
    assert "2x Margherita Pizza" in bubble.text and "Ordered 9:44 AM" in bubble.text and "reminder" not in card_body(bubble.text)


def test_the_new_order_keyboard_keeps_the_real_labels_and_layout_with_dm1_callbacks():
    real = Card(real_facts()).view(Viewer(PHONE)).keyboard
    kb = render.order_card(ctx(), RUN, "order").markup
    assert [[b.text for b in row] for row in kb.inline_keyboard] == [[b.text for b in row] for row in real.inline_keyboard] == [
        ["✅ Accept", "❌ Decline"]]
    assert [[b.callback_data for b in row] for row in kb.inline_keyboard] == [[f"dm1:{RUN}:order:accept", f"dm1:{RUN}:order:decline"]]


def test_the_accepted_card_says_you_accepted_and_shows_the_three_real_pickup_times():
    card = Card(real_facts()).apply(Accepted(Actor("Ada", PHONE)))
    real = card.view(Viewer(PHONE))
    bubble = render.order_card(ctx(), RUN, "pickup")
    assert card_body(bubble.text) == real.text and "✅ You accepted — choose a pickup time" in bubble.text
    times = [fmt_uk_time(ORDERED + timedelta(minutes=m)) for m in PICKUP_MINUTES]
    assert [b.text for b in bubble.markup.inline_keyboard[0]] == times == [b.text for b in real.keyboard.inline_keyboard[0]]
    assert [b.callback_data for b in bubble.markup.inline_keyboard[0]] == [f"dm1:{RUN}:pickup:p{m}" for m in PICKUP_MINUTES] == [
        f"dm1:{RUN}:pickup:p5", f"dm1:{RUN}:pickup:p15", f"dm1:{RUN}:pickup:p25"]
    assert builders.pickup_minutes() == tuple(PICKUP_MINUTES)  # not a copy in the JSON: the real constant


def test_a_viewer_with_another_phone_would_see_no_time_buttons_so_the_demo_uses_one_phone():
    """The gotcha of plan 5.2: the real card shows the buttons only to the decider. The demo passes the same phone to both."""
    card = Card(real_facts()).apply(Accepted(Actor("Ada", PHONE)))
    assert card.view(Viewer("447700900999")).keyboard is None
    assert card.view(Viewer(PHONE)).keyboard is not None
    assert render.order_card(ctx(), RUN, "pickup").markup is not None


def test_the_pickup_set_card_has_the_real_hold_text_and_the_demo_next_button():
    card = Card(real_facts()).apply(Accepted(Actor("Ada", PHONE))).apply(PickupChosen(PICKUP, Actor("Ada", PHONE)))
    real = card.view(Viewer(PHONE))
    assert real.keyboard is None  # the real card has no keyboard here: Next is the demo's own
    bubble = render.order_card(ctx(), RUN, "finding")
    assert card_body(bubble.text) == real.text
    hold = kitchen_instructions.hold("delivery")
    assert f"<b>{escape(hold.headline)}</b>" in bubble.text and escape(hold.detail) in bubble.text
    assert "✅ <b>Pickup time set for 9:59 AM</b>" in bubble.text
    assert [[(b.text, b.callback_data) for b in row] for row in bubble.markup.inline_keyboard] == [[("Next ▶", f"dm1:{RUN}:finding:next")]]


def test_a_card_without_the_buttons_it_needs_fails_loudly(monkeypatch):
    real = builders.card_view

    def no_buttons(*a, **k):
        v = real(*a, **k)
        return type("V", (), {"text": v.text, "keyboard": None})()

    monkeypatch.setattr(builders, "card_view", no_buttons)
    with pytest.raises(RuntimeError, match="no buttons"):
        render.order_card(ctx(), RUN, "pickup")


def test_an_unexpected_real_button_fails_loudly(monkeypatch):
    with pytest.raises(RuntimeError, match="unexpected order card button"):
        render._card_action(OrderAction(o="DEMO-0001", t="d", a="rdy").pack(), "order")
    with pytest.raises((TypeError, ValueError)):  # a callback that is not an OrderAction at all
        render._card_action("not-an-order-action", "order")


# ---- kitchen receipt ------------------------------------------------------------------------------------------------------
def real_receipt(kind):
    d = RDEFN["dummy"]
    values = dict(
        order_number=d["order_number"], order_type="delivery", rest_name=d["rest_name"], rest_code=23, pickup_at=PICKUP,
        pickup_initial=PICKUP, pickup_adjusted_by=None, ready_at=None, ready_by=None, rider_id=None, rider_name=d["rider_name"],
        customer_address=d["customer_address"], customer_phone=None, items=(Line(2, "Margherita Pizza", 19.0),),
        small_order_fee=None, total=19.0, notes=None, pay_at_restaurant=False,
        completed_at=ORDERED + timedelta(minutes=30) if kind == "done" else None, accepted_by=Actor("Ada", PHONE),
        accepted_at=ACCEPTED_AT, customer_owner="restaurant")
    values["rider_picked_up_at"] = PICKED_UP_AT if kind == "picked_up" else None
    status = "open@09:59" if kind == "open" else kind
    return Receipt(status, ReceiptFacts(**values)).view(Viewer(PHONE))


def test_the_demo_receipt_passes_acceptance_and_pickup_event_times_to_the_real_builder(monkeypatch):
    calls = []

    def fake_receipt_view(dummy, name, phone, kind, pickup_at, **kwargs):
        calls.append((kind, kwargs["accepted_at"], kwargs["rider_picked_up_at"]))
        return SimpleNamespace(text="BODY", keyboard=None, terminal=False, rich=None)

    monkeypatch.setattr(render.builders, "receipt_view", fake_receipt_view)
    for kind in ("open", "picked_up", "done"):
        render.receipt(ctx(), RUN, kind)
    assert calls == [
        ("open", ACCEPTED_AT, None),
        ("picked_up", ACCEPTED_AT, PICKED_UP_AT),
        ("done", ACCEPTED_AT, None),  # like the live snapshot: completion does not keep the historical pickup stamp
    ]


def test_receipt_view_supplies_the_event_times_to_receipt_facts(monkeypatch):
    class FactsCapture:
        def __init__(self, rider_picked_up_at=None, **kwargs):
            self.kwargs = {**kwargs, "rider_picked_up_at": rider_picked_up_at}

    class ReceiptCapture:
        def __init__(self, status, facts):
            self.status, self.facts = status, facts

        def view(self, viewer):
            return SimpleNamespace(status=self.status, facts=self.facts, viewer=viewer)

    monkeypatch.setattr(builders, "_MODELS", SimpleNamespace(
        ReceiptFacts=FactsCapture, Receipt=ReceiptCapture, Line=lambda *args: args, Actor=lambda *args: args, Viewer=lambda phone: phone,
    ))
    view = builders.receipt_view(RDEFN["dummy"], "Ada", PHONE, "picked_up", PICKUP, accepted_at=ACCEPTED_AT,
                                 rider_picked_up_at=PICKED_UP_AT)
    assert view.facts.kwargs["accepted_at"] == ACCEPTED_AT
    assert view.facts.kwargs["rider_picked_up_at"] == PICKED_UP_AT


def test_the_open_receipt_shows_the_kitchen_facts_and_rider_without_a_phone():
    v = render.receipt(ctx(), RUN, "open")
    text = rich_text(v.rich)
    for needle in ("🍳 Please start preparing now", fmt_uk_time(PICKUP), "Restaurant code", "Sam (demo rider)",
                   "Margherita Pizza", "£19.00", "1 Demo Street, AB1 2CD"):
        assert needle in text, needle
    assert "🛵 Rider: Sam (demo rider) —" not in text  # no rider phone after the name
    assert text.index("🍳 Please start preparing now") < text.index("🧪 DEMO · Step 4/5 · Kitchen receipt")
    assert "When the delivery rider arrives at the pickup time, share the 2 digit code" in text


def test_the_open_receipt_has_no_ready_plus_10_or_plus_20_in_any_form():
    v = render.receipt(ctx(), RUN, "open")
    assert "Ready –" not in rich_text(v.rich) and "Ready –" not in v.text
    for form in (rich_text(v.rich), v.text, json.dumps(v.rich.model_dump(mode="json"), ensure_ascii=False), v.keyboard.model_dump_json()):
        assert "notify rider" not in form and "(+10)" not in form and "(+20)" not in form and ":rdy" not in form and ":adj" not in form
    assert [[b.text for b in row] for row in v.keyboard.inline_keyboard] == [["Next ▶"]]  # the HTML fallback keyboard
    real = real_receipt("open")
    assert "Ready – notify rider" in json.dumps(real.rich.model_dump(mode="json"), ensure_ascii=False)  # the real one does: the test has teeth
    assert any(":adj:" in c for c in callbacks_in(real.rich))


def test_the_open_receipt_rich_form_equals_the_real_one_minus_ready_and_adjust_plus_the_banner_and_next():
    real = real_receipt("open")
    v = render.receipt(ctx(), RUN, "open")
    assert card_body_rich(v.rich) == without_real_actions(list(real.rich.blocks))
    assert v.rich.blocks[-1].buttons[0].text == "Next ▶" and v.rich.blocks[-1].buttons[0].callback_data == f"dm1:{RUN}:receipt:next"


def without_real_actions(blocks: list) -> list:
    """The real receipt blocks with Ready / +N / Collected buttons removed, recursively (what the demo must show)."""
    out = []
    for block in blocks:
        if isinstance(block, InputRichBlockButtons):
            kept = [b for b in block.buttons if not (
                b.callback_data and OrderAction.unpack(b.callback_data).a in ("rdy", "adj", "col"))]
            if kept:
                out.append(block.model_copy(update={"buttons": kept}))
        elif isinstance(block, InputRichBlockDetails):
            out.append(block.model_copy(update={"blocks": without_real_actions(list(block.blocks))}))
        else:
            out.append(block)
    return out


def restore_st_callbacks(blocks: list) -> list:
    """Demo blocks with every translated dm1 status-refresh callback restored to the real ord callback, recursively."""
    out = []
    for block in blocks:
        if isinstance(block, InputRichBlockButtons):
            buttons = []
            for button in block.buttons:
                if button.callback_data and button.callback_data.startswith("dm1:"):
                    tap = DemoTap.unpack(button.callback_data)
                    assert tap.a == "st"  # the only real receipt callback the demo keeps
                    button = button.model_copy(update={"callback_data": "ord:DEMO-0001:d:st:0"})
                buttons.append(button)
            out.append(block.model_copy(update={"buttons": buttons}))
        elif isinstance(block, InputRichBlockDetails):
            out.append(block.model_copy(update={"blocks": restore_st_callbacks(list(block.blocks))}))
        else:
            out.append(block)
    return out


def card_body_rich(rich) -> list:
    """The receipt blocks before the demo's divider/help/action/Next, with dm1 status callbacks restored for comparison."""
    return restore_st_callbacks(list(rich.blocks[:-4]))


def test_the_status_refresh_is_a_dm1_tap_and_next_is_the_only_other_tap():
    v = render.receipt(ctx(), RUN, "open")
    tappable = [b for b in rich_buttons_of(v.rich) if "callback_data" in b]
    assert [b["callback_data"] for b in tappable] == [f"dm1:{RUN}:receipt:st", f"dm1:{RUN}:receipt:next"]
    assert tappable[-1]["text"] == "Next ▶"
    assert all("ord:" not in b["callback_data"] for b in tappable)


def test_the_picked_up_receipt_and_the_done_receipt():
    picked = render.receipt(ctx(), RUN, "picked_up")
    assert picked.text.endswith("👉 Tap <b>Next</b> to simulate delivery.") and not picked.terminal
    assert "10:00" in picked.text  # the actual pickup event, distinct from the 09:59 scheduled pickup
    assert [b["callback_data"] for b in rich_buttons_of(picked.rich) if "callback_data" in b] == [
        f"dm1:{RUN}:pickedup:st", f"dm1:{RUN}:pickedup:next"]
    assert [[b.callback_data for b in r] for r in picked.keyboard.inline_keyboard] == [[f"dm1:{RUN}:pickedup:next"]]
    done = render.receipt(ctx(), RUN, "done")
    assert done.terminal and done.keyboard is None and "10:14" in done.text
    assert callbacks_in(done.rich) == [] and callbacks_in(done.keyboard) == []
    assert card_body(done.text) == real_receipt("done").text


def test_the_html_fallback_text_equals_the_real_receipt_above_the_help():
    for kind in ("open", "picked_up", "done"):
        assert card_body(render.receipt(ctx(), RUN, kind).text) == real_receipt(kind).text


@pytest.mark.parametrize("kind,last_line", [
    ("open", "Tap Next to simulate pickup."),
    ("picked_up", "Tap Next to simulate delivery."),
    ("done", "👉 Answer the demo question below."),
])
def test_the_rich_and_fallback_receipt_end_with_the_same_action(kind, last_line):
    view = render.receipt(ctx(), RUN, kind)
    blocks = view.rich.blocks[:-1] if view.keyboard else view.rich.blocks
    divider, help_text, action = blocks[-3:]
    assert isinstance(divider, InputRichBlockDivider)
    assert isinstance(help_text, InputRichBlockParagraph) and isinstance(help_text.text, RichTextItalic)
    assert isinstance(action, InputRichBlockParagraph)
    assert render._plain(action.text).endswith(last_line)
    _, _, html_action = view.text.partition("\n\n👉 ")
    assert render._plain(action.text) == f"👉 {sub(r'</?b>', '', html_action)}"


def test_the_receipt_needs_a_pickup_time_and_a_phone():
    with pytest.raises(RuntimeError, match="pickup time"):
        render.receipt(ctx(pickup=None), RUN, "open")
    with pytest.raises(RuntimeError, match="no admin phone"):
        render.receipt(ctx(phone=None), RUN, "open")
    with pytest.raises(RuntimeError, match="no admin phone"):
        render.order_card(ctx(phone=None), RUN, "order")


# ---- banner HTML -> rich text -----------------------------------------------------------------------------------------------
def test_html_to_rich_converts_i_and_b_exactly():
    r = render.html_to_rich("<i>a &amp; b\nc <b>bold</b> d</i>")
    assert isinstance(r, RichTextItalic) and r.text[0] == "a & b\nc " and r.text[1].text == "bold" and r.text[2] == " d"
    assert render.html_to_rich("plain &lt;x&gt;") == "plain <x>"
    assert render.html_to_rich("<i></i>").text == ""


def test_every_shipped_banner_converts_to_the_same_plain_text():
    import re

    for s in RDEFN["steps"][1:]:
        for banner in [s["banner"]] + [t["banner"] for t in s.get("then", [])]:
            r = render.html_to_rich(banner)
            assert render._plain(r) == re.sub(r"</?[ib]>", "", banner)


# ---- the Delivered notice --------------------------------------------------------------------------------------------------
def test_the_delivered_notice_is_the_pinned_copy_under_its_banner():
    b = render.delivered(ctx())
    assert b.markup is None
    assert card_body(b.text) == "✅ Delivered — <b>DEMO-0001</b>"
    assert b.text.endswith("👉 Answer the demo question below.")
    assert render.delivered_notice("A<B") == "✅ Delivered — <b>A&lt;B</b>"


# ---- intro and question ----------------------------------------------------------------------------------------------------
def test_intro_and_question_bubbles():
    i = render.intro(ctx(pickup=None), RUN)
    assert card_body(i.text) == "🧪 <b>Practice order</b>" and i.markup.inline_keyboard[0][0].text == "▶️ Start demo"
    assert i.markup.inline_keyboard[0][0].callback_data == f"dm1:{RUN}:intro:start"
    q = render.question(ctx(), RUN)
    assert card_body(q.text) == "Thanks for trying the demo! 🙏\nWas everything clear?"
    assert q.text.endswith("👉 Tap <b>Yes, all clear</b> or <b>Not quite yet</b>.")
    assert [(b.text, b.callback_data) for r in q.markup.inline_keyboard for b in r] == [
        ("👍 Yes, all clear", f"dm1:{RUN}:question:y"), ("🤔 Not quite yet", f"dm1:{RUN}:question:n")]
    assert render.option_reply(ctx(), RUN, "y").markup is None
    n = render.option_reply(ctx(), RUN, "n")
    assert n.markup.inline_keyboard[0][0].text == "🔁 Replay" and n.markup.inline_keyboard[0][0].callback_data == f"dm1:{RUN}:question:replay"
    assert render.option_reply(ctx(), RUN, "zzz") is None


def test_the_popups_come_from_the_json():
    assert render.decline_popup(RDEFN) == RDEFN["steps"][1]["taps"]["decline"]
    assert render.status_popup(RDEFN) == "In a real order, tapping the status refreshes it."


# ---- THE safety tests ------------------------------------------------------------------------------------------------------
def all_bubbles():
    """Every bubble the demo can send, as (label, text, keyboard, rich): the storyboard plus every step and receipt state."""
    items = [(i.label, i.text, i.markup, i.rich) for i in render.storyboard(RDEFN, "Ada", ORDERED, RUN)]
    for step in ("order", "pickup", "finding"):
        b = render.order_card(ctx(), RUN, step)
        items.append((f"card {step}", b.text, b.markup, None))
    for kind in ("open", "picked_up", "done"):
        v = render.receipt(ctx(), RUN, kind)
        items.append((f"receipt {kind}", v.text, v.keyboard, v.rich))
    return items


def test_no_ord_callback_anywhere_and_every_callback_is_a_dm1_demo_tap():
    bubbles = all_bubbles()
    assert len(bubbles) >= 20
    seen = 0
    for label, text, keyboard, rich in bubbles:
        for data in callbacks_in(keyboard) + callbacks_in(rich):
            seen += 1
            assert "ord:" not in data, f"{label}: {data}"
            assert data.startswith("dm1:"), f"{label}: {data}"
            tap = DemoTap.unpack(data)  # a valid DemoTap that fits in 64 bytes
            assert tap.r == RUN and tap.s in ("intro", "order", "pickup", "finding", "receipt", "pickedup", "question")
            assert len(data.encode()) <= 64
        assert "ord:" not in text, label
    assert seen >= 20


def test_the_walk_really_sees_ord_callbacks_in_the_real_views():
    """The recursive walk has teeth: it finds the ord: callbacks the demo must never send (card keyboard, rich buttons, fold-out)."""
    assert any(c.startswith("ord:") for c in callbacks_in(Card(real_facts()).view(Viewer(PHONE)).keyboard))
    rich = real_receipt("open").rich
    ords = callbacks_in(rich)
    assert {OrderAction.unpack(c).a for c in ords} == {"st", "rdy", "adj"}


def test_the_admins_phone_never_appears_in_any_text_keyboard_or_rich_message():
    for label, text, keyboard, rich in all_bubbles():
        dump = json.dumps([text, keyboard.model_dump(mode="json") if keyboard else None,
                           rich.model_dump(mode="json") if rich else None], ensure_ascii=False)
        assert PHONE not in dump and "7700900101" not in dump and "0101" not in dump.replace("DEMO-0001", ""), label


def test_no_real_phone_like_number_appears_anywhere_in_the_dummy_bubbles():
    import re

    for label, text, keyboard, rich in all_bubbles():
        dump = json.dumps([text, rich.model_dump(mode="json") if rich else None], ensure_ascii=False)
        assert not re.search(r"\d{7,}", dump), label


# ---- the storyboard (dry run) -----------------------------------------------------------------------------------------------
def test_the_storyboard_lists_every_bubble_and_popup_in_order():
    items = render.storyboard(RDEFN, "Alex", ORDERED, RUN)
    labels = [i.label for i in items]
    assert labels[0].startswith("Step 0 ·") and labels[1].startswith("Step 1 · after Start") and "Decline pop-up" in labels[2]
    assert sum("RICH form" in label for label in labels) == 3 and sum("HTML fallback" in label for label in labels) == 3
    assert any("status refresh pop-up" in label for label in labels) and any("Delivered notice" in label for label in labels)
    assert labels[-2].startswith("Step 5 · after '👍") and labels[-1].startswith("Step 5 · after '🤔") and "ops alert" in labels[-1]
    assert all(i.text for i in items)
    for item in items:
        if item.rich is None and "pop-up" not in item.label:
            assert card_body(item.text)
    assert render.dry_run_header(RDEFN, len(items)).count("bubbles/pop-ups") == 1
    assert "+5, +15, +25" in render.dry_run_header(RDEFN, 1)


def test_rich_summary_outlines_paragraphs_buttons_and_folds():
    s = render.rich_summary(render.receipt(ctx(), RUN, "open").rich)
    assert "▸ Progress" in s and "[Next ▶]" in s
    assert render.DIVIDER in s and "🧪 DEMO · Step 4/5" in s


def test_the_fill_escapes_values_and_knows_the_two_runtime_placeholders():
    c = ctx(name="<Ada>")
    assert render.fill(c, "Hi {admin_name} {pickup_time} {order_number}") == "Hi &lt;Ada&gt; 9:59 AM DEMO-0001"
    assert render.fill(ctx(pickup=None), "[{pickup_time}]") == "[]"


def test_a_definition_with_another_dummy_flows_through_the_real_builders():
    d = fresh()
    d["dummy"].update(order_number="DEMO-0002", total="25.50", items=[{"qty": 1, "name": "Cola", "line_total": "25.50"}],
                      restaurant_code="58")
    c = render.Ctx(d, "Ada", PHONE, ORDERED, PICKUP, ORDERED)
    assert "<b>DEMO-0002</b> · £25.50" in render.order_card(c, RUN, "order").text and "1x Cola" in render.order_card(c, RUN, "order").text
    assert "🔑 Restaurant code: 58" in rich_text(render.receipt(c, RUN, "open").rich)
    assert isinstance(render.order_card(c, RUN, "order").markup, InlineKeyboardMarkup)
