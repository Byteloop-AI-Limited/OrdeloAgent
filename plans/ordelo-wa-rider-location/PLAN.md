# Rider location in the Ordelo WhatsApp chat

**Status:** plan, 14 Dec 2026. Decisions taken with the owner in a grilling session. Nothing is implemented yet; build only after the owner approves.

**Goal.** A customer in the Ordelo WhatsApp chat (the peer, `restaurant-agents/apps/ordelo_agg`) asks "where is my rider?" after pickup. The chat then either shares a timestamped location pin or asks the rider for one, just as ELAS, BNAT and SFCS do today. The rider must never be spammed.

**Source decisions.**
- **D31 and D33:** `plans/2026-12-12-ordelo-agg-interview.md:124-130`. They were deferred as Future work by `plans/ordelo-wa-support-release/PLAN.md:15,28,46`; this plan brings them back.
- **D32, the arrival estimate:** stays deferred.

Abbreviations: **OA** = `/Users/basavaraj/bloop/OrdeloAgent`, **RA** = `/Users/basavaraj/bloop/restaurant-agents`, **P** = `RA/apps/ordelo_agg/src/ordelo_wa_agent`.

---

## 1. Owner decisions (14 Dec 2026)

| # | Decision | Notes |
|---|---|---|
| L1 | **Scope: D31 and D33.** D32 (the arrival estimate) is deferred. | The driving helper (`OA/utils_common/maps_service/address_resolver.py:458`, synchronous, no timeout) is not touched. |
| L2 | **A new requester `location_requested_by = 'ordelo_wa'`.** `requester_id` is the chat phone, checked against an active `ordelo_wa_subscription` for the order. | Same check as `rider_instruction_save` (`OA/ordelo_datamodels/ordering/rider_instruction_update.sql:140-145`). The `customer` and `restaurant_admin` rules are unchanged. Web orders store a W-id as `delivery_summary.customer_id`, so the chat cannot pose as `customer`. |
| L3 | **One SQL decision function, `wa_location_demand()`.** It covers the lock, the inflight and pickup checks, the 5-minute fresh reuse, the 5-minute cooldown, the cap and the insert. The chat calls it through a service-role RPC, and `WaLocation.request` calls the same function. | The rules then live in one place (the CLAUDE.md RPC pattern). The chat gets the real outcome in the same turn. |
| L4 | **Return path: the request's own `request_id` is a one-time location ticket.** OA POSTs `/rider-location-wake` to the chat; the chat claims, sends and finishes. | No new table or column, and no new cron job. The existing route columns record the claim. The existing minute sweep gains one extra re-wake call. The order-event queue was rejected (milestone-only `update_due`, model-written, and supersede and merge would mix the pin into an unrelated update). |
| L5 | **Anti-spam.** The existing 5-minute fresh reuse, 5-minute cooldown (coalescing) and one prompt per message stay. **In addition, a chat request may prompt the rider at most twice per dispatch**, counting prompts from every requester. After that the chat gets `limit_reached`, re-shares the last pin if there is one, and offers Overwatch. | The restaurant agents' behaviour is unchanged. Two prompts = D31's ask plus D33's one retry. |
| L6 | **The pickup-point pin is sent, labelled** "Collected from the restaurant at HH:MM". | This is the `restaurant_confirmation` observation recorded at pickup and reused for 5 minutes. |
| L7 | **A pin that arrives later is sent without the model**: a location pin quoting the order's receipt, plus a short note in the chat thread. | No LLM call per pin. |

Rules carried over from the instruction tool and D31/D33:
- **Before pickup:** the chat answers from the order facts and makes no request.
- **Collection orders:** `not_delivery`.
- **Which order:** the order the customer names (if linked), then the selected order, then the tracked order (`P/support_tools.py:73-76`).
- **30 minutes after pickup:** if `timing.long_since_pickup` is true, escalate `late_delivery` (the existing rule, `P/graph.py:102-105,144`) instead of prompting.
- **When escalation repeats:** a repeat escalation returns `recent` from `ordelo_wa_support_raise` (`OA/ordelo_datamodels/notifications/ordelo_wa_support_case.sql:14`), so no duplicate alert goes out.

---

## 2. Size (kept small on purpose)

**New database objects (OA, 6 functions, 0 tables, 0 columns, 0 cron jobs):**
1. `wa_location_demand(...)`: the shared decision (in `rider_location/wa_location.sql`).
2. `ordelo_wa_rider_location_request(p_sender, p_order_number, p_message_id)`: the chat's entry point.
3. `ordelo_wa_rider_location_claim(p_ticket)`: claim once, recheck, and return the pin and the thread.
4. `ordelo_wa_rider_location_finish(p_ticket, p_sent)`: delivered, or a route error.
5. `ordelo_wa_rider_location_unclaimed()`: up to 50 fulfilled chat tickets from the last 10 minutes, for the sweep.
6. `ordelo_wa_rider_location_prompt_claim(p_ticket)`: OA claims a queued rider prompt once.

The CHECK `wa_location_request_location_requested_by_check` gains the value `'ordelo_wa'`.

**New routes:**
- OA: `POST /customer-support/rider-location` (header `X-Ordelo-Location`), which sends the rider prompt.
- Chat: `POST /rider-location-wake` (header `X-Ordelo-Location`), which delivers a pin.

**New tool:** `share_rider_location` in the chat.

**Changed:**
- `WaLocation.request` now calls the SQL function.
- `WaLocation.route_fulfilled_request` gets an `ordelo_wa` branch.
- `_prompt_rider_via_agent` gets the requester label fix.
- `customer_outbox_sweep` gets one more re-wake call.
- `ThreadedSender` gains `send_location`.

---

## 3. Design

### 3.1 Request (the chat turn)

```
customer: "where's my rider?"
  -> P graph model -> tool share_rider_location(order_number?)                        [mutating, customer turns only]
  -> P support_tools.rider_location(progress, sender, order_number, linked, selected, tracked, message_id)
  -> RPC ordelo_wa_rider_location_request(p_sender, p_order_number, p_message_id)     [service_role, SECURITY DEFINER]
       subscription check (no_access) -> delivery check (not_delivery)
       -> wa_location_demand('ordelo_wa', p_sender, order, idempotency 'ordelo_wa:<order>:<message_id>')
            pg_advisory_xact_lock(hashtextextended(order, 0))          -- the same lock as the Python path today
            exact delivery_inflight + dispatch status 'pickedup'        (not_picked_up | not_inflight)
            idempotent replay -> its earlier result
            INSERT wa_location_request
            fresh observation <= 5 min (any source)  -> fulfil -> 'pin'
            ordelo_wa: sent prompts on dispatch >= 2 -> 'limit_reached' (+ latest observation, any age, if any)
            pending prompt within 5 min              -> 'waiting'
            else prompt_time = now()                 -> 'prompt'
       on 'prompt': net.http_post {ORDELO_APP_URL}/customer-support/rider-location, X-Ordelo-Location: request_id
  <- {result, ticket?, rider_assigned...}
  pin           -> the tool delivers it in this turn via the claim/send/finish path (3.3), then returns pin_sent + taken_at
  limit_reached -> the same path for the latest pin if one exists (its own ticket), plus a 'limit_reached' result for the model
  prompt        -> model: "I've asked your rider to share their location. I'll send it here when they do."
  waiting       -> model: "I've already asked your rider for their location. I'll send it here as soon as they share it."
  not_picked_up -> answer from the order facts (no request was made)
```

**What counts toward the cap (L5).** A sent prompt is a `wa_location_request` row on the dispatch with `wa_request_message_id IS NOT NULL`. Failed prompts (`_mark_prompt_failed`, `OA/ordelo/wa_location.py:764-777`) clear the prompt time and never record a message id, so they never count. A prompt that is queued but not yet sent doesn't count either, but its `wa_location_prompt_time` makes the cooldown coalesce a second ask.

**`ordelo_wa` stays off the open route.** `WaLocationDemand.location_requested_by` (`OA/ordelo_datamodels/wa_location_pymodels.py:24,43`) keeps its public `Literal["customer","restaurant_admin"]`. Only the DB CHECK and the service-role RPC accept `ordelo_wa`, so the unsigned `POST /wa-request-location` can't be used to prompt riders as a chat.

### 3.2 Rider prompt (OA)

```
pg_net POST /customer-support/rider-location (X-Ordelo-Location: request_id)   -> 204, background
  -> utils_common/ordelo_wa/rider_location.py: prompt_claim(ticket)
       RPC ordelo_wa_rider_location_prompt_claim: status pending, location_requested_by 'ordelo_wa',
       wa_request_message_id IS NULL, prompt_time set, route_attempt_count = 0 -> set route_attempt_count = 1 (one-time)
       returns order_number, dispatch_id, rider_id
  -> WaLocation.prompt_rider(request_id, context)  (the existing _prompt_rider_via_agent, wa_location.py:253-347)
       rider agent: request_rider_current_location (rider_agent.py:597-655), one forced retry (:1461)
```

**Requester label bug.** `wa_location.py:285-289` maps every requester other than `customer` to "the restaurant". Map `ordelo_wa` to "customer", so the rider reads "Your customer is asking where you are."

**Asynchronous prompt and D31.** The chat says "I've asked your rider" when the result is `prompt`, meaning the prompt is queued in the same transaction. If the send then fails, the request is marked `failed`: no message id is stored and the prompt time is cleared, so the cooldown and the cap are both freed. The customer gets no message about the failure, and their next ask prompts again. This is accepted and documented, with no new job. If the pg_net POST itself is lost, the ask is coalesced for at most 5 minutes and then prompts again.

### 3.3 Pin delivery (rider shares, or a fresh pin in the turn)

```
rider shares (Telegram: channels/telegram/rider/location.py:48-94; WhatsApp: watomation/on_wa_location_handler.py:129-179)
  -> WaLocation.receive_current_location (wa_location.py:353-468): observation, every pending row fulfilled
  -> route_fulfilled_request (wa_location.py:534-596), per row:
       location_requested_by == 'ordelo_wa' -> POST {ORDELO_WA_APP_URL}/rider-location-wake, X-Ordelo-Location: request_id
                                               (never callback_url, never _mark_delivered; only finish sets delivered)
       else                                 -> unchanged HTTP callback
  minute sweep (watomation/routers/sweep_hooks.py:54-64 customer_outbox_sweep)
       + wake_rider_locations(): ordelo_wa_rider_location_unclaimed() -> re-POST each ticket (bounded to 10 min)

P POST /rider-location-wake -> 204, background -> Progress.rider_location(ticket, runner)
  -> RPC ordelo_wa_rider_location_claim(ticket):
       UPDATE ... SET last_route_attempt_time = now(), route_attempt_count += 1
         WHERE request_id = ticket AND status = 'fulfilled' AND location_requested_by = 'ordelo_wa'
           AND last_route_attempt_time IS NULL  RETURNING ...            -- claimed at most once
       recheck: active subscription(destination = requester_id, order), exact delivery_inflight, dispatch 'pickedup'
         else status 'expired' -> {result: expired}
       -> {result: claimed, destination, order_number, latitude, longitude, source, observed_at} || ordelo_wa_thread_for_destination(...)
  -> under runner.locked(sender): ThreadedSender.send_location(quote = the order's receipt), pin name:
       telegram_current / whatsapp_current -> "Rider's location at 12:47"
       restaurant_confirmation             -> "Collected from the restaurant at 12:41"
     then graph.aupdate_state: AIMessage "[Shared the rider's location pin, taken at 12:47 UK time]"
  -> RPC ordelo_wa_rider_location_finish(ticket, sent): sent -> 'delivered', routed_at; else route_error 'send_failed'
     (never claimed again: an ambiguous send is never repeated, as in the order-event queue)
```

**A pin in the turn uses the same path.** For a `pin` or `limit_reached` result, the tool calls the same claim → send → finish core directly; the turn already holds the sender lock, so it must not lock again. The row ends `delivered`, and the sweep only picks up rows where `last_route_attempt_time IS NULL`, so it never sends the pin twice.

### 3.4 Prompt rules (P `graph.py` PROMPT)

- **When to call it:** call `share_rider_location` for **every** question about where the rider or the food is right now, on a delivery order after pickup. It applies even when an earlier reply in this chat said something about the location. Answer only from the tool's result, never from earlier replies (the same lesson as the 14 Dec history-copy fix, `FRESH_TURN_REMINDER`, `P/graph.py:702`).
- **Before pickup:** answer from the order facts; never call the tool.
- **`long_since_pickup` true:** escalate `late_delivery` instead.
- **Result wording:**
  - Never say "tracking" or "live".
  - The pin is a one-time location with its time.
  - Only `prompt` may be reported as "I've asked your rider".
  - `limit_reached`: "We've already asked your rider twice", then offer to pass it to the support team (escalate on yes).
- **Tool type:** the tool is **mutating** (`P/graph.py:695` `READ_ONLY_TOOLS` excludes it). It must not share a model step with a turn-ending send (`TURN_ENDING_TOOLS`, `P/graph.py:708`), the same ordering rule as for `update_delivery_instructions`.
- **Fresh order facts:** add `last_rider_pin_at` (from state, set by the thread note) to the fresh order facts, so "is that still where they are?" is answered with a fresh call rather than from the history.

---

## 4. Code map

### 4.1 OrdeloAgent: what exists and what changes

| Area | File:line | What is there | Change |
|---|---|---|---|
| Thresholds | `ordelo/wa_location.py:46-47` | `FRESHNESS = timedelta(minutes=5)`, `PROMPT_COOLDOWN = timedelta(minutes=5)` | They move into `wa_location_demand` as constants. The Python constants are deleted (one source). |
| Request flow | `ordelo/wa_location.py:102-251` `WaLocation.request` | Advisory lock (`:124-127`), load and validate (`:128-129`), idempotency (`:131-148`), insert (`:150-170`), fresh lookup (`:172-190`), cooldown (`:195-213`), prompt time (`:215-224`), then route, wait or prompt (`:226-251`) | Keep `_validate_rest_ref` and `_validate_public_callback_url` in Python (DNS). Replace `:119-224` with one call to `wa_location_demand` and map its results to the existing exceptions and outcomes. The behaviour for `customer` and `restaurant_admin` stays byte-for-byte the same. |
| Requester validation | `ordelo/wa_location.py:697-721` `_validate_demand` | `customer` = `delivery_summary.customer_id`; `restaurant_admin` in `restaurant_master.admins`; customer needs `pickedup`; admin needs `assigned` or `pickedup` | Moved into SQL unchanged. `ordelo_wa` is checked in the chat RPC (subscription) and needs `pickedup`. |
| Prompt | `ordelo/wa_location.py:253-347` `_prompt_rider_via_agent` | Direct messenger if no thread, else rider agent and one forced retry; marks failures | Label fix at `:285-289`. Expose it as `prompt_rider(request_id)`, which loads its context from the row, for the new route. |
| Rider share | `ordelo/wa_location.py:353-468` `receive_current_location` | Correlates by prompt ref, else a single pending request; fulfils every pending row of the dispatch; routes each | Unchanged. |
| Routing | `ordelo/wa_location.py:534-596` `route_fulfilled_request` | One HTTP POST to `callback_url`; `_save_route_error` / `_mark_delivered` (`:804-832`) | New first branch for `ordelo_wa`: wake the chat and return `"woken"`. |
| Rider tool | `ordelo/agents/rider_agent.py:597-655` `request_rider_current_location`; forced branch `:1461` | Intro, then `messenger.request_location`, then `record_prompt_sent` | Unchanged. |
| Telegram share | `channels/telegram/rider/location.py:48-94` | `telegram_current` receipt, then `WaLocation.receive_current_location` | Unchanged. |
| Models | `ordelo_datamodels/wa_location_pymodels.py:24,30-35,38-60` | `LocationRequester` Literal, `wire_source`, `WaLocationDemand` | The public Literal is unchanged. Add an internal `StoredRequester` Literal for rows read back from the DB. |
| Tables | `ordelo_datamodels/rider_location/wa_location.sql:97-157` | `wa_location_request`; CHECK at `:121`; indexes `:135-145` (`wa_location_request_unrouted_idx` on `(status, last_route_attempt_time)` serves the sweep) | CHECK gains `'ordelo_wa'` (drop and re-add, as the R5 source check does at `:71-75`). Add `wa_location_demand` here. Update the 13-section header. |
| Open route | `watomation/routers/wa_location_hooks.py:34-71` | `POST /wa-request-location`, unsigned | Unchanged; it still rejects `ordelo_wa` via the Literal. |
| Instruction precedent | `ordelo_datamodels/ordering/rider_instruction_update.sql:117-231` | Subscription check `:140-145`; `net.http_post` with a ticket header `:212-226` | Copy both patterns into the new chat RPC file. |
| Ticket routes | `watomation/routers/customer_support_hooks.py:95-107` `/rider-instructions` | 204 plus a background claim | Add `/rider-location` beside it. |
| Peer wake helpers | `utils_common/ordelo_wa/progress.py:82-100` `wake_pending`, `:120-148` `_wake_details`; `utils_common/ordelo_wa/app_url.py` `get_ordelo_wa_app_url_async` | POST tickets to `ORDELO_WA_APP_URL` | New `wake_rider_location(ticket)` / `wake_rider_locations()` in a new wrapper module. |
| Sweep | `watomation/routers/sweep_hooks.py:54-64` `customer_outbox_sweep` | Schedules `wake_pending` | Add `background_tasks.add_task(_run, "ordelo_wa_rider_location", wake_rider_locations)`. |
| Escalation dedupe | `ordelo_datamodels/notifications/ordelo_wa_support_case.sql:14,246` | `ordelo_wa_support_raise` returns `recent` for a repeat | Unchanged (D33 "without duplicate alerts"). |

**New OA files:**
- `ordelo_datamodels/rider_location/ordelo_wa_rider_location.sql`: the five `ordelo_wa_rider_location_*` RPCs. Service role only (`REVOKE ... FROM PUBLIC, anon, authenticated`, as at `rider_instruction_update.sql:479-481`). Standard header.
- `utils_common/ordelo_wa/rider_location.py`: typed wrappers `prompt_claim`, `wake_rider_location`, `wake_rider_locations`. `asyncio.to_thread` over `client_ordelo_service`. The docstring maps each function to its RPC.

### 4.2 Peer: what exists and what changes

| Area | File:line | What is there | Change |
|---|---|---|---|
| Prompt | `P/graph.py:86-186` `PROMPT` | Pickup-time answer for "where is it" (`:100-103`); the instruction rule (`:168-185`) is the template | Add the rider-location rule (3.4). |
| Tools | `P/graph.py:496-666` `_tools`; `update_delivery_instructions` at `:652-666` | Calls `support_tools.update_instructions` with linked, selected and tracked | Add `share_rider_location(runtime, order_number=None)` beside it, passing `context.message_id`. |
| Tool sets | `P/graph.py:695` `READ_ONLY_TOOLS`, `:708` `TURN_ENDING_TOOLS` | | Mutating, not turn-ending; check the single-mutating-step rule. |
| Fresh facts | `P/graph.py:702` `FRESH_TURN_REMINDER`; facts injection in the model node | | Add `last_rider_pin_at`. |
| State | `P/graph.py:218-239` `AgentState` | `instruction_acks` (`:238`) | Add `rider_pins: dict[order, iso]` (last pin time per order). |
| Order scope | `P/support_tools.py:68-94` `update_instructions` | Linked, selected and tracked resolution; maps RPC results | Add `rider_location(...)` with the same resolution, `LOCATION_RESULTS`, and pin delivery through `progress`. |
| RPCs and wakes | `P/progress.py:238-239` `rpc`; `:428-452` `details` (claim pattern) | | Add `Progress.rider_location(ticket, runner)` (claim, then `deliver_pin`, then finish) and `deliver_pin(claim, sender_ctx)` for the in-turn path. |
| Routes | `P/app.py:231-239` `/details-wake`, `/order-event-wake` | | Add `POST /rider-location-wake` (`X-Ordelo-Location: UUID`), background, 204. |
| Sender | `P/send.py:14-53` `ThreadedSender` (`send_message`, `send_image`, `request_location`; `attempted` flag `:27,42`) | | Add `send_location(**kwargs)` (pywa `send_location(to, latitude, longitude, name, address)`, as used in `RA/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/rider_event_hooks.py:413-418`). |
| Lock and thread | `P/runner.py:97-100` `locked`; `:213-251` `run` (`persist_only`) | | Pin delivery uses `locked(sender)` plus `aupdate_state` for the note (no model run). |

**Reference (not reused as is):** RA `rest_agent/rider_location_support.py:38-109` (fixed copy per outcome) and `rider_event_hooks.py:346-423` (the restaurant callback, which sends outside the graph). The peer must not build `RestaurantRuntime` or the operational cache (RA Constitution, per worker B), so only the pywa call shape is copied.

### 4.3 Tests

| Repository | New or changed | Covers |
|---|---|---|
| OA | `tests/sql/test_wa_location_demand_sql.py` (new) | Every result. The lock serialises two requests. Idempotent replay. Fresh reuse from both sources. Cooldown. Cap: 2 sent prompts across requesters gives `limit_reached` for `ordelo_wa` only; failed prompts don't count. `customer` and `restaurant_admin` rules are identical to today. |
| OA | `tests/sql/test_ordelo_wa_rider_location_sql.py` (new) | `no_access` (stopped, expired, other phone), `not_delivery`, the pg_net POST only on `prompt`. The claim happens once (a second claim is `missing`); recheck to `expired` after reassignment, delivery or STOP. Finish to delivered or route error. `unclaimed` bounded to 10 min and excluding claimed rows. Prompt-claim happens once. Grants (anon denied). |
| OA | `tests/ordelo/test_wa_location.py`, `tests/watomation/routers/test_wa_location_hooks.py` | **Regression**: run unchanged after `WaLocation.request` moves to SQL. Add: the `ordelo_wa` route branch wakes the chat and never POSTs `callback_url`; the requester label. |
| OA | `tests/utils_common/ordelo_wa/test_rider_location.py` (new; template `test_rider_instructions.py`, which also covers the `/customer-support` route), `tests/watomation/routers/test_sweep_hooks.py` | The route returns 204 and prompts once; a replay doesn't prompt again; the sweep re-wakes. |
| P | `apps/ordelo_agg/tests/test_support_location.py` (new; template `test_support_instructions.py`, `InstrDb`) | Order scoping; each result maps to a reply; a pin in the turn is sent with the receipt quote and the row finished; mutating binding; not offered on event runs; pre-pickup makes no RPC. |
| P | `apps/ordelo_agg/tests/test_conversation.py` (template: `ClaimDb`, `wake`) | `/rider-location-wake`: claim, then pin, then thread note, then finish; `expired` sends nothing; a send failure means finish(false) and no repeat; a bad header gives 422. |
| P | `apps/ordelo_agg/tests/test_support_facts.py` | The prompt rule exists; `last_rider_pin_at` is in the fresh facts. |

---

## 5. Phases

Each phase ends green and with a commit, and nothing is pushed. **SQL is applied live before the code that calls it** (owner authorisation for this run). Then run `python scripts/datamodels/drift_check.py` and `python scripts/datamodels/build_guide.py`. While building the guide, keep the owner's uncommitted SQL out of it, as on 14 Dec.

1. **SQL (OA).**
   - The CHECK change and `wa_location_demand`.
   - The new `ordelo_wa_rider_location.sql`.
   - The SQL tests, then the live apply.
2. **OA Python.**
   - `WaLocation.request` now calls the SQL. The existing tests stay unchanged as regressions, and must pass before anything else.
   - The label fix and `prompt_rider`.
   - The `ordelo_wa` routing branch.
   - `/customer-support/rider-location`, the wrapper module and the sweep call. Tests.
3. **Peer.**
   - `send_location`, `support_tools.rider_location` and the tool.
   - The prompt rule and fresh facts.
   - `Progress.rider_location` and the route. Tests (the full peer suite, currently 345 passed).
4. **Docs.** Update these to match:
   - OA: `docs/location_overview.md`, `docs/ordelo-wa-operations.md` (new section), `docs/delivery_process.md`, `CLAUDE.md` wrapper row.
   - RA: `docs/ordelo_whatsapp_support.md`, `apps/ordelo_agg/DEPLOYMENT.md` (the new wake route), `docs/webhook_endpoints.md`.
   - Also: an ADR-0029 amendment and `docs/to-do.md` (the accepted gaps in 3.2).
5. **Local verification** (section 6).

**Workers:** Devin GPT-5.6 Terra Medium (`gpt-5-6-terra-medium`).
- **Permissions:** writing workers use `--permission-mode accept-edits`; read-only research used `normal`, which rejected file writes.
- **File ownership:** split by file, so SQL, OA Python and the peer are separate workers. The conductor keeps the shared SQL and the live apply.

---

## 6. Local verification loop (agent-chrome)

**Setup.**
- All services point at local: OA on 3100, the peer on 3101, and Cloudflare test hosts. Use a **new TEST3100 order** placed through the storefront, as in the verify-test-order-local-setup skill. Don't use STRK-NGKF-20, which the owner is finishing.
- Use the 10hith Chrome profile with one WhatsApp Web tab. Rider = Telegram slot 2 (`--as rider`), kitchen = slot 1. `ByteLoop Ai` is read-only.
- Command helper: `ac() { uv run --script "$HOME/.claude/skills/agent-chrome/scripts/cdp.py" "$@"; }`

**The rider's share.** agent-chrome has no location-share command. The rider prompt is a Telegram reply-keyboard location request, which Web K answers through browser geolocation, and `ac` doesn't set that. So the share is done one of these ways:
1. **Preferred:** the owner taps "Share current location" in the Telegram app on their phone. This is the real path through `channels/telegram/rider/location.py`.
2. **Fallback:** a scratchpad script calls `WaLocation().receive_current_location(WhatsAppLocationReceipt(rider_id=..., source="telegram_current", reply_to_message_id=<prompt ref>, ...))` with the local env. Reported as a **simulation** of the Telegram handler.

**Checks before running:**
- Whether `ac wa read --json` renders a location bubble. If it doesn't, the pin is confirmed from the peer log and the DB row (`status = delivered`) and stated as such.

| Step | Action | Expect (chat, rider bot, DB) |
|---|---|---|
| 1 | Order accepted; rider assigned in Telegram; customer asks "where is my rider?" before pickup | Answer from the order facts; **no** `wa_location_request` row |
| 2 | Rider taps pickup; ask within 5 min | Pin "Collected from the restaurant at HH:MM", quoting the receipt; row `delivered`; **no** rider prompt (`ac tg read ByteloopRidersBot --as rider`) |
| 3 | Wait until the pickup observation is older than 5 min; ask | "I've asked your rider…"; the rider bot shows "Your customer is asking where you are." + the share keyboard; row pending with `wa_request_message_id` set |
| 4 | Ask again within 5 min | "already asked"; **no** second rider prompt |
| 5 | Rider shares (phone, or the fallback) | The chat gets "Rider's location at HH:MM", quoting the receipt; every pending chat row `delivered`; the thread note is present |
| 6 | Wait 5+ min without a share; ask (the retry) | A second rider prompt (the count is now 2) |
| 7 | Wait 5+ min; ask again | `limit_reached`: the last pin is re-shared, an Overwatch offer is made, and **no** third prompt; say yes → case `raised`; ask again → `recent` (no duplicate alert) |
| 8 | Stop the peer for one wake, rider shares, restart within 10 min | The minute sweep re-wakes; the pin arrives once |
| 9 | Deliver the order; ask | Treated as inactive or too late; no request; no prompt |

**Evidence:**
- Use `ac wa wait 'Ordelo Agg' --after TEXT --evidence FILE`, `ac tg wait ByteloopRidersBot --as rider --evidence FILE`, and read-only DB queries (`BEGIN READ ONLY`, no session SET).
- The peer log is in the Rex peer pane. Rex isn't available from this shell, so start the peer where its log can be read.

---

## 7. Accepted gaps (to go in `docs/to-do.md`)

- A rider prompt that fails after "I've asked your rider" is not followed up. The next ask prompts again, and the failure doesn't count toward the cap.
- If the pg_net POST for a prompt is lost, the ask is coalesced for up to 5 minutes.
- An ambiguous pin send is never repeated (`route_error = send_failed`).
- `observed_at` for Telegram is the message time, not the GPS fix time (REVIEW.md B7). The pin label uses it.
- The restaurant agents' `/wa-request-location` and callback stay unsigned (ADR-0019). This plan neither changes nor widens them.
