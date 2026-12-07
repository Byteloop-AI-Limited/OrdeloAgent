# Ordelo WhatsApp progress: operations

How to stop, roll back and reason about the Ordelo WhatsApp (ORDELO_WA) features: the `?via=wa` shopping link and Ordelo Sales credit, progress updates (automatic for chat-started orders, one Send from the order page for any other web order), saved details (S1a), postcode hints (S6) and order details in the chat (S3). Written for the release on 7 December 2026; feature summary and owner decisions in the [plan README](../plans/ordelo-whatsapp-aggregator/README.md) and [decisions](../plans/ordelo-whatsapp-aggregator/decisions.md).

The database objects are in six files, listed with their callers and tests in section 9. The peer is `restaurant-agents/apps/ordelo_agg` ([DEPLOYMENT.md](../../restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md)).

**Version guard.** This is the dated fixed-reply operations record. Verify the actual peer, backend, storefront, SQL/grants and payment revisions before using its commands. For the full conversational release, any mixed versions or an unknown manifest, use the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). The old `ordelo_wa_stop` handles order updates only.

## 1. Worker inventory and fencing

Every process that can publish, stage, claim or sweep progress work, checked on 7 December 2026 **before deploy** (the revision column is that day's snapshot; section 8 has the commits being deployed). "Grant" is what Postgres allows the process's credentials; "code" is what the deployed code actually calls.

| Process | Revision | Can read `ordelo_wa_*` | Can claim (`ordelo_wa_claim`) | When sends are stopped (section 3) |
| --- | --- | --- | --- | --- |
| pg_cron `job_customer_outbox_sweep` (every minute) | live SQL | No. It only POSTs `/customer-hooks/outbox-sweep` to `ORDELO_APP_URL` through `app_hook_post` | No | Still POSTs every minute; the backend stages rows and its wake-ups fail quietly |
| pg_cron `job_ordelo_wa_purge` (03:40 UTC daily; live since 11:12 UTC 7 Dec) | live SQL | Owner role (`postgres`) | No | Still runs |
| Other pg_cron jobs (23 listed in `cron.job`) | live SQL | No job body references `ordelo_wa_*` | No | Unaffected |
| `fly_idle_suspend` (every 15 minutes) | live SQL | n/a | n/a | Only touches apps in `fly_config` (`bnat-agent`, `sfcs-agent`). `ordelo-wa-agent` is **not** in it, so it is never suspended by this job |
| OrdeloAgent backend, local uvicorn on 3100 (`rider-agent-test.ordelo.app`, the current `ORDELO_APP_URL`) | `feature/ordelo-wa-agg` `f44c833` | Grant: yes (direct pool as `postgres`, the owner). Code: `ordelo_wa_progress_enabled`, `_issue_invitation`, `_stage_progress` only | Grant: yes. Code: no | Keeps issuing invitations and staging rows; its wake-ups fail quietly while the peer is stopped or its RPCs are revoked |
| OrdeloAgent customer notifier (same process) | same | `sweep_pending` reads `notification_outbox` and `order_notification_subscription` only; `ordelo_wa_delivery` has no key to the outbox (tested). After each published customer event, `publish` also calls `wake_pending(order_number)` (a second, per-order publisher: on 7 December the rider-assigned message went out 6 s after the rider's Accept, before the minute sweep) | No | Publishing continues; wake-ups fail quietly |
| OrdeloAgent backend, AWS App Runner (`rider-agent.ordelo.app`) | Pre-feature image: its `/openapi.json` has no `/whatsapp-progress` route (66 paths, against 67 locally) | Grant: yes (same credentials). Code: none | Grant: yes. Code: no | Not reached while `ORDELO_APP_URL` is the test host. If `ORDELO_APP_URL` points at it before it is redeployed, progress is **silently not staged** and attributed checkouts write **no credit row**. Nothing breaks, but deploy the backend before or with the frontend |
| Ordelo peer, Fly `ordelo-wa-agent` (`lhr`) | Release v1 only, image `deployment-01M97SBT48B0NZ04TSAJ5NBEXM`, owner-deployed 08:19 UTC from a working tree later committed as `1301fb2` (09:21); `1698b56` changes only a notebook. The image has no commit label, so this match is believed, not verified | Through RPCs (`service_role`): `_redeem_invitation`, `_status`, `_stop`, `_claim`, `_finish`. Table reads: no | **Yes, and the only caller in code** | With the emergency revoke its RPC calls fail: no sends, redemptions or codes. Legacy order-only STOP still works |
| Ordelo peer, local on 3101 (`rest-agent-test.ordelo.app`, the current `ORDELO_WA_APP_URL`) | `feature/ordelo-wa-agg` `1698b56` | Same as Fly | Yes (same code) | Same as Fly |
| Restaurant agents on Fly (`bnat-agent`, `sfcs-agent`, suspended) | Images from 13 and 30 November | Grant: the shared `sbase_ordelo_*` service key can execute the RPCs. Code: none | Grant: yes. Code: no | Unaffected |
| restaurant-frontend (Next.js server routes) | Local `0b368df`; Amplify production renders no `via=wa` links (pre-feature) | Sales views only (`v_admin_sales_*`, `v_ordelo_wa_sales_daily`) with its server key | No | Sales keep reading committed credit |
| Orphan S1 tables (`ordelo_wa_challenge`, `_peer_command`, `_peer_nonce`, `_shopping_claim`, `_shopping_scope`) | live only | `service_role` can read and write them; no code calls them | n/a | n/a. Separate cleanup ([to-do](to-do.md)) |
| `supabase_read_only_user`, `supabase_admin` (backups) | Supabase | Read | No | n/a. Their `pg_dump` sessions hold share locks, so DDL on these tables must use `lock_timeout` |

**The fence.** `ordelo_wa_invitation`, `_subscription` and `_delivery` are revoked from `PUBLIC`, `anon`, `authenticated` and `service_role`, so no REST client can read the queue or a chat number directly; everything goes through the SECURITY DEFINER RPCs, which are revoked from `anon` and `authenticated` (`tests/sql/test_ordelo_wa_sql.py::test_worker_fence_grants`, checked on live). The claim itself is fenced **by code, not by grants**: `service_role` and the owner role can execute `ordelo_wa_claim`, and only the peer calls it. Every claim also rechecks the subscription and the current state, and one ticket is claimed once, so a stray caller could at worst send a current, correct message early. Tightening this to a dedicated peer role is in [to-do](to-do.md).

**Two queues stay apart.** The customer outbox sweep and `ordelo_wa_progress` run as separate background tasks on the same cron tick (`tests/watomation/routers/test_sweep_hooks.py`). A failure in one never skips the other.

## 2. Retention

Owner decisions, 7 December 2026. Each file schedules its own pg_cron purge (all UTC):

| Data | Rule | Job |
| --- | --- | --- |
| `ordelo_wa_subscription.destination` (the chat's phone number) | Set to NULL 30 days after `stopped_at`, or after `expires_at` if never stopped. The row stays as the audit | `job_ordelo_wa_purge` (`40 3 * * *`) |
| `ordelo_wa_invitation` (hash and timestamps) | Deleted 7 days after `expires_at`. A used invitation expires 10 minutes after issue too | same |
| `ordelo_wa_delivery` (state, timestamps, outcome) | Deleted 90 days after `created_at` | same |
| `ordelo_wa_rich_check` / `ordelo_wa_rich` (S3 code checks / unlocked order details) | Checks deleted after 1 day; details deleted with the chat number (30 days) | same |
| `ordelo_wa_profile_check` (S1a code checks) | Deleted after 1 day | `job_ordelo_wa_profile_purge` (`50 3 * * *`) |
| `ordelo_wa_profile` (saved address) | Deleted 12 months after `last_used_at` | same |
| `ordelo_wa_hint` (S6 postcode) | Deleted within the hour after its 2-hour lifetime | `job_ordelo_wa_hint_purge` (`17 * * * *`) |
| `ordelo_wa_entry` (chat-started link token) | Deleted a day after its 24-hour lifetime | `job_ordelo_wa_entry_purge` (`23 * * * *`) |
| `ordelo_wa_order` (the credit row) | Kept with the order. Sales depend on it | none |

Check a run: `SELECT status, return_message, start_time FROM cron.job_run_details WHERE jobid = (SELECT jobid FROM cron.job WHERE jobname = 'job_ordelo_wa_purge') ORDER BY start_time DESC LIMIT 3;`

## 3. Stop sends

**Fixed-reply manifest only.** Confirm that the installed SQL, effective grants and callers match this dated procedure. For full-release, mixed or unknown versions use the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery) for exact scoped controls and restore evidence. Preserve dual STOP, current grant/quote validation and exclusive payment writer ownership. Reapplying SQL must preserve active emergency revocations.

**There is no control switch** (owner decision, 7 December 2026): progress updates (every web order), the ordinary-order opt-in (S5) and saved details (S1a, `?via=wa` delivery checkouts) are live from the moment the code is deployed. The `ORDELO_WA_*_MODE` rows in `ordelo_config` are no longer read. To stop, use one of these, fastest first:

| Lever | Stops | Keeps |
| --- | --- | --- |
| **Emergency SQL (owner approval)**: revoke the peer's RPCs (below) | Every progress send, invitation redemption, chat status answer, saved-details code and order-details code or summary (S3), immediately, with no deploy | Order pages, kitchen, dispatch, payment; Sales credit; queued rows (they stay `pending`) |
| Point the Ordelo number's Meta webhook away (owner) | Everything inbound: redemptions, questions, STOP, saved-details codes | Progress sends for chats already linked (the backend still wakes the peer) |
| Stop the peer: `fly scale count 0 -a ordelo-wa-agent` | Everything the peer does, in and out | The backend's wake-ups fail quietly; rows stay `pending` |
| Roll back or hide the frontend buttons (deploy) | New invitations and new saved-details checks | Chats already linked |

```sql
-- Emergency stop (run in one transaction, owner approval):
REVOKE EXECUTE ON FUNCTION public.ordelo_wa_claim(uuid), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_status(text, text), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_private_link_claim(uuid, text),
    public.ordelo_wa_handover_claim(uuid) FROM service_role;
-- Restore:
GRANT EXECUTE ON FUNCTION public.ordelo_wa_claim(uuid), public.ordelo_wa_redeem_invitation(text, text),
    public.ordelo_wa_status(text, text), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_private_link_claim(uuid, text),
    public.ordelo_wa_handover_claim(uuid) TO service_role;
```

**Private order links and handover codes only:** `REVOKE EXECUTE ON FUNCTION public.ordelo_wa_private_link_claim(uuid, text), public.ordelo_wa_handover_claim(uuid) FROM service_role;` (restore with `GRANT ... TO service_role`). The peer's claims then fail, so no new chat link is minted and no handover code is sent. Codes, summaries and progress continue. Links already sent keep working until their binding stops or expires. To revoke one chat's link at once, stop its binding (`stop updates` in the chat or `ordelo_wa_stop`): the subscription trigger expires every chat-issued grant of that binding.

**Idle close (marketing cards and idle closes) only:** `REVOKE EXECUTE ON FUNCTION public.ordelo_wa_idle_claim(text) FROM service_role;` (restore with `GRANT EXECUTE ... TO service_role`). While it is revoked, the peer's idle claims fail, so no card is sent and no thread is closed. The job keeps posting ids and the peer logs `error`. Re-applying `agent_threads/ordelo_wa_idle.sql` re-grants it.

**Re-applying `notifications/ordelo_wa_progress.sql` re-grants these RPCs, so it undoes an emergency revoke.** Re-apply only from the latest committed file: the version committed before 7 December 11:00 still had the mode gate, and with the `ORDELO_WA_PROGRESS_MODE` row at `off` it would silently stop every opt-in, send and answer.

While the RPCs are revoked, the peer's calls fail: chat questions get "I couldn't check order updates right now", and nothing is sent. Legacy order-only STOP still works (`ordelo_wa_stop` stays granted). After a restore, the next sweep sends **one catch-up message** per active subscription with the newest state, not each missed step.

## 4. Peer rollback

**Fixed-reply manifest only.** For full-release, mixed or unknown versions follow the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). Only a verified dual-STOP path can serve the inbox after full-release cutover. If unavailable, isolate Meta ingress and outbound wakes and record opt-out unavailability.

1. Stop sends first (section 3).
2. `fly releases -a ordelo-wa-agent`. On 7 December there is only v1, so there is no earlier release. Until a second release exists, roll back by pointing the Ordelo number's Meta webhook away from the app (owner only), or stop the machine with `fly scale count 0 -a ordelo-wa-agent`.
3. When an earlier release exists: `fly deploy -a ordelo-wa-agent --image registry.fly.io/ordelo-wa-agent:<previous tag>`. Image tags are on `fly releases --image`.
4. If the backend must roll back too, an older App Runner image ignores the queue (section 1). Keep the SQL in place.

## 5. Open work during a stop or rollback

The table covers the fixed-reply manifest. For full-release, mixed or unknown versions follow the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery), including in-flight settlement and grant protection.

| Work | What happens | Do |
| --- | --- | --- |
| Unpaid, authorised and in-flight orders | Keep their order page and the normal kitchen and rider flow | Nothing |
| `ordelo_wa_delivery` rows still `pending` | Stay queued while sends are stopped | **Never bulk-reset them.** When sends resume, staging supersedes stale rows and sends the current state once |
| Rows `attempted` for more than 5 minutes | The next `stage_progress` marks them `unconfirmed`; they are never re-sent | Nothing |
| Active subscriptions | Stay active until `expires_at` (23 h 50 m after binding) or STOP | Nothing |
| Committed attributed orders | Keep their `ordelo_wa_order` credit. Sales and reports keep crediting Ordelo; older reports must not count them back under the restaurant | Keep `admin_dashboard/ordelo_wa_sales.sql` applied |

## 6. Known limits

- **No outside-window template.** A subscription can only send for 23 h 50 m after its Send (the WhatsApp customer-service window). After that it stops sending; the customer needs a fresh invitation from the order page. Owner decision: not in this release.
- **`accepted` means the provider's API accepted the message**, not that the customer received it. No delivery receipts are collected.
- **Coalescing.** Several transitions during an outage or a stop arrive as one message with the newest state.
- **The webhook sender is a claim.** The public WhatsApp webhook is unsigned under the existing deployment contract, so a redemption trusts the sender number it is given. The invitation's secret is what proves intent.
- **No real-device test yet.** The owner checks iOS or Android on their own phone during the deployed rehearsal (W6).

## 7. Rehearse a stop

On a verified fixed-reply test manifest: with a subscription active, revoke the five RPCs (section 3), change the order's state (for example kitchen **Ready**), wait two sweeps and confirm no message arrives. Restore the grants: exactly one message with the current state follows on the next sweep. (The 7 December rehearsal used the old mode switch, which no longer exists.) For full-release, mixed or unknown versions rehearse G9 and dual STOP using the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery).

## 8. Components and the commit each runs

Commits being deployed on 7 December 2026 (branch `feature/ordelo-wa-agg` in each repo): OrdeloAgent `d530f31`, restaurant-agents `1994f37`, restaurant-frontend `5c2c0ba`. All SQL is already live (section 9); nothing needs applying at deploy.

| Component | How to check | Before deploy (7 December 2026) |
| --- | --- | --- |
| Backend, App Runner (`rider-agent.ordelo.app`) | `/openapi.json` lists `/web/orders/{order_number}/whatsapp-progress`, `/web/orders/{order_number}/whatsapp-details`, `/web/profile/check`, `/web/hint` | Pre-feature image |
| Frontend, Amplify (`restaurant.ordelo.app`) | `/town?via=wa` renders town links carrying `via=wa`; the order page shows **Get updates on WhatsApp** | Pre-feature |
| Peer, Fly (`ordelo-wa-agent.fly.dev`) | `GET /identity` returns `{"app":"ORDELO_WA",...}`, `GET /healthz` returns ok, `fly releases`; routes `/progress-wake`, `/details-wake` | v1 from before S5; needs the redeploy |

Deploy order (plan): SQL, then the backend and its sweep, then the peer, then the frontend buttons. There is no switch to turn on: each part is live once deployed. The owner merges and deploys. Production routing values for go-live: `ORDELO_APP_URL` = `https://rider-agent.ordelo.app`, `RESTAURANT_MENU_APP_URL` = `https://restaurant.ordelo.app`, `ORDELO_WA_APP_URL` = `https://ordelo-wa-agent.fly.dev`; switch SQL in [local-testing-runbook.md](local-testing-runbook.md) sections 5 and 7.

## 9. Database objects

| Object | Defined in | Called by | Tests |
| --- | --- | --- | --- |
| `ordelo_wa_order` (credit) | `ordering/ordelo_wa_order.sql` | `utils_common/web_ordering/web_checkout.py::create` | `tests/sql/test_ordelo_wa_sql.py` |
| `ordelo_wa_invitation`, `_subscription`, `_delivery`; `ordelo_wa_progress_enabled/_state/_issue_invitation/_redeem_invitation/_stop/_status/_stage_progress/_claim/_finish`; `ordelo_wa_purge` (cron `job_ordelo_wa_purge`) | `notifications/ordelo_wa_progress.sql` | backend `utils_common/ordelo_wa/progress.py` (`available`, `invite`, `wake_pending`); peer `ordelo_wa_agent/progress.py` (`reply`, `deliver`) | `tests/sql/test_ordelo_wa_sql.py`, `tests/watomation/routers/test_sweep_hooks.py`, peer `tests/test_progress.py` |
| S3 `ordelo_wa_rich_check`, `ordelo_wa_rich`; `ordelo_wa_rich_offer/_start/_claim/_verify`, `ordelo_wa_full_grant` | `notifications/ordelo_wa_progress.sql` | backend `progress.py` (`details_offered`, `details_start`, `details_verify`; routes `/web/orders/{n}/whatsapp-details[/verify]`); peer `Progress.details` (`POST /details-wake`) | `tests/sql/test_ordelo_wa_sql.py` (rich tests), `tests/utils_common/ordelo_wa/test_progress_details.py`, peer `tests/test_progress.py` |
| Private order access (ADR-0027): `ordelo_wa_private`; `ordelo_wa_rich_check.page_grant_id`; `order_access_grant.source_grant_id`, `.subscription_id`; `ordelo_wa_private_link_claim`, `ordelo_wa_handover_claim` (service_role); `ordelo_wa_full_grant_id`, trigger `ordelo_wa_subscription_expire_chat_grants` (owner only) | `notifications/ordelo_wa_progress.sql` (applied 7 Dec 2026) | peer `Progress.details` (link, then code) and `Progress.deliver` (code after rider assigned or on its way); backend `order_access.verify` (`chat_issued`), `web_hooks.view` flags, `/web/access/exchange` (`chat_issued`); frontend `WhatsAppProgress`, `/o/[token]` keeps a working checkout cookie | `tests/sql/test_ordelo_wa_sql.py` (private tests), `tests/watomation/routers/test_web_private_access.py`, `tests/utils_common/web_ordering/test_web_contract.py` (current assignment); peer `tests/test_progress.py`; frontend `WhatsAppProgress.test.tsx`, `app/(web)/o/[token]/route.test.ts` |
| S1a `ordelo_wa_profile`, `ordelo_wa_profile_check`; `ordelo_wa_profile_enabled/_check_start/_check_claim/_check_verify/_read/_remember/_forget/_purge` (cron `job_ordelo_wa_profile_purge`) | `ordering/ordelo_wa_profile.sql` | backend `utils_common/ordelo_wa/profile.py` (routes `/web/profile/*`); peer `Progress.reply` (`saved_details`) | `tests/sql/test_ordelo_wa_profile_sql.py`, `tests/utils_common/ordelo_wa/test_profile.py`, peer `tests/test_progress.py`, frontend `app/api/web/profile/[action]/route.test.ts` |
| S6 `ordelo_wa_hint`; `ordelo_wa_hint_create/_read/_purge` (cron `job_ordelo_wa_hint_purge`) | `ordering/ordelo_wa_hint.sql` | peer `InboundHandler._hinted_link`; backend `utils_common/ordelo_wa/hint.py` (route `/web/hint`) | `tests/sql/test_ordelo_wa_hint_sql.py`, `tests/utils_common/ordelo_wa/test_hint.py`, peer `tests/test_app.py`, `tests/test_location.py`, frontend `lib/web/postcode-hint.test.ts` |
| Chat-started updates: `ordelo_wa_entry`; `ordelo_wa_entry_create/_claim/_subscribe/_purge`, `ordelo_wa_progress_linked` (cron `job_ordelo_wa_entry_purge`) | `ordering/ordelo_wa_entry.sql` | peer `InboundHandler._with_entry`; backend `web_checkout.start` (`_claim_entry`), `web_checkout.create` (`_subscribe_chat`), `progress.linked` (view flag `whatsapp_linked`) | `tests/sql/test_ordelo_wa_entry_sql.py`, `tests/utils_common/ordelo_wa/test_entry.py`, peer `tests/test_app.py`, frontend `app/api/web/{entry,checkout-sessions,orders}/route.test.ts` |
| Sales views `v_admin_sales_daily/_monthly`, `v_ordelo_wa_sales_daily` | `admin_dashboard/ordelo_wa_sales.sql` | restaurant-frontend Sales and WhatsApp Sales routes | `tests/sql/test_ordelo_wa_sql.py` |
| Conversation threads: `ordelo_wa_thread_for_turn`, `ordelo_wa_thread_current`, `ordelo_wa_thread_close`, unique index `thread_ordelo_wa_active_recipient_uq` (one active `ORDELO_WA` row per chat) | `agent_threads/ordelo_wa_threads.sql` (applied 7 Dec 2026); `thread.recipient` widened to `varchar(15)` by restaurant-agents `thread_management/thread_recipient_width.sql` | peer `apps/ordelo_agg/src/ordelo_wa_agent/conversation.py` (`ConversationStore`, direct-DSN pool) | `tests/sql/test_ordelo_wa_threads_sql.py`; peer `apps/ordelo_agg/tests/test_conversation.py` |
| Marketing consent and dual STOP: table `ordelo_wa_marketing_consent`; `ordelo_wa_dual_stop` (service_role), `ordelo_wa_consent_due/_issue/_sent/_choose` (owner only) | `notifications/ordelo_wa_consent.sql` (applied 7 Dec 2026) | peer `progress.py` `Progress.reply('stop')`; `consent.py` (`ConsentIssuer`, `ConsentCallback`); `conversation.py` (`consent*`) | `tests/sql/test_ordelo_wa_consent_sql.py`; peer `tests/test_consent.py` |
| Idle close: `ordelo_wa_thread_held`, `ordelo_wa_idle_threads` (owner only), `ordelo_wa_idle_claim` (service_role); peer branch of `job_terminate_stale_active_threads_new` (existing cron `jobTerminateStaleActiveThreadsNew`) | `agent_threads/ordelo_wa_idle.sql`, `agent_threads/job_terminate_stale_active_threads.sql` (applied 7 Dec 2026) | peer `idle.py` (`IdleWake`, route `POST /conversation-idle-wake`) | `tests/sql/test_ordelo_wa_idle_sql.py`, `tests/ordelo_datamodels/test_stale_thread_job_sql.py`; peer `tests/test_idle.py` |


## 10. Next: conversational agent (partly built)

**Built so far (7 Dec 2026, branch `feature/ordelo-wa-chat-agent`).** Progress messages carry the latest accurate milestone (accepted, finding a rider, a new rider, cancellation reason and confirmed payment release; `ordelo_wa_progress_state`), and the private order link is an **Open order page** URL card. Every shopping reply is one Ordelo menu card with a native **Open menu** URL button (an image card once `ordelo_config.ORDELO_WA_MENU_IMAGE_URL` holds an https image). In parallel, the peer starts or resumes the chat's durable `ORDELO_WA-<uuid>` LangGraph thread and records a deterministic menu event (no model). Legacy close, stale and rider SQL and the sys-admin thread routes fence the namespace out. Peer threads stay active until the idle/consent close ships. A genuine shopping question (for example "Can I collect instead?") goes to the peer's own LangGraph model turn. The model is built from the same `LLMSettings` as SFCS (`llm_model`, `llm_openai_api_key` in the agent secret; owner decision, 7 Dec 2026). A privacy gate screens the question, and the answer is screened before it goes on the card. Each chat gets 10 model calls per 10 minutes and the turn has a 12 s deadline. Without the keys, or on any failure, the fixed card is sent. Order-status questions stay deterministic. Bare **STOP** now ends Ordelo marketing and every current order-update subscription in one transaction (`ordelo_wa_dual_stop`). `unsubscribe`, `stop updates` and `cancel updates` remain order-updates-only. The Ordelo Yes/No marketing card, its one-use buttons and the strict callback handler are built. A tap stores the choice and closes exactly the card's original thread. Any new message, STOP or expiry makes the buttons stale. **Idle close (owner decisions, 7 Dec 2026).** There is no new cron job. The existing every-minute `jobTerminateStaleActiveThreadsNew` has a separate peer branch. It posts the active `ORDELO_WA` threads that are idle for at least 10 minutes and not held to `ORDELO_WA_APP_URL` + `/conversation-idle-wake`. A thread is held while a paid order linked to the chat is out for delivery, or is a takeaway still waiting for its pickup time to be confirmed. The branch has its own result (`ordelo_wa_result`) and its own exception handler, and it is skipped when the URL is empty. For each id, the peer calls `ordelo_wa_idle_claim`. If consent is due, the peer sends the Yes/No card. Otherwise the claim closes the thread with no card (consent suppressed, settled or in cooldown, or the card expired unanswered). **Private order access (ADR-0027, 7 Dec 2026).** A full order-page holder with a live chat binding can send a code to that chat (offered on finished orders too). Typing it commits proof. The chat then gets the one-time summary, its own private order-page link (a full grant that dies with the binding and is never offered a new check), and, separately, the delivery handover code once per current assignment (on proof if a rider is already assigned, otherwise after the rider-assigned or on-its-way update). The full order page shows the handover code only for the current assignment. The remaining work packages below are not built yet.

The fixed-reply peer and its operating procedures above are the baseline. The owner has requested one coordinated implementation spanning conversation and discovery, guest saved details, order lifecycles, marketing consent and restaurant payout reconciliation. Membership is limited to provider-neutral preparation and offline authorization checks. Keep member auth, email/SMTP, member traffic, buyer cookies and history collection absent on rollout and restore. The signed guest profile operations `profile.return.issue` and `profile.return.challenge.claim` ship. Keep `member.challenge.claim` unregistered and denied across revisions. [G7 boundary](../plans/ordelo-wa-conversation/release-readiness.md#membership-preparation-and-g7) The [overarching plan](../plans/ordelo-wa-conversation/README.md) and [technical implementation and release plan](../plans/ordelo-wa-conversation/technical-implementation.md) are the current design. Use the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery) as soon as rollout begins, including additive install and partial deployment. The release must record its actual revisions, applied SQL, effective roles, cron schedules and operating evidence in this runbook.
