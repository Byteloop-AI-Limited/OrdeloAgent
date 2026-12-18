# Burger Nation simulated offer on the Telegram rider bot

> **Superseded (2026-12-17) by [telegram-rider-sim-offer.md](telegram-rider-sim-offer.md)**, which adds reminders, survey storage and headers on real cards.

Plan only, nothing implemented yet. Date: 2026-12-16. Companion to [the WhatsApp simulation plan](whatsapp-rider-simulation-bnat.md).

## Goal

Send the same fake BNAT offer that [`fake_dispatch_bnat.py`](../notebooks/db_queries/fake_dispatch_bnat.py) sends on WhatsApp to riders on **ByteloopRidersBot**. It should look the same as a real Telegram offer, with ✅ Accept and ❌ Decline buttons.

When a Telegram rider taps a button, the bot gives a different answer from the WhatsApp one ("moved to Telegram"). The answer says the job has already been taken by another rider.

As on WhatsApp, a tap writes nothing: no order, dispatch, shift, rider, invite or `t_inbox` row.

## What exists today (verified)

| Piece | Where | Note |
| --- | --- | --- |
| WhatsApp sim sender | `notebooks/db_queries/fake_dispatch_bnat.py` | `SimulatedOffer` dataclass, template `wa_order_sim`, payloads `CallbackButtonData(action=/simOrderAccept\|/simOrderDecline)` |
| WhatsApp sim callback | `watomation/on_callback_wa_handler.py:74-115` (`_sim_order_action`, `IS_SIM_ORDER_RESPONSE`, `handle_sim_order_response`), registered `watomation/fapp_ordelo_agent.py:241` | Replies `SIM_ORDER_TELEGRAM_REPLY` with an Open Telegram button. Stays unchanged. |
| Real Telegram offer render | `ordelo/rider_messaging/offers.py:20` `job_offer(row, dispatch_id)` → `TelegramRiderMessenger.offer_job` `ordelo/rider_messaging/telegram.py:158` | HTML body = `<b>header</b>\n` + `wa_to_html(text)`; keyboard `rider_offer_kb(dispatch_id)` `channels/telegram/keyboards.py:79` |
| Real offer tap | `RiderOffer` `ro1:<dispatch_id>:a\|d` `channels/telegram/callbacks.py:67` → `on_offer_tap` `channels/telegram/rider/jobs.py:91` | Uses `process_once` (writes `t_inbox`), `rider_links.profile`, `dispatch_channel`, `respond_to_offer` |
| "Taken" wording already exists | `CLOSED_TEXT["taken"] = "❌ Taken by another rider · <b>{order}</b>"` `ordelo/rider_messaging/telegram.py:47`; `offer_closed(ref, order, reason)` `:165` | `offer_closed` only edits the message and removes the buttons, with no database access. It's what a real rider sees when they lose a race. |
| Precedent for a fake offer | `/demo` `ordelo_surveys/demo/rider/render.py:106-120` | Calls the real `job_offer` with the same formatting and swaps the callbacks to `dm1` |
| Rider → chat id | `rider_master(rider_id, channel, tcid)`. `rider_id` is the phone number (`ordelo_datamodels/core/rider_master.sql:30`). Private reader `ordelo/rider_messaging/factory.py:62` `_rider_row` | Do **not** use `for_rider()`. It silently falls back to WhatsApp. |
| Bot outside FastAPI | `config.tgram_setting.rider_bot` (`:154`, may be `None`); `ordelo_surveys/cli.py:53` `_bot("rider")` | Sends use HTML parse mode |
| Rider router order | `channels/telegram/rider/router.py:331-350` | Survey → demo → dashboard → jobs → availability → location → fallback. No router-wide auth or inbox middleware. |

Already broken: `pytest tests/watomation/test_fake_dispatch_bnat.py` gives 3 errors. The test splits the notebook on `# %% Preview\n` and `# %% Send one marketing message\n`, but the notebook cells are now named `# %% Preview all recipients` and `# %% Send one marketing message per rider`.

## Why not reuse `ro1` with a fake dispatch id

A fake id could collide with a real `delivery_dispatch.id`. The tap would then go into `respond_to_offer` against a real order.

Even without a collision, `ro1` runs `process_once`, which writes a `t_inbox` row, plus two lookups. The result would be "This job is no longer available", not the wording we want.

The sim gets its own prefix, which carries no dispatch id.

## Design

1. **One shared, importable sim module.** pywa and aiogram can't share a handler function, so "same callback handler" becomes one mirrored contract. Both channels get both actions, make zero database, RPC or inbox calls, and differ only in the reply text. Move `SimulatedOffer` out of the notebook into `ordelo/rider_messaging/sim_offer.py` so both notebooks and the tests import it.
2. **New callback** `SimOffer` with prefix `so1`, packed as `so1:<suffix>:a|d`, e.g. `so1:TKST:a`, about 10 bytes. The suffix is only used for display. It is validated as `^[A-Z0-9]{1,8}$` and HTML-escaped. It grants nothing.
3. **Stateless handler.** Answer the callback, then edit the offer in place with the existing `TelegramRiderMessenger(query.bot, chat_id).offer_closed(ref, "BNAT-<suffix>-07", reason)`:
   - Accept → `"taken"`: **❌ Taken by another rider · BNAT-TKST-07**
   - Decline → `"declined"`: **Declined · BNAT-TKST-07**

   Editing removes the buttons, so a second tap can't happen. Retried webhooks only hit "message is not modified", which `offer_closed` already swallows. There's no `process_once`, no `rider_links` and no RPC. The log line holds the action and order number only.
4. **Telegram-only sender notebook.** It looks up `rider_master` by phone and fails closed for riders without a `tcid`. The preview shows linked or not linked for each rider. The send skips riders who aren't linked and reports them.

## Code map

### New files

| File | Contents |
| --- | --- |
| `ordelo/rider_messaging/sim_offer.py` | `SimulatedOffer` moved verbatim from the notebook, with `template_values()` kept as the WhatsApp-only check (PM, noon to midnight, suffix rules).<br>New property `order_number`, which gives `f"BNAT-{suffix}-07"`.<br>New `job_row(on: date \| None = None) -> dict`, the fake row for `job_offer`:<br>• `pickup_time`: a London-aware datetime for today<br>• `distance`, `rider_payout`<br>• `rest_name="Burger Nation"`, `rest_address="261 High St. Orpington BR6 0NW"`<br>• `customer_name`, `customer_address=f"{street}, Orpington {postcode}"`<br>• `order_number`, `vehicle_type="car"`<br>New `telegram_offer_html(offer) -> str`, which calls `job_offer(offer.job_row(), 0)` and formats it like `offer_job`.<br>Constants `SIM_SUFFIX_RE` and `SIM_RESTAURANT`. Module docstring names both callers. |
| `channels/telegram/rider/sim_offer.py` | `on_sim_offer_tap(query, callback_data: SimOffer)`: <br>• answers through `answer_quietly(query)`<br>• works out `chat_id` and `ref = tg_ref(chat_id, message_id)` when `query.message` is a `Message`; otherwise it only shows an alert (the message is too old to edit)<br>• calls `offer_closed(ref, order, "taken" if a == "a" else "declined")`<br>• logs `telegram[rider]: sim offer <order> tap=<a>`<br>`build_sim_offer_router()` returns a new `Router(name="rider_sim_offer")` with `callback_query.register(on_sim_offer_tap, SimOffer.filter())`. The docstring states that the handler writes nothing. |
| `notebooks/db_queries/fake_dispatch_bnat_tg.py` | `# %%` cells, in order:<br>1. **Setup**: import `SimulatedOffer`, `telegram_offer_html`, `sim_offer_kb` and `normalize_phone`. `rider_bot` must not be `None`.<br>2. **Inputs**: `recipients` as `(name, phone)` and `offer`.<br>3. **Lookup**: one read-only `client_ordelo.table("rider_master").select("rider_id, channel, tcid").in_("rider_id", phones)` wrapped in `asyncio.to_thread`.<br>4. **Preview**: masked phone `••••1234`, channel, linked yes/no, rendered HTML. Makes zero sends.<br>5. **Send**: for linked riders only, `await rider_bot.send_message(tcid, html, reply_markup=sim_offer_kb(suffix), parse_mode="HTML")`. Handles `TelegramRetryAfter` and `TelegramForbiddenError` (rider blocked the bot) per rider and prints the message id.<br>Keep the committed recipient list empty or limited to the test rider. |
| `tests/channels/telegram/test_rider_sim_offer.py` | Dispatcher-level tests with the rider dispatcher plus `callback_update` and `RecordingSession` from `tests/channels/telegram/conftest.py` (pattern: `test_rider_jobs.py`):<br>• Accept gives `editMessageText` with the "taken" text and no markup, plus `answerCallbackQuery`<br>• Decline gives the "declined" text<br>• a "not modified" retry is swallowed<br>• `process_once`, `rider_links.profile`, `dispatch_channel` and `respond_to_offer` are patched to **raise if called**<br>• a bad suffix or unknown action does not match<br>• `ro1` still routes to `on_offer_tap`<br>• the packed data stays under 64 bytes |
| `tests/ordelo/rider_messaging/test_sim_offer.py` | `job_row` values, `order_number`, and `telegram_offer_html` containing the header, the pickup "PM" time from `fmt_uk_time`, `BNAT-TKST-07` and `car`. The WhatsApp `template_values()` results are unchanged. |
| `tests/watomation/test_fake_dispatch_bnat_tg.py` | Execs the notebook cells with a fake bot and a fake `client_ordelo`:<br>• setup and preview make zero sends<br>• send goes to linked riders only, with the right `chat_id`, the `so1` keyboard and HTML<br>• riders without a `tcid` are reported and skipped<br>• a `Forbidden` for one rider doesn't stop the rest |

### Modified files

| File | Change |
| --- | --- |
| `channels/telegram/callbacks.py` | Add `class SimOffer(CallbackData, prefix="so1")` with `o: str` (the suffix) and `a: Literal["a", "d"]`. The docstring says it carries no authority and no dispatch id. `so1` is free: existing prefixes are inv, ord, rsu, ris, ro1, rj1, ri1, rc1, rr1, rp1, ac1, ap1, sa1, sv1, dm1 and scratch. |
| `channels/telegram/keyboards.py` | Add `sim_offer_kb(suffix) -> InlineKeyboardMarkup`. It uses the same labels and layout as `rider_offer_kb` (✅ Accept / ❌ Decline, `adjust(2)`) but carries `SimOffer` data. |
| `channels/telegram/rider/router.py` | Import `build_sim_offer_router` and add `router.include_router(build_sim_offer_router())` just before `build_jobs_router()`. Order isn't critical because the filter is distinct, but it keeps it next to offers. |
| `ordelo/rider_messaging/telegram.py` | *Optional*: extract a pure `offer_html(offer: JobOffer) -> str` from `offer_job`, then reuse it in `offer_job`, `demo/rider/render.py:111` and `sim_offer.telegram_offer_html`. Without it, sim copies the two-line format the way the demo already does. |
| `notebooks/db_queries/fake_dispatch_bnat.py` | Replace the inline `SimulatedOffer` with `from ordelo.rider_messaging.sim_offer import SimulatedOffer`. WhatsApp sending is unchanged. |
| `tests/watomation/test_fake_dispatch_bnat.py` | Fix the cell markers (`# %% Preview all recipients`, `# %% Send one marketing message per rider`) or import `SimulatedOffer` from the module. This fixes the existing 3 errors. |
| `watomation/on_callback_wa_handler.py` | **No change.** Optionally add a one-line comment that points to the Telegram counterpart. |
| `docs/telegram-layer.md` | Rider bot rows: add `so1:<suffix>:a\|d` to the callbacks row (`:89`), and add a `rider/sim_offer.py` row saying it is stateless, writes no inbox row, and edits the offer to "taken" or "declined". Add a change-log entry. |
| `docs/telegram-layer.html` | Same rows and change log in the companion. |
| `plans/whatsapp-rider-simulation-bnat.md` | One-line cross-reference to this plan. |

No SQL, RPC, table or migration changes, so `drift_check` and `build_guide` are not needed.

## Order of work

1. Add `sim_offer.py` and move `SimulatedOffer`, then fix the WhatsApp notebook test markers. Gate: `pytest tests/watomation/test_fake_dispatch_bnat.py` passes.
2. Add `SimOffer`, `sim_offer_kb`, the handler module and its router mount, plus the dispatcher tests.
3. Add the Telegram notebook and its test.
4. Update the docs.
5. Run `ruff check .` and `pytest tests/channels/telegram tests/watomation tests/ordelo -q`.

## Deploy before send (hard constraint)

The notebook sends with the rider bot token, so each tap goes to wherever **the rider bot's webhook** points. If that host runs the old code, `so1` taps match no handler and riders see a spinner that never stops.

- Check the host with `notebooks/telegram/tgram_setup_bot.py` (`BOT_KEY = "rider"`) or `build_bot(tgram_rider_settings).get_webhook_info()`. The restaurant bot was found on `rider-agent.ordelo.app` (prod) on 2026-12-16, and the rider bot is probably there too.
- Deploy the handler to that host **before** running the send cell. Restarting `rider-agent-test` does not reach it.

## Verification

Follow the [Telegram verification loop skill](../.claude/skills/telegram-vertification-loop/SKILL.md):

1. Offline tests as above.
2. After the deploy, send to the test rider `447448440754` **only**, tap Accept, and confirm the card changes to **❌ Taken by another rider · BNAT-<suffix>-07** with its buttons gone.
3. Send a second card and tap Decline.
4. Check the webhook host's logs for `sim offer ... tap=a|d`.
5. Do a read-only check that the test rider's `rider_master`, `t_inbox` and dispatch rows are unchanged.
6. Only then fill in the real recipients.

## Open questions for the owner

1. **Accept reply.** The plan edits the offer in place to the existing "❌ Taken by another rider · BNAT-…" text, the one real riders see. Alternatives are a popup alert or a new chat message, or your own wording such as "Sorry, this job has already been taken by another rider."
2. **Decline reply.** The plan uses "Declined · BNAT-…" (the real wording). The alternative is the same "taken" text for both buttons, as WhatsApp does.
3. **Recipients.** The plan sends to anyone with a `tcid`. Should it also require `channel = 'telegram'`?
4. **Recording taps.** The plan logs only, like WhatsApp. If you want a report of who accepted, that needs a table and an RPC, which is out of scope here.
5. **Label.** The WhatsApp sim is not marked as simulated. Keep the Telegram card unmarked as well?
