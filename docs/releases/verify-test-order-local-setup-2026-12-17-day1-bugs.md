# Verification: day-1 bug fixes, Stage C live local (17 Dec 2026)

Plan: [plans/day1-bugs-plan.md](../../plans/day1-bugs-plan.md) §5 Stage C, requirements in
[plans/day1-bugs-requirements.md](../../plans/day1-bugs-requirements.md). Local working trees (OrdeloAgent `feature/day1-bugs`
on `719d3e0` plus uncommitted changes, restaurant-frontend, restaurant-agents peer), reloading live. Both migrations
(`2026-12-day1-dispatch-times.sql`, `2026-12-day1-final-progress.sql`) were already applied to Supabase. Run 01:44–02:32 UTC
under `verify-test-order-local-setup`; evidence is **live local** unless stated.

## Setup and routing

| Item | Result |
|---|---|
| Shared URLs | `ORDELO_APP_URL` = `rider-agent-test.ordelo.app`, `RESTAURANT_MENU_APP_URL` = `restaurant-test.ordelo.app`, `ENABLE_SIMULATE_PAYMENT=true`. |
| Telegram webhooks | Both bots (`rest-admin`, `rider`) on `https://rider-agent-test.ordelo.app/telegram/...`, 0 pending. Every kitchen tap and rider message in this run was therefore handled by the local code on 3100. |
| WhatsApp outbound | `ORDELO_WA_APP_URL` = `https://rest-agent-test.ordelo.app` (tunnel to the local peer on 3101). |
| WhatsApp inbound | Sent `Hi` in `Ordelo Agg` at 02:01; the 3101 log shows `POST / 200` from Meta addresses (`2a03:2880:…`) and the greeting came back. The local peer receives inbound. |
| Restaurant mode | STRK was `closed` at first (run blocked, nothing placed). The conductor set `test` at 01:48 UTC; they restore `closed`. Shared test riders in `dummy`. |
| Riders | Rahul, lohith, lohithNwg on shift in `dummy` (car). `rider` alias = lohithNwg. |
| Frontend hold | The local frontend has `WEB_HOLD=orpington` (`.env.local`): the basket said "Ordering paused" and had no **Go to checkout**. I used the project's own preview link (`npm run preview-link`, signed with the local secret, token not logged) to set the 7-day preview cookie. Exited with `/preview?exit=1` at the end. No config changed. |
| Agent Chrome | Dedicated profile; kitchen = slot 1, rider = slot 2; WhatsApp tab `C2388A49…`. I opened one storefront tab and closed it at the end. |

## Results

| # | Slice | Result | Orders | Evidence |
|---|---|---|---|---|
| C1 | S9, S5 | **PASS** (the ❌ sub-check differs: see note) | STRK-DMAR-20, dispatch 1655 | Wrong restaurant code `10`: reply "The restaurant confirmation code you provided is incorrect. Please check the 2-digit code on the restaurant's order receipt…" with no code; `what is the restaurant code?` → "I cannot provide the restaurant confirmation code. Please ask the restaurant staff…". Then the right code → accepted, dispatch `pickedup`. Wrong customer code `98` and `what is the customer code?` → the same, no code; right code → `completed`. No rider-chat message contains either real code (string check). The rejected messages carry Telegram's 👎 reaction and the accepted ones 👍 (same sticker on 2093 and 2099, another on 2097 and 2103; `ordelo/rider_messaging/telegram.py:38-39` maps `mark(ok=False)` to 👎), and the reply text itself has no ❌ because the model rewords the tool's "❌ Wrong …" line. 3100 log: `verify_restaurant_confirmation_code: dispatch_id=1655 match=False` and `verify_customer_confirmation_code: dispatch_id=1655 match=False`; no typed or real code in those lines. `delivery_dispatch`: `picked_up_at` 01:57:38, `delivered_at` 02:00:04. `t_receipt_snapshot` (live RPC) after pickup: `status picked_up`, `rider_picked_up_at` 01:57:38; rendered timeline "lohithNwg picked up 01:57:38". After delivery: `status done`, steps "picked up 01:57:38" and "Delivered 02:00:04". Screen: after a reload of the kitchen tab (`Page.reload` over CDP) the DMAR-20 receipt bubble reads "✓ 01:51 Accepted automatically ┊ ✓ 01:56 You marked ready ┊ ✓ 01:57 lohithNwg picked up ┊ ● 02:00 Delivered", and a second bubble "✅ Delivered — STRK-DMAR-20". Receipt rows in `t_sent_messages` moved to `picked_up` at 01:57:40. |
| C2 | S7, S8 | **PASS** | STRK-HVPC-22 (dispatch 1659), STRK-STSA-27 (dispatch 1664, repeat for the order page) | Chat-started (`?via=wa` link from the bot), updates on, sharing off (review: "WhatsApp updates: On · Delivery code sharing: Off"). Chat: receipt, waiting, accepted, rider assigned **without a code**, picked up, delivered; each once. `ordelo_wa_order_event`: tickets at versions 2 waiting, 3 accepted, 5 `looking_for_rider` (`update_due`, outcome `accepted`) but **no chat message for it** (no chat message was sent for it; its wording would equal the accepted message, which fits the sender's no-repeat rule, but I did not find a peer log line saying so), 7 assigned, 9 on its way, 11 delivered. A repeat order with the same settings, STRK-STSA-27: chat rider-found message without a code, and its tracking page at "Rider assigned" shows the **YOUR DELIVERY CODE** block with the real value; delivered and stopped. |
| C3 | S6, S7 | **PASS** | STRK-SDZZ-23, dispatch 1661 | Sharing ticked (review "Delivery code sharing: On"). Exactly one rider message at 02:15: "A rider has been assigned and the restaurant is preparing your food. The rider will collect it … at 02:44 UK time. Your delivery code is <code>: give it to the rider … Ordelo will never ask you for it." No separate code message; no later message (picked up, delivered) holds the code. 3100 and 3101 logs: 0 hits for the phrase `code is <code>`. A wider whole-word search for the bare value in both logs since the order found only (a) message-status ids in the peer log (the digits sit inside a hex message id) and (b) the existing INFO dump of the `delivery_summary` row in 3100 (`'cust_confirmation_code': <code>`), which is not the peer, the chat or a checkpoint. That dump is worth a follow-up. Checkpoint tables (`checkpoint_blobs`, `checkpoint_writes`, `checkpoints`, whole-table scans): 0 rows contain `code is <code>`; 1 row holds "Rider update sent". The bare value was not searched in the checkpoints. |
| C4 | S6a | **FAIL on the literal flow; replay logic PASS when the address is unchanged** | STRK-JPKJ-25 (updates), STRK-UTBC-26 (sharing) | Updates: on → Edit → off → Continue → Simulate on the same order JPKJ-25: subscription created on opt-in, `stopped_at` set on opt-out, no chat message after payment and decline. Sharing: on → Edit → off on UTBC-26: same order, `share_delivery_code` false. **Why the literal flow fails:** after **Edit** the building field shows `27` instead of what I typed (`1`). Pressing Continue unchanged therefore posts a different address and creates a **new** unpaid order (my first attempt made STRK-WUCC-24 then STRK-JPKJ-25; WUCC-24 stays unpaid, its subscription I stopped). The likely cause is saved-details prefill, not the day-1 code: `ordelo_wa_profile` holds an older saved address with building `27` for BR6 6DN, and `/web/profile/status` runs before each address post. I did not prove that link in the browser. With the same address typed back, the replay path behaves as planned. Worth a look: a customer who edits only the WhatsApp choice may get a second order. |
| C5 | S3, R2 | **PASS for the cancelled message and Open menu; the S3 receipt fix is NOT verified live** | STRK-UTBC-26 | Kitchen Decline. Chat: "…was cancelled because the restaurant couldn't accept it. Your payment hold has been released." Reply to `ok` ends "What would you like to do next?" with **Open menu** only (no Track order). The payment receipt did carry Track order, because the order was still open when it was sent (waiting for the restaurant); the single-final-claim case (payment and a fast decline settling together, which is the case the S3 receipt fix targets) was not produced, so that fix is covered offline only. |
| C6 | S1, S2 | **PASS** (adapted, no delete) | STRK-HVPC-22 (delivered C2 order) | `ordelo_wa_stop_order('STRK-HVPC-22','verify_c6')` → `{'count':1,'result':'stopped'}` at 02:12:06. Over the next 75 s: no new ticket (11 before and after, version 11), no chat message. `Check status` → "Your order STRK-HVPC-22 … has been delivered…" with **Open menu**, not resurrected. A new chat checkout (C3) was not blocked by the in-progress gate. |
| C7 | S7 new rider | **SKIPPED** | – | Only one rider account is bound to a Telegram tab. |

## Other observations

- The kitchen receipt is a Telegram rich message. `ac tg read` shows it with empty text, and the open Web K tab did not re-render its edits
  (it still showed "Ready pending" after Ready and pickup) until the tab was reloaded; after the reload it showed the final state (C1). I read and
  clicked **Ready** in the rendered message over CDP (`ac tg buttons` cannot see the rich buttons). Whether a live Telegram client updates the
  receipt in place was not checked; the database rows moved to `picked_up` at 01:57:40.
- Telegram Web tabs do not receive new messages while hidden. Calling CDP `Page.bringToFront` on the tab before `tg latest` fixed it.
- The cloudflared pane shows many `dial tcp [::1]:3100: connection refused` errors for `/web-hooks/lifecycle-sweep` (not investigated).
- Pickup fallback: every kitchen Accept auto-picked 30 minutes after about 15 s, as configured.

## Finish

- Chat subscriptions: HVPC-22 and JPKJ-25 stopped during the run; SDZZ-23, WUCC-24, UTBC-26 and STSA-27 stopped with `ordelo_wa_stop_order`. A final read finds no run subscription without `stopped_at`.
- Orders: DMAR-20, HVPC-22, SDZZ-23, STSA-27 `completed`; JPKJ-25, UTBC-26 `declined`; WUCC-24 an unpaid draft (`requires_payment`), left in place. No order awaits a decision and no dispatch is `assigned` or `pickedup`.
- Basket restored (empty in both the plain and `?via=wa` scopes), preview cookie cleared, watcher stopped, storefront tab closed. Telegram and WhatsApp tabs left open.
- No DELETE, TRUNCATE or reset helper was run; DB reads used read-only transactions.
- Routing and restaurant mode (`test`) are left for the conductor to restore.
