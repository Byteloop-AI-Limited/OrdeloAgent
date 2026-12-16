# Close collection threads after the "ready to collect" message

Status: implemented locally 16 Dec 2026 (restaurant-agents branch `feature/close-collection-threads`, OrdeloAgent
`release/16-dec`); uncommitted, SQL not applied live, not deployed. Repos: OrdeloAgent (SQL), restaurant-agents (Ordelo WA peer, `apps/ordelo_agg`).

## 1. Problem

Order BNAT-PUXU-30 (Burger Nation, collection) was sent "Your order will be ready to collect at 14:26 UK time." at 14:06. Its
Ordelo WA chat was still open at 16:21. The customer said "hi" and got an in-progress reply.

Why: the peer's LangGraph checkpoint keeps `retain_thread = true` while any linked order is "open"
(`graph.py:order_record`, `open` = paid and not delivered, collected or cancelled). A collection order often never reaches
`collected`, because the staff button is optional and the two-hour auto-collected job is not live. The stale-thread job
skips a thread whose latest root checkpoint has `retain_thread = true`, so the chat stays open until the 24-hour cap.

## 2. Owner decisions (grill session, 16 Dec 2026)

| # | Question | Decision |
|---|---|---|
| D1 | When does a collection order stop keeping the chat open? | A one-off flip after the message is sent. No change to `order_record()`'s `open` rule. |
| D2 | Which messages trigger the flip? | The "ready to collect at HH:MM" message **and** the later "Your order is ready to collect." message. |
| D3 | Can a later event re-retain a released order? | No. Mark the linked order `released`; `retain_orders()` skips released orders. |
| D4 | Wording | `… For any further updates, please call <Restaurant name> on <phone>.` |
| D5 | No valid phone | Use the generic line `… For any further updates, please contact the restaurant.` The chat still closes. |
| D6 | Where the wording appears | The pushed order-event message only. Status replies (`ordelo_wa_status`), invitation redemption and `label()` are unchanged. |
| D7 | Phone source | Add top-level `restaurant_name` and `restaurant_phone` keys to `ordelo_wa_order_event_claim`. |
| D8 | One-order-per-chat gate (ADR 0030) | Once released, the chat may start a new order immediately (`in_progress` becomes false). |
| D9 | Plan location | This file. |
| D10 | O1: inactivity notice after release | Keep `INACTIVITY_CLOSED` unchanged. |
| D11 | Missing `public_phone` for live collection restaurants | Owner agrees to check and fill it in before relying on the call line. |

Target text, for example:

> Your order will be ready to collect at 14:26 UK time. For any further updates, please call Burger Nation on 01689 123456.
>
> Your order is ready to collect. For any further updates, please call Burger Nation on 01689 123456.

## 3. Code map: as is

### 3.1 How an order event reaches the customer

```
OrdeloAgent DB                                   restaurant-agents (apps/ordelo_agg/src/ordelo_wa_agent)
──────────────                                   ──────────────────────────────────────────────────────
takeaway_summary pickup/ready_at/status
  → order_progress(n) milestone                   (notifications/order_progress.sql:150-175)
  → ordelo_wa_stage_order_events → ticket
  → POST /order-event-wake  ─────────────────────→ app.py:278-281  schedules Progress.order_event(ticket)
                                                   progress.py:299-310  settle 4 s, claim under _event_lock
ordelo_wa_order_event_claim(p_ticket) ◀──────────  progress.py:306
  (ordelo_wa_progress.sql:635-763)                 progress.py:347-467  _order_event:
  returns result, ticket, subscription_id,           :367-372  version guard, order_record(), retain_thread=retain_orders()
  order_number, version, milestone, events,          :392-414  optional payment receipt (persist_only run)
  update_due, destination, town,                     :415-424  text = label(milestone, pickup=_wall(milestone)); multi-order prefix
  previous_thread_id, customer_name                  :425-438  model run: update_customer "with this wording unchanged"
  || routing (chat_thread_id, thread_started)                   (paid start: "greet, acknowledge payment, state status")
                                                     :439-451  fallback send of `text` if the model attempted nothing
                                                     :452      accepted = sender_adapter.returned
                                                     :459-464  terminal milestone: persist_only release of current-order pair
ordelo_wa_order_event_finish(ticket, accepted) ◀─  :467 (finally)
```

### 3.2 Wording

| File:line | Role |
|---|---|
| `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py:55-67` | `_LABELS`, including `ready_for_collection` → "Your order is ready to collect." |
| `progress.py:75` | `READY_AT = "Your order will be ready to collect at {time}."` |
| `progress.py:131-148` | `label()`: a collection order in `accepted`/`preparing` with a pickup time → `READY_AT` |
| `progress.py:222-224` | `_wall()` appends " UK time" to a valid `HH:MM` milestone pickup |
| `progress.py:195-204` | `restaurant_contact(details, public_phone)` validates a phone (≤20 chars, ≥7 digits, `+()-` and spaces) |
| `progress.py:263-297` | `Progress.status()`: status replies use `label()` and expose `restaurant_contact` (unchanged by this plan) |
| `graph.py:204-208` | System prompt: event turns call `update_customer` once with the supplied wording |
| `graph.py:268,292-295` | Support prompt: offer a known restaurant phone; examples (unchanged) |
| `support_tools.py:94-108` | `collection_status` comes from the status `reply` (unchanged; status wording is out of scope) |

### 3.3 Retention and closure

| File:line | Role |
|---|---|
| `graph.py:77` | `TERMINAL = {"delivered","collected","cancelled"}` |
| `graph.py:307-312` | `LinkedOrder` TypedDict (order_number, milestone, version, …, flags) |
| `graph.py:319` | `AgentState.retain_thread: bool` (checkpoint channel the stale job reads) |
| `graph.py:380-391` | `order_record()`: rebuilds the whole record and its `flags`, including `open` |
| `graph.py:394-397` | `retain_orders()`: any open, paid linked order → true |
| `graph.py:399-402` | `in_progress()`: `retain_thread is True` and an open order (menu block, `/entry-status`) |
| `graph.py:630-643` | STOP clears `linked_orders` and `retain_thread` |
| `graph.py:1080-1086` | Invitation redemption: adds a record if absent, recomputes `retain_thread` |
| `progress.py:367-372` | Order event: **replaces** the record via `order_record()`, recomputes `retain_thread` |
| `progress.py:459-464` | Terminal event: persist_only `retain_thread=retain_orders(orders)` |
| `progress.py:555-560` | Private-details start: adds a record if absent, recomputes |
| `runner.py:218-239` | `stale_turn`: SQL `stale()` recheck; `idle_cap` closes silently; returns while `retain_thread is True`; pending STOP or consent cards keep the chat open; else a stale model turn |
| `graph.py:805-817` | `terminate_conversation`: `ordelo_wa_thread_close`, then `INACTIVITY_CLOSED` if the chat had a customer message |
| `messages.py:17` | `INACTIVITY_CLOSED = "We're ending this chat due to inactivity. Send us a message any time to start again."` |
| `app.py:257-260` | `/entry-status` → `in_progress` (ADR 0030 one-order gate) |
| `app.py:289-296` | Stale candidate hook from the DB job |
| `OrdeloAgent/ordelo_datamodels/agent_threads/job_terminate_stale_active_threads.sql:72-131` | Selector: `ordelo_wa_thread_close_due` (idle > `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES`, default 10, and past `ORDELO_WA_CHECKOUT_GRACE_MINUTES`, default 15) and latest root checkpoint `retain_thread` not JSON true; or ≥24 h idle (cap) |
| `job_terminate_stale_active_threads.sql:276-292` | pg_cron `jobTerminateStaleActiveThreadsNew`, every minute |
| `ordelo_datamodels/agent_threads/ordelo_wa_threads.sql:63-135,196-220,233-321` | `for_turn` (only inbound turns touch `last_access_dtts`), `close`, `close_due` |
| `ordelo_datamodels/agent_threads/job_close_thread.sql` | Legacy row-column job; excludes ORDELO_WA. **Not involved.** |
| `utils_common/thread_management/thread_handler.py:120` | Legacy row `retain_thread()`; **not** the peer's retention. Do not use. |

### 3.4 Phone source

| File:line | Role |
|---|---|
| `OrdeloAgent/ordelo_datamodels/core/restaurant_master.sql:84-85,121,139` | `public_phone text` (customer-facing, nullable, never an admin number); `rest_name text NOT NULL` (:92) |
| `notifications/ordelo_wa_progress.sql:463,496,500` | `ordelo_wa_status` adds `restaurant_phone` via `LEFT JOIN restaurant_master rm ON rm.rest_ref = split_part(order_number,'-',1)` |
| `notifications/ordelo_wa_progress.sql:744-763` | `ordelo_wa_order_event_claim` return object: no phone or name today |
| `notifications/ordelo_wa_progress.sql:7-11,36-37,87` | Header: live-apply log, claim keys, caller map |

## 4. Design

### 4.1 SQL (OrdeloAgent): two claim keys

In `ordelo_wa_order_event_claim`, add to the `jsonb_build_object(...)` (`ordelo_wa_progress.sql:744`):

```sql
'restaurant_name',  (SELECT rm.rest_name    FROM restaurant_master rm WHERE rm.rest_ref = split_part(binding.order_number, '-', 1)),
'restaurant_phone', (SELECT rm.public_phone FROM restaurant_master rm WHERE rm.rest_ref = split_part(binding.order_number, '-', 1)),
```

- These keys are top level and outside `milestone`, so `SNAPSHOT`, `sent_state` and the `due` comparison don't change and
  de-duplication is unaffected. They are JSON null when there is no row or no number.
- Only `CREATE OR REPLACE FUNCTION` changes: no table DDL and no grant change (the function keeps its existing
  `REVOKE`/`GRANT`, `ordelo-wa-operations.md:165-170`).
- Header: add a dated "applied live" line (7-11), extend the claim keys at 36-37 to "town, previous_thread_id,
  customer_name, restaurant_name and restaurant_phone (nullable)", and add `core/restaurant_master.sql (claim name/phone)`
  to the dependency line (52-56).
- Backward-compatible both ways: the old peer ignores the new keys, and the new peer treats missing keys as no phone (D5).

### 4.2 Peer wording (restaurant-agents `progress.py`)

New constants and helper next to `READY_AT`. `READY_AT` and `label()` stay unchanged, per D6:

```python
CALL_RESTAURANT = " For any further updates, please call {name} on {phone}."
CONTACT_RESTAURANT = " For any further updates, please contact the restaurant."

def collection_contact(claim: dict) -> str:
    """D4/D5: the restaurant's validated public phone from the event claim, else the generic line."""
    contact = restaurant_contact(None, claim.get("restaurant_phone"))
    if not contact:
        return CONTACT_RESTAURANT
    name = str(claim.get("restaurant_name") or "").strip()[:60] or "the restaurant"
    return CALL_RESTAURANT.format(name=name, phone=contact["phone"])

def releases_collection(milestone: dict, text: str) -> bool:
    """D2: the two collection messages that release the chat."""
    if milestone.get("collection") is not True:
        return False
    state = milestone.get("state")
    return state == "ready_for_collection" or (state in _KITCHEN_STATES and text.startswith(READY_AT.split("{")[0]))
```

`releases_collection` is true only when the rendered text is the ready-at sentence. A collection `accepted` with no pickup
says "The restaurant is preparing your food." and does **not** release. Prefer a direct check
(`state in _KITCHEN_STATES and _wall(milestone)`) to the prefix test if it reads more clearly. Both forms are equivalent.

In `_order_event`, after `text = label(...)` (`:417`) and **before** the multi-order prefix (`:418-419`):

```python
release = releases_collection(milestone, text)
if release:
    text += collection_contact(claim)
```

`history` and the fallback both use `text`, so the model is told the exact wording and the fallback sends it.

### 4.3 Paid start on a fresh thread

If the first chat has already closed, the later `ready_for_collection` event opens a new thread (`thread_started = true`,
`paid_start = true`, `progress.py:377-378`). The instruction at `:431-434` then becomes "greet, acknowledge payment, state
the status", and the model may drop or reword the contact sentence. Fix: when `release` is true, add to the paid-start
instruction "and include this sentence verbatim: <contact sentence>". The fallback (`:440-444`) already uses `text`, so it
includes the sentence.

### 4.4 The flip (D1-D3)

1. **`released` survives record rebuilds.** `order_record()` replaces the whole record, so a later not-due or
   `ready_for_collection` event would wipe a plain flag. Add a keyword argument and pass it at every call site:

   ```python
   def order_record(order_number, milestone, version=0, subscription_id=None, *, released=False) -> LinkedOrder:
       ... "flags": {..., "released": released}

   def retain_orders(orders):
       return any(o["flags"]["open"] and not o["flags"].get("released")
                  and o.get("milestone", {}).get("state") != "awaiting_payment" for o in orders.values())
   ```

   - `progress.py:371`: `released=orders.get(order_number, {}).get("flags", {}).get("released", False)`.
   - `graph.py:1085` and `progress.py:559` only add a record when it is absent, so they keep the default `False`.
   - Old checkpoints have no `released` key; `.get("released")` reads it as false.
   - `in_progress()` (`graph.py:399-402`) goes through `retain_orders()`, so it becomes false for a released order (D8).
     `open_order()` and `tracked_order()` still see the order as open, so status replies and Track order keep working
     until the thread closes.

2. **When the flip happens.** Only when all of these hold: `release` is true, `claim["update_due"]` is true, and the send
   returned (`accepted` is true from `sender_adapter.returned`, or the fallback send at `:445` did not raise). There is
   no flip on a failed or ambiguous attempt (the ticket finishes unconfirmed, the chat stays retained until `collected` or
   the cap), on a not-due record, or on a version replay (`:368-369` returns first).

3. **It is the ticket's last checkpoint write.** The update at `:372` writes `retain_thread=True` during the event run, so
   the flip must come after the run and fallback. Mirror the terminal block (`:459-464`):

   ```python
   if release and claim["update_due"] and accepted:
       orders[order_number] = {**orders[order_number],
                               "flags": {**orders[order_number]["flags"], "released": True}}
       await runner.run(RunContext(sender, thread_id), persist_only=True,
                        state_update_dict={"linked_orders": orders, "retain_thread": retain_orders(orders)})
   ```

   `retain_thread` is then false unless another open, unreleased order is linked to the chat (D3).

4. **The current-order pair** (`order_number`, `reply_to_msg_id`) is kept, so a "hi" before closure still quotes the receipt.

### 4.5 What the customer sees (expected sequence)

1. 14:06: "Your order will be ready to collect at 14:26 UK time. For any further updates, please call Burger Nation on …"
   The checkpoint now has `retain_thread = false`.
2. `last_access_dtts` moves only on inbound messages. The every-minute cron selects the thread once
   `now > max(last inbound + 10 min, last checkout activity + 15 min grace)`. In practice that is about 1-15 minutes after
   the message.
3. The peer's `stale_turn` checks again. If a marketing-consent question is due it sends that first and closes on a
   later pass; otherwise `terminate_conversation` closes the thread. `INACTIVITY_CLOSED` is sent only if the chat
   contains a customer message.
4. A later "ready to collect" event opens a new thread (paid start). It greets, states the status, adds the contact
   line, releases, and closes the same way.
5. A "hi" after closure starts a fresh thread with the menu, because no order is in progress.

**Owner question O1 (decided 16 Dec 2026: keep the notice):** a chat with a customer message gets "We're ending this chat due to inactivity…" a few minutes
after "ready to collect at". Keep it, or suppress it for released collection chats? Suppressing it would need a flag in
`terminate_conversation`. Decision: keep it; `terminate_conversation` is unchanged.

## 5. Change list

### OrdeloAgent

| File | Change |
|---|---|
| `ordelo_datamodels/notifications/ordelo_wa_progress.sql` | Claim keys (4.1); header lines 7-11, 36-37, 52-56 |
| `tests/sql/test_ordelo_wa_order_event_sql.py` | Claim returns `restaurant_name`/`restaurant_phone`; null when `public_phone` is NULL; null with no `restaurant_master` row; `milestone`/`due` unchanged |
| `tests/sql/minimal_schema.sql` | Make sure `restaurant_master` has `rest_name` and `public_phone` (add if missing) |
| `docs/ordelo-wa-operations.md` | Section 1 row for `ordelo_wa_order_event_claim` keys; lifecycle note (around 178-182) on the release of collection chats |
| `plans/ordelo-wa-conversation/thread-resolution-and-retention.md` | Retention rule: collection orders are released after the ready-at or ready message (link to this plan) |
| `plans/ordelo-wa-conversation/in-progress-chat-fixes.md` | Note the wording change to the collection event (owner wording table) |
| `ordelo_datamodels/guide_content.json`, catalog | Regenerate with `python scripts/datamodels/build_guide.py`; never edit by hand |

### restaurant-agents

| File | Change |
|---|---|
| `apps/ordelo_agg/src/ordelo_wa_agent/progress.py` | `CALL_RESTAURANT`, `CONTACT_RESTAURANT`, `collection_contact()`, `releases_collection()`; `_order_event` edits (4.2-4.4); module docstring: the order-event flow lists the release step and the new claim keys |
| `apps/ordelo_agg/src/ordelo_wa_agent/graph.py` | `order_record(..., released=)`, `retain_orders()` skips released; docstring line 21 |
| `apps/ordelo_agg/tests/test_progress.py` | `:156` fallback text now ends with the contact line (the claim fixture at `:142-145` gains name/phone); `label()` cases at `:26,:34` unchanged |
| `apps/ordelo_agg/tests/test_order_event_run.py` | New cases (section 6) |
| `apps/ordelo_agg/tests/test_entry_status.py`, `tests/test_in_progress.py` | A released collection order is not in progress |
| `docs/adr/0029-…` and `0030-ordelo-one-order-in-progress-per-chat.md` | Amendment: collection orders are released after the ready message; the gate opens at release |
| `apps/ordelo_agg/DEPLOYMENT.md:246-261`, `docs/ordelo_whatsapp_support.md:117-129` | Lifecycle text |

## 6. Tests (restaurant-agents `tests/test_order_event_run.py` unless stated)

1. Collection `preparing` with pickup, due, model sends: the text has the call line, `flags.released` is true and `retain_thread` is false.
2. Same, but the model attempts nothing and the fallback sends: same outcome; the fallback text has the call line.
3. Send raises (ambiguous): no release, `retain_thread` stays true, finish `p_accepted=False`.
4. Not-due record of a ready-at milestone: no release.
5. Collection `accepted` without pickup ("preparing your food"): no contact line, no release.
6. `ready_for_collection` due: the text is "Your order is ready to collect." plus the contact line, and it releases.
7. `released` survives: ready-at (released), then a not-due event v2, then `ready_for_collection` v3 → `released` stays true and `retain_thread` stays false after each.
8. Another linked delivery order is open: release marks the collection order, `retain_thread` stays **true**; after the delivery is delivered it becomes false.
9. No `restaurant_phone` key (old SQL) and an invalid phone (`"call us"`): generic line, still releases.
10. Phone valid, `restaurant_name` null: "…please call the restaurant on <phone>."
11. Paid start on a fresh thread (`thread_started`) for `ready_for_collection`: the instruction includes the contact sentence verbatim; the fallback includes it.
12. Delivery milestones (`rider_assigned` with pickup, `on_its_way`): no contact line, no release (regression).
13. `test_entry_status.py`: `/entry-status` is not `in_progress` for a chat whose only order is released.
14. Stale path (`runner.stale_turn`): with `retain_thread` false after release, the stale turn runs (not skipped).

OrdeloAgent: `pytest tests/sql/test_ordelo_wa_order_event_sql.py` against the throwaway DB (ordelo-sql-test-db skill),
`ruff check .`. restaurant-agents: the `apps/ordelo_agg` pytest suite.

## 7. Rollout order

1. Read `docs/to-do.md` lines 332-335 first:
   - apply with `SET LOCAL lock_timeout = '3s'` inside `BEGIN … COMMIT`, retrying once no `pg_dump` is running (no session `SET` over the pooler);
   - never re-apply an old committed `ordelo_wa_progress.sql`; apply only the changed `ordelo_wa_order_event_claim` function from the current file.
2. Apply the SQL to test, then prod (owner approval for the live write). Run `python scripts/datamodels/drift_check.py`
   and `python scripts/datamodels/build_guide.py`.
3. Deploy restaurant-agents (`ordelo-wa-agent` on Fly, port 3101 locally). It is safe in either order thanks to D5, but
   SQL first means the first released message already carries the phone.
4. Check `restaurant_master.public_phone` is set for live collection restaurants (BNAT at least); otherwise customers get
   the generic line. Use the ordelo-restaurant-update skill or the owner to fill it in. Reading it is a database-operations
   query.
5. Live check with the verify-test-order-local-setup skill: a TEST3100 collection order, accept with a pickup time in
   Telegram, and confirm in WhatsApp Web:
   - the message text;
   - checkpoint `retain_thread=false` (`/state` operator command or `get_latest_state`);
   - the thread closes within the stale window;
   - a new order can start from the chat straight away.

Rollback: redeploy the previous peer image. The released flag is then ignored, because old `retain_orders()` reads `open`
only, and chats retain as before. The SQL keys are harmless to leave in place.

## 8. Risks and notes

- The model may paraphrase the sentence on a normal turn. The fallback covers "attempted nothing" only. Existing behaviour
  is the same for all event wording (the instruction is "unchanged"); test 1 checks the text the model was given.
- While the chat is still open after release, a customer "where's my order?" reply still says "ready to collect at 14:26
  UK time." with no phone line (D6). The model can offer `restaurant_contact` from status.
- A released order whose event fails to send stays retained, as today, until `collected` or the 24 h cap.
- Multiple-order chats are rare (ADR 0030 gate). After release (D8) a second order can share the thread; D3 keeps the
  released order from holding it open.
