# Live check: the Ordelo Agg agent sends and repeats the delivery code (17 Dec 2026)

Change under test: restaurant-agents `apps/ordelo_agg` (uncommitted, `feature/day1-bugs`): the rider-found update
with the delivery code is an agent event run (`update_customer`), the code is in the agent's history
(`DELIVERY_CODE_FACT`), and the prompt lets the agent repeat it. Plan:
[plans/ordelo-wa-events-through-model.md](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-wa-events-through-model.md); decision in restaurant-agents
ADR-0029 (17 Dec amendment). Codes are masked here.

## Setup (live local)

- Routing: `ORDELO_APP_URL` rider-agent-test, `RESTAURANT_MENU_APP_URL` restaurant-test, `ORDELO_WA_APP_URL`
  rest-agent-test (local peer, 3101); both Telegram webhooks on rider-agent-test, pending 0.
- Peer on 3101: process started 08:45:51 by StatReload after the last source edit, so it ran the changed code.
- STRK `closed` → `test` 08:57 for the run, back to `closed` 09:09. Test riders unchanged (Orpington, bicycle, on shift).
- Local storefront has `WEB_HOLD` on: used the project preview cookie (`npm run preview-link`, token not logged),
  cleared with `/preview?exit=1` at the end.
- Offline first: ordelo_agg 559 passed, 5 skipped, ruff clean; a real-model offline run (fake WhatsApp, made-up code)
  sent and repeated the code 3/3, and with no code shared said it is on the order page.

## Run: STRK-GTEB-28 (dispatch 1668, rider lohithNwg)

| Step | Evidence |
|---|---|
| Chat-started order | "Hi, I want to order food in Orpington" → welcome with Open menu; link opened (`?via=wa&entry=***`). Checkout showed both WhatsApp boxes; ticked sharing. Review: "WhatsApp updates: On · Delivery code sharing: On". Simulated payment 09:01:48. `ordelo_wa_subscription`: `source=entry`, `share_delivery_code=true`. |
| Kitchen accepts | Tapped Accept (msg 2712); `restaurant_confirmation_status=auto_accept` (the default pickup fallback won the sweep), pickup 09:31. |
| Rider accepts | Tapped Accept (msg 2134); dispatch 1668 `assigned`. Order event v7 `rider_assigned`, `update_due`, outcome `accepted`. |
| Rider-found message | 09:03: "A rider has been assigned … The rider will collect it at about 09:31 UK time. Your delivery code is NN: please give it to the rider when your order arrives. Ordelo will ne[ver ask…]". Wording differs from the fixed `HANDOVER_INLINE` ("please give it"), so the agent wrote it. The code equals `delivery_summary.cust_confirmation_code` (compared in a script, not printed). |
| Ask for the code | Sent "Sorry, what's my delivery code again?" → 09:03 "Your delivery code for order STRK-GTEB-28 at Strikers Sports Bar is NN. Please give it to the rider when your order arrives." Code equals the database value; no other 2-digit number in the reply. **PASS** |
| History holds the code | `checkpoint_writes`: 1 row and `checkpoint_blobs`: 7 rows contain `Delivery code for STRK-GTEB-28: NN.` (the event fact). |
| Logs do not | Peer (3101) and backend (3100) logs from 09:01: 0 hits for `code is NN` / `code for STRK-GTEB-28 is NN`, 0 for `Delivery code for STRK-GTEB-28`. Peer log: 0 `model failed`, `event run failed`, `send refused`, `Traceback`, `ERROR`. |
| Pickup / delivery | Rider typed the restaurant code → `pickedup` 09:06:40; customer code → `completed` 09:07:20; order `completed`. Chat: "picked up" (v9) and "delivered" (v11), neither contains the code. |

## Observations

- The rider agent's success replies repeat the code the rider just typed ("The restaurant confirmation code NN is
  accepted"). That is the rider's own correct input echoed after acceptance, not a leak of an unknown code, but
  the owner may want it dropped.
- The test rider's Telegram composer held a stray 2-character draft ("ii") that blocked the first send; cleared it.
- 5 older STRK subscriptions remain unstopped (SEVB-37, SNBE-21, GHXB-22, XZJH-28, HTUW-31); not from this run, left
  as they are.

## Cleanup

`ordelo_wa_stop_order('STRK-GTEB-28')` → stopped. Storefront tab closed; WhatsApp Web and both Telegram tabs kept.
No open orders or inflight dispatches. Payment is a test hold (`requires_capture`, `payment_mode=test`), as expected
for simulated payment. Shared routing untouched.
