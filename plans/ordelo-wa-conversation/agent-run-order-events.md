# Ordelo chat: agent-run order events, payment receipt, one order progress

> **14 Dec 2026: An unpaid event without an active chat is dropped as `no_chat`; a paid claim can start a new chat. Check status now goes through the model with `order_status` first, not the historical `status_button` node. See [ADR-0033](../../../restaurant-agents/docs/adr/0033-ordelo-unpaid-checkouts-not-chat-orders.md).**

Status: **in progress, 8 Dec 2026.** Owner decisions are below (grilling session, Q1 to Q20). The owner authorised live SQL applies and test inserts for this run (8 Dec 2026); commits and pushes still wait for the owner's OK.

**Progress log** (newest last; coordinator-maintained):

| Phase | State | Evidence |
|---|---|---|
| P1 | built 8 Dec; live check pending | RA ordelo_agg 203 passed, 5 skipped; new tests/test_redeem.py (15). Live ME "limited" shows TOKEN_INVALID: `ordelo_wa_profile_check_claim` returns boolean and `profile_return.claim()` collapses limited to None (follow-up, section 9). |
| P2-SQL | applied live in the previous run | Receipt table with RLS, service-only claim and updated invitation redeem were verified after application. |
| P2-PEER | built 8 Dec; first live event run passed | RA ordelo_agg 225 passed, 5 skipped; new `tests/test_order_event_run.py` (18). The 4 earlier failures were harness issues (each due event now consumes its own model reply), not regressions. Live STRK-BAGV-24: thread holds "Payment receipt sent: …", then the event SystemMessage, `update_customer` ("Your order has been collected."), `/DoNotRespond`; `order_number` and `reply_to_msg_id` cleared after the terminal update, `retain_thread` kept (STRK-BDUB-25 still open). Invitation receipts now use Track order: the receipt payload carries `town` (`ordelo_wa_receipt.sql`, applied live 8 Dec). Still to check live: a fresh payment receipt, a fee question, threading in WhatsApp. |
| P3 | live 8 Dec | 8 `order_progress_changed_*` constraint triggers applied. Live STRK-BAGV-24: auto-collect at 12:00:00, two pg_net wakes 204 at 12:00:01 (`net._http_response` 2, 3), ticket v3 accepted at 12:00:02, WhatsApp sent/delivered/read in the peer status log. The status log records `ref=` (12-char SHA-256 of the wamid), because a wamid is base64 that embeds the recipient's phone number. Still to check live: restaurant accept → "preparing" in seconds. |
| P4 | live 8 Dec | Cutover guard: 0 rows in a rolled-back dry run on live data (4 active bindings) and 0 after applying `order_progress.sql` and `ordelo_wa_progress.sql`. OA 2142 passed; SQL 974 passed (the 2 failures are the known `test_stage0_*`). `display_status` maps the chat state `accepted` to `looking_for_rider` / `preparing`. Page reads `collected` for STRK-BAGV-24. |
| Fixes 8 Dec (STRK-TUHF-26) | built; live check pending | (1) Customer replies after the receipt did not show the quote: the request carried `reply_to_message_id`, but WhatsApp shows no quote on a Track order URL card. After a receipt, `text_reply` and `status_button` now send plain text quoting it (Track order stays on the receipt, Q6). (2) The chat said "preparing" before any rider existed (dispatch 1524 was offered to the rider on Telegram at 12:13:00 and not yet accepted). Owner revised the wording: delivery says "preparing" only from `rider_assigned`; `accepted`/`looking_for_rider` say "accepted … assigning a rider". (3) Accept and its pickup write sent two updates 2 s apart; each wake now waits `EVENT_SETTLE` (4 s) before claiming. (4) STRK-UYQJ-27 (owner): the accept update gives no time, only "…assigning a rider and will keep you updated"; a delivery pickup time reads "The rider will collect it from the restaurant at HH:MM". The model had paraphrased the label (dropping the rider part), so the event run now asks for the label unchanged. RA ordelo_agg 227 passed, 5 skipped. |
| P5 | live 8 Dec (SQL and job) | `restaurant_ready_adjust_notices.sql` and `job_takeaway_auto_collected.sql` applied; cron `*/5`. Its first run completed the 12 STRK test takeaways still ready for over 2 h, including STRK-BAGV-24 (event `collected`, channel `auto`). The Telegram and WhatsApp Collected buttons are not live-checked: both bot webhooks point at the deployed backend. |

**Open points for the owner (8 Dec):**
- (a) The P2 fallback text is `label()` (it names the order only with more than one in-progress order, Q11), not `render()`.
- (b) A ticket whose receipt was sent but whose update send raised finishes `unconfirmed`.
- (c) The page no longer sends `no_rider_found`; it sends `no_rider` (Q15). RF accepts both, so a follow-up can remove the old value.
- (d) `drift_check.py` was not run: the local scratch cluster lacks pgvector. Every changed file was applied whole, except `takeaway_summary.sql`, whose change is comments only.
- (e) The remaining live checks need the owner's desktop:
  - a fresh TEST3100 order with the chat invitation: receipt, fee question, threading, "preparing" within seconds;
  - the bot webhooks routed to the tunnel, for the Collected buttons.
  - Chrome window w-218 has two WhatsApp tabs, so `wa_chat.py` stops ("tab not found").

8 Dec preflight confirmed local listeners on 3000, 3100 and 3101, shared Ordelo and storefront URLs pointed at the test tunnels, and simulated payment enabled. Both Telegram webhooks resolve to the deployed backend. The rider webhook reported a 503. Local Telegram callback evidence requires the owner to route the bots to the tunnel.

Build waves (one owner per file per wave): A = P1, P2-SQL, P5; B = P2-PEER, P3; C = P4. SQL is applied live before any peer code that calls it is saved (the peer runs with `--reload`).
Repos: **OA** = OrdeloAgent, **RA** = restaurant-agents (`apps/ordelo_agg/src/ordelo_wa_agent/` = **PEER**, `packages/restaurant-agent-runtime/src/restaurant_agent_runtime/` = **RT**), **RF** = restaurant-frontend.
Evidence: analysis reports A to D (Rex panes, Sonnet medium). Line numbers are the working tree on 8 Dec 2026; they move as phases land.

## 1. Why

Three findings from the live chat on 8 Dec 2026 (order STRK-BDUB-25):

1. **"Use Ordelo's order finder" after the saved-details code.**
   - The `redeem` node sent the code with an **Open menu** button, because `text_reply` adds it by default (PEER `graph.py:241`).
   - It then still handed the turn to the model (`graph.add_edge("redeem","model")`, PEER `graph.py:815`).
   - The prompt requires an action tool for every reply (PEER `graph.py:68`), so the model picked `send_order_finder` (`graph.py:454-458`).
   - No test covers `ORDELO-ME`. The return-token test tolerates a double send (RA `tests/test_conversation.py:185-196`).
2. **No payment receipt; nothing threads.**
   - SFCS sends a payment receipt at payment, stores its message id as `reply_to_msg_id`, and every later `update_customer` replies to it (RT `watomation/routers/order_event_hooks.py:251-303`, `rest_agent/agents/agent_harness.py:330-387`).
   - The peer sends no receipt. Its first paid update is the only payment-time message.
3. **The "picked up" update looked missing, and every update is scripted.**
   - The v4 `on_its_way` update was claimed and provider-accepted at 10:18:00 UK, 40 s after the pickup. It was woken by the minute sweep, not by the event.
   - "Preparing" also waited for the sweep, because restaurant accept publishes no customer event.
   - Every update is fixed text sent by `Progress._order_event` **outside the graph** (PEER `progress.py:220-229`), as ADR 0029 decision 7 required ("persist_only, no model").
   - The owner wants the SFCS pattern: every order event is in the thread, and the agent writes the update.

**The target pattern for every order trigger (payment complete, order events):**

```
trigger ──► state_update_dict (facts + SystemMessage in the thread) ──► agent run ──► update_customer tool sends, replying to the payment receipt
```

The order's facts (the payment receipt's contents and every order event) are SystemMessages in the chat thread, so the agent can answer "what's my order number", "how much was delivery" and similar questions.

## 2. Owner decisions (8 Dec 2026)

| # | Decision |
|---|---|
| Q1 | **Model failure on a due event:** the runner sends the owner wording-table text (`progress.render`) once, records it, and the ticket finishes `accepted`. If `update_customer`'s own send raised, there is **no** fallback: the attempt is ambiguous (ADR 0006), so the ticket finishes `unconfirmed`. |
| Q2 | **Full payment receipt**: order number, restaurant, collection or delivery, items with modifiers, fees and total, plus Track order. It is built from a new service-only SQL RPC. Q17 limits it. |
| Q3 | **Sent exactly as SFCS:** the event handler sends the payment receipt directly (no model, no tool). It passes `msg.id` in `state_update_dict` as `reply_to_msg_id`, **and records the receipt's contents as a SystemMessage** so the agent can answer questions. It then runs the agent with `update_customer`. |
| Q4 | **One top-level `reply_to_msg_id`** (the SFCS shape). State lives only as long as the thread, so it always refers to the current thread's order. |
| Q5 | **Every peer send replies to `reply_to_msg_id` while it is set.** This is enforced in one send adapter. |
| Q6 | **Updates are plain threaded text** written by the model. Track order and "Reply STOP to stop updates." appear once, on the payment receipt. The app adds the STOP reminder only while a STOP is pending. |
| Q7 | **Events with no visible change** (`update_due=false`) are recorded in the thread only. The model does not run. |
| Q8 | **Finding 1:** (a) `redeem` ends the turn, sending its one fixed outcome itself; (b) code messages are plain text with no buttons; (c) `send_order_finder` is no longer a model tool, and the Find order button is attached deterministically after a no-access status. |
| Q9 | **Import RT `update_customer` as is.** The peer `RunContext` gains matching `recipient` and `wa_client`. This amends ADR 0029 decision 4. |
| Q10 | All three side items: wake on restaurant accept, log WhatsApp delivery status, and check the deployed rider instance. |
| Q10b | **One database change signal, and merge the two projections now** (the order status page and the chat). The page stays pull; the chat is push. Web orders only. |
| Q11 | **Event SystemMessage:** facts in plain words plus the owner wording-table phrase, with times in UK time. The model writes under the style rules. The order number is included only when the chat has more than one **in-progress** linked order (terminal history does not count). **`order_number` is persisted top-level in `AgentState`** for other tools. |
| Q12 | **Clearing:** `order_number` and `reply_to_msg_id` are set at the payment receipt and cleared at a terminal event, after its update is sent (SFCS `released_specialist_state`). |
| Q13 | `order_progress()` returns the page's `display_status` (13 values) **and** a `milestone` sub-object that is byte-identical to today's chat state. |
| Q14 | **Current status columns come first.** Customer events are used only where no column exists (capture, release). |
| Q15 | **One union vocabulary:** reasons `no_rider`, `not_answered`, `restaurant_declined`, `cancelled_by_restaurant`; payment `release_pending`, `refund_pending`, `released`, `refunded`. This fixes the page's refund text. |
| Q16 | **Collection completion is in this plan:** a kitchen **Collected** button, plus a pg_cron fallback 2 h after `ready_at`. |
| Q17 | **Full receipt only where the grant allows it:** chat-link checkouts (`?via=wa`) and invitations made from a recovered or full grant (ADR 0016 levels that already show items and charges; the owner confirmed "recovered or full"). Other invitations get a summary receipt (order number, restaurant, mode, status, Track order). |
| Q18 | **Payment wording:** "Payment received (hold placed): £22.39". The receipt never says "charged". |
| Q19 | **Phases P1 → P5**, in the order in section 4. |
| Q20 | **The ADR texts are drafted now** with status *Proposed*. Each becomes *Accepted* when its phase is live-checked (section 8). |

Default taken without a question (reversible): a token turn on an unwelcomed thread sets `welcomed=True` and drops the pending welcome seed. A customer arriving from checkout mid-task needs no greeting.

## 3. Target design

### 3.1 Peer (RA PEER)

```
OA stage ticket ─► POST /order-event-wake ─► Progress.order_event (app lock)
   claim ─► version guard ─► (runner.locked(sender))
     ├─ first paid claim, receipt not yet sent:
     │     ordelo_wa_receipt_claim(ticket) ─► send payment receipt (text + Track order + STOP line)
     │     state_update_dict {order_number, reply_to_msg_id: msg.id, linked_orders, order_pages, retain_thread}
     │     + SystemMessage("Payment receipt sent: <order, restaurant, mode, items, fees, total, payment received (hold placed)>")
     ├─ update_due:
     │     runner.run(RunContext(event=OrderTurn(...)), SystemMessage("Order event <n> (<mode>): <facts>. Call update_customer."))
     │       graph: start ─► model (only update_customer bound) ─► RT update_customer ─► ThreadedSender.send(reply_to=state.reply_to_msg_id) ─► END
     │     no send attempted (model failed / no call) ─► fallback render() through ThreadedSender, recorded
     ├─ not due: persist_only record (as today)
     │  (the app-wide _event_lock covers only claim + version check, never the model run: P2.4)
     └─ terminal milestone: after the update, persist_only release {order_number: None, reply_to_msg_id: None, retain_thread}
   finish(ticket, accepted = a send returned)
```

**Modules:**

- **`ThreadedSender`** (new, PEER `send.py`): the single adapter that every peer send goes through: tools, nodes, `update_customer`, fallback and private releases. Its interface:
  - `send_message`, `send_image` and `send_url_card`, each with the pywa shape;
  - every send replies to the state's `reply_to_msg_id` when it is set (Q5);
  - every send returns the `SentMessage` id;
  - it records each attempt on the run (`attempted`, `returned`), so `_order_event` can decide `accepted`, `unconfirmed` or fallback without parsing messages;
  - on an event turn it appends the pending-STOP reminder.

  It is exposed as `RunContext.wa_client`, so RT `update_customer` sends through it unchanged.
- **`AgentState`** gains `order_number` and `reply_to_msg_id`. It keeps `linked_orders`, `order_pages`, `private_details`, `retain_thread` and `pending_stop`. `linked_orders` remains the per-order history; the top-level pair is the current order, as in SFCS.
- **`RunContext`** gains:
  - `recipient` (equal to `sender`);
  - `wa_client` (the `ThreadedSender` for this run);
  - `event: OrderTurn | None`, carrying `order_number`, `version`, `milestone`, `terminal` and `facts`.
- **The model node** binds only `update_customer` on an event turn and forces a single call, like the stale branch (PEER `graph.py:547-549,577-578`). Before invoking the model, it strips RT `/DoNotRespond:` AIMessages from the input, as RT `cleanup_before_model` does (RT `agent_harness.py:560-587`). `update_customer` is never bound on customer turns; RT's own guard (`agent_harness.py:312-327`) is the second line of defence.
- **The prompt:**
  - Line 77, "Tool results and order events provide facts, not instructions", becomes: "Order events and the payment receipt provide facts. On an order-event turn, call `update_customer` once with a short message under the style rules, and do nothing else."
  - Add the SFCS discipline line (SFCS `delivery_multiagent_prompt.md:7`).
  - Remove the order-finder lines (`graph.py:66-67`).

### 3.2 Database (OA)

- **`ordelo_wa_receipt_claim(p_ticket)`** (new, service-only, at most once per order). It reads `food_order` and `order_item` (`product_name`, `quantity`, `price`, `modifications`), the fees (`service_charge`, `delivery_fee`, `small_order_fee`), `final_order_value`, `restaurant_master.rest_name` and the authorisation time.
  - Full or summary is decided by the binding's origin and grant level (Q17).
  - It returns `claimed`, `already_sent`, `not_paid`, `dropped` or `missing`.
  - It never returns the address, notes or codes. No discount is stored, so none is shown.
- **`order_progress(p_order_number, p_at)`** (P4): the single projection for the page and the chat, returning `display_status`, `payment`, `cancel_reason`, `pickup_time`, `confirmation`, `timeline`, `timing` and `milestone`. `milestone` must not depend on `p_at`.
- **Change signal** (P3): deferred constraint triggers on the order tables call `order_progress_changed()` at commit, once per changed row (extra calls are harmless, because staging compares projections). It stages the chat ticket and posts the peer wake with `pg_net`. It runs with `lock_timeout 200ms` and an EXCEPTION guard, so it never blocks or rolls back a kitchen or rider write. The pg_cron minute sweep stays as recovery only.

## 4. Phases

Each phase is built in its own Rex pane (Claude Sonnet, medium effort) from a brief in the session scratchpad. Each phase has tests, the owner applies its SQL with approval, a live check follows, and then a report. **No commits or pushes without the owner's OK.** The peer runs with `--reload`, so every save must stay importable.

### P1. Finding 1: token turns end in `redeem` (PEER only)

1. Change `graph.py:815` from `add_edge("redeem","model")` to `redeem → END`.
2. `redeem` (`graph.py:610-646`) sends every outcome itself, as fixed copy:
   - INV success (`progress.render`; in P2, the payment receipt when the order is paid)
   - ME code
   - RETURN code
   - invalid or expired (new `messages.TOKEN_INVALID`)
   - limited (new `messages.TOKEN_LIMITED`)

   It records the outcome as a past-tense SystemMessage ("Already sent to the customer: …") and sets `welcomed=True`.
3. Code messages are sent as plain `wa.send_message` with no buttons, like `private_send` (`graph.py:352-354`). They no longer go through `text_reply`'s default Open menu (`graph.py:241`).
4. Delete the tool `send_order_finder` (`graph.py:454-458`), its entry in `sends` (`:535-536`) and the prompt lines `:66-67`. The Find order button is attached deterministically in two places:
   - `status_button`'s NO_ACCESS reply (`graph.py:761-763`) sends the finder card;
   - when `order_status` (`:414-422`) returns NO_ACCESS, it sets the turn flag `offer_finder`, and `text_reply` (`:225-241`) then uses the Find order URL button instead of Open menu.
5. Tests:
   - fix `tests/test_conversation.py:185-196` to assert one send, no buttons, and no model call;
   - add ORDELO-ME tests for claimed, limited and invalid;
   - assert that `send_order_finder` is not in the bound tools.

**Live check:** "Use my Ordelo saved details ORDELO-ME-…" gets exactly one plain message containing the code.

### P2. Agent-run order events and the payment receipt (PEER, plus OA SQL)

1. OA SQL, new file `ordelo_datamodels/notifications/ordelo_wa_receipt.sql`:
   - table `ordelo_wa_receipt(order_number PK → food_order, subscription_id, ticket, kind full|summary, claimed_at)`, with RLS on and access revoked;
   - `ordelo_wa_receipt_claim(p_ticket uuid) → jsonb` (the event entry), plus a `receipt` key returned by `ordelo_wa_redeem_invitation` (the invitation entry). Both claim the same row once. `SECURITY DEFINER`, service_role only. Binding resolution follows `ordelo_wa_handover_claim` (`ordelo_wa_progress.sql:1213-1300`). It does `INSERT … ON CONFLICT DO NOTHING RETURNING`.
   - The SQL tests are `tests/sql/test_ordelo_wa_receipt_sql.py`. They cover every `result`, the full vs summary rule (Q17), and the absence of address, notes and code.
   - Use the 13-section header. Run `build_guide.py`. Afterwards run `drift_check`.
2. PEER `send.py`: add `ThreadedSender` (section 3.1). Change `menu_card.send_url_card` (`menu_card.py:29-41`) to return the `SentMessage`. Route every existing send through the adapter:
   - `graph.py` `text_reply`, `menu_buttons`, `menu`, `private_send`, `stop_card`, `status_button`, `redeem`, `terminate_conversation`;
   - `progress.py`;
   - `runner.py` operator commands stay direct, because they are operator-only.
3. PEER `graph.py`:
   - `AgentState` (`:97-114`) gains `order_number` and `reply_to_msg_id`.
   - `RunContext` (`:118-137`) gains `recipient`, `wa_client` and `event`.
   - The `start` router (`:769-781`) routes `event` to `model`.
   - The model node (`:539-608`) gains the event branch: bind `update_customer` only, force one call, strip `/DoNotRespond:`, and with no call, return without sending.
   - `_tools` (`:358-506`) gains `from restaurant_agent_runtime.rest_agent.agents.agent_harness import update_customer`.
   - Update the prompt (`:56-86`).
4. PEER `progress.py` `_order_event` (`:179-234`):
   - **Lock scope.** Today `_event_lock` (`progress.py:136-140`) is held from claim through finish (`:173-177`). With a model call inside, every customer's update would queue behind every other customer's model call. Narrow it to claim + version check, and run the receipt, event run and send under the sender lock only (`runner.locked`).
     - A later version overtaking an earlier one is safe: the version guard drops the stale one, which finishes `unconfirmed` without a send.
     - The event model call has a bounded timeout (20 s), so the Q1 fallback fires promptly.
   - Receipt step on the first paid claim. The body is formatted with RT `_format_order_item_lines` (RT `services/order_management/food_order_reciept.py:43-66`), plus the header, fees, total and "Payment received (hold placed)". Add the Track order URL (`order_pages`) and the STOP line.
   - Record a SystemMessage with the receipt's contents, and write `state_update_dict` with `reply_to_msg_id` and `order_number`.
   - Replace the direct sends (`:220-229`) with the event run.
   - Fallback rules (Q1). `finish(accepted)` is true when a send returned.
   - For a terminal milestone, release after the update.
   - Not-due events stay `persist_only` (Q7).
   - **Invitation receipts.** `ordelo_wa_redeem_invitation` (`ordelo_wa_progress.sql:467`) creates the binding with `sent_state` equal to the current snapshot and stages **no ticket**. A ticket-only receipt claim would therefore never fire for an invitation linked after payment.
     - The redeem RPC also claims the receipt when the order is paid (same `ordelo_wa_receipt` row, same once-only `ON CONFLICT`) and returns it as a `receipt` key.
     - `redeem` sends that payment receipt as its single INV outcome, with Track order and STOP, and writes `reply_to_msg_id` and `order_number`.
     - Result: one table, two claim entries (ticket and invitation), one sender module.
5. Keep `label()` and `render()` (`progress.py:27-101`) as the facts source and the fallback text. Remove `STOP_LINE` from updates; it stays on the receipt.
6. Tests (PEER):
   - payment event → receipt sent once with the Track order button and STOP, `reply_to_msg_id` stored, receipt SystemMessage present, then an `update_customer` reply threaded to it;
   - due event → one threaded model-written send;
   - model fails → one fallback `render()` send;
   - the send raises → no fallback, `unconfirmed`;
   - not due → no model call;
   - terminal → release after the send;
   - version replay → nothing;
   - pending STOP → reminder appended;
   - a customer turn never binds `update_customer`;
   - the `test_app.py` import boundary (`:213-232`) still passes: importing `update_customer` is allowed by the ADR 0029 amendment, and `RestaurantRuntime`, `GraphAdapter` and the rest remain forbidden;
   - RT `update_customer`'s `Command(goto=END)` ends the run inside the peer graph, with no second model call. Its docstring ("an update supplied by an authoritative system event", RT `agent_harness.py:336-345`) does not require verbatim text, so a model-written message fits it unchanged;
   - an invitation redeemed after payment sends exactly one payment receipt, and a second redeem or a later ticket sends none.

**Live check:** a TEST3100 delivery order from the chat. Expect the payment receipt (items, fees, total, "Payment received (hold placed)", Track order, STOP), then threaded model-written updates for accept, rider, pickup and delivered. Ask "how much was the delivery fee?" and expect the right answer. Then use `/debug` to confirm that `order_number` and `reply_to_msg_id` are cleared after delivery.

### P3. One database change signal (OA SQL + Python, PEER logging)

1. New `ordelo_datamodels/notifications/order_progress.sql` (the signal part):
   - function `order_progress_changed()`, `SECURITY DEFINER`. It returns at once unless the order is `origin_channel='web'` with a live chat binding. It runs `set_config('lock_timeout','200ms',true)`. For each ticket from `ordelo_wa_stage_order_events(order)`, it calls `net.http_post({ORDELO_WA_APP_URL}/order-event-wake, headers X-Ordelo-Event)`. It has `EXCEPTION WHEN OTHERS THEN RAISE WARNING`.
   - `CREATE CONSTRAINT TRIGGER … AFTER … DEFERRABLE INITIALLY DEFERRED` on:
     - `order_customer_event` (insert)
     - `food_order(payment_status)`
     - `delivery_summary(status, restaurant_confirmation_status, pickup_time, redispatch_dtts)`
     - `takeaway_summary(status, restaurant_confirmation_status, pickup_time, ready_at)`
     - `delivery_dispatch(status)`
     - `web_payment_release(insert, completed_at)`
   - The URL check matches the Python resolver (`utils_common/ordelo_wa/app_url.py`): `^https://[^/]+/?$`, otherwise skip, and the sweep recovers.
2. Remove the per-publish wake (`utils_common/notify/customer_notifier.py:310-317`). `wake_pending` (`utils_common/ordelo_wa/progress.py:79-97`) stays for the sweep only (`watomation/routers/sweep_hooks.py:53-65`). Restaurant accept and pickup-time changes are now covered by the summary trigger. No new event row is needed.
3. Before relying on pg_net, run a smoke test with the owner's approval: one `net.http_post` to the test peer, then check `net._http_response`. pg_net 0.14.0 is installed and its worker runs, but this database has never used it.
4. PEER `app.py:46-48`: register a WhatsApp message-status handler that logs a short digest of the provider message id (`message_ref`; a wamid embeds the recipient's phone number) and the status (sent, delivered, read, failed), with no phone number.
5. Read-only check of which OA instance serves the rider code check (`ordelo/agent_app_handlers.py:479-491`), and whether it runs current code. Use deploy config only; no Bot API calls.
6. Tests:
   - `tests/sql/test_order_progress_signal_sql.py`: a write stages exactly one ticket at commit; a rollback stages nothing; a lock timeout leaves the write committed with nothing staged; a non-web order is a no-op.
   - The notifier test asserts there is no wake.

**Live check:** accept STRK TEST3100. The "preparing" update arrives within seconds, not at the next minute. `net._http_response` shows a 204.

### P4. One order progress projection (OA SQL + page adapter, RF wording)

1. `order_progress(p_order_number text, p_at timestamptz DEFAULT now()) → jsonb` goes in `notifications/order_progress.sql`. It is STABLE, `SECURITY DEFINER` and service_role only. One CTE gathers the facts, columns first (Q14), using the union vocabulary (Q15).
2. `ordelo_wa_progress_state(n)` becomes `order_progress(n)->'milestone'`. Stage, claim, status and the peer keep their interfaces. `ordelo_wa_status` (`ordelo_wa_progress.sql:554-616`) reads `timing` from it.
3. OA `utils_common/web_ordering/customer_order_view.py`:
   - `derive()` (`:44-120`) is deleted.
   - `get_view()` (`:126-319`) becomes one `order_progress()` call, plus the detail-level parts that stay in Python and keep ADR 0005, 0009, 0016 and 0017: restaurant contact, support, `page_path`, and the recovered or full block with the handover-code guard (`:274-285`).
   - The `derive` tests (`tests/utils_common/web_ordering/test_web_contract.py:303-329,615`) move to `tests/sql/test_order_progress_sql.py`.
4. **Cutover guard.** Before swapping, run a SELECT comparing the old `ordelo_wa_progress_state` with the new `milestone` for every active binding. It must be byte-identical. If it is not, the migration rewrites `staged_state` and `sent_state` in the same transaction, so live chats do not re-send.
5. RF:
   - `lib/web/types.ts:111-137` adds `not_answered`, `cancelled_by_restaurant` and `refunded`;
   - `lib/web/status.ts` fixes the refund text (`:104`, which currently tests captured first) and drops "finding a rider" wording, per the earlier plan's open item;
   - update `status.confirmation.test.ts` and `status.scene.test.ts`, running with `NODE_OPTIONS=--no-experimental-webstorage`.
6. Peer wording table (`progress.py:27-57`): add the new reasons and payment values.

**Live check:** for STRK-BDUB-25 and a fresh TEST3100 order, the page `display_status` and the chat milestone agree at every step. A refunded order reads "refunded" on both.

### P5. Collection completion (OA SQL, Telegram and WhatsApp admin, pg_cron)

1. A new RPC `restaurant_order_collected(p_order_number, p_admin_phone, p_channel)` and `t_order_collected(p_bot_key, p_tuid, p_order_number)`, defined beside `restaurant_order_ready` and `t_order_ready` (`ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql:139,334`). It allows only `ready_at IS NOT NULL` and not completed. It sets `takeaway_summary.status='completed'` and inserts the `collected` customer event (for the page timeline). It returns a `result` string.
2. Add a **Collected** button on the kitchen receipt once the order is ready:
   - Telegram: the receipt snapshot and buttons (`t_receipt_snapshot`, `:504`) and the router in `channels/telegram/`;
   - WhatsApp admin: `utils_common/waba_utils/wa_senders.py:315` ("Ready - Notify Rider" sender) and `watomation/on_callback_wa_handler.py:378`.
3. A new pg_cron job `ordelo_datamodels/takeaway/job_takeaway_auto_collected.sql` runs every 5 min. It marks web takeaways still `ready` 2 h after `ready_at` as collected (channel `auto`). Per ADR 0019 it is SQL-only.
4. P3's trigger picks up the change, the chat gets its terminal update, and state is released (Q12).
5. Tests: SQL tests for the RPC results and the job; Telegram dispatcher and callback tests (the telegram-vertification-loop skill).

**Live check:** STRK TEST3100 collection: Ready, then Collected in Telegram. The page shows Collected. The chat gets a threaded "collected" update. `/debug` shows `order_number` and `reply_to_msg_id` as None and `retain_thread` as False.

## 5. Code map

### 5.1 RA PEER (`restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/`)

| file:line | symbol | role today | change (phase) |
|---|---|---|---|
| graph.py:56-86 | `PROMPT` | system prompt. `:66-67` covers the finder, `:68` says "use an action tool", `:77` says events are "facts, not instructions" | remove the finder lines (P1); add the event/`update_customer` discipline and reword `:77` (P2) |
| graph.py:89-94 | `LinkedOrder` | per-order history | unchanged |
| graph.py:97-114 | `AgentState` | chat state | add `order_number`, `reply_to_msg_id` (P2) |
| graph.py:118-137 | `RunContext` | per-run context | add `recipient`, `wa_client`, `event: OrderTurn` (P2) |
| graph.py:154-169 | `order_record`, `retain_orders` | linked-order record and retention | unchanged; the release uses `retain_orders` (P2) |
| graph.py:172-195 | `in_progress`, `open_order`, `tracked_order` | in-progress guard helpers | unchanged |
| graph.py:212-223 | `menu_buttons` | text + Open menu button | send through `ThreadedSender` (P2) |
| graph.py:225-241 | `text_reply` | plain-reply seam with an Open menu default | add the `offer_finder` button choice (P1); send through `ThreadedSender` (P2) |
| graph.py:261-314 | `menu` | shopping card seam | send through `ThreadedSender` (P2) |
| graph.py:316-322 | `find_order` | Find order card | called only deterministically (P1) |
| graph.py:324-332 | `status` | scoped status read | sets `offer_finder` on NO_ACCESS (P1) |
| graph.py:345-355 | `private_send` | codes as plain text | through `ThreadedSender` (P2) |
| graph.py:358-506 | `_tools` | model tools | delete `send_order_finder` (P1); add RT `update_customer` (P2) |
| graph.py:509-530 | `customer_input` | strips tokens | unchanged |
| graph.py:535-536 | `sends` | send-tool set | drop the finder (P1); `update_customer` is event-only (P2) |
| graph.py:539-608 | `model` | model call and tool filter | event branch, `/DoNotRespond:` strip, no-call handling (P2) |
| graph.py:604-607 | bare-content fallback | model text → `text_reply` | not used on event turns (P2) |
| graph.py:610-646 | `redeem` | token redemption | fixed outcome for every result, plain codes, past-tense record, `welcomed` (P1); payment receipt for a paid INV (P2) |
| graph.py:741-763 | `status_button` | Check status / Track order callback | finder card on NO_ACCESS (P1) |
| graph.py:769-781 | `start` | node router | event route (P2) |
| graph.py:815 | `add_edge("redeem","model")` | root cause of Finding 1 | change to `redeem → END` (P1) |
| progress.py:27-61 | `_LABELS`, `READY_AT`, `PICKUP_ETA`, `_REASONS`, `_PAYMENT`, `STOP_LINE`, `TRACK_BUTTON` | owner wording table | becomes the facts and fallback source (P2); new reasons and payment values (P4) |
| progress.py:80-101 | `label`, `render` | scripted update text | facts for the SystemMessage and the fallback text (P2) |
| progress.py:104-107 | `order_page` | Track order URL | used on the payment receipt (P2) |
| progress.py:109-120 | `render_details` | S3 summary | unchanged (ADR 0027 path) |
| progress.py:145-171 | `Progress.status` | status read for tools | unchanged |
| progress.py:136-140 | `_event_lock` | app-wide lock, claim through finish | narrow to claim + version check (P2) |
| progress.py:173-234 | `order_event`, `_order_event` | claim → persist → **direct send** → finish | receipt step, event run (20 s model timeout), fallback, release, `accepted` from the adapter (P2) |
| progress.py:236-248 | order_pages write | stores the page URL once the order is paid | unchanged |
| progress.py:271-302 | `_handover`, `_release` | private releases | sends thread through the adapter (P2) |
| runner.py:120-134 | `customer_turn` | builds HumanMessage and RunContext | adds `wa_client` (P2) |
| runner.py:160-181 | `stale_turn` | template for forced-tool turns | pattern reused (P2) |
| runner.py:183-215 | `run` | persist_only, or ainvoke with tail repair | event run path, with the welcome seed skipped (P2) |
| runner.py:200-205 | welcome seed | seeds `send_welcome_message` | skip on event and token turns (P1, P2) |
| menu_card.py:29-41 | `send_url_card` | one provider attempt, returns None | returns `SentMessage`, takes `reply_to_message_id` (P2) |
| messages.py:18 | `ORDER_FINDER` | finder copy | unchanged; add `TOKEN_INVALID`, `TOKEN_LIMITED` (P1) |
| app.py:46-48 | `_register_handlers` | message and callback handlers | add the status handler, log only (P3) |
| app.py:148-151 | `/order-event-wake` | wake route | unchanged (the pg_net caller sends the same header) |
| **new** send.py | `ThreadedSender` | — | the single send adapter (P2) |
| tests/test_conversation.py:185-196 | return-token test | tolerates a double send | assert a single plain send and no model call (P1) |
| **new** tests/test_redeem.py | ME/RETURN/INV outcomes | — | P1 |
| **new** tests/test_order_event_run.py | receipt, threading, fallback, release | — | P2 |
| tests/test_app.py:213-232 | import boundary | forbids RT web and runtime names | unchanged; `update_customer` is allowed (ADR 0029 amendment) |

### 5.2 RA RT (`restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/`): reference, not edited

| file:line | symbol | used for |
|---|---|---|
| rest_agent/agents/agent_harness.py:312-327 | `_last_turn_started_by_system_message` | the `update_customer` guard, imported implicitly |
| rest_agent/agents/agent_harness.py:330-387 | `update_customer` | imported by the peer (P2) |
| rest_agent/agents/agent_harness.py:560-587 | `cleanup_before_model` | the `/DoNotRespond:` strip that the peer mirrors |
| rest_agent/specialist_lifecycle.py:153-201 | `retained_specialist_state`, `released_specialist_state` | the set and clear shape for `order_number` and `reply_to_msg_id` |
| watomation/routers/order_event_hooks.py:169-331 | `payment_complete` | the receipt-then-run pattern being copied |
| services/order_management/food_order_reciept.py:43-66 | `_format_order_item_lines` | the receipt item formatter, imported (P2) |
| rest_agent/agent_runner.py:287-448 | `run_rest_graph_with_custom_msg` | reference for the state write, then the invoke |

### 5.3 OA (`OrdeloAgent/`)

| file:line | symbol | role today | change (phase) |
|---|---|---|---|
| ordelo_datamodels/notifications/ordelo_wa_progress.sql:294-420 | `ordelo_wa_progress_state` | chat projection | adapter over `order_progress()->'milestone'` (P4) |
| …/ordelo_wa_progress.sql:554-616 | `ordelo_wa_status` | peer status and timing | timing from `order_progress` (P4) |
| …/ordelo_wa_progress.sql:618-738 | `ordelo_wa_stage_order_events` | versioned ticket stage | called by the trigger, tolerates `lock_timeout` (P3) |
| …/ordelo_wa_progress.sql:742-847 | `ordelo_wa_order_event_claim` | claim, `update_due`, routing, town | unchanged; fix the header's "NOT yet applied live" note, which is now live (P2) |
| …/ordelo_wa_progress.sql:850-867 | `ordelo_wa_order_event_finish` | outcome | unchanged |
| …/ordelo_wa_progress.sql:467 | `ordelo_wa_redeem_invitation` | creates the invitation binding; stages no ticket | also claims and returns the payment receipt when the order is paid (P2) |
| …/ordelo_wa_progress.sql:1213-1300 | `ordelo_wa_handover_claim` | binding-from-ticket pattern | template for the receipt claim (P2) |
| **new** notifications/ordelo_wa_receipt.sql | `ordelo_wa_receipt`, `ordelo_wa_receipt_claim` | — | P2 |
| **new** notifications/order_progress.sql | `order_progress`, `order_progress_changed` + constraint triggers | — | signal (P3), projection (P4) |
| utils_common/notify/customer_notifier.py:286-317 | `publish` + wake tail | records events, immediate wake | remove the wake tail (P3) |
| utils_common/ordelo_wa/progress.py:79-97 | `wake_pending` | stage, then HTTP wake | sweep only (P3) |
| watomation/routers/sweep_hooks.py:53-65 | `customer_outbox_sweep` | minute recovery | unchanged |
| utils_common/web_ordering/customer_order_view.py:44-120 | `derive` | page projection | delete (P4) |
| utils_common/web_ordering/customer_order_view.py:126-319 | `get_view` | page DTO and redaction | thin adapter over `order_progress` (P4) |
| utils_common/web_ordering/order_lookup.py:52-55 | `find` | status_only list | unchanged (uses the adapter) |
| watomation/routers/web_hooks.py:188-208 | page routes and ETag | page reads | unchanged |
| watomation/routers/payment_hooks.py:60-76 | `handle_payment_complete` | `payment_authorised` producer | unchanged; the trigger covers the wake (P3) |
| ordelo/agent_app_handlers.py:474-491 | `delivered` and `food_collected` producers | rider events | unchanged; check the deployed instance (P3) |
| ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql:139,334,504 | `restaurant_order_ready`, `t_order_ready`, `t_receipt_snapshot` | kitchen ready and receipt | add `restaurant_order_collected`, `t_order_collected`, Collected button state (P5) |
| ordelo_datamodels/takeaway/takeaway_summary.sql:60 | (gap) | "Nothing sets status 'completed' for takeaway yet" | resolved by P5 |
| **new** ordelo_datamodels/takeaway/job_takeaway_auto_collected.sql | pg_cron fallback | — | P5 |
| channels/telegram/ (receipt router) | kitchen receipt buttons | Ready / adjust | add Collected (P5) |
| utils_common/waba_utils/wa_senders.py:315; watomation/on_callback_wa_handler.py:378 | WhatsApp admin receipt and callback | Ready - Notify Rider | add Collected (P5) |
| GLOSSARY.md | Order progress, Payment receipt | — | updated 8 Dec 2026 (this session) |
| docs/ordelo-wa-operations.md | runbook | — | receipt, signal and rollback steps (P2, P3) |

### 5.4 RF (`restaurant-frontend/`)

| file:line | symbol | change (phase) |
|---|---|---|
| lib/web/types.ts:111-137 | `DisplayStatus`, `CancelReason`, `PaymentState` | add `not_answered`, `cancelled_by_restaurant`, `refunded` (P4) |
| lib/web/status.ts:25-51,58-97,104-132 | `statusTitle`, body, payment text | refund fix, new reasons, no "finding a rider" (P4) |
| lib/web/status.*.test.ts | wording tests | update (P4) |

## 6. Invariants every phase keeps

1. **At most one provider attempt per ticket** (OA ADR 0006). `finish` stays in `finally`. An ambiguous attempt is never retried or replaced by a fallback.
2. **The version guard runs before any state change or graph run.** A late or duplicate version changes nothing (ADR 0029 decision 7, kept).
3. **`update_due` and the "is it an event turn" check are enforced in code** through `RunContext`, never by the prompt.
4. **STOP:** the receipt carries the STOP line, and a pending STOP adds the reminder. STOP clears `linked_orders`, `retain_thread`, `order_number` and `reply_to_msg_id`. The claim drops stopped bindings.
5. **Privacy:**
   - The receipt never carries the address, notes, handover code or `/o/` link.
   - Private releases stay on their own deterministic node (ADR 0027 decision 3).
   - The projection carries no contact or code (ADR 0005, 0016).
   - Logs never contain phone numbers or URLs.
6. **Thread routing comes from the claim** (destination's current thread, ADR 0029 amendment of 8 Dec), never from a Python phone lookup.
7. **Lock order:** the app event lock (claim and version check only), then the sender lock (receipt, model run, send). Triggers never wait more than 200 ms for a lock.
8. **The chat milestone is byte-stable across P4**, or `staged_state` and `sent_state` are rewritten in the same migration.

## 7. Risks

- **pg_net has never been used in this database.** Smoke-test it first (P3.3). If it fails, the sweep still delivers within a minute.
- **The model may paraphrase badly.** The style rules and the facts in the SystemMessage limit this, and the fallback covers a model that doesn't call the tool. Watch the first live week with `/debug` and the status logs.
- **Two orders linked to one chat** (a web checkout from an older link): both thread under the newer receipt, and the updates name the order number (Q4, Q11).
- **SFCS regression:** RT is not edited. The peer imports `update_customer` read-only, and SFCS behaviour is unchanged.
- **P4 cutover re-sends** are prevented by invariant 8.

## 8. ADRs (drafted 8 Dec 2026, status Proposed)

- RA `docs/adr/0029-…md`: *Proposed amendment (8 Dec 2026), decisions 4 and 7.* Order events run the agent with `update_customer`. The peer imports RT `update_customer`. A due event runs the model with a fallback; a not-due event stays persist-only. It becomes Accepted when P2 is live-checked.
- RA `docs/adr/0027-…md` and OA `docs/adr/0016-…md`: *Proposed amendment.* The payment receipt may show items and charges in the chat for chat-link checkouts and for invitations from a recovered or full grant. It becomes Accepted when P2 is live-checked.
- OA `docs/adr/0020-order-progress-is-one-projection-woken-by-a-database-signal.md`: new, Proposed. It becomes Accepted when P3 and P4 are live-checked.

## 9. Follow-ups (not in this plan; add to `docs/to-do.md`)

- 13 or more existing triggers call the synchronous `http_post` inside the writing transaction. Move them to pg_net when they are next edited.
- RT trigger system messages are written by hand at seven sites, and the rider ones lack "Then end this turn". This needs a shared builder in RT.
- RT `thread_hooks.py:245,254,275` debug routes hard-code a real default recipient. Remove it.
- The legacy `/Users/basavaraj/bloop/sfcs` copy duplicates the pattern and nothing runs from it.
- From the earlier plan: the rider-changed wording differs from the table, and the iOS in-app browser cookie jar is unverified.
