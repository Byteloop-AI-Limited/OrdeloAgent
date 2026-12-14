# Verification: unpaid checkouts, checkout grace and order-started chats (14 Dec 2026)

Plan: [2026-12-14-ordelo-wa-unpaid-checkout-and-inactivity.md](../../plans/2026-12-14-ordelo-wa-unpaid-checkout-and-inactivity.md). Code is uncommitted on `feature/wa-support` in OrdeloAgent and restaurant-agents. The local peer (3101, `uvicorn --reload`) served the chat; `ORDELO_WA_APP_URL` = `https://rest-agent-test.ordelo.app`.

## Evidence levels

| Level | Result |
| --- | --- |
| Offline (restaurant-agents) | `uv run pytest -q apps/ordelo_agg/tests tests/test_ordelo_wa_order_started.py`: 380 passed, 5 skipped. Full suite: 874 passed, 1 pre-existing failure (`apps/bnat/tests/test_bnat_identity.py`, BNAT image name, unrelated). `ruff`: clean |
| Isolated database (OrdeloAgent `tests/sql` + `tests/ordelo_datamodels`, port 5544) | All pass except 3 pre-existing failures: 2 in `test_restaurant_notices_script_sql.py` (Stage 0 script, present at `HEAD`) and `test_master_pymodels.py::…get_admins…` (no related change). `test_stale_thread_job_sql.py` was updated for the new predicate: 5 passed |
| Live local | Scenarios below, on the shared database |

## SQL applied to the shared database (owner approved, 14 Dec 2026 ~18:05 UTC)

- **One transaction.** It replaced `ordelo_wa_status`, `ordelo_wa_order_event_claim` and `job_terminate_stale_active_threads_new`, and added `ordelo_wa_checkout_grace_minutes()` and `ordelo_wa_thread_close_due(text, text)`.
- **Before:** the live definitions of the three replaced functions were checked body-for-body and were identical to `HEAD`.
- **After:** live matches the working tree. Grants are unchanged on the replaced functions; the new functions are owner-only (`postgres`).
- **Rollback:** re-create the three replaced functions from OrdeloAgent commit `de52c02` (their definitions there equal the pre-apply live bodies), then `DROP FUNCTION public.ordelo_wa_thread_close_due(text, text), public.ordelo_wa_checkout_grace_minutes()`. Revert `runner.py` `ThreadDatabase.stale()` first, because it calls the new predicate.
- **Live is ahead of any commit.** The ops doc says to re-apply SQL "only from the latest committed file". Until this work is committed, re-applying `ordelo_wa_progress.sql`, `ordelo_wa_threads.sql` or the job file from `de52c02` silently reverts it.
- **New config row:** `ordelo_config.ORDELO_WA_CHECKOUT_GRACE_MINUTES = '15'` (the default). It did not exist before the run; its other columns were copied from the `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES` row.
- **`drift_check.py` could not run:** local Postgres 17 has no `vector` extension. In its place, the changed function bodies were compared with live: equal to `de52c02` before the apply and equal to the working tree after it.
- **Other callers:** `ordelo_wa_status` is called only by the peer's `Progress.status` (chat status answers and the collection-status note on delivery instructions). Overwatch support cases do not read it, so excluding unpaid orders hides nothing from support.
- **Deployed Fly peer (`ordelo-wa-agg`) still runs old code.** With routing back on Fly, three gaps return: an unpaid order on an already-active chat again counts as open, so the menu link is blocked; there is no order-started greeting; and the generic Check status button comes back. The SQL itself is compatible with the old peer.

## Live scenarios

Temporary config: `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES` 10 → 2 and `ORDELO_WA_CHECKOUT_GRACE_MINUTES` = 3. Restored afterwards to 10 and 15; 15 is the default.

**Scenario 2 (must pass): pay after the chat closed. PASS.**

| UTC | Observed |
| --- | --- |
| 18:08:16 | "hi" → thread `a2835bef`, Open menu |
| 18:10:47 | Checkout review created unpaid STRK-VFSC-32 (collection, `TEST3100 × 2`, WhatsApp updates ticked). No event and no new thread |
| 18:11:02 | Thread idle past 2 min, yet `ordelo_wa_thread_close_due = false` (checkout grace) |
| 18:14:03 | "We're ending this chat due to inactivity…" (order + 3 min grace, next cron tick) |
| 18:14:12 | Simulate payment |
| 18:14:19 | Receipt: "Order STRK-VFSC-32 · Strikers Sports Bar · Collection · 2 × TEST3100 – £19.00 · Payment received (hold placed): £19.00", Track order |
| 18:14:23 | New thread `1f4cfc23`: "Hello 10hith, your order STRK-VFSC-32 at Strikers Sports Bar is confirmed and waiting for the restaurant to accept it. Your payment of £19.00 has been authorised…" The name was seeded from the closed thread |
| 18:14:38 | "When can I collect it?" answered on the same thread `1f4cfc23` |
| 18:16:29 | STRK auto-decline (2 min policy): cancellation and release message on the same thread. A typed status request answered for VFSC-32 and offered Open menu |

`ordelo_wa_order_event`: v2 `payment_authorised` (`update_due`, accepted) and v5 `restaurant_declined` (accepted). Order final state: `declined`.

**Scenario 1: unpaid checkout, close, then "hi". PASS.**

| UTC | Observed |
| --- | --- |
| 18:17:53 | Fresh link (new empty basket, as expected without step 9) → unpaid STRK-MBTC-33 |
| 18:21:03 | Inactivity close (order + 3 min grace) |
| 18:21 | "hi" → new thread `7d2a66ca`, "Hi, 10hith! Tap Open menu." No mention of the unpaid checkout |
| 18:21 | "Check status of my orders" → only STRK-VFSC-32 (cancelled) reported, plus Open menu. STRK-MBTC-33 excluded; no generic Check status button and no loop |

No `ordelo_wa_order_event` row and no thread were created for either unpaid draft.

**Scenario 3: two paid orders, per-order buttons. NOT run live.** The one-order-per-chat rule prevents two paid chat orders in one run. Zero, one, two, four and twelve orders, and the per-order tap, are covered offline in `apps/ordelo_agg/tests/test_check_status_model.py`. A live tap of the "Check status" button was also not exercised, because no newest message carried that button during the run.

## Cleanup

- Config restored: stale 10, grace 15.
- STOP sent and confirmed; every live subscription for the test phone shows `stopped_at`.
- Storefront tab closed. WhatsApp and Telegram tabs kept.
- STRK-MBTC-33 left unpaid, as the skill says.
- Shared routing not changed.

## Notes and known gaps

- The live greeting said "confirmed" while the order was waiting for the restaurant. After the run, the order-started prompt and instruction were reworded (`graph.py`, `progress.py`): acknowledge the payment, state the current status, and never call the order confirmed or accepted before the restaurant accepts it. Offline tests pass; the new wording has **not** been re-run live.
- `wa_name` seeding was checked in the database. The first checkpoint of `1f4cfc23` (18:14:18, source `update`, before any customer message) already has `wa_name = '10hith'`.
- The `customer_name` fallback is effectively always null: checkout stores a synthetic W-key in `customer_master.cust_name`, and collection checkout has no name field. The name comes from the previous thread; a customer with no earlier thread is greeted without a name.
- Checkpoints written by the old code with `retain_thread = true` for an unpaid order are only released by the 24-hour cap.
- The glossary, domain docs and feature guide in restaurant-agents are not yet aligned with ADR-0033. Step 9 (basket key in the menu link) was not built.
- Test baseline failures unrelated to this change: `tests/ordelo_datamodels/test_master_pymodels.py::test_restaurant_master_get_admins_fetches_live_column`, the two Stage 0 script tests, and the BNAT identity test.
- Status replies include the restaurant phone through the existing `ordelo_wa_status` field for paid orders. That is unchanged behaviour.
- WhatsApp Web's CTA "Open menu" opens an "Open this link?" dialog. The run read the URL from that dialog, kept the entry token out of logs, and opened it with `ac web open`.
