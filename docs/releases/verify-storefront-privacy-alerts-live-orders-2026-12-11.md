# Verification: storefront customer privacy, web reminder schedule, live-order pulse (11 Dec 2026)

Plan: [`plans/storefront-privacy-alerts-live-orders/README.md`](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/storefront-privacy-alerts-live-orders/README.md).
Step-by-step ledger with times and rollback files: [`STATUS.md`](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/storefront-privacy-alerts-live-orders/STATUS.md).
Run overnight by the conductor (Claude Code) with GPT 6.1 Terra (high) workers in git worktrees. Nothing is committed,
pushed or deployed. Routing stayed on the local test hosts throughout. All test orders were STRK `TEST3100`.

## Read first

1. **Delivery instructions reached no rider; fixed.** Riders never received `food_order.notes`, so ADR 0022's premise
   ("riders get them through their own flow") was wrong. An overnight stopgap kept the full notes on Ordelo delivery
   receipts. The owner decided riders must see them (08:20): the rider job card now shows the notes minus the kitchen
   note (see "Rider notes" below), and the stopgap was ended live at 08:45, so restaurants see the kitchen note only.
2. **Release gate: deploy the backend (and frontend) before restoring production routing.** The deployed backend has
   neither the privacy code nor the rider notes. The deployed production
   backend has the old `wa_senders.py`, `food_order_reciept.py` and payment-payload code, which never call the helper. On
   production routing it would again send customer phone, street, the live-location link and full notes for Ordelo orders
   in WhatsApp kitchen receipts and print/payment payloads. It also does not write `kitchen_note`, so Ordelo collection
   receipts would show no note. Telegram receipts and `/manage` stay safe even on old code, because the live snapshot and
   view now redact at source.
3. **Incident, fixed.** A read-only `SET` from the conductor's backup script stuck on one shared pooler backend from about
   00:30 to 01:00. It was reset; no order or Telegram update arrived in that window.

## Results

| Req | Check | Level | Result |
|---|---|---|---|
| 2 | Offsets `0,10,25,40,60,80,95,105,115` applied for CRDO, CRMS, STRK (global and BNAT unchanged) | live | applied, before rows saved |
| 2 | STRK-BSXS-20, collection, no tap: 9 `t_order_alerts` rows due at exactly 0…115 s, all `sent`; Telegram "reminder 9 of 9"; `auto_decline` at about 120 s; cron 5 s / 10 s | live local | **pass** |
| 3 | Awaiting card has the green pulse (`admin-live-border-pulse`, #34d399); declined card has none | live local (T3 preview, STRK session) | **pass** |
| 3 | Telegram Decline of STRK-MQQZ-21: pulse gone on the next poll, badge "Declined", no reload | live local | **pass** |
| 3 | Reduced-motion rule (steady border); tail refresh beyond page 1; light theme | CSS rule live; tail refresh offline tests only | partial |
| 1 | `kitchen_note` written at checkout (STRK-MQQZ-21, STRK-NJSP-22, STRK-HHHY-23) | live local | **pass** |
| 1 | Ordelo delivery STRK-NJSP-22: Telegram kitchen receipt shows the kitchen note, `🏠 Customer: W… · BR6`, `🛵 Delivered by Ordelo rider`; no customer phone, street or rider instructions. Snapshot `customer` = nulls. Capture payload `notes` = kitchen note. Rider accepted, picked up (code 70), delivered (code 47) | live local | **pass** (before stopgap) |
| 1 | Ordelo collection STRK-HHHY-23: receipt shows `W…` only (no postcode, no rider line) and the kitchen note; Ready worked; payloads carry the kitchen note | live local | **pass**, except the restaurant code is still printed (to-do) |
| 1 | WhatsApp kitchen receipt text, Ready callback without `recipient` | offline tests; live send returned 200, text not observable | not observed live |
| 1 | Direct orders: old vs new `t_receipt_snapshot` for 7 direct ELAS/SFCS orders, in a rolled-back transaction: identical except 3 added keys | live database, read-only | **pass** |
| 1 | `/manage` view: 542 direct rows keep their name; 94 Ordelo rows show a W-id label | live database | **pass** |
| all | Offline: 2854 passed; 3 failed + 3 errors already failing on untouched code. SQL: 1304 passed; 2 notices-script tests already failing. Frontend: 519 passed, lint and build pass. Ruff clean on changed files | offline / isolated database | pass |

## Rider notes (added 11 Dec 2026, 08:20-08:35)

| Check | Level | Result |
|---|---|---|
| `rider_note()`: kitchen note stripped, instructions and pin note kept, null kitchen note keeps notes whole, markup removed, 300-character cap; Customer notes block on assigned, confirm and picked-up cards only; card byte-identical when there is no note; first card (`_send_delivery_instructions`) and redraws (`rider_job_card`) both read it; a failed read still draws the card | offline (610 related tests) | **pass** |
| `read_rider_note` on CRDO-FPKY-25, STRK-RBDV-26, STRK-NJSP-22 returns the delivery instructions only; `load_details` + `job_card_view` of CRDO-FPKY-25's dispatch renders `📝 Customer notes / Delivery instructions: ring doorbell twice` without "Make it spicy" | live database, read-only, nothing sent | **pass** |
| STRK-RBDV-26 (delivery, kitchen and rider notes) through Telegram to a rider card | live local | **not observed**: offered only to Rahul (lohithNwg was in flight on CRDO-FPKY-25), cancelled with payment released after the rider timeout. When CRDO-FPKY-25 is picked up, its card redraw on the local backend should show the notes |
| Stopgap ended (08:45): final `'notes'` rule applied; all 3 functions live == repo; RBDV-26 and NJSP-22 restaurant notes = kitchen note while the rider note = instructions; HHHY-23 collection = kitchen note; direct orders of the last 14 days: restaurant notes equal `food_order.notes` (0 differ) | live database | **pass** |

## Live changes (rollback: previous definitions are `git show 0cc712f:<file>`; each was checked equal to live before replacing)

- `food_order.kitchen_note` column; `create_food_order_with_items`; new `restaurant_owns_customer`, `outward_postcode`,
  `restaurant_customer_disclosure` (service role only; the overnight delivery-notes stopgap was ended at 08:45); `t_receipt_snapshot`; `v_admin_orders`.
- `ordelo_config`: CRDO, CRMS, STRK `_TGRAM_ORDER_ALERT_OFFSETS_SECS`. Rollback: CRDO `0,15,30,35`, STRK
  `0,15,30,45,60,75,85`, CRMS `''`.
- `drift_check.py` could not run (no pgvector locally). Substitute: each replaced object was compared with HEAD before
  replacing, and after the final apply every changed function body and `v_admin_orders` matched the repo files
  (body comparison and a rolled-back view check).
- Direct agents (restaurant-agents, sfcs) read `food_order` through Pydantic models that ignore extra columns, so the new
  `kitchen_note` column does not affect them.

## Left as found or changed

- Code landed uncommitted in `OrdeloAgent` (`feat/10thDec-golivePrep`) and `restaurant-frontend`
  (`feature/orpington-launch-16dec`). The worktrees, their branches, the run folders and the local test databases were
  deleted after review.
- The owner's restaurant-test dashboard session in Chrome is now STRK (it was CRDO). The account-2 Telegram tab shows
  ByteloopRidersBot. A STRK dashboard link was minted with `dashboard_links.issue` for the verifying admin.
- No test order awaits a decision or has an inflight rider job (BSXS and MQQZ declined, NJSP completed, HHHY collected-ready).
