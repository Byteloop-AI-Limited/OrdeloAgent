"""Kitchen receipts driven through a real Dispatcher offline: callback update -> inbox -> OrderAction handler ->
Receipts.tap -> restaurant_actions (FakeActionsDb: the shared Ready / +N rule) -> FakeReceiptStore -> answer + redrawn copies.

Both channels act on ONE order state (FakeActionsDb), so the WhatsApp-vs-Telegram race is real here."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import EditMessageText, SendMessage, SendRichMessage
from aiogram.types import Update

from channels.telegram.bots import build_rest_admin_dispatcher
from channels.telegram.rest_admin import receipts as receipts_module
from channels.telegram.rest_admin.order_cards import OrderCards
from channels.telegram.rest_admin.order_cards.model import OrderRef
from channels.telegram.rest_admin.receipts import Receipts
from channels.telegram.rest_admin.receipts.printing import PrintLinks
from config.tgram_setting import TgramBotSettings
from utils_common.order_management import restaurant_actions
from utils_common.order_management.restaurant_actions import WhatsAppActor

from .conftest import callback_update
from .fake_receipt_store import ADA, BOB, FakeReceiptStore
from .rich_view import all_sends, button_data_of, rich_buttons_of, text_of

pytestmark = pytest.mark.usefixtures("inbox_db")

SETTINGS = TgramBotSettings.for_bot(
    "rest_admin", {"tgram_rest_admin_bot_token": "123456:TEST-token", "tgram_rest_admin_webhook_secret": "abc"}
)
ORDER = "ELAS-CEKT-22"
DELIVERY = OrderRef(ORDER, "delivery")
TAKEAWAY = OrderRef("ELAS-TK-1", "takeaway")
ADA_PHONE, BOB_PHONE = "447700900001", "447700900002"


@pytest.fixture
def nudges(monkeypatch):
    """Rider nudges and customer events recorded instead of run (their wording is proven in test_restaurant_actions.py)."""
    sent = []

    async def rider(rider_id, rest_name, dispatch_id=None):  # dispatch_id: that job's thread (R2)
        sent.append(("rider", rider_id, rest_name))

    async def customer(order_number, data, phone):
        sent.append(("customer", order_number, phone))

    monkeypatch.setattr(restaurant_actions, "_nudge_rider", rider)
    monkeypatch.setattr(restaurant_actions, "_announce_takeaway_ready", customer)
    return sent


@pytest.fixture
def env(recording_bot, actions_db, card_store, nudges):
    bot, session = recording_bot
    actions_db.add(ORDER, "delivery", rider="RIDER01", dispatch_id=10, pickup="2026-10-15T12:00:00+00:00")
    actions_db.add("ELAS-TK-1", "takeaway", rider=None, pickup="2026-10-15T12:00:00+00:00")
    actions_db.telegram_admins = {("rest_admin", 111): ADA_PHONE, ("rest_admin", 222): BOB_PHONE}
    actions_db.labels = {ADA_PHONE: "Ada", BOB_PHONE: "Bob"}
    store = FakeReceiptStore(actions_db)
    receipts = Receipts(bot, "rest_admin", store=store)
    cards = OrderCards(bot, "rest_admin", store=card_store)
    dp = build_rest_admin_dispatcher(SETTINGS, cards, receipts)
    uid = {"n": 100}

    async def tap(data, user_id=111, **kw):
        uid["n"] += 1
        await dp.feed_update(bot, Update.model_validate(callback_update(data, user_id, update_id=uid["n"], **kw), context={"bot": bot}))

    async def replay(data, user_id, update_id):
        await dp.feed_update(bot, Update.model_validate(callback_update(data, user_id, update_id=update_id), context={"bot": bot}))

    return receipts, store, session, actions_db, tap, replay


def edits_for(session, chat):
    return [e for e in session.edits if e.chat_id == chat]


# ---- sending -----------------------------------------------------------------------------------------------------


async def test_send_posts_a_receipt_to_every_destination_as_a_reply_to_the_card(env):
    receipts, store, session, db, tap, _ = env
    store.destinations = [type(ADA)(111, 111, ADA_PHONE, "Ada", reply_to=77), type(BOB)(222, 222, BOB_PHONE, "Bob", reply_to=None)]
    await receipts.send(DELIVERY, 10)
    assert sorted(s.chat_id for s in all_sends(session)) == [111, 222] and session.sends == []  # rich, not HTML
    by_chat = {s.chat_id: s for s in all_sends(session)}
    assert by_chat[111].reply_parameters.message_id == 77 and by_chat[111].reply_parameters.allow_sending_without_reply
    assert by_chat[222].reply_parameters is None
    assert text_of(by_chat[111]).startswith("🍳 Please start preparing now\nRider found · ready for pickup at 1:00 PM")
    assert len(store.live()) == 2 and all(r["status"] == "open@13:00" for r in store.live())


async def test_print_link_is_sent_and_survives_a_redraw(env, recording_bot, monkeypatch):
    _, store, session, db, _, _ = env
    monkeypatch.setattr(receipts_module, "get_ordelo_app_url_async", AsyncMock(return_value="https://agent.example.com"))
    links = PrintLinks("123456:TEST-token")
    receipts = Receipts(recording_bot[0], "rest_admin", store=store, print_links=links)
    await receipts.send(DELIVERY, 10)
    await restaurant_actions.ready(ORDER, "delivery", WhatsAppActor(ADA_PHONE))
    await receipts.refresh(DELIVERY)
    drawn = all_sends(session) + session.edits
    assert len(drawn) == 4  # two chats, sent then redrawn
    for call in drawn:
        urls = [b["url"] for b in rich_buttons_of(call.rich_message) if "url" in b]
        assert len(urls) == 1 and urls[0].startswith(f"https://agent.example.com/telegram/rest-admin/receipts/delivery/{ORDER}/print?")


async def test_receipt_is_still_sent_without_print_when_the_address_lookup_fails(env, recording_bot, monkeypatch):
    _, store, session, _, _, _ = env
    monkeypatch.setattr(receipts_module, "get_ordelo_app_url_async", AsyncMock(side_effect=RuntimeError("database down")))
    receipts = Receipts(recording_bot[0], "rest_admin", store=store, print_links=PrintLinks("123456:TEST-token"))
    await receipts.send(DELIVERY, 10)
    sent = all_sends(session)
    assert len(sent) == 2
    assert not any("url" in b for call in sent for b in rich_buttons_of(call.rich_message))


async def test_snapshot_fake_exposes_direct_disclosure_facts(env):
    _, store, _, _, _, _ = env
    snapshot = await store.snapshot(DELIVERY, 10)
    assert snapshot.facts.customer_owner == "restaurant"
    assert snapshot.facts.customer_label == "Customer"
    assert snapshot.facts.ordelo_rider_line is False
    assert snapshot.facts.customer_address == "1 Test Street, Orpington"
    assert snapshot.facts.customer_phone == "447448440754"
    takeaway = await store.snapshot(TAKEAWAY, None)
    assert takeaway.facts.customer_owner == "restaurant"
    assert takeaway.facts.customer_address is None


async def test_a_new_riders_receipt_replaces_the_old_one_in_each_chat(env):
    receipts, store, session, db, *_ = env
    await receipts.send(DELIVERY, 10)
    first = {r["tcid"]: r["message_id"] for r in store.live()}
    db.orders[("delivery", ORDER)]["inflight"] = dict(dispatch_id=11, rider_id="RIDER02", status="assigned")  # re-dispatched
    await receipts.send(DELIVERY, 11)
    assert sorted(session.deleted) == sorted((tcid, mid) for tcid, mid in first.items())
    assert len(store.live()) == 2 and all(r["dispatch_id"] == 11 for r in store.live())
    assert all(text_of(s).startswith("🍳 Please start preparing now") for s in all_sends(session)[-2:])


async def test_send_for_a_vanished_order_sends_nothing(env):
    receipts, store, session, db, *_ = env
    del db.orders[("delivery", ORDER)]
    await receipts.send(DELIVERY, 10)
    assert all_sends(session) == []


async def test_one_chat_failing_does_not_stop_the_other(env):
    from aiogram.exceptions import TelegramForbiddenError

    receipts, store, session, *_ = env
    session.fail = lambda m: TelegramForbiddenError(m, "blocked") if getattr(m, "chat_id", None) == 111 else None
    await receipts.send(DELIVERY, 10)
    assert [r["tcid"] for r in store.live()] == [222]


async def test_status_change_while_sending_triggers_a_redraw(env):
    receipts, store, session, db, *_ = env
    real = store.receipt_sent

    async def sent_then_ready(*a, **kw):
        out = await real(*a, **kw)
        db.orders[("delivery", ORDER)].update(ready_dispatch_id=10)  # someone tapped Ready on WhatsApp mid-send
        return out

    store.receipt_sent = sent_then_ready
    await receipts.send(DELIVERY, 10)
    assert edits_for(session, 111) and "Marked ready" in text_of(edits_for(session, 111)[-1])


# ---- taps --------------------------------------------------------------------------------------------------------

async def test_takeaway_collected_through_dispatcher(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(TAKEAWAY, None)
    await tap("ord:ELAS-TK-1:t:rdy:0")
    assert any("col" in str(button_data_of(edit)) for edit in session.edits)
    await tap("ord:ELAS-TK-1:t:col:0")
    assert db.orders[("takeaway", "ELAS-TK-1")]["status"] == "completed"
    assert all(row["status"] == "done" for row in store.live())
    assert ("Marked collected", False) in session.answers


async def test_takeaway_collected_rejects_unlinked_telegram_actor(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(TAKEAWAY, None)
    await tap("ord:ELAS-TK-1:t:rdy:0")
    await tap("ord:ELAS-TK-1:t:col:0", user_id=999)
    assert db.orders[("takeaway", "ELAS-TK-1")]["status"] == "pickup_confirmed"
    assert ("You're not an admin for this restaurant any more.", True) in session.answers


async def test_ready_tap_notifies_the_rider_answers_and_redraws_every_copy(env, nudges, inbox_db):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    assert session.answers == [("Marked ready — rider told", False)]
    assert nudges == [("rider", "RIDER01", "Elai")]
    ada, bob = edits_for(session, 111)[-1], edits_for(session, 222)[-1]
    assert "✅ Marked ready by You" in text_of(ada) and "✅ Marked ready by Ada" in text_of(bob)
    assert text_of(ada).startswith(f"Kitchen receipt  /  {ORDER}\nDelivery · Pickup scheduled for")
    assert "Please start preparing now" not in text_of(ada)
    assert [d.split(":")[3] for d in button_data_of(ada)] == ["st", "adj", "adj"]  # Refresh, then +10 / +20
    assert {r["status"] for r in store.live()} == {"ready@13:00"}
    assert inbox_db.rpc_names == ["t_inbox_claim", "t_inbox_finish"]


async def test_second_ready_tap_by_the_other_admin_is_told_and_does_not_nudge_again(env, nudges):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    await tap(f"ord:{ORDER}:d:rdy:0", 222)
    assert session.answers[-1] == ("Already marked ready by Ada", False)
    assert len(nudges) == 1


async def test_plus_ten_moves_the_pickup_and_is_not_cumulative(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    await tap(f"ord:{ORDER}:d:adj:10", 111)
    assert session.answers[-1] == ("Pickup 1:10 PM", False)
    assert "Rider found · ready for pickup at 1:10 PM" in text_of(edits_for(session, 111)[-1])
    assert db.orders[("delivery", ORDER)]["pickup"] == "2026-10-15T12:10:00+00:00"
    await tap(f"ord:{ORDER}:d:adj:10", 111)                                   # same button again: nothing changes
    assert session.answers[-1] == ("Pickup already 1:10 PM", False)
    await tap(f"ord:{ORDER}:d:adj:20", 222)                                   # +20 is over the ORIGINAL pickup, not +30
    assert db.orders[("delivery", ORDER)]["pickup"] == "2026-10-15T12:20:00+00:00"
    last = text_of(edits_for(session, 111)[-1])
    assert "⏰ Pickup: 1:20 PM (moved +20 by Bob)" in last and "(+10)" not in last.split("Items")[0]
    assert {r["status"] for r in store.live()} == {"open@13:20"}


async def test_non_admin_tap_is_refused_and_changes_nothing(env, nudges):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    before = len(session.edits)
    await tap(f"ord:{ORDER}:d:rdy:0", 999)
    assert session.answers == [("You're not an admin for this restaurant any more.", True)]
    assert db.orders[("delivery", ORDER)]["ready_at"] is None and nudges == [] and len(session.edits) == before


async def test_revoked_admin_copy_turns_into_the_locked_view_on_refresh(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    store.destinations = [BOB]            # Ada's invite revoked
    db.telegram_admins.pop(("rest_admin", 111))
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    assert session.answers[-1][1] is True
    ada = edits_for(session, 111)
    assert ada and text_of(ada[-1]).startswith("🔒") and button_data_of(ada[-1]) == []
    assert ada[-1].rich_message is not None and ada[-1].text is None  # a rich copy stays rich: never rich -> plain text
    assert db.orders[("delivery", ORDER)]["ready_at"] is None


async def test_stale_ready_button_after_pickup_is_refused_and_copies_show_picked_up(env, nudges):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    db.orders[("delivery", ORDER)]["inflight"]["status"] = "pickedup"
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    assert session.answers == [("Food already picked up", False)] and nudges == []
    last = edits_for(session, 111)[-1]
    assert "Sam picked up" in text_of(last)
    assert [d.split(":")[3] for d in button_data_of(last)] == ["st"]


async def test_tap_on_a_cancelled_riders_receipt(env, nudges):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    db.orders[("delivery", ORDER)]["inflight"] = None                         # rider cancelled, nobody new yet
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    assert session.answers == [("This order is no longer in progress", False)] and nudges == []
    assert "⚠️ This rider is no longer on the job" in text_of(edits_for(session, 111)[-1])
    assert [r["state"] for r in store.ledger] == ["closed", "closed"]


async def test_repeated_update_is_handled_once(env, nudges):
    receipts, store, session, db, tap, replay = env
    await receipts.send(DELIVERY, 10)
    await replay(f"ord:{ORDER}:d:rdy:0", 111, 555)
    await replay(f"ord:{ORDER}:d:rdy:0", 111, 555)                            # Telegram re-delivers the same update
    assert [c[0] for c in db.calls].count("t_order_ready") == 1 and len(nudges) == 1


async def test_whatsapp_ready_first_then_telegram_tap_loses_and_copies_catch_up(env, nudges):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    won = await restaurant_actions.ready(ORDER, "delivery", WhatsAppActor(ADA_PHONE))
    assert won.result == "ok"
    await tap(f"ord:{ORDER}:d:rdy:0", 222)
    assert session.answers == [("Already marked ready by Ada", False)]
    assert len(nudges) == 1
    assert "✅ Marked ready by Ada" in text_of(edits_for(session, 222)[-1])


async def test_pickup_redraws_the_copy_as_rich_with_the_order_folded_into_order_details(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    copies = {row["tcid"]: row["message_id"] for row in store.live()}
    db.orders[("delivery", ORDER)]["inflight"].update(
        status="pickedup", status_update_dtts="2026-10-15T12:08:00+00:00"
    )
    await receipts.refresh(DELIVERY)
    last = edits_for(session, 111)[-1]
    assert last.rich_message is not None
    above, folded = text_of(last).split("Order details", 1)
    assert "Sam picked up" in above and "13:08" in above
    assert "Restaurant code" in folded and "Chicken Shawarma" in folded
    assert "Chicken Shawarma" not in above
    assert [d.split(":")[3] for d in button_data_of(last)] == ["st"]
    assert {edit.chat_id: edit.message_id for edit in session.edits} == copies

    store.completed.add(ORDER)
    db.orders[("delivery", ORDER)]["inflight"]["status"] = "completed"
    await receipts.refresh(DELIVERY)
    delivered = edits_for(session, 111)[-1]
    assert delivered.message_id == copies[111]
    assert "Delivered" in text_of(delivered).split("Order details", 1)[0]
    assert "13:08" not in text_of(delivered)
    assert button_data_of(delivered) == []
    assert len(all_sends(session)) == len(copies)


async def test_whatsapp_tap_alone_is_caught_by_the_sweep_refresh(env):
    receipts, store, session, db, *_ = env
    await receipts.send(DELIVERY, 10)
    await restaurant_actions.adjust_pickup(ORDER, WhatsAppActor(ADA_PHONE), target="2026-10-15T12:10:00+00:00")
    await receipts.refresh(DELIVERY)                                          # what POST /order-alerts {"receipts": [...]} runs
    assert len(session.edits) == 2 and all("(moved +10 by" in text_of(e) for e in session.edits)
    session.calls.clear()
    await receipts.refresh(DELIVERY)                                          # nothing stale any more: silent
    assert session.calls == []


async def test_downstream_failure_still_records_ready_and_tells_the_admin(env, monkeypatch):
    receipts, store, session, db, tap, _ = env

    async def boom(rider_id, rest_name):
        raise RuntimeError("rider agent down")

    monkeypatch.setattr(restaurant_actions, "_nudge_rider", boom)
    await receipts.send(DELIVERY, 10)
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    text, alert = session.answers[-1]
    assert alert is True and "could not be messaged" in text
    assert db.orders[("delivery", ORDER)]["ready_at"] is not None
    assert "✅ Marked ready" in text_of(edits_for(session, 111)[-1])


async def test_database_failure_answers_with_the_trouble_text_and_changes_nothing(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    db.fail_with = RuntimeError("db down")
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    assert session.answers == [("Sorry, something went wrong on our side. Please try again in a minute.", True)]
    assert session.edits == []


async def test_group_shaped_update_acts_as_the_user_not_the_chat(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    await tap(f"ord:{ORDER}:d:rdy:0", 111, chat_id=-1001234)
    call = [c for c in db.calls if c[0] == "t_order_ready"][0]
    assert call[1]["p_tuid"] == 111 and "p_tcid" not in call[1]
    assert db.orders[("delivery", ORDER)]["ready_by"] == ADA_PHONE


async def test_forged_adjust_minutes_are_refused_without_touching_the_order(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    await tap(f"ord:{ORDER}:d:adj:15", 111)
    assert session.answers[-1][1] is True and db.orders[("delivery", ORDER)]["pickup"] == "2026-10-15T12:00:00+00:00"


# ---- takeaway ----------------------------------------------------------------------------------------------------


async def test_takeaway_receipt_ready_tap_notifies_the_customer(env, nudges):
    receipts, store, session, db, tap, _ = env
    await receipts.send(TAKEAWAY, None)
    sent = [s for s in all_sends(session) if s.chat_id == 111][0]
    assert "Takeaway · Collection scheduled for" in text_of(sent)
    assert button_data_of(sent) == ["ord:ELAS-TK-1:t:st:0", "ord:ELAS-TK-1:t:rdy:0"]  # Refresh, Ready
    await tap("ord:ELAS-TK-1:t:rdy:0", 111)
    assert session.answers == [("Marked ready — customer told", False)] and nudges == [("customer", "ELAS-TK-1", ADA_PHONE)]
    last = edits_for(session, 111)[-1]
    assert "✅ Marked ready by You" in text_of(last) and button_data_of(last) == ["ord:ELAS-TK-1:t:st:0", "ord:ELAS-TK-1:t:col:0"]


async def test_old_card_buttons_still_reach_the_order_cards(env, card_store):
    receipts, store, session, db, tap, _ = env
    order = card_store.add_order(destinations=[ADA])
    card_store.admins = {111: type("A", (), {"label": "Ada", "phone": ADA_PHONE})()}
    await tap(f"ord:{order.order_number}:d:acc:0", 111)
    assert session.answers == [("Accepted — pick a time", False)] and "t_order_ready" not in [c[0] for c in db.calls]


# ---- sequences between the pieces ----------------------------------------------------------------------------------


async def test_a_failed_snapshot_during_refresh_leaves_the_copies_claimed_not_closed_or_replaced(env):
    receipts, store, session, db, *_ = env
    await receipts.send(DELIVERY, 10)
    db.orders[("delivery", ORDER)]["pickup"] = "2026-10-15T12:10:00+00:00"   # the copies are now stale, so refresh claims them
    store.fail_snapshot = True
    before = (len(session.edits), len(session.deleted))
    await receipts.refresh(DELIVERY)
    assert (len(session.edits), len(session.deleted)) == before              # no "no longer available" replacement
    assert {r["state"] for r in store.ledger} == {"taken"}                    # still claimed: the 30 s re-offer retries them
    assert not any(r["state"] == "closed" for r in store.ledger)


async def test_a_delayed_event_for_the_old_rider_does_not_touch_the_current_receipts(env):
    receipts, store, session, db, *_ = env
    db.orders[("delivery", ORDER)]["inflight"] = dict(dispatch_id=11, rider_id="RIDER02", status="assigned")
    await receipts.send(DELIVERY, 11)
    current = {r["tcid"]: r["message_id"] for r in store.live()}
    sends, deletes = len(all_sends(session)), len(session.deleted)
    await receipts.send(DELIVERY, 10)                                          # the old rider's event arrives late
    assert (len(all_sends(session)), len(session.deleted)) == (sends, deletes)
    assert {r["tcid"]: r["message_id"] for r in store.live()} == current


async def test_cancel_then_refresh_then_reassign_deletes_the_cancelled_receipt(env):
    receipts, store, session, db, *_ = env
    await receipts.send(DELIVERY, 10)
    old = sorted((r["tcid"], r["message_id"]) for r in store.live())
    db.orders[("delivery", ORDER)]["inflight"] = None                          # rider cancelled
    await receipts.refresh(DELIVERY)                                           # copies edited to "no longer on the job", ledger closed
    assert store.live() == [] and session.deleted == []
    db.orders[("delivery", ORDER)]["inflight"] = dict(dispatch_id=11, rider_id="RIDER02", status="assigned")
    await receipts.send(DELIVERY, 11)                                          # D35: the new rider's receipt replaces the old ones
    assert sorted(session.deleted) == old
    assert len(store.live()) == 2 and all(r["dispatch_id"] == 11 for r in store.live())


# ---- the rich receipt: refresh and HTML fallback ---------------------------------------------------------------------


async def test_refresh_is_available_before_and_after_ready(env, nudges):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    first = [s for s in all_sends(session) if s.chat_id == 111][0]
    assert "Refresh status" in [button["text"] for button in rich_buttons_of(first.rich_message)]
    await tap(f"ord:{ORDER}:d:rdy:0", 111)
    updated = edits_for(session, 111)[-1]
    assert "Refresh status" in [button["text"] for button in rich_buttons_of(updated.rich_message)]


async def test_status_refresh_only_redraws_stale_copies_and_never_reaches_the_order_card(env, nudges, card_store):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    await restaurant_actions.adjust_pickup(ORDER, WhatsAppActor(ADA_PHONE), target="2026-10-15T12:10:00+00:00")
    before = len(db.calls)
    await tap(f"ord:{ORDER}:d:st:0", 222)
    assert session.answers == [("Up to date", False)]
    assert len(session.edits) == 2 and all("(moved +10 by" in text_of(e) for e in session.edits)
    assert not {c[0] for c in db.calls[before:]} & {"t_order_ready", "t_order_adjust_pickup", "t_order_decide"}
    assert nudges == [] and card_store.calls == []  # the order card's else-branch would have meant "decline"
    session.calls.clear()
    await tap(f"ord:{ORDER}:d:st:0", 999)  # not an admin: the same harmless redraw, nothing changes
    assert session.answers == [("Up to date", False)] and not session.edits
    assert db.orders[("delivery", ORDER)]["ready_at"] is None


async def test_telegram_rejecting_the_rich_form_sends_the_html_receipt_instead(env):
    receipts, store, session, db, tap, _ = env
    refuses_rich = lambda m: isinstance(m, SendRichMessage) or (isinstance(m, EditMessageText) and m.rich_message is not None)  # noqa: E731
    session.fail = lambda m: TelegramBadRequest(method=m, message="rich messages are not supported") if refuses_rich(m) else None
    await receipts.send(DELIVERY, 10)
    html = [c for c in session.calls if isinstance(c, SendMessage) and c.chat_id == 111]
    assert len(html) == 1 and html[0].text.startswith("<b>🍳 Please start preparing now</b>") and html[0].parse_mode == "HTML"
    assert [b.callback_data.split(":")[3] for b in html[0].reply_markup.inline_keyboard[0]] == ["rdy"]
    assert len(store.live()) == 2  # one ledger row per chat, exactly as before
    await tap(f"ord:{ORDER}:d:rdy:0", 111)  # the HTML-form copy keeps working: rich edit rejected, HTML edit used
    assert session.answers[-1] == ("Marked ready — rider told", False)
    last = edits_for(session, 111)[-1]
    assert last.rich_message is None and "✅ Marked ready by You" in last.text

    db.orders[("delivery", ORDER)]["inflight"].update(
        status="pickedup", status_update_dtts="2026-10-15T12:08:00+00:00"
    )
    await receipts.refresh(DELIVERY)
    pickup = edits_for(session, 111)[-1]
    assert pickup.message_id == last.message_id
    assert pickup.rich_message is None
    timeline, details = pickup.text.split("<blockquote expandable>", 1)
    assert "Sam picked up" in timeline and "13:08" in timeline
    assert "Chicken Shawarma" in details


async def test_a_rejected_rich_edit_falls_back_to_the_html_edit(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    session.fail = lambda m: TelegramBadRequest(method=m, message="can't edit this message") if isinstance(m, EditMessageText) and m.rich_message is not None else None
    await restaurant_actions.adjust_pickup(ORDER, WhatsAppActor(ADA_PHONE), target="2026-10-15T12:10:00+00:00")
    await receipts.refresh(DELIVERY)
    html_edits = [e for e in session.edits if e.rich_message is None]
    assert len(html_edits) == 2 and all("(moved +10 by" in e.text for e in html_edits)
    assert {r["status"] for r in store.live()} == {"open@13:10"}


async def test_a_network_error_on_the_rich_send_never_sends_a_second_copy(env):
    receipts, store, session, db, tap, _ = env
    session.fail = lambda m: TelegramNetworkError(method=m, message="timeout") if isinstance(m, SendRichMessage) else None
    await receipts.send(DELIVERY, 10)  # the first send may have been delivered: do not send the HTML form as well
    assert not [c for c in session.calls if isinstance(c, SendMessage)] and store.live() == []


async def test_a_vanished_order_turns_a_rich_copy_into_a_rich_notice(env):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    del db.orders[("delivery", ORDER)]
    await receipts.refresh(DELIVERY)
    assert session.edits and all(text_of(e) == "This order is no longer available." and e.rich_message is not None for e in session.edits)


# ---- Contact customer ('cc', ADR 0026): audited reveal into the tapper's PRIVATE chat only ------------------------------------


class FakeReveal:
    """Stands in for utils_common.order_management.customer_contact (the RPC contract is faked in tests/utils_common/)."""

    def __init__(self):
        self.result = "ok"
        self.reveals: list[tuple[str, int, str]] = []
        self.delivered: list[tuple[int, bool]] = []
        self.fail = False
        self._audit = 40

    async def reveal_contact(self, bot_key, tg_user_id, order_number):
        from utils_common.order_management.customer_contact import CustomerContact, RevealOutcome

        if self.fail:
            raise RuntimeError("db down")
        self.reveals.append((bot_key, tg_user_id, order_number))
        self._audit += 1
        ok = self.result == "ok"
        return RevealOutcome(self.result, self._audit, CustomerContact("Ada <Cust>", "447700900123", "checkout") if ok else None)

    async def reveal_delivered(self, audit_id, delivered):
        self.delivered.append((audit_id, delivered))


@pytest.fixture
def reveal(monkeypatch, env):
    fake = FakeReveal()
    monkeypatch.setattr("channels.telegram.rest_admin.receipts.customer_contact.reveal_contact", fake.reveal_contact)
    monkeypatch.setattr("channels.telegram.rest_admin.receipts.customer_contact.reveal_delivered", fake.reveal_delivered)
    env[1].ordelo_contact.add(ORDER)
    return fake


async def test_contact_button_is_drawn_from_the_snapshot_fact(env, reveal):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    sent = [c for c in session.calls if isinstance(c, SendRichMessage) and c.chat_id == 111]
    assert "ord:ELAS-CEKT-22:d:cc:0" in button_data_of(sent[0])


async def test_tap_sends_name_and_phone_privately_records_delivery_and_leaves_the_receipt_alone(env, reveal):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    before_edits, before_sends = len(session.edits), len(all_sends(session))
    await tap(f"ord:{ORDER}:d:cc:0", 111, chat_id=-500)                      # tapped in the shared kitchen chat
    assert reveal.reveals == [("rest_admin", 111, ORDER)] and reveal.delivered == [(41, True)]
    private = [c for c in session.sends if "+447700900123" in (c.text or "")]
    assert len(private) == 1 and private[0].chat_id == 111                    # the tapper's own chat, never the group
    assert "<b>Ada &lt;Cust&gt;</b>" in private[0].text and private[0].parse_mode == "HTML"
    assert session.answers[-1] == ("Sent to you in a private message", False)
    assert len(session.edits) == before_edits and len(all_sends(session)) == before_sends + 1   # no redraw, no other send


async def test_blocked_private_chat_is_recorded_not_delivered_and_never_falls_back_to_the_shared_chat(env, reveal):
    receipts, store, session, db, tap, _ = env
    await receipts.send(DELIVERY, 10)
    from aiogram.exceptions import TelegramForbiddenError
    session.fail = lambda m: TelegramForbiddenError(method=m, message="bot was blocked by the user") if isinstance(m, SendMessage) else None
    await tap(f"ord:{ORDER}:d:cc:0", 111, chat_id=-500)
    assert reveal.delivered == [(41, False)]
    assert session.answers[-1] == ("Open a private chat with this bot, then tap again.", True)
    assert [c.chat_id for c in session.calls if isinstance(c, SendMessage)] == [111]   # only the failed private attempt


@pytest.mark.parametrize("result,toast,alert", [
    ("not_authorised", "You're not an admin for this restaurant any more.", True),
    ("not_ordelo", "Contact details are not available for this order.", True),
    ("no_receipt", "Contact details are available once the receipt has been sent.", True),
    ("expired", "Contact details are no longer available for this order.", True),
    ("no_contact", "This order has no phone number on file.", True),
    ("not_found", "This order is no longer available.", False),
])
async def test_every_refusal_is_a_short_toast_and_sends_nothing(env, reveal, result, toast, alert):
    receipts, store, session, db, tap, _ = env
    reveal.result = result
    await tap(f"ord:{ORDER}:d:cc:0", 111)
    assert session.answers == [(toast, alert)]
    assert session.sends == [] and session.edits == [] and reveal.delivered == []


async def test_database_failure_answers_trouble_and_sends_nothing(env, reveal):
    receipts, store, session, db, tap, _ = env
    reveal.fail = True
    await tap(f"ord:{ORDER}:d:cc:0", 111)
    assert session.answers[-1][1] is True and session.sends == [] and reveal.delivered == []


async def test_a_redelivered_update_reveals_once_but_a_second_deliberate_tap_is_a_new_reveal(env, reveal):
    receipts, store, session, db, tap, replay = env
    await replay(f"ord:{ORDER}:d:cc:0", 111, 700)
    await replay(f"ord:{ORDER}:d:cc:0", 111, 700)                             # Telegram re-delivers the same update
    assert len(reveal.reveals) == 1
    await replay(f"ord:{ORDER}:d:cc:0", 111, 701)                             # the admin taps again on purpose
    assert len(reveal.reveals) == 2 and [d for d in reveal.delivered] == [(41, True), (42, True)]


def test_failed_receipt_status_is_terminal_and_says_not_completed():
    from channels.telegram.rest_admin.receipts.model import Receipt, ReceiptFacts
    from channels.telegram.rest_admin.order_cards.model import Viewer

    facts = ReceiptFacts(
        order_number=ORDER, order_type="delivery", rest_name="Elas", rest_code=12,
        pickup_at=None, pickup_initial=None, pickup_adjusted_by=None,
        ready_at=None, ready_by=None, rider_id="R1", rider_name="Sam",
        customer_address=None, customer_phone=None, items=(), small_order_fee=None,
        total=10.0, notes=None, pay_at_restaurant=False, completed_at=None,
    )
    receipt = Receipt("failed", facts)
    view = receipt.view(Viewer(authorised=True, shared=False, phone="447700900001"))
    assert view.terminal is True
    assert receipt.phase == "handed_over"
    assert "Delivery not completed" in view.text
    assert view.keyboard is None
