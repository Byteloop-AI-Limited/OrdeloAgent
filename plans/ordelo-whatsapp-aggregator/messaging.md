# Ordelo WhatsApp aggregator: messaging, outbox, grants and hosting (research)

- Date: 2026-12-05. Branch `feature/ordelo-wa-agg` (OrdeloAgent, clean at `3db0a50`).
- Scope: research only. No live calls, DB queries or deploys. Every claim below is from source read today. Source was inspected with local shell reads of the same checkouts. The Rex block `OrdeloWhatsAppAgg` was only captured, and it held an idle prompt.
- Repos read: OrdeloAgent (`AGENTS.md`, `CLAUDE.md`), restaurant-agents (`AGENTS.md`, `CONSTITUTION.md`, ADR-0020), plan `plans/ordelo-agg-plan-cc.md` §5, §6.3, §9.4, §14.
- Question: what has to change so an Ordelo-owned WhatsApp number (no restaurant `rest_ref`) can take orders for several restaurants and get each order's customer events?

> The owner requires web checkout and a restaurant-independent identity. Synthetic restaurant identities below are historical alternatives, outside the requirement. See README.md for current owner decisions.

## 1. Summary

1. **Customer events are routed by order-number prefix, and only `whatsapp_restaurant` and `web_page` work.** `dispatch()` gets `rest_ref` from `order_number.split("-")[0]` and sends `whatsapp_restaurant` rows to that restaurant's app. A `whatsapp_agg` row is recorded as `skipped` ("Channel adapter unavailable until R4"). Nothing reaches an aggregator today.
2. **Conditional routing risk.** Current town checkout explicitly writes web/ordelo. Reclassifying those orders as legacy whatsapp could create a restaurant-app subscription and route events incorrectly. No aggregator ordering path is implemented today. Traced consequence, if a non-web order ever carried an aggregator chat as `recipient`: the restaurant app's `payment-complete` ([order_event_hooks.py:169–330](/Users/basavaraj/bloop/restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/order_event_hooks.py)) checks only `rest_ref == identity`, path recipient/thread_id == payload, and a best-effort replay check on graph state. It then **sends the receipt immediately** from the restaurant's own WA client (L257, L289), queues the graph run in the background, and returns 200. The outbox therefore records `sent`. No thread-prefix check exists on this route.
3. **Restaurant retries are zero (at-most-once).** A failed or ambiguous POST is never retried. The sweep only picks up rows that were never attempted. An aggregator adapter must make its own choice here.
4. **Sweep backfill hazard.** `sweep_pending()` creates an outbox row for *every* past event × *every* active subscription. A `whatsapp_agg` subscription added later (hand-off) would immediately get the order's full event history, unless the adapter or the insert filters by `event.occurred_at >= subscription.created_at`.
5. **The grant and hand-off schema exists, but nothing uses it yet.** `order_access_grant.kind` allows `wa_handoff`. `consumed_at`/`consumed_by` are there. The subscription table allows `channel='whatsapp_agg'`, `source='wa_handoff'` and `detail_level='status_only'`. No code issues or consumes `wa_handoff`, and `web_customer_link` (plan §6.3) has not been created.
6. **Some calls bypass the outbox and go straight to the restaurant app or a stored URL.** `notify_address`, the `get-active-thread` proxy, payment capture, the WaLocation `callback_url` POST, and restaurant-app → Ordelo calls. Each one assumes a restaurant app is on the other end (§4).
7. **Hosting.** Under the constitution, a restaurant-agents app is one `rest_ref`, one WABA namespace, one worker, one Fly app. An aggregator either takes a synthetic identity (`ORDELO`/`ordelo_agg`) plus an app-owned `GraphAdapter`, or needs an ADR that changes the identity rules. The ELAS multi-brand precedent (ADR-0020) does **not** cover it, because ELAS still has one canonical `rest_ref` for threads, customer, consent and webhooks (§6).

## 2. Customer event routing: how it works today

| Step | Source | Behaviour |
|---|---|---|
| Event creation | [customer_notifier.py](/Users/basavaraj/bloop/OrdeloAgent/utils_common/notify/customer_notifier.py) `publish` → `_record` | Takes an advisory lock per order. Upserts `order_customer_event (order_number,event_key)`. Creates an origin subscription if there is no active one. Inserts the outbox for active subscriptions. Returns ids where `pending AND attempts=0`. |
| Origin subscription | `_ensure_origin_subscription` (L95–113); also `create_origin_subscription`, called from [order_service.py:330](/Users/basavaraj/bloop/OrdeloAgent/utils_common/order_management/order_service.py) | `web` (or a web customer key) → `web_page`, destination NULL. Otherwise → `whatsapp_restaurant`, destination = `food_order.recipient`. **There is no aggregator branch.** |
| Claim | `_claim` | Sets `attempts=1` before any I/O, so a crash leaves `pending, attempts>0`. The sweep later marks these `failed` ("Interrupted attempt; no retry"). |
| Dispatch | `dispatch` | `rest_ref = order_number.split("-")[0]`. `whatsapp_restaurant` is sent only if origin is not web, destination == recipient and `detail_level=='full'`. Any other channel → `skipped`, "Channel adapter unavailable until R4". |
| Restaurant send | `RestaurantAppWebhookAdapter.send` → [config/params.py](/Users/basavaraj/bloop/OrdeloAgent/config/params.py) `get_restaurant_webhook_url_async` | `{REST_REF}_APP_URL` (cached 5 min, alias `CHKS→ELAS`) + `WEBHOOK_PATHS[type]` (L70–82). Ten types, all `/{rest_ref}/`-prefixed except `get-active-thread`. |
| Fallback | `publish` except-branch | On a pool failure it writes the event only, through REST. It never makes a legacy HTTP call. |
| Recovery | `sweep_pending`, woken every minute by pg_cron `job_customer_outbox_sweep` → `POST /customer-hooks/outbox-sweep` ([sweep_hooks.py](/Users/basavaraj/bloop/OrdeloAgent/watomation/routers/sweep_hooks.py)) | Backfills subscriptions and the outbox, fails stale in-flight rows, dispatches up to 100 due unattempted rows. |

Where events are published: `payment_hooks.handle_payment_complete` (`payment_authorised`, path `/{recipient}/{thread_id}`); `delivery_hooks` L247/286/310/378/397/1512 (capture, release, rider events); `ordelo/agent_app_handlers.py` L474/490 (rider cc events); `location_hooks.py:302`; `takeaway_hooks.py` L269/432/501; `restaurant_actions.py:159` (`ready_for_collection`); `web_ordering/lifecycle.py`.

Origin values: the `food_order_origin_channel_chk` CHECK (`whatsapp | web`) is defined in OrdeloAgent [food_order_additions.sql:57](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/ordering/food_order_additions.sql). The restaurant-agents runtime never mentions `origin_channel` (grep), so adding a value is an OrdeloAgent-only SQL change, plus the Python guards that compare against `'whatsapp'`/`'web'`.

The order-number prefix is the restaurant: `order_number = f"{rest_ref.upper()}-{ref}-{seq}"` ([order_service.py:307](/Users/basavaraj/bloop/OrdeloAgent/utils_common/order_management/order_service.py)). `init_delivery_summary` ([payment_hooks.py](/Users/basavaraj/bloop/OrdeloAgent/watomation/routers/payment_hooks.py)) also reads the prefix. **Keep the restaurant prefix for aggregator orders** (fulfilment, capture and reports depend on it). Route the customer channel with the subscription, never the prefix.

### Applying this to the agreed shopping flow

Keep the restaurant prefix and normal web ordering path. The proposed additional subscription obtains its destination from the verified originating chat. Legacy restaurant recipients and synthetic web customer keys cannot supply this value. Extend recording and recovery together so a partial creation cannot lose the page or the automatic chat subscription. Implement an aggregator-specific sender with an allowlisted projection.

## 3. Outbox semantics the aggregator inherits

| Property | Today | Implication |
|---|---|---|
| Retries | 0 for every channel (`_claim` sets attempts=1; no retry path). The `next_attempt_at` column exists but nothing reschedules it. | Plan §13 ("1, 5, 15, 60 min; max 6") was **not** built. Decide this for `whatsapp_agg`: per-channel retry needs an idempotent receiver (dedupe on `outbox_id` or `(order_number,event_key)`). |
| Ordering | Per-order advisory lock on write only. Dispatch is sequential inside one `publish`, but the sweep and live publishes can interleave. | The aggregator receiver must tolerate out-of-order events (for example `rider_assigned` after `delivered`). |
| Backfill | The sweep inserts `(every event × every active subscription)`. | A hand-off subscription would replay the whole history, and the sweep's `attempts=0` dispatch would send it. Add a `created_at` filter or a per-subscription "from event id". |
| Status | `pending/sent/failed/skipped`. The notifier only logs a `failed` row. `web_monitor_run.sql` does not reference `notification_outbox` (grep, 2026-12-05). No other monitor was searched. | Add aggregator rows to monitoring. |
| Payload | Event `data` = `{webhook_type, payload, body_json, path_suffix, follow_redirects}`. The legacy restaurant contract is stored verbatim. | The aggregator should send a typed event (event_type, order_number, safe fields), not replay restaurant webhooks. |

## 4. Calls that bypass the outbox ("missed/direct callbacks")

| Path | Source | Assumes | Aggregator impact |
|---|---|---|---|
| Address update (pre-order) | `customer_notifier.notify_address`, called from [customer_hooks.py:130](/Users/basavaraj/bloop/OrdeloAgent/watomation/routers/customer_hooks.py) and [order_hooks.py:401](/Users/basavaraj/bloop/OrdeloAgent/watomation/routers/order_hooks.py) | Direct POST to `{rest_ref}` app `order-address-update/{recipient}`. No outbox, no retry. Web keys are skipped. | An aggregator customer's address update would message them from the **restaurant's** number. Needs an aggregator check (by caller or thread prefix) before the POST. |
| Active-thread proxy | [order_hooks.py:410–433](/Users/basavaraj/bloop/OrdeloAgent/watomation/routers/order_hooks.py) `GET /get-active-thread/{rest_ref}/{recipient}` | Proxies to the restaurant app. | Returns the restaurant app's thread, not the aggregator's. Callers that resume a conversation need an aggregator variant. |
| Payment capture / release | [delivery_hooks.py:232–315](/Users/basavaraj/bloop/OrdeloAgent/watomation/routers/delivery_hooks.py), [takeaway_hooks.py:481–530](/Users/basavaraj/bloop/OrdeloAgent/watomation/routers/takeaway_hooks.py) | Payment service, keyed by `payment_uri`. Customer events are published **only for web keys** (`is_web_customer_key`). | `payment_captured`/`payment_released` are never published for WhatsApp orders. If the aggregator wants them, the guard must cover aggregator orders. |
| WaLocation callback | [ordelo/wa_location.py:570–595](/Users/basavaraj/bloop/OrdeloAgent/ordelo/wa_location.py) | POSTs to the `callback_url` the requester stored, after a public-URL check. Restaurant-agents receives it at `/{rest_ref}/wa-location-response` ([rider_event_hooks.py:346](/Users/basavaraj/bloop/restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/rider_event_hooks.py)) and uses `ThreadHandler(agent=identity.rest_ref)`. | Works for any host that supplies its own callback URL. The aggregator's receiver must resolve its own thread, not `rest_ref`. |
| Restaurant app → Ordelo | restaurant-agents `services/order_link.py` (`/web/access/whatsapp-link`), `services/ordelo_service/ordelo_service.py` (customer create/update, cust-rest-map, feedback), `on_callback_handler.py:146` (food-ready), `rest_agent/agents/delivery.py:691` (allocation status) | Called with the app's own `rest_ref`. | `issue_for_whatsapp` ([order_access.py:47–77](/Users/basavaraj/bloop/OrdeloAgent/utils_common/web_ordering/order_access.py)) only needs `origin_channel='whatsapp'`, recipient match and prefix ∈ `RESTAURANTS`. If origin becomes `whatsapp_agg`, its `WHERE origin_channel='whatsapp'` will 404 until it is widened. |
| Restaurant/admin notices | [restaurant_notifier.py](/Users/basavaraj/bloop/OrdeloAgent/utils_common/notify/restaurant_notifier.py) | Telegram and kitchen side. Not customer-facing. | Unchanged. The constitution also forbids a restaurant runtime contacting admins directly (Ordelo boundary). The same applies to an aggregator. |

Inbound WhatsApp button callbacks (restaurant-agents [on_callback_handler.py](/Users/basavaraj/bloop/restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/on_callback_handler.py) L180, L389) fall back to `runtime.identity.rest_ref` when the callback data has no `rest_ref`, and `/SelectConsent` (L423) **always** uses the identity's `rest_ref` for consent. In an aggregator every callback must carry the order's or the chosen restaurant's `rest_ref` (the 200-char `callback_data` budget is noted at `runtime.py:33–38`), and consent must be keyed to that restaurant, not to `ORDELO`.

## 5. Grant and hand-off schema (current state)

| Object | Defined in | What exists | Gap for an aggregator |
|---|---|---|---|
| `order_access_grant` | [order_access_grant.sql](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/ordering/order_access_grant.sql) | `kind ∈ {page_token, wa_handoff}`. `secret_hash` is unique. `detail_level ∈ {full, recovered, status_only}` (NOT VALID constraint). `consumed_at/consumed_by`. RLS on, revoked from anon/authenticated. The header GOTCHA says only `page_token` is issued. | No issuer or consumer for `wa_handoff`, no attempt log, no rate limit (plan M4 `consume_handoff`). Raw access via psycopg in [order_access.py](/Users/basavaraj/bloop/OrdeloAgent/utils_common/web_ordering/order_access.py) (`issue`, `issue_for_whatsapp`, `verify` — `verify` only accepts `kind='page_token'`, `issue_status_only`). By the RPC rule (CLAUDE.md; OrdeloAgent `AGENTS.md` L222, L323–326), single-use consume should be an RPC (`… WHERE consumed_at IS NULL AND expires_at>now() RETURNING`). |
| `order_notification_subscription` | [order_notification_subscription.sql](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/order_notification_subscription.sql) | `channel ∈ {whatsapp_restaurant, whatsapp_agg, web_page}`. `source` is free text (comment: `order_origin | wa_handoff`, **no CHECK**). Unique active per `(order, channel, destination)`. `deactivated_at`. | No code writes `whatsapp_agg`. No deactivation path (for example a restaurant subscription after the customer moves to the aggregator). No `from_event_id` for backfill (§3). |
| `notification_outbox` / `order_customer_event` | [notification_outbox.sql](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/notification_outbox.sql), [order_customer_event.sql](/Users/basavaraj/bloop/OrdeloAgent/ordelo_datamodels/notifications/order_customer_event.sql) | As in §3. | Retry is not implemented. |
| `web_customer_link` | Plan §6.3 only | Not created. | Needed to link a `W…` web customer to a phone-keyed `cust_id` after hand-off. |
| `/web/orders/{n}/handoff-codes` | Plan §9.1/§9.2 (R4) | Not implemented. `web_hooks.py`'s `handoff` flag is the **payment** hand-off (`payment_handoff_started`), not WhatsApp. | Name collision: say "WA hand-off" vs "payment hand-off" in new code and docs. |

Constraint from plan §14.1: a WhatsApp hand-off needs a user-initiated message (24 h service window). The code→binding consume therefore runs on the aggregator's inbound message handler.

## 6. Restaurant runtime hosting choices

Constitutional facts ([CONSTITUTION.md](/Users/basavaraj/bloop/restaurant-agents/CONSTITUTION.md), [AGENTS.md](/Users/basavaraj/bloop/restaurant-agents/AGENTS.md)):
- `RestaurantIdentity(rest_ref, waba_namespace)` cannot be empty ([runtime.py:13–30](/Users/basavaraj/bloop/restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/runtime.py)). `matches()` is a single-value equality.
- Every `/{rest_ref}/…` route calls `validate_rest_ref` → 404 unless it equals the identity ([order_event_hooks.py:51–56](/Users/basavaraj/bloop/restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/order_event_hooks.py), [rider_event_hooks.py:53–58](/Users/basavaraj/bloop/restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/watomation/routers/rider_event_hooks.py)).
- One worker per app, enforced ([gunicorn_conf.py:8–23](/Users/basavaraj/bloop/restaurant-agents/gunicorn_conf.py)). One WA client per app. No app imports another app. Separate Fly apps and `{X}_APP_URL`. Coordinated release of all apps on a shared-runtime change.
- ADR-0020: `rest_ref` is at once the WABA key, thread prefix, 404 guard, `restaurant_master` key and customer/consent key. ELAS's second brand only changes menu/logo/wording, via `selected_rest_ref`.

| Option | What it means | Pros | Cons / blockers |
|---|---|---|---|
| **A. New restaurant-agents app `apps/ordelo_agg`, identity `ORDELO`/`ordelo_agg`, app-owned `GraphAdapter`** (plan §14.3) | Own Fly app, own WABA number, threads `ORDELO-*`. Restaurant context lives in state (`selected_rest_ref`-style). | Reuses the runtime (WA client, dedup, activity, callbacks). Stays within the constitution if `ORDELO` is treated as a synthetic identity. | `ORDELO` has no `restaurant_master` row, so the operational lookup cache, hours, consent and `ThreadHandler(agent=rest_ref)` all read the identity. The shared routers' `/{rest_ref}/` guard would 404 every real restaurant's event. The app must use its own routers (for example `/agg-event-hooks/{event}` with no rest_ref) or an ADR-approved `identity.matches` that accepts onboarded refs. The ADR-0020 scope ("CHKS never needs its own restaurant_master row") shows how much depends on a single canonical ref. **Needs an ADR.** |
| **B. Host in OrdeloAgent** (the FastAPI app with the rider WABA client and LangGraph) | A second WA client/number in OrdeloAgent, a customer graph next to the rider agent. | Notifier, grants and outbox are local (no HTTP adapter). No restaurant-agents constitution change. | Duplicates the customer ordering graph, menus and prompts that live in restaurant-agents. Mixes customer and rider runtimes and secrets. OrdeloAgent's `_async_wa_client` is module-global ([config/params.py](/Users/basavaraj/bloop/OrdeloAgent/config/params.py) `get_wa_logger`), which is the pattern the constitution removed. |
| **C. Aggregator as a thin router/proxy that forwards to restaurant apps** | One number. Each conversation is bound to a restaurant and messages are forwarded to that app's graph. | Reuses restaurant graphs. | Restaurant apps send through their **own** WA client/number (constitution item 3/5). Replies would come from the wrong number unless the runtime gains an injectable outbound sender, which is a large shared-runtime change and breaks "one isolated WA client". Not recommended. |

**Planning conclusion.** A peer application that bypasses the restaurant factory is distinct from option A above. Compare it with an isolated OrdeloAgent entrypoint. The owner excluded a synthetic restaurant reference.

## 7. Test gaps (existing coverage → missing)

OrdeloAgent [tests/utils_common/test_customer_notifier.py](/Users/basavaraj/bloop/OrdeloAgent/tests/utils_common/test_customer_notifier.py) covers: incompatible channels are skipped (includes `{"channel":"whatsapp_agg"}` → skipped, L40), single attempt on 500/timeout, web address skip, no legacy fallback, the sweep only takes unattempted rows, origin subscription and outbox in one transaction.

Missing:
1. An aggregator-origin order never reaches `RestaurantAppWebhookAdapter` (the leak in §1.2). Needs a test per path: `publish`, `sweep_pending` backfill, `notify_address`.
2. `sweep_pending` backfill does not replay events from before a late-created subscription (§3). [tests/sql/test_customer_sweep_jobs_sql.py](/Users/basavaraj/bloop/OrdeloAgent/tests/sql/test_customer_sweep_jobs_sql.py) covers only the pg_cron job: it POSTs once, its return value and its schedule. The unit test mocks the pool. Nothing runs the inline backfill SQL in `sweep_pending` against a database. A `tests/sql` isolated-DB test fits (ordelo-sql-test-db skill).
3. `_ensure_origin_subscription` and the sweep `CASE` stay in step (one test that feeds both the same orders).
4. `whatsapp_agg` adapter: URL comes from an aggregator config key, not `{REST_REF}_APP_URL`; status_only redaction; dedupe key sent.
5. `wa_handoff` grant: issue (hash only, 24 h), single-use consume under concurrency, expiry, wrong order, attempt limit; `verify()` must keep rejecting `wa_handoff` tokens as page tokens.
6. `issue_for_whatsapp` with the new origin value (whichever is chosen).
7. restaurant-agents: an aggregator app's routers do not mount the `/{rest_ref}` guards, or the guard accepts only onboarded refs; existing [tests/test_runtime_isolation.py](/Users/basavaraj/bloop/restaurant-agents/tests/test_runtime_isolation.py) cross-app 404 tests extended to a third, platform identity.
8. A town-level entry works before a restaurant is selected.
9. Payment capture/release events published for aggregator orders (today web-only).

## 8. Open questions for the owner

1. Compare separate entry attribution with changing origin. The proposal in README.md preserves the web checkout classification.
2. Retry policy for `whatsapp_agg` (stay at-most-once like restaurants, or bounded retry with receiver dedupe)?
3. Hosting: Option A plus an ADR, or keep the customer agent in OrdeloAgent (B)?
4. Does a hand-off deactivate the origin subscription (restaurant or web page), or do both stay active?
5. Consent and `cust_rest_map`: per restaurant ordered from (today's model) or a single Ordelo-level consent?
