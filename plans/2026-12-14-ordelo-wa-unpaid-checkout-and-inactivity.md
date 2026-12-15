# Ordelo WhatsApp: unpaid checkouts, inactivity close and order-started chats

## Status (14 Dec 2026)

Steps 1–8 are built and verified offline and in the local live scenarios; see the
[run report](../docs/releases/verify-test-order-local-setup-2026-12-14-ordelo-wa-unpaid-checkout.md)
for the evidence and limits. The Check status button itself was not tapped live,
and two paid orders were not exercised live. Step 9 (basket key) is not built.
SQL is live but uncommitted; commit the work and deploy the updated Fly peer.
Follow up on the 24-hour template fallback and a live re-run of the greeting wording.
Documentation was aligned on 14 Dec 2026 (ADR-0033, glossaries, support, operations, deployment). Drift check was blocked by the local missing
`vector` extension; changed function bodies were compared instead.

Owner decisions (14 Dec 2026):

1. Closing the chat after inactivity stays the standard.
2. An unpaid order stays out of the chat.
3. Check status goes through the LLM.
4. After a timeout, "hi" just gets the menu link. The agent does not talk about an unfinished checkout. Carrying the earlier basket key in that link is optional and goes last (step 9).
5. A checkout in progress gets a 15-minute grace period before the chat closes. This is for experience, not correctness: it avoids "ending this chat" mid-payment and keeps one thread.
6. A paid order arriving on a closed chat **must** start a new chat properly; this is the top priority. The paid receipt (items, fees, total, Track order) is the entry point for WhatsApp-originated orders.
7. Phase 2 (resending the stored Stripe payment link) is out of scope.

Order of work (revised 14 Dec 2026):

1. Unpaid orders stay out of the chat (steps 2, 3, 5).
2. Order-started chat (step 6).
3. Check status through the LLM (step 7).
4. 15-minute checkout grace (step 1).
5. Optional: basket key in the menu link (step 9).

Repos: restaurant-agents (Ordelo WhatsApp chat app, `apps/ordelo_agg/src/ordelo_wa_agent/`), OrdeloAgent (SQL in `ordelo_datamodels/`, web checkout), restaurant-frontend (storefront).

## The incident (live, 14 Dec 2026, read-only DB evidence)

| UTC | Event |
| --- | --- |
| 16:29:51 | Customer chats; thread `ORDELO_WA-53197bc1…` sends Open menu |
| 16:31, 16:38, 16:39:58 | Three checkouts create three web orders: CRDO-NVHC-26, STRK-WYJA-27, STRK-GCPM-28. All `payment_status = requires_payment`, all subscribed to the chat (`staged/sent = awaiting_payment`) |
| 16:40:00 | Stale job closes `53197bc1` (10 min idle, no retain) and sends "We're ending this chat due to inactivity" |
| 16:40:36 | Customer taps Pay on GCPM-28 → event `payment_handoff_started` (`update_due = false`) |
| 16:40:41 | That silent event's claim **creates a new thread** `ORDELO_WA-032991da…` with checkpoint `retain_thread = true` |
| 16:42 | "hi" resumes `032991da`. The model sees the order and echoes the event wording ("has an update… order page"). The chat now counts as having an order in progress: the menu link is refused and Check status is attached. Check status lists all three unpaid drafts and offers the same generic button again, so it loops |

Root causes:

- **R1. An unpaid order counts as "open".** `TERMINAL` covers only delivered, collected and cancelled ([graph.py:75](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:75)). `retain_orders` / `in_progress` therefore treat `awaiting_payment` as an order in progress ([graph.py:305](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:305), [:309](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:309)). The designed rule says the opposite: "unpaid draft never messages the chat; the first message is the payment confirmation" ([ordelo_wa_entry.sql:40](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/ordering/ordelo_wa_entry.sql:40)).
- **R2. A silent event creates a thread.** The claim allocates or creates the destination thread whether or not a message is due ([ordelo_wa_order_event_claim](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql:627) → [ordelo_wa_thread_for_destination](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/agent_threads/ordelo_wa_threads.sql:127)). The state is then written at [progress.py:349](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py:349).
- **R3. Check status is fixed code and it loops.**
  - It routes to `status_button` and never reaches the LLM ([graph.py:1032](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:1032)).
  - It lists every live subscription for the phone, unpaid ones included ([ordelo_wa_status](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql:459); [ordelo_wa_progress_enabled](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql:288) checks only `origin_channel = 'web'`).
  - "Which order do you mean?" ([graph.py:1055](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:1055)) attaches the generic `/OrdeloOption` Check status button ([graph.py:386](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:386)), not the existing per-order `/OrdeloCheckStatus` callback ([inbound.py:89](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/inbound.py:89)).
- **R4. No way back.**
  - The menu link is refused while an order is "in progress" ([graph.py:412](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:412)).
  - The prompt forbids copying a basket ([graph.py:110](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:110)).
  - A fresh menu link does **not** restore the basket either. Every `?via=wa` restaurant visit without `basket=` generates a new random basket scope ([page.tsx:45](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/town/[town]/[rest]/page.tsx:45)), and the basket is stored per scope (`wa-basket:v1:{scope}:{rest}`, [basket.ts:12](/Users/basavaraj/bloop/restaurant-frontend/lib/storefront/basket.ts:12)).
- **R5. The inactivity clock ignores checkout activity.** Only inbound turns touch `last_access_dtts`. Checkout and entry claims don't, so a customer at the payment page looks idle.

## Target behaviour

1. **Inactivity close is the one rule.** A thread closes after 10 idle minutes unless a **paid** open order retains it, or a checkout started from this chat is in its grace period (step 3). The 24-hour cap still overrides everything.
2. **An unpaid order is not a chat order.**
   - It never sets `retain_thread`, never blocks the menu link and never creates a thread.
   - It is not listed by Check status, and the agent does not bring it up.
3. **Grace period.** While the phone has checkout activity from this chat, the thread's close deadline becomes `greatest(last_access + 10 min, last_checkout_activity + 15 min)`.
   - Checkout activity means an entry claim, creation of an unpaid web order, or a payment-handoff event.
   - It only counts while the order is still `requires_payment` and inside its 35-minute accept window.
   - The deadline is worked out on every tick and never stored, so later runs respect it by construction.
   - The code decides this, not the LLM: no model call per tick, and the close stays deterministic.
4. **Close, then resume (phase 1).**
   - After the grace period, close with the standard inactivity message.
   - The customer's next message starts a new thread, and the menu link is allowed.
   - The agent just sends the menu link. With the optional step 9 the link carries the earlier checkout's basket key, so the basket comes back on the same browser. Without it the customer starts with an empty basket, because each link visit creates a new basket key.
   - The earlier unpaid draft is released by the existing 35-minute lifecycle. A late authorisation of the old Stripe session is rejected and released ([lifecycle.py](/Users/basavaraj/bloop/OrdeloAgent/utils_common/web_ordering/lifecycle.py)).
5. **Order-started chat.** When a **paid** milestone (the payment confirmation) arrives and the chat is closed, the claim creates a new thread. That thread is the entry point:
   - It is seeded with the customer's WhatsApp name and the order details.
   - It sends the receipt and confirmation.
   - It then carries on as a normal chat; the customer's reply resumes it.

   This applies only to orders started from WhatsApp (a WhatsApp subscription exists, `whatsapp_updates` defaults to true at [web_checkout.py:86](/Users/basavaraj/bloop/OrdeloAgent/utils_common/web_ordering/web_checkout.py:86)).
6. **Check status through the LLM.**
   - The button becomes a model turn with `order_status`.
   - No chat orders: send the menu link.
   - One order: its status.
   - Several: one `/OrdeloCheckStatus` button per order (a list message when there are more than 3).

## Steps

Apply the SQL before deploying the code that calls it. Each SQL change follows the ordelo_datamodels standard (13-section header, cross-references both ways, idempotent), then run `python scripts/datamodels/drift_check.py` and `python scripts/datamodels/build_guide.py`.

### OrdeloAgent (SQL)

1. **Shared staleness predicate with checkout grace.**
   - New function in [ordelo_wa_threads.sql](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/agent_threads/ordelo_wa_threads.sql), next to `ordelo_wa_stale_minutes()`: `ordelo_wa_thread_close_due(p_thread_id text, p_recipient text) -> boolean`, or a deadline-returning variant.
   - Config `ordelo_config.ORDELO_WA_CHECKOUT_GRACE_MINUTES`, range 0–30, default 15; 0 disables the grace.
   - Activity sources, joined on the recipient phone:
     - `ordelo_wa_entry.destination` with its `ordelo_wa_entry_checkout.claimed_at`
     - `food_order.order_dtts` for `requires_payment` web orders with `ordelo_wa_subscription.destination = recipient`
     - `ordelo_wa_order_event.created_at` for those orders
   - Bound by the order's accept window (`order_dtts + 35 min`, as in [`_accept_by`](/Users/basavaraj/bloop/OrdeloAgent/utils_common/web_ordering/web_checkout.py:645)).
   - Use it in [job_terminate_stale_active_threads.sql](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/agent_threads/job_terminate_stale_active_threads.sql) (the ORDELO_WA idle test near lines 88–103; the 24-hour cap unchanged) and in the chat app's recheck `ThreadDatabase.stale()` ([runner.py:59](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py:59)), so job and recheck can't disagree.
   - Grants: copy `ordelo_wa_stale_minutes()` exactly. It is revoked from `PUBLIC, anon, authenticated, service_role` ([ordelo_wa_threads.sql:230](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/agent_threads/ordelo_wa_threads.sql:230)) because the cron job and `stale()` use the direct database connection, not REST.
   - Time zones: `thread.last_access_dtts` is a plain `timestamp`; `order_dtts`, `claimed_at` and event `created_at` are `timestamptz`. Convert explicitly to one type before `greatest()`, using the convention the job already applies to `CURRENT_TIMESTAMP`. Test with a non-UTC session time zone: December is UTC = UK, so a live run won't expose a mistake until summer time.
2. **Silent unpaid events don't allocate threads.** In [ordelo_wa_order_event_claim](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql:627), when the milestone is `awaiting_payment` (or `update_due` is false and no thread is active):
   - Resolve the **current** thread only (`ordelo_wa_thread_current`) and never create one.
   - Return no thread, so the chat app records the event and finishes without a graph run.
   - A paid milestone keeps today's create-if-closed behaviour and returns `thread_started`.
   - Also return `previous_thread_id`, the recipient's latest closed ORDELO_WA thread, for step 6.
3. **Status lookup skips unpaid drafts by default.** In [ordelo_wa_status](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/ordelo_wa_progress.sql:459), every call excludes `requires_payment` orders, including an exact `p_order_number` call. An unpaid order was never placed, so the agent answers as for an unknown order and offers the menu link.
4. **Tests** in the isolated SQL test DB (`ordelo-sql-test-db` skill):
   - [test_ordelo_wa_stale_threads_sql.py](/Users/basavaraj/bloop/OrdeloAgent/tests/sql/test_ordelo_wa_stale_threads_sql.py): idle without checkout → due; entry claim 5 min ago → not due; unpaid order 14 min ago → not due; 16 min → due; paid → not counted; accept window passed → not counted; 24-hour cap still wins; grace 0 → today's behaviour.
   - [test_ordelo_wa_sql.py](/Users/basavaraj/bloop/OrdeloAgent/tests/sql/test_ordelo_wa_sql.py) / [test_ordelo_wa_threads_sql.py](/Users/basavaraj/bloop/OrdeloAgent/tests/sql/test_ordelo_wa_threads_sql.py): an `awaiting_payment` claim on a closed chat creates no thread; a paid claim creates one with `thread_started` and `previous_thread_id`; status excludes unpaid orders, including when asked by number.

### restaurant-agents (chat app)

5. **Unpaid doesn't retain** ([graph.py:291–311](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:291)).
   - `order_record` keeps `flags.open` for paid, non-terminal states only. An `awaiting_payment` order is not open.
   - `retain_orders` and `in_progress` follow from that.
   - `_order_event` handles a claim with no thread by finishing the ticket without a run ([progress.py:325](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py:325)).
   - Supersede the ADR 0030 rule with a new ADR 0033 covering: unpaid checkouts are not chat orders, the checkout grace period, and order-started chats ([ADR 0030](/Users/basavaraj/bloop/restaurant-agents/docs/adr/0030-ordelo-one-order-in-progress-per-chat.md)).
6. **Order-started chat entry point (top priority).** This must work whenever a customer pays after the chat closed. The paid receipt the code already sends (order, restaurant, mode, items, fees, total, "Payment received (hold placed)", Track order) is where the chat starts. Hooks: `thread_started` on a paid claim, [progress.py:354](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py:354), [:387](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py:387), [:504](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py:504)):
   - Seed `wa_name` from `previous_thread_id`'s checkpoint. Fallback: the name typed at checkout. Otherwise leave it unset. Today `wa_name` is only set from an inbound message ([runner.py:159](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py:159)).
   - Extend `_order_start(claim)` ([progress.py:223](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py:223)) into an order-start system message: "This chat starts from a paid order", followed by the details the paid receipt shows: order number, restaurant, mode, items, fees, total, payment state, ETA and the Track order page. Build it from the same source as the receipt, so the agent never knows more than the customer was sent. Restaurant phone and other unlock-gated details (ADR-0027) stay out.
   - Add a prompt rule for event runs on a just-started thread ([graph.py:780](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:780)): greet by name once, confirm the order, then end the turn. Later customer turns resume this thread and carry on normally (the welcome seed is already skipped because `welcomed = True`).
   - The 24-hour WhatsApp window is a known gap. Order updates are sent free-form with no template fallback ([send.py](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/send.py)). The entry token lasts 24 hours, so an order placed near hour 23 can have its payment confirmation or later milestones (such as delivery) land outside the window and be refused. Log and alert refused sends now; the template fallback is a follow-up.
7. **Check status through the LLM.**
   - In `start()` ([graph.py:1073](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py:1073)), route `context.check_status` (and `check_order`) to the model with the existing "[Check status selected]" message ([runner.py:152](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py:152)) instead of `status_button`. Delete `status_button`, or keep it only as the fallback when the model fails.
   - `order_status` returns per-order rows (paid orders only, after step 3).
   - Prompt rules:
     - no chat orders → `send_menu_link`
     - one → answer
     - several → ask with per-order `/OrdeloCheckStatus` buttons via `send_options`, or a list message if more than 3
     - never answer with a generic Check status button
   - Keep "Do not offer to reorder or copy a basket" and add: never send or mention a payment link.
   - `menu()` no longer refuses for unpaid-only state (it follows `in_progress`).
   - Tapping a Check status button on an old message after the chat closed: `customer_turn` already allocates a new thread with touch for `check_status` when none is active ([runner.py:138](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py:138)). Keep that. The model run on the new thread then answers as above (usually the menu link). The tap must always produce a reply; it must never leave a silent or retained empty thread.
8. **Tests**: [test_graph_contract.py](/Users/basavaraj/bloop/restaurant-agents/tests/rest_agent/test_graph_contract.py), the ordelo_wa progress, runner and inbound tests, and the fakes for `ordelo_wa_order_event_claim`, `ordelo_wa_status` and the stale predicate (every `result` shape):
   - Unpaid event on a closed chat → no thread, no run.
   - Paid event on a closed chat → new thread with `wa_name` and order context, one send.
   - Check status with 0, 1 and several orders → menu link, status, per-order buttons. No loop.
   - Menu link allowed with only an unpaid draft.
   - Stale recheck honours the grace period.

### Optional, last: basket key in the menu link

9. **The menu link carries the earlier basket key** (optional; build only after steps 1–8 are verified). The backend already records each WhatsApp checkout's basket key in the checkout thread's `utm.ordelo_wa_basket` ([web_checkout.py:158](/Users/basavaraj/bloop/OrdeloAgent/utils_common/web_ordering/web_checkout.py:158), [:409](/Users/basavaraj/bloop/OrdeloAgent/utils_common/web_ordering/web_checkout.py:409)), and the Stripe cancel URL reuses it ([return_urls.py](/Users/basavaraj/bloop/OrdeloAgent/utils_common/payment_ms/return_urls.py)).
   - A new service-role read (in step 3's file or the entry file) returns the destination's latest unfinished checkout inside its accept window: rest_ref, town and basket key.
   - When one exists, `send_menu_link` / `OrderingLinks.build` ([links.py:35](/Users/basavaraj/bloop/restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/links.py:35)) links straight to `/town/<town>/<rest>?via=wa&basket=<key>` plus the fresh entry token. The restaurant page then skips minting a new scope ([page.tsx:45](/Users/basavaraj/bloop/restaurant-frontend/app/(web)/town/[town]/[rest]/page.tsx:45)) and `PersistedCart` restores that exact basket from localStorage on the same browser.
   - Why this and not "restore the newest basket": the key is opaque and grants no order access ([checkout-source.ts](/Users/basavaraj/bloop/restaurant-frontend/lib/web/checkout-source.ts)). It also avoids bringing back a basket that was already paid, since a basket is only cleared when the customer returns to the order page after paying ([paymentHandoff.ts:22](/Users/basavaraj/bloop/restaurant-frontend/lib/web/paymentHandoff.ts:22)).
   - Verify on test whether the checkout cookie for that key resumes the same checkout session, and so the same idempotent draft order, or starts a new draft. Either is acceptable; record which.
   - On another device the basket is empty; that is acceptable.
   - Frontend change is only needed if the test shows the restaurant page or cookie resume misbehaving. Vitest needs `NODE_OPTIONS=--no-experimental-webstorage`.

### Docs

10. Update:
    - [docs/ordelo_whatsapp_support.md](/Users/basavaraj/bloop/restaurant-agents/docs/ordelo_whatsapp_support.md): Check status flow
    - [THREAD_CLOSURE_SYSTEM.md](/Users/basavaraj/bloop/restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/thread_management/THREAD_CLOSURE_SYSTEM.md): grace period. Also fix its stale "every five minutes"; the job runs every minute.
    - The SQL file headers
    - `docs/ordelo-wa-operations.md`: new config key and rollback (`ORDELO_WA_CHECKOUT_GRACE_MINUTES = 0`)

## Verification

Use the verify-test-order-local-setup skill with STRK TEST3100 and WhatsApp Web. To make waiting practical, set `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES` and the grace to small values on test.

1. Open menu → reach Stripe → wait past idle. Expect no close during the grace period, then the standard close. "hi" → a new thread, and the agent just sends the menu link (no mention of the unpaid checkout). Check status with no paid order → menu link.
2. (Must pass.) Open menu → idle past close and grace → pay the earlier checkout from the open Stripe tab. Expect the paid receipt, then a new thread started by the paid event, greeting by name and confirming the order. Reply → same thread; the agent answers from the order details.
3. Two paid orders → Check status shows per-order buttons; tapping one gives that order's status.
4. Read-only database check after each run:
   - thread rows and checkpoint `retain_thread`
   - `ordelo_wa_order_event` outcomes
   - no thread created by an `awaiting_payment` event

## Open questions

- Each checkout attempt creates a new draft order (three in nine minutes here). Should the storefront reuse the unpaid draft for the same basket? This is separate from this plan.
- Template fallback for paid-order messages outside the 24-hour window (follow-up).
