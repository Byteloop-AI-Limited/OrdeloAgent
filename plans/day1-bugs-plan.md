# Day 1 bugs: plan (16 Dec 2026)

Three customer- and restaurant-facing bugs found on the first live day, and their fixes.
Repos: **OA** = `OrdeloAgent`, **RA** = `restaurant-agents` (Ordelo Agg peer), **FE** = `restaurant-frontend` (checkout).
Status: **plan only.** D4 was revised after the [adversarial review](day1-bugs-review.md). The owner decided who may receive the code. The checkout control, storage and rollout below are proposed implementation details. Other review findings remain open.

Evidence: read-only live queries on 16 Dec 2026 ~23:10 UK time (`BEGIN READ ONLY`), plus three read-only codex workers (`gpt-6.1-terra`, medium) whose reports were checked against the code.

---

## 0. Findings (what actually happened)

### Bug 1: Track order after a cancelled order (chat …754, 6:25 PM)

- **Cause: deleted test data, not the button logic.** At **18:25:00** the minute sweep staged new milestones for five orders whose `delivery_summary` rows had been deleted (the `food_order` rows remain).

| Order | Before (last sent) | Staged at 18:25:00 | What the chat showed |
| --- | --- | --- | --- |
| CRDO-XZSN-25, CRDO-BJMX-27, CRDO-HBFY-26 | `cancelled / not_answered` (15–16 Dec) | `cancelled / restaurant_declined` (v6) | 3 × "The restaurant couldn't accept your order…" |
| STRK-XZJH-28 | `delivered` (15 Dec, v10) | `waiting_for_restaurant` (v11) | "Waiting for the restaurant to accept your order." |
| STRK-HTUW-31 (another chat) | `delivered` (v10) | `waiting_for_restaurant` (v11) | same, in another chat |

- **What staging does wrong.** `ordelo_wa_stage_order_events()` (OA `ordelo_datamodels/notifications/ordelo_wa_progress.sql:512`) stages any milestone that differs from `staged_state`. `ordelo_wa_order_event_claim()` (`:637`, due check at `:730`) sends any milestone that differs from `sent_state`. Neither refuses a delivered or cancelled order going back to an earlier status.
- **Why the reply carried Track order.** The peer accepted v11 because its version was higher (RA `progress.py:368`). It rebuilt STRK-XZJH-28's linked record as open (`graph.py:380`), which made `retain_thread` true again.
  - `text_reply()` (`graph.py:458`) then found exactly one open order (`tracked_order`, `graph.py:415`), and that order had a page URL, so it sent a Track order card. The model's text was about the cancellations; the button was for XZJH-28.
- **A genuine cancel is already handled.** `_order_event` releases the thread (`progress.py:459-464`), so the next reply falls through to **Open menu** (`graph.py:500`).
- **Chat thread at the time.** The 18:25 claim started a new chat thread, `ORDELO_WA-29b5ef89…`, last used 18:27. Its `linked_orders` therefore held only the four orders staged at 18:25, which explains why exactly one order was open.
  - The open takeaway orders BNAT-PUXU-30 and BNAT-WCAT-29 were linked in an earlier thread.
  - This is inferred from the ticket ledger and thread table. The checkpoint itself was not decoded.
- **Is the chat still stuck?** Probably not. Every ORDELO_WA thread for …754 was inactive by 20:50 (thread rotation), and a new thread starts with empty `linked_orders`. Check this before running any repair (S4).
- **The event updates themselves are plain text.** They go out through the runtime's `update_customer` → `ThreadedSender`. Track order is only on the payment receipt (`progress.py` header, owner Q6). The Track order in the screenshot was the **reply** button from `text_reply`.
- **The test-data helpers make the same regression.** `cleanup_delivery_order()` and `test_reset_order_and_dispatch()` (OA `ordelo_datamodels/test_support/`) delete or reset summary rows and do not stop the chat subscription.

### Bug 2: no actual pickup time on the kitchen receipt

- **The pending SQL was never applied.** The live `t_receipt_snapshot()` has no `rider_picked_up_at`. The renderer is already merged (`channels/telegram/rest_admin/receipts/model.py:563`), but the SQL change from 14 Dec is still marked pending (`restaurant_ready_adjust_notices.sql:5`).
- **Applying it alone is not enough.** The pickup stamp lives in `delivery_dispatch.status_update_dtts`, which the rider agent writes on pickup (`ordelo/agents/rider_agent.py:922-931`) and which `dispatch_complete_func()` never updates (`dispatch_complete_func.sql:65-84`).
  - CHAI-WNYB-33, dispatch 1647: `status_update_dtts` is 20:57:05, the pickup (the `food_collected` event is 20:57:07). Delivery happened at 21:26:46.
  - The pending projection shows the pickup time only while the status is `pickedup` (`restaurant_ready_adjust_notices.sql:729-732`). So after delivery the pickup time disappears.
  - It also reads "Delivered" from `max(status_update_dtts)` (`:738-744`), so the delivered time would show the pickup time.

### Bug 3: delivery code missing from the chat

- **When the code is created.** It is generated at **payment**, not when a rider accepts. `init_delivery` (OA `ordelo_datamodels/delivery/init_delivery.sql:152-192`) writes `delivery_summary.cust_confirmation_code`, and it is the same for every rider.
- **A release path exists but never fires.** `ordelo_wa_handover_claim()` (`ordelo_wa_progress.sql:1136`) and the peer's `_handover` (`progress.py:534`, wording `HANDOVER` at `:122`) can send the code.
  - The claim requires an `ordelo_wa_private` proof row, i.e. order-page proof under RA ADR-0027.
  - Live: **0 of 30** subscriptions that reached `rider_assigned` had proof, so no chat customer has ever received the code.
- **Screenshot 3 never reached a rider.** CRDO-PEFP-28 was cancelled `no_rider` at 13:25.
- **The doubled "accepted" message.** It was `accepted` (v3) and `looking_for_rider` (v4), two real milestones that `label()` renders with the same text (`progress.py:57,59`).

### Code map (runtime paths as they are today)

**Bug 1: order progress to the chat reply**

1. A write to the order tables fires the deferred trigger `order_progress_changed()`, which stages and wakes. Deletes fire no trigger, so the pg_cron minute sweep picks up those changes instead (OA `notifications/order_progress.sql:13-43`).
2. `ordelo_wa_stage_order_events()` compares the milestone with `staged_state` and inserts a versioned ticket (`ordelo_wa_progress.sql:512-622`).
3. The peer's `/order-event-wake` waits 4 s and then calls `ordelo_wa_order_event_claim()`. The claim re-reads the milestone and sets `due` against `sent_state` (RA `app.py:277` → `progress.py:299`; OA `ordelo_wa_progress.sql:637-768`, `:730`).
4. `_order_event` takes the chat lock and applies a version guard (`:368`). It calls `order_record()` and `retain_orders()` (`graph.py:380-397`), sends `label()` through the model's `update_customer` or a fallback (`progress.py:420-455`), and releases the thread on final progress (`:459-464`).
5. On the customer's next message, `customer_turn` (`runner.py:138`) runs `text_reply()` (`graph.py:458-500`). It checks `in_progress` (`:399`), then `tracked_order` (`:415`), and sends a Track order card, Check status or Open menu. The entry gate uses `runner.in_progress_for()` (`runner.py:130`).

**Bug 2: pickup to the kitchen receipt**

1. The rider enters the restaurant code: `verify_restaurant_confirmation_code` (OA `ordelo/agents/rider_agent.py:839`). A guarded update moves `assigned` to `pickedup` and writes `status_update_dtts` (`:920-931`); a repeat is idempotent (`:944`). Then the `food_collected` customer event is posted (`agent_app_handlers.py:487`).
2. `t_receipt_status()` derives the status key `picked_up` (`restaurant_ready_adjust_notices.sql:573-624`).
3. `job_t_receipt_refresh` (every 5 s) runs `t_receipts_stale()`, then `/telegram/rest-admin/order-alerts` (`watomation/routers/telegram_order_alerts.py:50-66`).
4. `Receipts.refresh` (`channels/telegram/rest_admin/receipts/__init__.py:83-120`) reads `t_receipt_snapshot()` (`.sql:654-821`; pickup at `:729-732`, delivered at `:738-744`) through `ReceiptStore.snapshot` (`store.py:68-73`).
5. `Receipt.timeline` (`model.py:518-580`; the pickup row at `:563`) produces the timeline, and `order_cards/io.py:80-120` edits the Telegram message in place.
6. Completion runs `dispatch_complete_func()` (`dispatch_complete_func.sql:52-84`), which changes `status` only.

**Bug 3: delivery code to the chat**

1. When payment completes, `watomation/routers/payment_hooks.py:82-119` calls `init_delivery()`, which generates `rest_confirmation_code`/`cust_confirmation_code` into `delivery_summary` (`init_delivery.sql:152-192`; columns `delivery_summary.sql:154-155`).
2. A chat-started checkout runs `ordelo_wa_entry_claim()`, and order creation runs `ordelo_wa_entry_subscribe()` (`ordelo_wa_entry.sql:202-238`), which creates the subscription.
3. When a rider is assigned, `ordelo_wa_progress_state()` returns `rider_assigned`, and `_order_event` sends `label()` (`progress.py:55-150`) with no code.
4. `order_event` then calls `_handover()` (`progress.py:311`, `:534`), which calls `ordelo_wa_handover_claim()` (`ordelo_wa_progress.sql:1136-1233`). With no `ordelo_wa_private` row it returns NULL, so no code is sent.
5. The order page reads the code only for a full grant at assigned or on-the-way: `customer_order_view.py:45-85,115-135` → frontend `OrderPage.tsx:177-182`.
6. At hand-off, the rider types the code into `verify_customer_confirmation_code` (`rider_agent.py:1191-1249`).

---

## 1. Owner decisions (16 Dec 2026)

| # | Question | Decision |
| --- | --- | --- |
| D1 | Guard against regressions like bug 1 | **Both:** final progress is sticky in SQL (with a peer backstop), and the test-order helpers stop the chat subscription first |
| D2 | Button when every order in the chat is final | **Open menu**. Track order only for a genuinely open order |
| D3 | Source of the receipt's pickup and delivered times | **New `delivery_dispatch` columns.** No backfill: future orders only |
| D4 | Who gets the delivery code on a chat-started order | **Only the originating chat, only if the buyer explicitly opts in for this order.** Otherwise keep the code on the private order page. This applies to forwarded and reused links. Invitation-linked chats keep their existing page-proof rule. |
| D5 | How the code arrives | **One combined message**, sent by the peer without the model |
| D6 | New rider after a pre-pickup cancel | **Repeat the code**: "A new rider has been assigned. Your delivery code is still …" |
| D7 | Two identical "accepted" messages | **Peer skips an update whose text equals the last text actually sent for that order (compared at the sender)** |
| D8 | Scope of R1.3 (payment news after a final order) | **Cancelled orders only.** A refund after delivery or collection is a future dependency; there is no evidence source |
| D9 | An invitation-linked chat proves page access after the rider update | **Keep one late, separate code message** per assignment |
| D10 | Check status and Find order replies after final orders | **Intended exceptions.** R2.1 forbids only Track order for a final order |
| D11 | Rider agent revealing the correct code (bug 4) | **Fix in this release.** The rider agent never tells anyone a correct code |
| D12 | Backdoor codes 77 / 44 and unlimited guessing | **Leave as is** for this release. Both recorded in `docs/to-do.md` |

---

## 2. Design


### S1. One effective chat milestone, with final progress frozen (bug 1, D1; review findings 3 and 4)

**Rule.** Once a chat binding's milestone is final (`delivered`, `collected`, `cancelled`), its `state` and `reason` are frozen. Only the **payment outcome of a cancelled order** may still move, and only forward: `release_pending` → `released`, `refund_pending` → `refunded`, `released` → `refunded`. A refund after delivery or collection is **out of scope**, because nothing records one today (`utils_common/web_ordering/lifecycle.py:140-147` excludes post-capture refunds; owner, 16 Dec). This is recorded as a future dependency of R1.3.

- **Stored fact:** a new column `ordelo_wa_subscription.final_milestone jsonb`. It is written once, the first time a final milestone is staged for the binding, and never overwritten except by a forward payment change.
- **One function every reader uses:** `ordelo_wa_effective_milestone(p_subscription_id uuid) -> jsonb`. It returns the fresh `order_progress()` milestone unless the binding has a `final_milestone`. In that case it returns the frozen milestone, carrying the fresh payment outcome only if that outcome moves forward.
  - The output has the same shape as today's milestone, so ADR 0020's comparison contract holds. A binding that has not reached a final state compares byte-identically to today, and needs no migration.
- **Callers that switch to the effective milestone.** These are every place that reads a milestone for an **existing** binding:
  - staging, `ordelo_wa_stage_order_events` (`ordelo_wa_progress.sql:548`);
  - the claim, `ordelo_wa_order_event_claim` (`:729`);
  - sender-scoped status, `ordelo_wa_status` (`:467-505`), which reads `order_progress()` directly. It feeds the peer's `order_status` tool and Check status (RA `graph.py:599`);
  - thread seeding in the rich-details, private-link and handover claims (`:946`, `:981`, `:1125`, `:1230`).
- **Callers that stay on the fresh projection.** These read a milestone before any binding exists, or need only a coarse state:
  - `ordelo_wa_issue_invitation` (`:345`);
  - `ordelo_wa_redeem_invitation` (`:395`);
  - `ordelo_wa_entry_subscribe` (`ordelo_wa_entry.sql:231`);
  - the receipt `state` (`ordelo_wa_receipt.sql:152`).
- **Settle window.** `final_milestone` is written at **staging** time. So a regression that supersedes a pending final ticket within the peer's 4-second wait is staged as the effective, still-final milestone, and the customer still gets the final update.
- **Upgrade of existing bindings.** For each active binding, seed `final_milestone` from the **highest-version final milestone ever staged** for it (`ordelo_wa_order_event` history), not from `sent_state`. A binding whose current `sent_state` is already a regressed v11 (like STRK-XZJH-28) is then corrected as well.
- **Peer rendering of payment-only news.** In `label()` (RA `progress.py:131`): when the previous milestone for the order was `cancelled` with the same reason and only `payment` changed, send only the payment sentence (`_PAYMENT`, `:96`), for example "Your payment hold has been released.", without repeating the cancellation.
- **Peer backstop (kept).** In `_order_event` (`progress.py:368`), a stored final record is never reopened by a non-final milestone. Record it `persist_only` and send nothing.
  - The peer's pure copy of the freeze rule lives beside `TERMINAL` (`graph.py:77`). Its tests share one truth table with the SQL test.
- **Glossary:** add **Final progress** (OA `GLOSSARY.md`, "Events and communication"): *"An order's progress once it is delivered, collected or cancelled. After the chat is told, its status and reason never change; for a cancelled order, only the payment outcome can still move forward."*
- **ADR:** amend OA ADR 0020 with a decision 6, "Final progress is frozen per chat binding".

### S2. Test helpers stop the chat, and the peer can release a stopped order (bug 1, D1; review finding 3)

- **SQL helper:** `ordelo_wa_stop_order(p_order_number text, p_reason text) -> jsonb`, in OA `notifications/ordelo_wa_progress.sql`.
  - It sets `stopped_at` on the order's active subscription and supersedes its pending tickets.
  - Service-role only, like `ordelo_wa_stop`. The existing stop trigger expires the chat grants.
- **Callers** call it **first**, in the same transaction:
  - `cleanup_delivery_order()`;
  - `test_reset_order_and_dispatch()`;
  - `test_reset_takeaway_order()` (`test_support/test_reset_takeaway_order.sql:39`);
  - `clear_dispatch()` (`test_support/clear_dispatch.sql:35`), for the order it picks.
- **Hand-written deletes:** document in `docs/live-order-test-harness.md` that they must call `ordelo_wa_stop_order` first. `notebooks/db_queries/delete_test_orders.sql` is now empty.
- **An open order stopped this way.** Stopping the SQL updates does not tell the peer's checkpoint, so its entry gate (`runner.py:130`) could keep blocking the chat. Fix this in the peer, on the blocked path only:
  - When `in_progress_for()` finds an open linked order, it reads that order once through sender-scoped status. If the status returns no access (the binding is stopped or expired) or a final state, it updates that order's linked record `persist_only` and recomputes `retain_thread`. Other open orders are preserved.
  - The `order_status` tool (`graph.py:599`) applies the same reconciliation whenever it reads a final or no-access result for a linked order.
  - **Owner check:** this adds one DB read, but only when the gate would block. The `in_progress()` docstring records an owner decision of "no extra DB read" (`graph.py:399-400`); this narrows it.

### S3. Buttons (bug 1, D2; review finding 6)

- **Replies:** `text_reply()` (`graph.py:458`) keeps its rules. Track order is attached only for an open order (`tracked_order()` requires the open flag), and Open menu once nothing is retained.
  - **Check status** (a general privacy answer while an order is in progress) and **Find order** (after a no-access status request) are intentional exceptions (owner, 16 Dec). R2.1 forbids only Track order for a final order.
- **Payment receipt (new fix).** A payment and a fast decline can settle into a single final claim, and the receipt SQL allows that (`ordelo_wa_receipt.sql:54`). The first receipt then goes out as a Track order card whenever a page URL exists (`progress.py:400-403`, URL from `order_page_url` `:499`).
  - Attach the Track order card only if `order_record(...)["flags"]["open"]` is true for that milestone. Otherwise send the receipt as plain text.
- **Event updates** are already plain text (runtime `update_customer` → `ThreadedSender`). Correct the stale line `docs/ordelo-wa-operations.md:273`.

### S4. Affected chats: verify, then rely on S2's self-healing (bug 1; review finding 3)

- **Check, read-only, both affected orders:** STRK-XZJH-28 (chat …754) and STRK-HTUW-31 (another chat).
  - Each subscription's state: stopped, expired, `sent_state`.
  - Each order's ticket history.
  - The current ORDELO_WA thread and its checkpoint (`linked_orders`, `selected_order`, `retain_thread`, `order_pages`).
- **No separate repair script.** A script's `asyncio.Lock` (`runner.py:102`) cannot serialise with the deployed worker. Any remnant left after the peer deploy is released by S2's blocked-path reconciliation, running inside the worker.
  - Only if a remnant must be cleared before that deploy, use a conditional checkpoint write that refuses if the checkpoint changed since it was read, run with owner approval.

### S5. Rider pickup and delivery times are owned by the dispatch row (bug 2, D3)

- **Schema:** add columns `delivery_dispatch.picked_up_at timestamptz` and `delivered_at timestamptz` (OA `ordelo_datamodels/dispatch/delivery_dispatch.sql`).
- **Stamp trigger:** `delivery_dispatch_stamp_times()`, `BEFORE UPDATE OF status ... WHEN (OLD.status IS DISTINCT FROM NEW.status)`, in the same file.
  - On a change to `'pickedup'` it sets `picked_up_at = coalesce(OLD.picked_up_at, now())`. On a change to `'completed'` it sets `delivered_at = coalesce(OLD.delivered_at, now())`.
  - A cancellation writes `'declined'` (`dispatch_cancel_before_pickup.sql:66`) and stamps nothing. A redispatch creates a new dispatch row, which gets its own stamps.
  - Every writer gets the rule: the rider agent (`rider_agent.py:922`), `dispatch_complete_func`, and the test harness.
- **What the times mean:**
  - **Picked up** is when the correct restaurant code is accepted. The guarded update is the first write after verification.
  - **Delivered** is when the completion is recorded. `dispatch_complete_func` runs after two awaited notifications (`rider_agent.py:1264-1279`), so this can be a few seconds after the customer code is accepted. That gap is accepted.
  - **Follow-up, not in this release:** to stamp at code acceptance instead, call `dispatch_complete_func` before the notifications. First check that neither notifier reads the pre-completion status.
- **No backfill** (D3). Legacy rows keep NULL, and the receipt shows the label without a time (`model.py:85-102`).
- **Projection:** `t_receipt_snapshot` (`restaurant_ready_adjust_notices.sql:722-744`) reads **both** times from the **matching dispatch** (`d.dispatch_id = v_dispatch`), in any status.
  - This replaces `CASE WHEN status='pickedup'` for pickup.
  - It also replaces `max(status_update_dtts)` across completed dispatches for delivery.
- **Python:** no change. `model.py:562-564` already renders `rider_picked_up_at` and `completed_at`. Remove the "only while picked up" comment and test.
- **Leave `status_update_dtts` as is.** Alerts and reports may read it.
- **Apply as a targeted migration, not by re-running whole files.**
  - `delivery_dispatch.sql` also carries access changes (`:291`).
  - `restaurant_ready_adjust_notices.sql` also carries a cron schedule (`:1222`) and other pending items.
  - So put only the columns, the trigger and the new `t_receipt_snapshot` body in `ordelo_datamodels/migrations/2026-12-day1-dispatch-times.sql`. Compare it with the live function body before applying.
  - Update the defining files to the same current shape. Add only the needed DDL and trigger to the SQL test fixture (`tests/sql/minimal_schema.sql:168`, loader `tests/sql/conftest.py:194`). Keep the outbound webhook trigger excluded.

### S6. Let the buyer choose whether to share the delivery code (bug 3, D4)

**Owner example.** Alice forwards her shopping link to Bob. Bob may want Alice to receive progress updates while keeping the delivery code on his order page. The link can be claimed by many checkouts over 24 hours (RA ADR-0030). There is no reliable way to recognise a forward, so apply the same default to every checkout from a WhatsApp link.

| Buyer choice | What the originating chat receives |
| --- | --- |
| Order updates off | Nothing |
| Updates on, code sharing off (default) | Normal updates without the code |
| Updates on, code sharing explicitly on | Normal updates including the code in the rider message, once per assignment while eligible |

- **Checkout.** Under the existing updates choice, show an unchecked box for linked delivery orders only. Suggested copy **“Share my delivery code with the WhatsApp chat this link came from”** and help text “If someone forwarded this link, their chat will get the code. Leave this off to keep it on your order page.” Clear and disable it when updates are off. Show the effective choice at review. Start each new order with sharing off, including on the same link or after sign-in.
- **Preference handling.** Pass an explicit boolean `share_delivery_code` through FE and OA, default false. Accept only an affirmative choice with updates enabled and a valid delivery checkout. Keep preferences outside the order identity. Reconcile them on creation and on edits to the same unpaid order, under the existing ownership checks. Protect changes against stale replay, for example by checking the last saved preference revision. Reject stale edits and reload the saved choices. A failed withdrawal must block payment until resolved. The current best-effort subscribe savepoint alone cannot guarantee that.
- **Binding.** Verify the claimed checkout thread belongs to the exact order via `web_order_request` before granting permission. Derive the chat from the server-side entry claim. Store the choice on that order's subscription. Withdrawal, STOP, expiry and replacement must prevent further releases under that binding. Never copy permission to a new order, a new subscription or a member profile.
- **Claim.** For an entry-linked subscription, require explicit permission at every release, even after a details check. For an invitation, retain the existing live page-proof check. Keep the two sources distinguishable. No existing row or older client gets an inferred opt-in. Keep one last-claimed dispatch marker per subscription, preserving any existing claim during upgrade. Recheck active subscription, destination, expiry, progress eligibility, delivery status and current dispatch before claiming.
- **Private page.** Leave `ordelo_wa_private`, `ordelo_wa_rich_offer`, `ordelo_wa_rich_verify` and `ordelo_wa_private_link_claim` responsible for page proof. Sharing the delivery code never grants the private page link. Saved details and future account membership are independent.

### S6a. Checkout replay must honour the current WhatsApp choice (review finding 1; release blocker for R4.9)

- **The bug exists today, independent of the code feature.**
  - The frontend idempotency key leaves out `whatsapp_updates` (`restaurant-frontend/components/ordelo/CheckoutFlow.tsx:317-322`). The backend `fingerprint()` excludes it too (`web_checkout.py:351`).
  - So Continue, then Edit, untick, Continue replays the **same** unpaid order (`web_checkout.py:431-440`). Only the creation branch subscribes (`:550-551`), so the original subscription survives the opt-out.
- **Fix (OA):** on the replay branch, still holding the advisory lock and after the existing ownership and fingerprint checks, apply the request's current `whatsapp_updates` and `share_delivery_code` to that unpaid order's binding.
  - Opting out stops this checkout's own binding with `ordelo_wa_stop_order(order, 'checkout_opt_out')` (S2).
  - Opting in creates or keeps the binding, as on creation.
  - Never re-enable a binding that a later request withdrew. A stale retry is detected by comparing the saved preference revision (S6), rejected, and the client reloads the saved choice.
  - A failed withdrawal returns an error and blocks payment. Unlike the current best-effort subscribe savepoint, it must never fail open.
- **Tests:** checked → unchecked, unchecked → checked, refresh, a delayed replay of the older request, and a code claim denied after withdrawal. Each keeps one order and one payment.

### S7. One send path for the code (bug 3, D5, D6; review finding 5; owner, 16 Dec)

- **Claim contract** (OA `ordelo_wa_handover_claim`):
  - It takes the **expected dispatch**: `p_dispatch_id`, the `rider` field of the claimed milestone. It releases only if that equals the live current dispatch (the latest `assigned` or `pickedup`) **and** differs from the subscription's last-claimed dispatch marker. Rider A's ticket can therefore never consume rider B's release.
  - It keeps today's eligibility checks, plus the S6 permission: an entry-linked binding needs explicit sharing; an invitation-linked binding needs live page proof.
- **Priority while an assignment update is pending.** A details or page-proof wake (`progress.py:513-532`) must not claim the code while an order-event ticket for that binding is `pending` or `attempted` with a milestone in `HANDOVER_STATES`. The order event sends it, combined.
- **The order-event path** (RA `progress.py:_order_event`, `:347`) is the only sender for an assignment:
  - When `claim["update_due"]` and the milestone is `rider_assigned`, call the claim **before** sending, inside the chat lock already held. If it returns a code, send `label(...)` plus `HANDOVER_INLINE` (or the `rider_changed` "still" wording) through the same `ThreadedSender`, with no model call. The code is held in memory only: it is not written to the checkpoint and not put in the persisted SystemMessage ("Rider update sent with the delivery code.").
  - **Fast pickup.** If the first visible state for this dispatch is already `on_its_way` and no code was claimed for it, the `on_its_way` update carries the code the same way.
  - If the claim returns nothing, send the ordinary update. **Never** fall through to `_handover()` for the same event (`order_event`, `:311`, called only when no assignment update was due).
  - Never replay an earlier assignment update to make a combined message after the fact.
- **Late release** (owner, 16 Dec). An invitation-linked chat that passes page proof **after** the rider update was sent gets the existing one-time separate `HANDOVER` message, at most once per dispatch, through the details path (`_handover` → `_release`, `progress.py:534-560`). That path writes to private checkpoint state under ADR-0029 decision 6, as it does today.
- **Failure handling.** Claim before send (R4.7). Persist the order state (`linked_orders`, version) whether or not the send succeeds. A timeout or crash records the ticket `unconfirmed` through `ordelo_wa_order_event_finish(..., false)` and is never retried by another sender. That can lose the whole combined update; the order page still shows the code to full-grant holders.
- **Wording** (owner, D6):
  - `HANDOVER_INLINE = " Your delivery code is {code}: give it to the rider when your order arrives. Ordelo will never ask you for it."`
  - New rider: `"A new rider has been assigned. Your delivery code is still {code}: give it to the rider when your order arrives."`

### S8. No identical consecutive updates, decided at the sender (side fix, D7; review finding 6)

- **Compare what was actually sent**, not a recomputed label. A previous milestone may have been recorded with no send, and a greeting, order prefix, fallback or changed pickup time can all change the words.
- **Where:** RA `send.py` `ThreadedSender` (`:57`), in event mode.
  - Before an ordinary update is sent, compare its final outgoing text with `last_update_text[order_number]` in the chat state.
  - If they are equal, send nothing, and mark the update accepted (persist only).
  - Write `last_update_text[order_number]` only after the provider returns successfully.
- **Code messages** (S7) always bypass the comparison. Sending one clears `last_update_text[order_number]`. Neither the code nor a hash of it is ever stored.
- SQL `sent_state` and milestones are untouched, so ADR 0020 needs no migration.

### S9. The rider agent never reveals a correct code (bug 4, D11)

**Finding: this is a code bug, not a prompt gap.** Both wrong-code branches put the correct value into the tool result. That result goes back to the model (`toolNode` → `riderAgent`), which writes the reply the rider sees, so the model can repeat it. A prompt rule alone cannot stop this while the model is holding the value.

| Where | Today | Change |
| --- | --- | --- |
| `rider_agent.py:911` (wrong restaurant code) | `"❌ Wrong *restaurant* confirmation code. Please try again.\n\nCorrect code is: {correct}"` | `"❌ Wrong *restaurant* confirmation code. Please try again. The restaurant has the 2-digit code on its order receipt."` |
| `rider_agent.py:1257` (wrong customer code) | `"❌ Wrong *customer* confirmation code. Please try again.{correct}"` | `"❌ Wrong *customer* confirmation code. Please try again. The customer has the 2-digit code."` |
| `rider_agent.py:895-897` (log) | logs the typed and the correct restaurant code | log `dispatch_id` and `match=True/False` only |
| `rider_agent.py:1243-1245` (log) | logs the typed and the correct customer code | same |
| `rider_agent_prompt.md`, "Communication rules" (`:63-69`) | — | add: *"Never state, guess or hint at a confirmation code, even if asked. The restaurant has the pickup code and the customer has the delivery code."* This is defence in depth; the model never has the value after the code change. |

- **The model has no other route to a code** (checked 17 Dec):
  - `AgentState` (`rider_agent.py:108-126`) holds only the `is_*_verified` flags.
  - The system prompt is the static `rider_agent_prompt.md` (`lg_utils.py:198`).
  - No initial thread message or other tool result carries a code.
  - `CLAUDE.md:64` wrongly lists "confirmation codes" in the state; correct it in the same change.
- The comparison, the 77/44 codes and the ❌ / ✅ reactions are unchanged (D12).
- No other rider-facing path carries a code. Checked: the rider job card, the delivery instructions and the Telegram rider router. The restaurant receipt (`wa_senders.py:281`) and the "rider is nearby" message (`location_hooks.py:297`) show the restaurant code to the **restaurant**, by design.
- **Threads already in flight at deploy** still hold old wrong-code results in their checkpoints. Threads are per dispatch (ADR 0012), so this exposure ends when those deliveries finish. No checkpoint rewrite.
- **Glossary / docs:** one line in `docs/delivery_process.md` phase 5: "A wrong code is rejected without revealing the correct one."

---

## 3. File change map

### OrdeloAgent (OA)

| File | Change | Bug |
| --- | --- | --- |
| `ordelo_datamodels/notifications/ordelo_wa_progress.sql` | S1 `final_milestone` column, `ordelo_wa_effective_milestone()` and its callers (stage, claim, status, the three thread seeds), upgrade seed from ticket history. S2 `ordelo_wa_stop_order()`. S7 handover claim takes the expected dispatch and is deferred while an assignment ticket is pending. S6 subscription source, code permission and dispatch claim. Enforce permission in `ordelo_wa_handover_claim()`. Keep private-page proof independent. Update SQL header. | 1, 3 |
| `ordelo_datamodels/ordering/ordelo_wa_entry.sql` | Validate order, checkout and destination. Reconcile updates and code permission for the unpaid order. | 3 |
| `utils_common/web_ordering/web_checkout.py` | S6a: apply `whatsapp_updates` / `share_delivery_code` on the replay branch (`:431-440`) as well as on creation (`:550`). The opt-out stops the binding and fails closed. Reject a stale preference revision. | 1, 3 |
| `ordelo_datamodels/test_support/cleanup_delivery_order.sql` | Call `ordelo_wa_stop_order()` first. REQUIRES, SIDE EFFECTS | 1 |
| `ordelo_datamodels/test_support/test_reset_order_and_dispatch.sql`, `test_reset_takeaway_order.sql`, `clear_dispatch.sql` | Same | 1 |
| `ordelo_datamodels/dispatch/delivery_dispatch.sql` | Columns `picked_up_at` and `delivered_at`. Trigger `delivery_dispatch_stamp_times()` (fires only on a real status change). Header | 2 |
| `ordelo_datamodels/migrations/2026-12-day1-dispatch-times.sql` (new) | Targeted S5 upgrade: columns, trigger and the `t_receipt_snapshot` body only | 2 |
| `ordelo_datamodels/migrations/2026-12-day1-final-progress.sql` (new) | Targeted S1, S2 and S7 upgrade, including the `final_milestone` seed from ticket history | 1, 3 |
| `tests/sql/minimal_schema.sql`, `tests/sql/conftest.py` | Add only the new columns, trigger and helpers. The webhook trigger stays excluded | 2 |
| `ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql` | `t_receipt_snapshot`: `rider_picked_up_at` ← `picked_up_at` (any state), `completed_at` ← `delivered_at`. Header LIVE CHECK (supersedes the pending 14 Dec note) | 2 |
| `channels/telegram/rest_admin/receipts/model.py` | Comments only. Verify the pickup row keeps its time once completed | 2 |
| `docs/adr/0020-…` | Decision 6: final progress is frozen per chat binding | 1 |
| `GLOSSARY.md` | **Final progress** | 1 |
| `docs/live-order-test-harness.md`, `docs/ordelo-wa-operations.md` | Stop-before-delete rule. Explicit code sharing per order. New objects in the object table. | 1, 3 |
| `docs/telegram-layer.md` (+ HTML companion) | Receipt RPC row: new columns and trigger | 2 |
| `ordelo/agents/rider_agent.py` | S9: no code in either wrong-code result (`:911`, `:1257`); log a match flag only (`:896`, `:1244`) | 4 |
| `ordelo/agents/rider_agent_prompt.md` | S9: one rule, never state or hint at a code | 4 |
| `docs/delivery_process.md` | S9: one line in phase 5 | 4 |
| `CLAUDE.md` | S9: line 64, the state holds verified flags, not codes | 4 |
| `docs/to-do.md` | Add: the `order_customer_event` `rider_assigned` payload stores both codes in plain text (row 874, `webhook_type=rider-inflight`). Add: `cleanup_delivery_order` is executable by PUBLIC. Add: **backdoor codes 77 and 44 accepted for every order** (`rider_agent.py:902`, `:1249`; D12). Add: **no limit on wrong code attempts**: a 2-digit code falls to at most 100 guesses (D12). Add: post-delivery refund has no evidence source (R1.3 dependency). | n/a |
| Generated | `python scripts/datamodels/build_guide.py` after the header edits | n/a |

### restaurant-frontend (FE)

- `components/ordelo/CheckoutFlow.tsx` — delivery-only opt-in, review summary, edit and resume behaviour.
- `lib/web/types.ts`, `app/api/web/orders/route.ts` — carry the choice and protect against stale edits. Forward sharing only for a linked delivery checkout with updates enabled.

### restaurant-agents (RA)

| File | Change | Bug |
| --- | --- | --- |
| `apps/ordelo_agg/src/ordelo_wa_agent/graph.py` | Pure freeze rule beside `TERMINAL` (`:77`). `order_status` (`:599`) reconciles a final or no-access result into `linked_orders` | 1 |
| `apps/ordelo_agg/src/ordelo_wa_agent/progress.py` | `_order_event`: final-progress backstop, combined code message with the expected dispatch (S7), the fast-pickup case and no second sender. `label()` renders payment-only news. The receipt attaches Track order only for an open order (S3). Details path deferred while an assignment ticket is pending. New `HANDOVER_INLINE` and `HANDOVER_NEW_RIDER` | 1, 3 |
| `apps/ordelo_agg/src/ordelo_wa_agent/send.py` | S8: per-order `last_update_text` comparison in event mode, written only on provider success; code messages bypass it | side |
| `apps/ordelo_agg/src/ordelo_wa_agent/runner.py` | S2: `in_progress_for()` (`:130`) reconciles a blocking open order with one status read | 1 |
| RA ADR-0027 and ADR-0029 | Record a dated decision covering explicit code sharing, existing invitation proof and secret-free peer sends. | 3 |
| `docs/…` ordelo_agg operations notes, if any mention handover proof | Same | 3 |

---

## 4. Tests

**OA, SQL** (`ordelo-sql-test-db` skill, `tests/sql/`)

- `test_ordelo_wa_order_event_sql.py`:
  - delivered → waiting_for_restaurant is not staged and the claim is not due;
  - cancelled/not_answered → cancelled/restaurant_declined is not staged;
  - cancelled/release_pending → released **is** staged and due;
  - **a reason change and a release arriving together** ⇒ the frozen reason with `released`;
  - a payment regression (released → release_pending) is not staged;
  - a summary row deleted after delivery ⇒ no ticket;
  - a final ticket superseded inside the settle window still claims as final;
  - deletion followed by `ordelo_wa_status` and by a fresh-thread seed ⇒ both return the frozen final;
  - the upgrade seed restores a binding whose `sent_state` is already regressed.
- `test_ordelo_wa_lifecycle_sql.py`: `ordelo_wa_stop_order` stops the binding, supersedes pending tickets and expires chat grants. Each of the four test helpers then produces no ticket, for both a final and an **open** order.
- `test_ordelo_wa_sql.py` (handover section `:559-612`):
  - a claimed link with no explicit choice, including an older client, releases no code even after a details check;
  - explicit sharing releases once per assignment and again on redispatch, with no private page grant;
  - ordinary updates without code sharing, collection, STOP, expiry, mismatched checkout and replacement all deny release;
  - invitation-only still requires live page proof and never inherits an earlier choice;
  - sharing leaves the private-link offer, verification and private-link claim unchanged;
  - a claim with a stale expected dispatch releases nothing and keeps the marker;
  - a details claim is deferred while an assignment ticket is pending.

- `test_restaurant_ready_adjust_notices_sql.py` (`:473-520`), with known instants:
  - `picked_up_at` stays after completion;
  - `delivered_at` comes from the matching dispatch, not another one;
  - a London summer-time instant renders at the correct HH:MM;
  - after a redispatch, only the new dispatch's times show;
  - a legacy row gives NULL.
- New `test_delivery_dispatch_stamp_sql.py`: the trigger on pickedup, completed, declined (no stamp), a repeat status write (first stamp kept) and an update that leaves the status unchanged.
- `tests/sql/test_order_progress_sql.py`: privacy test unchanged (no code in the projection).

**FE and OA checkout tests** — replay Bob's checkout from Alice's link with each row of the S6 table. Edit from review, disable just code sharing, then disable all updates. Check that turning updates back on leaves sharing off. Verify the same unpaid order survives, a stale request cannot restore permission, and a new checkout on Alice's link starts unchecked.

**OA, Python**

- `tests/channels/telegram/test_receipt_model.py` (`:287-335`): the completed receipt shows both times.
- `tests/channels/telegram/test_receipts.py`: pickup then delivery redraw.
- `tests/ordelo/agents/test_rider_agent.py` (S5): the trigger owns the stamp; optionally assert that the update payload is untouched.

- `tests/ordelo/agents/test_rider_agent.py` (S9; extend `:578` and `:655`):
  - for each wrong-code branch, assert the tool result contains neither the correct code nor any 2-digit number other than the typed one;
  - assert the captured log lines contain neither code, capturing loguru with a sink (`logger.add(...)`, as in `tests/utils_common/web_ordering/test_sweep_log_lines.py:18`); `caplog` does not see loguru;
  - a prompt test: `rider_agent_prompt.md` contains the never-reveal rule.

**RA** (`apps/ordelo_agg/tests/`)

- `test_conversation.py` / `test_order_event_run.py`:
  - final then regressed milestone ⇒ no send, the record stays final;
  - payment-only change after a cancellation ⇒ only the payment sentence is sent;
  - a fast decline settling into the first claim ⇒ a plain-text receipt, no Track order;
  - inline handover ⇒ one message with the code, no model call, history without the code, no second `_handover`;
  - claim returns none ⇒ ordinary update only, no separate release from the same event or an entry-linked details wake;
  - `rider_changed` ⇒ "still" wording;
  - first visible state `on_its_way` ⇒ the code rides on that update;
  - both race orders between details and order event ⇒ one code message;
  - provider timeout ⇒ the ticket is unconfirmed, the order state is persisted, and there is no second send;
  - page proof after the rider update ⇒ one late `HANDOVER` message.
- `test_phase0_quote.py` / a new sender test (S8):
  - an unsent first update is not used for comparison;
  - two identical accepted updates ⇒ one message;
  - a changed collection time ⇒ sent;
  - a code message is never suppressed and stores no code.
- `test_in_progress.py` (`:151-188`):
  - a final order then a regressed event ⇒ the reply carries Open menu and `in_progress_for` is false;
  - an open order whose binding was stopped ⇒ the gate does one status read and releases it, and other open orders stay open.
- `test_progress.py` (`:23-32`): `HANDOVER_INLINE` and new-rider wording.
- A pure test of the freeze rule, sharing one truth table with the SQL test.

---

## 5. Verification loop

Each slice goes through the three stages in order and does not move on until the stage passes. Evidence is labelled **offline**, **isolated database** or **live local**, as in the `verify-test-order-local-setup` skill. Confirmation codes, entry tokens and invitation text never go into the run report. For S9, record only "no code in the reply".

### Stage A — offline (every save)

```zsh
# OrdeloAgent
cd /Users/basavaraj/bloop/OrdeloAgent && source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad
pytest tests/ordelo/agents/test_rider_agent.py                    # S9, S5 payload
pytest tests/channels/telegram/test_receipt_model.py tests/channels/telegram/test_receipts.py   # S5
pytest tests/utils_common/web_ordering                              # S6, S6a
ruff check .

# restaurant-agents (peer)
cd /Users/basavaraj/bloop/restaurant-agents && uv run pytest apps/ordelo_agg/tests && uv run ruff check .

# restaurant-frontend (checkout)
cd /Users/basavaraj/bloop/restaurant-frontend && NODE_OPTIONS=--no-experimental-webstorage npm test
```

### Stage B — isolated database (every SQL change)

Use the `ordelo-sql-test-db` skill: a throwaway local Postgres, never Supabase.

```zsh
pytest tests/sql -k "ordelo_wa or order_progress or restaurant_ready_adjust_notices or dispatch_stamp"
```

- Also load each targeted migration (`migrations/2026-12-day1-*.sql`) onto the **previous** schema, re-run the same tests, then run `python scripts/datamodels/drift_check.py` against the local database (see the known local limits).

### Stage C — live local (TEST3100 orders, `verify-test-order-local-setup`)

**Before you start (owner):**
- the targeted migrations are applied to Supabase, which the local run shares with production;
- routing points at the test hosts (runbook §5);
- the owner is running OA on 3100, FE on 3000 and the peer (`ordelo-wa-agent`) on 3101 at this worktree's commit.

- WhatsApp routing reaches the **local** peer in both directions (skill §1); otherwise C2–C7 test the deployed peer.
- **Telegram routing (blocks C1).** Run `getWebhookInfo` for **ByteloopRidersBot** and record its host. Typed rider messages reach the local rider agent only if the webhook is `rider-agent-test.ordelo.app/telegram/...`. If it points at production, the owner repoints it for the run. Otherwise C1's S9 checks prove only the deployed code, and they move to straight after the OA deploy. Record the host that handled each rider message in the report.
- C1's S9 checks need no SQL, so they can run before any migration. Its S5 checks need `2026-12-day1-dispatch-times.sql`.

**Preflight:** skill §1–2 (`db_evidence.py preflight`, `ac status`, the Telegram kitchen and rider tabs, the `Ordelo Agg` WhatsApp tab). Start the `db_evidence.py watch` watcher.

| # | Slice | Steps (skill section) | Pass when |
| --- | --- | --- | --- |
| C1 | S9, S5 | Storefront delivery order (§3) → kitchen Accept and Ready (§4) → rider Accept (§5). Send `Picked up, restaurant code` with a **wrong** number (never 77, 44 or the real code: 77 and 44 are accepted for every order and would complete the step), then ask `what is the restaurant code?`, then send the right code. Same three steps for the customer code. | Each wrong attempt gets ❌ and a reply with no 2-digit code. The question is answered with "the restaurant has it" or "the customer has it". Local log lines show `match=False` and no code. `delivery_dispatch.picked_up_at` and `delivered_at` are set. The kitchen receipt shows the picked-up time, and after delivery still shows it, plus a later Delivered time. |
| C2 | S7, S8 | Chat-started delivery order (§7), updates **on**, sharing **off** → rider accepts → deliver with the codes from the kitchen receipt and the tracking page. | Chat: one "accepted" message, no duplicate "looking for rider"; a rider-found message **without** a code; the order page shows the code. `ordelo_wa_order_event` shows one ticket per milestone. |
| C3 | S6, S7 | Chat-started delivery order, updates **on**, sharing **on**. | **One** rider-found message that includes the code; no separate code message; nothing in the peer logs or checkpoint messages contains the code. |
| C4 | S6a | Chat-started order: Continue to review with updates on → Edit → untick → Continue → Simulate payment. Repeat with sharing on → off. | Same order number. The subscription is stopped (or sharing is false). No chat message for that order. |
| C5 | S3, R2 | Chat-started order → kitchen **Decline** (§4) → send `ok` in the chat. | Cancelled message. Any payment receipt has no Track order. The reply to "ok" carries **Open menu** (`ac wa buttons`). |
| C6 | S1, S2 | On C2's delivered order, with owner approval, run `test_reset_order_and_dispatch('<O>')`. Then send `Check status` and start a new chat order. | No new chat message and no new ticket. Status still says delivered. The new order is not blocked by the gate. |
| C7 | S7 new rider (optional) | Chat-started order with sharing on → rider accepts → rider cancels before pickup → another rider accepts. | The second rider-found message says "still" and repeats the same code once. |

**Finish (skill §8):** for every chat order, STOP the subscription created for the run. Confirm no run order has an inflight job or awaits a decision. Restore the basket. Stop the watcher and close only the run's tabs. Write `docs/releases/verify-test-order-local-setup-<date>.md`. The owner restores routing.

## 6. Rollout order

0. **S9 ships first, on its own.** It has no SQL and no dependency. Run stage A, then stage C1, then deploy OA.
1. **Drift first.** `python scripts/datamodels/drift_check.py`. Live state as of 16 Dec, 23:10, checked read-only:
   - **P4 `ordelo_wa_progress_state` → `order_progress()` adapter: already live.** `pg_get_functiondef` contains `order_progress`; the file header's "NOT yet applied" note is stale. Re-applying it does not change any milestone, so no re-send burst.
   - **16 Dec claim keys `restaurant_name`/`restaurant_phone`: not live.** They are additive keys the peer ignores until it uses them, so they are safe to ship in the same apply.
   - **`t_receipt_snapshot.rider_picked_up_at` (14 Dec): not live.** S5 replaces it.
   - **8 Dec P5 items** (`restaurant_order_collected`, `can_collect`): check them with `drift_check` before the apply.
   - **Apply rule:** always use the targeted migrations in step 2. A drift report cannot separate unrelated edits inside the same function, so never re-run a whole defining file.
2. **SQL (the owner applies the targeted migrations, not whole files):**
   1. `migrations/2026-12-day1-dispatch-times.sql` (S5). This can ship alone, first.
   2. `migrations/2026-12-day1-final-progress.sql` (S1, S2, S7 claim contract). Entry-linked code release stays impossible until a checkout records explicit sharing, and no client can do that yet. So the deployed peer is unaffected.

   Before each apply, compare it with the live function bodies. Afterwards, run `drift_check`, then verify that legacy invitations, existing dispatch markers and the `final_milestone` seed are correct.
3. **OA deploy:** S6a replay fix and explicit sharing on the backend. Older clients send no sharing field, which means off.
4. **RA peer deploy:** Fly app **`ordelo-wa-agent`** (`apps/ordelo_agg/fly.toml:1`; the plan earlier said `ordelo-wa-agg` by mistake). Confirm it is the routed app. This brings the freeze backstop, the combined sender, S8 and the self-healing gate.
5. **FE deploy last:** the sharing checkbox, only after all three S6 outcomes pass on test. To roll back, hide the checkbox first.
   - Run S4's read-only check of the two affected orders after the peer deploy.
6. **Stage C (§5) runs before each deploy** in steps 3–5: C1 before S5 ships, C2–C6 before the peer deploy, and C3–C4 again with the FE checkbox before step 5.

---

## 7. Risks and open points

- **Stamps follow the first transition.** If a job ever moves a dispatch back and forth, `coalesce` keeps the first pickup and delivery times, by design. A redispatch creates a new row.
- **Forwarded links.** The buyer may be different from the chat owner. D4 requires an explicit, per-order choice to share the code. The existing saved-address rule under ADR-0031 is independent.
- **Combined message failure.** If the send fails, the whole update for that dispatch is lost, not only the code (at-most-once). The order page still shows the code to full-grant holders.
- **One extra read on a blocked entry gate (S2).** This narrows the owner decision that the gate does no DB read (`graph.py:399`); confirm.
- **R4.6 scope.** The rule covers what the customer peer sends: the code never enters model input, model output or message history. The existing late-release path keeps writing it to private checkpoint state (ADR-0029 decision 6).
- **Rider-agent code leak (S9).** Fixed in this release. The 77/44 codes and unlimited guessing remain (D12) and still let a rider bypass proof of delivery; they are in `docs/to-do.md`.
- **Delivered time** is the moment completion is recorded, a few seconds after the code is accepted (S5).
- **Plain-text codes in an event payload.** `order_customer_event` row 874 shows `rider_assigned` payloads carrying `cust_confirmation_code` and `rest_confirmation_code`. Recorded in `docs/to-do.md`, not fixed here.
