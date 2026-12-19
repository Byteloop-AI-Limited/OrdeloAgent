# Web customer contact: local verification run, 19 December 2026

Plan: [plans/web-customer-contact/plan.md](../../plans/web-customer-contact/plan.md) §8. ADRs 0025 and 0026.
Evidence labels: **live local** (the local stack on the shared production database, through the Cloudflare test hosts), **isolated database**, **offline**.

## Setup

| Item | Value |
|---|---|
| Routing | `ordelo_env status`: all `local_loop` services, `ordelo-backend` and both Telegram bots on `test` (rider-agent-test / rest-agent-test / restaurant-test). |
| Code | OrdeloAgent `feature/web-guest-checkin` at `f5f5fcd0` (merge of SQL, Python A and Python B slices); restaurant-frontend `feature/web-guest-checkin` at `d198d8e` (merge of `wcc-fe`). Both servers reloaded after the merge (3100 restarted 00:56:28). |
| SQL | Stage 1 applied to live 2026-12-19 00:45 GMT in one transaction: `ordering/order_closed_at.sql`, `core/customer_master.sql`, `ordering/customer_contact.sql`, `restaurant_admin/customer_contact_reveal.sql`, `restaurant_admin/restaurant_customer_disclosure.sql`, `migrations/2026-12-web-customer-contact.sql`, plus `reset_customer_first_interaction.sql` (re-created, then revoked from PUBLIC, anon and authenticated). The full record of that transaction is now [migrations/2026-12-web-customer-contact.sql](../../ordelo_datamodels/migrations/2026-12-web-customer-contact.sql) (parts A–F and steps 1–5); on 19 Dec it was replayed on a throwaway Postgres built with the pre-change schema, and every object it touches then matched the live catalogue. Before applying, each replaced function was diffed against its live body: only the intended changes. `drift_check.py` afterwards: no drift on these objects except PG17 `MAINTAIN` acl noise. |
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

### Order STRK-AYBD-22 (chat-started delivery) and saved details

| # | What was done | Screen / chat | Log | Database |
|---|---|---|---|---|
| L8 | WhatsApp Web: "Hi, I want to order food in Orpington" → welcome with **Open Menu** (a link button). Opened the private menu link (entry token masked), then `/town/orpington/strk?via=wa` (WhatsApp basket). Delivery, `TEST3100 × 2`, checkout | Phone field **prefilled** `+44…0754` (the verified chat number); WhatsApp boxes present (updates on). Changed the phone to Ofcom's reserved test number `07700 900123`; review "Contact Lohit · +44 •••• ••0123", "WhatsApp updates: On" | — | `customer_master(W4OIERVAOR46).cust_phone = 4477…0123` (edited value); `ordelo_wa_subscription.source = entry`, destination still `4474…0754` (the chat) |
| L9a | Same checkout with **Remember these details** ticked | "You have no saved details yet…" before; saved on Continue | — | `ordelo_wa_profile(4474…0754)`: contact `{Lohit, 4477…0123}`, address BR6 6DN, version 2 |
| L10 | Kitchen **Decline** on STRK-AYBD-22 | "❌ You declined this order"; WhatsApp: "…was cancelled because the restaurant couldn't accept it. Your payment hold has been released." | — | `delivery_summary.status = declined`, `closed_at = 01:17:56`; no `receipt` row in `t_sent_messages` (6 order cards only). `reveal_contact()` (Python wrapper → `t_contact_reveal`) → **`no_receipt`**, audit id 4. Also live: a non-admin Telegram user → `not_authorised`; a direct-storefront order (ELAS-CQTU-22) → `not_ordelo` |
| L9b | Plain storefront (no `via=wa`), **Collection**, checkout, **Use my saved details** → code request sent in WhatsApp (token masked) → 6-digit code entered (not recorded) | "We filled in your saved contact details." Name `Lohit`, phone `+44…0123` filled; actions are contact-only: **Replace my saved contact details with these**, **Forget saved contact** | — | — |
| L9c | Changed the phone to `07448 440754`, ticked Replace, Continue | Review "Contact Lohit · +44 •••• ••0754" | — | profile contact phone `…0754`, **address BR6 6DN kept** (collection never clears it), version 3 |
| L9d | Back, **Forget saved contact** | "Your saved contact details are forgotten. This order still uses the details below." | — | profile `contact = null`, address kept, version 4 |

The L9b–d checkout left one unpaid draft, **STRK-BKCD-24** (`requires_payment`); it was left unpaid and expires on its own.
Saved-details **delivery** fill of the contact uses the same `ordelo_wa_profile_read` branch with the address; it is covered by the isolated SQL tests (`test_ordelo_wa_profile_contact_sql.py`) and the frontend tests, not repeated live.

### Regressions and refusals

| # | What was done | Result |
|---|---|---|
| L11a | **Deployed** storefront `https://restaurant.ordelo.app` (no contact fields; it posts to the local backend while `ORDELO_APP_URL` is the test host), STRK Collection `TEST3100 × 2`, Continue to review | Local log `POST /web/orders HTTP/1.1" 201`. Order **STRK-HHYG-25** created without `contact`: `customer_master.cust_name = WWCOC4SLWXWL` (W-id, as before), `cust_phone = NULL`. Left unpaid (expires). So the old request shape keeps working with `WEB_CONTACT_REQUIRED` off |
| L11b | Direct-storefront and direct WhatsApp paths | Offline: `tests/goldens/whatsapp-checkout.golden.test.tsx` green; direct receipt label unchanged live (ELAS-CQTU-22 snapshot label `Nikhil`, `can_reveal_contact = false`) |
| L11c | Reveal on a completed order from before the change (STRK-GTEB-28, `closed_at` NULL) | `expired` (audit id 7): "ended at an unknown time" is refused |

### Still to do

- **L12 (24 h expiry):** after 2026-12-20 01:08:24 GMT, tap Contact customer on STRK-PWYG-20 (and after 01:14:19 on STRK-FPVG-21): expect `expired` and the "no longer available" toast. The exact boundary (just before / at / after 24 h) and the 48 h open-order backstop are proved in the isolated SQL tests (`tests/sql/test_customer_contact_reveal_sql.py`).

### Additional checks (after the advisor review)

| Check | Result |
|---|---|
| WhatsApp kitchen receipt (STRK's WhatsApp admin copy, read-only in `ByteLoop Ai`) | "Order #STRK-PWYG-20 (Kitchen) … Customer: BR6 / Delivered by Ordelo rider": no name, no W-id, no reveal (D8). No message in the last 40 contains the customer name |
| `/manage` Customer column (`v_admin_orders.customer_name`, from `restaurant_customer_disclosure`) | STRK-PWYG-20 `BR6`, STRK-AYBD-22 `BR6`, STRK-FPVG-21 NULL (collection), ELAS-CQTU-22 `Nikhil` (direct, unchanged) |
| Resume after a cancelled payment: order **STRK-SVVG-26** created to review, then `/checkout?order=STRK-SVVG-26&resume=1` in the same tab | Review shows "Contact Lohit Resume · +44 •••• ••0754" from the backend quote; **Edit** shows name, phone and address filled. Left unpaid (expires). STRK was in `test` mode 01:30:40–01:32:11Z for this check |
| Views over `customer_master` | none (live catalogue), so no view silently loses W rows under the anon policy |
| `drift_check` line `job_rider_offer_alerts: body differs` | pre-existing: the file at the base commit `3d07c85` already differs from live (rider_offer_escalation_secs); not touched by this change |

### Open owner decisions found in review

1. **Phone in the checkout cookie.** The frontend carries `prefill_phone` (the verified chat number, digits) in the signed, HttpOnly `ordelo_co` cookie for up to 2 hours, because nothing else carries it from `/web/checkout-sessions` to the checkout page. Plan §7 removed cookie copies of the *submitted* contact; this is the chat number the backend already knows. Alternative: the checkout page asks the backend for it on each render.
2. **Prefill order on a chat-started checkout with saved details.** Saved details fill the phone unless the customer has typed in the field, so a saved phone replaces the chat-number prefill. Keep (the customer chose to save it), or let the chat number win.

Restored at the end: STRK `live` (01:32:11Z); the chat-started order's subscription stopped (`ordelo_wa_stop_order`, result `stopped`); preview cookie cleared; storefront tabs closed. Unpaid drafts left to expire: STRK-BKCD-24, STRK-HHYG-25, STRK-SVVG-26.
