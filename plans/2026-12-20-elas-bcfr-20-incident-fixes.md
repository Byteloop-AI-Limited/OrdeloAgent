# ELAS-BCFR-20 incident: fix plan (20 Dec 2026)

Status: superseded on 21 Dec 2026 by restaurant-agents `plans/elas-move-and-delivery-support.md`, which has the owner's
decisions. Kept for the incident evidence.

## What happened

A live ELAS (Elai, Salisbury) WhatsApp delivery order. The customer paid £23.28, the rider reached the flat late
and could not find it, and the customer refused cold food. They then asked for a refund and got no help.

| # | Fault | Where | Evidence |
|---|---|---|---|
| 1 | The rider sent the correct restaurant code five times. The model never called `verify_restaurant_confirmation_code` until the rider said the restaurant had confirmed it, so pickup was recorded about 19 minutes late | OrdeloAgent rider agent | Thread `ORDELO-dispatch-1691`. In a replay with no tools executed, the model called the check 0 of 15 times on the real history. `agent_node` leaves ordinary messages to the model (`ordelo/agents/rider_agent.py:1504-1523`) |
| 2 | The rider's typed "Yes" was treated as a cancel request, so cancel buttons were sent while the rider was at the restaurant | OrdeloAgent rider prompt | `rider_agent_prompt.md:25` ("whenever the rider wants to cancel ... stop or close the job") |
| 3 | The customer's floor and entry instructions were answered with "We have noted" but never reached the rider | elai / restaurant-agents runtime | The delivery agent has no tool for this (`elai/rest_agent/agents/delivery.py:783-798`) |
| 4 | The refund request was a dead end: `transfer_to_triage` was blocked 4 times, the agent promised to escalate without having any tool for it, and no support case or alert was raised | elai / runtime | `elai/rest_agent/agents/agent_harness.py:324-340, 438-451`; runtime `agent_harness.py:396, 415-459` |
| 5 | After the customer refused the food, the dispatch stayed `pickedup`, the summary stayed `assigned` and the rider thread stayed open. Delivery reminders kept firing (the last one about 46 minutes past pickup). There is no "failed / refused delivery" transition | OrdeloAgent | `ordelo/job_exit.py:19-26, 58-69` (REFUSE only alerts); `job_rider_pickup_alerts.sql:223-291` |
| 6 | The payment is captured when the rider accepts the job (`delivery_hooks.py:602-606`). For WhatsApp orders nothing records the result: `food_order.payment_status` still says `requires_capture` and no `payment_event` row is written. There is no refund path: `cancel_payment` only releases an authorisation, and payment-service `CancelPayment` does not refund (`payment.go:212`) | OrdeloAgent, payment-service | `delivery_hooks.py:217-257`; `docs/to-do.md` "Post-delivery refund has no evidence source" |
| 7 | Address confirmation loop: the customer got 4 confirmation prompts | elai / runtime | See below |
| 8 | The confirmation card never shows the building name: it reads `building`, but the stored address uses `building_name`. The minimum-order step also overwrites the address without `building_name` | elai / runtime | `elai/rest_agent/agent_wa_senders.py:276`; runtime `agent_wa_senders.py:211`; runtime `delivery.py:266-352` |
| 9 | `GET /healthz` returns 404 on elai | elai | elai has no `/healthz` route (only `/details`); the runtime has one (`web/app_factory.py:310`) |

### The address loop (fault 7)

1. The customer submitted the address form. The hook queued a run that sent the Yes/No confirmation card
   (`elai/watomation/routers/order_event_hooks.py:230-250`).
2. The form's success page shows a **Take Me To Whatsapp** button
   (`restaurant-frontend/app/address-update/page.tsx:132`). It opens the short link `wa.me/message/ZKY7RBA5RLWRO1`
   (`restaurant-frontend/config/whatsapp.ts:6`), whose prefilled text is set in Meta, not in our code. It is very
   likely "I have updated the address": the identical text arrived after both submissions. This still needs checking in
   the WhatsApp Business short-link settings.
3. The model treated that text as confirmation and called `calculate_min_order_value`. That step only states the
   requirement in its docstring and never checks `is_delivery_address_confirmed`.
4. `send_restaurant_menu_tool` does check the flag, so it refused, and the card was sent again.

SFCS and BNAT use the same short-link pattern (`whatsapp.ts:11, 16`), and the payment link works the same way
("I have made the payment").

## Phase 0: this order (owner, operational, today)

1. Check `pi_3UoorI6e6G5Xg3P51iyA4ndZ` in the live Stripe dashboard. If captured, refund it. If only authorised,
   cancel it. The restaurant cannot do this: the money sits with Ordelo's Stripe account.
2. Contact the rider and close the job. No audited "refused" transition exists (fault 5), so **DECISION**: either
   leave it open for the fix in A3, or close it by hand through `database-operations`, with your approval, recording the
   reason.
3. Reply to the customer in the ELAS chat, which is still open, saying what happened to their money.

## Phase 1: small, urgent, low-risk fixes

### A1. Check confirmation codes in code, not by the model (OrdeloAgent)
Already in `docs/to-do.md` ("ELAS delivery ELAS-BCFR-20").
- `agent_node` (`rider_agent.py`, after the cancel-tap and cancel-request handling, before `rider_agent.invoke`):
  a `HumanMessage` whose trimmed text is exactly 1-3 digits triggers a forced tool call. It routes on state, with no
  database call (`agent_node` is synchronous): `is_restaurant_confirmation_code_verified` false forces
  `verify_restaurant_confirmation_code`, and true forces `verify_customer_confirmation_code`. Both tools re-check the
  database themselves.
- Coverage: the rider sent the code five times, four of them as a bare `60`. The fifth was the sentence "Restaurant
  code 60 but not working", which this rule does not catch; the model still handles such sentences. A later step could
  also take a lone 2-digit number out of a short sentence.
- Keep the 77/44 bypass behaviour unchanged until the separate to-do on it is decided. Removing the model's choice makes
  the attempt limit in that to-do more pressing.
- Tests in `tests/ordelo/agents/test_rider_agent.py`:
  - a digit message in both phases, with pickup reminders and a `/dontRespond` turn in the history;
  - a message that is not a code ("60 mins late");
  - a status lookup failure;
  - cancel taps still taking precedence.
  - The same tests must pass for Telegram and WhatsApp.

### A2. Typed "Yes" is not a cancel (OrdeloAgent prompt)
Checked: the rider's "Yes" was typed text with no button flags, and the model chose the cancel tool itself
(tool call id `call_…`, not a forced `confirm_…` call).
- `rider_agent_prompt.md`: call `request_cancel_confirmation` only when the rider's own words ask to cancel, stop or
  give up. A bare "yes"/"ok" after the agent's question is not one, so ask what they need. Never invite a vague "let me
  know" that a "yes" could answer.
- Extend `tests/ordelo/agents/test_rider_agent_prompt.py`.

### B1. Minimum order needs a confirmed address (restaurant-agents runtime + elai hotfix)
- Callers checked in elai: only the model calls it, either on its own or after the Yes callback's system message
  (`on_callback_handler.py:55`, which sets the flag first). No code path needs to call it unconfirmed. Repeat the check
  in the runtime before changing it.
- At the top of `calculate_min_order_value`: if `is_delivery_address_confirmed is not True`, return a ToolMessage
  ("Address not confirmed. Wait for the customer's Yes on the confirmation card; do not recalculate.") with no
  database read and no state write.
- Runtime: `packages/restaurant-agent-runtime/.../rest_agent/agents/delivery.py:266`. elai: `rest_agent/agents/delivery.py:278`.
- Tests:
  - unconfirmed: no service or database call, and the state is unchanged;
  - confirmed: the minimum order is calculated as now.

### B2. Show the building name on the confirmation card
- `confirm_delivery_address_wa`: `address.get("building_name") or address.get("building", "")`. Add `building_name` to
  the `customer_master` select in `calculate_min_order_value`, so the overwrite keeps it.
- Runtime `agent_wa_senders.py:211` and `delivery.py`. elai `agent_wa_senders.py:276` and `delivery.py:297-311`.
- Tests: the card shows the building with either key, and the address still has `building_name` after the minimum-order
  step.

### B3. Only the Yes button confirms an address
- Delivery prompt (runtime `apps/elas/.../delivery_multiagent_prompt.md`, and elai
  `prompts/delivery_multiagent_prompt.md:50-64`): the address is confirmed only by the Yes button. A message like "I have
  updated the address" means the card is on its way or already shown, so the agent replies briefly and does not
  recalculate.
- **DECISION:** also change the short-link prefilled texts in Meta (ELAS, SFCS and BNAT) to something neutral, or drop
  the link's prefilled text. B1 alone stops the loop, so this is optional.

### A5. Record the capture result for WhatsApp orders (OrdeloAgent)
- `capture_delivery_payment` writes a `payment_event` (`capture_requested`, then `capture_succeeded` or
  `capture_failed`, kinds already allowed in `payment_event.sql`). It also updates `food_order.payment_status` for every
  channel, not only web. This should go through an RPC in `ordelo_datamodels/payment/` following the RPC pattern, not
  separate REST writes.
- Prerequisite: these read `requires_capture` and must be checked for what they do when a WhatsApp order moves past it:
  - `job_payment_init_reconciler.sql:71` selects `requires_capture` rows;
  - `takeaway_hooks.py:469` allows capture only from `requires_capture`;
  - `order_progress.sql` derives the payment state shown to customers.
  Decide each one's expected behaviour first.
- Tests: success and failure for a WhatsApp order and a web order; the web customer notifier is unchanged.

### B6. Health check
- Check the App Runner health-check path for `elas-agg`. If it is `/healthz`, add the route to elai or point the probe at
  a route that exists. The runtime and `apps/elas/fly.toml` already use `/healthz`.

## Phase 2: missing capabilities (one design each, cross-repo)

### B4. Escalation while a delivery is in progress (restaurant-agents runtime, OrdeloAgent backend)
- Do not lift the `retain_thread` block. Add a support tool to the retained delivery specialist, modelled on
  `apps/ordelo_agg` `escalate_to_overwatch` (`graph.py:939-950`, `support_tools.py:40-64`). It is backed by
  `ordelo_wa_support_raise`, the ticketed Overwatch alert (`ordelo_wa_support_case.sql`,
  `customer_support_hooks.py:65-77`).
- Categories: cancel request, refund request, late/cold food, rider can't find address, other.
- Prompt: the agent says only what the tool returned ("I've passed this to our support team"), never "cancelled" or
  "refunded", and never "I will escalate" without the tool.
- The runtime holds the tool contract and the wiring through `extra_tools`. Each app holds the adapter and the prompt.
- **Check first:** the RPC authorises by ORDELO_WA sender and subscription. Confirm whether ELAS/SFCS/BNAT orders and
  senders satisfy it, or whether a restaurant-agent variant keyed on `food_order.thread_id` is needed.
- Tests:
  - the tool is available with `retain_thread=True`;
  - duplicate requests are de-duplicated;
  - no access and errors are worded truthfully;
  - no reply claims an action was completed.

### B5. Customer delivery notes reach the rider (runtime and OrdeloAgent)
- Port `update_delivery_instructions` from `apps/ordelo_agg` (`support_tools.py:71-88`). It saves through
  `rider_instruction_save`, then the ticketed `/customer-support/rider-instructions` hook, then the rider tool
  `send_updated_delivery_instructions`, which already exists.
- The same authorisation check as B4 applies.
- The prompt says "passed to your rider" only when the save succeeded.
- Tests: an order that has been saved, a late or finished order, a hook failure, and no false "sent" claim.

### A3. A "refused / failed delivery" terminal state (OrdeloAgent)
- One audited RPC, for example `dispatch_fail_after_pickup(p_dispatch_id, p_reason, p_actor)`, triggered by operations.
  A button on the "rider tried to cancel AFTER pickup" Overwatch alert fits here. It never runs on the rider's say-so.
- It sets a terminal status on the dispatch and summary (**DECISION:** the status name, for example `failed`), removes
  the in-flight row, cancels pending `rider_offer_alert` / pickup-alert rows, closes the rider thread and notifies the
  customer thread.
- It must not reuse `dispatch_cancel_before_pickup`.
- SQL in `ordelo_datamodels/delivery/` with the 13-section header. Add a Python wrapper, fake-RPC tests, a SQL test in
  `tests/sql/`, and run `drift_check.py`.
- Tests: no reminder after failure, both threads in the right state, the alert still works if the notification fails.

### A6. Refunds (payment-service, OrdeloAgent)
- An idempotent refund operation in payment-service (Stripe Refund on the PaymentIntent). It is called by OrdeloAgent
  only after the A3 terminal state is recorded or an operator authorises it, and it writes
  `payment_event refund_succeeded` (an existing kind).
- **DECISION:** who may authorise a refund, and whether it is full or partial.
- **DECISION:** keep capture at rider acceptance, or move it to pickup or completion. Capture at acceptance is why a
  refused delivery needs a refund rather than a release. No ADR records that choice for deliveries; ADR 0002 covers
  takeaway only.

## Rollout

| Item | Repo | Ships to |
|---|---|---|
| A1, A2, A5 | OrdeloAgent | rider-agent.ordelo.app (deployed-code gate first) |
| B1, B2, B3 | restaurant-agents runtime **and** elai | runtime: SFCS, BNAT, ELAS on Fly at cutover. elai: hotfix to App Runner `elas-agg` while it is still live |
| B6 | elai | App Runner |
| B4, B5 | restaurant-agents runtime + apps, OrdeloAgent SQL/hooks | the restaurant-agents apps only, so ELAS gets them at the Fly cutover |
| A3, A6 | OrdeloAgent, payment-service | after the decisions above |

**DECISION:** hotfix elai for B1-B3, or bring the ELAS cutover to `restaurant-agents/apps/elas` forward and fix only
the runtime. The recommendation is to hotfix elai for B1/B2. They are a few lines each, and ELAS is live with real
customers.

## Open questions

1. The exact prefilled text of the ELAS short links (Meta settings), to confirm fault 7's trigger.
2. Was the payment captured? (Phase 0, step 1.)
3. Do ELAS/SFCS/BNAT orders pass the ORDELO_WA support and instruction RPC authorisation checks (B4, B5)?
4. Which complaints should open a support case: every complaint, or only the listed categories (as `ordelo_agg` does)?

## How this was investigated

Thread reads (`thread_messages.py`), the `order-details` report, a model replay with no tools executed, the elai
production log for this order, and three read-only research workers (Pi, `openai-codex/gpt-6-luna`, thinking high)
covering the address flow, support and delivery notes, and rider codes and payment. Their reports were spot-checked
against the code.
