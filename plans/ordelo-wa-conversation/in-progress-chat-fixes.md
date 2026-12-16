# Ordelo chat: in-progress order fixes (8 Dec 2026)

> **16 Dec 2026, planned:** [Collection events](close-collection-threads.md) append the restaurant contact sentence to pushed ready-at and ready messages only; status replies remain unchanged. Deployment is pending.

Status: **owner decisions taken 8 Dec 2026, ready to implement**. Source: live chat on STRK-FETT-22 / STRK-BAGV-24.
Analysis came from three Sonnet panes in Rex (now closed). The load-bearing line references below were spot-checked.

## Problems seen

1. An **Open menu** button is attached to every reply, even while an order is open. There is also no guard that stops a second order from being started while one is in progress.
2. Status replies have no link to the order page. Wording is inconsistent: the proactive card says "09:42 UK time", but the Check status reply says "2026-12-08 09:42 GMT".
3. The LLM explains its internal reasoning to the customer, e.g. "Since this is a collection order, a rider is not involved…".

## Fixes

### Fix 1: no Open menu while an order is in progress, and a guard against a second order

- Add `in_progress(state)` = `state.retain_thread is True`. **Owner decision: the guard uses `retain_thread` only, with no extra DB call.** The STOP and 24h-cap gaps are accepted (see Edge cases).
- **Seam 1, `text_reply`**: while an order is in progress, never attach Open menu. Attach Check status (plus the order-page button, see fix 2) instead.
- **Seam 2, `ConversationActions.menu()`** (one chokepoint for every menu path): while an order is in progress, send the refusal and return without sending a menu card. The refusal reuses the SFCS copy: "Of course — we just need to complete your current {delivery|collection} order first. Once it's finished, I'll be happy to help with that."
  - The paths this covers: the `send_menu_link` tool, `send_welcome_message(open_menu)`, the menu callback, typed "Open menu" / "Browse towns", a bare postcode, a location pin, and a tap on an old Open menu card.
- Narrow the `send_options` default so it never falls back to Open menu while an order is in progress.
- Add one PROMPT line as backup: "While an order is open, never offer a menu or start another order; answer about the current order only."
- Which states block: every non-terminal state, i.e. anything other than delivered, collected or cancelled (refunded counts as cancelled). That includes awaiting_payment and waiting_for_restaurant.

### Fix 2: order-page button on status replies, and the owner's wording

- **Order-page URL in state (owner decision).** The order status page is the page the customer lands on after checkout. It opens in WhatsApp's in-app browser, which already holds the order cookie.
  - When the order event that shows payment complete is claimed (`progress.py:176-196`), add the URL `{base}/town/{town}/orders/{order_number}` to the existing `state_update_dict` updates, e.g. `order_pages[order_number]`.
  - The button is sent only when that URL is in state. Otherwise the reply goes out as text with no URL button. No new RPC, no `/orders/find` fallback.
  - Implementation check: confirm the claim/milestone payload carries the town slug. If it does not, add it to the `ordelo_wa` progress claim in OrdeloAgent `ordelo_wa_progress.sql`, with the usual header cross-refs, `drift_check` and `build_guide`.
- A requested status reply (a Check status tap, or a status question to the model) is sent as a `send_url_card` with a "Track order" URL button and **no Open menu**.
- **Proactive milestone cards become link cards (owner decision).** Each card is the milestone text plus one "Track order" URL button. The [Check status] and [Stop updates] reply buttons are dropped; the card text ends "Reply STOP to stop updates." The existing STOP text flow handles opt-out.
  - When no order-page URL is in state yet, the card is plain text plus the STOP line.
- One time formatter: `HH:MM UK time`, with the date added only when it is not today. This replaces `timing._display` in the status path and changes the pin in `test_progress.py:64,67`.
- Wording by state:

  | State | Delivery | Collection |
  |---|---|---|
  | waiting_for_restaurant | Waiting for the restaurant to accept your order. | same |
  | accepted | The restaurant has accepted your order. We're assigning a rider and will keep you updated. | Your order will be ready to collect at HH:MM. |
  | preparing | The restaurant is preparing your food. The rider will collect it from the restaurant at HH:MM. | Your order will be ready to collect at HH:MM. |
  | looking_for_rider | The restaurant has accepted your order. We're assigning a rider and will keep you updated. (no time) | n/a |
  | rider_assigned | A rider has been assigned and the restaurant is preparing your food. The rider will collect it from the restaurant at HH:MM. | n/a |

  Revised by the owner on 8 Dec 2026 (live STRK-TUHF-26): a delivery kitchen starts cooking only once a rider is assigned (ADR 0015), so delivery says "preparing" from rider_assigned, not before. The peer waits 4 s (`progress.EVENT_SETTLE`) before claiming a wake, so an accept and its pickup-time write two seconds later send one update.
  | on_its_way | Your rider has picked up your order and will be with you shortly. | n/a |
  | ready_for_collection | n/a | Your order is ready to collect. |
  | delivered / collected / cancelled | keep current wording | keep current wording |

- Remove the "That estimate has passed." and "I don't have an arrival estimate yet." add-ons.
- **Owner decision: the LLM writes status replies under the fix 3 style rules.** `order_status` returns facts already formatted ("HH:MM UK time", mode, the state phrase from the table) so the model has nothing to reformat. The Check status tap path (`status_button`) stays deterministic and uses the same table.

### Fix 3: the prompt must not explain internal reasoning (owner instruction, no decision needed)

- Replace `graph.py:60` ("Restaurant pickup is different from delivery arrival. Say when an arrival estimate is unavailable.") with: "For delivery orders without an arrival estimate say only 'I don't have an arrival time yet.' Never mention riders or delivery for collection orders."
- Add a style block: one or two short sentences; state only the status and the next time the customer can act on; never explain why; never describe internals (riders for collection orders, dispatch, threads, tools, states); never mention what does not apply to this order.
- Reword strings that reach the model so they are written for the customer, not an operator:
  - `graph.py:737` "Tool failed… explain the failure" → "Apologise briefly and offer Check status."
  - The invite and code acks at `:572`, `:580`, `:585`.
  - Payment and elapsed-time facts: quote them only when the customer asks.

## Code map

Repo **restaurant-agents**. `P/` is `apps/ordelo_agg/src/ordelo_wa_agent/`.

| File:line | What it is | Change |
|---|---|---|
| `P/graph.py:44` | `TERMINAL = {delivered, collected, cancelled}` | Reuse in `in_progress` |
| `P/graph.py:56-80` | `PROMPT` | Fix 3 style block; fix 1 backup line; replace line 60 |
| `P/graph.py:88-104` | `AgentState` (`retain_thread`, `linked_orders`) | Read only |
| `P/graph.py:144-159` | `order_record`, `retain_orders` | Base for `in_progress` |
| `P/graph.py:191-198` | `text_reply`: adds Open menu unless `check_status` | **Seam 1** |
| `P/graph.py:215-262` | `menu()`: chokepoint for the URL card and the location card | **Seam 2**: refusal |
| `P/graph.py:293-298` | Existing private `/o/` order-link card | Unchanged; pattern reference for the URL card |
| `P/graph.py:372-411` | `send_welcome_message`, `send_menu_link`, `send_options` (default Open menu) | Narrow while in progress |
| `P/graph.py:469-470, 539-551` | Typed menu / postcode routing, forced welcome, plain-text fallback | Covered by seams 1 and 2 |
| `P/graph.py:621` | STOP clears `retain_thread` and `linked_orders` | Edge case (DB check) |
| `P/graph.py:681-700` | `status_button` node (Check status tap) | URL card, no Open menu |
| `P/graph.py:737` | Tool-failure message to the model | Fix 3 rewording |
| `P/progress.py:25-37, 84-88` | Milestone copy, `render()` with "HH:MM UK time" | New wording table |
| `P/progress.py:123-147` | `Progress.status` (GMT append, "has passed") | One formatter; add `reply` |
| `P/progress.py:176-196` | Order-event claim → `runner.run(..., state_update_dict=updates)` | Add `order_pages[order]` on payment complete |
| `P/progress.py:185-204` | Proactive card with reply buttons | Becomes a link card + "Reply STOP" line |
| `P/runner.py:166-171` | `state_update_dict` merge in the peer runner | Pattern used for the URL |
| `P/progress.py:224-229` | `details()` mints the private `/o/` link | Unchanged |
| `P/timing.py:116-117` | `_display` → `%Y-%m-%d %H:%M %Z` | Replace with HH:MM (+ day) |
| `P/menu_card.py:20-44` | `send_url_card` (`ButtonUrl`), `BUTTON_TITLE` | Reuse for the order-page button |
| `P/menu_navigation.py:38-40` | `validate_menu` (token match on an old card) | Must hit seam 2 |
| `P/messages.py:7-8` | Welcome "Tap Open menu" | Unchanged (no order) |
| `packages/restaurant-agent-runtime/.../rest_agent/specialist_lifecycle.py:71-150` | SFCS `SpecialistFlowView`, `retained_completion_first_message` | Reference / reuse the copy |
| `packages/restaurant-agent-runtime/.../agents/agent_harness.py:197-219` | SFCS menu-send block (`Command(goto=END)`) | Pattern reference |
| `apps/ordelo_agg/tests/test_progress.py:64,67,88`, `test_timing.py`, `test_conversation.py` | Wording pins and FakeModel conversations | Update; add guard tests |

Repo **OrdeloAgent** (only if the claim lacks the town slug):

- `ordelo_datamodels/notifications/ordelo_wa_progress.sql`: the progress claim payload (state map at `:349-376`). Add the town slug here, with header cross-refs, `drift_check`, `build_guide`, and a fake-RPC test.
- `ordelo_datamodels/agent_threads/job_terminate_stale_active_threads.sql:99,131-133`: reads the checkpoint's `retain_thread`. Unchanged.

Repo **restaurant-frontend**:

- `app/(web)/o/[token]/route.ts`: the bearer link.
- `app/(web)/town/[town]/orders/[orderNumber]/page.tsx:23-33`: the page needs a cookie.
- `lib/web/status.ts:30-95`: the web wording. Keep it aligned with the new table.

## Tests

- FakeModel tests, one per menu entry path while an order is in progress: tool, callback, typed text, postcode, pin, old card. Each asserts the refusal and that no menu card is sent.
- A test that `text_reply` while an order is in progress never sends Open menu.
- Check status → URL card, with no Open menu. A proactive card is a link card when the URL is in state, and text + STOP line when it is not.
- The payment-complete event writes `order_pages[order]` through `state_update_dict`.
- New wording per state and mode. One time format.
- Assert that PROMPT contains the style rules. Optional opt-in live-model eval: no "rider" for collection, no "since/because", at most 2 sentences.
- Live check with the `verify-test-order-local-setup` skill (TEST3100 delivery and collection orders in WhatsApp Web), after owner approval.

## Edge cases

- STOP clears `retain_thread` while the order is still open, so the menu is offered again. Accepted by the owner (retain_thread only).
- A new thread after the 24h cap or idle close starts with no `retain_thread` until the next order event. Accepted by the owner.
- A missed terminal event leaves `retain_thread` true until the 24h cap.
- Several open orders: any one of them blocks. The delivery/collection label comes from the open order.
- Web orders that were never linked to WhatsApp are invisible to the chat.
