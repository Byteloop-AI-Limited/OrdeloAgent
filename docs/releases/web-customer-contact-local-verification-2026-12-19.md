# Web customer contact: local verification run, 19 December 2026

Plan: [plans/web-customer-contact/plan.md](../../plans/web-customer-contact/plan.md) §8. ADRs 0025 and 0026.
Evidence labels: **live local** (the local stack on the shared production database, through the Cloudflare test hosts), **isolated database**, **offline**.

## Setup

| Item | Value |
|---|---|
| Routing | `ordelo_env status`: all `local_loop` services, `ordelo-backend` and both Telegram bots on `test` (rider-agent-test / rest-agent-test / restaurant-test). |
| Code | OrdeloAgent `feature/web-guest-checkin` at `f5f5fcd0` (merge of SQL, Python A and Python B slices); restaurant-frontend `feature/web-guest-checkin` at `d198d8e` (merge of `wcc-fe`). Both servers reloaded after the merge (3100 restarted 00:56:28). |
| SQL | Stage 1 applied to live 2026-12-19 00:45 GMT in one transaction: `ordering/order_closed_at.sql`, `core/customer_master.sql`, `ordering/customer_contact.sql`, `restaurant_admin/customer_contact_reveal.sql`, `restaurant_admin/restaurant_customer_disclosure.sql`, `migrations/2026-12-web-customer-contact.sql`, plus a REVOKE on `reset_customer_first_interaction`. Before applying, each replaced function was diffed against its live body: only the intended changes. `drift_check.py` afterwards: no drift on these objects except PG17 `MAINTAIN` acl noise. |
| Restaurant | STRK switched `live` → `test` at 2026-12-19T00:57:28Z for the run. |
| Customer | Lohit, `+44 74…0754`, reset with `reset_customer_first_interaction('447448440754', true)` at 00:58. |
| Accounts | Agent Chrome: kitchen (Telegram slot 1, STRK test admin), rider (slot 2, rider lohithNwg), WhatsApp Web. |
| Flag | `WEB_CONTACT_REQUIRED` unset (off): the deployed storefront also posts to the local backend while routing is on `test`. |

## Offline and isolated results (before the live run)

- Isolated SQL (`tests/sql`, local PG17): 2,276 passed, 2 skipped (the 2 known `test_restaurant_notices_script_sql` failures deselected).
- Python (`tests` without `tests/sql`): 3,331 passed, 6 failed, 2 skipped. All 6 fail on the base commit too (`test_inbox` callback policy, `test_rider_dashboard`, `test_master_pymodels`, `test_rest_update_skill`, two `test_telegram_webhook`).
- restaurant-frontend: vitest 704 passed (76 files), `tsc --noEmit` clean, lint clean (existing `<img>` warnings), `next build` passed.

## Live local scenarios

### Order STRK-PWYG-20 (web delivery, BR6 6DN)

| # | What was done | Screen / chat | Log | Database |
|---|---|---|---|---|
| L1 | Fresh storefront session, `TEST3100 × 2`, Delivery. Continue with empty contact, then phone `12`, then `07448 440754` | Details shows **Your contact details** with the D2 notice (restaurant + assigned rider, no marketing). Empty → "Enter your name." / "Enter a phone number."; `12` → "Enter a valid phone number…". Review: "Contact Lohit · +44 •••• ••0754". Simulate payment → tracking page | — | `food_order.recipient = W6FGTPJDPDVF`, storefront `ordelo`. `customer_master(W6FGTPJDPDVF)`: `cust_name = Lohit`, `cust_phone = 4474…0754`. `delivery_summary.customer_name = W6FGTPJDPDVF` (placeholder). `order_customer_contact` → `ok`, `phone_source = checkout`. **anon**: 0 rows for this key |
| L4 | Rider offer | "Drop off location - BR6 6DN / 1 Test Street Orpington", no name | — | offer payload has `customer_postcode` |
| L2 | Kitchen receipt (after the rider accepted) | Body "🏠 Customer: BR6", "🛵 Delivered by Ordelo rider"; buttons include **👤 Contact customer** | `t_receipt_snapshot` 200 | `t_sent_messages` receipt rows 2947/2948 |
| L3 | Kitchen taps Contact customer | Private message from the bot: "👤 Lohit / 📞 +44…0754 / Customer of order STRK-PWYG-20". The shared receipt is unchanged | `contact reveal on STRK-PWYG-20 by tuid=7279908526: result='ok' audit_id=1` (no contact in the log) | `customer_contact_reveal` id 1: `ok`, admin phone present, `delivered = true` |
| L5 | Rider taps **Contact Customer** on the job card | Telegram contact card "Lohit · STRK-PWYG-20", `+44 74 4844 0754` | — | via `rider_customer_contact(dispatch, rider)` |
| L6 | Rider sends pickup and drop-off codes; kitchen taps Contact customer on the completed receipt | "The delivery is now completed"; receipt redrawn `done` with **Contact customer** still drawn | — | `delivery_summary.status = completed`, `closed_at = 01:08:24`; `order_contact_window` → eligible, closes `2026-12-20 01:08:24`; reveal id 2 `ok`, delivered |

Expected noise: `Payment capture failed` (500) for the simulated payment.

### Order STRK-FPVG-21 (web collection)

| # | What was done | Screen / chat | Log | Database |
|---|---|---|---|---|
| L7 | New checkout session, Collection, `TEST3100 × 2`. Continue with empty contact, then `+44 7448 440754`. Simulate payment. Kitchen Accept, pickup 1:16 AM, Contact customer, Ready, Collected | Contact required (same messages); collection notice omits the rider clause. Review "Contact Lohit · +44 •••• ••0754". Receipt has **no customer line** and a **Contact customer** button. Private message "👤 Lohit / 📞 +44…0754 / Customer of order STRK-FPVG-21" | `tap rdy … ok`, `tap col on STRK-FPVG-21 … outcome='ok'`, `contact reveal … result='ok' audit_id=3` | `customer_master(W7UFOTV7C5DI)` name + phone; `takeaway_summary.customer_name = W7UFOTV7C5DI`; disclosure label NULL; anon 0 rows; reveal id 3 `ok`, delivered. After Collected: `status = completed`, `closed_at = 01:14:19`, window closes `2026-12-20 01:14:19` |

Note: the first scripted Collected click hit a receipt that was being redrawn after Ready and did nothing (no `tap col` log line); the retry worked. Harness timing, not a product fault.
