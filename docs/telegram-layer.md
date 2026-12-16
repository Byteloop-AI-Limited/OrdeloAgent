# Telegram layer — how OrdeloAgent talks to Telegram

Living document: **add to it every time the Telegram layer changes** (see [Change log](#change-log)). Companion: [interactive guide](telegram-layer.html) (same content, with a clickable request flow, file map and DB-to-code cross-reference). Decisions: [ADR 0011](adr/0011-telegram-operations-messaging-stays-in-ordeloagent.md) and its 15 October 2026 amendment. Plan: [plans/telegram-rest-admin-scaffold-plan.md](../plans/telegram-rest-admin-scaffold-plan.md). Vocabulary: [CONTEXT.md](../CONTEXT.md) ("Restaurant-admin bot", "Telegram invite", "Telegram identity").

Last reviewed: 15 October 2026. This is a code review, not a live audit of Telegram, Supabase or AWS.

## 1. What it is

OrdeloAgent's existing FastAPI service also receives Telegram webhooks. One **bot** per audience (the restaurant-admin bot, key `rest_admin`, and the rider bot `@ByteloopRidersBot`, key `rider`, optional at start-up) shares one set of building blocks:

- **Settings** per bot, from the AWS secret, built once at import (`config/tgram_setting.py`). Token and webhook secret are **required**: the service refuses to start without them.
- **Registry** of bots (`channels/telegram/bots.py`), each with its own aiogram `Bot` and its own `Dispatcher` and router tree.
- **One thin webhook route** (`watomation/routers/telegram_webhook.py`): checks the secret header, feeds the update to the right bot's dispatcher, always answers 200.
- **Deterministic handlers** (`channels/telegram/rest_admin/router.py`): commands and buttons, no LangGraph agent.
- **Database-backed logic behind RPCs** (`channels/telegram/invites.py` calls functions defined in `ordelo_datamodels/telegram/t_invites.sql`). See [section 5](#5-the-design-pattern-to-reuse-rpc-owns-the-logic-one-python-wrapper-per-domain).

`tgram_starter/` (the standalone starter kit) is kept unchanged for later reference. Nothing imports it.

## 2. Request flow (a restaurant admin links to the bot)

```
Telegram ──POST /telegram/rest-admin/webhook──▶ Cloudflare tunnel / load balancer ──▶ FastAPI
  watomation/routers/telegram_webhook.py
    1. find the bot by URL slug            channels/telegram/bots.py  find_by_slug()
    2. compare X-Telegram-Bot-Api-Secret-Token (constant time)       403 if wrong, 404 if no such bot
    3. validate the Update, answer 200 at once, and run the handler (25 s timeout) in a BackgroundTask so a slow Telegram call cannot stall the bot's later updates; updates may now run concurrently
    4. dp.feed_update(bot, update)         aiogram Dispatcher for THIS bot only
         channels/telegram/rest_admin/router.py
           /start          → admin_links.profile() → RPC t_admin_profile → "You're linked" or "Share my phone number"
           contact share   → contact.user_id == from_user.id → inbox.process_once() → admin_links.link() → RPC t_admin_link
           /whoami         → admin_links.profile() → RPC t_admin_profile
           (legacy, TRANSITION: /start <code> and invite Yes → invites.* → t_invite_* RPCs; removed in P3)
    5. always return {"ok": true}          Telegram retries non-2xx, so failures are logged, not raised
```

The webhook route does not contain business logic. Per-bot objects are created in the FastAPI lifespan (`watomation/fapp_ordelo_agent.py`: `app.state.telegram_bots = default_registry()`, `close_registry()` on shutdown). The app **never** calls `set_webhook` or `delete_webhook`; that is an explicit operator step (notebook cell 4).

## 3. File map

| Area | File | What it does |
|---|---|---|
| Settings | `config/tgram_setting.py` | `TgramBotSettings.for_bot("rest_admin", agent_env)` reads `tgram_rest_admin_*` keys; `build_bot()`; module values `tgram_rest_admin_settings`, `rest_admin_bot` (re-exported from `config/__init__.py`) |
| DB clients | `config/pg_setting.py` | `client_ordelo` (anon key) and `client_ordelo_service` (service-role key, used by `invites.py`) |
| Registry | `channels/telegram/bots.py` | `TelegramBot` (settings + bot + dispatcher + `cards`), `build_registry`, `default_registry`, `find_by_slug`, `close_registry`, `DISPATCHER_FACTORIES` (one factory per bot key) |
| Errors | `channels/telegram/errors.py` | Dispatcher error handlers (ignores stale/too-old callback queries) |
| Callback data | `channels/telegram/callbacks.py` | `InviteDecision` (`inv:<code>:y\|n`), `OrderAction` (`ord:<order>:d\|t:acc\|dec\|pk:<minutes>`), the 64-byte limit check |
| Keyboards | `channels/telegram/keyboards.py` | `invite_confirm_kb(code)`; `contact_request_kb()` (unused for now, kept for the later phone-verified flow) |
| Decision rule (shared) | `utils_common/order_management/restaurant_decision.py` | `decide`, `set_pickup`, `describe`: thin wrappers over `restaurant_order_decide` / `restaurant_order_set_pickup`. Used by the WhatsApp handlers; Telegram reaches the same SQL through `t_order_decide` / `t_order_set_pickup` (`CardStore.decide` / `set_pickup`) |
| Inbox | `channels/telegram/inbox.py` | `claim`, `finish` and `process_once`: selected handlers opt into at-most-once handling per `(bot_key, update_id)`. A failed claim runs the handler (fail open); a duplicate skips it. |

| Order cards | `channels/telegram/rest_admin/order_cards/` | `OrderCards(bot, bot_key)` with `remind(order, n, of)`, `refresh(order)` and `tap(query, action)`; public names `OrderCards`, `OrderRef`. `model.py` is pure (immutable `Card` changed by events, every text, button and toast), `store.py` (`CardStore`: the RPCs), `io.py` (`TelegramIO`: send / edit / delete and Telegram error mapping). Delivery `pickup_set` / `auto_accepted` cards carry the hold instruction from `kitchen_instructions`; takeaway never holds. Cards stay terminal; the receipt is the start signal (ADR 0015) |
| Order buttons | `channels/telegram/rest_admin/orders.py` | `build_orders_router()`: ONE handler, `OrderAction.filter()` → `order_cards.tap(query, callback_data)`; included by `router.build_router()`; `order_cards` is injected from `dp["order_cards"]` |
| Scratchpad | `channels/telegram/rest_admin/scratchpad.py` | Removable `/eg` menu (alias `/scratchpad`) with 31 private-chat examples, including a Salisbury Mini App launcher, structured receipts, coloured/disabled actions, expandable progress, embedded pickup controls and four "latest status since you last looked" patterns. Mounted before the main router in `bots.py`; no business RPCs. |
| Kitchen receipts | `channels/telegram/rest_admin/receipts/` | `Receipts(bot, bot_key)` with `send(order, dispatch_id)`, `refresh(order)` and `tap(query, action)` (Ready / +10 / +20). `model.py` is pure (`Receipt`, `view(viewer)`, toasts, status keys), `store.py` (`ReceiptStore`: the RPCs); sending and editing reuse `order_cards/io.TelegramIO` Rich form: every receipt is sent and redrawn as a Telegram rich message (vertical text timeline, collapsed while cooking and visible after handover with the receipt folded into "Order details"; kitchen actions remain accessible; groups use the same form). `order_cards/io.py` falls back to the HTML text + keyboard only when Telegram definitively rejects the rich form (BadRequest), never on a timeout, so no receipt is sent twice. A tap on the badge (`a=st`) only redraws the copies. No seen-state is stored. While `open`, both rich and HTML forms begin “🍳 Please start preparing now”, with the current pickup/collection time; Ready restores the existing heading. No SQL change. Order cards and notices use HTML. |
| Plain notices | `channels/telegram/rest_admin/notices.py` | `Notices.send(rest_ref, text_html, notice=, order=, reply_to=)`: auto-accepted (delivery hold), auto-declined, no rider found (every delivery, including configured auto-accept), rider alert, delivered, feedback. Destinations and reply target from `t_notice_targets`, audit row from `t_notice_sent`; never raises, each chat isolated |
| Notifier (both channels) | `utils_common/notify/restaurant_notifier.py` | `notify(notice)` sends a restaurant-facing notice to WhatsApp (`wa_senders`) and Telegram at once; `KitchenReceipt`, `TakeawayReceipt`, `AutoAccepted`, `RiderAlert`, `DeliveryCompleted`, `Feedback`; never raises; test seam `use_adapters` |
| Kitchen instruction (shared) | `utils_common/order_management/kitchen_instructions.py` | Pure `hold`, `start`, `no_rider` instructions shared by both channels; status/events still decide when (ADR 0015) |
| Kitchen actions (shared) | `utils_common/order_management/restaurant_actions.py` | `ready`, `adjust_pickup`: thin wrappers over `restaurant_order_ready` / `restaurant_order_adjust_pickup` (WhatsApp) and `t_order_ready` / `t_order_adjust_pickup` (Telegram); the rider / customer follow-up runs only on `ok` |
| Order alerts route | `watomation/routers/telegram_order_alerts.py` | `POST /telegram/rest-admin/order-alerts`, called by `job_t_order_alerts()` and `job_t_receipt_refresh()`: 503 without a bot (checkpoints stay pending), otherwise 200 and background `remind` / `refresh` (cards) and receipt `refresh` |
| **DB access** | `channels/telegram/invites.py` | `preview_invite`, `claim_invite`, `linked_restaurants`: thin async wrappers over the three RPCs |
| Restaurant-admin bot | `channels/telegram/rest_admin/router.py` | `build_router()` returns a NEW router per call; `/start`, `/help`, `/whoami`, the Yes/No callback, a text fallback |
| | `channels/telegram/rest_admin/commands.py` | command menu and help text; `/demo` ("Practice order") sits after `/manage`, in the default and admin-and-ops menus and in `/help`, not in the ops-only menu |
| | `ordelo_surveys/demo/restaurant/router.py` | `/demo`: the practice order (guided demo, restaurant adapter on the shared engine `ordelo_surveys/demo/engine.py`), included by `build_router()` before the text fallback. Guide: [telegram-surveys.md](telegram-surveys.md#restaurant-demo) |
| Webhook | `watomation/routers/telegram_webhook.py` | `POST /telegram/{bot_slug}/webhook` |
| App wiring | `watomation/fapp_ordelo_agent.py` | lifespan builds and closes the registry; `include_router(telegram_webhook.router)` |
| **Database** | `ordelo_datamodels/telegram/t_invites.sql` | `t_invites` table, `t_invites_shareable` view, the three RPC functions, grants, operator SQL. **The one place that defines the invite database objects** |
| | `ordelo_datamodels/restaurant_admin/restaurant_order_decision.sql` | `delivery_summary_status_check` now allows `'declined'` (R1-a), `restaurant_admin_label`, `restaurant_order_decide`, `restaurant_order_set_pickup`, and the Telegram wrappers `t_order_admin_phone`, `t_order_decide`, `t_order_set_pickup` (D14 authorisation) |
| | `ordelo_datamodels/telegram/t_inbox.sql` | `t_inbox` table, `t_inbox_claim`, `t_inbox_finish`, grants |
| | `ordelo_datamodels/telegram/t_order_alerts.sql` | `t_order_alerts` (schedule), `t_sent_messages` (ledger), the card functions, `job_t_order_alerts()` (the 5 s sweep), `t_housekeeping()`, config rows, operator `cron.schedule` lines |
| | `ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql` | Phases 7-8: Ready / adjust-pickup columns on the summaries, the shared RPCs `restaurant_order_ready` / `restaurant_order_adjust_pickup`, their `t_` wrappers, the receipt functions (`t_receipt_status`, `t_receipt_snapshot`, `t_receipt_sent`, `t_receipts_stale`, `t_receipts_take`), the notice functions (`t_notice_targets`, `t_notice_sent`) and `job_t_receipt_refresh()` (the second 5 s sweep) |
| | `ordelo_datamodels/test_support/test_restaurant_notices.sql` | fake-row script for the live check: `STRK-TEST-*` orders in town `dummy`, one stage per notice; guide: `docs/live-order-test-harness.md` |
| | `ordelo_datamodels/migrations/drop_tgram_invites.sql` | cleanup of the old `tgram_` names (run once before the `t_` migration) |
| Operations | `notebooks/telegram/tgram_setup_bot.py` | select `BOT_KEY` in the first cell (`rest_admin` or `rider`); token check, set/verify the selected webhook (`allowed_updates` from its handlers), set its command menu, smoke tests |
| | `notebooks/telegram/tgram_scratchpad.py` | select `BOT_KEY` in the first cell; send/edit/reply experiments (rich text button demo is restaurant-admin only) |
| Tests | `tests/config/test_tgram_setting.py` | settings, fail-fast, secret hygiene |
| | `tests/channels/telegram/` | `conftest.py` (RecordingSession, `FakeInviteDb` that mimics the RPC contract), `test_bots.py`, `test_invites.py`, `test_rest_admin_router.py` |
| | `tests/channels/telegram/test_inbox.py` | `FakeInboxDb` (conftest) mimics the inbox RPCs: duplicate skipped, failed/cancelled handler recorded, fail-open |
| | `tests/channels/telegram/test_order_card_model.py`, `test_order_cards.py` | the pure card model (transitions, views per viewer, toasts) and `remind` / `refresh` against `FakeCardStore` (conftest, mimics the card RPCs) + `RecordingSession` |
| | `tests/channels/telegram/test_order_taps.py`, `test_order_card_store.py` | taps through a real `Dispatcher` (accept / decline / pickup / refused / revoked / group-shaped / duplicate delivery) and the `CardStore` RPC contract |
| | `tests/watomation/routers/test_telegram_order_alerts.py` | 503 without a bot, background calls, payload validation |
| | `tests/channels/telegram/test_receipt_model.py`, `test_receipts.py`, `test_notices.py`, `fake_receipt_store.py` | the pure receipt (text, buttons, 4096 cut), receipt taps through a real `Dispatcher` against `FakeActionsDb` (WhatsApp vs Telegram race), and plain notices (reply targets, isolation, audit) `rich_view.py` reads a rich message back as text and buttons for the tests (badge colours, flow, fallback rules, tap-to-refresh). |
| | `tests/utils_common/test_restaurant_notifier.py`, `tests/utils_common/order_management/` | the notifier (both channels, one failing alone, the exact WhatsApp calls) and `restaurant_actions` against `FakeActionsDb` (`tests/fixtures/fake_restaurant_actions.py`) |
| | `tests/sql/test_restaurant_ready_adjust_notices_sql.py`, `test_restaurant_notices_script_sql.py` | the migration (first Ready wins, +N relative to the original pickup, status keys, destinations, races) and the fake-row script, in the isolated database |
| | `tests/sql/` | isolated-database tests of the migrations (skipped without `ORDELO_TEST_DB_URI`; local throwaway Postgres only) |
| | `tests/watomation/routers/test_telegram_webhook.py` | 404 / 403 / invalid update / handler failure still 200 / retried update handled once |
| **Rider bot** (R1, R4) | `channels/telegram/rider/router.py`, `rider/commands.py` | `@ByteloopRidersBot` (bot key `rider`, webhook `/telegram/rider/webhook`): `/start` onboarding by shared phone (contact.user_id must equal from_user.id), town / vehicle buttons, `/help`, `/whoami`, `/job`, unknown-command fallback (a sub-router included last); ops alerts through `WALogger`. Registered only when configured (`config.rider_bot`, D54). See ADR 0011, Amendment 3. |
| | `channels/telegram/rider/jobs.py` (R4) | offer taps `ro1:` → `dispatch_actions.respond_to_offer` then the offer is edited in place; job-card taps `rj1:<dispatch>:pk\|dr\|cc` → the rider agent with the same words a WhatsApp tap sends; `rj1:<d>:cx` → forced `request_cancel_confirmation` (no LLM), the card swaps to Yes/No; `rc1:` Yes → `cancel_delivery_before_pickup`, No/expired → the restoreCard node; `rr1:<d>:<code>` → `cancel_reasons.record` (no agent, no thread), then the tapped reason message is edited to "Thanks, noted: <label>" without buttons; `ri1:<d>:<rev>` → `rider_instructions.acknowledge` then the customer event `rider_instructions_acknowledged` and the button removed (wa-support phase 4); `/job`; text from a linked rider with an open Telegram job → the agent in the background (25 s webhook budget); a WhatsApp job → "please reply there". Authorised by `tuid` → `rider_id`, dispatch must be the rider's |
| | `channels/telegram/rider_links.py` | `link`, `set_profile`, `choices`, `profile`: thin wrappers over the `t_rider_*` RPCs |
| | `channels/telegram/callbacks.py`, `keyboards.py` | `RiderSignup` (`rsu:t\|v:<value>`), `RiderOffer` (`ro1:<dispatch_id>:a\|d`), `RiderJobAction` (`rj1:<dispatch_id>:pk\|dr\|cc\|cx`), `RiderCancelConfirm` (`rc1:<d>:<token>:y\|n`), `RiderCancelReason` (`rr1:<d>:<code>`), `RiderInstructionAck` (`ri1:<dispatch>:<revision>`, the 👍 Got it on the updated-instructions Heads up message; tests `tests/channels/telegram/test_rider_instruction_ack.py`; other tests `tests/channels/telegram/test_rider_jobs.py`); `rider_choice_kb`, `rider_offer_kb`, `rider_job_card_markup(view)`, `rider_cancel_confirm_kb`, `rider_cancel_reason_kb(dispatch_id, reasons)`, `location_request_kb` |
| Rider messaging | `ordelo/rider_messaging/` | `RiderMessenger` interface (`say`, `send_place`, `request_location`, `send_contact`, `mark`, `job_card(view)`, `update_job_card(ref, view, resend)`, `instructions_updated(view, reply_to)` (phase 4: the new Heads up message under the card, with the 👍 Got it on Telegram), `ask_cancel_reason(dispatch_id, order_number, reasons)`, `confirm_cancel`, `offer_job`, `offer_closed`), WhatsApp adapter (byte-identical pywa calls), Telegram adapter (HTML, reactions, edit-in-place: it edits the job card in place; WhatsApp cannot edit the card, so `update_job_card` is a no-op there; `ask_cancel_reason` sends ONE new message with the reason buttons / list), `for_rider()`, `for_dispatch()` / `dispatch_channel()` (the dispatch's channel, D44), `for_thread()`, `use_messenger()`, recording fake. The rider agent's run context holds a messenger instead of `wa_client` (R3) |
| | `ordelo/rider_messaging/job_card.py` | the job card as a pure view per phase (assigned, confirm, picked_up, cancelled, reason_given, delivered): text and buttons, no I/O. `rider_note` turns `food_order.notes` into the rider's Customer notes (kitchen note removed). `tests/ordelo/test_job_card.py` |
| | `ordelo/rider_job_card.py` | `redraw` / `load_details`: read the dispatch, pick the phase and call `update_job_card`; never raises. `tests/ordelo/test_rider_job_card.py` |
| | `ordelo/cancel_reasons.py` | `reasons()` / `record()` over `rider_cancel_reasons` / `rider_cancel_reason_set` (no agent, no thread). `tests/ordelo/test_cancel_reasons.py` |
| | `channels/telegram/replies.py` | `is_not_modified`, `is_gone`: tell a harmless "message is not modified" or a deleted message from a real edit failure |
| Rider threads, offers | `ordelo/agents/rider_threads.py`, `ordelo/dispatch_actions.py` | one LangGraph thread per assigned dispatch (`ORDELO-dispatch-<id>`, R2): `open_for_dispatch`, `touch`, `active_for_rider`, `describe`, `for_dispatch`, `close`. Offer rules shared by both channels: `respond_to_offer` → `OfferOutcome` (WhatsApp keeps its texts via `whatsapp_reply`), `record_offer_ref`, `close_open_offers` (Telegram offers edited to taken / assigned / expired) |
| Pauses | `ordelo/pauses.py` | `pause`, `resume`, `current`, `options` over `pause_start` / `pause_end` / `pause_current` / `pause_options` (ADR 0013); used by `/off` `/on` on both bots since R5-R6; `duration_label`, `ends_text` (UK time) |
| | `channels/telegram/rider/availability.py`, `rider/commands.py`, `rider/location.py` (R5) | rider `/shift`, `/off` (+ break-length taps `rp1:<key>`), `/on`; an inflight row refuses `/off`, `/on` and old taps, while a per-chat command scope hides `/off` and `/on` until completion or cancellation. A location shared with the 📍 button → `WaLocation.receive_current_location` (stored source `telegram_current`), acknowledged by the agent on the job's Telegram thread; live locations and picked places refused |
| Rider shift | `ordelo/rider_shift.py` | `set_shift(rider_id, on) -> ShiftOutcome` over `rider_set_shift`: `on` / `off` / `not_active` / `on_job` / `not_found`; also the WhatsApp shift "Yes"/"No" |
| Pause messages | `ordelo/pause_notices.py`, `watomation/routers/pause_hooks.py` | `tell_rider`, `tell_admin` ("ends soon", "back on") and `POST /pause-hooks/sweep`; `job_pause_sweep` is active every five minutes on live (checked 23 Oct); the SQL file targets every minute, not applied. The app answers 200 and sends in the background |
| | `channels/telegram/admin_pauses.py`, `rest_admin/pauses.py` (R6) | restaurant bot `/off` (+ length taps `ap1:<key>`) and `/on` over `t_admin_pause` / `t_admin_resume` / `t_admin_pause_status` / `t_admin_pause_chats`; the last-admin guard (D52). The text fallback is a sub-router included last |
| | `ordelo_datamodels/availability/rider_shift.sql`, `telegram/t_admin_pauses.sql`, `migrations/rider_telegram_r5_r6.sql`, `test_support/test_rider_pauses_and_locations.sql` | shift RPC, restaurant-admin pause RPCs, the one R5-R6 migration, live harness. Changed: `pauses.sql` (rest_admin branch, `pause_options`), `t_order_alerts.sql` (`t_alert_destinations`), `restaurant_ready_adjust_notices.sql`, `enquire_shift_availability.sql`, `rider_location/wa_location.sql` |
| | `tests/channels/telegram/test_rider_availability.py`, `test_rider_location.py`, `test_rest_admin_pauses.py`, `tests/ordelo/test_rider_shift.py`, `test_pause_notices.py`, `tests/watomation/routers/test_pause_hooks.py`, `tests/sql/test_rider_shift_sql.py`, `test_admin_pauses_sql.py`, `test_rider_telegram_r5_r6_migration_sql.py`, `test_rider_pauses_and_locations_script_sql.py` | offline and isolated-database proof of R5-R6 |
| | `ordelo_datamodels/telegram/t_rider_onboarding.sql`, `availability/pauses.sql`, `availability/job_pause_sweep.sql`, `core/rider_master.sql`, `migrations/rider_telegram_r1.sql`, `test_support/test_rider_onboarding.sql` | rider onboarding RPCs, pauses, the sweep (R5), `rider_master` (live since 22 Oct), the one-off R1 migration with pre-checks (applied 22 Oct), the live harness |
| | `ordelo_datamodels/agent_threads/rider_threads.sql`, `dispatch/delivery_dispatch.sql`, `migrations/rider_telegram_r2_r4.sql`, `test_support/test_rider_telegram_jobs.sql` | rider thread functions; `delivery_dispatch.channel` / `channel_msg_ref` / `thread_id` and the channel-stamping trigger; the R2-R4 migration; the live harness for a Telegram job (with `test_restaurant_notices.sql`) |
| | `tests/channels/telegram/test_rider_router.py`, `test_rider_jobs.py`, `test_rider_links.py`, `tests/ordelo/test_rider_messaging.py`, `test_dispatch_actions.py`, `agents/test_rider_threads.py`, `test_pauses.py`, `tests/sql/test_rider_*`, `test_pauses_sql.py` | `FakeRiderDb` (conftest) mimics the RPCs; SQL tests on the isolated database incl. both migrations, the thread rules and the harness scripts |
| Docs | `docs/adr/0011-...md`, `docs/local-testing-runbook.md` (Telegram section), `CONTEXT.md`, `.claude/skills/database-operations/SKILL.md` (invite SOP) | decisions, local setup, vocabulary, operator procedure |

The inbox is called by order-card and kitchen buttons, invite Yes, verified rider contact linking,
rider town/vehicle choices, rider offer Accept/Decline, rider job-card buttons, rider and restaurant pause-length taps, and rider text only
after an active Telegram job thread is found. For rider agent work, `done` means the turn was
queued. `/start`, `/help`, `/whoami`, `/job`, invite No, invalid contacts, fallback, scratchpad and
unmatched updates make no inbox calls. The webhook answers 200 before processing, so the inbox
deduplicates selected updates across workers but does not recover work lost after acknowledgement.

## 4. Settings, secrets and clients

- **Keys** in the AWS secret `ordelo-agent-env`: `tgram_rest_admin_bot_token`, `tgram_rest_admin_webhook_secret` (**required**), `tgram_rest_admin_bot_username`, `tgram_rest_admin_webhook_base_url` (optional; the latter is used only by the setup notebook). Local `TGRAM_REST_ADMIN_*` environment variables fill gaps.
- **Fail fast:** a missing or malformed token or webhook secret raises `RuntimeError` when `config` is imported, naming the keys (never their values).
- **One webhook per bot token.** A bot token that is shared with another service (for example `tgram_starter`) delivers every update to whichever URL was set last.
- **Invite links** use the bot username stored in the database row `ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME`, not the AWS key. Changing bots means changing that row **and** re-running the webhook notebook cell.
- **Which Supabase client:** `invites.py` uses `client_ordelo_service`, because the RPCs and the table are service-role only. The anon `client_ordelo` is denied (permission error on the functions, RLS on the table).

## 5. The design pattern to reuse: RPC owns the logic, one Python wrapper per domain

This is the pattern to copy for new Telegram features (and other database-backed features).

**The shape**

1. The rule lives in **one Postgres function** (RPC). Example: `t_claim_invite(...)` decides, in one atomic conditional `UPDATE`, who wins an invite, checks expiry and status, and handles the "already linked" race. It returns a small `jsonb` object with a `result` discriminator (`ok`, `expired`, `revoked`, ...).
2. The function is defined **in the same feature file as the table it works on** (`telegram/t_invites.sql` holds `t_invites`, the view, and all three RPCs, plus grants and operator SQL). Feature files live in capability folders of `ordelo_datamodels/`, never in `migrations/` (see `ordelo_datamodels/README.md`).
3. **One Python module per domain** (`channels/telegram/invites.py`) wraps each RPC in a typed `async def` (`claim_invite`, `preview_invite`, `linked_restaurants`). It runs the synchronous Supabase call in `asyncio.to_thread`, validates the response shape, and returns a small dataclass (`InviteOutcome`).
4. Handlers (`rest_admin/router.py`) call the wrapper only. They never build queries, never touch the table, and never re-implement the rule.

**Why it is good**

- Atomic and race-safe in the database, so three gunicorn workers and Telegram retries cannot double-claim.
- One definition of the rule. The Python is a thin adapter, easy to read and to fake in tests.
- Permissions are simple: the table and functions are locked to the service role.
- The bot code and the operator (SQL editor, agents) use the same objects.

**The cross-reference rule (every time)**

| Where | Must name |
|---|---|
| Module docstring of the Python wrapper (`invites.py`) | the SQL file that defines the RPCs, and for each Python function the RPC it calls |
| Header of the SQL feature file (`telegram/t_invites.sql`) | the Python module and functions that call each RPC, and the other tables it touches |
| This document, section 6 | the full table: database object, defining file, Python caller, tests |

When you add, rename or change an RPC, update **all three** in the same change.

**Checklist: adding a new database-backed Telegram feature**

1. Add the table (if any) and its RPC(s) to a migration file in `ordelo_datamodels/migrations/` (extend the existing file for the same domain). Write the header: what it adds, how it fits with other tables, lifecycle, security, not-yet-done.
2. `REVOKE ALL ... FROM PUBLIC, anon, authenticated` on the functions and view, enable RLS on the table. Return `jsonb` with a `result` string.
3. Add one wrapper function per RPC in the domain's Python module. Use `client_ordelo_service`, `asyncio.to_thread`, a typed outcome. Update its module docstring (RPC names and the SQL file).
4. Update the SQL header's "Python callers" list.
5. Extend the test fake (`FakeInviteDb` mimics the RPC contract) and add tests for each `result` value.
6. Add a row to the cross-reference table below and an entry to the [change log](#change-log).
7. Apply the migration in Supabase **before** deploying the code that calls it.

## 6. Cross-reference: database object ↔ code ↔ tests

| Database object | Defined in | Python caller | Used by handler | Tests |
|---|---|---|---|---|
| table `rider_offer_alert` and RPCs `rider_offer_state`, `rider_offer_order_open`, `rider_offer_reminder_snapshot`, `rider_offer_reminder_sent`; `job_rider_offer_alerts` | `dispatch/rider_offer_alert.sql`, `dispatch/job_rider_offer_alerts.sql` | `ordelo/offer_reminders.py` | `/rider-hooks/offer-alerts` | `tests/sql/test_rider_offer_alerts_sql.py`, `tests/ordelo/test_offer_reminders.py` |
| table `t_invites` | `telegram/t_invites.sql` | none directly (only through the RPCs) | n/a | `FakeInviteDb` mimics it |
| view `t_invites_shareable` | `telegram/t_invites.sql` | none (operator SQL and agents only) | n/a | n/a |
| function `t_new_invite_code()` | `telegram/t_invites.sql` | none (column default) | n/a | n/a |
| trigger function `t_invites_normalize_phone()` | `telegram/t_invites.sql` | none (trigger) | n/a | n/a |
| RPC `t_invite_preview(p_code, p_bot_key, p_user_id)` | `telegram/t_invites.sql` | `invites.preview_invite` | `/start <code>` | `test_invites.py`, `test_rest_admin_router.py` |
| RPC `t_claim_invite(...)` | `telegram/t_invites.sql` | `invites.claim_invite` | Yes button | `test_invites.py`, `test_rest_admin_router.py` |
| RPC `t_linked_restaurants(p_bot_key, p_user_id)` | `telegram/t_invites.sql` | `invites.linked_restaurants` | `/start`, `/whoami` | `test_invites.py`, `test_rest_admin_router.py` |
| config row `ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME` | operator SQL (runbook) | none (read by the view) | n/a | n/a |
| RPCs `rider_dashboard_mint / activate / session / touch`; `get_rider_jobs / get_rider_profile`; link-revoke trigger | `admin_dashboard/auth_sessions.sql`, `admin_dashboard/get_rider_jobs.sql`, `core/rider_master.sql` | `ordelo/dashboard_links.py` `issue("rider")`; frontend rider session/read modules | `/my_jobs` or `/portal` → private link → automatic browser POST → Current/Completed | `test_rider_dashboard.py`, `test_dashboard_access.py`, `tests/sql/test_rider_dashboard_sql.py`, frontend rider tests |
| table `ordelo_wa_support_case` and RPCs `ordelo_wa_support_raise` (peer), `ordelo_wa_support_claim`, `ordelo_wa_support_record`, `ordelo_wa_support_close` (operator SQL), `ordelo_wa_support_purge` (no schedule yet) | `notifications/ordelo_wa_support_case.sql` (wa-support phase 3) | `utils_common/ordelo_wa/support.py` (`claim`, `record`); raise is called by the peer tool `escalate_to_overwatch` | `POST /customer-support/overwatch-alert` (`watomation/routers/customer_support_hooks.py`, header `X-Ordelo-Support`, 204 at once) → `channels/telegram/support_alerts.py` sends one plain-text message per overwatch recipient with the `rest_admin` bot | `tests/channels/telegram/test_support_alerts.py` (fake RPC, fake bot, per-recipient failure, plain text, route) |
| table `rider_instruction_update` and RPCs `rider_instruction_save` (peer), `rider_instruction_claim`, `rider_instruction_apply`, `rider_instruction_mark_notified`, `rider_instruction_acknowledge` (rider callback `ri1:`) | `ordering/rider_instruction_update.sql` (wa-support phase 4) | `utils_common/ordelo_wa/instructions.py` (`claim`, `apply`, `mark_notified`, `inflight_dispatch_id`), `utils_common/web_ordering/delivery_notes.py` (`rebuild_notes`), `ordelo/rider_instructions.py` (`notify_rider`, `mark_notified`, `acknowledge`, `publish_acknowledged`) | `POST /customer-support/rider-instructions` (`customer_support_hooks.py`, header `X-Ordelo-Instructions`, 204 at once) → claim → rebuild notes → apply → `ordelo.rider_instructions.notify_rider` (rider agent; stamps notified after sending) → rider `ri1:` tap → acknowledge (latest notified revision, live inflight dispatch) → customer event | `tests/utils_common/ordelo_wa/test_rider_instructions.py`, `tests/ordelo/test_rider_instructions.py`, `tests/channels/telegram/test_rider_instruction_ack.py`, `tests/sql/test_rider_instruction_update_sql.py` |
| RPCs `portal_access`, `rest_admin_dashboard_mint`, `sys_admin_dashboard_mint` (+ helpers `admin_actor_phone`, `admin_session_authorised`) | `admin_dashboard/auth_sessions.sql` | `ordelo/dashboard_links.py` `access()` / `issue()` | restaurant bot `/manage` (links + System dashboard button), `/sysadmin`, button `sa1:go`; rider `/portal`, `/my_jobs`; WhatsApp `/login`, `/sysadmin` | `tests/ordelo/test_dashboard_links.py`, `test_rest_admin_manage.py`, `test_rider_dashboard.py`, `tests/watomation/test_wa_dashboard_commands.py`, `tests/sql/test_admin_dashboard_sql.py` |
| RPCs `admin_dashboard_activate`, `admin_dashboard_touch`, `rest_admin_session_actor`; `auth_sessions_revoke_phone` | `admin_dashboard/auth_sessions.sql` | none (frontend `lib/admin-session-rpc.ts`; revocation from `t_admin_link` relink / `admin_unlink_telegram`) | GET-safe dashboard links; per-request roster / overwatch re-check | `tests/sql/test_admin_dashboard_sql.py`, frontend `lib/dashboard-activation.test.ts`, `lib/admin-session-rpc.test.ts` |
| function `is_overwatch(p_phone)`; `t_admin_link` / `t_admin_profile` result `ops_only` + `sys_admin` | `restaurant_admin/admin_roster.sql` | `admin_links.link` / `profile`; `sys_admin_auth_session._ensure_sys_admin` | overwatch-only linking, `/start`, `/whoami`, `/help`, scoped menu (`rest_admin/menu.py`) | `tests/sql/test_admin_dashboard_sql.py`, `test_rest_admin_router.py`, `test_dashboard_access.py` |
| restaurant dashboard settings RPCs (`rest_admin_acceptance_*`, `rest_admin_alerts_*`, `rest_admin_hours_*`, `rest_admin_menu_*`, `rest_admin_report_operations`) and table `restaurant_settings_audit` | `restaurant_admin/restaurant_settings.sql`, `rest_admin_dashboard_alerts.sql`, `restaurant_service_hours.sql`, `ordering/menu_item_visibility.sql`, `admin_dashboard/rest_admin_reports.sql` | none (frontend `lib/rest-admin-rpc.ts`) | restaurant dashboard Actions + Reports; the alerts RPCs share the bot's `/channels`, `/off`, `/on` rules | `tests/sql/test_restaurant_settings_sql.py`, `test_rest_admin_dashboard_alerts_sql.py`, `test_restaurant_service_hours_sql.py`, `test_order_intake_guard_sql.py`, `test_rest_admin_reports_sql.py` |
| table `restaurant_admin_membership` | `restaurant_admin/admin_membership.sql` | none directly | regular roster; removal keeps history | `tests/sql/test_admin_membership_sql.py` |
| RPCs `admin_membership_add`, `admin_membership_remove`, `admin_membership_reorder`, `admin_memberships`, `admin_set_name` | `restaurant_admin/admin_membership.sql` | `ordelo/admin_roster.py` | regular roster and operator names | `tests/sql/test_admin_membership_sql.py`, `tests/ordelo/test_admin_roster.py` |
| `restaurant_tester_membership`, RPCs `admin_tester_add`, `admin_tester_remove`, `admin_testers` | `restaurant_admin/tester_membership.sql` | `ordelo/admin_roster.py`; `rest_update.py` | per-restaurant testers and history (pending rollout) | `tests/sql/test_tester_membership_sql.py`, `tests/ordelo/test_admin_roster.py` |
| RPC `restaurant_set_mode` | `restaurant_admin/restaurant_mode.sql` | `ordelo/restaurant_mode.py` `set_mode`; `ordelo_env` | projects the roster for `live`, `test` or `closed` | `tests/sql/test_restaurant_mode_sql.py`, `tests/ordelo/test_restaurant_mode.py` |
| RPC `sysadmin_restaurant_save` | `restaurant_admin/restaurant_settings.sql` | none (frontend sys-admin restaurant PATCH) | atomic membership and settings save | `tests/sql/test_restaurant_settings_sql.py` |
| RPC `rider_set_shift(p_rider_id, p_on)` | `availability/rider_shift.sql` | `rider_shift.set_shift` | rider `/on`, WhatsApp shift Yes/No | `test_rider_shift.py`, `tests/sql/test_rider_shift_sql.py` |
| RPC `pause_options(p_audience)` | `availability/pauses.sql` | `pauses.options` | break and alert-pause length buttons | `test_pauses.py`, `tests/sql/test_pauses_sql.py` |
| RPC `t_admin_pause` / `t_admin_resume` / `t_admin_pause_status` / `t_admin_pause_chats` | `telegram/t_admin_pauses.sql` | `admin_pauses.pause` / `resume` / `status` / `chats` | restaurant bot `/off`, `/on`, pause notices | `test_rest_admin_pauses.py`, `tests/sql/test_admin_pauses_sql.py` |
| function `t_alert_destinations(p_bot_key, p_rest_ref)` | `telegram/t_order_alerts.sql` | none (used inside `t_order_card_snapshot`, `t_receipt_snapshot`, `t_notice_targets` and the alert job) | where NEW cards, receipts and notices go: card destinations minus paused admins | `tests/sql/test_admin_pauses_sql.py` |
| constraint `wa_location_observation.source` (adds `telegram_current`) | `rider_location/wa_location.sql` (+ `migrations/rider_telegram_r5_r6.sql`) | `wa_location.receive_current_location` | rider location share | `test_rider_location.py`, `test_wa_location.py` |
| table `t_inbox` | `telegram/t_inbox.sql` | none directly (through the RPCs) | n/a | `FakeInboxDb` mimics it; `tests/sql/test_t_inbox_sql.py` |
| RPC `t_inbox_claim(p_bot_key, p_update_id, p_kind, p_tuid)` | `telegram/t_inbox.sql` | `inbox.claim` (via `process_once`) | protected handler | `test_inbox.py`, `test_telegram_webhook.py`, `tests/sql/test_t_inbox_sql.py` |
| RPC `t_inbox_finish(p_bot_key, p_update_id, p_status, p_error)` | `telegram/t_inbox.sql` | `inbox.finish` (via `process_once`) | protected handler | `test_inbox.py`, `tests/sql/test_t_inbox_sql.py` |
| constraint `delivery_summary_status_check` | `restaurant_order_decision.sql` (and `delivery/delivery_summary.sql`) | none | n/a | `tests/sql/test_restaurant_decision_sql.py` |
| function `restaurant_admin_label(p_phone)` | `restaurant_order_decision.sql` | none directly (called inside the two functions below) | "by X" in replies | `tests/sql/test_restaurant_decision_sql.py` |
| RPC `restaurant_order_decide(p_order_number, p_order_type, p_decision, p_admin_phone, p_channel)` | `restaurant_order_decision.sql` | `restaurant_decision.decide` | WhatsApp Accept tap (`_update_restaurant_order_status`) | `test_restaurant_decision.py`, `test_on_callback_wa_handler.py`, `tests/sql/test_restaurant_decision_sql.py` |
| RPC `restaurant_order_set_pickup(p_order_number, p_order_type, p_pickup_time, p_admin_phone, p_channel)` | `restaurant_order_decision.sql` | `restaurant_decision.set_pickup` | WhatsApp pickup-time tap (`handle_pickup_time_selection`) | `test_restaurant_decision.py`, `test_on_callback_wa_handler.py`, `tests/sql/test_restaurant_decision_sql.py` |
| table `t_order_alerts` | `telegram/t_order_alerts.sql` | none (written and read by the sweep only) | n/a | `tests/sql/test_order_cards_sql.py` |
| table `t_sent_messages` | `telegram/t_sent_messages.sql` | none directly (through the RPCs) | n/a | `FakeCardStore` mimics it; `tests/sql/test_order_cards_sql.py` |
| function `t_order_admin_phone(p_bot_key, p_tuid, p_rest_ref)` | `restaurant_order_decision.sql` | none (used by the two RPCs below) | n/a | `tests/sql/test_order_taps_sql.py` (D14: claimed invite for the restaurant + phone in `admins`) |
| RPC `t_order_decide(p_bot_key, p_tuid, p_order_number, p_order_type, p_decision)` | `restaurant_order_decision.sql` | `CardStore.decide` | Accept / Decline buttons (`OrderCards.tap`) | `test_order_taps.py`, `test_order_card_store.py`, `tests/sql/test_order_taps_sql.py` (incl. 6 concurrent taps: one winner) |
| RPC `t_order_set_pickup(p_bot_key, p_tuid, p_order_number, p_order_type, p_minutes)` | `restaurant_order_decision.sql` | `CardStore.set_pickup` | pickup-time buttons (`OrderCards.tap`) | `test_order_taps.py`, `test_order_card_store.py`, `tests/sql/test_order_taps_sql.py` (pickup = order time + minutes) |
| function `t_order_card_status(p_rcs, p_pickup)` | `telegram/t_order_alerts.sql` | none (used by the functions below) | n/a | `tests/sql/test_order_cards_sql.py`; keys match `model.Status` |
| function `t_order_card_row(p_order_number, p_order_type)` | `telegram/t_order_alerts.sql` | none (used by the functions below) | n/a | `tests/sql/test_order_cards_sql.py` |
| function `t_order_card_destinations(p_bot_key, p_rest_ref)` | `telegram/t_order_alerts.sql` | none directly (inside the snapshot) | n/a | `tests/sql/test_order_cards_sql.py` (the one place that says where cards go) |
| RPC `t_order_card_snapshot(p_bot_key, p_order_number, p_order_type)` | `telegram/t_order_alerts.sql` | `CardStore.snapshot` | `OrderCards.remind`, `refresh` | `test_order_cards.py`, `tests/sql/test_order_cards_sql.py` |
| RPC `t_order_card_sent(...)` | `telegram/t_sent_messages.sql` | `CardStore.card_sent` | `OrderCards.remind` | `test_order_cards.py`, `tests/sql/test_order_cards_sql.py` |
| function `t_order_cards_stale(p_bot_key, p_order_number, p_order_type)` | `telegram/t_order_alerts.sql` | none (used by take and the sweep) | n/a | `tests/sql/test_order_cards_sql.py` |
| RPC `t_order_cards_take(p_bot_key, p_order_number, p_order_type)` | `telegram/t_order_alerts.sql` | `CardStore.take_for_refresh` | `OrderCards.refresh` | `test_order_cards.py`, `tests/sql/test_order_cards_sql.py` (6 concurrent workers, each copy claimed once) |
| RPC `t_order_card_mark(p_id, p_outcome, p_card_status, p_close)` | `telegram/t_sent_messages.sql` | `CardStore.mark` | `OrderCards.remind`, `refresh` | `test_order_cards.py`, `tests/sql/test_order_cards_sql.py` |
| columns `delivery_summary.ready_at/ready_by/ready_dispatch_id/pickup_time_initial/pickup_adjusted_by/pickup_adjusted_at`, `takeaway_summary.ready_at/ready_by`, `t_sent_messages.dispatch_id` | `restaurant_ready_adjust_notices.sql` | none directly (through the RPCs) | n/a | `tests/sql/test_restaurant_ready_adjust_notices_sql.py` |
| RPC `restaurant_order_ready(p_order_number, p_order_type, p_admin_phone, p_channel)` | `restaurant_ready_adjust_notices.sql` | `restaurant_actions.ready` | WhatsApp Ready buttons (`admin_collection_ready`, `admin_takeaway_ready`) | `test_restaurant_actions.py`, `test_on_callback_wa_handler.py`, SQL test (first Ready per dispatch wins) |
| RPC `restaurant_order_adjust_pickup(p_order_number, p_target, p_admin_phone, p_channel)` | `restaurant_ready_adjust_notices.sql` | `restaurant_actions.adjust_pickup` | WhatsApp +10 / +20 (`admin_adjust_pickup_time`) | same |
| RPC `t_order_ready(p_bot_key, p_tuid, p_order_number, p_order_type)` | `restaurant_ready_adjust_notices.sql` | `restaurant_actions.ready` | Telegram Ready (`Receipts.tap`) | `test_receipts.py`, SQL test (D14 authorisation) |
| RPC `t_order_adjust_pickup(p_bot_key, p_tuid, p_order_number, p_minutes)` | `restaurant_ready_adjust_notices.sql` | `restaurant_actions.adjust_pickup` | Telegram +10 / +20 (`Receipts.tap`) | `test_receipts.py`, SQL test (relative to the original pickup) |
| function `t_receipt_status(p_order_number, p_order_type, p_dispatch_id)` | `restaurant_ready_adjust_notices.sql` | none (used by the functions below) | n/a | SQL test; keys match `receipts/model.py` |
| functions `restaurant_owns_customer`, `outward_postcode`, RPC `restaurant_customer_disclosure(p_order_number)` | `restaurant_admin/restaurant_customer_disclosure.sql` | `customer_disclosure.restaurant_customer_disclosure`; SQL callers `t_receipt_snapshot`, `v_admin_orders` | storefront-based customer disclosure (ADR 0022) | disclosure SQL and wrapper tests |
| RPC `t_receipt_snapshot(p_bot_key, p_order_number, p_order_type, p_dispatch_id)` | `restaurant_ready_adjust_notices.sql` | `ReceiptStore.snapshot` | `Receipts.send`, `refresh`; customer fields come from `restaurant_customer_disclosure` | `test_receipts.py`, `test_receipt_model.py`, SQL test |
| view `v_admin_orders` | `admin_dashboard/v_admin_orders.sql` | frontend restaurant-admin orders routes | customer name is direct name or disclosed Ordelo label | dashboard view SQL tests |
| RPC `t_receipt_sent(...)` | `restaurant_ready_adjust_notices.sql` | `ReceiptStore.receipt_sent` | `Receipts.send` | `test_receipts.py`, SQL test (a newer receipt deletes only older ones) |
| functions `t_receipts_stale`, RPC `t_receipts_take(p_bot_key, p_order_number, p_order_type)` | `restaurant_ready_adjust_notices.sql` | `ReceiptStore.take_for_refresh` | `Receipts.refresh` | `test_receipts.py`, SQL test (claims, 30 s re-offer, receipts older than 3 days left alone) |
| RPC `t_notice_targets(p_bot_key, p_rest_ref, p_order_number, p_reply_kind)` | `restaurant_ready_adjust_notices.sql` | `NoticeStore.targets` | `Notices.send` | `test_notices.py`, SQL test |
| RPC `t_notice_sent(...)` | `restaurant_ready_adjust_notices.sql` | `NoticeStore.notice_sent` | `Notices.send` | `test_notices.py`, SQL test |
| function `job_t_receipt_refresh()` | `restaurant_ready_adjust_notices.sql` | none (pg_cron every 5 s, operator step) | POSTs `{"receipts": [...]}` to `/telegram/rest-admin/order-alerts` | SQL test (marks only on 2xx) |
| function `job_t_order_alerts()` | `telegram/t_order_alerts.sql` | none (pg_cron every 5 s, operator step) | POSTs `/telegram/rest-admin/order-alerts` | `tests/sql/test_order_cards_sql.py` (seed, cancel, collapse, mark only on 2xx, stale refreshes) |
| function `t_housekeeping()` | `telegram/t_housekeeping.sql` | none (pg_cron daily, operator step) | n/a | `tests/sql/test_order_cards_sql.py` |
| config rows `TGRAM_ORDER_ALERT_OFFSETS_SECS`, `TGRAM_INBOX_RETENTION_DAYS`, `TGRAM_LEDGER_RETENTION_DAYS` | `telegram/t_order_alerts.sql` (offsets); retention keys are read by `telegram/t_housekeeping.sql` | none (read by the SQL) | n/a | `tests/sql/test_order_cards_sql.py` |
| existing function `parse_alert_offsets(p_config_key)` | `dispatch/job_rider_pickup_alerts.sql` | none | n/a | copied into `tests/sql/minimal_schema.sql` |
| existing table `restaurant_master` | existing migrations | none (joined inside the RPCs for the restaurant name) | n/a | n/a |
| columns `rider_master.channel/tuid/tcid/t_username/t_first_name/t_linked_at/phone_verified`, unique `rider_id`, `rider_master_tuid_uidx` | `core/rider_master.sql` (+ `migrations/rider_telegram_r1.sql`) | none directly (through the RPCs); `ordelo/rider_messaging/factory.for_rider` reads `channel`, `tcid` | n/a | `tests/sql/test_rider_onboarding_sql.py`, `test_rider_telegram_r1_migration_sql.py` |
| RPC `t_rider_link(p_tuid, p_tcid, p_phone, p_username, p_first_name)` | `telegram/t_rider_onboarding.sql` | `rider_links.link` | contact message (rider bot) | `test_rider_links.py`, `test_rider_router.py`, SQL test (every result, concurrent first link) |
| RPC `t_rider_set_profile(p_tuid, p_town, p_vehicle_type)` | `telegram/t_rider_onboarding.sql` | `rider_links.set_profile` | town / vehicle buttons | same |
| RPC `t_rider_choices()` | `telegram/t_rider_onboarding.sql` | `rider_links.choices` | sign-up buttons | same |
| RPC `t_rider_profile(p_tuid)` | `telegram/t_rider_onboarding.sql` | `rider_links.profile` | `/start`, `/whoami`, fallback | same |
| function `t_rider_phone_digits(p_phone)` | `telegram/t_rider_onboarding.sql` | none (inside `t_rider_link`) | n/a | SQL test |
| columns `t_invites.rider_claim_update_id/rider_previous_tuid/rider_previous_username/rider_alert_*`, nullable `rest_ref`/`expires_at`, CHECKs `t_invites_bot_scope`/`t_invites_rider_claim_scope`, indexes `t_invites_rider_pending_phone_uidx`/`t_invites_rider_claim_update_uidx`/`t_invites_rider_alert_due_idx`; `rest_admin` filter on `t_invite_preview`, `t_claim_invite`, `t_linked_restaurants`, `t_invites_shareable` | `telegram/t_invites.sql` (+ `migrations/telegram_rider_invites.sql`) | none directly (through the RPCs) | n/a | `tests/sql/test_rider_invites_sql.py` (scope CHECKs, rider rows invisible to the restaurant path) |
| column `rider_master.invite_profile_update_id` | `core/rider_master.sql` (+ `migrations/telegram_rider_invites.sql`) | none directly | n/a | `tests/sql/test_rider_invites_sql.py` |
| RPC `t_rider_invite_issue(p_phone)` | `telegram/t_rider_invites.sql` | `rider_invites.issue` | `scripts/create_rider_invite.py` (operator CLI; only place the link is shown) | `tests/sql/test_rider_invites_sql.py` |
| RPC `t_rider_invite_revoke(p_phone)` | `telegram/t_rider_invites.sql` | `rider_invites.revoke` | operator cleanup | `tests/sql/test_rider_invites_sql.py` |
| RPC `t_rider_invite_claim(p_code, p_update_id, p_tuid, p_tcid, p_username, p_first_name)` | `telegram/t_rider_invites.sql` | `rider_invites.claim` | rider bot `/start ri_…` (`rider/router.py`) | `tests/sql/test_rider_invites_sql.py` (ok, replay, unavailable, tuid_taken) |
| RPCs `t_rider_invite_alert_take(p_lease)`, `t_rider_invite_alert_finish(p_update_id, p_lease, p_result, p_accepted)` | `telegram/t_rider_invites.sql` | `rider_invites.take_alert` / `finish_alert` | `rider/invite_alerts.sweep_pending` (WhatsApp overwatch) | `test_rider_invite_alerts.py` (`FakeRiderInviteDb`), `tests/sql/test_rider_invites_sql.py` (every outcome, lease fencing) |
| RPC `t_rider_set_invite_profile(p_tuid, p_town, p_vehicle_type, p_claim_update_id)` | `telegram/t_rider_onboarding.sql` | `rider_links.set_profile` (with a claim reference) | town / vehicle buttons after an invite claim | `tests/sql/test_rider_invites_sql.py` (stale claim, activation on the final choice), `tests/sql/test_rider_onboarding_sql.py` (through `t_rider_set_profile`) |
| RPC `t_rider_invite_pending_link(p_phone)` | [`telegram/t_rider_invites.sql`](../ordelo_datamodels/telegram/t_rider_invites.sql) | [`rider_invites.get_pending_link`](../channels/telegram/rider_invites.py) | [WhatsApp simulation quick replies](../watomation/on_callback_wa_handler.py) | [Isolated SQL](../tests/sql/test_rider_invites_sql.py), [WhatsApp callback tests](../tests/watomation/test_on_callback_wa_handler.py) |
| function `app_hook_post(p_path, p_payload, p_timeout_secs)` | `platform/app_hook_post.sql` | none (SQL only: the seam pg_cron jobs use to wake the app, ADR 0019) | n/a | `tests/sql/test_app_hook_post_sql.py` |
| tables `t_survey`, `t_survey_recipient` (guide: [telegram-surveys.md](telegram-surveys.md)) | [`telegram/t_surveys.sql`](../ordelo_datamodels/telegram/t_surveys.sql) | none directly (through the RPCs) | n/a | [Isolated SQL](../tests/sql/test_t_surveys_sql.py) (grants, RLS, cascade) |
| RPCs `t_survey_upsert(p_slug, p_bot_key, p_audience, p_definition, p_closes_at, p_created_by)`, `t_survey_add_recipients(p_survey_id, p_recipient_refs)`, `t_survey_pending(p_survey_id)` | `telegram/t_surveys.sql` | `storage.upsert_survey` / `add_recipients` / `pending_recipients` | [`ordelo_surveys/cli.py`](../ordelo_surveys/cli.py) `--send` | `tests/sql/test_t_surveys_sql.py` (every result value, definition validation, definition lock, recipient classification incl. `duplicate_tuid`), `tests/ordelo_surveys/test_storage.py` |
| RPCs `t_survey_mark_sent`, `t_survey_mark_failed`, `t_survey_retry_failed`, `t_survey_remind_targets`, `t_survey_mark_reminded`, `t_survey_close`, `t_survey_report` | `telegram/t_surveys.sql` | `storage.mark_sent` / `mark_failed` / `retry_failed` / `remind_targets` / `mark_reminded` / `close_survey` / `survey_report` | `ordelo_surveys/cli.py` (`--send`, `--remind`, `--retry-failed`, `--close`, `--report`) | `tests/sql/test_t_surveys_sql.py`, `tests/ordelo_surveys/test_storage.py` |
| table `t_survey_run` and column `t_survey.kind` (`survey` or `guided_demo`); guide: [telegram-surveys.md](telegram-surveys.md#10-guided-demo-demo) | [`telegram/t_surveys.sql`](../ordelo_datamodels/telegram/t_surveys.sql) | none directly (through the RPCs) | n/a | [Isolated SQL](../tests/sql/test_t_survey_runs_sql.py) (grants, RLS, one active run per rider, cascade) |
| RPCs `t_survey_run_start`, `t_survey_run_active`, `t_survey_run_advance`, `t_survey_run_answer`, `t_survey_run_abandon`, `t_survey_run_report` (applied to live 2026-12-09) | `telegram/t_surveys.sql` | [`ordelo_surveys/demo/runs.py`](../ordelo_surveys/demo/runs.py) `start_run` / `active_run` / `advance` / `answer` / `abandon` / `run_report` | rider bot `/demo` command ([`ordelo_surveys/demo/rider/router.py`](../ordelo_surveys/demo/rider/router.py)), `DemoTap` buttons (`dm1:<run>:<step>:<action>`), typed demo codes; `python -m ordelo_surveys rider-demo-v1.json --report` | `tests/sql/test_t_survey_runs_sql.py` (every result value, lazy expiry, compare-and-set, `wrong_kind`), `tests/ordelo_surveys/demo/` (`FakeRunDb` mirrors the RPC contract) |
| function `t_demo_identity(p_bot_key, p_tuid)` and the changed bodies of the `t_survey_run_*` RPCs (`bot_key` from the demo JSON, `ref` / `name` keys, `counts.people`, step rule `^[a-z0-9_]{1,12}$` except `done`) (applied to live 10 Dec 2026) | `telegram/t_surveys.sql` | [`ordelo_surveys/demo/runs.py`](../ordelo_surveys/demo/runs.py) (same wrapper, now both bots) | restaurant bot `/demo` ([`ordelo_surveys/demo/restaurant/router.py`](../ordelo_surveys/demo/restaurant/router.py)); `python -m ordelo_surveys restaurant-demo-v1.json --report` (admin phone masked) | `tests/sql/test_t_survey_runs_sql.py` (admin cases), `tests/ordelo_surveys/demo/restaurant/test_runs_contract.py`, `FakeRunDb` in `tests/ordelo_surveys/conftest.py` |
| RPC `t_admin_awaiting_order(p_tuid)` (applied to live 10 Dec 2026) | [`restaurant_admin/t_admin_awaiting_order.sql`](../ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql) | [`ordelo_surveys/demo/restaurant/guard.py`](../ordelo_surveys/demo/restaurant/guard.py) `awaiting_order` | restaurant bot `/demo` (at the start and at every tap); a real order waiting for Accept or Decline ends the run with reason `live_order` | `tests/sql/test_t_admin_awaiting_order_sql.py`, `tests/ordelo_surveys/demo/restaurant/test_guard.py` |
| restaurant bot `/demo` command, menu entry and link hint (no database object) | none | [`channels/telegram/rest_admin/commands.py`](../channels/telegram/rest_admin/commands.py) (`demo` after `manage`; not in `OPS_ONLY_COMMANDS`), [`channels/telegram/rest_admin/router.py`](../channels/telegram/rest_admin/router.py) (`DEMO_HINT`, appended after `linked` and `relinked`; demo router included before the fallback) | `/demo`, the `/` menu, `/help`, the message after sharing a phone number | `tests/channels/telegram/test_rest_admin_demo_wiring.py` |
| RPC `t_survey_respond(p_survey_id, p_tuid, p_qid, p_opt, p_bot_key)` | `telegram/t_surveys.sql` | `storage.record_response` | Both bots' `SurveyTap` buttons (`sv1`) | `tests/sql/test_t_surveys_sql.py`, `tests/ordelo_surveys/test_router.py` |
| function `job_rider_invite_alerts()` | `telegram/job_rider_invite_alerts.sql` | none (pg_cron `job_rider_invite_alerts`, every minute) | POSTs `/rider-hooks/invite-alerts` only when an alert is due | `tests/sql/test_rider_invites_sql.py` (idle, due, sending, 5xx, exception, rest_admin rows) |
| route `POST /rider-hooks/invite-alerts` | `watomation/routers/sweep_hooks.py` | `rider/invite_alerts.sweep_pending` (BackgroundTasks) | n/a | `tests/watomation/routers/test_sweep_hooks.py`, `tests/watomation/test_no_lifespan_loops.py` |
| table `pauses`, functions `is_paused`, `pause_duration` | `availability/pauses.sql` | none directly; `get_available_riders()` calls `is_paused` | n/a | `tests/sql/test_pauses_sql.py`, `test_rider_onboarding_sql.py` (dispatch gate) |
| RPCs `pause_start`, `pause_end`, `pause_current` | `availability/pauses.sql` | `ordelo/pauses.pause` / `resume` / `current` | `/off`, `/on`, `/shift` (R5) | `tests/ordelo/test_pauses.py`, `tests/sql/test_pauses_sql.py` |
| function `job_pause_sweep()` | `availability/job_pause_sweep.sql` | none (live pg_cron every five minutes; file targets every minute, not applied) | POSTs `/pause-hooks/sweep` (R5) | `tests/sql/test_pauses_sql.py` (clock decides, marks only on 2xx) |
| function `get_available_riders(...)` (changed) | `dispatch/job_create_dispatch.sql` | none | n/a | `tests/sql/test_rider_onboarding_sql.py` (`status = 'active'`, not paused) |
| columns `delivery_dispatch.channel/channel_msg_ref/thread_id`, trigger `trigger_delivery_dispatch_stamp_channel` | `dispatch/delivery_dispatch.sql` (+ `migrations/rider_telegram_r2_r4.sql`) | `rider_messaging.dispatch_channel` / `for_dispatch` read; `dispatch_actions.record_offer_ref` writes `channel_msg_ref` | offer hook, offer taps, missed / expired offers | `tests/sql/test_rider_threads_sql.py`, `test_rider_telegram_r2_r4_migration_sql.py`, `tests/ordelo/test_dispatch_actions.py` |
| RPCs `rider_thread_open / touch / active / describe / close`, `rider_thread_id` | `agent_threads/rider_threads.sql` | `ordelo/agents/rider_threads.py` (psycopg pool) | inflight hook (open), every agent run (touch / active), completion tools, a successful cancel, and `close_threads` (close), `rj1:` taps and `/job` | `tests/sql/test_rider_threads_sql.py` (every result, one open thread, concurrency, grants), `tests/ordelo/agents/test_rider_threads.py` |
| RPCs `rider_cancel_reasons()`, `rider_cancel_reason_set(p_dispatch_id, p_rider_id, p_code)` (new, applied live 2026-12-08) | `dispatch/rider_cancel_reason.sql` | `ordelo/cancel_reasons.py` `reasons()` / `record()` | rr1 reason tap (Telegram), WhatsApp list reply (both wired in a later slice) | `tests/ordelo/test_cancel_reasons.py` (`FakeCancelReasonDb`), `tests/sql/test_rider_cancel_reason_sql.py` (every result, overwrite rules, config list, grants) |
| config `RIDER_CANCEL_REASONS` (`ordelo_config`, JSON object code → label; optional) | `dispatch/rider_cancel_reason.sql` (commented seed; the default also lives in the function) | `ordelo/cancel_reasons.py` `reasons()` | the reason message (Telegram buttons, WhatsApp list) | `tests/sql/test_rider_cancel_reason_sql.py` (key order, bad JSON, 10-row cap) |
| RPC `dispatch_cancel_before_pickup(p_dispatch_id)` (changed: status check inside the UPDATE, applied live 2026-12-08) | `dispatch/dispatch_cancel_before_pickup.sql` | `rider_agent.cancel_delivery_before_pickup` | rider cancel (Yes tap, WhatsApp confirm) | `tests/sql/test_dispatch_cancel_before_pickup_sql.py` (assigned, collected, race both ways) |

## 7. Invite lifecycle and operations

> **Legacy path (TRANSITION, removed in P3).** New admins onboard by sharing their phone — see
> [Admin roster](#admin-roster-p1-of-the-restaurant-admin-onboarding-plan). Claimed invites are
> still honoured until P3; do not create new ones.

`pending → claimed` (person confirms before `expires_at`), `pending → expired` (computed when `expires_at` passes), `pending|claimed → revoked` (operator). There is no way back to `pending`; issue a new invite. A claim records `telegram_user_id`, `telegram_chat_id`, username and first name. `phone_verified` is reserved for a later flow and is never set today.

Operators (and agents) create invites, read the link from `t_invites_shareable`, see who claimed what, and revoke, using the SQL in the footer of `telegram/t_invites.sql` and the **Telegram Invites** section of the [database-operations skill](../.claude/skills/database-operations/SKILL.md). Deleting rows needs explicit approval; revoke instead.

Setup for a new bot or environment: add the AWS keys, set the `ordelo_config` username row, restart, run notebook cell 4 to set the webhook, then send `/start` with an invite link. Details in the [local testing runbook](local-testing-runbook.md).

### Burger Nation WhatsApp rider handoff

The [simulation notebook](../notebooks/db_queries/fake_dispatch_bnat.py) sends the approved `wa_order_sim` marketing template to one rider. Either quick reply sends an **Open Telegram** URL button to the WhatsApp sender. It uses the sender's existing pending rider invite or the common RidersBot join link. The callback reads invite state and leaves claiming to Telegram. [Local verification and send limit](../plans/whatsapp-rider-simulation-bnat.md#verification-and-release)

### Rider invite claim alerts (pg_cron, ADR 0019)

A rider claim (`t_rider_invite_claim`) queues one alert in the same transaction (`t_invites.rider_alert_next_at = now`). pg_cron `job_rider_invite_alerts` runs every minute and POSTs `/rider-hooks/invite-alerts` (through `app_hook_post`, to the server in `ORDELO_APP_URL`) only when an alert is due; the route runs `invite_alerts.sweep_pending()`, which leases each alert (`t_rider_invite_alert_take`, 2 minutes), sends it to the WhatsApp overwatch list and records `accepted`, `retry` or `ambiguous` (`t_rider_invite_alert_finish`, retried a minute later). There is no app loop. To inspect, never select `invite_code` (a bearer secret):

```sql
SELECT rider_claim_update_id, right(phone_number, 4) AS tail, status, rider_alert_result, rider_alert_next_at,
       rider_alert_accepted, rider_alert_ambiguous_count
  FROM t_invites WHERE bot_key = 'rider' ORDER BY created_at DESC LIMIT 10;
SELECT status, start_time, return_message FROM cron.job_run_details
 WHERE jobid = (SELECT jobid FROM cron.job WHERE jobname = 'job_rider_invite_alerts') ORDER BY start_time DESC LIMIT 10;
```

Pause the alerts with `SELECT cron.unschedule('job_rider_invite_alerts');` (claims keep queueing; re-run the job file's `cron.schedule` line to resume). App log lines: `invite alert update <id> claimed by sweep` and `sweep[rider_invite_alerts]: done result=<n>`.

## 8. Testing

### Interactive scratchpad

Send `/eg` (or its alias `/scratchpad`) to the main restaurant-admin bot to open its demo menu. Try formatted text,
reply/edit/delete, streamed drafts, a button-driven delivery tracker and restaurant order card,
inline keyboards, **buttons inside the text**, location/contact request keyboards, maps, venues,
demo contacts, dice, CSV files, message effects, simulated errors and bot info. Each progress tap
edits its own demo message. All order/contact/address data is fictional; the router does not call
business RPCs or perform real order/payment transitions. Scratchpad updates make no inbox calls.
Contact/location replies are acknowledged only while a scratchpad
request is pending; `/eg` clears that state and removes the reply keyboard.

The entire feature lives in `channels/telegram/rest_admin/scratchpad.py`. To unmount it, remove
`dp.include_router(build_scratchpad_router())` and its import from `channels/telegram/bots.py`,
then restart the app. It is a sibling **before** the main restaurant router: the latter's text
fallback would otherwise swallow `/eg`. No separate bot token, polling process or
webhook change is needed. The command can be typed directly; it does not change the published
`/start`, `/help`, `/whoami` command list. To show it in the Telegram `/` menu, add `eg` to `REST_ADMIN_COMMANDS` in `channels/telegram/rest_admin/commands.py` and re-run the bot setup notebook (it also appears in `/help`). After loading the code, use the existing webhook;
this change does not deploy or restart a remote service.

Offline coverage: `tests/channels/telegram/test_scratchpad.py` exercises the real dispatcher,
the menu, all 31 demo entries, in-place edits, callback answers, private-chat/actor checks,
scoped contact/location input, unsupported-feature errors and removal of the router.
These checks do not establish live Telegram rendering or callback delivery.

Choose **Salisbury Mini App** → **Open Salisbury** to launch
`https://restaurant.ordelo.app/town/salisbury` inside Telegram via an inline button's
`web_app=WebAppInfo(...)`. This opens the real storefront, not dummy menu data. The launcher
uses the same private-chat restriction as the other examples; no BotFather menu or webhook
registration is changed. Offline checks verify the Web App button and exact URL, not a live launch.

Six choices demonstrate newer rich-message features supported by aiogram 3.31.0:

- **Expandable receipt:** a heading, total, native collapsed details sections, an item table and kitchen/handover notes. Opening the details uses Telegram's native disclosure control.
- **Coloured actions:** green Accept, red Decline and blue Reset. A decision disables both decision actions using `DisabledButton()` with no callback data.
- **Show progress:** an embedded rich button expands/collapses four stages. Initially Order Accepted and Rider Assigned are green and disabled, Food pickup is next, and Delivery complete is disabled. Simulating pickup unlocks delivery; old callbacks cannot roll the demo back or skip pickup. Telegram supports `success` (green), `danger` (red), `primary` (blue) and `link`, **not an orange background**. The next step uses a 🟠 marker with the supported blue style. Disabled appearance is rendered by the Telegram client.
- **Pickup: prep presets:** embedded 10/20/30 minute choices with a selected indicator and an absolute pickup time; Confirm freezes the choices, Edit time reopens them.
- **Pickup: adjust time:** the sentence contains the pickup time and −5/+5/+10 minute controls, followed by Confirm/Edit. The timestamp stays fixed across redraws and is formatted for the reader by `RichTextDateTime`.
- **Pickup: ready / hold:** an embedded kitchen-status button, Mark food ready, and +10/+20 minute holds. Marking ready turns the status green and disables the completed action and hold controls; Restart resets the demo.

Four more choices answer "this message is edited so often that I can't tell what changed since I last looked". Telegram gives bots **no read receipts or view counts**, and edits are silent and do not move the message, so every pattern treats a tap (Mark seen, the badge, the nudge's Seen button; on a real card, any button) as "seen". **Next update** on each demo pretends the system edited the card while you were away.

- **Since last seen:** a banner counts the updates since you last looked, the latest status leads in bold, and an expandable "Earlier" list marks unseen lines 🆕 in bold and seen lines in italics. Each line carries a `tg-time` relative time that the Telegram client keeps current without any edit. Mark seen collapses it to "You're up to date".
- **Status badge + flow** (rich message): one glanceable message. The latest status is a coloured badge (blue while waiting, green once accepted) with 🆕; tapping it marks seen and it turns into a disabled grey "✓" badge. A **Show steps / Hide steps** button embedded in the text opens a vertical flow of every stage: seen stages are quiet grey "✓", stages that passed while you were away are green "🆕", the current stage is "🆕" (tappable until acknowledged, then "●") and future stages are "🔒 … pending". It opens already mid-flow with two unseen updates, so the idea is visible before any tap. Colour therefore means "new to you".
- **Rolling nudge:** the card is still edited silently, and each change also sends one short notifying reply under it with a Seen button. A newer change, Mark seen or Restart deletes the older nudge, so at most one is live; the nudge's Seen button deletes itself and marks the card seen. Its first line is the status, because that line is what the lock-screen preview shows.
- **Re-post latest:** each change deletes the card and sends a fresh one at the bottom of the chat (which notifies and moves it), with "Was: …" showing the last status you acknowledged. The status is the first line, so the lock-screen preview reads e.g. "🆕 ✅ Accepted by Ada — waiting for pickup time". The per-message state follows the new message id, so a tap that raced the delete gets the "expired" reply.

State is kept per message in the same temporary FSM storage as the six rich examples (`SeenDemo`, key `scratchpad_seen:<message id>`); nothing is persisted and no order RPC is called. Offline tests check the payloads, the in-place edit versus new-message behaviour, stale taps and balanced HTML, not live Telegram rendering of `tg-time` or the greyed disabled badge.

These six examples store temporary state per demo message in the existing dispatcher's
memory-backed FSM storage. A new `/eg`, clearing scratchpad input state, or a restart
expires those instances; tap a menu choice to open a fresh one. No state is persisted to order
tables. This temporary state is an interaction demo, not a replacement for production order RPCs.
API references: [rich buttons](https://docs.aiogram.dev/en/v3.31.0/api/types/rich_message_button.html),
[details](https://docs.aiogram.dev/en/v3.31.0/api/types/input_rich_block_details.html),
[disabled buttons](https://docs.aiogram.dev/en/v3.31.0/api/types/disabled_button.html).


- `tests/conftest.py` stubs the AWS secret (including the `tgram_rest_admin_*` keys), so `import config` works in tests.
- Handlers are tested through a real aiogram `Dispatcher` with a `RecordingSession` (no network); the database is replaced by `FakeInviteDb`, which mimics the three RPCs' return shapes. If an RPC's contract changes, change the fake in the same commit.
- The webhook tests cover 404 (unknown bot), 403 (bad or missing secret), invalid updates, handler failure still returning 200, and a protected retried update being handled once (the `t_inbox` outcome is asserted, not just the 200).
- **SQL against an isolated database:** `tests/sql/` applies the real migration files to a throwaway local Postgres and tests the functions, grants and races (8 concurrent claims -> exactly one winner). Set `ORDELO_TEST_DB_URI` to a local server (`tests/sql/conftest.py` refuses non-local hosts and resets the `public` schema); without it the tests are skipped. Never point it at the shared Supabase database.
- Nothing here proves the SQL itself: it has been parsed, and exercised live for `t_invite_preview` and the insert path, but the full claim path needs a real tap in Telegram.

## 9. Not done yet

- **Alias order prefixes:** order cards are looked up by the order number's prefix; a restaurant whose orders use an alias prefix (`_REST_REF_ALIAS_MAP`) gets no cards until `t_order_card_destinations()` resolves the alias.
- **Scheduling:** `telegram/t_order_alerts.sql` and `restaurant_admin/restaurant_ready_adjust_notices.sql` carry their live `cron.schedule` statements; `t_housekeeping()` (`telegram/t_housekeeping.sql`) is **not scheduled on live** (docs/to-do.md). Before the jobs were scheduled nothing was sent and nothing was purged.
- **Long cards:** an order with a very long item list is not truncated to Telegram's 4096 characters.
- **Order actions** are authorised per tap (claimed invite for the restaurant AND the invite phone in `restaurant_master.admins`). Ready and +10 / +20 are built (Phases 7-8, on the kitchen receipt). Not built: adjusting a takeaway pickup time, a takeaway `completed` writer (its receipt stays "ready"), and a tap on a card that has no ledger row (an old card sent before the migration is answered but not redrawn).
- **Phases 7-8 are scheduling and live checks for the owner:** apply `restaurant_ready_adjust_notices.sql`, schedule `job_t_receipt_refresh()`, put the dummy rider in `overwatch_list`, deploy, then run the live script (`test_support/test_restaurant_notices.sql`). Out of scope: rider-nearby (G) and availability enquiry (J).
- **Rider bot:** R1 (onboarding by verified phone) is live since 22 Oct. R2-R4 (thread per dispatch, the messenger in the agent, offers and the job conversation on Telegram) are live since 22 Oct (`migrations/rider_telegram_r2_r4.sql` applied, tested as a rider on both apps). The R5-R6 SQL VERIFY passes on live, including Telegram location storage, the WhatsApp-only shift question and paused-admin destinations. The owner confirms the app code is deployed and both command menus are republished; R5-R6 bot behavior was live-tested by the owner on 23 Oct. Restaurant admins still link by invite (no phone-verified flow). Job card (Amendment 6, 2026-12-08): built and tested offline; the SQL was applied live on 2026-12-08 (drift_check clean for its functions). Live Telegram verification (S7) and the code deploy are pending.

## Admin roster (P1 of the restaurant-admin onboarding plan)

Admins now link by **sharing their phone** (contact share, `contact.user_id` must equal the sender), not by invite. Telegram checks the roster in force (`restaurant_master.admins`) or overwatch. The roster comes from regular memberships in `live` and `closed`, and after the pending rollout from that restaurant's testers in `test`. Production retains the global tester pool until rollout. See [ADR 0023](adr/0023-restaurant-mode-derives-roster-hours-and-city.md) and [ADR 0024](adr/0024-testers-are-per-restaurant-and-the-rider-pool-moves-on-every-switch.md). Details: [plans/restaurant-admin-roster-onboarding-plan.md](../plans/restaurant-admin-roster-onboarding-plan.md).

| Piece | Where |
|---|---|
| Roster table, view, RPCs (`t_admin_link`, `t_admin_profile`, `admin_set_channels`, `admin_unlink_telegram`, `admin_roster_status`) | `ordelo_datamodels/restaurant_admin/admin_roster.sql` |
| Python wrappers | `ordelo/admin_roster.py`, `channels/telegram/admin_links.py` |
| `/start` (profile, contact ask, legacy invite fallback), `/whoami` | `channels/telegram/rest_admin/router.py` |
| Disabled `/channels` command and `ac1` callback implementation | `channels/telegram/rest_admin/channels.py` |
| `/manage` (one-time restaurant-admin dashboard link per restaurant, the Telegram twin of WhatsApp `/login`; overwatch members also get a System dashboard button) | `channels/telegram/rest_admin/manage.py` → `ordelo/dashboard_links.py` `issue("rest_admin")`; `/sysadmin` and the button: `channels/telegram/rest_admin/sysadmin.py` |
| Ops alerts (not on roster, Telegram account taken, relinked) | `channels/telegram/ops_alerts.py` |
| Sys-admin UI (one row per admin, channel control, unlink, copy bot link) | `restaurant-frontend/app/sys-admin/restaurants/page.tsx` and `.../[rest_ref]/admins/*` |

### Onboarding a restaurant admin (operator SOP)

A ready-to-run copy of this SOP lives in
[`notebooks/db_queries/restaurant_queries/how-to-onboard-restaurant-admin.sql`](../notebooks/db_queries/restaurant_queries/how-to-onboard-restaurant-admin.sql).

The link is the same for every admin and is not a secret: `t.me/OrdeloRestaurantBot?start=admin`
(built from `ordelo_config.TGRAM_REST_ADMIN_BOT_USERNAME`; copy it from the sys-admin page so a bot
change needs no doc change).

1. **Operator:** add the admin's phone as a regular member in the sys-admin restaurant editor
   or with `admin_membership_add`. Direct UPDATEs of `restaurant_master.admins` are refused.
   A regular membership alone does not put the phone on a test restaurant's roster.
2. **Operator:** send the admin the bot link.
3. **Admin:** opens the bot in a private chat, `/start`, taps **Share my phone number**. The router
   accepts the contact only when `contact.user_id == from_user.id` — a typed or forwarded number
   is refused.
4. `t_admin_link()` decides: `linked` | `relinked` (same phone, new Telegram account — the link
   moves, ops is told) | `already_linked` | `not_on_roster` (refused, ops told) | `tuid_taken`
   (that Telegram account is linked to another admin's phone — refused, ops told) | `bad_phone`.
5. On `linked` the admin's channels are set to Telegram only — WhatsApp alerts stop (D6). They get
   "You're linked" with their restaurants. Afterwards, `/whoami` shows the profile and `/manage`
   sends a one-time dashboard link per restaurant. Operators manage alert channels from the sys-admin page.
   `/off` and `/on` control pauses on all channels.

### Re-testing onboarding (unlink and relink)

`admin_unlink_telegram` clears the Telegram link and returns the admin to WhatsApp only; it is the
reset for re-running the onboarding flow (the sys-admin page's "Unlink Telegram" calls the same RPC):

```sql
SELECT admin_unlink_telegram('447700900123', 'test-reset');
-- {result: ok | not_found | not_linked}
```

It sets `tuid`, `tcid`, `t_username`, `t_first_name`, `t_linked_at` to NULL and `channels` to
`{whatsapp}`. `not_found` means no `restaurant_admin` row exists for the phone at all. Afterwards
`/start` → share the phone re-runs the full path and `t_admin_link` returns `linked` again
(channels back to `{telegram}`). Do not delete the `restaurant_admin` row — unlink is enough, and
deleting needs explicit approval.

- Same phone + same Telegram account without an unlink returns `already_linked` (channels are not
  reset) — unlink first if you want the fresh-link path.
- To test `not_on_roster`, use a phone that is neither on any roster in force nor on the overwatch list.
- To test `tuid_taken`, share a second rostered phone from an already-linked Telegram account.
- `admin_roster_status('<rest_ref>')` shows every roster phone's link state and channels; the
  sys-admin page reads the same data.

P1 keeps WhatsApp working: the `t_*` destination functions fall back to claimed invites for phones with no admin record (TRANSITION branches, removed in P3). `WHATSAPP_FOLLOWS_CHANNELS` is `False`, so `/channels` shows a note that WhatsApp will follow once P2 lands. Apply `ordelo_datamodels/migrations/admin_roster_p1.sql` (owner only), then run `test_support/test_admin_onboarding.sql` and `test_restaurant_notices.sql` against STRK.

## Order-card reminders and auto-accept

Source: `ordelo_datamodels/telegram/t_order_alerts.sql` (`job_t_order_alerts`, every 5 seconds; config rows near the end).

| Order kind | Status when created | Reminders? |
|---|---|---|
| Manually confirmed | `restaurant_unconfirmed` | Yes: offsets `0,15,30,45` seconds after the order, until someone decides it or the confirmation timeout fires |
| Configured auto-accept (`restaurant_master.auto_accept`, `rest_confirmation_method='configured_auto'`) | already accepted, with a default pickup time | No. One "auto accepted" notice and card only |
| Timeout auto-accept (`restaurant_timedout` / `auto_accept` set by `process_restaurant_confirmation`, cron 10 s) | `restaurant_unconfirmed` while it waits | Yes while it waits; stops once the timeout decides it |
| Timeout auto-decline (`auto_decline` + `declined`, when `{REF}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION = decline`) | `restaurant_unconfirmed` while it waits | Yes while it waits; the card then shows "Auto-declined (no answer in time)" (card status `auto_declined`, `t_order_card_status`) and an `auto_declined` notice replies to it |
| Declined (`restaurant_decline` / `auto_decline`) | n/a | Pending reminders are cancelled; the card shows "declined" |

How it works: the job seeds one `t_order_alerts` row per offset, only for orders from the last 15 minutes that are `restaurant_unconfirmed` and have at least one destination in `t_alert_destinations`. Any pending row is cancelled as soon as `t_order_card_row` no longer reports `restaurant_unconfirmed` (decided on Telegram or WhatsApp). After an outage only the latest due reminder is sent. Paused admins and admins whose channels exclude Telegram are skipped.
The offsets are due times relative to the order's `dtts`, not intervals between
cards; the job sweeps every 5 seconds, so sends can be later than their due
times. The CRDO, CRMS and STRK overrides are
`0,10,25,40,60,80,95,105,115`: nine checkpoints before the two-minute
decline threshold (applied and verified live 11 December 2026). A decision
or timeout causes the next alert sweep to cancel pending checkpoints. Neither
event is extended by the offsets. The 115-second checkpoint is best-effort.
A 2xx hook response marks a checkpoint sent; it does not prove Telegram delivery.
These overrides affect Telegram cards for all eligible orders at those restaurants,
including WhatsApp-origin orders; WhatsApp reminder transport is unchanged.

Operator controls (`ordelo_config`): `TGRAM_ORDER_ALERT_OFFSETS_SECS` is the global schedule (default `0,15,30,45`) and `<REF>_TGRAM_ORDER_ALERT_OFFSETS_SECS` overrides it for one restaurant. `parse_alert_offsets()` returns NULL for an absent, blank or unparseable value and the job does `COALESCE(per-restaurant, global)`.

| Value of `<REF>_TGRAM_ORDER_ALERT_OFFSETS_SECS` | Result for that restaurant |
|---|---|
| absent, blank (`''`) or unparseable | **Falls back to the global schedule** (the original `0,15,30,45`). Blank does NOT switch reminders off |
| `0` | **One card only** at order time, no repeats |
| a list, e.g. `0,30,60` | Cards at exactly those seconds after the order (sorted, distinct; junk entries skipped) |

Only a blank or unparseable **global** value turns reminders off, for every restaurant without its own override. There is no per-restaurant "off"; use `0`. The sweep re-seeds unconfirmed orders every run: a change can add new rows while old rows remain, with mixed `n`/`of_n` values. Switch in a quiet window. Example (STRK):

```sql
INSERT INTO public.ordelo_config (config_key, config_value, description)
VALUES ('STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS', '0,30,60', 'STRK override: seconds after a new order at which the Telegram order card is (re)sent.')
ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value;
```

Status: derived from the SQL; not yet confirmed live with an auto-accept restaurant (place a test order on one and check the card arrives once).

## Change log

- 2026-12-16 — Disabled restaurant-admin self-service alert channel changes. The command is absent from Telegram menus and help. The alert channel router and its buttons can be re-enabled with `ADMIN_CHANNELS_ENABLED` in `channels/telegram/rest_admin/commands.py`.

- 2026-12-16 — The restaurant bot can send rider readiness surveys. The response RPC checks the sending bot and stores the first readiness answer. The survey's Demo button opens the rider bot's practice delivery and stays visible after the reply. Applied the survey RPCs to shared Supabase and verified the reply and demo link with one test rider through the local webhooks. [Survey operator guide](telegram-surveys.md)

- 2026-12-14 — Kitchen receipts show a vertical text timeline. The kitchen phase keeps progress in a collapsed section. After handover the timeline is visible and order details fold away. Receipt edits keep the same message ID. The snapshot supplies the recorded pickup time while the matching dispatch is picked up. [Basic 2 plan](../plans/telegram-kitchen-receipt-basic-2.md)

- 2026-12-12: Customer delivery-instruction updates (WhatsApp support phase 4). The database POSTs a one-time ticket to `/customer-support/rider-instructions`; OrdeloAgent answers 204, claims the revision, rebuilds `food_order.notes` from the kitchen note, checkout instructions, latest chat instruction and map-pin note where present. Save and apply refuse updates once the order is delivered or finished; updates after pickup are allowed (14 Dec 2026). The rider agent attempts an in-place edit of the Telegram job card and sends a new "📝 Heads up" reply with the latest notes and optional 👍 Got it. The new message can go out even if the edit fails. WhatsApp riders get the text reply only. OrdeloAgent then tries to mark the revision notified. See [operations](ordelo-wa-operations.md#13-customer-delivery-instruction-updates). Files: `utils_common/ordelo_wa/instructions.py`, `utils_common/web_ordering/delivery_notes.py`, `watomation/routers/customer_support_hooks.py`. The route sits on the existing `/customer-support` router (`fapp_ordelo_agent.py`).

- 2026-12-12: Customer-support escalation alert (WhatsApp support phase 3, Telegram only). The database POSTs a one-time ticket to `/customer-support/overwatch-alert`; OrdeloAgent answers 204, claims the case (`ordelo_wa_support_claim`), sends one plain-text message per overwatch admin linked to Telegram with the restaurant-admin bot (no transcript; the summary strips recognised links, emails, UK postcodes and longer digit sequences), then records the counts (`ordelo_wa_support_record`). Files: `utils_common/ordelo_wa/support.py`, `channels/telegram/support_alerts.py`, `watomation/routers/customer_support_hooks.py`. The route sits on the existing `/customer-support` router (`fapp_ordelo_agent.py`).

- 2026-12-12 — Restaurant order cards recheck the order after showing pickup buttons. If a pickup was saved while Accept still held the cards, the handler refreshes stale copies immediately. The selecting admin sees the saved time in bold and in the callback confirmation. Delivery kitchens still wait for the kitchen receipt.

- 2026-12-16: ADR 0024 per-restaurant tester memberships and tester RPCs implemented locally; Telegram keeps checking the roster in force. Production rollout remains pending.
- 2026-12-12: ADR 0023 applied to the live database. Regular admins come from membership; test restaurants use the global tester roster. Telegram still checks the roster in force. Operators edit memberships in the sys-admin page or through RPCs and change restaurant mode with ordelo_env. Guide: [restaurant-mode.md](restaurant-mode.md).

- 2026-12-11: Rider job card shows 📝 Customer notes: the order's notes minus the kitchen note (delivery instructions and the map-pin warning), on the assigned, confirm and picked-up cards, never on the offer (`job_card.rider_note`, read by `rider_job_card.read_rider_note`). Riders had never received delivery instructions before.
- 2026-12-11: Kitchen receipt snapshots and `/manage` use storefront-based customer disclosure; Ordelo delivery shows an identifier and outward postcode, rider line and kitchen note only. Direct receipts are unchanged. Old snapshots fail closed, including notes. Applied and verified live (STRK-NJSP-22 delivery, STRK-HHHY-23 collection; direct receipts compared unchanged); [ADR 0022](adr/0022-the-storefront-decides-who-sees-customer-details.md).
- 2026-12-11: Applied and verified live (STRK-BSXS-20: 9 alerts at 0..115 s, auto-decline at 2 min): nine Telegram admin-card checkpoints for CRDO, CRMS and STRK; [rollout and rollback](../notebooks/db_queries/restaurant_queries/telegram_order_alert_offsets_rollout.sql). Global and BNAT schedules are unchanged.

- 2026-12-10: The rider practice delivery displays £10.43 for the 2-mile trip.
- 2026-12-10: Both guided `/demo` journeys put the card content first, followed by a divider, italic demo help and an explicit next action. The rider’s code prompts and retries end with the number to type and send. The restaurant’s rich receipts and HTML fallbacks use the same instructions.
- 2026-12-10: Restaurant-admin guided demo: `/demo` on the restaurant bot is a practice order (new-order card, Accept, a pickup time, "looking for a rider", the kitchen receipt, picked up, delivered, then "Was everything clear?"). The rider demo's code became a shared engine (`ordelo_surveys/demo/engine.py`) with a thin adapter per bot (`rider/`, `restaurant/`); see [ADR 0021](adr/0021-guided-demos-share-one-engine-with-a-thin-adapter-per-bot.md). New SQL (applied to live 10 Dec 2026): `t_demo_identity` and changed `t_survey_run_*` bodies in `telegram/t_surveys.sql`, and `t_admin_awaiting_order` in `restaurant_admin/t_admin_awaiting_order.sql`, a guard that ends the demo while a real order awaits Accept or Decline (abandon reason `live_order`). Menu: `/demo` follows `/manage` in the default and admin-and-ops menus, and is not in the ops-only menu. After a new link or a relink the bot adds "Send /demo for a quick practice order." The demo file is `ordelo_surveys/surveys/restaurant-demo-v1.json`; `--dry-run` and `--report` (admin phone masked) work, `--invite-slug` and the send modes are refused. Code is built on the branch; the live loop and the bot menu republish are pending. Guide: [telegram-surveys.md](telegram-surveys.md#10-guided-demo-demo).

- 2026-12-08. Rider job card redrawn in place (assigned / confirm / picked up / cancelled / reason given / delivered) with 🚫 Cancel job; reason by fixed buttons (`RIDER_CANCEL_REASONS`, `rider_cancel_reason_set`); thread closes at cancel; overwatch alert per cancel; WhatsApp reason list; `dispatch_cancel_before_pickup` checks the status inside its UPDATE. Files: `ordelo/rider_messaging/job_card.py`, `ordelo/rider_job_card.py`, `ordelo/cancel_reasons.py`, `channels/telegram/rider/jobs.py`, `channels/telegram/keyboards.py`, `ordelo/agents/rider_agent.py`, `watomation/on_callback_wa_handler.py`.
- 2026-12-08 (after live test). The reason buttons no longer sit on the old job card, which is scrolled out of sight. After a confirmed cancel the card reads "🚫 You cancelled this job" with no buttons and ONE new last message asks "Why did you cancel *ORDER*? Tap one:" with the buttons (`RiderMessenger.ask_cancel_reason`, `keyboards.rider_cancel_reason_kb`); the rider is not told the job went to other riders. A reason tap edits that message to "Thanks, noted: <label>" without buttons; an expired tap strips them. `CANCELLED_TEXT` is gone; `job_card_view` and `redraw` lost their `reasons` parameter. Files: `ordelo/rider_messaging/{models,port,job_card,telegram,whatsapp,fake}.py`, `ordelo/rider_job_card.py`, `ordelo/agents/rider_agent.py`, `channels/telegram/{keyboards.py,rider/jobs.py}`.

- 2026-12-08. Ready takeaway receipts offer Collected; Telegram taps use the shared atomic collection RPC and refresh receipt copies. A five-minute SQL job completes eligible web takeaways after two hours. [Receipt](../channels/telegram/rest_admin/receipts/) · [RPC](../ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql) · [Job](../ordelo_datamodels/takeaway/job_takeaway_auto_collected.sql). Local verification only; rollout and live checks remain pending.

- 2026-12-06. Updated pickup reminders: riders at 7 and 2 minutes before pickup; restaurant admins at 10, 5 and 2 minutes before. The shared pickup-alert cron runs every minute. After-pickup offsets and message wording are unchanged; existing seeded deliveries retain their reminders. [SQL defaults](../ordelo_datamodels/dispatch/job_rider_pickup_alerts.sql) · [Guarded rollout and rollback](../notebooks/db_queries/pickup_alert_timing_2026_12_06.sql)

- 2026-11-24. Delivery and collection timeout hooks share the effective pickup default used by the dashboard. The delivery hook guards against replay before sending the notice. The separate storefront policy rollout sets two-minute timeout auto-decline for CRDO, CRMS and STRK and keeps the first-decision-wins behaviour for admin taps. [Pickup time logic](pickup_time_logic.md) · [Rollout SQL](../notebooks/db_queries/restaurant_queries/web_storefront_confirmation_policy.sql)

- 2026-12-09: Guided demo (`/demo`): a practice delivery on the rider bot with dummy messages, typed demo codes 23 and 47 (77 and 44 are rejected), a live-job guard and a Yes/No check that alerts ops on No. New `t_survey.kind`, table `t_survey_run` and six `t_survey_run_*` RPCs in `telegram/t_surveys.sql`; code in `ordelo_surveys/demo/`; `DemoTap` (`dm1`) in `callbacks.py`; `/demo` in `commands.py` (not in the inflight menu); invite file `rider-demo-invite.json`; `--report [--invite-slug]` and `--dry-run` for the demo file. SQL applied to live 2026-12-09 and verified on the local test host with the test riders; code not deployed, bot menu not republished. Guide: [telegram-surveys.md](telegram-surveys.md#10-guided-demo-demo).
- 2026-12-09: Survey code moved (no behaviour change) from `channels/telegram/{surveys,survey_definition,survey_send,survey_router}.py` and `scripts/send_survey.py` into the `ordelo_surveys/` package (`storage`, `definition`, `send`, `router`, `ui`, `cli`); run `python -m ordelo_surveys`; `scripts/send_survey.py` is a shim; definitions are in `ordelo_surveys/surveys/`; `SurveyTap` stays in `callbacks.py` (inbox policy test).
- 2026-12-09: Rider surveys applied to live and smoke-tested through the local tunnel (2 sent, taps and a reminder recorded). Reference and agent runbook: [telegram-surveys.md](telegram-surveys.md), [rider-survey skill](../.claude/skills/rider-survey/SKILL.md).
- 2026-12-01: Rider surveys: tables `t_survey` / `t_survey_recipient` and eleven RPCs in `telegram/t_surveys.sql` (upsert with definition lock, recipients from `rider_master`, send/fail/retry, first-tap-final `t_survey_respond`, reminders, close, report); wrapper `channels/telegram/surveys.py`, operator script `scripts/send_survey.py`. Isolated-database tests only (`tests/sql/test_t_surveys_sql.py`); not applied to live.
- 2026-11-19: Telegram portal links ([ADR 0017](adr/0017-portal-access-is-decided-per-request-in-sql.md)). Overwatch members can link to the restaurant bot without a restaurant (`t_admin_profile` `ops_only`); `/sysadmin`, the System dashboard button under `/manage` (`sa1:go`) and a per-chat scoped menu (`rest_admin/menu.py`) for overwatch only; rider `/portal` alias. All links come from `ordelo/dashboard_links.py` over new SQL mints that check authority in the same transaction; relinking a phone to another account (or unlinking) revokes its dashboard sessions. Dashboard links are GET-safe (restaurant-frontend `lib/dashboard-activation.ts`). Verified offline, isolated SQL and live (webhook-injected updates to the owner's chat + browser). Files: `channels/telegram/rest_admin/{manage,sysadmin,menu,commands,router,channels}.py`, `channels/telegram/{admin_links,callbacks}.py`, `channels/telegram/rider/{dashboard,commands}.py`, `ordelo/dashboard_links.py`, `admin_dashboard/auth_sessions.sql`, `restaurant_admin/admin_roster.sql`.
- 2026-11-18. Aligned vocabulary with the [canonical glossary](../GLOSSARY.md). A delivery assignment schedules the kitchen receipt, and the receipt tells staff when to start. Rider conversations follow dispatch assignments.
- 2026-11-17: Kitchen start signal (ADR 0015): shared `kitchen_instructions` wording for delivery hold, receipt start and no-rider cancellation on Telegram and WhatsApp. Delivery pickup-set/auto-accepted cards stay terminal with hold lines; open receipts lead with a size-2 start heading and current pickup time, reverting after Ready. Takeaway never holds. No-rider admin notices restored for every delivery, including configured auto-accept; overwatch/customer/payment paths retained. Offline verification; phone notification preview and live harness checks remain pending. No SQL definitions or configuration changed.

Add one line per change, newest first: date, what changed, files.

- 2026-11-30. Burger Nation WhatsApp simulation quick replies now open the Telegram rider join flow. Added a read-only pending-invite lookup and common join fallback. [Notebook](../notebooks/db_queries/fake_dispatch_bnat.py) · [Callback](../watomation/on_callback_wa_handler.py) · [Invite RPC](../ordelo_datamodels/telegram/t_rider_invites.sql)

- 2026-11-27: Rider invite claim alerts are woken by pg_cron ([ADR 0019](adr/0019-scheduled-work-is-owned-by-pg-cron.md)), not an app loop: `job_rider_invite_alerts` (every minute, POST only when due) → `app_hook_post` → `POST /rider-hooks/invite-alerts` → `invite_alerts.sweep_pending()`. The rider invite RPCs moved from the migration to `telegram/t_rider_invites.sql`; the owner files took the migration's other definitions byte for byte. Isolated-database and offline tests only; not applied to live. Files: `platform/app_hook_post.sql`, `telegram/{t_rider_invites,job_rider_invite_alerts,t_invites,t_rider_onboarding,t_order_alerts,t_admin_pauses}.sql`, `core/rider_master.sql`, `restaurant_admin/{admin_roster,restaurant_order_decision}.sql`, `watomation/routers/sweep_hooks.py`, `channels/telegram/rider/invite_alerts.py`, `watomation/fapp_ordelo_agent.py`, tests.

- 2026-11-16: Clarified STRK's Telegram order-card offset schedule and its relationship to restaurant confirmation timeout; updated the STRK config update script's descriptions without changing live data.

- 2026-11-06: Documented the roster onboarding SOP (bot link, contact share, `t_admin_link` results) and the `admin_unlink_telegram` reset for re-testing, under "Admin roster"; marked section 7 invites as the legacy path. Same SOP added to the database-operations skill. Docs only.

- 2026-10-27: Rider exit requests use shared status guards and confirmation buttons on Telegram and WhatsApp. Post-pickup requests are refused and alert overwatch. Callback actor and active thread are checked; offline verification only. No SQL change; concurrent pickup/cancel remains a database race to resolve before relying on this as an absolute guarantee.

- 2026-10-27: Rider reminder cycles restart after another offer is declined; overwatch escalation is once per dispatch round. r2 SQL and code are prepared; SQL application and live testing remain owner-run.

- 2026-10-27: Telegram rider offers repeat at configured offsets until accepted or the rider is unavailable; each copy replaces its predecessor, and an unanswered order escalates once. r1 was applied and tested as recorded in the plan; r2 application and live verification remain owner-run. See [plan](../plans/rider-dispatch-alerts-plan.md).

- 2026-10-26: Rider `/my_jobs` opens the dashboard through an automatic browser POST; a bare GET remains non-consuming, but JavaScript-capable link scanners can activate a link. The origin check uses `RESTAURANT_MENU_APP_URL`. See [rollout guide](rider-dashboard-rollout.md).
- 2026-10-27: Owner confirmed the rider dashboard cutover, `/my_jobs` registration and coordinated releases are complete; riders open their jobs dashboard directly. The sysadmin payout report issue was resolved by deploying the backend permission/auth changes with frontend upstream error handling. See [rollout guide](rider-dashboard-rollout.md) and the frontend `ENV_SETUP.md`.
- 2026-10-26: Rider `/my_jobs` implemented: verified actor → private single-use dashboard link; browser GET is non-consuming and POST exchanges it. Current/Completed read-only views, completed-only earnings, paid date and masked profile; inactive riders retain history. New service-only session/jobs RPCs, relink revocation, actual heartbeat, direct-access grant restrictions and authenticated payout/debug routes. Old rider HTTP mint/summary/proxy paths removed. At implementation time only offline and isolated verification had run; see the owner rollout status in [rollout guide](rider-dashboard-rollout.md).
- 2026-10-26: Restaurant bot `/manage`: sends a one-time link to the restaurant-admin dashboard (the same `auth_sessions` magic link as WhatsApp `/login`: 30 minutes, works once), one "Manage <restaurant>" URL button per restaurant the linked admin is on (phone and restaurants from `t_admin_profile`). Private chats only; link previews are off and the URL is only in the button, because the frontend activates the token on GET and a Telegram preview would use it up; if Telegram refuses the button URL (http:// or localhost) the links go as text, previews still off. `mint_dashboard_session()` now delegates to the new `mint_dashboard_session_for(phone, rest_ref)`; WhatsApp `/login` is unchanged. No SQL change. Offline tests only; republish the command menu (`notebooks/telegram/tgram_setup_bot.py`) to show `/manage` in the Telegram `/` menu. `rest_admin/manage.py`, `router.py`, `commands.py`, `rest_admin_auth_session.py`, tests.
- 2026-10-23: Kitchen receipt phases (plans/telegram-receipt-phases-plan.md, D55-D62): `Receipt.phase` (kitchen / handed_over) and `Receipt.timeline(viewer)` are decided once and read by both the rich and the HTML form. The progress flow is one disabled button per step (✓ done, green latest, 🔒 still to come, red when the rider is gone), inside the closed Progress block while cooking and open under the badge once picked up / collected; after handover the pickup time, code, items, money, notes and customer fold into a closed "Order details" block (HTML: expandable quote), rider line stays. The relative-time line is gone. `t_receipt_snapshot` gained `accepted_by` / `accepted_at` / `accepted_auto` (read-only; accepted_at is empty once the pickup was moved); Python defaults them so SQL and Python deploy in either order. `/eg` gained "Receipt phases" (the real receipt in five states) and "Rows in details" (live probe). Offline tests only; SQL tests written but not run; not yet checked live. `receipts/model.py`, `restaurant_ready_adjust_notices.sql`, `scratchpad.py`, tests.
- 2026-10-23: Kitchen receipt sent and edited as a rich message (owner decision: receipts only, on for everyone, HTML fallback on error, no seen-state): status badge coloured by state (blue preparing, green ready / picked up / delivered, red rider gone), a native collapsible Progress flow, Ready / +10 / +20 embedded, and a tap on the badge (`OrderAction.a = "st"`) that only redraws the copies. `TelegramIO` tries rich first and falls back to the HTML form on a definitive rejection only (never on a timeout); gone and locked copies stay rich so a rich message is never edited to plain text. Offline tests only; not yet checked live. Order cards and notices unchanged; no SQL, webhook or config change. `receipts/model.py`, `receipts/__init__.py`, `order_cards/io.py`, `order_cards/model.py` (`View.rich`), `orders.py`, `callbacks.py`, tests.
- 2026-10-23: `/eg` status badge example reworked into "Status badge + flow": a coloured latest-status badge plus a collapsible vertical step flow (seen ✓, new-to-you 🆕, current, 🔒 pending), opening mid-flow so it reads at a glance without clicking through. `scratchpad.py` (`seen_step_button`, `seen_badge_message`, `sn_toggle`), `test_scratchpad.py`, this guide; no database or webhook change.
- 2026-10-23: The scratchpad command is now `/eg` (shorter to type); `/scratchpad` still works as an alias. In-bot messages, the unmount comment, the notebook note and tests updated; the published command list is unchanged until the owner registers `eg`. `scratchpad.py`, `bots.py`, `test_scratchpad.py`.
- 2026-10-23: Lock-screen preview for the notifying `/scratchpad` status examples: the Rolling nudge and Re-post latest messages now lead with the status line (an edit never notifies, and the preview is the first line of a new message). `scratchpad.py`, `test_scratchpad.py` and this guide updated; no database or webhook change.
- 2026-10-23: Four "latest status since you last looked" examples added to `/scratchpad` (31 entries): Since last seen (unseen-count banner, 🆕 unseen history, relative `tg-time`), Unread status badge (coloured rich button that greys out once tapped), Rolling nudge (silent edit plus one replaceable notifying reply) and Re-post latest (delete and re-send with "Was: …"). Telegram has no read receipts, so a tap is the only "seen" signal. `scratchpad.py` (`SeenDemo`, `seen_card`, `seen_badge_message`, `run_seen_demo`), `test_scratchpad.py` (74 tests) and both guides updated; no database or webhook change.
- 2026-10-23: R5-R6 and the rider inflight guard are live and verified by the owner: app deployed, both menus published, drift_check.py successful, job_pause_sweep active (every five minutes on live; the file's one-minute target is not applied), rider /on /off /shift and restaurant-admin pauses working, the delivery_inflight guard holding, and the full delivery flow on Telegram and WhatsApp with no regression. Earlier entries saying deployment, the schedule or drift_check were unconfirmed are superseded.
- 2026-10-22: Rider inflight availability guard: the owner re-applied `availability/pauses.sql`; a read-only live catalog check found `delivery_inflight` and `on_job` in both pause functions, with the operator exception in `pause_end()`. The app update is not yet confirmed deployed. It refuses `/off`, `/on` and old pause taps during a job; `BotCommandScopeChat` hides those commands and restores the default menu after completion/cancellation; `/shift` and `/help` reconcile it. Source, dispatcher tests, ADR 0013 Amendment 2 and both guides updated; isolated SQL and live Telegram behavior remain untested here.
- 2026-10-22: R5-R6 database application checked read-only after the owner reran `restaurant_ready_adjust_notices.sql`: migration VERIFY is `true / 7 / true / true / 4 / 0`; `t_receipt_snapshot()` and `t_notice_targets()` now use `t_alert_destinations()` so new Telegram receipts and notices exclude paused admins. The owner confirms app deployment and both command menus. The live pause sweep is active every five minutes; the file targets every minute and has not yet been applied to that schedule. Full `drift_check.py` could not complete on the local scratch Postgres because pgvector and PostGIS are absent. Live R5-R6 bot checks remain unconfirmed in this record.
- 2026-10-22: Rider bot R5-R6 built (ADR 0013): rider `/shift` `/off` `/on` and Telegram location replies (`telegram_current`, mapped to `whatsapp_current` for restaurant-agents), the `/pause-hooks/sweep` route, Telegram riders out of the daily shift question, the shift "Yes" refused for non-active riders, restaurant-bot `/off` `/on` with the last-admin guard, new alerts skip paused admins (`t_alert_destinations`; existing cards stay live; WhatsApp untouched). Pause taps `rp1:` / `ap1:` are inbox-protected and acknowledge redelivered taps. One migration `migrations/rider_telegram_r5_r6.sql`; harness `test_support/test_rider_pauses_and_locations.sql`; both guides regenerated.
- 2026-10-22: Inbox deduplication moved from dispatcher middleware to selected handlers: order and kitchen taps, invite Yes, verified rider contact, signup, offer and job-card taps, plus rider text with an active Telegram thread. Read-only, fallback, scratchpad and unmatched updates use no inbox RPCs. `done` for background agent turns means queued. `channels/telegram/inbox.py`, bot handlers, tests, SQL header, ADR 0011 Amendment 4, and both guides updated; no database migration.
- 2026-10-22: R2-R4 applied and deployed by the owner (`migrations/rider_telegram_r2_r4.sql`, `/job` in the menu); a rider job tested live on Telegram and WhatsApp. Headers of `dispatch/delivery_dispatch.sql` and `agent_threads/rider_threads.sql` now say live.
- 2026-10-22: Rider bot R2-R4: one rider thread per dispatch (`agent_threads/rider_threads.sql`, `ordelo/agents/rider_threads.py`; the runner never creates a thread on a late hook); the agent's run context holds a `RiderMessenger` (WhatsApp output unchanged, pinned by tests); `delivery_dispatch.channel` / `channel_msg_ref` / `thread_id` with the stamping trigger; `ordelo/dispatch_actions.py` shared by both channels; rider bot `rider/jobs.py` (`ro1:` / `rj1:` taps, `/job`, text to the agent, other-channel pointer); Telegram offers edited to taken / the job is yours / expired. Migration `migrations/rider_telegram_r2_r4.sql`, harness `test_support/test_rider_telegram_jobs.sql`; `test_restaurant_notices.sql` STAGE 0 closes fake-job threads and requires an active dummy rider. R1 migration marked applied.
- 2026-10-22: Both Telegram notebooks now select `rest_admin` or `rider` with `BOT_KEY` in their first cell. Setup uses the selected settings, dispatcher, webhook URL and command list; scratchpad uses the selected bot and skips its restaurant-admin-only rich text button demo for riders. `notebooks/telegram/tgram_setup_bot.py`, `notebooks/telegram/tgram_scratchpad.py`.
- 2026-10-22: Rider bot R0 + R1 scaffold (ADR 0011 Amendment 3, ADR 0012 Amendment 1, ADR 0013): `config.tgram_setting.optional_bot` / `rider_bot`, `bots.build_rider_dispatcher`, `channels/telegram/rider/`, `rider_links.py`, `RiderSignup` / `RiderOffer`, `ordelo/rider_messaging/`, `ordelo/pauses.py`; SQL `core/rider_master.sql` (target shape), `telegram/t_rider_onboarding.sql`, `availability/pauses.sql`, `availability/job_pause_sweep.sql`, `get_available_riders` gate, `migrations/rider_telegram_r1.sql`, harness `test_support/test_rider_onboarding.sql`; `tests/sql/conftest.py` fixed (missing files, pg_cron stub). Apply the migration (pre-checks first), add the `tgram_rider_*` secrets, deploy, register the rider webhook.
- 2026-10-16: Added Salisbury Mini App to `/scratchpad`: private-chat `WebAppInfo` button opens the real `https://restaurant.ordelo.app/town/salisbury` storefront inside Telegram. Router, dispatcher test and both guides updated; no webhook/menu registration changed.
- 2026-10-16: Six restaurant-focused rich-message scratchpad examples: native receipt details/table, coloured decisions, expandable Show progress with genuinely disabled completed/future steps, and embedded prep-preset, pickup-time and ready/hold controls. Temporary per-message demo state guards completed actions and preserves selected timestamps; dispatcher tests cover the payloads and transitions. `scratchpad.py`, `test_scratchpad.py`, recording-session support in `conftest.py`, and both guides updated. Orange represented by 🟠 because the Bot API has no orange button style.
- 2026-10-16: Main-bot `/scratchpad` playground in `rest_admin/scratchpad.py`, mounted before the main router in `bots.py`; 20 private-chat demos, working rich-text button callbacks and demo order/tracker controls, scoped reply-keyboard input and offline dispatcher tests. Notebook cell 7a reuses the renderer; separate-token/polling cells removed. Unmount with one router include; existing webhook and business actions retained.
- 2026-10-16: `notebooks/telegram/tgram_scratchpad.py` cells 7a–7b demonstrate `RichTextButton` inside a rich-message paragraph, callback acknowledgement and in-place status/button edits with aiogram 3.31.0; optional polling uses a separate demo bot and refuses an existing webhook. Verified offline; no live send or webhook change.
- 2026-10-16: Files renamed to `telegram/t_inbox.sql`, `t_invites.sql`, `t_order_alerts.sql`; `t_sent_messages` (+ its RPCs) and `t_housekeeping()` split into `telegram/t_sent_messages.sql` and `telegram/t_housekeeping.sql`; every file reconciled with live and documented to the standard in `ordelo_datamodels/README.md` (plan: `plans/ordelo-database-organisation-plan.md`).
- 2026-10-16: SQL moved out of `migrations/` into feature folders: `ordelo_datamodels/telegram/` (`create_t_inbox.sql`, `create_t_invites.sql`, `create_t_order_alerts.sql`) and `ordelo_datamodels/restaurant_admin/` (`restaurant_order_decision.sql`, `restaurant_ready_adjust_notices.sql`); `init_delivery` / `init_takeaway` no longer `RETURNING *`.
- 2026-10-15: Phase 8a, plain restaurant notices on both channels: `restaurant_notifier` gains `AutoAccepted`, `RiderAlert`, `DeliveryCompleted`, `Feedback`; new `rest_admin/notices.py`; call sites in `delivery_hooks` (auto-accept notice now sent AFTER the update, for both channels), `takeaway_hooks`, `rider_agent` and `customer_hooks` switched to `restaurant_notifier.notify`; `wa_senders` gains `admin_auto_accept_notice`, `admin_delivery_completed`, `rider_alert_text` and loses the dead `admin_delivery_driver_nearby` / `admin_delivery_complete_notification` and `REST_MASTER`; tests now default the Telegram side to a no-op (`quiet_telegram_notices`).
- 2026-10-15: Phase 7, kitchen receipts and actions: `restaurant_ready_adjust_notices.sql` (shared Ready / adjust RPCs, receipt and notice functions, `job_t_receipt_refresh`), `restaurant_actions.py`, `rest_admin/receipts/`, `restaurant_notifier` (`KitchenReceipt`, `TakeawayReceipt`), WhatsApp Ready / +10 / +20 handlers switched to `restaurant_actions` (texts unchanged), `FakeActionsDb`, `FakeReceiptStore`, SQL and live-script tests. Apply the migration, schedule `job_t_receipt_refresh()`, then deploy.
- 2026-10-25: documented that order-card reminders run only for unconfirmed orders (not configured auto-accept); section "Order-card reminders and auto-accept".
- 2026-10-24: Admin roster P1: `admin_roster.sql`, contact-share linking, `/channels`, retired invite Yes button, sys-admin roster UI, `admin_roster_p1.sql` migration (not yet applied), `test_admin_onboarding.sql`, SQL / Python / frontend tests.
- 2026-10-15: Phase 5, Telegram taps: `OrderCards.tap`, `rest_admin/orders.py` (`build_orders_router`, one `OrderAction` handler), `CardStore.decide` / `set_pickup`, SQL `t_order_admin_phone` / `t_order_decide` / `t_order_set_pickup` appended to `restaurant_order_decision.sql` (re-run it), `FakeCardStore` decide/set_pickup, dispatcher-level tap tests, SQL tap tests. Authorised by the Telegram user id only (group-ready).
- 2026-10-15: Phase 4, order cards (remind / refresh) + ledger: `create_t_order_alerts.sql` (`t_order_alerts`, `t_sent_messages`, card functions, `job_t_order_alerts`, `t_housekeeping`), `channels/telegram/rest_admin/order_cards/` (`model`, `store`, `io`, `OrderCards`), `OrderAction`, `TelegramBot.cards`, `POST /telegram/rest-admin/order-alerts`, `FakeCardStore`, model / cards / route / SQL tests. Run the migration, deploy, then schedule the two cron jobs.
- 2026-10-15: Phase 3, shared decision functions + R1-a: `restaurant_order_decision.sql` (`'declined'` allowed on `delivery_summary.status`, `restaurant_admin_label`, `restaurant_order_decide`, `restaurant_order_set_pickup`), `utils_common/order_management/restaurant_decision.py`, WhatsApp accept/decline/pickup handlers switched to it (a losing tap is told who decided), delivery decline handler now terminal + payment cancel + customer notice (mirrors takeaway), `FakeDecisionDb`, SQL tests. Run the migration before deploying.
- 2026-10-15: Phase 2, durable inbox: `t_inbox` + `t_inbox_claim` / `t_inbox_finish` (`create_t_inbox.sql`), `channels/telegram/inbox.py` (`InboxMiddleware`, at-most-once, fail open), registered in `bots.py`; `FakeInboxDb`, `tests/channels/telegram/test_inbox.py`, `tests/sql/` isolated-database tests. Run the migration before deploying.
- 2026-10-15: Telegram layer scaffold: settings (fail-fast), registry, webhook route, restaurant-admin bot, invite flow (`t_invites`, three RPCs, `invites.py`), service-role client, delivery-lag logging, notebooks, tests, docs. Renamed `tgram_*` database objects to `t_*` (run `drop_tgram_invites.sql`, then `create_t_invites.sql`).
