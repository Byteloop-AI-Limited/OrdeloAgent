# Ordelo chat: the order follows the customer's current thread; SFCS retention

> **16 Dec 2026, planned:** [Collection release](close-collection-threads.md) releases a linked order after a due ready-at or ready message send returns; other unreleased orders can still retain the chat. The inactivity notice stays. Deployment is pending.

> **14 Dec 2026: Unpaid events do not create threads or retain chats; paid claims can start a chat with a receipt and greeting. Checkout grace now extends the close deadline; old unpaid-retained checkpoints release only at the 24-hour cap. See [ADR-0033](../../../restaurant-agents/docs/adr/0033-ordelo-unpaid-checkouts-not-chat-orders.md).**

Owner decisions, 8 December 2026 (grilling session). Recorded in restaurant-agents
`docs/adr/0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md` (amendment of 8 December 2026) and the
terms in [GLOSSARY.md](GLOSSARY.md) (Retained thread, Idle period, Idle cap, Customer's current chat thread,
Order-only thread, Inactivity notice).

## Problem

A link-issued chat can idle out before the customer pays. Every order event and details claim for that order
then targets the closed thread and is dropped: no "payment confirmed", no rider updates, no handover code.
Holding chats open for links (A6(b) unused link, 2 h; then the claimed-checkout rule) kept every chat open
for hours and still missed slow checkouts.

## Decisions

| # | Decision |
|---|---|
| 1 | One shared SQL helper resolves the thread for **all four** sending claims: `ordelo_wa_order_event_claim`, `ordelo_wa_rich_claim`, `ordelo_wa_private_link_claim`, `ordelo_wa_handover_claim`. |
| 2 | Both link-retention rules are removed (unused link; claimed checkout via `web_session_meta`). |
| 3 | **No stored chat thread (option B).** Each claim resolves the thread from the subscription's `destination` at claim time: the phone's active ORDELO_WA thread, else a new one, under the allocator's per-phone advisory lock (same logic as `ordelo_wa_thread_for_turn`). `chat_thread_id` columns/params stop being read and are **marked for cleanup**, not dropped in this pass. |
| 4 | A thread started by a claim begins with the order: `welcomed = True` plus one SystemMessage ("This conversation started from an update on order {n}; the customer's earlier chat is in a closed thread"), then the usual milestone message. No greeting, no `wa_name`. |
| 5 | Retention = SFCS checkpoint rule: the stale job reads `retain_thread` for ORDELO_WA exactly as for restaurants. The peer sets it true while any linked order is not `delivered`/`collected`/`cancelled` (`retain_orders`, already in `graph.py`); STOP clears it (already in `graph.py`). No ORDELO_WA-specific retention SQL. |
| 6 | **24-hour idle cap**: an ORDELO_WA thread idle ≥ 24 h is stale whatever `retain_thread` says. That close is silent: no model call, no inactivity notice, no consent card. |
| 7 | Normal idle close (timeout, not retained, < 24 h): inactivity notice only if the thread has a customer message — `any(isinstance(m, HumanMessage) for m in state["messages"])` (callback taps count; they are recorded as HumanMessages). Consent rule unchanged (`ordelo_wa_consent_due`, per phone). |
| 8 | Idle timeout stays `ordelo_config` `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES` via `public.ordelo_wa_stale_minutes()` (default 10). **Already applied to live 8 Dec 2026** (function only). |

## Current state (start of implementation)

- Live DB: ADR-0029 SQL applied 7 Dec (A6 with the 2 h unused-link rule; job still has literal `10`), plus
  `ordelo_wa_stale_minutes()` (8 Dec). Config row `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES = 10` exists.
- Repo files (uncommitted, ahead of live): the job file uses `ordelo_wa_stale_minutes()` and the claimed-checkout
  rule (`web_session_meta` join) — that rule is now superseded; the peer's `ThreadDatabase.stale()` calls
  `ordelo_wa_stale_minutes()`; `terminate_conversation` sends `messages.INACTIVITY_CLOSED` unconditionally.
- Nothing is committed in either repo. Do not commit unless the owner asks; never push.

## Work

### OrdeloAgent SQL (`ordelo_datamodels/`)

1. `agent_threads/ordelo_wa_threads.sql`: add a helper, e.g. `ordelo_wa_thread_for_destination(p_recipient text)
   -> jsonb {thread_id, started boolean}`, sharing the allocator body and lock with `ordelo_wa_thread_for_turn`.
   It must not touch `last_access_dtts` of an existing thread or supersede a pending marketing prompt (that is
   what `p_touch = false` means today — reuse, don't duplicate). REVOKE like its siblings. Fix the stale header
   (`HOW IT FITS`/`CALLED BY` still name the deleted `conversation.py`/`ConversationStore`; it is `runner.py`).
2. `notifications/ordelo_wa_progress.sql`:
   - The four claims call the helper with `destination` and return `chat_thread_id` = the resolved thread plus
     `thread_started`. Remove the `t.is_active` / `chat_thread_id IS DISTINCT FROM` gates (lines ~754-760,
     ~958, ~1118, ~1196 at time of writing). Keep every other guard (stopped, expired, progress enabled,
     version/supersede, secret consumption only when something is sent).
   - `ordelo_wa_stage_order_events`: drop the `s.chat_thread_id IS NOT NULL` gates (~600, ~691); stop writing
     `ordelo_wa_order_event.chat_thread_id` (make it nullable if it is NOT NULL, ~183).
   - `ordelo_wa_redeem_invitation`: stop storing/returning `chat_thread_id`; keep the signature for now (cleanup).
3. `ordering/ordelo_wa_entry.sql`: `entry_create`/`entry_subscribe` stop storing/copying `chat_thread_id`.
4. `agent_threads/job_terminate_stale_active_threads.sql`: ORDELO_WA joins the normal checkpoint `retain_thread`
   rule; delete the `peer_retained` subscription/entry/`web_session_meta` block; keep `ordelo_wa_stale_minutes()`
   for the idle period; add the 24 h cap: an ORDELO_WA thread with `last_access_dtts < now() - 24h` is eligible
   even if retained. Payload stays the SFCS body. Update the 13-section headers and comments everywhere.
5. Run `python scripts/datamodels/build_guide.py`.

### restaurant-agents peer (`apps/ordelo_agg/src/ordelo_wa_agent/`)

1. `progress.py`: take `chat_thread_id`/`destination` from the claim as now; drop the `owns_active` refusal (the
   claim resolved the active thread under the lock — keep `runner.locked(destination)`). When `thread_started`,
   seed per decision 4 in the same `persist_only` run (`welcomed=True`, the SystemMessage, no `wa_name`).
   Delete `ThreadDatabase.owns_active` if unused.
2. `graph.py`: the chat invitation tool (`ordelo_wa_redeem_invitation`, ~line 410) no longer passes or compares
   `chat_thread_id`. `links.py` (~92) stops passing `p_chat_thread_id`.
3. `runner.stale_turn`: if the thread is idle ≥ 24 h, close it with `threads.close` and return — no graph run,
   no send. Otherwise as today. `ThreadDatabase.stale()` keeps `ordelo_wa_stale_minutes()`.
4. `terminate_conversation`: send `INACTIVITY_CLOSED` only when the state holds a `HumanMessage`. Wrap the send
   so a send failure is logged, not raised (the thread is already closed).
5. Docs: `DEPLOYMENT.md`; ADR 0029 already amended — keep it accurate if the implementation differs.

### OrdeloAgent docs

`docs/ordelo-wa-operations.md` (retention, cap, thread resolution), `plans/ordelo-wa-conversation/agent-and-threads.md`
and `order-updates.md` (point to this plan), `GLOSSARY.md` already updated.

### Cleanup list (mark, do not drop in this pass)

Add these to `docs/to-do.md` under the Ordelo chat section, as a later cleanup migration:
- columns `ordelo_wa_entry.chat_thread_id`, `ordelo_wa_subscription.chat_thread_id`, `ordelo_wa_order_event.chat_thread_id`;
- parameters `p_chat_thread_id` on `ordelo_wa_entry_create` and `ordelo_wa_redeem_invitation` (drop old signature in
  the same transaction when removed — PostgREST resolves named args);
- A6(a)/(b) and claimed-checkout wording left in plans/docs;
- `thread.retain_thread` column note in the job header if still misleading.

## Tests

- SQL (`tests/sql/`, throwaway Postgres via the `ordelo-sql-test-db` skill): helper returns the active thread,
  creates one when none, never another phone's; each of the four claims delivers to a new thread after the stored
  thread is closed; staging works with no chat thread; job: retained ORDELO_WA thread skipped, unretained idle
  thread posted, thread idle 24 h posted even when retained, stale minutes read from config.
- Peer (`apps/ordelo_agg/tests/`): started-thread seeding (no greeting, `welcomed`), 24 h silent close (no model,
  no send), notice only with a HumanMessage, send failure tolerated, version guard unchanged.
- Known unrelated failures: restaurant-agents BNAT test; OrdeloAgent `test_restaurant_notices_script_sql` stage 0
  (x2) and `test_master_pymodels::get_admins` (check against clean HEAD before claiming they pre-exist).

## Live apply

The owner has pre-approved the live apply (8 Dec 2026): do not stop to ask. Dry run (rolled back) to check, then
commit straight away if the dry run is clean, in one transaction: `agent_threads/ordelo_wa_threads.sql`,
`notifications/ordelo_wa_progress.sql`, `ordering/ordelo_wa_entry.sql`,
`agent_threads/job_terminate_stale_active_threads.sql` (adapt the scratchpad `live_apply.py` pattern). Then check
signatures and that a re-apply inside a rolled-back transaction shows no difference. The local peer (`--reload`)
runs against live, so apply SQL and peer change together.

## Live verification (the agent runs these itself with the `verify-test-order-local-setup` skill; no go-ahead needed)

STRK TEST3100 only, two items. Window w-218 (WhatsApp tab + Telegram tabs), chat "Lohith Natwest", `wa_chat.py
--win w-218`. Mask `/o/` links and codes; never print the business number or invitation links.

1. **New thread on payment**: get a menu link, set the timeout to 3 min, let the chat close, then check out and
   pay. Expect a new thread, payment update with no greeting, `retain_thread` true, "where's my order?" answered.
2. **Retention + silent close**: drive the order to collected in Telegram. Expect `retain_thread` false, then
   a silent close after the timeout (order-only thread).
3. **Notice**: start a chat with a question, go quiet. Expect the inactivity notice (or the consent card when due).
4. **24 h cap**: tests only.
Then reset the timeout to 10. Evidence: job report counts, peer pane `fe01` free of errors, STRK-RDXU-35 (owner's
open order) held by its flag.
