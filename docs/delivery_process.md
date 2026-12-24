# Ordelo Delivery Process

> Current test-order policy: new orders use Stripe test only with an exact `TEST3100` item. Test delivery offers go only to eligible overwatch riders. See [test-orders.md](test-orders.md) for the fixed payment environment and deployment cutover.

**Version:** 3.2
**Last Updated:** 2026-08-18

This document provides a comprehensive reference for the Ordelo delivery workflow, covering the complete journey from order creation through delivery completion, including all database triggers, scheduled jobs, and webhook integrations.

---

## Table of Contents

1. [High-Level Overview](#high-level-overview)
2. [Database Tables](#database-tables)
3. [Workflow Phases](#workflow-phases)
   - [Phase 1: Order Creation](#phase-1-order-creation-init_delivery)
   - [Phase 2: Restaurant Confirmation](#phase-2-restaurant-confirmation)
   - [Phase 3: Dispatch Creation](#phase-3-dispatch-creation-process_delivery--job_create_dispatch)
   - [Phase 4: Rider Assignment](#phase-4-rider-assignment-job_assign_dispatch)
   - [Phase 5: Delivery Execution](#phase-5-delivery-execution-inflight)
   - [Phase 6: Completion](#phase-6-completion-dispatch_complete_func)
4. [Triggers and Webhooks](#triggers-and-webhooks)
5. [Scheduled Jobs (pg_cron)](#scheduled-jobs-pg_cron)
6. [Status Transitions](#status-transitions)
7. [Configuration Keys](#configuration-keys)
8. [Workflow Diagram](#workflow-diagram)
9. [SQL Files Reference](#sql-files-reference)

---

## High-Level Overview

The Ordelo delivery workflow orchestrates food delivery from order placement to completion using:

- **PostgreSQL Functions & Triggers**: Core business logic executed at the database level
- **pg_cron Scheduled Jobs**: Periodic tasks for dispatch creation, assignment, and timeout handling
- **FastAPI Webhooks**: HTTP endpoints called by database triggers for complex operations
- **WhatsApp Integration**: Rider and restaurant notifications via WhatsApp Business API (see [Embedded Signup Guide](../utils_common/waba_es/embedded_signup_guide.md) for WABA onboarding)
- **LangGraph Agent**: AI-powered rider assistance during delivery execution

### Key Phases

```
Order Created → Restaurant Confirms → Dispatch to Riders → Rider Accepts → 
Rider Assigned → Delivery Inflight → Delivery Completed
```

Restaurants with `restaurant_master.auto_accept=true` bypass the restaurant
confirmation phase: initialization resolves the configured pickup time, records
`configured_auto`, and enters dispatch as `unassigned`. Their no-rider admin
notification is suppressed; rider-assigned and later operational notifications
remain enabled.

---

## Database Tables

| Table | Purpose |
|-------|---------|
| `delivery_summary` | Master record for each order with restaurant/customer details, status, and confirmation codes |
| `delivery_detail` | Per-vehicle-type delivery attempt records |
| `delivery_dispatch` | Individual dispatch offers sent to riders |
| `delivery_inflight` | Active deliveries currently being executed |
| `rider_location` | Live GPS tracking data from riders |
| `rider_location_event` | Zone transition events (approaching restaurant/customer) |

### delivery_summary Status Values

| Status | Description |
|--------|-------------|
| `restaurant_unconfirmed` | Waiting for restaurant to confirm order |
| `unassigned` | Ready for rider dispatch |
| `assigned` | Rider has been assigned |
| `timedout` | All dispatch attempts failed |
| `completed` | Delivery successfully completed |
| `failed` | Failed Delivery: ended after pickup without reaching the customer, recorded by operations |

### restaurant_confirmation_status Values

| Status | Description |
|--------|-------------|
| `restaurant_unconfirmed` | Initial state, awaiting restaurant response |
| `restaurant_accept` | Restaurant accepted, awaiting pickup time selection |
| `restaurant_decline` | Restaurant declined the order |
| `restaurant_timedout` | No response within timeout period |
| `auto_accept` | System auto-accepted after timeout |
| `auto_decline` | Nobody answered in time and the restaurant's `{REF}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION` is `decline`: set together with `status='declined'` by `process_restaurant_confirmation()` |
| `restaurant_pickuptime_adjusted` | Admin adjusted pickup time on an already-inflight delivery; triggers rider notification via agent |

### delivery_detail Status Values

| Status | Description |
|--------|-------------|
| `unassigned` | Awaiting rider dispatch |
| `vehicle_type_timedout` | Current vehicle type exhausted, trying next |
| `assigned` | Rider assigned to this delivery |
| `completed` | Delivery completed |
| `failed` | Failed Delivery |

### delivery_dispatch Status Values

| Status | Description |
|--------|-------------|
| `unassigned` | Dispatch sent, awaiting rider response |
| `accepted` | Rider accepted the job |
| `declined` | Rider declined the job |
| `timedout` | No response within 30 seconds |
| `missed` | Job was taken by another rider |
| `assigned` | Rider is assigned and active |
| `pickedup` | Food pickup confirmed (restaurant code verified) |
| `completed` | Delivery completed |
| `failed` | Failed Delivery |

---

## Workflow Phases

### Phase 1: Order Creation (`init_delivery`)

**File:** `ordelo_datamodels/delivery/init_delivery.sql`

**Invocation:** Called by external payment service after successful payment

**Function:** `init_delivery(p_cust_id VARCHAR, p_order_number VARCHAR)`

**Purpose:**
- Creates `delivery_summary` record with restaurant and customer details
- Generates confirmation codes for restaurant and customer verification
- Sets initial status to `restaurant_unconfirmed`

**Dependencies:**
- Reads: `customer_master`, `restaurant_master`, `ordelo_config`
- Writes: `delivery_summary`

**Side Effects:**
- Triggers `trigger_restaurant_updates` → `restaurant_updates_whook()` → POST `/delivery-hooks/restaurant-confirmation-request`

---

### Phase 2: Restaurant Confirmation

Delivery kitchens hold after pickup time is set: “Don't start cooking yet — we're finding a rider. Start when the kitchen receipt arrives.” This includes configured auto-accept; takeaway never holds.

This phase ensures restaurants confirm orders and provide estimated prep time before riders are dispatched.

#### 2a. Confirmation Request Trigger

**File:** `ordelo_datamodels/delivery/delivery_summary.sql`

**Trigger:** `trigger_restaurant_updates`
```sql
AFTER INSERT OR UPDATE OF restaurant_confirmation_status ON delivery_summary
WHEN (NEW.restaurant_confirmation_status IN ('restaurant_unconfirmed', 'restaurant_accept', 'restaurant_decline', 'restaurant_timedout', 'auto_decline', 'restaurant_pickuptime_adjusted'))
```

**Function:** `restaurant_updates_whook()`

**Webhook:** POST `/delivery-hooks/restaurant-confirmation-request`

**Payload:**
```json
{
  "trigger_reason": "restaurant_unconfirmed|restaurant_accept|restaurant_decline|restaurant_timedout|auto_decline|restaurant_pickuptime_adjusted",
  "delivery_summary": { ... },
  "restaurant_master": { ... },
  "food_order": { ... },
  "order_items": [ ... ]
}
```

#### 2b. Webhook Handler

**File:** `watomation/routers/delivery_hooks.py`

**Endpoint:** `POST /delivery-hooks/restaurant-confirmation-request`

**Handlers by trigger_reason:**

| Trigger Reason | Handler | Action |
|----------------|---------|--------|
| `restaurant_unconfirmed` | `_handle_restaurant_unconfirmed()` | Sends Accept/Decline buttons to restaurant admins |
| `restaurant_accept` | `_handle_restaurant_accept()` | Sends pickup time selection (5/15/25 min) |
| `restaurant_decline` | `_handle_restaurant_decline()` | Terminal: status `declined`, payment cancelled, customer told |
| `auto_decline` | `_handle_restaurant_decline(timed_out=True)` | Same, then tells the admins (`AutoDeclined`) and ops; runs even with no admins |
| `restaurant_timedout` | `_handle_restaurant_timedout()` | Auto-accepts with default prep time |
| `restaurant_pickuptime_adjusted` | `_handle_restaurant_pickuptime_adjusted()` | Notifies the inflight rider of the updated pickup time via the rider agent |

`_handle_restaurant_pickuptime_adjusted()` looks up the rider in `delivery_inflight` by `order_number`. If the order is inflight, it calls `run_rider_agent_w_custom_msg()` with a `state_update_dict` that patches `pickup_time` into agent state **before** the tool runs, then instructs the agent to call `notify_pickup_time_adjusted`. If no rider is inflight, it silently skips. The lifecycle `delivery_summary.status` is left unchanged — only `pickup_time` and `restaurant_confirmation_status` are updated.

#### 2c. WhatsApp Callback Handlers

**File:** `watomation/on_callback_wa_handler.py`

| Callback | Handler | Action |
|----------|---------|--------|
| `/RestaurantOrder-Accept` | `restaurant_order_accept_decline_handler()` | Updates `restaurant_confirmation_status` to `restaurant_accept` |
| `/RestaurantOrder-Decline` | `restaurant_order_accept_decline_handler()` | Updates `restaurant_confirmation_status` to `restaurant_decline` |
| `/PickupTime` | `handle_pickup_time_selection()` | Sets `pickup_time` and updates `status` to `unassigned` |
| `/AdminAdjustPickupTime` | `admin_adjust_pickup_time()` | Updates `delivery_summary.pickup_time` and sets `restaurant_confirmation_status` to `restaurant_pickuptime_adjusted`; fires trigger to notify inflight rider |

#### 2d. Confirmation Timeout Job

**File:** `ordelo_datamodels/restaurant_admin/process_restaurant_confirmation.sql`

**Function:** `process_restaurant_confirmation()`

**Schedule:** Every 10 seconds via pg_cron

**Purpose:** Times out orders where restaurant hasn't selected pickup time

**Logic:**
- Finds orders with `restaurant_confirmation_status` IN (`restaurant_unconfirmed`, `restaurant_accept`) AND `pickup_time` IS NULL
- Checks if time since `dtts` (order creation) strictly exceeds the configured timeout in minutes, or, for `restaurant_accept`, if the accept (`restaurant_update_dtts`) is more than 15 seconds old (fixed grace `c_pickup_grace`; not a config key)
- Reads `restaurant_confirmation_policy(rest_ref)` (minutes and action) and applies it in one UPDATE:
  - never answered (`restaurant_unconfirmed`) and action `decline` → `auto_decline` + `status='declined'`
  - everything else (action `accept`, or an admin accepted but chose no pickup time) → `restaurant_timedout`, auto-accepted by the webhook handler
- Sets `restaurant_update_dtts = NOW()`; the webhook fires on the status change

**Configuration:**
- `{rest_ref}_RESTAURANT_CONFIRMATION_TIMEOUT_TIME` (restaurant-specific)
- `RESTAURANT_CONFIRMATION_TIMEOUT_TIME` (global key; hardcoded fallback: 5 minutes)
- `{rest_ref}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION`: `decline` or (default) accept; per restaurant only
- Web-only restaurants (STRK, CRDO, CRMS, BNAT): 3 minutes and `decline`. Applies to delivery and collection orders with no pickup time; an accepted order without a pickup time is always auto-accepted
- Not the same as `restaurant_master.auto_accept` (configured auto-accept never asks the restaurant, so never reaches this job): see `docs/pickup_time_logic.md` "Three confirmation modes"

---

### Phase 3: Dispatch Creation (`process_delivery` + `job_create_dispatch`)

The delivery kitchen continues to hold while rider offers are outstanding; an offer does not authorise cooking.

#### 3a. Delivery Detail Management

**File:** `ordelo_datamodels/delivery/process_delivery.sql`

**Function:** `process_delivery()`

**Schedule:** Every 5 seconds via pg_cron (job: `process_delivery`)

**Purpose:**
- Creates `delivery_detail` records for each vehicle type based on `delivery_option`
- Manages vehicle type iteration when current type times out
- Marks orders as `timedout` when all vehicle types exhausted
- On `timedout`, `delivery_timedout()` cancels the order, releases the payment (skipped for test-mode TEST3100 orders), tells the customer and tells **restaurant admins on WhatsApp and Telegram plus overwatch**. Every delivery, including configured auto-accept, gets “No rider found … The order is cancelled — please don't prepare it.” The admin notice replies to the card where its message ID is available. The route answers at once and does this in a background task that runs once per order (`claim_delivery_hook('no_rider_found')`, `delivery/delivery_hook_claim.sql`): the trigger's synchronous `http_post` has a 5 s timeout, and a slow answer used to roll back `process_delivery` and re-fire the hook every 5 s (ELAS-GKSH-28, 11 Dec 2026).

**Logic:**
1. For each `unassigned` order in `delivery_summary`
2. Determine next vehicle type by rank from `delivery_option`
3. Insert `delivery_detail` if none exists for that vehicle type
4. If all vehicle types timed out and the elapsed time since order creation (`dtts`), or since `redispatch_dtts` after a pre-pickup cancellation, strictly exceeds the configured timeout → mark `delivery_summary.status = 'timedout'`

**Configuration (timeout resolution order):**
1. `{rest_ref}_DELIVERY_TIMEOUT_TIME` — restaurant-specific timeout (minutes)
2. `DELIVERY_TIMEOUT_TIME` — global fallback (minutes)
3. Hardcoded default: 10 minutes

The clock for the search starts when the order became dispatchable: `COALESCE(redispatch_dtts, restaurant_update_dtts, dtts)`, so a restaurant that takes minutes to accept does not eat the riders' window.

STRK sets this to 5 minutes. It is not the timeout of an individual rider offer,
and it does not start when the last vehicle type times out.

#### 3b. Dispatch Creation

**File:** `ordelo_datamodels/dispatch/job_create_dispatch.sql`

**Function:** `job_create_dispatch()`

**Schedule:** Every 5 seconds via pg_cron

**Purpose:**
- Finds available riders for unassigned delivery details
- Creates dispatch records in batches
- Updates detail status when no riders available

**Logic:**
1. For each `unassigned` `delivery_detail`
2. Call `get_available_riders(order_number, town, vehicle_type)` to find eligible riders
3. Insert into `delivery_dispatch` up to `DISPATCH_BATCH_SIZE_{VEHICLE_TYPE}` riders
4. If no riders available → update `delivery_detail.status = 'vehicle_type_timedout'`

**Helper Function:** `get_available_riders(p_order_number, p_town, p_vehicle_type)`
- Returns riders in the specified town with matching vehicle type
- Excludes riders already dispatched for this order
- Excludes riders currently inflight on other deliveries
- Orders by priority

**Configuration:**
- `DISPATCH_BATCH_SIZE_{VEHICLE_TYPE}` (e.g., `DISPATCH_BATCH_SIZE_BICYCLE`)

#### 3c. Dispatch Webhook Trigger

**File:** `ordelo_datamodels/dispatch/delivery_dispatch.sql`

**Trigger:** `trigger_delivery_dispatch_whook`
```sql
AFTER INSERT ON delivery_dispatch
REFERENCING NEW TABLE AS new_rows
FOR EACH STATEMENT
```

**Function:** `delivery_dispatch_whook_statement()`

**Webhook:** POST `/delivery-hooks/delivery-dispatch`

**Payload:**
```json
{
  "bulk_dispatch": [
    {
      "dispatch_id": 123,
      "order_number": "WREN-001",
      "rider_id": "447...",
      "rider_payout": 5.50,
      "vehicle_type": "bicycle",
      "distance": 2.3,
      "pickup_time": "2025-12-10T14:30:00Z",
      "rest_name": "Restaurant Name",
      "rest_address": "...",
      "customer_name": "...",
      "customer_address": "..."
    }
  ]
}
```

**Handler:** `delivery_dispatch_hook()` in `delivery_hooks.py`
- Sends WhatsApp message to each rider with Accept/Decline buttons
- Includes order details, payout, distance, pickup time

---

### Phase 4: Rider Assignment (`job_assign_dispatch`)

When a rider is assigned, the kitchen receipt is the start signal on both channels: “🍳 Please start preparing now / Rider found · ready for pickup at …”. The terminal order card stays unchanged (ADR 0015).

Telegram rider offers repeat at the seconds in `RIDER_OFFER_ALERT_OFFSETS_SECS` (blank disables reminders). Any acceptance stops reminders for the order; rider availability stops that rider's reminders. A decline restarts nothing; cancellation before pickup re-offers the order and starts a complete new cycle. One overwatch escalation per dispatch round fires `RIDER_OFFER_ESCALATION_SECS` seconds after the round's first Telegram offer (live: 120), or at the last offset when that key is missing, blank or not a positive whole number. See [the plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/rider-dispatch-alerts-plan.md).

Closed real Telegram offer cards keep the distance, payout and pickup-time header below the status when the offer snapshot is available. If the offer was deleted or the lookup fails, the status may stand alone. Survey-backed [simulated offers](telegram-surveys.md#simulated-offers-kind-sim_offer) have a separate CLI-driven reminder loop, not this real-offer cron.

#### 4a. Rider Acceptance

**File:** `watomation/on_callback_wa_handler.py`

**Callback:** `/dispatchResponse`

**Handler:** `dispatch_response()`

**Action:**
- Validates dispatch is still available
- Updates `delivery_dispatch.status` to `accepted` or `declined`
- Sends confirmation message to rider

#### 4b. Dispatch Assignment Job

**File:** `ordelo_datamodels/dispatch/job_assign_dispatch.sql`

**Function:** `job_assign_dispatch()`

**Schedule:** Every 5 seconds via pg_cron

**Purpose:** Assigns first accepted dispatch to the delivery

**Logic:**
1. For each `delivery_detail` with `status` IN (`unassigned`, `vehicle_type_timedout`)
2. Call `assign_accepted_dispatch(order_number)`

**Helper Function:** `assign_accepted_dispatch(p_order_number)`

**Logic:**
1. Find `delivery_dispatch` with `status = 'accepted'` and not already inflight
2. Rank by `dispatch_id`, select first
3. Update `delivery_dispatch.status = 'assigned'`
4. Update `delivery_detail.status = 'assigned'`, set `dispatch_id`, `rider_id`
5. Update `delivery_summary.status = 'assigned'`
6. Insert into `delivery_inflight`

---

### Phase 5: Delivery Execution (Inflight)

#### 5a. Inflight Trigger

**File:** `ordelo_datamodels/dispatch/delivery_inflight.sql`

**Trigger:** `trigger_delivery_inflight_whook`
```sql
AFTER INSERT ON delivery_inflight
FOR EACH ROW
```

**Function:** `delivery_inflight_whook()`

**Webhook:** POST `/delivery-hooks/delivery-inflight-graph-init`

**Payload:**
```json
{
  "delivery_inflight": [ { "dispatch_id": ..., "order_number": ..., "rider_id": ..., "customer_id": ... } ],
  "delivery_summary": { ... },
  "rider_master": { "rider_id": ..., "rider_name": ... }
}
```

**Side Effects:**
1. Calls `notify_missed_dispatches()` to inform other riders who accepted

#### 5b. Graph Initialization Handler

**File:** `watomation/routers/delivery_hooks.py`

**Endpoint:** POST `/delivery-hooks/delivery-inflight-graph-init`

**Handler:** `delivery_inflight_graph_init_hook()`

**Actions (Background Tasks):**
1. `capture_payment()` - Captures Stripe payment
2. `post_rider_event_inflight()` - Notifies restaurant webhook of rider assignment
3. `admin_order_reciept()` - Sends admin notification
4. `init_ordelo_graph()` - Initializes LangGraph rider agent with delivery state
5. `notify_overwatch()` - Logs inflight event to overwatch channel

#### 5c. Missed Dispatches Notification

**File:** `ordelo_datamodels/dispatch/delivery_inflight.sql`

**Function:** `notify_missed_dispatches()`

**Webhook:** POST `/delivery-hooks/notify-missed-dispatches`

**Purpose:** Notifies riders who accepted but weren't assigned that the job was taken

**Handler:** `notify_missed_dispatches_hook()` in `delivery_hooks.py`
- Sends WhatsApp message to each missed rider
- Updates `delivery_dispatch.status = 'missed'`

#### 5d. Rider Agent (LangGraph)

**Files:** `ordelo/agents/rider_agent.py`, `ordelo/agents/agent_runner.py`

The rider agent is a LangGraph `StateGraph` that manages the rider through the entire inflight delivery workflow via WhatsApp.

##### Agent State (`AgentState` TypedDict)

| Field | Type | Description |
|-------|------|-------------|
| `messages` | `Sequence[BaseMessage]` | Conversation history (uses `add_messages` reducer) |
| `rider_name` | `str` | Name of the assigned rider |
| `dispatch_id` | `int` | Active dispatch ID |
| `order_number` | `str` | Order being delivered |
| `reply_to_msg_id` | `str` | WhatsApp message ID for reply threading |
| `delivery_start_dtts` | `str` | ISO timestamp when delivery started |
| `is_restaurant_confirmation_code_verified` | `bool` | Whether restaurant CC has been verified |
| `is_customer_confirmation_code_verified` | `bool` | Whether customer CC has been verified |
| `card_note` | `str \| None` | Transient one-line note (for example "Okay, the job stays with you.") set by `agent_node`; the `restoreCard` node shows it and clears it |
| `latest_wa_msg_id` | `str` | ID of the most recent WhatsApp message in this thread |
| `pickup_time` | `str` | ISO timestamp of the scheduled pickup time; patched into state by `run_rider_agent_w_custom_msg()` when an admin adjusts it mid-delivery so `notify_pickup_time_adjusted` can read the fresh value |

##### Graph Structure

```
START → riderAgent → toolNode → riderAgent → respondNode → END
              └→ restoreCard → END (or back to riderAgent)
```

- **`riderAgent`** (`agent_node`): Main decision node. Invokes the LLM-backed rider agent, routes to `toolNode` if a tool call is produced, or to `respondNode` for a plain text reply. When the runner is called with `cancel_request=True` (a Cancel tap or a WhatsApp Decline re-tap) it forces a `request_cancel_confirmation` tool call without the LLM. A No tap, an expired confirmation, or typed text while a confirmation is pending drops the pending token and goes to `restoreCard`.
- **`restoreCard`** (`restore_card_node`): redraws the job card with its normal keyboard through `ordelo/rider_job_card.py` `redraw`. If there is a `card_note` and no card was redrawn (WhatsApp), it says the note as a message. With no note (typed text) it returns to `riderAgent` so the LLM answers the text and a pickup code still works. It is a graph node, not an LLM tool.
- **`toolNode`** (`ToolNode`): Executes tool calls against the registered tools, then returns to `riderAgent`.
- **`respondNode`** (`respond_node`): Sends the final `AIMessage` content to the rider via WhatsApp, then ends the turn.

**Persistence:** `AsyncPostgresSaver` (PostgreSQL checkpointer). Each rider has a LangGraph thread managed via `ThreadHandler`, keyed by recipient phone number.

##### Agent Tools (10 listed, plus `request_cancel_confirmation`)

| # | Tool | Arguments | Description |
|---|------|-----------|-------------|
| 1 | `send_delivery_instructions` | *(none)* | Sends pickup/dropoff delivery details, with the customer's delivery notes (`food_order.notes` minus the kitchen note), and sets `reply_to_msg_id` in state. |
| 2 | `notify_food_ready_for_pickup` | `restaurant_name: str` | Notifies the rider that food is ready for pickup at the restaurant and sends the pickup location. |
| 3 | `notify_pickup_time_adjusted` | *(none)* | Notifies the rider that the restaurant has updated the pickup time. Reads the new `pickup_time` from agent state (patched in by the webhook handler before invocation) and sends it formatted to UK local time. |
| 4 | `send_pickup_location` | *(none)* | Re-sends the pickup (restaurant) location to the rider via WhatsApp. |
| 5 | `send_dropoff_location` | *(none)* | Re-sends the dropoff (customer) location to the rider via WhatsApp. |
| 6 | `send_customer_contact` | *(none)* | Sends the customer's contact card to the rider (WhatsApp or Telegram). Used when the rider cannot reach the customer at the door. The database decides through `rider_customer_contact(dispatch_id, rider_id)` ([customer_contact.sql](../ordelo_datamodels/ordering/customer_contact.sql), ADR 0025): only the rider holding the live assignment gets it; a web order's card carries the checkout name and phone (`customer_master.cust_phone`), a WhatsApp customer's the chat number. With no phone on file the rider is told to follow the delivery instructions and contact operations. |
| 7 | `cancel_delivery_before_pickup` | *(none)* | Cancels an assigned dispatch before pickup. Calls `dispatch_cancel_before_pickup(p_dispatch_id)` RPC to revert statuses. Only allowed when `delivery_dispatch.status = 'assigned'` (before restaurant CC verification marks it `pickedup`). The tool runs only after a trusted Yes tap. On success, in order: closes the rider thread, syncs the rider menu, alerts overwatch (`job_exit.report_cancel`), redraws the job card as "🚫 You cancelled this job" with no buttons (`rider_job_card.redraw`), then sends ONE new, last message "Why did you cancel *ORDER*? Tap one:" with the reason buttons (`messenger.ask_cancel_reason`; WhatsApp sends the reason list). The rider is not told the job went to other riders. |
| 8 | `verify_restaurant_confirmation_code` | `restaurant_confirmation_code: int` | Verifies the 2-digit restaurant code. On success: marks `delivery_dispatch.status = 'pickedup'`, records an approximate restaurant-confirmation WaLocation observation, sets `is_restaurant_confirmation_code_verified = True`, and posts a customer notification. |
| 9 | `verify_customer_confirmation_code` | `customer_confirmation_code: int` | Verifies the 2-digit customer code. On success: calls `dispatch_complete_func(p_dispatch_id)` RPC, notifies customer and restaurant admins, makes the thread inactive, and sets `is_customer_confirmation_code_verified = True`. |
| 10 | `terminate_delivery_job` | `reason_for_decline: str (optional)` | Closes the delivery job. It has no reason argument (a cancel reason is a button, see below). It does not send a tracking link. |

> **Note:** `end_delivery` is defined in `rider_agent.py` but is **not** in the registered `_rider_agent_tools` list. It is effectively dead code — `terminate_delivery_job` handles job closure.

##### Agent Workflow

The rider agent follows this flow during a normal delivery:

1. **Delivery Instructions** — `init_ordelo_graph()` seeds the graph state (`dispatch_id`, `order_number`, `rider_name`, `delivery_start_dtts`) and invokes the graph. The LLM calls `send_delivery_instructions` to send pickup/dropoff details.
2. **Pickup Verification** — When the rider provides a 2-digit number, the agent calls `verify_restaurant_confirmation_code`. On success, `delivery_dispatch.status` transitions to `pickedup`, an approximate restaurant-confirmation observation is recorded for WaLocation, and the customer is notified that food has been picked up.
3. **Dropoff Verification** — After delivery, the rider provides the customer confirmation code. The agent calls `verify_customer_confirmation_code`. On success, `dispatch_complete_func` is called (see Phase 6) and the thread is closed.
4. **Job Closure** — The agent calls `terminate_delivery_job` only after a completed delivery; it closes the conversation without a tracking link. A cancelled job is closed by the system, not by this tool.

A wrong code is rejected without revealing the correct one.

While the job is assigned or picked up, a [customer update from the Ordelo WhatsApp chat](ordelo-wa-operations.md#13-customer-delivery-instruction-updates) can edit the rider's Telegram job card in place and send a new **📝 Heads up** reply with the latest notes. WhatsApp riders get the text reply only. Updates are refused once the order is delivered or finished (owner decision, 14 Dec 2026: the rider on the way is when "knock instead" matters most).

During the delivery, the rider may request re-sends of pickup/dropoff locations or customer contact details. The dedicated WaLocation handler separately processes an authorised WhatsApp current-location request when needed.

##### Pre-Pickup Cancellation Flow

If the rider cancels **before** restaurant code verification:

1. Rider taps 🚫 Cancel job (Telegram) or Decline again (WhatsApp), or types cancel → `request_cancel_confirmation` (forced without the LLM for taps). On Telegram the card swaps to Yes/No.
2. Yes → `cancel_delivery_before_pickup` → Supabase RPC `dispatch_cancel_before_pickup(p_dispatch_id)` (the status check is inside its UPDATE, so a concurrent pickup wins cleanly). The RPC sets `delivery_dispatch.status = 'declined'`, deletes the `delivery_inflight` row, and reverts `delivery_detail` + `delivery_summary` to `unassigned`.
3. The rider thread is closed, overwatch is alerted, the card reads "🚫 You cancelled this job" with no buttons, and one new message at the bottom of the chat asks "Why did you cancel *ORDER*? Tap one:" with the reason buttons (WhatsApp: a reason list).
4. A reason tap → `rider_cancel_reason_set` (via `ordelo/cancel_reasons.py`, no agent, no thread) → the tapped message becomes "Thanks, noted: <label>" without buttons (Telegram edits it; WhatsApp sends "Thanks, noted.") plus an overwatch follow-up line. A reason never given stays NULL.
5. The order is now `unassigned` and eligible for re-dispatch. The cancelled rider already has a `delivery_dispatch` row with `status = 'declined'`, so `get_available_riders()` excludes them from future batches for this order.

##### Graph Initialization (`init_ordelo_graph`)

**File:** `ordelo/agents/agent_runner.py`

Called as a background task from `delivery_inflight_graph_init_hook()`:

1. Creates `ContextSchema` with async pool, WhatsApp client, recipient, and Supabase client.
2. Compiles the graph with `AsyncPostgresSaver` checkpointer.
3. Looks up (or creates) the LangGraph thread for the rider via `get_config_for_recipient()`.
4. Seeds state: `dispatch_id`, `order_number`, `delivery_start_dtts`, `rider_name`.
5. Invokes the graph with a system message ("Rider X has accepted the delivery job, call `send_delivery_instructions`") and a human message ("I have accepted the delivery job.").

##### Thread Management

- **Thread-per-rider mapping**: Each rider phone number maps to one active LangGraph thread via `ThreadHandler`. A new thread is created on graph init if no active thread exists.
- **Restaurant stale-thread cleanup**: `job_terminate_stale_active_threads` runs in PostgreSQL, applies each restaurant's timeout, reads `retain_thread` from the latest root checkpoint, and posts eligible batches directly to restaurant services. Ordelo no longer exposes a stale-thread fan-out endpoint.
- **Manual intervention**: The `/thread-hooks/run-system-message` endpoint allows injecting a system message into an active thread (e.g., to trigger a tool call or update state), useful for operational support.

#### 5e. Live Location Tracking

**File:** `ordelo_datamodels/rider_location/job_null_or_outdated_location.sql`

**Function:** `job_null_or_outdated_location()`

**Schedule:** Periodic via pg_cron

**Purpose:** Retained legacy OwnTracks reminder job. It returns without sending
any prompt unless `LEGACY_OWNTRACKS_PROMPTS_ENABLED` is explicitly true.

**Webhook:** POST `/location-hooks/null-or-outdated-location`

**Configuration:**
- `LOCATION_ENABLE_TIME_INTERVAL` (minutes before location is considered outdated)

---

### Phase 6: Completion (`dispatch_complete_func`)

**File:** `ordelo_datamodels/dispatch/dispatch_complete_func.sql`

**Function:** `dispatch_complete_func(p_dispatch_id BIGINT)`

**Invocation:** Called by rider agent after customer confirmation code verification

**Purpose:**
- Marks delivery as completed across all tables
- Cleans up inflight record

**Logic:**
1. Update `delivery_dispatch.status = 'completed'`
2. Update `delivery_detail.status = 'completed'`
3. Update `delivery_summary.status = 'completed'`
4. Delete from `delivery_inflight`

It answers `completed`, `already_completed`, `already_failed` or `not_active`, and changes nothing for the last three,
so a late customer code cannot complete a Failed Delivery.

### Phase 6b: Failed Delivery (`delivery_record_failed`)

**File:** `ordelo_datamodels/dispatch/delivery_failure.sql`

Operations record a delivery that ended after pickup without reaching the customer (first reason: `refused_by_customer`).
It is neither a cancellation nor a refund; refunds stay manual. Nothing records it automatically.

**When to use it.** The rider has collected the food (dispatch status `pickedup`) and cannot hand it over, for example the customer
refuses it, and the rider has told operations. Before pickup use the cancel path; after completion nothing can be recorded.

**Command** (from the repo root with the venv and `.env` loaded, see `docs/local-testing-runbook.md`):

```bash
python -m ordelo_ops failed-delivery ORDER_NUMBER --dispatch-id N --operator YOUR_NAME           # read-only preview
python -m ordelo_ops failed-delivery ORDER_NUMBER --dispatch-id N --operator YOUR_NAME --apply   # record it
```

`--reason` defaults to `refused_by_customer`, the only reason so far. There is no on/off switch (the old `DELIVERY_FAILED_ENABLED`
config row is no longer read). Results: `recorded` and `already_failed` (a repeat; exit 0), or `already_completed`,
`not_picked_up`, `invalid` (nothing written; exit 1). `--apply` also runs `reconcile_failed_deliveries()` once.

**What happens, in order**

1. One transaction sets the dispatch, detail and summary to `failed`, removes the inflight row, supersedes the pending rider
   pickup alerts, writes one `delivery_failure` row and one `delivery_failed` customer event. No payment, refund or payout.
2. The customer outbox sweep (and `--apply`) runs `reconcile_failed_deliveries()` (`utils_common/notify/failed_delivery.py`).
   It calls the restaurant app's `/rider-event-hooks/{ref}/delivery-failed` until the app answers `not_retained`.
3. The customer is released and told once: the restaurant agent writes the message (a web order's page also shows the delivery
   was not completed). A card hold, if any, is released; a refund stays manual and is not promised.
4. The rider is told once, in the agent's own words, that operations recorded the delivery as not delivered and the job is
   closed (for a `refused_by_customer` record, that the customer refused it); the rider's thread for that dispatch is closed.
   A later customer confirmation code is answered with "No active job".
5. A step that stays stuck alerts Overwatch once. A support case about the order shows the stage as failed and the label
   "Customer refused the delivery".

---

## Triggers and Webhooks

| Trigger | Table | Condition | Function | Webhook |
|---------|-------|-----------|----------|---------|
| `trigger_restaurant_updates` | `delivery_summary` | INSERT or UPDATE of `restaurant_confirmation_status` | `restaurant_updates_whook()` | `/delivery-hooks/restaurant-confirmation-request` |
| `trigger_delivery_summary_timedout` | `delivery_summary` | UPDATE `status` to `timedout` | `delivery_summary_timedout_whook()` | `/delivery-hooks/delivery-timedout` |
| `trigger_delivery_dispatch_whook` | `delivery_dispatch` | INSERT (statement-level) | `delivery_dispatch_whook_statement()` | `/delivery-hooks/delivery-dispatch` |
| `trigger_delivery_inflight_whook` | `delivery_inflight` | INSERT | `delivery_inflight_whook()` | `/delivery-hooks/delivery-inflight-graph-init` |
| `trigger_pickup_time_reschedule` | `delivery_summary` | UPDATE OF `pickup_time` | `rider_pickup_alert_reschedule()` | *(none — updates `rider_pickup_alert` in-place)* |

---

## Scheduled Jobs (pg_cron)

| Job Name | Function | Schedule | Purpose |
|----------|----------|----------|---------|
| `manage_delivery_detail` | `process_delivery()` | Every 5s | Create delivery details, handle vehicle type timeouts |
| `create_dispatch_for_unassigned_orders` | `job_create_dispatch()` | Every 5s | Create dispatch records for available riders |
| `assign_delivery_for_accepted_jobs` | `job_assign_dispatch()` | Every 5s | Assign accepted dispatches to deliveries |
| `process_restaurant_confirmation` | `process_restaurant_confirmation()` | Every 5s | Timeout unconfirmed restaurant orders |
| `job_close_thread` | `job_close_thread()` | Every 5 min | Close inactive rider chat threads |
| `job_null_or_outdated_location` | `job_null_or_outdated_location()` | Periodic | Legacy OwnTracks reminder; disabled by default |
| `job_terminate_stale_active_threads` | `job_terminate_stale_active_threads()` | Periodic | Cleanup stale threads |
| `job_rider_pickup_alerts` | `job_rider_pickup_alerts()` | Every 2 min | Alert riders — and escalate to ops — at checkpoints around `pickup_time` |

 Availability enquiry jobs (non-critical workflow support):
 
 - **Shift availability enquiry (riders)**
   - Function: `enquire_shift_availability()`
   - Schedule: Daily via pg_cron (job name is environment-specific)
   - Webhook: `POST /delivery-hooks/shift-availability-enquiry`
   - Payload (simplified):
     ```json
     {
       "event_type": "shift_availability_enquiry",
       "timestamp": 1734212345,
       "riders": [{"rider_id": "447...", "rider_name": "..."}]
     }
     ```
 
 - **Admin availability enquiry (restaurant admins)**
   - Function: `enquire_admin_availability(p_rest_ref_list VARCHAR[] DEFAULT NULL)`
   - Schedule: Daily via pg_cron (job name is environment-specific)
   - Webhook: `POST /delivery-hooks/admin-availability-enquiry`
   - Payload (simplified):
     ```json
     {
       "event_type": "admin_availability_enquiry",
       "timestamp": 1734212345,
       "restaurant_admins": {
         "ELAS": ["447...", "447..."],
         "ORDELO": ["447..."]
       }
     }
     ```
 
 - **Rider, ops & restaurant-admin alerts**
   - Function: `job_rider_pickup_alerts()` (`ordelo_datamodels/dispatch/job_rider_pickup_alerts.sql`)
   - Schedule: Every minute via pg_cron (`job_rider_pickup_alert`, verified 6 December 2026). The cadence must be **≤ the smallest
     gap between consecutive configured offsets, in any phase**, or two
     adjacent checkpoints collapse into one alert.
   - Two phases x three audiences = six buckets, all measured against the same
     `delivery_summary.pickup_time` anchor, each with its own config key and its
     own kill switch:

     | Audience | Phase | Dispatch status | Config key | Default |
     |---|---|---|---|---|
     | `rider` | `awaiting_pickup` | `assigned` | `ORDELO_APP_RIDER_PICKUP_ALERT_INTERVALS` | `-7,-2,2,5,7` |
     | `rider` | `picked_up` | `pickedup` | `ORDELO_APP_RIDER_DELIVERY_ALERT_INTERVALS` | `30,45` |
     | `ops` | `awaiting_pickup` | `assigned` | `rider_alert_to_overwatch_pickup_intervals` | `10` |
     | `ops` | `picked_up` | `pickedup` | `rider_alert_to_overwatch_delivery_intervals` | `30` |
     | `rest_admins` | `awaiting_pickup` | `assigned` | `rider_alert_to_rest_admins_pickup_intervals` | `-10,-5,-2,2,7` |
     | `rest_admins` | `picked_up` | `pickedup` | `rider_alert_to_rest_admins_delivery_intervals` | *(blank = off)* |

     Offsets are signed minutes (negative = before pickup). Phase names are the
     `DeliveryProgress` values, so the SQL gate and the router's gate are the
     same check. Blank all six keys and the job returns `false` with no HTTP
     call. `rest_admins`/`picked_up` ships blank on purpose — wired end to end,
     inactive until someone sets it.
   - **Audience decides delivery.** `rider` alerts run through the rider agent
     (`notify_pickup_reminder`). `ops` alerts go to the `overwatch_list` via
     `WALogger.critical` (`notify_ops_rider_alert`). `rest_admins` alerts go to
     `restaurant_master.admins` by direct send (`notify_rest_admins_rider_alert`),
     on a schedule and with wording independent of `ops`. Neither of the latter
     two reaches the rider, so the everything-through-the-agent rule does not
     apply to them.
   - Ledger: `rider_pickup_alert`, one row per (`dispatch_id`, `phase`,
     `audience`, `offset_minutes`) with `status` in `pending` / `sent` /
     `superseded`. Cascades away with the dispatch row.
   - Webhook: `POST /delivery-hooks/rider-pickup-alerts` — **only called when at
     least one checkpoint is due.**
   - Payload (simplified):
     ```json
     {
       "event_type": "rider_pickup_alerts",
       "timestamp": 1734212345,
       "alerts": [
         {
           "order_number": "ELAS-ABCD-1",
           "rider_id": "447...",
           "dispatch_id": 11,
           "phase": "awaiting_pickup",
           "audience": "rider",
           "offset_minutes": -5,
           "pickup_time": "2026-05-09T11:40:00+00:00",
           "minutes_since_pickup": -4.2,
           "rider_name": "...",
           "rest_name": "...",
           "rest_ref": "ELAS",
           "rest_admins": ["447..."]
         }
       ]
     }
     ```
   - When several checkpoints are due at once, only the **largest** fires; the
     rest are marked `superseded`. That collapse is **per audience**, so a
     rider alert, an ops escalation, and a rest_admins message can all fire on
     the same tick — even when two of them share the same `offset_minutes`.
     Checkpoints are marked only on a 2xx, so a failed POST is retried on the
     next tick.
   - `trigger_pickup_time_reschedule` reopens and re-times every checkpoint for
     an order whenever its `pickup_time` moves — one trigger covers all six
     buckets, because they share the anchor.

 **Timeout note:** These jobs are invoked from the DB and must return quickly. The corresponding FastAPI endpoints acknowledge success immediately and perform WhatsApp fan-out in background tasks.

---

## Status Transitions

### Complete Order Journey

```
1. init_delivery()
   └── delivery_summary.status = 'restaurant_unconfirmed'
       delivery_summary.restaurant_confirmation_status = 'restaurant_unconfirmed'
       └── [Trigger: restaurant_updates_whook → WhatsApp to restaurant]

2. Restaurant Response
   ├── Accept → restaurant_confirmation_status = 'restaurant_accept'
   │   └── [Trigger: WhatsApp pickup time selection]
   │       └── Pickup time selected → status = 'unassigned'
   ├── Decline → restaurant_confirmation_status = 'restaurant_decline'
   │   └── status = 'unassigned' (proceeds without confirmation)
   └── Timeout → 'restaurant_timedout' (auto-accept), or 'auto_decline' + status 'declined' when the action is decline
       └── status = 'unassigned', auto-accept with default prep time

3. process_delivery()
   └── Creates delivery_detail with status = 'unassigned'

4. job_create_dispatch()
   └── Creates delivery_dispatch with status = 'unassigned'
       └── [Trigger: WhatsApp to riders]

5. Rider Response
   ├── Accept → delivery_dispatch.status = 'accepted'
   ├── Decline → delivery_dispatch.status = 'declined'
   └── No response (30s) → delivery_dispatch.status = 'timedout'

6. job_assign_dispatch() → assign_accepted_dispatch()
   └── delivery_dispatch.status = 'assigned'
       delivery_detail.status = 'assigned'
       delivery_summary.status = 'assigned'
       └── Insert delivery_inflight
           └── [Trigger: Graph init, restaurant webhook, missed dispatch notifications]

7. verify_restaurant_confirmation_code (rider agent)
   └── delivery_dispatch.status = 'pickedup'
       └── [Customer notified: food picked up]

8. verify_customer_confirmation_code → dispatch_complete_func()
   └── delivery_dispatch.status = 'completed'
       delivery_detail.status = 'completed'
       delivery_summary.status = 'completed'
       └── Delete delivery_inflight

8a. (Alternative) cancel_delivery_before_pickup → dispatch_cancel_before_pickup()
    └── delivery_dispatch.status = 'declined'
        delivery_detail.status = 'unassigned' (rider_id/dispatch_id cleared)
        delivery_summary.status = 'unassigned'
        └── Delete delivery_inflight → order re-enters dispatch cycle
```

---

## Configuration Keys

| Key | Default | Description |
|-----|---------|-------------|
| `ORDELO_APP_URL` | `https://rider-agent.ordelo.app` | Base URL for webhook calls |
| `CONFIRMATION_CODE_SALT` | - | Salt for generating confirmation codes |
| `RESTAURANT_CONFIRMATION_TIMEOUT_TIME` | 5 | Minutes since order creation before an unanswered confirmation with no pickup time times out (hardcoded fallback if the key is absent) |
| `{rest_ref}_RESTAURANT_CONFIRMATION_TIMEOUT_TIME` | - | Restaurant-specific timeout override |
| `{rest_ref}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION` | accept | `decline` = an unanswered order is auto-declined instead of auto-accepted (per restaurant only) |
| `DELIVERY_TIMEOUT_TIME` | 10 | Minutes since order creation or redispatch before an unassigned delivery times out, after all vehicle types are exhausted (hardcoded fallback if the key is absent) |
| `{rest_ref}_DELIVERY_TIMEOUT_TIME` | - | Restaurant-specific delivery timeout |
| `DEFAULT_COLLECTION_PICKUP_TIME` | 30 | Minutes after order creation used as collection pickup time on configured auto-accept or confirmation timeout (30 is the Python timeout-handler fallback; configured auto-accept requires a valid key) |
| `{rest_ref}_DEFAULT_COLLECTION_PICKUP_TIME` | - | Restaurant-specific collection pickup default |
| `DEFAULT_DELIVERY_PICKUP_TIME` | 30 | Minutes after order creation used as delivery pickup time on configured auto-accept or confirmation timeout (30 is the Python timeout-handler fallback; configured auto-accept requires a valid key) |
| `{rest_ref}_DEFAULT_DELIVERY_PICKUP_TIME` | - | Restaurant-specific delivery pickup default |
| `DISPATCH_BATCH_SIZE_{VEHICLE_TYPE}` | 1 | Number of riders to dispatch per batch |
| `LOCATION_ENABLE_TIME_INTERVAL` | 1 | Minutes before location is considered outdated |
| `THREAD_INACTIVE_TIME_INTERVAL` | 5 | Minutes of inactivity before thread closure |

---

## Workflow Diagram

```mermaid
flowchart TD
    subgraph Phase1[Phase 1: Order Creation]
        A[External Service] -->|init_delivery| B[delivery_summary]
        B -->|status=restaurant_unconfirmed| C[trigger_restaurant_updates]
    end

    subgraph Phase2[Phase 2: Restaurant Confirmation]
        C -->|webhook| D[/restaurant-confirmation-request]
        D -->|WhatsApp| E[Restaurant Admin]
        E -->|Accept| F[restaurant_accept]
        E -->|Decline| G[restaurant_decline]
        F -->|WhatsApp| H[Pickup Time Selection]
        H -->|Selected| I[status=unassigned]
        G --> I
        J[process_restaurant_confirmation] -->|timeout, action accept| K[restaurant_timedout]
        J -->|timeout, action decline| K2[auto_decline + declined]
        K --> I
    end

    subgraph Phase3[Phase 3: Dispatch Creation]
        I --> L[process_delivery]
        L -->|insert| M[delivery_detail]
        M --> N[job_create_dispatch]
        N -->|insert| O[delivery_dispatch]
        O -->|trigger| P[/delivery-dispatch]
        P -->|WhatsApp| Q[Riders]
    end

    subgraph Phase4[Phase 4: Rider Assignment]
        Q -->|Accept/Decline| R[dispatch_response]
        R -->|status=accepted| S[job_assign_dispatch]
        S -->|assign_accepted_dispatch| T[delivery_inflight]
    end

    subgraph Phase5[Phase 5: Delivery Execution]
        T -->|trigger| U[/delivery-inflight-graph-init]
        U --> V[init_ordelo_graph]
        U --> W[post_rider_event_inflight]
        U --> X[capture_payment]
        T --> Y[notify_missed_dispatches]
        V --> Z[Rider Agent Flow]
    end

    subgraph Phase6[Phase 6: Completion]
        Z -->|customer CC verified| AA[dispatch_complete_func]
        AA -->|status=completed| AB[Delivery Complete]
    end
```

---

## SQL Files Reference

### Core Tables
| File | Description |
|------|-------------|
| `delivery/delivery_summary.sql` | `delivery_summary` table, `restaurant_updates_whook()`, `delivery_summary_timedout_whook()` triggers |
| `delivery/delivery_detail.sql` | `delivery_detail` table definition |
| `dispatch/delivery_dispatch.sql` | `delivery_dispatch` table, `delivery_dispatch_whook_statement()` trigger |
| `dispatch/delivery_inflight.sql` | `delivery_inflight` table, `delivery_inflight_whook()` trigger, `notify_missed_dispatches()` |

### Jobs and Functions
| File | Description |
|------|-------------|
| `init_delivery.sql` | Entry point function for new orders |
| `process_delivery.sql` | Manages delivery_detail records and vehicle type iteration |
| `job_create_dispatch.sql` | Creates dispatch records, `get_available_riders()` helper |
| `job_assign_dispatch.sql` | Assigns accepted dispatches, `assign_accepted_dispatch()` helper |
| `dispatch_complete_func.sql` | Marks delivery as completed |
| `delivery_failure.sql` | Records a Failed Delivery and tracks its customer and rider follow-up |
| `dispatch_cancel_before_pickup.sql` | Cancels assigned dispatch before pickup, reverts order to `unassigned` for re-dispatch |
| `process_restaurant_confirmation.sql` | Times out unconfirmed restaurant orders |
| `enquire_shift_availability.sql` | Scheduled rider shift availability enquiry (DB → webhook → WhatsApp template) |
| `enquire_admin_availability.sql` | Scheduled restaurant admin availability enquiry (DB → webhook → WhatsApp template) |
| `job_restaurant_confirmation_timeout.sql` | Alternative timeout handler with auto-accept |
| `job_null_or_outdated_location.sql` | Legacy OwnTracks reminder, feature-gated off by default |
| `job_close_thread.sql` | Closes inactive rider chat threads |
| `job_terminate_stale_active_threads.sql` | Cleanup stale threads via webhook |
| `cleanupDeliveryOrder.sql` | Testing utility to delete order records |

### Supporting Files
| File | Description |
|------|-------------|
| `core/ordelo_config.sql` | Configuration key-value store |
| `core/restaurant_master.sql` | `restaurant_master`, `customer_master`, `rider_master` tables |
| `rider_location/rider_location.sql` | `rider_location`, `rider_location_event` tables |
| `delivery/delivery_option.sql` | Vehicle type options per order |

---

## FastAPI Webhook Endpoints

| Endpoint | Method | Trigger Source | Handler |
|----------|--------|----------------|---------|
| `/delivery-hooks/restaurant-confirmation-request` | POST | `restaurant_updates_whook()` | `restaurant_confirmation_flow()` |
| `/delivery-hooks/delivery-dispatch` | POST | `delivery_dispatch_whook_statement()` | `delivery_dispatch_hook()` |
| `/delivery-hooks/delivery-inflight-graph-init` | POST | `delivery_inflight_whook()` | `delivery_inflight_graph_init_hook()` |
| `/delivery-hooks/notify-missed-dispatches` | POST | `notify_missed_dispatches()` | `notify_missed_dispatches_hook()` |
| `/delivery-hooks/delivery-timedout` | POST | `delivery_summary_timedout_whook()` | `delivery_timedout()` |
| `/delivery-hooks/shift-availability-enquiry` | POST | `enquire_shift_availability()` | `shift_availability_enquiry_hook()` |
| `/delivery-hooks/admin-availability-enquiry` | POST | `enquire_admin_availability(p_rest_ref_list)` | `admin_availability_enquiry_hook()` |
| `/delivery-hooks/close-threads` | POST | `job_close_thread()` | `close_threads()` |
| `/delivery-hooks/notify-food-ready-for-pickup/{recipient}` | POST | Restaurant admin agent | `notify_food_ready_for_pickup()` |
| `/delivery-hooks/check-rider-allocation-status/{order_number}` | GET | External services | `check_rider_allocation_status()` |
| `/location-hooks/null-or-outdated-location` | POST | `job_null_or_outdated_location()` | Location hooks router |
| `/thread-hooks/run-system-message` | POST | Operational support | `run_system_message()` |

---

*End of Delivery Process Documentation*


### Rider exit guard

Before pickup, a rider request to cancel or close requires a confirmation button tap. After pickup, the agent refuses and alerts overwatch on every request; the rider thread remains open. A simultaneous pickup and cancellation is guarded on both sides: `dispatch_cancel_before_pickup` checks the status inside its UPDATE and `verify_restaurant_confirmation_code` only marks 'pickedup' while the dispatch is 'assigned' (the SQL change is in the file; live apply is an owner gate).

The agent verifies the tap and its confirmation token. A confirmed [pre-pickup cancellation](../GLOSSARY.md#dispatch-and-availability) reopens dispatch and closes the rider thread at once; the reason is a later button tap. If the agent cannot read the dispatch status, it asks the rider to retry. See [ADR 0012](adr/0012-rider-threads-follow-dispatch-assignments.md) for thread ownership and [job_exit.py](../ordelo/job_exit.py) for the guard.
