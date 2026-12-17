# Day 1 bugs: requirements (16 Dec 2026)

This document states what the fix must achieve. It is written so the plan in [`day1-bugs-plan.md`](day1-bugs-plan.md) can be reviewed against it.

- **Source:** the owner's report of three bugs from the first live day (a fourth added 17 Dec) (three screenshots), the owner's answers to seven design questions, and read-only live evidence gathered on 16 Dec 2026.
- **Owner clarification (D4)** — If Alice forwards her link and Bob checks out, Alice's chat gets the delivery code only when Bob explicitly chooses to share it with that chat. Otherwise it stays on the order page.
- **Repos:** **OA** = `OrdeloAgent`, **RA** = `restaurant-agents` (Ordelo Agg WhatsApp peer), **FE** = `restaurant-frontend` (checkout).

---

## 1. Reported problems (owner's words, summarised)

1. **Track order on a cancelled order (Ordelo Agg WhatsApp chat).**
   - The restaurant could not accept the order, so it was cancelled.
   - The agent rightly said so, but attached a **Track order** button.
   - When the customer replied "ok", the agent's correct follow-up again carried Track order.
   - *"I want to change this."*
2. **Actual pickup time on the Telegram kitchen receipt (OrdeloRestaurantBot).** The card shows "Majid picked up" with no time.
   - Add the **actual** pickup time: the moment the rider sends the correct restaurant confirmation code.
3. **Delivery code in the customer chat.** The customer believed the code is created when a rider accepts, and asked for this to be checked.
   - When the buyer authorises sharing, the "rider found" message should include the customer confirmation code.
   - Today it appears only on the order status page, which customers may close.
4. **The rider agent leaks the correct code (added 17 Dec).** When a rider sends a wrong code, the agent must never reveal the correct one. The owner expected this to be a prompt instruction.

## 2. Facts established while investigating (they change the scope)

| # | Finding | Evidence |
| --- | --- | --- |
| F1 | Bug 1's messages came from test orders whose `delivery_summary` rows were deleted while their chat subscriptions were still active. The 18:25 sweep re-sent three old cancellations, with a different reason, and moved a **delivered** order back to "waiting for the restaurant". That phantom open order is what the Track order button pointed at. | `ordelo_wa_order_event` versions at 18:25:00 for CRDO-XZSN-25, CRDO-BJMX-27, CRDO-HBFY-26, STRK-XZJH-28 and STRK-HTUW-31. Their summary rows are missing. |
| F2 | For a genuinely cancelled order, the peer already replies with **Open menu**, not Track order. | RA `progress.py:459-464`, `graph.py:458-500` |
| F3 | Nothing prevents a delivered, collected or cancelled order from being re-sent as an earlier status, and the test-data helpers can trigger this. | OA `ordelo_wa_progress.sql:512`, `:730`; `test_support/cleanup_delivery_order.sql`, `test_reset_order_and_dispatch.sql` |
| F4 | The receipt's pickup-time rendering is already merged in Python, but its SQL was never applied. Even once applied, the pickup time would vanish after delivery and "Delivered" would show the pickup time. | Live `t_receipt_snapshot` lacks `rider_picked_up_at`. CHAI-WNYB-33: dispatch stamp 20:57:05 = pickup; delivered 21:26:46 |
| F5 | The customer code is created at **payment** (`init_delivery`), not when a rider accepts. It belongs to the order and stays the same across riders. | OA `init_delivery.sql:152-192` |
| F6 | A code-release path to the chat already exists, but only for chats that proved order-page ownership. No chat ever has (0 of 30 that reached a rider). | OA `ordelo_wa_handover_claim`; RA ADR-0027 |
| F7 | The customer in screenshot 3 never reached "rider found": CRDO-PEFP-28 was cancelled for no rider. Their duplicate "accepted" message came from two milestones that share one wording. | Tickets v3 `accepted`, v4 `looking_for_rider` |
| F8 | Bug 4 is in the code, not the prompt. Both wrong-code tool results contain the correct value (restaurant: "Correct code is: NN"; customer: the value appended). Those results go back to the model, which writes the rider's reply. Both verification log lines record the typed and the correct code. | OA `rider_agent.py:895-911`, `:1243-1257` |

## 3. Requirements

Each requirement has an id. **Must** = needed for acceptance; **Should** = expected unless the plan gives a reason.

### R1. Chat progress never goes backwards (bug 1)

- **R1.1 (Must).** Once a chat has been told an order is delivered, collected or cancelled, it must never be told an earlier status for that order. This holds whatever happens to the underlying rows (deletion, reset, manual edits).
- **R1.2 (Must).** After such a final message, the chat must not receive another message for that order that changes the status or the cancel reason.
- **R1.3 (Must).** For a **cancelled** order, a later forward change to the payment outcome must still reach the chat (hold released, refund completed), as a payment-only message that does not repeat the cancellation. A refund after delivery or collection is out of scope: there is no evidence source yet (owner D8).
- **R1.4 (Must).** The rule must hold even when the final update and the regression arrive close together (inside the peer's settle window).
- **R1.5 (Should).** The peer must not reopen an order its chat already holds as final, even if the database sends a regressed update. This is defence in depth.
- **R1.6 (Must).** The test-order cleanup helpers must stop the order's chat updates before they delete or reset its rows. Hand-written deletes must be documented to do the same.
- **R1.7 (Must).** A chat must not stay blocked by an order that is final, stopped or expired: no Track order for it, and the one-order-at-a-time gate does not block new orders. This includes the chats affected on 16 Dec and orders removed by the test helpers.
- **R1.8 (Must).** Direct status answers (Check status, the `order_status` tool) and freshly started chat threads show the same frozen final progress as pushed updates.

### R2. Reply button after final orders (bug 1)

- **R2.1 (Must).** When every order in the chat is final, the agent's ordinary replies carry **Open menu** (owner D2). Check status (on a general privacy answer) and Find order (after a no-access status request) are intended exceptions (owner D10). Track order is never attached for a final order, including on the payment receipt.
- **R2.2 (Must).** Track order is attached only for an order that is genuinely in progress, and never for a delivered, collected or cancelled order.
- **R2.3 (Should).** Progress update messages themselves carry no Track order card (Track order stays on the payment receipt, owner Q6).

### R3. Actual rider pickup and delivery times on the kitchen receipt (bug 2)

- **R3.1 (Must).** The receipt's "<rider> picked up" line shows the London-time HH:MM at which the rider's correct restaurant code was accepted.
- **R3.2 (Must).** The pickup time stays on the receipt after delivery.
- **R3.3 (Must).** The "Delivered" line shows the actual delivery time, not the pickup time.
- **R3.4 (Must).** These times are recorded durably at the source (owner D3: new dispatch columns), not derived from a shared, reused timestamp.
- **R3.5 (Must).** A repeated correct code does not move the pickup time. A cancellation does not set either time.
- **R3.6 (Must).** Future orders only. No backfill of past orders (owner D3). Old receipts may show the labels without times.
- **R3.7 (Must).** The scheduled pickup time ("Pickup scheduled for …") stays separate from the actual pickup time and unchanged.

### R4. Delivery code in the chat (bug 3)

- **R4.1 (Must).** Correct the premise in the documentation: the code exists from payment.
- **R4.2 (Must).** A WhatsApp shopping link can be reused for 24 hours. For every delivery checkout from that link, sharing the code with the originating chat defaults to off. The buyer must explicitly choose to share the code for this order with that chat. Ordinary updates, link possession, saved details and sign-in confer no such permission. Without that choice the code stays on the private order page, including after rider reassignment (owner D4).
- **R4.3 (Must).** Chats linked any other way, such as by an invitation, still need the existing order-page proof. Nothing else about who can see the code changes.
- **R4.4 (Must).** When authorised at assignment, the code arrives **in the same message** as the rider-assigned update (owner D5). Example: "A rider has been assigned and the restaurant is preparing your food. … Your delivery code is 65: give it to the rider when your order arrives. Ordelo will never ask you for it."
- **R4.5 (Must).** If a new rider is assigned after a pre-pickup cancellation and sharing is still authorised, the new-rider message repeats the code: "A new rider has been assigned. Your delivery code is still 65 …" (owner D6).
- **R4.6 (Must).** In the customer peer, the code never passes through the language model and never appears in model input, model output, stored message history or logs. The combined message holds it in memory only. The existing late-release path may keep it in private checkpoint state (RA ADR-0029 decision 6). Rider-agent logging of codes is tracked separately in `docs/to-do.md`.
- **R4.7 (Must).** The code is sent at most once per rider assignment, and only for the assignment the update describes: a stale ticket must never consume a later rider's release. A failed send is not retried automatically, nor by another path (ADR 0006 style). The order page remains the fallback.
- **R4.7a (Must).** If the first update a chat sees for an assignment is already "on its way" (fast pickup), that update carries the code.
- **R4.7b (Must).** An invitation-linked chat that passes page proof after the rider update has gone out gets one separate code message for that assignment (owner D9).
- **R4.8 (Must).** Sharing a code grants no access to the private order-page link (`/o/…`), address or other orders.
- **R4.9 (Must).** Turning off WhatsApp updates clears code sharing and stops all updates for that checkout. Turning off only code sharing leaves ordinary updates enabled. Honour edits on the same unpaid order. Refreshes and stale retries must never restore withdrawn permission.
- **R4.10 (Must).** Collection orders never receive a delivery code.
- **R4.11 (Should).** If no code can be released, the rider-assigned update goes out exactly as it does today.

### R5. No identical consecutive updates (side fix)

- **R5.1 (Must).** The chat does not receive a progress update whose text is identical to the previous update **actually delivered** for the same order (owner D7). Example: "accepted" followed by "looking for rider". An update that was never sent does not count as the previous one.
- **R5.2 (Must).** The suppression changes nothing about how milestones are compared or stored in the database (no ADR 0020 migration).
- **R5.3 (Must).** It never suppresses a message that carries the delivery code.

### R6. The rider agent never reveals a confirmation code (bug 4)

- **R6.1 (Must).** A wrong restaurant or customer code is rejected without the correct code appearing in the tool result, the model's context or the rider's reply.
- **R6.2 (Must).** Verification logs record whether the code matched, never the typed or correct value.
- **R6.3 (Must).** Asked for a code, the agent says who holds it (the restaurant for pickup, the customer for delivery) and never states or hints at the value. The prompt carries this rule as defence in depth.
- **R6.4 (Must).** Correct codes, the 77/44 codes and the ❌ / ✅ reactions behave as today (owner D12).

## 4. Constraints the solution must respect

- **OA ADR 0020.** One projection (`order_progress`). Any change to the milestone's shape needs a staged/sent-state migration, which is to be avoided here.
- **OA ADR 0006.** Customer callbacks are attempted at most once.
- **RA ADR-0027** (amended by owner D4), **ADR-0030** (one order in progress per chat), **ADR-0031** (a claimed link proves the chat for saved details).
- **OA CLAUDE.md:**
  - database rules live in RPCs or SQL in `ordelo_datamodels/`;
  - SQL headers cross-reference their Python callers;
  - apply SQL before deploying the code that calls it;
  - run `drift_check` afterwards;
  - read and update `docs/to-do.md` for database findings.
- **Rollout order:** SQL (applied by the owner), then OA, then the RA peer on Fly, then FE exposes the choice. Each step must be backward compatible with the previous deployed state. Missing consent defaults to off.
- **Database safety:** no deletes without explicit owner approval. Use `BEGIN READ ONLY` for checks over the pooler.

## 5. Out of scope

- Backfilling pickup or delivery times for past orders.
- Changing the order-page rules for showing the code.
- Removing the plain-text codes stored in the `rider_assigned` customer-event payload (to be recorded in `docs/to-do.md`).
- The backdoor codes 77 and 44, accepted for every order, and the absence of a limit on wrong attempts (owner D12; recorded in `docs/to-do.md`).
- Restricting the PUBLIC execute grant on `cleanup_delivery_order` (to be recorded in `docs/to-do.md`).
- Telling the customer about a refund after delivery or collection (owner D8; no evidence source yet).

## 6. Acceptance checks

| Req | Check |
| --- | --- |
| R1.1–R1.4 | SQL tests: delivered → earlier status, and a cancel-reason change, are neither staged nor due. A payment change after cancellation is due. A final update staged inside the settle window still sends. Deleting the summary of a delivered order produces no ticket. |
| R1.5 | Peer test: a regressed event leaves the chat's record final and sends nothing. |
| R1.6 | SQL test: `cleanup_delivery_order` / `test_reset_order_and_dispatch` stop the binding first, and no ticket follows. |
| R1.7–R1.8 | Peer test: a blocked gate reads status once and releases a stopped or final order, keeping other open orders open. SQL test: status and a thread seed return the frozen final after the summary is deleted. Read-only check of the two affected orders after deploy. |
| R2 | Peer tests: a chat with only final orders replies with Open menu, and the entry gate is open. Live: decline a TEST3100 order, reply "ok", and see Open menu. |
| R3 | SQL tests for the stamp trigger and the snapshot. Python test: a completed receipt shows both times. Live: a TEST3100 delivery shows "picked up HH:MM" and "Delivered HH:MM" with different times. |
| R4 | Alice forwards a link to Bob. With ordinary updates alone, Alice receives progress without a code and Bob sees the code on the private order page. With explicit sharing she receives one combined message per assignment, without private-page access. Test withdrawal before payment, delayed retries and a second checkout on the same link. Verify invitation page proof separately. Collection, STOP and disabled updates release no code. Check that no code reaches the model or history. |
| R5 | Peer test: two milestones with identical text send one message. |
| R6 | Python tests: each wrong-code result and log line contains no code. Live (plan §5 C1): a wrong code and a direct request get no code in the reply. |
| All | Plan §5: stages A (offline), B (isolated database) and C (live local, TEST3100) pass for the slice before it deploys. |

## 7. Review questions for the plan

1. Does S1's admissibility rule (final ⇒ only payment-outcome changes) match R1.1–R1.4 exactly? Is any legitimate final-to-final change (for example a refund after delivery) blocked by mistake?
2. Is a trigger the right owner of the pickup and delivery stamps (S5), given that only the rider agent and `dispatch_complete_func` change these statuses today?
3. Does S6 enforce the buyer's choice for the exact order and chat across edits, retries and link reuse while preserving page proof for invitations?
4. In S7, is claiming the code before sending acceptable? A failed send loses the chat copy of the code for that assignment.
5. Is the rollout safe against the unapplied items already in `ordelo_wa_progress.sql` and `restaurant_ready_adjust_notices.sql`?
6. Does removing the code from the tool result (S9) fully satisfy R6, given that checkpoints of deliveries in flight at deploy still hold old results?
