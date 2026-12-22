"""Pure receipt-view tests for the Basic 2 kitchen receipt.

    . Snapshot parsing, including the optional rider_picked_up_at key and old snapshot shapes.
    . Compact headers, kitchen-phase layout, handover layout and the shared vertical timeline.
    . Rich-message/HTML parity, disclosure rules, manual refresh placement, escaping and the length budget.
    . Kitchen action buttons, callback sizes, terminal states and callback toasts.
  Key helper functions:
    . snap - build a ReceiptSnapshot from a dictionary shaped like t_receipt_snapshot.
    . view - render one receipt for one viewer.
    . steps_of - read the phase-aware timeline as plain rows.
"""

from __future__ import annotations

from html import escape

import pytest

from channels.telegram.callbacks import CALLBACK_DATA_MAX_BYTES
from channels.telegram.rest_admin.order_cards.model import Viewer
from channels.telegram.rest_admin.receipts.model import TEXT_LIMIT, Receipt, ReceiptSnapshot, receipt_toast, status_kind
from utils_common.order_management.restaurant_actions import ActionOutcome

from .rich_view import rich_buttons_of, rich_text


def snap(status="open@13:00", order_type="delivery", **facts):
    base = {
        "order_number": "ELAS-CEKT-22", "order_type": order_type, "rest_name": "Elai", "rest_code": 47,
        "pickup_at": "2026-10-15T12:00:00+00:00", "pickup_initial": None, "pickup_adjusted_by": None,
        "ready_at": None, "ready_by": None, "rider_picked_up_at": None,
        "rider": {"id": "RIDER01", "name": "Sam"} if order_type == "delivery" else None,
        "customer": {"address": "1 Test Street", "phone": "4474"} if order_type == "delivery" else None,
        "customer_owner": "restaurant", "customer_label": "Customer", "ordelo_rider_line": False,
        "items": [{"qty": 2, "name": "Chicken Shawarma", "line_total": 17.0, "mods": ["extra garlic sauce"]},
                  {"qty": 1, "name": "Fries", "line_total": 3.5, "mods": []}],
        "small_order_fee": 1.0, "total": 21.5, "notes": "Please ring the bell twice",
        "pay_at_restaurant": False, "completed_at": None,
    }
    base.update(facts)
    return ReceiptSnapshot.from_json({"status": status, "rest_ref": "ELAS", "dispatch_id": 10, "facts": base, "destinations": []})


def view(status="open@13:00", viewer=None, order_type="delivery", **facts):
    return Receipt.from_snapshot(snap(status, order_type, **facts)).view(viewer or Viewer("447700900001"))


def buttons(v):
    return [] if v.keyboard is None else [b for row in v.keyboard.inline_keyboard for b in row]


def rich_blocks(v):
    return v.rich.model_dump(mode="json", exclude_none=True)["blocks"]


def details_block(v, startswith):
    return next(b for b in rich_blocks(v) if b["type"] == "details" and b["summary"].startswith(startswith))


def top_level_buttons(v):
    return [b for b in rich_blocks(v) if b["type"] == "buttons" for b in b["buttons"]]


ADA = {"label": "Ada", "phone": "447700900001"}
# snap() times are UTC; October in London is BST (+1): 10:40Z -> 11:40, 12:00Z pickup -> 1:00 PM.
ACCEPTED = {"accepted_by": ADA, "accepted_at": "2026-10-15T10:40:00+00:00"}
READY_AT = {"ready_at": "2026-10-15T10:55:00+00:00", "ready_by": ADA}
PICKED_UP_AT = {"rider_picked_up_at": "2026-10-15T12:08:00+00:00"}
DONE_AT = {"completed_at": "2026-10-15T12:25:00+00:00"}


def steps_of(status="open@13:00", order_type="delivery", viewer=None, **facts):
    r = Receipt.from_snapshot(snap(status, order_type, **facts))
    return [(s.text(), s.state, s.skipped) for s in r.timeline(viewer or Viewer("447700900002"))]


# ---- snapshot parsing and disclosure-safe facts ---------------------------------------------------------------------------


def test_snapshot_reads_optional_pickup_time_and_defaults_without_it():
    assert snap(**PICKED_UP_AT).facts.rider_picked_up_at is not None
    old = snap().facts
    assert old.rider_picked_up_at is None
    assert old.accepted_by is None and old.accepted_at is None and old.accepted_auto is False


def test_missing_owner_fails_closed():
    s = snap(customer_owner=None, customer_label=None, ordelo_rider_line=False)
    assert s.facts.customer_owner == "ordelo"
    assert s.facts.customer_address is None and s.facts.customer_phone is None
    assert s.facts.notes is None


def test_old_snapshot_shape_is_safe():
    raw = {"order_number": "X", "order_type": "delivery", "customer": {"address": "Secret", "phone": "123"}, "notes": "ring the bell"}
    s = ReceiptSnapshot.from_json({"status": "open@13:00", "rest_ref": "X", "dispatch_id": None, "facts": raw, "destinations": []})
    assert s.facts.customer_owner == "ordelo"
    assert s.facts.customer_address is None and s.facts.customer_phone is None and s.facts.notes is None


@pytest.mark.parametrize("status", ["open@13:00", "picked_up"])
def test_ordelo_delivery_disclosure_in_html_and_rich(status):
    v = view(
        status,
        customer_owner="ordelo",
        customer_label="W-123 <name> · BR6",
        ordelo_rider_line=True,
        customer={"address": "Secret Street", "phone": "447700900999"},
        notes="No onions",
    )
    rich = rich_text(v.rich)
    assert "🏠 Customer: W-123 &lt;name&gt; · BR6" in v.text
    assert "🏠 Customer: W-123 <name> · BR6" in rich
    for rendered in (v.text, rich):
        assert "🛵 Delivered by Ordelo rider" in rendered
        assert "No onions" in rendered
        assert "Secret Street" not in rendered
        assert "447700900999" not in rendered


def test_ordelo_takeaway_disclosure_in_html_and_rich():
    v = view(order_type="takeaway", customer_owner="ordelo", customer_label="W-123", ordelo_rider_line=False, notes="No onions")
    for rendered in (v.text, rich_text(v.rich)):
        assert "🏠 Customer: W-123" in rendered
        assert "No onions" in rendered
        assert "🛵 Delivered by Ordelo rider" not in rendered
        assert "1 Test Street" not in rendered
        assert "4474" not in rendered


def test_ordelo_null_label_omits_customer_line_but_keeps_delivery_line():
    v = view(customer_owner="ordelo", customer_label=None, ordelo_rider_line=True)
    for rendered in (v.text, rich_text(v.rich)):
        assert "🏠 Customer:" not in rendered
        assert "🛵 Delivered by Ordelo rider" in rendered
        assert "1 Test Street" not in rendered
        assert "4474" not in rendered


# ---- kitchen phase: compact receipt under the start signal, kitchen facts close at hand ------------------------------------


@pytest.mark.parametrize("order_type,detail", [
    ("delivery", "Rider found · ready for pickup at 1:00 PM"),
    ("takeaway", "Ready for collection at 1:00 PM"),
])
def test_open_receipt_leads_with_start_in_html_and_rich(order_type, detail):
    v = view(order_type=order_type)
    assert v.text.startswith(f"<b>🍳 Please start preparing now</b>\n{detail}\n")
    head = rich_blocks(v)[0]
    assert head["type"] == "heading" and head["text"] == "🍳 Please start preparing now" and head["size"] == 2
    assert rich_text(v.rich).splitlines()[1] == detail


def test_compact_header_and_kitchen_facts_in_html_and_rich():
    v = view(**ACCEPTED)
    assert "<b>Kitchen receipt</b>  /  <code>ELAS-CEKT-22</code>" in v.text
    assert "Delivery · Pickup scheduled for 1:00 PM" in v.text
    assert "🧾 KITCHEN RECEIPT" not in v.text
    rich = rich_text(v.rich)
    assert "Kitchen receipt  /  ELAS-CEKT-22" in rich
    assert "Delivery · Pickup scheduled for 1:00 PM" in rich
    for part in ("🔑 Restaurant code: <b>47</b>", "⏰ Pickup: <b>1:00 PM</b>", "🛵 Rider: Sam — RIDER01",
                 "<b>Items</b>", "• 2 × Chicken Shawarma — £17.00", "   ↳ extra garlic sauce", "• 1 × Fries — £3.50",
                 "Small order fee: £1.00", "<b>Total: £21.50</b>", "📝 <b>Notes</b>", "<i>Please ring the bell twice</i>",
                 "🏠 Customer: 1 Test Street — 4474"):
        assert part in v.text, part


def test_ready_status_line_is_prominent_while_the_timeline_stays_folded():
    mine = view("ready@13:00", **READY_AT)
    assert "✅ Marked ready by You" in mine.text and "✅ Marked ready by You" in rich_text(mine.rich)
    assert "<blockquote expandable><b>Progress · step 3 of 5</b>" in mine.text
    other = view("ready@13:00", Viewer("447700900002"), **READY_AT)
    shared = view("ready@13:00", Viewer(None, shared=True), **READY_AT)
    assert "✅ Marked ready by Ada" in other.text and "✅ Marked ready by Ada" in rich_text(shared.rich)


def test_start_detail_uses_current_adjusted_pickup_time():
    v = view("open@13:10", pickup_at="2026-10-15T12:10:00Z", pickup_initial="2026-10-15T12:00:00Z")
    assert v.text.splitlines()[1] == "Rider found · ready for pickup at 1:10 PM"
    assert rich_text(v.rich).splitlines()[1] == v.text.splitlines()[1]
    assert "Pickup scheduled for 1:10 PM" in v.text


def test_missing_values_show_a_dash_not_a_crash():
    v = view(rest_code=None, pickup_at=None, total=None, small_order_fee=None, notes=None, rider=None, customer=None)
    assert "Restaurant code: <b>—</b>" in v.text and "⏰ Pickup: —" in v.text and "Total: —" in v.text
    assert "Pickup time —" in v.text
    assert [b.callback_data.split(":")[3] for b in buttons(v)] == ["rdy", "st"]  # no base time: no +N buttons


# ---- kitchen action contract and manual refresh ----------------------------------------------------------------------------


def test_open_delivery_buttons_are_kitchen_actions_then_refresh():
    bs = buttons(view())
    assert [b.callback_data for b in bs] == [
        "ord:ELAS-CEKT-22:d:rdy:0", "ord:ELAS-CEKT-22:d:adj:10", "ord:ELAS-CEKT-22:d:adj:20", "ord:ELAS-CEKT-22:d:st:0",
    ]
    assert [b.text for b in bs] == ["🍳 Ready – notify rider", "1:10 PM (+10)", "1:20 PM (+20)", "Refresh status"]
    assert all(len(b.callback_data.encode()) <= CALLBACK_DATA_MAX_BYTES for b in bs)


def test_adjust_buttons_are_relative_to_the_original_pickup_never_cumulative():
    v = view("open@13:10", pickup_at="2026-10-15T12:10:00+00:00", pickup_initial="2026-10-15T12:00:00+00:00",
             pickup_adjusted_by=ADA)
    assert [b.text for b in buttons(v)][1:3] == ["1:10 PM (+10)", "1:20 PM (+20)"]
    assert "(moved +10 by You)" in v.text
    other = view("open@13:10", Viewer("447700900002"), pickup_at="2026-10-15T12:10:00+00:00",
                 pickup_initial="2026-10-15T12:00:00+00:00", pickup_adjusted_by=ADA)
    assert "(moved +10 by Ada)" in other.text


def test_ready_delivery_drops_only_the_ready_button():
    v = view("ready@13:00", **READY_AT)
    assert [b.callback_data.split(":")[3] for b in buttons(v)] == ["adj", "adj", "st"] and not v.terminal


def test_picked_up_has_refresh_but_no_kitchen_action_and_done_or_cancelled_have_no_buttons():
    picked = view("picked_up", **PICKED_UP_AT)
    assert [b.callback_data.split(":")[3] for b in buttons(picked)] == ["st"] and not picked.terminal
    assert buttons(view("done", **DONE_AT)) == [] and view("done", **DONE_AT).terminal
    assert buttons(view("rider_cancelled")) == [] and view("rider_cancelled").terminal


def test_takeaway_open_ready_collected_and_pay_line():
    v = view("open@13:00", order_type="takeaway", pay_at_restaurant=True)
    assert [b.callback_data for b in buttons(v)] == ["ord:ELAS-CEKT-22:t:rdy:0", "ord:ELAS-CEKT-22:t:st:0"]
    assert "Takeaway · Collection scheduled for 1:00 PM" in v.text
    assert "💷 <b>Pay at restaurant — collect £21.50</b>" in v.text
    assert "Rider" not in v.text and "Customer" not in v.text
    ready = view("ready@13:00", order_type="takeaway", can_collect=True, **READY_AT)
    assert [b.callback_data.split(":")[3] for b in buttons(ready)] == ["col", "st"]
    assert [b.text for b in buttons(ready)][0] == "📦 Collected"


def test_refresh_is_inside_the_rich_progress_disclosure_not_the_timeline_or_top_level():
    v = view(**ACCEPTED)
    progress = details_block(v, "Progress")
    assert progress["is_open"] is False
    assert progress["blocks"][-1]["type"] == "buttons"
    assert progress["blocks"][-1]["buttons"][0]["text"] == "Refresh status"
    assert progress["blocks"][-1]["buttons"][0]["callback_data"] == "ord:ELAS-CEKT-22:d:st:0"
    assert "Refresh status" not in [b["text"] for b in top_level_buttons(v)]
    assert [b["text"] for b in top_level_buttons(v)] == ["🍳 Ready – notify rider", "1:10 PM (+10)", "1:20 PM (+20)"]


def test_refresh_is_inside_the_handover_order_details_disclosure():
    v = view("picked_up", **PICKED_UP_AT)
    details = details_block(v, "Order details")
    assert details["blocks"][-1]["type"] == "buttons"
    assert details["blocks"][-1]["buttons"][0]["text"] == "Refresh status"
    assert not top_level_buttons(v)
    assert [b["text"] for b in rich_buttons_of(v.rich)] == ["Refresh status"]


def test_no_disabled_timeline_buttons_exist_any_more():
    for status in ("open@13:00", "ready@13:00", "picked_up"):
        v = view(status, **ACCEPTED, **READY_AT, **PICKED_UP_AT)
        assert all("disabled" not in b for b in rich_buttons_of(v.rich))
    assert rich_buttons_of(view("done", **DONE_AT).rich) == []


PRINT_URL = "https://agent.example.com/print"


@pytest.mark.parametrize("status", ["open@13:00", "ready@13:00"])
def test_print_link_sits_between_the_kitchen_actions_and_refresh(status):
    v = Receipt.from_snapshot(snap(status)).view(Viewer("447700900001"), PRINT_URL)
    assert [(b.text, b.url) for b in buttons(v)][-2:] == [("🖨 Print", PRINT_URL), ("Refresh status", None)]
    assert (top_level_buttons(v)[-1]["text"], top_level_buttons(v)[-1]["url"]) == ("🖨 Print", PRINT_URL)


@pytest.mark.parametrize("status", ["picked_up", "done", "rider_cancelled", "gone"])
def test_no_print_link_once_the_kitchen_is_finished(status):
    v = Receipt.from_snapshot(snap(status)).view(Viewer("447700900001"), PRINT_URL)
    assert "🖨 Print" not in [b.text for b in buttons(v)] and "🖨 Print" not in rich_text(v.rich)


def test_no_print_link_for_a_viewer_without_access():
    v = Receipt.from_snapshot(snap()).view(Viewer("447700900001", authorised=False), PRINT_URL)
    assert v.keyboard is None and rich_buttons_of(v.rich) == []


# ---- timeline semantics ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status,order_type,phase", [
    ("open@13:00", "delivery", "kitchen"), ("ready@13:00", "delivery", "kitchen"), ("rider_cancelled", "delivery", "kitchen"),
    ("picked_up", "delivery", "handed_over"), ("done", "delivery", "handed_over"),
    ("open@13:00", "takeaway", "kitchen"), ("done", "takeaway", "handed_over"),
])
def test_phase_follows_the_status_key(status, order_type, phase):
    assert Receipt.from_snapshot(snap(status, order_type)).phase == phase


def test_timeline_open_delivery_counts_the_scheduled_pickup_milestone():
    assert steps_of(**ACCEPTED) == [
        ("✓  11:40   Ada accepted", "done", False),
        ("●  Pickup scheduled for 1:00 PM", "latest", False),
        ("○  Ready pending", "todo", False),
        ("○  Pickup pending", "todo", False),
        ("○  Delivery pending", "todo", False),
    ]


def test_timeline_picked_up_hides_scheduling_and_uses_the_actual_pickup_time():
    assert steps_of("picked_up", **ACCEPTED, **PICKED_UP_AT) == [
        ("✓  11:40   Ada accepted", "done", False),
        ("Ready wasn’t marked", "done", True),
        ("●  13:08   Sam picked up", "latest", False),
        ("○  Delivery pending", "todo", False),
    ]


def test_timeline_done_delivery_marks_everything_and_delivered_is_latest():
    s = steps_of("done", **DONE_AT, **ACCEPTED, **READY_AT, **PICKED_UP_AT)
    assert [state for _, state, _ in s] == ["done", "done", "done", "latest"]
    assert [text for text, _, _ in s] == [
        "✓  11:40   Ada accepted", "✓  11:55   Ada marked ready", "✓  13:08   Sam picked up", "●  13:25   Delivered",
    ]


def test_completed_receipt_can_omit_the_historical_pickup_time():
    s = steps_of("done", **DONE_AT, **ACCEPTED, **READY_AT)
    assert s[2][0] == "✓  Sam picked up"


def test_timeline_rider_cancelled_ends_explicitly_with_nothing_to_come():
    s = steps_of("rider_cancelled", **ACCEPTED, **READY_AT)
    assert s[-1] == ("⚠️ This rider is no longer on the job", "failed", False)
    assert [state for _, state, _ in s] == ["done", "done", "done", "failed"]
    assert not any(state == "todo" for _, state, _ in s)


def test_timeline_takeaway_uses_collection_wording():
    s = steps_of("done", "takeaway", **DONE_AT, **READY_AT)
    assert len(s) == 3  # the hidden scheduled-pickup milestone still counted in the status calculation
    assert s[-1] == ("●  13:25   Collected", "latest", False)
    open_steps = steps_of(order_type="takeaway")
    assert open_steps[-1] == ("○  Collection pending", "todo", False)


def test_timeline_accepted_variants_and_actor_attribution():
    assert steps_of(accepted_auto=True)[0][0] == "✓  Accepted automatically"
    assert steps_of()[0][0] == "✓  Accepted"  # snapshot from the old SQL: no accepted keys
    assert steps_of(viewer=Viewer("447700900001"), **ACCEPTED)[0][0] == "✓  11:40   You accepted"
    assert steps_of(viewer=Viewer(None, shared=True), **ACCEPTED)[0][0] == "✓  11:40   Ada accepted"


def test_event_times_can_be_omitted_individually():
    rows = steps_of("picked_up", accepted_auto=True, **PICKED_UP_AT)
    assert rows[0][0] == "✓  Accepted automatically"
    without_pickup_time = steps_of("picked_up", accepted_auto=True)
    assert without_pickup_time[2][0] == "●  Sam picked up"


# ---- Basic 2 rendering in HTML and rich text --------------------------------------------------------------------------------


def test_picked_up_html_is_the_basic_two_layout():
    t = view("picked_up", **ACCEPTED, **PICKED_UP_AT).text
    assert t.startswith(
        "<b>Kitchen receipt</b>  /  <code>ELAS-CEKT-22</code>\n"
        "Delivery · Pickup scheduled for 1:00 PM\n\n"
        "✓  11:40   You accepted\n"
        "┊  <i>Ready wasn’t marked</i>\n"
        "●  <b>13:08   Sam picked up</b>\n"
        "┊\n"
        "○  Delivery pending"
    )
    assert t.count("Pickup scheduled for 1:00 PM") == 1  # the scheduled milestone is not duplicated in the timeline


def test_handed_over_html_folds_the_order_into_one_expandable_quote():
    t = view("done", **DONE_AT, **ACCEPTED, **READY_AT).text
    cut = t.index("<blockquote expandable><b>Order details · 3 items</b>")
    above, folded = t[:cut], t[cut:]
    assert "●  <b>13:25   Delivered</b>" in above and "🛵 Rider: Sam" in above
    for part in ("🔑 Restaurant code", "⏰ Pickup:", "<b>Items</b>", "Total: £21.50", "📝 <b>Notes</b>", "🏠 Customer"):
        assert part in folded and part not in above, part
    assert t.endswith("</blockquote>")


def test_handed_over_rich_layout_matches_the_html_layout():
    v = view("done", **DONE_AT, **ACCEPTED, **READY_AT, **PICKED_UP_AT)
    blocks = rich_blocks(v)
    assert [b["type"] for b in blocks] == ["paragraph", "paragraph", "paragraph", "paragraph", "details"]
    details = blocks[-1]
    assert details["summary"] == "Order details · 3 items" and details["is_open"] is False
    above, folded = rich_text(v.rich).split("Order details", 1)
    for part in ("⏰ Pickup:", "🔑 Restaurant code", "Items", "Total: £21.50", "📝 Notes", "🏠 Customer"):
        assert part in folded and part not in above, part
    assert "🛵 Rider: Sam — RIDER01" in above and "●  13:25   Delivered" in above


def test_picked_up_rich_timeline_has_the_required_bold_and_italic_entities():
    v = view("picked_up", **ACCEPTED, **PICKED_UP_AT)
    flow = next(
        b for b in rich_blocks(v)
        if b["type"] == "paragraph" and isinstance(b.get("text"), list)
        and any(isinstance(x, dict) and x.get("text") == "Ready wasn’t marked" for x in b["text"])
    )
    parts = flow["text"]
    italic = next(x for x in parts if isinstance(x, dict) and x.get("type") == "italic")
    bold = next(x for x in parts if isinstance(x, dict) and x.get("type") == "bold" and "Sam picked up" in x.get("text", ""))
    assert italic == {"type": "italic", "text": "Ready wasn’t marked"}
    assert bold == {"type": "bold", "text": "13:08   Sam picked up"}
    assert parts[parts.index(italic) - 1] == "┊  "  # the connector itself is not italic


def test_kitchen_html_has_the_progress_quote_and_the_rich_progress_has_the_same_text():
    v = view(**ACCEPTED)
    assert "<blockquote expandable><b>Progress · step 2 of 5</b>" in v.text
    assert "○  Delivery pending" in v.text
    progress = details_block(v, "Progress")
    assert progress["summary"] == "Progress · step 2 of 5" and progress["is_open"] is False
    assert progress["blocks"][0]["type"] == "paragraph"
    assert "○  Delivery pending" in rich_text(v.rich)


def test_rich_and_html_show_the_same_steps():
    for status in ("open@13:00", "ready@13:00", "picked_up", "done", "rider_cancelled"):
        facts = dict(ACCEPTED) | dict(READY_AT) | dict(PICKED_UP_AT) | dict(DONE_AT)
        r = Receipt.from_snapshot(snap(status, **facts))
        v = r.view(Viewer("447700900001"))
        for st in r.timeline(Viewer("447700900001")):
            assert st.text() in rich_text(v.rich)
            html_without_formatting = v.text.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
            assert escape(st.text()) in html_without_formatting, (status, st)


def test_rider_cancelled_keeps_the_kitchen_layout_and_marks_the_failure():
    v = view("rider_cancelled", **ACCEPTED, **READY_AT)
    assert "Progress · rider no longer on the job" in v.text
    assert "Order details" not in v.text
    assert "<b>⚠️ This rider is no longer on the job</b>" in v.text
    assert details_block(v, "Progress")["summary"] == "Progress · rider no longer on the job"


def test_order_details_summary_uses_summed_whole_quantities_only():
    assert "Order details · 3 items" in view("picked_up").text
    one = view("picked_up", items=[{"qty": 1, "name": "Soup", "line_total": 4.0, "mods": []}])
    assert "Order details · 1 item" in one.text
    fractional = view("picked_up", items=[{"qty": 0.5, "name": "Half portion", "line_total": 4.0, "mods": []}])
    assert "<b>Order details</b>" in fractional.text and "Order details ·" not in fractional.text


def test_takeaway_done_uses_collection_wording_in_both_renderers():
    v = view("done", order_type="takeaway", **DONE_AT, **READY_AT)
    assert "Takeaway · Collection scheduled for 1:00 PM" in v.text
    assert "●  <b>13:25   Collected</b>" in v.text and "●  13:25   Collected" in rich_text(v.rich)
    assert "Delivery" not in v.text and "Rider" not in v.text


# ---- escaping, fitting and renderer parity ----------------------------------------------------------------------------------


def test_everything_user_supplied_is_escaped_in_html():
    v = view(items=[{"qty": 1, "name": "<b>Bomb</b> & chips", "line_total": 1, "mods": ["no <onion>"]}],
             notes="a < b & <script>", rider={"id": "R<1>", "name": "S&m"},
             customer={"address": "<home>", "phone": "1"}, order_number="X<1>")
    assert "<script>" not in v.text and "&lt;script&gt;" in v.text
    assert "&lt;b&gt;Bomb&lt;/b&gt; &amp; chips" in v.text and "no &lt;onion&gt;" in v.text
    assert "S&amp;m — R&lt;1&gt;" in v.text and "&lt;home&gt;" in v.text
    assert "<code>X&lt;1&gt;</code>" in v.text


def test_flow_text_is_escaped_in_html_only():
    v = view("picked_up", rider={"id": "R1", "name": "<b>Sam</b> & co"}, **PICKED_UP_AT)
    assert "&lt;b&gt;Sam&lt;/b&gt; &amp; co picked up" in v.text
    assert "<b>Sam</b> & co picked up" in rich_text(v.rich)


def test_rich_text_is_not_html_escaped_but_html_still_is():
    v = view(items=[{"qty": 1, "name": "Fish & <b>Chips</b>", "line_total": 5.0, "mods": []}])
    assert "Fish & <b>Chips</b>" in rich_text(v.rich)
    assert "Fish &amp; &lt;b&gt;Chips&lt;/b&gt;" in v.text


def test_huge_order_is_cut_with_a_marker_and_always_fits():
    items = [{"qty": 1, "name": f"Dish number {i} " + "x" * 60, "line_total": 1.5, "mods": ["m" * 40, "n" * 40]} for i in range(120)]
    v = view(items=items, notes="n" * 5000)
    assert len(v.text) <= TEXT_LIMIT <= 4096
    assert "more items (see WhatsApp/printer)" in v.text
    assert "<b>Total: £21.50</b>" in v.text and "📝 <b>Notes</b>" in v.text   # money and notes always survive the cut
    assert "…" in v.text.split("Notes")[1]                                      # notes are capped too


def test_huge_handed_over_order_still_fits_and_matches():
    items = [{"qty": 1, "name": f"Dish {i} " + "x" * 60, "line_total": 1.5, "mods": ["m" * 40]} for i in range(120)]
    v = view("done", items=items, notes="n" * 5000)
    assert len(v.text) <= TEXT_LIMIT and v.text.count("• ") == rich_text(v.rich).count("• ") < 120
    assert "more items (see WhatsApp/printer)" in rich_text(v.rich)


def test_a_small_order_is_never_cut():
    assert "more items" not in view().text


def test_the_rich_form_shows_the_same_items_and_the_same_cut_as_the_html():
    items = [{"qty": 1, "name": f"Dish number {i} " + "x" * 60, "line_total": 1.5, "mods": ["m" * 40, "n" * 40]} for i in range(120)]
    v = view(items=items, notes="n" * 5000)
    html_items, rich_items = v.text.count("• "), rich_text(v.rich).count("• ")
    assert 0 < rich_items == html_items < 120
    assert "Total: £21.50" in rich_text(v.rich) and "📝 Notes" in rich_text(v.rich)


def test_no_relative_time_anywhere():
    for status in ("open@13:00", "ready@13:00", "done"):
        assert "date_time" not in view(status, **READY_AT).rich.model_dump_json()


# ---- special views, rich failure fallback and toasts ------------------------------------------------------------------------


def test_gone_and_unauthorised_views():
    assert view("gone").text == "This order is no longer available." and view("gone").terminal
    locked = Receipt.from_snapshot(snap()).view(Viewer("447700900001", authorised=False))
    assert locked.text.startswith("🔒") and locked.keyboard is None and locked.terminal


def test_gone_and_locked_copies_stay_rich_so_a_rich_message_is_never_edited_to_plain_text():
    locked = Receipt.from_snapshot(snap()).view(Viewer("447700900001", authorised=False))
    assert rich_text(locked.rich).startswith("🔒") and rich_buttons_of(locked.rich) == []
    assert rich_text(view("gone").rich) == "This order is no longer available."
    from channels.telegram.rest_admin.receipts.model import gone_view

    assert rich_text(gone_view().rich) == "This order is no longer available."


def test_a_failure_building_the_rich_form_leaves_the_html_form_working(monkeypatch):
    def boom(self, viewer, shown):
        raise RuntimeError("rich form broke")

    monkeypatch.setattr(Receipt, "_rich", boom)
    v = view()
    assert v.rich is None and v.text.startswith("<b>🍳 Please start preparing now</b>") and buttons(v)


def test_status_kind():
    assert status_kind("ready@12:50") == "ready" and status_kind("done") == "done"


@pytest.mark.parametrize("action,order_type,out,expect", [
    ("rdy", "delivery", ActionOutcome("ok"), ("Marked ready — rider told", False)),
    ("rdy", "takeaway", ActionOutcome("ok"), ("Marked ready — customer told", False)),
    ("rdy", "delivery", ActionOutcome("ok", follow_up_failed=True),
     ("Marked ready, but the rider could not be messaged. Please contact them.", True)),
    ("adj", "delivery", ActionOutcome("ok", pickup_time="2026-10-15T11:50:00+00:00"), ("Pickup 12:50 PM", False)),
    ("adj", "delivery", ActionOutcome("unchanged", pickup_time="2026-10-15T11:50:00+00:00"), ("Pickup already 12:50 PM", False)),
    ("rdy", "delivery", ActionOutcome("already_ready", by_label="Ada"), ("Already marked ready by Ada", False)),
    ("rdy", "delivery", ActionOutcome("not_ready_state", progress="picked_up"), ("Food already picked up", False)),
    ("adj", "delivery", ActionOutcome("not_ready_state", progress="not_in_progress"), ("This order is no longer in progress", False)),
    ("rdy", "delivery", ActionOutcome("not_authorised"), ("You're not an admin for this restaurant any more.", True)),
    ("rdy", "delivery", ActionOutcome("not_found"), ("This order is no longer available.", False)),
    ("col", "takeaway", ActionOutcome("ok"), ("Marked collected", False)),
    ("col", "takeaway", ActionOutcome("already_collected"), ("Already collected", False)),
    ("col", "takeaway", ActionOutcome("not_ready_state", progress="not_ready"), ("Mark it ready first", False)),
])
def test_toasts(action, order_type, out, expect):
    assert receipt_toast(action, order_type, out) == expect


# ---- Contact customer (ADR 0026): the database decides, the renderer only draws ---------------------------------------------


def test_can_reveal_contact_defaults_to_false_and_is_parsed_only_for_ordelo_orders():
    assert snap().facts.can_reveal_contact is False
    assert snap(customer_owner="ordelo", can_reveal_contact=True).facts.can_reveal_contact is True
    assert snap(customer_owner="ordelo", can_reveal_contact="yes").facts.can_reveal_contact is False
    assert snap(customer_owner="restaurant", can_reveal_contact=True).facts.can_reveal_contact is False  # direct: never
    assert snap(customer_owner=None, can_reveal_contact=True).facts.can_reveal_contact is False  # unknown owner fails closed


def test_contact_button_sits_between_the_kitchen_actions_and_refresh_in_html_and_rich():
    v = view(customer_owner="ordelo", customer_label="BR6", can_reveal_contact=True)
    assert [b.text for b in buttons(v)][-2:] == ["👤 Contact customer", "Refresh status"]
    assert [b.callback_data.split(":")[3] for b in buttons(v)] == ["rdy", "adj", "adj", "cc", "st"]
    assert "ord:ELAS-CEKT-22:d:cc:0" in [b["callback_data"] for b in top_level_buttons(v)]
    for b in buttons(v):
        assert len(b.callback_data.encode()) <= CALLBACK_DATA_MAX_BYTES


def test_no_contact_button_when_the_snapshot_says_no():
    v = view(customer_owner="ordelo", customer_label="BR6", can_reveal_contact=False)
    assert "cc" not in [b.callback_data.split(":")[3] for b in buttons(v)]


def test_contact_button_survives_handover_and_a_finished_order_inside_the_window():
    picked = view("picked_up", customer_owner="ordelo", can_reveal_contact=True, **PICKED_UP_AT)
    assert [b.callback_data.split(":")[3] for b in buttons(picked)] == ["cc", "st"]
    done = view("done", customer_owner="ordelo", can_reveal_contact=True, **DONE_AT)
    assert [b.callback_data.split(":")[3] for b in buttons(done)] == ["cc"] and done.terminal
    assert [b["callback_data"].split(":")[3] for b in top_level_buttons(done)] == ["cc"]


def test_takeaway_contact_button_uses_the_takeaway_type_and_has_no_customer_line():
    v = view(order_type="takeaway", customer_owner="ordelo", customer_label=None, can_reveal_contact=True)
    assert "ord:ELAS-CEKT-22:t:cc:0" in [b.callback_data for b in buttons(v)]
    assert "🏠 Customer:" not in v.text


def test_receipt_body_never_carries_the_contact_even_with_the_button():
    v = view(customer_owner="ordelo", customer_label="BR6", can_reveal_contact=True,
             customer={"address": "Secret Street", "phone": "447700900999", "name": "Zed Secret"})
    for rendered in (v.text, rich_text(v.rich)):
        assert "🏠 Customer: BR6" in rendered
        assert "Secret" not in rendered and "447700900999" not in rendered
