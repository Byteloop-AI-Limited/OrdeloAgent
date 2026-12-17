# Ordelo Agg chat: let the model see (and write) event messages

Status: decided and implemented (uncommitted), 17 Dec 2026, on top of `feature/day1-bugs`.

**Owner decision (17 Dec 2026):** option B. The Ordelo Agg agent sees the customer's delivery code, because the
customer must be told it and may ask again. The rider agent may know about the code but must never tell the rider
(rule unchanged). Follow the existing pattern: the LangGraph agent sends all updates; plain-message and callback
handlers stay the entry points.

**Implemented** (restaurant-agents `apps/ordelo_agg`):
- `progress.py`: the combined rider-found update and the late release (`_late_code`) are agent event runs
  (`update_customer` only) with the code wording and `DELIVERY_CODE_FACT` in the event SystemMessage; fixed wording
  is sent and recorded when no send was attempted. The late code is no longer stored in `private_details`.
- `send.py`: `ThreadedSender(required=(code, line))` appends the code line if the model's text drops the code.
- `graph.py`: prompt lets the agent repeat a delivery code a system message gave in this chat (else: order page);
  `send_private_details` records check code / details / private link sends without their values (`PRIVATE_NOTES`).
- Tests: `test_day1_phase2.py` (agent run, appended code, fallback, late release), `test_conversation.py`.
- Docs: ADR-0029 amendment, `docs/ordelo_whatsapp_support.md`, OrdeloAgent `docs/ordelo-wa-operations.md`.
- Not done from the proposal below: steps 2 (recording menu/fallback sends) and 5 (resend tool; not needed now
  that the agent has the code in its history, while the history holds it: last 40 messages).

The proposal as first written follows.
Code: `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/`.

## Goal

When a customer later asks "has a rider been found?", "did you send my code?" or "what's my code?", the model
can answer from the chat history. Run the model for as many sends as is safe.

## What the model sees today

The model reads the last 40 checkpoint messages plus, on a customer turn with an open order, fresh order facts.
A send that is not written back as a message is invisible to it.

| Send | Who writes it | Recorded for the model? |
|---|---|---|
| Order progress update (accepted, picked up, delivered…) | model via `update_customer`, fixed-text fallback | yes |
| **Rider found + delivery code (combined)** `progress.py:465` | code | **only "Rider update sent with the delivery code."**: no rider text, no order, no time |
| **Late delivery code** `_release` → `release` node `graph.py:1273` | code | **no** (only a start note when the chat was just started) |
| Check code / order details / private order page (`private_send`) | code | **no** |
| Payment receipt (redeem, first event) | code | yes, full text |
| Instructions-seen line | code | yes |
| STOP / opt-out / clarify | code | yes (short note) |
| Menu card, location request, browse towns, "order in progress" refusal (`send_menu`, `validate_menu`) | code | **no** |
| Check status fallback when the model fails `runner.py:185` | code | **no** |
| "Something went wrong" `runner.py:205` | code | no (turn failed) |
| Consent question (stale chat) | model tool | yes (tool result) |
| Hold card, `/reset`, `/debug` | code, outside any thread | no, by design |

So the main fix is recording, not routing: the rider-found text, the late code and the private sends are the
holes the goal hits.

## The constraint

The delivery code must not enter the model input, the checkpoint messages or the logs. This was required by
ADR 0029 decision 6 and by day-1 bug 4 / R6.2, and checked live in C3.
Sending the digits to the model would reverse that, and that decision belongs to the owner.

Existing exception: `_release` writes the late code into `state.private_details`, which is saved in the
checkpoint (not in messages, so not sent to the model). It predates day 1 but contradicts "no code in
checkpoints" and should be cleared after the send.

## Proposed changes (lowest risk first)

1. **Record every code send, with the code masked.** No change to who writes the message.
   - Combined rider-found: record `Already sent to the customer: <order> · <rider text> Your delivery code is
     [withheld]…` instead of the bare note. Include the same `Order event (...)` facts the model-path records.
   - `release` node: return a masked `Already sent to the customer:` message for `handover_code`, `check_code`,
     `summary` (details masked or summarised) and `order_page` ("private order page link sent").
   - Clear `private_details[order][kind]` after a successful send (fixes the checkpoint exception above).
   - Tests: the masked text appears in history; the digits appear nowhere in the checkpoint, `last_update_text`
     or logs (extend `test_day1_phase*.py`).
2. **Record the other unrecorded sends**: menu card / location request / refusal (`send_menu`), the check-status
   fallback, so the model knows a menu link or status was already sent.
3. **Prompt rule**: when history shows a delivery code was sent, say so and point to that message; never
   state or guess the digits.
4. **Route the rider-found message through the model (placeholder).** The event turn binds `update_customer` as
   now; the instruction says to include `{delivery_code}` exactly once. `ThreadedSender` substitutes the digits
   after the model step, just before the provider call; history, `last_update_text` and logs keep the
   placeholder form. If the placeholder is missing or appears twice, or the model fails or times out (20 s),
   send the current fixed combined text. The send can now take up to 20 s longer.
   The late code release (already up to ~63 s of retries) stays a fixed send and is only recorded (step 1).
5. **"What's my code?" → a resend tool** (optional, larger). Model tool `resend_delivery_code(order_number)`
   sends the code itself and returns only "sent" / "not available" to the model. Needs a **new SQL RPC**:
   `ordelo_wa_handover_claim` is once-only, so nothing can re-read the code today. The RPC must check the
   destination matches, the subscription is open and not stopped, sharing was allowed (entry-linked bindings),
   and the dispatch is still before delivery. Rate-limit it. Migration + live apply + OA tests.

Keep deterministic (record only): STOP / opt-out (must work with no model), token redeem and the ME check code
(one-use), hold card and operator commands (no thread), the menu fast path (button taps should not wait on the
model; recording is enough).

## Decision for the owner

Does the delivery code ever reach the model?
- **A (recommended): never.** Steps 1–4 (and 5 if wanted): the model knows the code was sent and writes the
  message, digits filled in afterwards.
- **B: yes.** Simplest. The model sees and can repeat the code. Reverses ADR 0029 decision 6 and R6.2. Codes go
  to the LLM provider and into checkpoints, and the model can misquote digits.

## Verification

Offline: RA phase tests + new tests above, `ruff`. Live (verify-test-order-local-setup, STRK in test mode):
updates on with sharing on, then in WhatsApp ask "has a rider been found?" and "what's my code?", then check
the reply, the checkpoint messages and the logs for the digits.
