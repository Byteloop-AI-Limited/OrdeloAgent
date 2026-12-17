---
name: order-details
description: Full read-only report for one Ordelo order, from its order number (e.g. CHAI-WNYB-33) - customer and address, channel (web/WhatsApp, storefront), items, price breakdown and profit split, payment status, restaurant confirmation, who the order was delivered to, every rider offered it with their response (accepted / declined / no response) and the number of reminders each got. Use whenever the user gives an order number or order id and asks what happened to it, who delivered it, who said no, how many reminders were sent, what the customer paid, the margin, or "give me the details of order X", even if they don't say "database".
---

# Order details

One input: the order number (`REST-XXXX-NN`, e.g. `CHAI-WNYB-33`). Run the script, then answer the user's actual question from its output instead of pasting everything.

```bash
source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad   # see docs/local-testing-runbook.md
python .claude/skills/order-details/scripts/order_details.py CHAI-WNYB-33          # readable report
python .claude/skills/order-details/scripts/order_details.py CHAI-WNYB-33 --json   # structured
```

It reuses the client helper of the [database-operations skill](../database-operations/SKILL.md): anon client first, service role only on a permission error (`--service` skips the anon attempt). Say in your reply when you fell back. It only reads; for any write or ad-hoc query go back to database-operations (never delete without approval).

## Where each answer comes from

| Question | Table(s) | Join |
|---|---|---|
| Channel, type, notes, price lines, payment status | `food_order` (`origin_channel`, `storefront`, `payment_mode`, `total_price`, `service_charge`, `delivery_fee`, `final_order_value`, `rest_cost`) | `order_number` |
| Items | `order_item` | `order_id` (the suffix, e.g. `WNYB-33`), not `order_number` |
| Payments | `payment_event` | `order_id` |
| Status, pickup time, restaurant confirmation, address | `delivery_summary` (`takeaway_summary` for collection) | `order_number` |
| Customer | `customer_master` | `food_order.recipient` = `cust_id` (web customers are codes, not names) |
| Vehicle rounds, who got it | `delivery_detail` (`rider_id` set on the winner) | `order_number` |
| Every rider offered, response | `delivery_dispatch` (`status`: `assigned` = accepted, `declined`, `unassigned` = no response/closed; `channel`) | `order_number` |
| Reminders sent | `rider_offer_alert` where `kind='reminder'` and `status='sent'`, counted per `dispatch_id` | `order_number` |
| Profit split | `delivery_option.breakdown` for the winning vehicle (`delivery_option` has one row per vehicle type) | `order_number` + `vehicle_type` |

## Reading it correctly

- "Delivered to" means the rider with `delivery_detail.rider_id`. Check `delivery_summary.status` (`assigned` is not yet `completed`) and say which.
- Only Telegram offers get reminders; WhatsApp offers show 0 by design, not because they failed.
- A reminder counted `sent` means the job released it, not that Telegram confirmed delivery. Cancelled ones were never sent (offer answered, taken elsewhere, or order assigned).
- `unassigned` offers closed when another rider accepted; those riders never replied. Only `declined` is an explicit no (`reason_for_decline` is usually empty).
- Rider names come from `rider_master`; phone ids are internal, so show names and keep phone numbers out unless asked.
- Row-level security can silently return nothing: if the order seems missing, rerun with `--service` before saying it does not exist.

For profit alone, `database-operations/scripts/order_profit.py` also lists the other vehicle options. For a live test order, see [verify-test-order-local-setup](../verify-test-order-local-setup/SKILL.md).
