# Customer receipt: print from the order page, resend in WhatsApp (plan)

Status: **phases 1 and 2 built on `feature/logo-and-receipt` in three repositories, 22 Dec 2026. The receipt SQL is live
(22 Dec 2026 09:58 UTC); the frontend and the chat are not deployed.**

What was built:

- `restaurant-frontend`: `components/order-status/PrintReceipt.tsx`, used by `OrderPage.tsx`.
- `OrdeloAgent`: `ordelo_wa_receipt_resend` in `ordelo_datamodels/notifications/ordelo_wa_receipt.sql`.
- `restaurant-agents`: the `send_receipt` tool (`apps/ordelo_agg`, `support_tools.py` `resend_receipt`).

Release order: frontend at any time. For the chat, the SQL is already live; deploy `ordelo_agg`.

## 1. Goal

A customer can print or save a proper receipt (items, service fee, delivery fee, total) from the order status page, and can
ask for it again in the Ordelo WhatsApp chat (`ordelo_agg`).

## 2. Recommendation

Build it on our own order page. Most of it exists already. Do not use Stripe's hosted receipt as the main receipt.

## 3. What exists today

| Place | Already there | Gap |
|---|---|---|
| Order page, `restaurant-frontend/components/order-status/OrderPage.tsx` | A "Receipt" section (items, options, notes, service fee, delivery fee, small order fee, total) and a Print button that calls `window.print()` | It prints the whole page: status, timeline, help card and, on a live delivery, the **handover code** |
| Data, `utils_common/web_ordering/customer_order_view.py` | `items`, `charges` and `payment` for `full` and `recovered` access; `status_only` gets none of them | `discount` is always 0: no discount is stored |
| Chat, `ordelo_datamodels/notifications/ordelo_wa_receipt.sql` and `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py` `render_receipt()` | One text receipt, sent once after payment | `ordelo_wa_receipt_claim` is once per order, so nothing can send it again |
| Stripe, `payment-service/internal/stripe/payment.go` | `CapturePayment` already loads `latest_charge` | `receipt_url` is not returned or stored |

## 4. Why not Stripe

**Corrected 22 Dec 2026.** The owner's example is a Stripe receipt email for one of our orders, and it lists the items, service
charge and delivery fee. So Stripe's standard receipt is itemised for us; the first version of this plan said otherwise. Our own
receipt is still the better fit for the order page and the chat:

- Hosted receipt links stop working after 30 days. The customer must then confirm the email used for the payment
  ([Stripe receipts](https://docs.stripe.com/receipts)).
- Showing the link on our page or in the chat means returning and storing it in `payment-service` and `wren-payment-service`.
- It carries neither the restaurant's name nor our order number.

Stripe's email stays as it is. It is a useful second copy.

## 5. Plan

### Phase 1: order page (restaurant-frontend only)

1. Add a receipt component that is shown only in print. Hide everything else on the page when printing.
2. Contents: Ordelo logo, restaurant name and address, order number, date, delivery or collection, items with options, fees,
   total, payment status.
3. Never print the handover code, the timeline or the help card.
4. Title by payment state:

| `payment.state` | Title | Print button |
|---|---|---|
| `captured` | Receipt, Paid | Yes |
| `authorised` | Order summary, card authorised (not yet charged) | Yes |
| `pending`, `not_completed`, `released`, `release_pending` | None | Hidden |
| `refund_pending`, `refunded` | Receipt, with a refund note | Yes |

5. "Save as PDF" in the print window covers PDFs. No PDF library is needed.
6. Tests: each payment state, collection without a delivery fee, long item lists, and a check that the handover code is absent
   from the print view.

### Phase 2: resend in WhatsApp (OrdeloAgent and restaurant-agents)

1. Add a read-only function beside `ordelo_wa_receipt_take`, for example `ordelo_wa_receipt_resend(sender, order_number)`. It
   checks that the sender is linked to the order and that the order is paid. It does not touch the once-only row.
2. Keep the current privacy rule: a `summary` chat never gets items or prices.
3. Add a `send_receipt` tool to `graph.py`. The model decides when to call it. The code sends the fixed receipt text with the
   order page button, reusing `render_receipt()`.
4. A chat stays linked to an order for 23 h 50 min. After that, answer with the "Find your order" card.
5. Follow the RPC pattern: SQL header, wrapper docstring, `docs/ordelo-wa-operations.md`, tests, then apply the SQL before
   deploying.

### Phase 3 (optional): PDF file in WhatsApp

Needs a PDF generator and private file handling. Wait until customers ask for it.

## 6. Decisions (22 Dec 2026)

1. **Layout:** the owner's Stripe example: "Receipt from BYTELOOP AI LIMITED", number, amount, date, method, summary, total, contact.
   We use the order number as the receipt number, and "Card" as the method because we do not hold the card's last digits.
2. **VAT:** left out (owner). The receipt has no VAT line, and the chat says it is not a VAT invoice if asked.
3. **Refunds** (owner): a charged order that was then cancelled still prints its receipt, with a note
   that customer service handles the refund.

## 7. Done when

- Printing from a charged order gives a receipt with only the contents listed in Phase 1, step 2.
- An authorised order never says "Paid".
- A linked customer can ask in the chat and receive the receipt again; an unlinked number cannot.
