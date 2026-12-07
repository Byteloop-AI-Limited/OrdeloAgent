# Ordelo WhatsApp progress: live local rehearsal, 7 December 2026

**Result: pass, both Collection (STRK-UQNA-21) and Delivery (STRK-ZAFK-22).** I placed one Strikers `TEST3100 × 2` order with simulated payment, **STRK-UQNA-21**. It went from the WhatsApp shopping link to checkout, opt-in, kitchen actions, a progress message, a scoped question, STOP and replay refusal. Each step is shown in the chat or on the page, in the logs and in the database. Progress mode was set back to `off` and verified.

Code under test: uncommitted working trees on `feature/ordelo-wa-agg`, based on OrdeloAgent `b9b2a62`, restaurant-agents `b5e968a` and restaurant-frontend `290388f`. Nothing is deployed, so this is a local rehearsal, not a production check.

## Setup at the start of the run

| Item | State |
| --- | --- |
| Services | 3100 uvicorn (OrdeloAgent), 3000 next dev (restaurant-frontend) and 3101 peer (restaurant-agents) all run from their `feature/ordelo-wa-agg` checkouts. Rex session `agents`. |
| Routing (unchanged) | `ORDELO_APP_URL` = rider-agent-test, `RESTAURANT_MENU_APP_URL` = restaurant-test, `ORDELO_WA_APP_URL` = rest-agent-test, `ENABLE_SIMULATE_PAYMENT` = true |
| Ordelo WABA webhook (read-only check) | The WABA-level override points at `https://rest-agent-test.ordelo.app/`, which is the local peer (`/identity` returns `ORDELO_WA`). |
| Telegram webhooks | Both still point at the **deployed** `rider-agent.ordelo.app`. Kitchen taps ran the deployed handlers, which call the same SQL. The rider webhook reported a previous 503. |
| STRK policy | Silence 2 min, then decline. Pickup default 30 min. Three overwatch riders. |

## SQL on live Supabase

- The three files (`ordering/ordelo_wa_order.sql`, `notifications/ordelo_wa_progress.sql`, `admin_dashboard/ordelo_wa_sales.sql`) were already applied by the previous pass. I applied all three in one transaction and rolled it back. The function, view and column fingerprints were identical before and after, so there was **no drift and nothing to apply**.
- `anon` and `authenticated` cannot execute any `ordelo_wa_*` RPC or read `ordelo_wa_order`, `ordelo_wa_subscription`, `ordelo_wa_delivery`, `ordelo_wa_invitation` or `v_ordelo_wa_sales_daily`. `service_role` can.
- I dropped nothing. Orphan S1 objects that are still on live are listed in `docs/to-do.md` for an owner decision.
- The only live write besides the order journey was `ordelo_config.ORDELO_WA_PROGRESS_MODE`. I inserted it as `test` at 00:50:00 UTC and updated it to `off` at the end. The anon insert was denied, so the service role made both writes. `ordelo_wa_progress_enabled('STRK-UQNA-21')` returns false afterwards. The row stays as `off`, not deleted.

## Journey evidence (live local)

| Step | Chat or page | Log | Database |
| --- | --- | --- | --- |
| Shopping message | The chat replied `https://restaurant-test.ordelo.app/town?via=wa` with no town hint, because `ordelo_wa_towns` is unset. | Peer `POST /` 200 | none |
| Follow link → Orpington → Strikers | `/town/orpington?via=wa`, then `/town/orpington/strk?via=wa&basket=f207…`, a fresh basket with 0 items. A second open got a different basket (`d744…`). | frontend 307 → 200 | none |
| Checkout and Simulate payment | Exactly `2 × TEST3100 £19.00`, the test notice and Simulate payment were shown. | | `food_order` payment_mode=test, origin_channel=web, £19.00. `order_has_test_item` = true. **`ordelo_wa_order` row at 00:53:19.** |
| Kitchen Accept, then 1:08 AM | Telegram card: Takeaway 2x TEST3100 | deployed bot | `restaurant_accept`, then `pickup_confirmed`, pickup 01:08, after_order 15 min. Alerts after the first two were cancelled. |
| Get updates on WhatsApp | Redirected to api.whatsapp.com. The number matches the peer `/web-chat`. The prefilled text holds an invitation token (not recorded). | `POST /web/orders/STRK-UQNA-21/whatsapp-progress` 201 | 1 invitation, unredeemed. **0 subscriptions**, so opening the link left the order unbound. |
| Send prefilled message once | "Updates are on. Reply STOP to turn them off. STRK-UQNA-21 · The restaurant is preparing your order. Collection estimate: 01:08 UK time." | peer | invitation redeemed at 00:55:33. Subscription active, staged `preparing/01:08`, expires +23 h 50 m. |
| Kitchen Ready | "STRK-UQNA-21 · Your order is ready to collect." (12:57) | `sweep[ordelo_wa_progress]: done result=1`, `POST /progress-wake` 204, peer `provider_accepted=True` | `ready_at` 00:56:05. One `ordelo_wa_delivery` `ready_for_collection`, created 00:57:00.398, attempted 00:57:00.549, outcome `accepted`. Later sweeps returned 0, so no duplicate. |
| Scoped question asking for status, address and items | Status line plus "For private details, open your order page." | | read only |
| Question about another STRK order | "I can share progress for orders linked to this chat…" | | none |
| STOP | "Done. You won't get order updates from this chat." | | `stopped_at` 00:58:41 |
| Replay of the used invitation | "This update link has expired or already been used…" | | still 1 subscription, 0 active |

`accepted` means the provider API accepted the message. Separately, I saw each message arrive in the monitored WhatsApp Web chat.

## Reporting

London day 2026-12-07, using the same views:

- `v_ordelo_wa_sales_daily`: takeaway, 1 order, £19.00 Gross (credited to Ordelo).
- `v_admin_sales_daily` STRK takeaway: count 0, Gross £0.00, your_cut £16.85. The restaurant keeps its cut. The count and Gross are credited only to Ordelo.
- `v_admin_orders`: STRK-UQNA-21 takeaway £19.00, rest_cost £16.85. Operational Orders still list the fulfilment.
- The order's only customer notification subscription is `web_page`. No WhatsApp channel was routed to a restaurant app.

## Offline and isolated evidence (sub-agent A, this run)

- OrdeloAgent `tests/watomation` and `tests/utils_common`: 782 passed, 1 skipped, 3 errors. All 3 are in `test_fake_dispatch_bnat.py`, which fails because of the notebook split and is unrelated to this change.
- Isolated SQL (local throwaway Postgres): **750 passed, 2 failed, 1 skipped** after one fix. Both `test_restaurant_notices_script_sql` stage-0 failures also fail at HEAD.
  - The fix: `test_rider_dashboard_sql.py::test_source_grants…` regressed because `tests/sql/conftest.py` now loads the real `v_admin_orders.sql`. The test now creates and drops only the placeholder views that are missing.
- restaurant-agents ordelo_agg: 41 passed. restaurant-frontend: vitest 429 passed and lint passed with existing image warnings. `tsc` errors only in the stale `.next/types` for the removed S1 routes.
- Ruff (via `uvx`): no findings in the changed files. The 161 existing findings are in other files.

## Delivery run (live local, 01:08–01:16 UTC)

Order **STRK-ZAFK-22**: `TEST3100 × 2` delivery to BR6 6DN, simulated payment, `?via=wa` basket. Progress mode was `test` from 01:08 and back to `off` at 01:16 (update, verified false).

| Step | Chat or page | Database |
| --- | --- | --- |
| Kitchen Accept, no time tapped | Telegram card (deployed bot) | 15 s fallback: `auto_accept`, pickup 01:38. Dispatches 1508 (Rahul) and 1509 (lohithNwg) offered. |
| Opt-in (one Send) | "Updates are on… preparing… Restaurant pickup estimate: 01:38" | subscription active |
| Rider Accept (Telegram account 2, lohithNwg) | "Waiting for confirmation…" | dispatch 1509 `assigned`. Delivery row `rider_assigned/01:38` at 01:11:49, `accepted`. |
| Kitchen **+10 min** | "A rider has been assigned. Restaurant pickup estimate: 01:48" | `restaurant_pickuptime_adjusted`, pickup 01:48. Row `rider_assigned/01:48` at 01:13:00, `accepted`. **Revised estimate verified.** |
| Kitchen Ready, rider "Picked up, restaurant code …" | rider told food is ready, "Your order is on its way." | `ready_at` 01:13:58, dispatch `pickedup`. Row `on_its_way` at 01:15:00, `accepted`. |
| Rider "Delivered, customer code …" (code read from the order page) | "Your order was delivered." | `completed`. Row `delivered` at 01:16:00, `accepted`. |
| STOP | "Done. You won't get order updates from this chat." | 0 active subscriptions out of 2 |

All four queued messages arrived once each, in order. While a rider is assigned, `ready_for_collection` isn't sent; the `rider_assigned` state takes precedence, as designed. Codes and phone numbers aren't recorded here.

**Sales after both orders (London day 2026-12-07):** `v_ordelo_wa_sales_daily` shows delivery 1/£19 and takeaway 1/£19. STRK `v_admin_sales_daily` shows delivery 1/£28.50 (an earlier, unattributed order) with cut £38.00 (covering both), and takeaway 0/£0 with cut £16.85. Monthly gives the same. I ran these queries from restaurant-frontend with its own `SUPABASE_SECRET_KEY` and supabase-js, the same client the sys-admin and rest-admin routes use, and they returned the rows. The anon key gets 42501. Unauthenticated `GET /api/sys-admin/ordelo-wa-sales` (JSON and CSV) and `/api/rest-admin/reports/sales` return 401, and `/sys-admin/ordelo-wa-sales` redirects to `expired?reason=no_cookie`.

## Not covered

- **Rendered Sales pages:** I couldn't open the sys-admin or restaurant Reports pages in a signed-in browser. `/sysadmin` issued a link, but Telegram Web's URL button wouldn't open from automation: the accessibility click was ignored, the link is covered by its wrapper, and with screen recording off I can't see the screen. That link stayed unused and expires at 01:47 UTC. Page rendering is covered only by vitest (429 passed).
- **Outside the release:** real iOS and Android handoff, outside-window templates, delivery receipts and retention.

## Tooling notes

- After the run all three checkouts were still on `feature/ordelo-wa-agg` at the same HEADs, and 3000/3100/3101 still served from them (another agent pane was open in OrdeloAgent but did not switch branches).
- The skill helper `chrome_order.py` rejected checkout because the page exposes `{qty} × {name}` as three accessibility text nodes. That JSX is unchanged on this branch. The helper now accepts either form.
- `scripts/datamodels/build_guide.py` regenerated the guide and `catalog.json` for the three new SQL headers. `scripts/datamodels/drift_check.py` could not run: the local scratch Postgres lacks the `vector` extension. The rolled-back live comparison above covers drift for these objects.

## Leftovers

- STRK-ZAFK-22 is `completed`, with dispatch 1509 completed and dispatch 1508 (offered to Rahul) left `unassigned` by the normal flow. One unused sys-admin magic link (created 01:17) expires on its own at 01:47 UTC.
- Test order STRK-UQNA-21 ends at `pickup_confirmed` with `ready_at` set, which is the normal end for a successful collection. Payment capture returned 500 (`Payment capture failed`), which is expected for simulated payment, and overwatch was alerted.
- `STRK-TEST-235338` and `STRK-TEST-235349`, harness rows from an earlier session, are still `restaurant_unconfirmed`. I left them alone.
- Routing, webhooks and the payment setting are unchanged. Chrome run windows are closed and the owner's active tab is restored.

## Assumptions made while the owner was away

1. The earlier approvals in the handoff cover this run: the Strikers-only rehearsal, temporary `test` mode with restore, the shopping message and one prefilled Send. I added two short follow-up messages, a scoped question about another order and a replay of the used invitation, to verify scoping and one-time use. I also sent STOP.
2. Restored to `off` with an update, not a delete, so no delete approval was needed.
3. The "Lohith Natwest" chat is the Ordelo peer. Its contact info contains the number that `/web-chat` returns.
4. Model id `claude-opus-5.5` from the Rex skill is not valid in Claude Code, so the sub-agent panes use `claude-opus-5-5`.
5. The rider webhook's 503 is from 30 November, with nothing pending, so I ran the delivery path on the deployed rider bot as Telegram account 2 (lohithNwg). I didn't touch Rahul's offer.
6. The follow-up request ended at "all the". I read it as all the remaining open items: delivery, revised pickup and Sales.
