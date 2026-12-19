# Customer information on restaurant kitchen receipts — history and implementation handoff

Prepared 18 December 2026 for the agent working on changes to restaurant receipts. This is an investigation and handoff, not a specification for every related change. The owner is considering restoring customer information on the kitchen receipt sent to restaurant admins. Confirm the exact fields and channels against the owner's instructions for the new task. No code or database changes were made as part of this investigation.

**Outcome (19 Dec 2026).** The owner chose not to restore the address and phone to Ordelo kitchen receipts. Instead, web checkout now captures the customer's name and phone ([ADR 0025](adr/0025-web-checkout-captures-customer-contact-and-the-w-id-stays-the-key.md)); Ordelo receipts and the `/manage` Customer column show the outward delivery postcode only; and the Telegram receipt has a **Contact customer** button that reveals the name and phone privately to the admin who tapped, audited and allowed until 24 h after the order ends ([ADR 0026](adr/0026-restaurants-see-ordelo-customer-contact-only-by-an-audited-reveal.md)). Direct-storefront receipts are unchanged. The plan is [plans/web-customer-contact/plan.md](../plans/web-customer-contact/plan.md), the SQL applied to live is [migrations/2026-12-web-customer-contact.sql](../ordelo_datamodels/migrations/2026-12-web-customer-contact.sql), and the local verification is [releases/web-customer-contact-local-verification-2026-12-19.md](releases/web-customer-contact-local-verification-2026-12-19.md). The "Suggested implementation" section below is the earlier option that was not taken.

## History and rationale

- **10 December 2026:** [ADR 0022 — The storefront decides who sees customer details](adr/0022-the-storefront-decides-who-sees-customer-details.md) introduced a distinction between customers who order through Ordelo and customers who order directly from a restaurant. The owner originally wanted to protect Ordelo's customer information while allowing direct restaurants to retain access to their own customers.
- **11 December 2026:** commit `d459132eb473dde8dbbc23086e03c2f62097a554` (`Changes relating to rider and restaurant notes complete`) implemented that policy across receipt surfaces, admin dashboard, print/payment payloads, checkout notes and rider communications. The change is considerably wider than the kitchen receipt. Inspect it with `git show d459132 -- <path>` and use `git show d459132^:<path>` to see the preceding behavior.
- **11 December 2026:** the [release verification record](releases/verify-storefront-privacy-alerts-live-orders-2026-12-11.md) records the SQL being applied and compared with the live database. Local STRK TEST3100 delivery and collection receipts were observed with redacted fields. WhatsApp receipt content was covered offline; a live send returned HTTP 200 but the content was not observed. Direct-order snapshot comparison covered seven ELAS/SFCS orders. These are historical results; verify current deployed definitions separately.
- During that rollout, an important dependency surfaced: before the change, the kitchen receipt had been the only path carrying delivery instructions. An overnight stopgap briefly retained full notes on Ordelo delivery receipts. The owner then required riders to receive their own instructions. The rider job card was updated, and the stopgap was ended. See the [implementation ledger](../plans/storefront-privacy-alerts-live-orders/STATUS.md) and [customer disclosure codemap](../plans/storefront-privacy-alerts-live-orders/1-customer-disclosure-codemap.md).
- **17 December 2026:** commit `af322f4543ff22d28823b59cd91bbc1f1ef3455b` updated dispatch-time handling, including preserving rider pickup/completion facts in the receipt. The current snapshot is newer than the December 11 version. Preserve those changes when modifying it. The newer SQL also appears in [2026-12-day1-dispatch-times.sql](../ordelo_datamodels/migrations/2026-12-day1-dispatch-times.sql).

## Existing behavior and business rule

Ownership is derived from `food_order.storefront`, independent of the order's `origin_channel`. The helper `restaurant_owns_customer` returns true only for `storefront = 'direct'`. Plain web checkout and checkout from the Ordelo WhatsApp aggregator were classified as `ordelo`. Missing or unknown storefronts are treated as Ordelo-owned.

| Field | Direct delivery | Ordelo delivery | Ordelo collection |
| --- | --- | --- | --- |
| Customer information on kitchen receipt | Full address and phone | Non-phone identifier/name and outward postcode (e.g. BR6) if available | Non-phone identifier/name if available |
| Notes | Combined `food_order.notes` | `food_order.kitchen_note` | `food_order.kitchen_note` |
| Ordelo rider line | No | Yes | No |
| WhatsApp live-location link | Allowed | Withheld | Not applicable |

Before December 11 Telegram delivery snapshots read `delivery_summary.customer_address` and `customer_id` directly and the renderer showed them. Collection receipts historically did not contain the delivery address/phone block. The ADR also established order-number handover for collection; this is distinct from customer contact information.

## Current data and rendering paths

### Shared disclosure policy

[restaurant_customer_disclosure.sql](../ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql) defines `restaurant_owns_customer`, `outward_postcode`, and `restaurant_customer_disclosure(p_order_number varchar)`. The last function reads `food_order`, `customer_master`, `delivery_summary` and `takeaway_summary`, then returns JSON containing `customer_owner`, `customer_label`, `outward_postcode`, `address`, `phone`, `location_url_allowed`, `notes` and `ordelo_rider_line`. The `address` and `phone` fields are populated only for restaurant-owned deliveries. Missing orders fail closed. The function is service-role only.

[customer_disclosure.py](../utils_common/order_management/customer_disclosure.py) wraps that RPC for Python callers, with defensive handling of malformed or missing results. Keep the storefront classification distinct from any permission to show particular fields on a receipt.

### Telegram kitchen receipt

1. [restaurant_notifier.py](../utils_common/notify/restaurant_notifier.py) routes delivery and takeaway receipt events to `Receipts.send` in [receipts/__init__.py](../channels/telegram/rest_admin/receipts/__init__.py).
2. The [receipt store](../channels/telegram/rest_admin/receipts/store.py) obtains `t_receipt_snapshot(bot_key, order_number, order_type, dispatch_id)`, defined in [restaurant_ready_adjust_notices.sql](../ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql). The snapshot reads the shared disclosure, sets `facts.customer.address` / `.phone` from it, and includes `customer_owner`, `customer_label`, `ordelo_rider_line` and restricted notes. It also supplies destinations, order items, financial and progress facts. The original commit removed local `v_cust_addr` and `v_cust_phone` variables and the corresponding delivery-summary SELECT columns.
3. [receipts/model.py](../channels/telegram/rest_admin/receipts/model.py) has **three relevant places**: `ReceiptSnapshot.from_json` (around line 179) discards address/phone for non-restaurant owners; the HTML details renderer (around line 419) and rich-block details renderer (around line 682) only show address/phone for restaurant-owned deliveries. All three must agree with any revised policy. The rich receipt and HTML fallback also render later receipt phases, so test redraws as well as initial send.
4. `Receipts.refresh` rereads the snapshot, including on receipt status changes. Telegram receipt messages are tracked as `t_sent_messages` rows; refresh behavior also comes from the snapshot. A policy change can therefore affect existing receipt copies when they are refreshed, as well as new receipts.

### WhatsApp kitchen receipt

[wa_senders.py](../utils_common/waba_utils/wa_senders.py) implements `admin_order_reciept` (delivery, around line 248) and `takeaway_admin_order_receipt` (collection, around line 350). Both call the shared disclosure helper and pass `notes_override=disclosure.notes` to the receipt text builder. The delivery sender constructs the full address/phone line from `delivery_summary` only for restaurant-owned customers; Ordelo deliveries use the label and rider line. The live-location URL has its own `location_url_allowed` guard. The takeaway sender has its own customer-label logic and Ready callback payload. Those callback payloads were also changed during the disclosure rollout; review them separately if the owner asks to change them.

### Other surfaces and notes

The shared RPC is also consumed by [the admin orders view](../ordelo_datamodels/admin_dashboard/v_admin_orders.sql), [payment.py](../utils_common/payment_ms/payment.py), and [food_order_pymodel.py](../utils_common/order_management/food_order_pymodel.py), including the capture payload and restaurant receipt/print paths. A global policy change may consequently affect dashboards, printing, payment metadata and WhatsApp location links. Search with `rg -n 'restaurant_customer_disclosure|customer_owner|location_url_allowed'` before changing it broadly. Cross-project dashboard/checkout work should also follow the sibling repository's `AGENTS.md`.

Kitchen notes and delivery notes have separate recipients: `food_order.kitchen_note` is the preparation note; `food_order.notes` is combined text. The checkout writes both through `create_food_order_with_items`. [rider_messaging/job_card.py](../ordelo/rider_messaging/job_card.py) contains `rider_note`, which removes the kitchen note and retains rider instructions. It is used on the first job card and subsequent redraws. The previous restaurant receipt was carrying those instructions before this was implemented. Restoring customer contact fields alone requires no change to the kitchen/rider notes policy.

## Suggested implementation for a receipt-specific reversal

The previous investigation interpreted the possible reversal as restoring full customer address and phone on Ordelo delivery kitchen receipts. The owner may choose a different set of fields or a wider policy as part of the next task. For a receipt-only change, the smallest coherent approach is:

1. In the current canonical `t_receipt_snapshot`, restore the raw delivery address and phone from `delivery_summary` to receipt `facts.customer` (the pre-change commit demonstrates how to select them). Preserve `customer_owner`, `customer_label`, `ordelo_rider_line`, notes and newer progress facts. Restrict the change to the receipt RPC. Review whether historic/unknown storefronts should be included under the revised policy. The RPC is still scoped to the existing receipt destinations and grants.
2. In the Telegram snapshot parser, accept these receipt-specific fields under the revised rule. Render them in both HTML and rich blocks, deciding whether the customer label and Ordelo rider line should still appear. Do not reclassify an Ordelo customer as restaurant-owned just to make the existing display branch run. Avoid accidentally enabling old snapshots with unknown disclosure semantics without considering the intended new policy.
3. If WhatsApp receipts are also in scope, adjust `admin_order_reciept`'s customer line. Decide separately whether to restore the live-location URL, callback PII, collection customer fields, or print/payment data; each was subject to the original policy and has independent behavior.
4. Update the relevant tests and the Telegram layer docs/change log as required by `AGENTS.md`. Update or supersede ADR 0022 to describe any approved exception to the existing policy. Apply the latest receipt SQL before deploying the code that depends on its revised shape, and verify the live body/drift. Use the canonical capability SQL rather than replaying the whole December 11 commit or an older migration that would remove later behavior.

A full `git revert d459132` would roll back unrelated alert configuration, checkout notes, rider communication, dashboard and other changes. Changing `restaurant_owns_customer` to treat all storefronts as direct would likewise alter unrelated data ownership rules. If the next task explicitly changes all restaurant-facing disclosure instead, review every consumer and define the revised policy centrally before making that wider change.

## Tests, verification and historical references

| Area | Existing test / reference |
| --- | --- |
| Shared ownership, missing orders, direct/Ordelo fields, postcode, service grants | [test_restaurant_customer_disclosure_sql.py](../tests/sql/test_restaurant_customer_disclosure_sql.py) |
| Snapshot data for both order types | [test_restaurant_ready_adjust_notices_sql.py](../tests/sql/test_restaurant_ready_adjust_notices_sql.py), `test_snapshot_disclosure` |
| HTML and rich Telegram receipt rendering; legacy/unknown snapshots | [test_receipt_model.py](../tests/channels/telegram/test_receipt_model.py), especially disclosure tests near lines 88–140 |
| Telegram send, callback and refresh integration | [test_receipts.py](../tests/channels/telegram/test_receipts.py) |
| WhatsApp receipt and callback disclosure | [test_p7_wa_senders.py](../tests/regressions/test_p7_wa_senders.py) |
| Other consumers | [test_customer_disclosure.py](../tests/utils_common/test_customer_disclosure.py), [test_admin_dashboard_sql.py](../tests/sql/test_admin_dashboard_sql.py), [test_payment.py](../tests/utils_common/payment_ms/test_payment.py), [test_food_order_pymodel.py](../tests/utils_common/order_management/test_food_order_pymodel.py) |
| Original implementation and detailed mappings | [ADR 0022](adr/0022-the-storefront-decides-who-sees-customer-details.md), [codemap](../plans/storefront-privacy-alerts-live-orders/1-customer-disclosure-codemap.md), [plan status](../plans/storefront-privacy-alerts-live-orders/STATUS.md), [verification record](releases/verify-storefront-privacy-alerts-live-orders-2026-12-11.md) |

Use dummy customer data in tests. Verify the revised fields in the database snapshot, both Telegram rendering formats, receipt refresh/phase transitions and, if in scope, WhatsApp. Cover direct and Ordelo delivery, collection and legacy snapshots. Check the notes split and any unchanged disclosure consumers where relevant. For live verification follow the [local test order skill](../.claude/skills/verify-test-order-local-setup/SKILL.md) and [Telegram verification skill](../.claude/skills/telegram-vertification-loop/SKILL.md), using a STRK TEST3100 order and the configured local routing. Follow the project's rules for applying SQL, switching routing and deployment. The investigation for this document only inspected Git and the current local code; it did not verify the current production deployment or send any messages.
