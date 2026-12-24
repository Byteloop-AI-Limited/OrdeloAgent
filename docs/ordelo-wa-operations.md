# Ordelo WhatsApp progress: operations

How to stop, roll back and reason about the Ordelo WhatsApp (ORDELO_WA) features: the conversational peer agent (section 10), the `?via=wa` shopping link and Ordelo Sales credit, order events in the linked chat thread (automatic for chat-started orders, one Send from the order page for any other web order), saved details (S1a), postcode hints (S6) and order details in the chat (S3). Written for the release on 7 December 2026; the owner's decisions are in [ordelo-wa-decisions.md](ordelo-wa-decisions.md).

The database objects, callers and tests are listed in section 9. Sections 11–13 cover the WhatsApp support release, including how to stop its two write paths. The peer is `restaurant-agents/apps/ordelo_agg` ([DEPLOYMENT.md](../../restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md)).

**Version guard.** The commands below name the database objects live since the ADR-0029 cutover (7 Dec 2026 22:4x UTC). The fixed-reply queue (`ordelo_wa_delivery`) and idle routines no longer exist. Revision columns in sections 1 and 8 are dated snapshots: verify the actual peer, backend and storefront revisions before acting. For mixed peer/backend versions or an unknown manifest, use the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). `ordelo_wa_stop` handles order updates only; `ordelo_wa_dual_stop` stops marketing and order updates; `ordelo_wa_marketing_withdraw` (15 Dec 2026, retire-STOP) withdraws marketing only. No customer-facing text advertises STOP; the peer routes withdrawal by intent (see section 10).

## Thread resolution and retention (8 December 2026)

Paid order-event, rich-details, private-link and handover claims use
[`ordelo_wa_thread_for_destination`](../ordelo_datamodels/agent_threads/ordelo_wa_threads.sql) to resolve the
subscription's destination phone under the allocator lock. The unpaid-event guard (applied live 14 Dec 2026) uses the current thread only.
An order-started thread seeds `wa_name` from the previous checkpoint when available, sends the paid receipt, then greets and states the current status without claiming restaurant acceptance before it happens; customer replies resume that thread. It begins with order context and skips the normal welcome. Entry links and claimed checkouts leave checkpoint retention to the peer. See the
[implementation plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-conversation/thread-resolution-and-retention.md) and
[legacy field cleanup](to-do.md#ordelo-whatsapp-peer-ordelo_wa-fences-added-6-dec-2026).

**Closing a collection chat (live).** The claim returns nullable top-level `restaurant_name` and
`restaurant_phone`; they do not affect the milestone or due comparison. The peer releases a collection order
only after a due ready-at or ready message send returns; normal idle closure keeps the inactivity notice.

## ADR-0029 database cutover (applied live 7 Dec 2026)

**Applied to live 7 December 2026, 22:4x UTC**, in one guarded transaction (`SET LOCAL lock_timeout = '3s'`), in this order:

1. [`notifications/ordelo_wa_progress.sql`](../ordelo_datamodels/notifications/ordelo_wa_progress.sql): `ordelo_wa_order_event`, `ordelo_wa_subscription.chat_thread_id`, `event_version`, `sent_state`; `ordelo_wa_stage_order_events`, `ordelo_wa_order_event_claim`, `ordelo_wa_order_event_finish`; `ordelo_wa_redeem_invitation(text, text, text)`; rich, private-link and handover claims.
2. [`ordering/ordelo_wa_entry.sql`](../ordelo_datamodels/ordering/ordelo_wa_entry.sql): `ordelo_wa_entry.chat_thread_id`, `ordelo_wa_entry_create(text, text, text)`; the original `ordelo_wa_entry_subscribe` copied the chat thread to the subscription.
3. [`agent_threads/job_terminate_stale_active_threads.sql`](../ordelo_datamodels/agent_threads/job_terminate_stale_active_threads.sql): ORDELO_WA threads join the shared stale-thread selection.
4. [Legacy cleanup](../ordelo_datamodels/migrations/ordelo_wa_order_event_cleanup.sql) (no CASCADE): drops `ordelo_wa_stage_progress`, `ordelo_wa_claim`, `ordelo_wa_finish`, table `ordelo_wa_delivery`, `ordelo_wa_idle_claim`, `ordelo_wa_idle_threads` and `ordelo_wa_thread_held` (the old `agent_threads/ordelo_wa_idle.sql` is deleted).

The procedure paused or quiesced the affected workers and checked that the peer and backend use the new RPCs before resuming ([release readiness](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery)).

The backend's `wake_pending` stages order events and posts each ticket to the peer's `/order-event-wake`
(`X-Ordelo-Event`). Versions ascend per order across subscriptions, and a superseding ticket carries every
unclaimed customer event. The claim resolves the current destination thread, returns the current milestone,
and compares it with `ordelo_wa_subscription.sent_state` to set `update_due`. A claimed result also carries
`town` (the storefront slug from the order's checkout session, or null), from which the peer builds the order-page
URL `{storefront}/town/{town}/orders/{order}`. The 14 December change (applied live ~18:05 UTC) excludes `requires_payment`
orders from status. An unpaid event claim uses only an already-active thread; without one it drops the ticket
and returns `no_chat` without changing subscription states or allocating a thread. Paid claims may start a thread
and return nullable `previous_thread_id` (latest closed peer thread) and `customer_name` (order recipient's
`customer_master.cust_name`, excluding the synthetic W-key). Current web checkout writes that W-key rather than
a typed name, so the name is normally unavailable. The SQL was applied live on 14 December 2026 ~18:05 UTC, before the peer code; it is backward compatible with the older peer, but Fly `ordelo-wa-agg` still runs that older code and needs deployment. The old peer can retain an unpaid order in an active chat and block the menu, lacks the order-started greeting and can return the generic Check status button. Proof claims resolve the thread
after their eligibility checks and before consuming the secret or grant. Event rows are kept for 90 days.

## Order progress change signal (P3, ADR 0020; live)

[`notifications/order_progress.sql`](../ordelo_datamodels/notifications/order_progress.sql) adds
`order_progress_changed()` and deferred constraint triggers named `order_progress_changed_insert` /
`order_progress_changed_update` on `order_customer_event` (insert), `food_order` (`payment_status`),
`delivery_summary` (`status`, `restaurant_confirmation_status`, `pickup_time`, `redispatch_dtts`), `takeaway_summary`
(`status`, `restaurant_confirmation_status`, `pickup_time`, `ready_at`), `delivery_dispatch` (insert, `status`) and
`web_payment_release` (insert, `completed_at`). At commit, for a web order with a live chat binding, it calls
`ordelo_wa_stage_order_events(order)` and queues one `net.http_post` (pg_net) per pending ticket to
`{ORDELO_WA_APP_URL}/order-event-wake` with `X-Ordelo-Event`. pg_net sends after commit; a rollback sends nothing.

- **It never blocks or rolls back the write.** The function runs with `lock_timeout = 200ms` (function-scoped) and
  catches every error as `WARNING order_progress_changed skipped table=<t> sqlstate=<code>` (no phone, URL or error
  text). Skipped work is recovered by the minute sweep.
- **URL check.** `ORDELO_WA_APP_URL` is trimmed and its trailing `/` removed, then must be a plain `https://host`
  (as `utils_common/ordelo_wa/app_url.py`). Otherwise nothing is staged or posted; the sweep recovers once it is fixed.
- **Python `publish()` no longer wakes the peer.** `wake_pending` runs only from the minute sweep
  (`job_customer_outbox_sweep` -> `/customer-hooks/outbox-sweep`), which stays as recovery.
- **Apply order (owner approval):** (1) pg_net smoke test: one `SELECT net.http_post('https://<test peer>/healthz')`
  then check `net._http_response` for that id; (2) apply `order_progress.sql` (whole file, one transaction);
  (3) deploy the backend without the publish wake. Until (3) both paths wake; the peer's claim makes duplicates harmless.
- **Live check:** accept a STRK TEST3100 web order with a linked chat: the update arrives within seconds, and
  `SELECT status_code FROM net._http_response ORDER BY id DESC LIMIT 5` shows 204.

**Disable the signal (rollback, no deploy).** Wake-ups fall back to the minute sweep (updates up to about a minute
late). Re-enable with the same statements using `ENABLE TRIGGER`; re-applying the file also re-creates them enabled.

```sql
ALTER TABLE public.order_customer_event DISABLE TRIGGER order_progress_changed_insert;
ALTER TABLE public.food_order DISABLE TRIGGER order_progress_changed_update;
ALTER TABLE public.delivery_summary DISABLE TRIGGER order_progress_changed_update;
ALTER TABLE public.takeaway_summary DISABLE TRIGGER order_progress_changed_update;
ALTER TABLE public.delivery_dispatch DISABLE TRIGGER order_progress_changed_insert;
ALTER TABLE public.delivery_dispatch DISABLE TRIGGER order_progress_changed_update;
ALTER TABLE public.web_payment_release DISABLE TRIGGER order_progress_changed_insert;
ALTER TABLE public.web_payment_release DISABLE TRIGGER order_progress_changed_update;
```

To remove it entirely: `DROP TRIGGER IF EXISTS ... ON ...` for the same eight, then
`DROP FUNCTION IF EXISTS public.order_progress_changed();`. Each `ALTER TABLE` takes a brief
`SHARE ROW EXCLUSIVE` lock on that table; run with `SET LOCAL lock_timeout = '3s'` in one transaction.

## Order progress projection cutover (P4, ADR 0020; live)

`order_progress(order_number, at)` in
[`notifications/order_progress.sql`](../ordelo_datamodels/notifications/order_progress.sql) is the one progress
projection. The order page (`customer_order_view.get_view()`) copies its page keys; the chat reads
`order_progress(n)->'milestone'` through `ordelo_wa_progress_state` and `timing` through `ordelo_wa_status`.
`milestone` is the pre-P4 `ordelo_wa_progress_state` body unchanged, so live chats must not re-send.

- **Apply order (done; follow it again for any later change, with owner approval):** (1) apply `order_progress.sql` (whole file); the old `ordelo_wa_progress_state`
  is still live; (2) run the **cutover guard** SELECT from the operator SQL at the end of that file: it lists every
  active binding whose old milestone text differs from the new one and must return **0 rows**; (3) apply
  `notifications/ordelo_wa_progress.sql` (the adapter and `ordelo_wa_status` timing); (4) deploy the backend whose
  `get_view()` calls `order_progress`. Step (4) needs (1): the old backend keeps working after (1)-(3).
- **If the guard returns rows:** stop. Either fix the projection, or rewrite `staged_state` and `sent_state` of those
  bindings to the new milestone in the same transaction as step (3) (pattern:
  `migrations/ordelo_wa_progress_milestones_post.sql`), so the next stage sees no change.
- **Live check:** for STRK-BDUB-25 and a fresh TEST3100 order, the page `display_status` and the chat milestone agree at
  every step; a refunded order reads "refunded" on both.

**Rollback.** Backend first: redeploy the previous backend (its Python derivation reads the tables directly). Chat:
re-apply `ordelo_wa_progress_state` and `ordelo_wa_status` from the previous commit's `ordelo_wa_progress.sql`
(the milestone text is identical, so nothing re-sends). `order_progress` can stay (unused) or be dropped with
`DROP FUNCTION IF EXISTS public.order_progress(text, timestamptz);` only after both no longer call it.

## 1. Worker inventory and fencing

Every process that can publish, stage, claim or sweep progress work, checked on 7 December 2026 **before deploy** (the revision column is that day's snapshot; section 8 has the commits being deployed). Object names are updated for the ADR-0029 cutover; revisions were not re-checked. "Grant" is what Postgres allows the process's credentials; "code" is what the deployed code actually calls.

| Process | Revision | Can read `ordelo_wa_*` | Can claim (`ordelo_wa_order_event_claim`) | When sends are stopped (section 3) |
| --- | --- | --- | --- | --- |
| pg_cron `job_customer_outbox_sweep` (every minute) | live SQL | No. It only POSTs `/customer-hooks/outbox-sweep` to `ORDELO_APP_URL` through `app_hook_post` | No | Still POSTs every minute; the backend stages rows and its wake-ups fail quietly |
| pg_cron `job_ordelo_wa_purge` (03:40 UTC daily; live since 11:12 UTC 7 Dec) | live SQL | Owner role (`postgres`) | No | Still runs |
| Other pg_cron jobs (23 listed in `cron.job`) | live SQL | No job body references `ordelo_wa_*` | No | Unaffected |
| `fly_idle_suspend` (every 15 minutes) | live SQL | n/a | n/a | Only touches apps in `fly_config` (`bnat-agent`, `sfcs-agent`). `ordelo-wa-agent` is **not** in it, so it is never suspended by this job |
| OrdeloAgent backend, local uvicorn on 3100 (`rider-agent-test.ordelo.app`, the current `ORDELO_APP_URL`) | `feature/ordelo-wa-agg` `f44c833` | Grant: yes (direct pool as `postgres`, the owner). Code: `ordelo_wa_progress_enabled`, `_issue_invitation`, `_stage_order_events` (`wake_pending`) only | Grant: yes. Code: no | Keeps issuing invitations and staging order events; its wake-ups fail quietly while the peer is stopped or its RPCs are revoked |
| OrdeloAgent customer notifier (same process) | same | `sweep_pending` reads `notification_outbox` and `order_notification_subscription` only; it never reads `ordelo_wa_order_event`, which records only `order_customer_event` ids. After each published customer event, `publish` also calls `wake_pending(order_number)` (a second, per-order publisher: on 7 December the rider-assigned message went out 6 s after the rider's Accept, before the minute sweep; removed in P3, the database signal now wakes the peer) | No | Publishing continues; wake-ups fail quietly |
| OrdeloAgent backend, AWS App Runner (`rider-agent.ordelo.app`) | Pre-feature image: its `/openapi.json` has no `/whatsapp-progress` route (66 paths, against 67 locally) | Grant: yes (same credentials). Code: none | Grant: yes. Code: no | Not reached while `ORDELO_APP_URL` is the test host. If `ORDELO_APP_URL` points at it before it is redeployed, progress is **silently not staged** and attributed checkouts write **no credit row**. Nothing breaks, but deploy the backend before or with the frontend |
| Ordelo peer, Fly `ordelo-wa-agent` (`lhr`) | Release v1 only, image `deployment-01M97SBT48B0NZ04TSAJ5NBEXM`, owner-deployed 08:19 UTC from a working tree later committed as `1301fb2` (09:21); `1698b56` changes only a notebook. The image has no commit label, so this match is believed, not verified | Through RPCs (`service_role`): `_redeem_invitation`, `_status`, `_stop`, `_dual_stop`, `_marketing_withdraw` (from 15 Dec 2026), `_profile_check_claim`, `_order_event_claim`, `_order_event_finish`, `_rich_claim`, `_private_link_claim`, `_handover_claim`, `_entry_create`, `_hint_create`. Thread and consent functions over its owner-role pool (`runner.py`). Table reads: no | **Yes, and the only caller in code** | With the emergency revoke its RPC calls fail: no order-event sends, redemptions or codes. STOP still works (`ordelo_wa_stop`, `ordelo_wa_dual_stop`) |
| Ordelo peer, local on 3101 (`rest-agent-test.ordelo.app`, the current `ORDELO_WA_APP_URL`) | `feature/ordelo-wa-agg` `1698b56` | Same as Fly | Yes (same code) | Same as Fly |
| Restaurant agents on Fly (`bnat-agent`, `sfcs-agent`, suspended) | Images from 13 and 30 November | Grant: the shared `sbase_ordelo_*` service key can execute the RPCs. Code: none | Grant: yes. Code: no | Unaffected |
| restaurant-frontend (Next.js server routes) | Local `0b368df`; Amplify production renders no `via=wa` links (pre-feature) | Sales views only (`v_admin_sales_*`, `v_ordelo_wa_sales_daily`) with its server key | No | Sales keep reading committed credit |
| Orphan S1 tables (`ordelo_wa_challenge`, `_peer_command`, `_peer_nonce`, `_shopping_claim`, `_shopping_scope`) | live only | `service_role` can read and write them; no code calls them | n/a | n/a. Separate cleanup ([to-do](to-do.md)) |
| `supabase_read_only_user`, `supabase_admin` (backups) | Supabase | Read | No | n/a. Their `pg_dump` sessions hold share locks, so DDL on these tables must use `lock_timeout` |

**The fence.** `ordelo_wa_invitation`, `_subscription`, `_order_event` and `ordelo_wa_entry` are revoked from `PUBLIC`, `anon`, `authenticated` and `service_role`, so no REST client can read the queue or a chat number directly; everything goes through the SECURITY DEFINER RPCs, which are revoked from `anon` and `authenticated` (`tests/sql/test_ordelo_wa_sql.py::test_worker_fence_grants`, checked on live). The claim itself is fenced **by code, not by grants**: `service_role` and the owner role can execute `ordelo_wa_order_event_claim`, and only the peer calls it. Every claim rechecks the subscription and resolves the destination phone’s active thread; only the latest version claims and one ticket is claimed once, so a stray caller could at worst consume one current update. Tightening this to a dedicated peer role is in [to-do](to-do.md).

**Two queues stay apart.** The customer outbox sweep and `ordelo_wa_progress` (`wake_pending`) run as separate background tasks on the same cron tick (`tests/watomation/routers/test_sweep_hooks.py`). A failure in one never skips the other.

## 2. Retention

Owner decisions, 7 December 2026. Each file schedules its own pg_cron purge (all UTC):

| Data | Rule | Job |
| --- | --- | --- |
| `ordelo_wa_subscription.destination` (the chat's phone number) | Set to NULL 30 days after `stopped_at`, or after `expires_at` if never stopped. The row stays as the audit | `job_ordelo_wa_purge` (`40 3 * * *`) |
| `ordelo_wa_invitation` (hash and timestamps) | Deleted 7 days after `expires_at`. A used invitation expires 10 minutes after issue too | same |
| `ordelo_wa_order_event` (ticket, version, milestone, customer event ids, outcome) | Deleted 90 days after `created_at` | same |
| `ordelo_wa_rich_check` / `ordelo_wa_rich` (S3 code checks / unlocked order details) | Checks deleted after 1 day; details deleted with the chat number (30 days) | same |
| `ordelo_wa_profile_check` (S1a code checks) | Deleted after 1 day | `job_ordelo_wa_profile_purge` (`50 3 * * *`) |
| `ordelo_wa_profile` (saved address) | Deleted 12 months after `last_used_at` | same |
| `ordelo_wa_hint` (S6 postcode) | Deleted within the hour after its 2-hour lifetime | `job_ordelo_wa_hint_purge` (`17 * * * *`) |
| `ordelo_wa_entry` (chat-started link token and destination) | Deleted a day after its 24-hour lifetime | `job_ordelo_wa_entry_purge` (`23 * * * *`) |
| `ordelo_wa_order` (the credit row) | Kept with the order. Sales depend on it | none |

Check a run: `SELECT status, return_message, start_time FROM cron.job_run_details WHERE jobid = (SELECT jobid FROM cron.job WHERE jobname = 'job_ordelo_wa_purge') ORDER BY start_time DESC LIMIT 3;`

## 3. Stop sends

**Current objects (after the ADR-0029 cutover).** Confirm that the installed SQL, effective grants and callers match before running these. For mixed peer/backend versions or an unknown manifest use the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). Preserve dual STOP, current grant/quote validation and exclusive payment writer ownership. Reapplying SQL must preserve active emergency revocations.

**There is no control switch** (owner decision, 7 December 2026): order events (every linked web order), the ordinary-order opt-in (S5) and saved details (S1a, `?via=wa` delivery checkouts) are live from the moment the code is deployed. The `ORDELO_WA_*_MODE` rows in `ordelo_config` are no longer read. To stop, use one of these, fastest first:

| Lever | Stops | Keeps |
| --- | --- | --- |
| **Emergency SQL (owner approval)**: revoke the peer's RPCs (below) | Every order-event claim and send, invitation redemption, order-status answer, saved-details code and order-details code, link or summary (S3), immediately, with no deploy | Order pages, kitchen, dispatch, payment; Sales credit; staged order events (they stay `pending`); withdrawal (the stop RPCs stay granted; `ordelo_wa_marketing_withdraw` is not revoked by the list below); the conversation itself |
| Point the Ordelo number's Meta webhook away (owner) | Everything inbound: conversation turns, redemptions, withdrawal requests, saved-details codes | Order-event updates for chats already linked (the database signal and the minute sweep still wake the peer) |
| Stop the peer: `fly scale count 0 -a ordelo-wa-agent` | Everything the peer does, in and out, including stale-thread closes | The signal's and the sweep's wake-ups and the stale-thread job's posts fail quietly; order events stay `pending` |
| Roll back or hide the frontend buttons (deploy) | New invitations and new saved-details checks | Chats already linked |

```sql
-- Emergency stop (run in one transaction, owner approval):
REVOKE EXECUTE ON FUNCTION public.ordelo_wa_order_event_claim(uuid), public.ordelo_wa_redeem_invitation(text, text, text),
    public.ordelo_wa_status(text, text), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_private_link_claim(uuid, text),
    public.ordelo_wa_handover_claim(uuid) FROM service_role;
-- Restore:
GRANT EXECUTE ON FUNCTION public.ordelo_wa_order_event_claim(uuid), public.ordelo_wa_redeem_invitation(text, text, text),
    public.ordelo_wa_status(text, text), public.ordelo_wa_profile_check_claim(text, text, text),
    public.ordelo_wa_rich_claim(uuid, text), public.ordelo_wa_private_link_claim(uuid, text),
    public.ordelo_wa_handover_claim(uuid) TO service_role;
```

**Private order links and handover codes only:** `REVOKE EXECUTE ON FUNCTION public.ordelo_wa_private_link_claim(uuid, text), public.ordelo_wa_handover_claim(uuid) FROM service_role;` (restore with `GRANT ... TO service_role`). The peer's claims then fail, so no new chat link is minted and no handover code is sent. Codes, summaries and order events continue. Links already sent keep working until their binding stops or expires. To revoke one chat's link at once, stop its binding (`stop updates` in the chat, or `ordelo_wa_stop`): the subscription trigger expires every chat-issued grant of that binding.

**Checkout grace.** `ORDELO_WA_CHECKOUT_GRACE_MINUTES` in `ordelo_config` accepts 0–30 minutes (default 15 for missing or invalid values). The shared `ordelo_wa_thread_close_due` deadline is the later of idle expiry and the latest entry claim or unpaid web order/event activity plus grace. Order activity counts only while `requires_payment` and within 35 minutes of order creation; paid orders use checkpoint retention instead. The 24-hour idle cap overrides grace and retention. The job and peer recheck must both use the predicate. Roll back grace by setting the config value to `0` (no code rollback needed).

**14 Dec full SQL rollback.** First revert the peer's `ThreadDatabase.stale()` in `runner.py`, which calls the new predicate. Then restore `ordelo_wa_status`, `ordelo_wa_order_event_claim` and `job_terminate_stale_active_threads_new` from commit `de52c02`, and drop `ordelo_wa_thread_close_due(text, text)` and `ordelo_wa_checkout_grace_minutes()`. This is distinct from setting grace to `0`. Live SQL is ahead of the commit: re-applying the three owner files from `de52c02` would revert the live changes. See the [run report](releases/verify-test-order-local-setup-2026-12-14-ordelo-wa-unpaid-checkout.md).

**Stale-thread closes and marketing consent cards.** There is no separate RPC to revoke: `ordelo_wa_idle_claim` was dropped at the cutover. ORDELO_WA threads come from the shared every-minute `jobTerminateStaleActiveThreadsNew`, which posts them to the peer's `/thread-hooks/ORDELO_WA/terminate-stale-active-threads`; the agent then calls `capture_marketing_consent` or `terminate_conversation`. Pausing that cron also stops restaurant thread cleanup. Stopping the peer stops it for ORDELO_WA only (the posts fail). The consent and thread functions run on the peer's owner-role pool, so the `service_role` revoke above does not stop them.

**Re-applying `notifications/ordelo_wa_progress.sql` re-grants these RPCs, so it undoes an emergency revoke.** Re-apply only from the latest committed file: a pre-cutover version recreates the dropped queue functions with old signatures, and the version committed before 7 December 11:00 still had the mode gate.

While the RPCs are revoked, the peer's calls fail: the `order_status` tool call fails, and no order-event update or code is sent. Withdrawal still works (`ordelo_wa_stop`, `ordelo_wa_dual_stop` and `ordelo_wa_marketing_withdraw` stay granted). After a restore, the next sweep stages one ticket per linked subscription carrying the newest milestone and every unclaimed customer event, so **one catch-up update** is sent, not each missed step.

## 4. Peer rollback

For mixed peer/backend versions or an unknown manifest follow the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery). Only a verified dual-STOP path can serve the inbox. If unavailable, isolate Meta ingress and outbound wakes and record opt-out unavailability.

1. Stop sends first (section 3).
2. `fly releases -a ordelo-wa-agent`. Until an earlier compatible release exists, roll back by pointing the Ordelo number's Meta webhook away from the app (owner only), or stop the machine with `fly scale count 0 -a ordelo-wa-agent`.
3. When an earlier release exists: `fly deploy -a ordelo-wa-agent --image registry.fly.io/ordelo-wa-agent:<previous tag>`. Image tags are on `fly releases --image`. A peer image from before ADR-0029 calls the dropped `ordelo_wa_claim` and 2-argument `ordelo_wa_entry_create`/`ordelo_wa_redeem_invitation` and serves `/progress-wake`, so it cannot run against the current SQL; do not roll back past the cutover.
4. If the backend must roll back too, an older App Runner image ignores the queue (section 1). A pre-cutover backend calls the dropped `ordelo_wa_stage_progress`, so its wakes fail. Keep the SQL in place.

## 5. Open work during a stop or rollback

For mixed or unknown versions also follow the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery), including in-flight settlement and grant protection.

| Work | What happens | Do |
| --- | --- | --- |
| Unpaid, authorised and in-flight orders | Keep their order page and the normal kitchen and rider flow | Nothing |
| `ordelo_wa_order_event` rows still `pending` | Stay queued while sends are stopped | **Never bulk-reset them.** When sends resume, staging supersedes them; the new ticket carries their customer events and the current milestone, sent once |
| Rows `attempted` for more than 5 minutes | The next `ordelo_wa_stage_order_events` marks them `unconfirmed`; they are never re-sent | Nothing |
| Tickets after a chat thread closes | The claim resolves the destination’s next active thread or starts one | Verify the subscription is still eligible and check the destination’s latest checkpoint |
| Active subscriptions | Stay active until `expires_at` (23 h 50 m after binding) or an order-only withdrawal | Nothing |
| Committed attributed orders | Keep their `ordelo_wa_order` credit. Sales and reports keep crediting Ordelo; older reports must not count them back under the restaurant | Keep `admin_dashboard/ordelo_wa_sales.sql` applied |

## 6. Known limits

- **No outside-window template.** A subscription can only send for 23 h 50 m after its Send (the WhatsApp customer-service window). After that it stops sending; the customer needs a fresh invitation from the order page. Owner decision: not in this release.
- **`accepted` means the provider's API accepted the message**, not that the customer received it. No delivery receipts are collected.
- **Coalescing.** Several transitions during an outage or a stop arrive as one message with the newest state.
- **Linked chats only.** A live subscription must name a destination. Each claim uses that destination to find or open the chat thread.
- **The webhook sender is a claim.** The public WhatsApp webhook is unsigned under the existing deployment contract, so a redemption trusts the sender number it is given. The invitation's secret is what proves intent.
- **No real-device test yet.** The owner checks iOS or Android on their own phone during the deployed rehearsal (W6).

## 7. Rehearse a stop

On a verified test manifest: with a linked subscription active, revoke the RPCs (section 3), change the order's state (for example kitchen **Ready**), wait two sweeps and confirm no message arrives. Restore the grants: exactly one message with the current state follows on the next sweep. (The 7 December rehearsal used the old mode switch and the dropped `ordelo_wa_claim`.) For mixed or unknown versions rehearse G9 and dual STOP using the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery).

## 8. Components and the commit each runs

Commits being deployed on 7 December 2026 (branch `feature/ordelo-wa-agg` in each repo): OrdeloAgent `d530f31`, restaurant-agents `1994f37`, restaurant-frontend `5c2c0ba`. All SQL is already live (section 9), including the ADR-0029 cutover applied 7 Dec 2026 22:4x UTC; nothing needs applying at deploy.

| Component | How to check | Before deploy (7 December 2026) |
| --- | --- | --- |
| Backend, App Runner (`rider-agent.ordelo.app`) | `/openapi.json` lists `/web/orders/{order_number}/whatsapp-progress`, `/web/orders/{order_number}/whatsapp-details`, `/web/profile/check`, `/web/hint` | Pre-feature image |
| Frontend, Amplify (`restaurant.ordelo.app`) | `/town?via=wa` renders town links carrying `via=wa`; the order page shows **Get updates on WhatsApp** | Pre-feature |
| Peer, Fly (`ordelo-wa-agent.fly.dev`) | `GET /identity` returns `{"app":"ORDELO_WA",...}`, `GET /healthz` returns ok, `fly releases`; routes `/order-event-wake`, `/details-wake`, `/thread-hooks/ORDELO_WA/terminate-stale-active-threads`, `/web-chat` (no `/progress-wake` or `/conversation-idle-wake`) | v1 from before S5; needs the redeploy |

Deploy order (plan): SQL, then the backend and its sweep, then the peer, then the frontend buttons. There is no switch to turn on: each part is live once deployed. The owner merges and deploys. Production routing values for go-live: `ORDELO_APP_URL` = `https://rider-agent.ordelo.app`, `RESTAURANT_MENU_APP_URL` = `https://restaurant.ordelo.app`, `ORDELO_WA_APP_URL` = `https://ordelo-wa-agent.fly.dev`; switch SQL in [local-testing-runbook.md](local-testing-runbook.md) sections 5 and 7.

## 9. Database objects

**Pending day-1 upgrade:** call `ordelo_wa_stop_order(text,text)` before manually deleting or resetting workflow data. Entry-linked delivery-code sharing defaults off and requires explicit consent for each order; it does not grant the private order page. Invitation-linked chats still require live page proof. The handover signature becomes `ordelo_wa_handover_claim(uuid,text)` with the second argument defaulting to NULL. Emergency REVOKE/GRANT statements above must use the installed signature; verify before executing.

| Object | Defined in | Called by | Tests |
| --- | --- | --- | --- |
| `ordelo_wa_checkout_preference`, `ordelo_wa_checkout_preferences` | `ordering/ordelo_wa_entry.sql` | `utils_common/web_ordering/web_checkout.py` | `tests/sql/test_ordelo_wa_entry_sql.py` |
| `ordelo_wa_effective_milestone`, `ordelo_wa_stop_order` | `notifications/ordelo_wa_progress.sql` | checkout and test helpers; peer via status/claim | `tests/sql/test_ordelo_wa_order_event_sql.py` |
| `ordelo_wa_order` (credit) | `ordering/ordelo_wa_order.sql` | `utils_common/web_ordering/web_checkout.py::create` | `tests/sql/test_ordelo_wa_sql.py` |
| `ordelo_wa_invitation`, `ordelo_wa_subscription` (+ `chat_thread_id`, `event_version`, `sent_state`), `ordelo_wa_order_event`; `ordelo_wa_redeem_invitation(text, text, text)`, `ordelo_wa_stage_order_events`, `ordelo_wa_order_event_claim`, `ordelo_wa_order_event_finish`, `ordelo_wa_status`, `ordelo_wa_stop`, `ordelo_wa_purge` | `notifications/ordelo_wa_progress.sql` (ADR-0029 cutover applied 7 Dec 2026 22:4x UTC) | backend `utils_common/ordelo_wa/progress.py` (`available`, `invite`, `wake_pending`); peer `progress.Progress.order_event` (`POST /order-event-wake`), `Progress.status` (`order_status` tool) and the graph's one-use token redeem node (`graph.py`) | `tests/sql/test_ordelo_wa_sql.py`, `tests/sql/test_ordelo_wa_order_event_sql.py`, `tests/utils_common/ordelo_wa/test_progress_wake.py`; peer `tests/test_progress.py` |
| S3 `ordelo_wa_rich_check`, `ordelo_wa_rich`; `ordelo_wa_rich_offer/_start/_claim/_verify`, `ordelo_wa_full_grant` | `notifications/ordelo_wa_progress.sql` | backend `progress.py` (`details_offered`, `details_start`, `details_verify`; routes `/web/orders/{n}/whatsapp-details[/verify]`); peer `Progress.details` (`POST /details-wake`), which writes the code or summary into the claim's chat thread state (`state_update_dict`) for a graph node to send | `tests/sql/test_ordelo_wa_sql.py` (rich tests), `tests/utils_common/ordelo_wa/test_progress_details.py`, peer `tests/test_progress.py` |
| Private order access (ADR-0027): `ordelo_wa_private`; `ordelo_wa_rich_check.page_grant_id`; `order_access_grant.source_grant_id`, `.subscription_id`; `ordelo_wa_private_link_claim`, `ordelo_wa_handover_claim` (service_role); `ordelo_wa_full_grant_id`, trigger `ordelo_wa_subscription_expire_chat_grants` (owner only) | `notifications/ordelo_wa_progress.sql` (applied 7 Dec 2026) | peer `Progress.details` (link, then code) and `Progress.order_event` (code after rider assigned or on its way), both through the claim's chat thread state; backend `order_access.verify` (`chat_issued`), `web_hooks.view` flags, `/web/access/exchange` (`chat_issued`); frontend `WhatsAppProgress`, `/o/[token]` keeps a working checkout cookie | `tests/sql/test_ordelo_wa_sql.py` (private tests), `tests/watomation/routers/test_web_private_access.py`, `tests/utils_common/web_ordering/test_web_contract.py` (current assignment); peer `tests/test_progress.py`; frontend `WhatsAppProgress.test.tsx`, `app/(web)/o/[token]/route.test.ts` |
| S1a `ordelo_wa_profile`, `ordelo_wa_profile_check`; `ordelo_wa_profile_enabled/_check_start/_check_claim/_check_verify/_read/_remember/_forget/_purge` (cron `job_ordelo_wa_profile_purge`) | `ordering/ordelo_wa_profile.sql` | backend `utils_common/ordelo_wa/profile.py` (routes `/web/profile/*`); peer graph redeem node (`ordelo_wa_profile_check_claim`) | `tests/sql/test_ordelo_wa_profile_sql.py`, `tests/utils_common/ordelo_wa/test_profile.py`, peer `tests/test_progress.py`, frontend `app/api/web/profile/[action]/route.test.ts` |
| S6 `ordelo_wa_hint`; `ordelo_wa_hint_create/_read/_purge` (cron `job_ordelo_wa_hint_purge`) | `ordering/ordelo_wa_hint.sql` | peer `links.OrderingLinks._hinted_link`; backend `utils_common/ordelo_wa/hint.py` (route `/web/hint`) | `tests/sql/test_ordelo_wa_hint_sql.py`, `tests/utils_common/ordelo_wa/test_hint.py`, peer `tests/test_app.py`, `tests/test_location.py`, frontend `lib/web/postcode-hint.test.ts` |
| Chat-started updates: `ordelo_wa_entry` (+ `chat_thread_id`), `ordelo_wa_entry_checkout` (one claim row per checkout); `ordelo_wa_entry_create(text, text, text)`, `ordelo_wa_entry_claim`, `_subscribe` (records the destination), `_destination` (owner only), `_purge`, `ordelo_wa_progress_linked` (cron `job_ordelo_wa_entry_purge`) | `ordering/ordelo_wa_entry.sql` (ADR-0029 cutover applied 7 Dec 2026 22:4x UTC) | peer `links.OrderingLinks.with_entry` (the `send_welcome_message` and `send_menu_link` tools); peer `runner.ThreadDatabase.entry_destination` (`POST /entry-status`); backend `web_checkout.start` (`_claim_entry`), `web_checkout.create` (`_subscribe_chat`), `progress.linked` (view flag `whatsapp_linked`), `entry.status` (route `/web/entry/status`) | `tests/sql/test_ordelo_wa_entry_sql.py`, `tests/utils_common/ordelo_wa/test_entry.py`, `tests/utils_common/ordelo_wa/test_entry_status.py`, `tests/watomation/routers/test_web_entry_status.py`, peer `tests/test_app.py`, `tests/test_entry_status.py`, frontend `app/api/web/{entry,checkout-sessions,orders}/route.test.ts` |
| Sales views `v_admin_sales_daily/_monthly`, `v_ordelo_wa_sales_daily` | `admin_dashboard/ordelo_wa_sales.sql` | restaurant-frontend Sales and WhatsApp Sales routes | `tests/sql/test_ordelo_wa_sql.py` |
| Conversation threads: `ordelo_wa_thread_for_turn`, `ordelo_wa_thread_current`, `ordelo_wa_thread_close`, unique index `thread_ordelo_wa_active_recipient_uq` (one active `ORDELO_WA` row per chat) | `agent_threads/ordelo_wa_threads.sql` (applied 7 Dec 2026); `thread.recipient` widened to `varchar(15)` by restaurant-agents `thread_management/thread_recipient_width.sql` | peer `apps/ordelo_agg/src/ordelo_wa_agent/runner.py` (`GraphRunner` and its thread database, owner-role pool; the LangGraph checkpoint uses `AsyncPostgresSaver` on the same pool) | `tests/sql/test_ordelo_wa_threads_sql.py`; peer `apps/ordelo_agg/tests/test_conversation.py` |
| Marketing consent and dual STOP: table `ordelo_wa_marketing_consent`; `ordelo_wa_dual_stop` and `ordelo_wa_marketing_withdraw` (service_role; the latter withdraws marketing only and leaves order subscriptions alone), `ordelo_wa_consent_due/_issue/_sent/_choose` (owner only) | `notifications/ordelo_wa_consent.sql` (applied 7 Dec 2026) | peer graph intent routing (`graph.py`: marketing -> `ordelo_wa_marketing_withdraw`, "stop updates" -> `ordelo_wa_stop`, "stop all messages" -> `ordelo_wa_dual_stop`; legacy `confirm_stop` cards still accepted until removed); `runner.py` (`ordelo_wa_consent_due/_issue/_sent/_choose`); `consent.py` (the `capture_marketing_consent` card and its callback) | `tests/sql/test_ordelo_wa_consent_sql.py`; peer `tests/test_consent.py` |
| Stale chat threads: `job_terminate_stale_active_threads_new` (cron `jobTerminateStaleActiveThreadsNew`) | `agent_threads/job_terminate_stale_active_threads.sql` (ADR-0029 cutover applied 7 Dec 2026 22:4x UTC) | peer `POST /thread-hooks/ORDELO_WA/terminate-stale-active-threads` (202; the agent calls `capture_marketing_consent` or `terminate_conversation`). The job and peer use `ordelo_wa_thread_close_due()` (idle default 10 minutes, checkout grace default 15). The latest root checkpoint's `retain_thread` keeps an open order's thread active. The 24-hour cap overrides that flag and closes silently, including when consent is due. At a normal idle close, the peer sends the inactivity notice only if the thread has a customer message. | `tests/sql/test_ordelo_wa_stale_threads_sql.py`, `tests/ordelo_datamodels/test_stale_thread_job_sql.py` |
| Order progress (P4, ADR 0020): `order_progress(text, timestamptz)` (service_role); signal `order_progress_changed()` + triggers `order_progress_changed_insert/_update` | `notifications/order_progress.sql` (not yet applied) | backend `utils_common/web_ordering/customer_order_view.py::get_view`; SQL `ordelo_wa_progress_state`, `ordelo_wa_status`; the triggers | `tests/sql/test_order_progress_sql.py` (incl. cutover guard), `tests/sql/test_order_progress_signal_sql.py`, `tests/utils_common/web_ordering/test_web_contract.py` |
| Receipt on request: `ordelo_wa_receipt_resend(text, text)` (service_role) and internal `ordelo_wa_receipt_payload(uuid)` (section 15; applied live 22 Dec 2026) | `notifications/ordelo_wa_receipt.sql` | Peer `send_receipt` (`support_tools.py` `resend_receipt`) | `tests/sql/test_ordelo_wa_receipt_sql.py`, peer `tests/test_support_receipt.py` |
| Support cases: `ordelo_wa_support_case` and its RPCs (section 12) | `notifications/ordelo_wa_support_case.sql` | Peer `escalate_to_overwatch`; `customer_support_hooks` via `utils_common/ordelo_wa/support.py`; operator close and purge | `tests/sql/test_ordelo_wa_support_case_sql.py`, `tests/channels/telegram/test_support_alerts.py` |
| Delivery-instruction revisions: `rider_instruction_update` and its RPCs (section 13) | `ordering/rider_instruction_update.sql` | Peer `update_delivery_instructions`; `customer_support_hooks` via `utils_common/ordelo_wa/instructions.py`; `ordelo/rider_instructions.py` and the Telegram rider callback | `tests/sql/test_rider_instruction_update_sql.py`, `tests/utils_common/ordelo_wa/test_rider_instructions.py`, `tests/ordelo/test_rider_instructions.py`, `tests/channels/telegram/test_rider_instruction_ack.py` |
| Dropped at the cutover: `ordelo_wa_delivery`, `ordelo_wa_stage_progress`, `ordelo_wa_claim`, `ordelo_wa_finish`, `ordelo_wa_idle_threads`, `ordelo_wa_thread_held`, `ordelo_wa_idle_claim` | `migrations/ordelo_wa_order_event_cleanup.sql` (history) | none | `tests/sql/test_ordelo_wa_stale_threads_sql.py` |


## 10. Conversational agent (shipped, ADR-0029)

The peer (`restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/`) follows the SFCS agent pattern ([ADR-0029](../../restaurant-agents/docs/adr/0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md)). Built on branch `feature/ordelo-wa-chat-agent`; its SQL was applied live 7 Dec 2026 22:4x UTC.

- **Inbound.** `inbound.py` only validates, dedupes and passes the text and WhatsApp profile name to `runner.py`. There is no intent classifier, privacy text screen, deterministic menu branch or separate turns store.
- **Chat thread.** `GraphRunner` takes the chat thread from `ordelo_wa_thread_for_turn`, checkpoints with `AsyncPostgresSaver` on its pool, holds a per-sender lock and repairs a malformed tool-call tail. A customer-started thread is seeded with the profile name and "Call tool send_welcome_message". An order-started thread is seeded with order context and `welcomed=true`. The model comes from the same `LLMSettings` as SFCS.
- **State.** `AgentState` (`graph.py`) holds messages, `wa_name`, `welcomed`, `retain_thread`, `ask_for_consent`, `linked_orders` (by order number: milestone, version, subscription and flags), `private_details`, `pending_stop` and `consent_prompt_until`.
- **Lookup tools** (results go back to the model): `list_towns`, `restaurants_in_town`, `search_menu`, `opening_hours`, `order_eligibility` (the postcode is passed out of band) and `order_status` (`ordelo_wa_status`).
- **Action tools** (send, then end the turn): `send_welcome_message` composes the welcome and a factual first answer when needed. `send_menu_link` sends the validated town or postcode picker and registers checkout attribution when available. `send_options` can offer **Open menu** or **Check status**. `send_order_finder` opens existing website verification. `confirm_stop`, `capture_marketing_consent` and `terminate_conversation` handle lifecycle choices. The location card can use `ordelo_config.ORDELO_WA_MENU_IMAGE_URL`. There is no welcome during a model outage.
- **One-use tokens.** `ORDELO-INV-` and `ORDELO-ME-` messages go to a redeem node out of band; the thread records only "[one-use Ordelo token]". Invitation redemption passes the sender to `ordelo_wa_redeem_invitation`.
- **Withdrawal (no STOP card since 15 Dec 2026).** Clear requests act without the model and are acknowledged only after the write: "no more offers" runs `ordelo_wa_marketing_withdraw` (marketing only, order updates continue); "stop updates" or "unsubscribe from updates" runs `ordelo_wa_stop` (order updates only, including private-grant expiry); "stop all messages" runs `ordelo_wa_dual_stop`. A bare STOP or "unsubscribe" gets a plain-language question and no write; a short answer straight after it ("offers", "updates", "all") acts without the model. Paraphrases use the model tool `withdraw_marketing`. Cards issued earlier (one-use hashed tokens in `pending_stop`, 24 h) are still honoured until the compatibility callback is removed. Public hold intercepts inbound withdrawals while outbound wakes continue; check withdrawal with the hold off.
- **Order events.** `Progress.order_event` claims the ticket, runs the graph `persist_only` on the claim's chat thread with an authoritative system message, updates `linked_orders` and `retain_thread` (a version at or below the stored one changes nothing), stores the order-page URL `{storefront}/town/{town}/orders/{order}` in `order_pages` once the claim's `town` is a valid slug and the order is past `awaiting_payment`, sends the update text when `update_due` as plain text (no STOP line since 15 Dec 2026); the payment receipt may carry a **Track order** card. It finishes the ticket, then tries `ordelo_wa_handover_claim` for rider assigned or on its way. One app lock serialises order-event handling.
- **Order details.** The check code, order details and the private **Open order page** link are written into the claim's chat thread state with `state_update_dict`, sent by a graph node and recorded in history without their values. The delivery (handover) code is sent by an agent event run instead: the agent sees it, keeps it in the chat history and can repeat it when asked (restaurant-agents ADR-0029, 17 Dec 2026 amendment). The claim resolves the subscription destination to a current thread.
- **Stale threads.** Section 9. The peer answers 202 `{job_run_id, received_count, queued_count}`; The peer closes directly at the 24-hour idle cap. For normal idle candidates the graph calls `capture_marketing_consent` when due, or `terminate_conversation`.
- **Routes.** `/healthz`, `/identity`, `/web-chat`, `POST /entry-status` (in-progress check, see "One order at a time" below), `POST /order-event-wake` (`X-Ordelo-Event`, 204, background), `POST /details-wake` (`X-Ordelo-Details`), `POST /thread-hooks/ORDELO_WA/terminate-stale-active-threads`. `/progress-wake` and `/conversation-idle-wake` are gone.

### Conversation accuracy

- Order questions and **Check status** re-read sender-scoped status, excluding unpaid orders even for an exact number. A generic or per-order tap goes through the model, forced to call `order_status` first: no orders leads to the menu flow, one to its status, and several to per-order reply buttons (up to three) or a list (up to ten), not another generic Check status button. `customer_turn` provides a deterministic fallback if the model sends nothing. The order finder uses the existing website proof flow.
- One UTC instant per inbound turn anchors elapsed and scheduled time. The reply displays UK time. The status read returns optional timestamps from the order, current fulfilment summary and confirmed customer events. Delivery arrival remains unknown when the source has no arrival estimate. The event milestone and its serialization are unchanged.

**Menu location update (17 December).** A pin or a full postcode resolves the nearest listed storefront town within 10 miles. Open that town directly with an optional editable delivery hint. The customer confirms delivery separately. Browse towns always opens the picker. This supersedes earlier generic hint-only navigation for new matched links.

- The shopping welcome sends two messages in sequence. The greeting offers typing a postcode or tapping **Open Menu** to go straight to the town chooser. The second message offers WhatsApp’s native **Send location** button. WhatsApp Web may ask the customer to view that second message on a phone. The chooser opens the town’s restaurant list without asking for location or changing delivery or collection mode. The model writes navigation follow-ups from the verified lookup outcome. The app builds the attributed URL and enforces the active-order guard. Older valid reply buttons and native location requests still work. [Shopping welcome in the peer guide](../../restaurant-agents/docs/ordelo_whatsapp_support.md#shopping-welcome)
- Live orderability and the mode-specific published hours forecast are separate results. The public hours endpoint can carry a UTC instant derived by the peer for a relative request. A user-supplied ambiguous London wall time needs clarification.

| Database object | Peer caller | Verification |
| --- | --- | --- |
| [`ordelo_wa_status(text, text)`](../ordelo_datamodels/notifications/ordelo_wa_progress.sql) | `Progress.status` in `apps/ordelo_agg/src/ordelo_wa_agent/progress.py` | [Sender scope and timing](../tests/sql/test_ordelo_wa_sql.py) · [Queue separation](../tests/sql/test_ordelo_wa_order_event_sql.py) |
| [`ordelo_wa_profile_town(text)`](../ordelo_datamodels/ordering/ordelo_wa_profile.sql) | `ConversationActions.saved_town` in `apps/ordelo_agg/src/ordelo_wa_agent/graph.py` | [Profile authorization](../tests/sql/test_ordelo_wa_profile_sql.py) |

### Discovery

The peer reads public town, menu, hours and eligibility facts from
`RESTAURANT_MENU_APP_URL` without a shared credential.

### One order at a time and chat-link saved details

A shopping link cannot start an order while its chat has an order in progress
([ADR-0030](../../restaurant-agents/docs/adr/0030-ordelo-one-order-in-progress-per-chat.md)).
"In progress" means the chat's current thread has `retain_thread = True` in the
peer's agent state. Order rows are never read for this.

**Route chain.** Only links that carry an entry token are checked. The check runs
when the link opens and again at checkout start.

1. Storefront `POST /api/web/entry` (link opens) or OrdeloAgent `web_checkout.start()` (checkout start, `basket` and `entry` set).
2. OrdeloAgent `POST /web/entry/status` (`X-Ordelo-Web-Key`), `utils_common/ordelo_wa/entry.py` `status()`.
3. Peer `POST /entry-status` with `{token_hash}` (sha256 of the entry token).
4. SQL `ordelo_wa_entry_destination(text)` ([ordelo_wa_entry.sql](../ordelo_datamodels/ordering/ordelo_wa_entry.sql)) gives the chat. It also finds expired links until the purge removes them.
5. The peer reads that chat's current thread and checks `retain_thread` and the open order.

The storefront replaces the page with a notice naming the order and a **Back to
WhatsApp** button. At checkout start OrdeloAgent answers 409
`{"error": "order_in_progress", "order_number", "whatsapp_url"}`. The phone number
never leaves the database or the peer.

**Fail open.** Any error or timeout lets the customer through. The budgets are
2.5 s for the storefront, 2 s for OrdeloAgent and 1.5 s for the peer, which
returns 503 on any error.

**Log markers** (no token, token hash or phone number in any):

| Service | Marker |
| --- | --- |
| Storefront | `[Web API] entry status=<in_progress\|clear\|error>` |
| OrdeloAgent | `ordelo_wa entry_status result=<in_progress\|clear> reason=<ok\|ExceptionType\|http_<code>\|bad_body>` |
| OrdeloAgent | `web_checkout start refused=order_in_progress` |
| Peer | `ordelo_wa: entry_status result=<in_progress\|clear\|error>` |

**Re-claims.** Every checkout that carries the token during the link's 24 hours
claims it (`ordelo_wa_entry_checkout`), and each order subscribes the chat. The
storefront keeps the entry cookie after a checkout.

**Saved details**
([ADR-0031](../../restaurant-agents/docs/adr/0031-ordelo-claimed-link-proves-chat-for-saved-details.md),
[ordelo_wa_profile.sql](../ordelo_datamodels/ordering/ordelo_wa_profile.sql)):

- A delivery checkout that claimed a link is proven for that link's chat. It gets the saved address with no code, plus Remember, Replace and Forget. `/web/profile/status` returns `"proof": "link"`.
- Every other delivery checkout gets the code option (`ORDELO-ME-`, `"proof": "code"`). The code releases the saved details only. It does not subscribe the chat or move Sales credit.
- Saved details also hold the customer contact (name and phone, column `contact`; web customer contact, ADR 0025 D11, live 19 Dec 2026). Remember saves the contact with the address; Forget takes a scope (`address`, the default, `contact` or `all`) and clears only what it names.
- Collection checkouts get the same link or code proof but a **contact-only** path: they fill and save the name and phone and never touch the saved address.
- The postcode-match rule applies to the saved address.

**Database: live since 8 Dec 2026 ~16:22 UTC** (owner approval, one transaction each, in this order):
`ordering/ordelo_wa_entry.sql`, `ordering/ordelo_wa_profile.sql`, `notifications/ordelo_wa_receipt.sql`
(the full receipt is chosen through the claim table), then `migrations/drop_ordelo_wa_profile_return.sql`
(a no-op: nothing was live). Re-apply in the same order. `drift_check.py` needs pgvector in the local scratch
database; without it, compare function bodies read-only. The deployed code already runs against this SQL: every
checkout re-claims a link and saved details work with link or code proof.

**Deploy order:** the peer first (`/entry-status` is additive), then OrdeloAgent, then the storefront. Until the peer
is deployed, OrdeloAgent's check fails open. Evidence: [release report](releases/in-progress-block-and-saved-details-2026-12-08.md).

**Scope.** Membership is limited to provider-neutral preparation and offline authorization checks. Keep member auth, email/SMTP, member traffic, buyer cookies and history collection absent on rollout and restore. No member operation or member challenge is exposed. [G7 boundary](../plans/ordelo-wa-conversation/release-readiness.md#membership-preparation-and-g7) The [overarching plan](../plans/ordelo-wa-conversation/README.md) and [technical implementation and release plan](../plans/ordelo-wa-conversation/technical-implementation.md) hold the design. Use the [full-release cutover and mixed-version recovery](../plans/ordelo-wa-conversation/release-readiness.md#cutover-and-mixed-version-recovery) for partial deployment. The release must record its actual revisions, effective roles, cron schedules and operating evidence in this runbook.

## 11. WhatsApp support: status facts and deploy order

`ordelo_wa_status` adds `timing.rider_picked_up_at` for deliveries (the first `food_collected` event time, approximate, not an arrival estimate), `payment_state` from `order_progress`, and `restaurant_phone` from `restaurant_master.public_phone`. Missing facts are omitted. Use the restaurant's public number, not an admin's number. The [backfill](../ordelo_datamodels/migrations/restaurant_public_phone.sql) only fills empty (NULL) values. The event milestone is unchanged.

**Deploy order (owner approval).** Check the installed definitions first. The backend routes and the peer tools need the new RPCs. Where missing, install the SQL before deploying callers: the public phone column and progress projection before the updated `ordelo_wa_status`, then the support case and instruction RPCs. Deploy OrdeloAgent with both routes and the Telegram handlers before enabling the peer tools.

**Routing guard.** The database POSTs after commit to `ORDELO_APP_URL`, not `ORDELO_WA_APP_URL`, and falls back to `https://agent.ordelo.app` if the setting is absent or blank. Do not move `ORDELO_APP_URL` to a host without both `/customer-support/*` routes, including on rollback. The database can save a case or revision even if the POST fails. There is no sweep to replay it. Both routes are hidden from OpenAPI and return 204 even for missing or invalid tickets; 204 alone does not prove a claim, an apply or a send. Verify the actual host revision and a controlled end-to-end result before switching traffic.

**Stop or roll back.** There is no separate backend feature switch for these two flows. Stop the affected peer tool before rolling back the backend. For an emergency SQL stop (owner approval), verify the effective caller roles, then revoke `EXECUTE` from `service_role` as follows. Restore with `GRANT EXECUTE ... TO service_role` once the receiving host is ready. Reapplying the owner SQL re-grants access.

| Flow | Stop new work | Also stop unclaimed POSTs |
| --- | --- | --- |
| Overwatch cases | `ordelo_wa_support_raise(text, text, text, text)` | `ordelo_wa_support_claim(uuid)` |
| Rider instructions | `rider_instruction_save(text, text, text)` | `rider_instruction_claim(uuid)` |

This does not undo work already claimed, notes already applied or messages already sent. The section 3 progress stop does not revoke these RPCs. A customer's order-only withdrawal (`stop updates`) ends their order binding, not an existing case or an orderless escalation.

## 12. Overwatch support cases

[`ordelo_wa_support_case`](../ordelo_datamodels/notifications/ordelo_wa_support_case.sql) keeps one open case per order (or chat if there is no order) and category. The peer calls `ordelo_wa_support_raise`. An order-linked case needs an active subscription for the sender. If there are no eligible Overwatch recipients, the RPC returns `unavailable` without writing a case.

- The database sends a one-time ticket in `X-Ordelo-Support` to `/customer-support/overwatch-alert`. After the 204, `ordelo_wa_support_claim` consumes it and looks up linked Overwatch admins who have selected Telegram. The restaurant-admin bot sends one plain-text alert per eligible chat. It includes the order and stage if known, the category, UK time and a scrubbed summary if present, not a transcript.
- `ordelo_wa_support_record` adds successful and failed Telegram API send counts. These are not read receipts. An open case is re-alerted only if the customer asks again: after five minutes from the last raise or reminder, or after one minute while `recipients_ok = 0`. There is no automatic retry.
- **Close and purge (owner approval).** `ordelo_wa_support_close(case_id)` closes a case and clears any unclaimed ticket; the same issue can be raised again. `ordelo_wa_support_purge()` deletes cases raised more than 30 days ago, open or closed, and returns the count. There is no scheduled purge; until it is run, the case retains the chat number and summary. See [to-do](to-do.md).

## 13. Customer delivery-instruction updates

The peer calls `rider_instruction_save` for a delivery with an active subscription for the sender. [`rider_instruction_update`](../ordelo_datamodels/ordering/rider_instruction_update.sql) stores one row per revision, with the customer text, dispatch, ticket and timestamps. Updates are accepted until the order is delivered, including while the rider is on the way after pickup (owner decision, 14 Dec 2026). Save and apply refuse them once the order has finished (delivered, completed, cancelled, declined, no rider found or payment released). A collection order is not eligible.

- The database sends an `X-Ordelo-Instructions` ticket to `/customer-support/rider-instructions`. After the 204, `rider_instruction_claim` consumes the ticket. The backend rebuilds `food_order.notes` from the kitchen note, checkout instructions, latest chat instruction and map-pin note where present. It shortens the chat instruction to fit the rider card. `rider_instruction_apply` writes only the latest revision and checks that the kitchen note has not changed and that it is still in time.
- If there is an inflight rider with an open rider thread, the rider agent attempts to edit the existing Telegram job card, then sends a new **📝 Heads up** reply with the latest notes. The new message can still go out if the edit fails; it does not resend the card. WhatsApp sends the text reply only, with no card edit or button. `rider_instruction_mark_notified` records the dispatch and notification timestamp after the send, on a best-effort basis.
- Telegram's optional **👍 Got it** (`ri1`) calls `rider_instruction_acknowledge` for the latest notified revision on the rider's current inflight dispatch. The first successful tap publishes `rider_instructions_acknowledged` for the customer chat. A second tap does not publish it again; it is not a delivery guarantee.
- **Recovery and retention.** A saved revision does not mean the notes were applied or the rider was told. Check `applied_at`, `notified_at`, `acknowledged_at` and the hook logs. There is no automatic retry; the customer can submit a new revision while the order is still eligible. There is no purge RPC or schedule for revision text. Cleaning up revision rows would not remove notes already copied to the order or messages already sent.

## 14. Rider location in the chat (14 Dec 2026)

Owner decisions L1-L7 are in the [original plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-rider-location/PLAN.md). After pickup, a customer asking where the rider or the food is gets a one-time WhatsApp location pin or a rider prompt. The arrival estimate (D32) is not built.

- **One decision, in SQL.** The peer tool `share_rider_location` calls `ordelo_wa_rider_location_request` ([`rider_location/ordelo_wa_rider_location.sql`](../ordelo_datamodels/rider_location/ordelo_wa_rider_location.sql)). It checks the chat's active subscription and that the order is a delivery, then calls `wa_location_demand` ([`rider_location/wa_location.sql`](../ordelo_datamodels/rider_location/wa_location.sql)), the same function `WaLocation.request` uses for the restaurant agents. The rows are `wa_location_request` with `location_requested_by = 'ordelo_wa'`, `requester_id` = the chat phone and no `callback_url`.
- **Anti-spam.**
  - An observation from the last 5 minutes (rider GPS, or the pickup point recorded at pickup) is re-shared without asking the rider.
  - A prompt sent in the last 5 minutes coalesces the next ask (`waiting`).
  - The chat may prompt a dispatch's rider at most twice, counting prompts actually sent by any requester. After that the result is `limit_reached`: the last pin is re-shared and the chat offers to pass it to the support team. `ordelo_wa_support_raise` returns `recent` for a repeat, so no second alert goes out.
  - The restaurant agents (customer, restaurant_admin) are not capped.
- **Rider prompt.** On `prompt` the database POSTs an `X-Ordelo-Location: <request_id>` ticket to `/customer-support/rider-location`. After the 204, `ordelo_wa_rider_location_prompt_claim` claims it once and `WaLocation.prompt_rider` runs the rider agent. The rider reads "Your customer is asking where you are." On Telegram the prompt ends "👇 Tap 📍 Share current location at the bottom of your screen", because the location button sits under the message box and inline buttons cannot ask for a location. It is a normal send, so it notifies the rider.
- **Pin back to the chat.** The rider's share (Telegram button or WhatsApp) fulfils every pending row. A Telegram button share has no reply-to; several pending rows on the rider's one inflight job still count as one match. The chat claim takes every fulfilled chat row with the same observation and destination together, so one share sends one pin (live 14 Dec 2026: before the fix, a prompt plus an "already asked" row sent the same pin twice). For a chat row, `WaLocation.route_fulfilled_request` POSTs the same ticket to the peer's `/rider-location-wake`. The peer runs `ordelo_wa_rider_location_claim` (once; it rechecks the subscription, the exact inflight row and `pickedup`), sends the pin quoting the order's receipt, writes a thread note and calls `ordelo_wa_rider_location_finish`. A fresh pin found in the turn goes through the same claim, send and finish directly.
- **Recovery.** The minute customer sweep re-wakes chat tickets that were fulfilled in the last 10 minutes but never claimed (`ordelo_wa_rider_location_unclaimed`), for a lost wake or the peer being down. A send that raised is finished as `send_failed` and never repeated.
- **Not followed up (accepted).** A rider prompt that fails after the chat said "I've asked your rider" is marked `failed`. It frees the cooldown and does not count toward the cap, but the customer is not told; their next ask prompts again. A lost pg_net POST leaves the ask coalescing for up to 5 minutes. See `docs/to-do.md`. A prompt the rider never answers stays `pending` after delivery until the rider's next share or a new demand expires it; every path rechecks the exact inflight job, so it is never acted on.
- **Checking a case.** Run `SELECT location_requested_by, status, wa_location_prompt_time, wa_request_message_id, route_attempt_count, last_route_attempt_time, route_error, routed_at FROM wa_location_request WHERE order_number = '<order>' ORDER BY created_at` under `BEGIN READ ONLY`.

## 15. Receipt on request (SQL and peer released 22 Dec 2026)

[Original plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/customer-receipt-plan.md). When a customer asks for a receipt, the peer tool `send_receipt` calls `ordelo_wa_receipt_resend(sender, order or NULL)` ([`ordelo_wa_receipt.sql`](../ordelo_datamodels/notifications/ordelo_wa_receipt.sql)) and sends the result in the chat.

- **Results.** `ok` (the receipt, payment state and date paid), `choose` (several orders), `not_charged` (the hold was released) or `no_access` (nothing linked to this sender).
- **Read-only.** It never writes to `ordelo_wa_receipt`, so it cannot use up the automatic receipt, and it can be repeated.
- **Access.** Only a live link between this chat and the order counts. A summary-only chat gets no items or prices.
- **Deploy order.** `ordelo_wa_receipt.sql` was applied live 22 Dec 2026 09:58 UTC (owner approval); the live function bodies and grants were compared with the file and match. The peer followed the same day (Fly v17); a live request in the chat has not been checked yet. The file also redefines `ordelo_wa_receipt_take`, which the automatic receipt uses; its result is unchanged.
- **Stop.** Revoke `EXECUTE` on `ordelo_wa_receipt_resend(text, text)` from `service_role` (owner approval). The automatic receipt keeps working. Restore with the matching `GRANT`.
