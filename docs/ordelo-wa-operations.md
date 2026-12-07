# Ordelo WhatsApp progress: operations

How to stop, roll back and reason about the Ordelo WhatsApp (ORDELO_WA) progress feature: a `?via=wa` shopping link, Ordelo Sales credit, and progress-only WhatsApp updates after one Send from the order page. Written for the S4 release on 7 December 2026 ([handoff](../plans/ordelo-whatsapp-aggregator/s4-release-handoff.md), [decisions](../plans/ordelo-whatsapp-aggregator/decisions.md)).

The database objects are in `ordelo_datamodels/ordering/ordelo_wa_order.sql` (credit), `notifications/ordelo_wa_progress.sql` (invitations, subscriptions, delivery queue, retention) and `admin_dashboard/ordelo_wa_sales.sql` (Sales views). The peer is `restaurant-agents/apps/ordelo_agg` ([DEPLOYMENT.md](../../restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md)).

## 1. Worker inventory and fencing

Every process that can publish, stage, claim or sweep progress work, checked on 7 December 2026. "Grant" is what Postgres allows the process's credentials; "code" is what the deployed code actually calls.

| Process | Revision | Can read `ordelo_wa_*` | Can claim (`ordelo_wa_claim`) | When the mode is `off` |
| --- | --- | --- | --- | --- |
| pg_cron `job_customer_outbox_sweep` (every minute) | live SQL | No. It only POSTs `/customer-hooks/outbox-sweep` to `ORDELO_APP_URL` through `app_hook_post` | No | Still POSTs every minute; the backend's `wake_pending` stages nothing |
| pg_cron `job_ordelo_wa_purge` (03:40 UTC daily, after W2 is applied) | live SQL | Owner role (`postgres`) | No | Still runs; retention does not depend on the mode |
| Other pg_cron jobs (23 listed in `cron.job`) | live SQL | No job body references `ordelo_wa_*` | No | Unaffected |
| `fly_idle_suspend` (every 15 minutes) | live SQL | n/a | n/a | Only touches apps in `fly_config` (`bnat-agent`, `sfcs-agent`). `ordelo-wa-agent` is **not** in it, so it is never suspended by this job |
| OrdeloAgent backend, local uvicorn on 3100 (`rider-agent-test.ordelo.app`, the current `ORDELO_APP_URL`) | `feature/ordelo-wa-agg` `f44c833` | Grant: yes (direct pool as `postgres`, the owner). Code: `ordelo_wa_progress_enabled`, `_issue_invitation`, `_stage_progress` only | Grant: yes. Code: no | `available()` is false, so `/web/orders/{n}/whatsapp-progress` returns 404; `stage_progress` returns no tickets, so no wake |
| OrdeloAgent customer notifier (same process) | same | `sweep_pending` reads `notification_outbox` and `order_notification_subscription` only; `ordelo_wa_delivery` has no key to the outbox (tested). After each published customer event, `publish` also calls `wake_pending(order_number)` (a second, per-order publisher: on 7 December the rider-assigned message went out 6 s after the rider's Accept, before the minute sweep) | No | `stage_progress` stages nothing; publishing continues |
| OrdeloAgent backend, AWS App Runner (`rider-agent.ordelo.app`) | Pre-feature image: its `/openapi.json` has no `/whatsapp-progress` route (66 paths, against 67 locally) | Grant: yes (same credentials). Code: none | Grant: yes. Code: no | Not reached while `ORDELO_APP_URL` is the test host. If `ORDELO_APP_URL` points at it before it is redeployed, progress is **silently not staged** in any mode and attributed checkouts write **no credit row**. Nothing breaks, but deploy the backend before the mode goes `on` |
| Ordelo peer, Fly `ordelo-wa-agent` (`lhr`) | Release v1 only, image `deployment-01M97SBT48B0NZ04TSAJ5NBEXM`, owner-deployed 08:19 UTC from a working tree later committed as `1301fb2` (09:21); `1698b56` changes only a notebook. The image has no commit label, so this match is believed, not verified | Through RPCs (`service_role`): `_redeem_invitation`, `_status`, `_stop`, `_claim`, `_finish`. Table reads: no | **Yes, and the only caller in code** | RPCs refuse: redeem returns NULL, status returns `[]`, claim returns NULL. STOP still works |
| Ordelo peer, local on 3101 (`rest-agent-test.ordelo.app`, the current `ORDELO_WA_APP_URL`) | `feature/ordelo-wa-agg` `1698b56` | Same as Fly | Yes (same code) | Same as Fly |
| Restaurant agents on Fly (`bnat-agent`, `sfcs-agent`, suspended) | Images from 13 and 30 November | Grant: the shared `sbase_ordelo_*` service key can execute the RPCs. Code: none | Grant: yes. Code: no | Unaffected |
| restaurant-frontend (Next.js server routes) | Local `0b368df`; Amplify production renders no `via=wa` links (pre-feature) | Sales views only (`v_admin_sales_*`, `v_ordelo_wa_sales_daily`) with its server key | No | Sales keep reading committed credit |
| Orphan S1 tables (`ordelo_wa_challenge`, `_peer_command`, `_peer_nonce`, `_shopping_claim`, `_shopping_scope`) | live only | `service_role` can read and write them; no code calls them | n/a | n/a. Separate cleanup ([to-do](to-do.md)) |
| `supabase_read_only_user`, `supabase_admin` (backups) | Supabase | Read | No | n/a. Their `pg_dump` sessions hold share locks, so DDL on these tables must use `lock_timeout` |

**The fence.** `ordelo_wa_invitation`, `_subscription` and `_delivery` are revoked from `PUBLIC`, `anon`, `authenticated` and `service_role`, so no REST client can read the queue or a chat number directly; everything goes through the SECURITY DEFINER RPCs, which are revoked from `anon` and `authenticated` (`tests/sql/test_ordelo_wa_sql.py::test_worker_fence_grants`, checked on live). The claim itself is fenced **by code, not by grants**: `service_role` and the owner role can execute `ordelo_wa_claim`, and only the peer calls it. Every claim also rechecks the mode, the subscription and the current state, and one ticket is claimed once, so a stray caller could at worst send a current, correct message early. Tightening this to a dedicated peer role is in [to-do](to-do.md).

**Two queues stay apart.** The customer outbox sweep and `ordelo_wa_progress` run as separate background tasks on the same cron tick (`tests/watomation/routers/test_sweep_hooks.py`). A failure in one never skips the other.

## 2. Retention

Owner decision, 7 December 2026. `ordelo_wa_purge()` runs daily as pg_cron `job_ordelo_wa_purge` (`40 3 * * *` UTC) and returns its counts as `jsonb`.

| Data | Rule |
| --- | --- |
| `ordelo_wa_subscription.destination` (the chat's phone number, the only personal data) | Set to NULL 30 days after `stopped_at`, or after `expires_at` if never stopped. The row stays as the audit |
| `ordelo_wa_invitation` (hash and timestamps) | Deleted 7 days after `expires_at`. A used invitation expires 10 minutes after issue too |
| `ordelo_wa_delivery` (state, timestamps, outcome) | Deleted 90 days after `created_at` |
| `ordelo_wa_order` (the credit row) | Kept with the order. Sales depend on it |

Check a run: `SELECT status, return_message, start_time FROM cron.job_run_details WHERE jobid = (SELECT jobid FROM cron.job WHERE jobname = 'job_ordelo_wa_purge') ORDER BY start_time DESC LIMIT 3;`

## 3. Stop sends

```sql
UPDATE ordelo_config SET config_value = 'off' WHERE config_key = 'ORDELO_WA_PROGRESS_MODE';
SELECT ordelo_wa_progress_enabled('<a recent attributed order>');   -- expect false
```

Never delete the row: an absent row also means off, but `off` keeps the switch visible. With the mode `off`:

- Invitations stop: the order page's **Get updates on WhatsApp** returns 404 (`whatsapp_updates_unavailable`).
- Redemption stops: a Send of an invitation gets "This update link has expired or already been used…".
- Chat questions get "I can share progress for orders linked to this chat…", because the status read returns nothing.
- Sends stop: `stage_progress` stages no row and returns no ticket, and any ticket already pending fails its claim.
- STOP still works.
- Order pages, the kitchen, dispatch, payment and the storefront `?via=wa` credit all carry on. Credit rows are still written for attributed checkouts.

Turning it back on (`test` or `on`) restarts sends with **one catch-up message** per active subscription whose state changed while it was off: the newest state, not each missed step.

## 4. Peer rollback

1. Stop sends first (section 3).
2. `fly releases -a ordelo-wa-agent`. On 7 December there is only v1, so there is no earlier release. Until a second release exists, roll back by pointing the Ordelo number's Meta webhook away from the app (owner only), or stop the machine with `fly scale count 0 -a ordelo-wa-agent`.
3. When an earlier release exists: `fly deploy -a ordelo-wa-agent --image registry.fly.io/ordelo-wa-agent:<previous tag>`. Image tags are on `fly releases --image`.
4. If the backend must roll back too, an older App Runner image ignores the queue (section 1). Keep the SQL in place.

## 5. Open work during a stop or rollback

| Work | What happens | Do |
| --- | --- | --- |
| Unpaid, authorised and in-flight orders | Keep their order page and the normal kitchen and rider flow | Nothing |
| `ordelo_wa_delivery` rows still `pending` | Stay queued; a claim with the mode off returns NULL and leaves them | **Never bulk-reset them.** When sends resume, staging supersedes stale rows and sends the current state once |
| Rows `attempted` for more than 5 minutes | The next `stage_progress` marks them `unconfirmed`; they are never re-sent | Nothing |
| Active subscriptions | Stay active until `expires_at` (23 h 50 m after binding) or STOP | Nothing |
| Committed attributed orders | Keep their `ordelo_wa_order` credit. Sales and reports keep crediting Ordelo; older reports must not count them back under the restaurant | Keep `admin_dashboard/ordelo_wa_sales.sql` applied |

## 6. Known limits

- **No outside-window template.** A subscription can only send for 23 h 50 m after its Send (the WhatsApp customer-service window). After that it stops sending; the customer needs a fresh invitation from the order page. Owner decision: not in this release.
- **`accepted` means the provider's API accepted the message**, not that the customer received it. No delivery receipts are collected.
- **Coalescing.** Several transitions during an outage or a stop arrive as one message with the newest state.
- **The webhook sender is a claim.** The public WhatsApp webhook is unsigned under the existing deployment contract, so a redemption trusts the sender number it is given. The invitation's secret is what proves intent.
- **No real-device test yet.** The owner checks iOS or Android on their own phone during the deployed rehearsal (W6).

## 7. Rehearse `off`

During a run with an active subscription in `test`: set the mode to `off`, change the order's state (for example kitchen **Ready**), wait two sweeps and confirm no message arrives and no `ordelo_wa_delivery` row is created. Set `test` again: exactly one message with the current state follows on the next sweep. Evidence goes in the release report.

## 8. Components and the commit each runs

| Component | How to check | 7 December 2026 |
| --- | --- | --- |
| Backend, App Runner (`rider-agent.ordelo.app`) | `/openapi.json` lists `/web/orders/{order_number}/whatsapp-progress` | Not present: pre-feature image; its commit is not recorded |
| Backend, local (`rider-agent-test.ordelo.app`) | same | Present; `f44c833` |
| Frontend, Amplify (`restaurant.ordelo.app`) | `/town?via=wa` renders town links carrying `via=wa`; the order page shows **Get updates on WhatsApp** | No `via=wa` links: pre-feature |
| Frontend, local (`restaurant-test.ordelo.app`) | same | Present; `0b368df` |
| Peer, Fly (`ordelo-wa-agent.fly.dev`) | `GET /identity` returns `{"app":"ORDELO_WA",...}`, `GET /healthz` returns ok, `fly releases` | v1; owner-deployed 08:19 UTC from a working tree later committed as `1301fb2` (09:21); `1698b56` changes only a notebook. The image has no commit label, so this match is believed, not verified |

Deploy order (plan): SQL, then the backend and its sweep, then the peer, then the frontend button, then the mode last. The owner merges and deploys. Production routing values for go-live: `ORDELO_APP_URL` = `https://rider-agent.ordelo.app`, `RESTAURANT_MENU_APP_URL` = `https://restaurant.ordelo.app`, `ORDELO_WA_APP_URL` = `https://ordelo-wa-agent.fly.dev`; switch SQL in [local-testing-runbook.md](local-testing-runbook.md) sections 5 and 7.
