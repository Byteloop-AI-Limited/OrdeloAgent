# Implementation ledger (resume from here after any context reset)

Conductor: Claude Code session. Workers: pi `openai-codex/gpt-6.1-terra:high`, headless via run_worker.sh.
Cleanup (11 Dec 2026, after the owner's review): the worktrees `../OrdeloAgent-wt-r1`, `-wt-r2`,
`../restaurant-frontend-wt-r3`, their local branches, the run folders `runs/`, `patches/` and `live-backup/` named in the
rows below, and the local test databases were deleted. Every object replaced live had first been checked equal to git HEAD
`0cc712f`, so the previous definitions are `git show 0cc712f:<file>`; the previous alert offsets are in the 01:05 row.

| Time (London) | Step | State | Evidence |
|---|---|---|---|
| 2026-12-11 00:15 | L0 preflight | ok, quiet, routing local | preflight output in session |
| 2026-12-11 00:20 | worktrees + env links | done | |
| 00:22 | workers r1a, r2a, r3 launched (GPT Terra high) | running | runs/<task>/ |
| 00:30 | live backup (read-only) | done | live-backup/: fn_*.sql, view_*.sql, summary.json (offsets CRDO 0,15,30,35; STRK 0,15,30,45,60,75,85; CRMS none; kitchen_note absent) |
| 00:35 | drift_check.py | NOT RUNNABLE locally (no pgvector in local Postgres 17) | fallback: live-backup/compare_body.py: create_food_order_with_items and t_receipt_snapshot live == HEAD |
| 00:50 | r3 done (519 tests, lint, build pass); conductor reviewed + reran; LANDED into restaurant-frontend (uncommitted) | landed, live check pending | runs/land-r3.patch |
| 01:00 | INCIDENT: dump_live.py's session `SET default_transaction_read_only = on` leaked through the Supabase pooler to 1 shared backend (00:30-01:00) | FIXED: reset on all backends (19 swept, 0 left); no orders/t_inbox in the window, no impact | script now uses BEGIN READ ONLY. Rule: never session-SET over the pooler |
| 01:00 | r2a done (74 SQL + 66 model tests pass; ruff same as main baseline); conductor reviewed | ready | runs/r2a/stdout.txt |
| 01:05 | R2 offsets APPLIED LIVE (CRDO/CRMS/STRK=0,10,25,40,60,80,95,105,115; before in live-backup/r2_apply.log; CRMS row was absent before -> rollback ''); R2 files landed | live verify pending | runs/land-r2.patch |
| 00:26 (DB clock) | R2 LIVE VERIFIED: STRK-BSXS-20 collection, silence -> 9 t_order_alerts rows offsets 0..115 all sent, due_at exact; Telegram 'reminder 9 of 9'; auto_decline at ~120s; cron 5 s / 10 s | PASS | live-backup/../STATUS |
| 00:35 | r1a done; conductor reran: SQL 1279 pass (2 pre-existing notices-script failures, also fail on untouched wt-r2), unit 204 pass. r1b + r1c launched | running | |
| 00:30 | Stage A SQL APPLIED LIVE in one txn (kitchen_note column + comment, create_food_order_with_items, restaurant_customer_disclosure.sql); live == HEAD checked before | done | live-backup/stageA_apply.log; rollback fn: live-backup/fn_create_food_order_with_items.sql |
| 00:31 | Stage A code LANDED (10 files); backend imports ok, :3100 200 | done | runs/land-r1-stageA.patch |
| 00:34 | Stage A LIVE VERIFIED: STRK-MQQZ-21 collection with kitchen note -> food_order.kitchen_note='no onions please (kitchen)', helper notes = kitchen note | PASS | |
| 00:36 | R3 LIVE VERIFIED (T3 preview tab, STRK session minted via dashboard_links.issue for the STRK admin): awaiting card has .admin-live-border animation admin-live-border-pulse rgb(52,211,153); declined card none; after Telegram Decline the pulse stopped within 2 s of next poll, badge Declined, no reload; reduced-motion rule present. Tail refresh: offline tests only (needs >10 orders today) | PASS | |
| 00:40 | r1b, r1c done; conductor fixed restaurant /demo receipt (builders.py + its test: customer_owner='restaurant'); full offline suite: 3 failed + 3 errors, all pre-existing (same on wt-r2); SQL suite 1298 pass | done | runs/r1b, runs/r1c |
| 00:42 | Stage B code LANDED (25 files; docs/telegram-layer.md 3-way merged with R2, changelog kept both); imports ok, :3100 200 | done | runs/land-r1-stageB.patch |
| 00:43 | Stage B SQL APPLIED LIVE: t_receipt_snapshot fn + v_admin_orders view/comment only (no grant statements); live view == HEAD checked first; grants unchanged; dependent views read | done | live-backup/stageB_apply.log; rollback: live-backup/fn_t_receipt_snapshot.sql, view_v_admin_orders.sql |
| 00:41-00:45 | R1-S1 LIVE: STRK-NJSP-22 Ordelo delivery (kitchen note + "ring bell twice (rider)"): Telegram kitchen receipt (rich) = notes "no onions please (kitchen)", "🏠 Customer: W<id> · BR6", "🛵 Delivered by Ordelo rider", no customer phone/street/instructions; snapshot JSON customer {address,phone}=null; capture payload notes = kitchen note only; WA kitchen receipt sent (Meta 200, text not observable); rider lohithNwg accepted, pickup code 70, delivered code 47 -> completed | PASS (before stopgap) | uvicorn pane c6d03b |
| 00:47 | FINDING: riders never receive food_order.notes (rider instructions = pickup/restaurant fields only; no SQL reads notes). Before tonight, delivery instructions reached only the restaurant receipt; with "kitchen note only" they reached NO ONE. CRDO is open 24h on Fridays (service_hours_json fri 00:00-24:00) -> real exposure overnight | escalated | ADR 0022 + README corrected |
| 00:50 | STOPGAP APPLIED LIVE: restaurant_customer_disclosure notes = full food_order.notes for Ordelo DELIVERIES (collections: kitchen note; direct: unchanged; phone/street still hidden). SQL tests updated (165 pass). Revert = re-apply the function with `'notes', CASE WHEN restaurant_owned THEN notes ELSE kitchen_note END` | live | live-backup/stopgap_apply.log |

## Owner decisions needed (morning)

1. ~~Where do delivery instructions go?~~ **Decided 11 Dec 2026, 08:20 (owner): "A rider needs to know of the rider
   notes."** Done without a schema change: the rider job card shows `food_order.notes` minus the leading kitchen note
   (`ordelo/rider_messaging/job_card.py` `rider_note`, read by `ordelo/rider_job_card.py` `read_rider_note` for the first
   card and every redraw). Shown on the assigned, confirm-cancel and picked-up cards, not on the job offer. The stopgap
   was **ended live at 08:45** on the owner's word ("we're not live": no real Ordelo storefront customers yet): Ordelo
   orders show restaurants the kitchen note only.
2. **Release gate:** deploy the backend (privacy changes + rider notes) and the frontend before restoring production
   routing. Until then, delivery instructions reach no rider on the deployed code. Deploy first because the deployed backend's
   WhatsApp kitchen receipts and print/payment payloads never call the helper, so on production routing they would again
   send customer phone, street, the location link and full notes for Ordelo orders. It also does not write `kitchen_note`,
   so Ordelo collections would show no note. Telegram receipts and `/manage` stay safe (redacted in SQL).
3. The 5 inferred decisions in README §1.
4. **Remove `🔑 Restaurant code` from Ordelo collection receipts?** You chose "order number only" for collection handover;
   receipts still print the code (direct receipts would stay unchanged).

| Time | Step | State | Evidence |
|---|---|---|---|
| 00:49 | R1-S2 LIVE: STRK-HHHY-23 Ordelo collection: receipt W<id> only, kitchen note, no rider line; Ready ok; payload notes = kitchen note. Deviation: "Restaurant code" still printed (to-do) | PASS w/ deviation | |
| 00:52 | Direct regression: old vs new t_receipt_snapshot for 7 direct orders (rolled-back txn): identical + 3 added keys | PASS | |
| 00:55 | Cleanup: watcher stopped; pooler sweep 20 backends, 0 read-only; order tabs + preview closed; guide rebuilt; full suites on main: offline 2854 pass (pre-existing 3F+3E), SQL 1304 pass (2 pre-existing), frontend 519 pass | done | docs/releases/verify-storefront-privacy-alerts-live-orders-2026-12-11.md |
| 01:05 | Post-apply check: live == repo for create_food_order_with_items, t_receipt_snapshot, restaurant_customer_disclosure, outward_postcode, restaurant_owns_customer, v_admin_orders; SQL headers' LIVE CHECK updated; guide rebuilt; direct agents' FoodOrder models ignore extra columns | PASS | live-backup/after/ |
| 08:13 | Owner's CRDO-FPKY-25 (Ordelo delivery, notes "Make it spicy" + "Delivery instructions: ring doorbell twice"): rider card had no notes. Owner: "A rider needs to know of the rider notes." | decision | owner screenshot |
| 08:20 | Rider notes LANDED (uncommitted): job_card.rider_note + Customer notes block (assigned/confirm/picked_up), rider_job_card.read_rider_note (first card + redraws), agent_app_handlers passes it; food_order_additions.sql header; guide rebuilt. 610 related tests pass | done | |
| 08:21-08:31 | LIVE attempt STRK-RBDV-26 (delivery, kitchen + rider notes): accepted in Telegram; offered only to Rahul (lohithNwg in flight on owner's CRDO-FPKY-25, not touched); no rider after timeout -> cancelled, payment released. Rider card not observed live | blocked | |
| 08:32 | Live data, read-only, nothing sent: read_rider_note on CRDO-FPKY-25 / STRK-RBDV-26 / STRK-NJSP-22 = delivery instructions only, no kitchen note; load_details + job_card_view of CRDO-FPKY-25's dispatch renders "📝 Customer notes / Delivery instructions: ring doorbell twice" | PASS (live database) | |
| 08:45 | STOPGAP ENDED LIVE (owner: "end the stopgap now, we're not live"): restaurant_customer_disclosure.sql final rule `'notes', CASE WHEN restaurant_owned THEN notes ELSE kitchen_note END` applied in one txn (12 statements, file rerun); SQL tests updated (165 pass). Live == repo for all 3 functions. Read-only: RBDV-26/NJSP-22 restaurant notes = kitchen note, rider note = instructions; HHHY-23 collection kitchen note; direct orders (14 days) notes unchanged (0 differ) | done | live-backup/stopgap_end_apply.log, live-backup/after/ |
