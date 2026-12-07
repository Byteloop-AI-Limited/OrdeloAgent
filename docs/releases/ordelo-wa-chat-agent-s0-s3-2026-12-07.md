# Ordelo WhatsApp chat agent: S0–S3 local verification (7 December 2026)

Branch `feature/ordelo-wa-chat-agent` (OrdeloAgent, restaurant-agents). The peer ran locally on 3101 behind `rest-agent-test.ordelo.app`. Meta delivered inbound messages to the tunnel (`POST /` 200 in the peer log). The live Supabase database was used throughout. Phone numbers are omitted.

## SQL applied to live (guarded: no `pg_dump`, one transaction, `lock_timeout 3s`)

| UTC | Change |
| --- | --- |
| ~16:40 | Peer fences: `job_close_thread`, `job_terminate_stale_active_threads_new` (cron unchanged), `rider_thread_describe/touch/close` |
| ~16:55 | `thread.recipient` widened to `varchar(15)` (restaurant-agents `thread_recipient_width.sql`); `agent_threads/ordelo_wa_threads.sql` (allocator, close, partial unique index) |
| ~17:15 | `ordelo_wa_thread_current` |
| ~17:25 | `notifications/ordelo_wa_consent.sql`; `ordelo_wa_threads.sql` again (a new turn supersedes a pending prompt) |

Live ACLs were checked after each apply. The consent table and the hint table are owner-only. `ordelo_wa_dual_stop` is executable by `service_role` only. The thread and consent functions are executable by the owner only. `drift_check.py` needs the `vector` extension, which is not installed locally. Instead, the 9 thread and fence functions were compared against the repo files in a rolled-back transaction: no drift.

## WhatsApp Web (owner's peer chat)

| UTC | Action | Seen | Evidence |
| --- | --- | --- | --- |
| 17:07 | `hi` | One card: "Welcome to Ordelo…" + **Open menu** button + updates note | One `ORDELO_WA-<uuid>` row created; log `conversation created event=menu`; 3 checkpoints |
| 17:08 | `menu` | Same card | Same thread, `last_access_dtts` advanced; log `conversation resumed` |
| 17:20 | `Can I collect instead?` (no model keys) | Fixed card, once | Log `conversation resumed`; no model call |
| 17:21 | `where is my order?` | Deterministic status refusal | Status route, not the model |
| 17:27 | Consent card sent by a one-off rehearsal script on the live thread (idle trigger not built yet) | "Would you like to receive marketing messages from Ordelo?" with **Yes**/**No** | `ordelo_wa_consent_issue` → `issued`; message id bound |
| 17:27 | Tap **No** | "Understood. We won't send Ordelo marketing updates." | `choice=false`, `decided_at` set, prompt cleared; the thread closed (0 active); `consent_due` = `cooldown_no` |
| 17:28 | Tap the old **Yes** | "That choice has expired, so nothing was changed." | Row unchanged |
| 17:28 | `hi` | Card | A new thread (2 rows, 1 active) |
| 17:28 | `STOP` | "Done. You won't get Ordelo marketing messages or order updates from this chat." | `suppressed_at` set; 0 live subscriptions for the chat; the conversation was not closed |

**Note.** The owner's chat is now marketing-suppressed (STOP has no automatic expiry). A later live consent-card test on this number needs that row reset, and deleting it needs the owner's approval.

## Model follow-ups (shared LLMSettings, owner decision 7 December 2026)

| UTC | Action | Seen | Evidence |
| --- | --- | --- | --- |
| 17:31 | `Can I collect instead?` | "Yes, you can choose collection when placing your order—just pick your town and restaurant to see the options." on the **Open menu** card | Log `conversation resumed event=exchange` |
| 17:31 | `Do I need a postcode for that?` | "No postcode is needed for collection—just select your town and restaurant to order." ("that" resolved from stored context) | Checkpoint turns `event, user, assistant, user, assistant`; the chat number is not in the checkpoint |

## Idle close (owner decisions, 7 December 2026)

| UTC | Change or event | Evidence |
| --- | --- | --- |
| 18:00 | Dry run in a rolled-back transaction: `ordelo_wa_idle_threads(50)` returned 1 thread (the owner's chat, idle about 40 minutes, not held) | No side effects |
| 18:01 | Applied `agent_threads/ordelo_wa_idle.sql` and the peer branch of `job_terminate_stale_active_threads_new` | Cron unchanged (`jobTerminateStaleActiveThreadsNew` active, the old shim inactive). `ordelo_wa_idle_claim` is executable by `service_role` only; the other two functions by the owner only |
| 18:02 | First cron run with the branch | Peer log: `POST /conversation-idle-wake` 202, then `idle wake {'closed': 1}`. The chat was STOP-suppressed, so the thread was closed with no card (0 active peer threads) and no message reached the chat |

The **ask** path (an idle chat with consent due receives the Yes/No card) is not yet proven live on the owner's number, because that number is now STOP-suppressed. Peer tests and SQL tests cover it, and the card itself was proven live at 17:27.

**Ask path, proven live (owner approved deleting the consent row, 7 December 2026).** 18:28 the owner's single `ordelo_wa_marketing_consent` row was deleted (guarded to exactly that one row). 18:30 `hi` → menu card, thread created. 18:41:00 the cron's peer branch posted the idle thread; peer log `idle wake {'card_issued': 1}`; the row now has a live prompt (generation 1, message id stored, expires 19:41). The tap is the owner's.

## Private order-page link and delivery handover code (ADR-0027)

Applied `notifications/ordelo_wa_progress.sql` to live at 18:42 after a rolled-back drift check (no drift against the previous file) and dry run; fix re-applied at 19:00 (below). Orders: STRK TEST3100 ×2, simulated payment, kitchen accepted in Telegram, rider `lohithNwg` (second account).

| UTC | Action | Seen | Evidence |
| --- | --- | --- | --- |
| 18:45 | First order STRK-YYRN-30 | Auto-declined after STRK's 2-minute silence policy before the kitchen tap; the invitation was then refused | `auto_decline`; no subscription. Not a defect |
| 18:51 | STRK-VWZW-31 (delivery), kitchen Accept, invitation sent | "Updates are on… preparing… 19:21" | subscription active |
| 18:53 | Order page (checkout grant): new copy, **Send my order link to WhatsApp** | Chat: "Your Ordelo code for STRK-VWZW-31 is ••••••…" | check bound to grant 177 |
| 18:54 | Code typed on the page | Page: "Done. Your private order link is on its way…". Chat: summary, then "Your private order page for STRK-VWZW-31: https://…/o/•••" as separate messages | peer `kind=summary`, `kind=link` `provider_accepted=True`; `ordelo_wa_private` proof (grant 177); grant 178 full, `source_grant_id` set, expiry = binding expiry |
| 18:54 | Chat link opened | Full order page, no new chat-check offer | |
| 18:55 | Rider accepted (dispatch 1514); a second rider's offer is dispatch 1515 `unassigned` | "A rider has been assigned." but **no handover code** | **Defect:** the claim took the highest dispatch id (the other rider's open offer). Fixed: the current assignment is the latest assigned/picked-up dispatch (the summary check still rejects a redispatch); regression test added; applied 19:00 |
| 19:00 | Rider: picked up | "Your order is on its way.", then "Your delivery code for STRK-VWZW-31 is ••." | peer `deliver` then `kind=handover provider_accepted=True`; `code_dispatch_id` 1514. A manual replay of `/details-wake` sent nothing |
| 19:01 | Rider: delivered with that code | "Your order was delivered." No further code | summary `completed` |
| 19:02 | `stop updates` | "Done. You won't get order updates from this chat." | grant 178 expired by the trigger; grant 177 still valid; chat link → "That order link is invalid or has expired" |
| 19:02 | **Defect:** the checkout tab in the same browser lost access | Opening the chat link had replaced the order's one access cookie | Fixed: `/web/access/exchange` reports `chat_issued`; `/o/[token]` keeps a working full cookie when the incoming link is chat-issued |
| 19:08 | STRK-SAMY-32 (collection), same journey | Code, summary, link; no handover code (collection) | grant 180 chat-issued |
| 19:10 | Chat link opened in the browser holding the checkout cookie, then `stop updates`, then the checkout tab reloaded | Checkout tab still shows the order ("Ready around 19:37"); the chat link → invalid | grants: 179 valid, 180 expired |

Not proven live: the terminal-order offer (a finished order with a still-live binding and no proof; covered by backend and frontend tests), and a redispatch on a chat-granted page (SQL and view tests). Leftover: STRK-SAMY-32 is at `preparing` (collection, Ready not pressed).

**Older order pages stay summary-only (19:14–19:15).** The S3 order page on `origin/dev` still promises "Your address and delivery code stay on this page", and its backend calls the two-argument `ordelo_wa_rich_start`. Because `ORDELO_WA_APP_URL` points at the local peer, a check started there would have received the new link and code. The new privileges are now opt-in per check: `ordelo_wa_rich_start(text, bytea, p_private boolean DEFAULT false)`, `ordelo_wa_rich_check.private`, and `rich_verify` records proof only for private checks. This branch's backend passes `true`; a two-argument call stays summary-only. Live had 0 non-test bindings and 0 non-test checks at the time. The first apply at 19:14 left the old two-argument function beside the new one (a wrong DROP signature), so two-argument calls were ambiguous until the corrected apply at 19:15. A re-apply test now covers it.

## Latest milestone and lifecycle coverage (S3d)

**SQL, applied 19:37 UTC** in one guarded transaction: `migrations/ordelo_wa_progress_milestones_pre.sql`, `notifications/ordelo_wa_progress.sql`, `agent_threads/ordelo_wa_idle.sql`, `migrations/ordelo_wa_progress_milestones_post.sql`. A rolled-back dry run first showed no drift and only `ordelo_wa_progress_state`, `ordelo_wa_claim` and `ordelo_wa_thread_held` changing. No chat was bound and nothing was pending at the time, so the shape backfill changed no rows. The peer (restaurant-agents `8c520aa`) was reloaded before the apply (worker restarted 19:23:27) and renders an unknown state generically.

What changed for the customer:
- "Payment authorised. We're waiting for the restaurant to accept your order." replaces "Payment is confirmed".
- New milestones: accepted (no pickup time yet), and for delivery "preparing… finding a rider" once a pickup time makes it dispatchable.
- The current dispatch is part of the snapshot, so a second rider after a cancel-before-pickup is a new message ("A new rider has been assigned"), and the handover claim runs again for that dispatch.
- Cancellation carries a reason (no rider, restaurant didn't confirm in time, restaurant declined) and, for paid orders, the payment outcome. "Released" needs a completed release job or a `payment_released` event; a release attempt alone says "We're releasing your payment hold".
- 19:58 UTC follow-up: a cancelled order whose captured payment was then released reads "Your payment has been refunded." (`refunded`), not "hold released" (peer `7b3c622` reloaded first).
- A claim whose ticket is stale sends the newest milestone on that ticket instead of dropping it and waiting for the next sweep.
- Milestones with no publisher (finding a rider, accepted) arrive through the minute sweep, so up to about a minute late.
- The private order link is now one card with an **Open order page** URL button; the link is not in the text.

Live run (TEST3100, kitchen and rider in Telegram, chat "Lohith Natwest"):

| Order | UTC | Evidence |
| --- | --- | --- |
| STRK-MXEW-33 delivery | 19:39 | Placed; kitchen Accept → `auto_accept` with a 20:09 pickup; projection `looking_for_rider`. |
| | 19:42 | Invitation sent from the chat: reply "The restaurant is preparing your order. We're finding a rider. Restaurant pickup estimate: 20:09 UK time." |
| | 19:42:31 | Rider (lohithNwg) Accept → "A rider has been assigned." (`accepted`, snapshot has the dispatch). |
| | 19:45 | Order-page code check → summary, then the **link card** (text without the URL, button "Open order page"), then the delivery code. WhatsApp's "Open this link?" → Yes opened the full order page (rider assigned, delivery code, address); tab closed. |
| | 19:48:48 / 19:50:00 | Pickup → "Your order is on its way." (no second code: same dispatch). Delivered → "Your order was delivered." |
| STRK-GRMU-34 collection | 19:51 | Linked: "Payment authorised. We're waiting for the restaurant to accept your order." Kitchen left silent. |
| | 19:53:02 | Auto-decline → one message: "The restaurant didn't confirm your order in time, so it was cancelled. Your payment hold has been released." (`payment_released` event 19:53:01). |
| both | 19:55 | "stop updates": both stopped; the chat grant for STRK-MXEW-33 expired. |

Not proven live (tests only): a real redispatch, a refund-pending cancellation, and a stale claim. Capture and "rider nearby" are deliberately not chat milestones yet (the plan keeps money evidence separate; nearby needs freshness rules).
