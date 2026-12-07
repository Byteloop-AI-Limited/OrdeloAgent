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
