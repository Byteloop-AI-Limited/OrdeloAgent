# Ordelo WhatsApp progress: S4 local rehearsal on the committed code, 7 December 2026

**Result: pass for Collection (STRK-HWJX-23) and Delivery (STRK-ZHBB-24)**, including the new S4 checks: the `off` rehearsal, an outage catch-up, re-binding from the same chat after STOP, an explicit pickup time inside the 15 s window, and a revised pickup estimate. Progress mode was set back to `off` at 10:31:21 UTC and verified. This is a **local rehearsal**: none of the three branches is deployed (see [operations §8](../ordelo-wa-operations.md#8-components-and-the-commit-each-runs)).

## Code and setup

| Item | State |
| --- | --- |
| Code under test | Committed HEADs: OrdeloAgent `feature/ordelo-wa-agg` `f44c833`, restaurant-agents `1698b56`, restaurant-frontend `0b368df`. Ports 3100, 3000 and 3101 run from those checkouts (process cwd checked). The only uncommitted change in the served trees at the start was the owner's `restaurant-agents/notebooks/update_callback_url.py` (the webhook switch), which the peer does not import. During the run this session changed only SQL, tests, docs and the skill helper `wa_chat.py`; no Python file that uvicorn serves was touched |
| Live SQL | The three files as applied on 7 December. The W2 retention change (`ordelo_wa_purge`, cron `job_ordelo_wa_purge`) is approved but **not yet applied**: Supabase `pg_dump` backups held share locks during the run (see below). Live SQL will be ahead of the committed file until the owner commits |
| Routing (unchanged) | `ORDELO_APP_URL` = rider-agent-test, `RESTAURANT_MENU_APP_URL` = restaurant-test, `ORDELO_WA_APP_URL` = rest-agent-test, `ENABLE_SIMULATE_PAYMENT` = true |
| Ordelo number's Meta webhook (read-only check) | WABA override = `https://rest-agent-test.ordelo.app/` (the local peer). Inbound Meta POSTs appear in the 3101 log |
| Telegram webhooks | Both on the **deployed** `rider-agent.ordelo.app` (pre-feature image). Kitchen and rider taps ran the deployed handlers, which call the same SQL; database hooks and sweeps ran on local 3100. The rider webhook's 503 is the old 30 November error, with 0 pending |
| STRK policy | Silence 2 min, then decline. Pickup default 30 min. Three overwatch riders (Rahul, lohithNwg, lohith) |
| Mode | `off` → `test` 10:06:58 → `off` 10:12:49 (rehearsal) → `''` 10:15:27 (a helper slip, still disabled) → `test` 10:15:52 → `off` 10:31:21 |

## Collection, STRK-HWJX-23 (`--via-wa`)

| Step | Chat or page | Log | Database |
| --- | --- | --- | --- |
| Checkout, Simulate payment | `2 × TEST3100`, test notice, Simulate payment | | `food_order` test, £19.00, web. **`ordelo_wa_order` at 10:07:23** |
| Kitchen Accept, then **10:22 AM tapped 13 s later** | Telegram card | deployed bot | `restaurant_accept` kept, pickup 10:22, after_order 15 min. **Explicit pickup survived the fallback sweep** |
| Get updates on WhatsApp | `api.whatsapp.com`, number = peer `/web-chat` (compared, not recorded), then WhatsApp Web with the prefilled message | `POST /web/orders/STRK-HWJX-23/whatsapp-progress` 201 | 1 invitation, unredeemed; **0 subscriptions: opening the link did not bind** |
| The one Send | "Updates are on… STRK-HWJX-23 · The restaurant is preparing your order. Collection estimate: 10:22 UK time." | peer | redeemed 10:09:27; subscription staged `preparing/10:22`. See assumption 1 about who pressed Send |
| Question about this order, asking for address and items | Status line, then "For private details, open your order page." | | read only |
| Question about STRK-ZAFK-22 | "I can share progress for orders linked to this chat…" | | none |
| **`off` rehearsal**: mode `off`, kitchen **Ready** at 10:12:52 | No message | `sweep[ordelo_wa_progress]: done result=0` at 10:13, 10:14 and 10:15 | `ready_at` set; **no `ordelo_wa_delivery` row** while off |
| **Outage catch-up**: mode `test` 10:15:52 | Exactly one "STRK-HWJX-23 · Your order is ready to collect." at 10:16 | sweep `result=1` 10:16:01; peer `provider_accepted=True` | one row `ready_for_collection`, created 10:16:00.567, `accepted`; later sweeps 0 |
| STOP | "Done. You won't get order updates from this chat." | | `stopped_at` 10:18:53 |
| **Fresh invitation after STOP, same chat** | Page button again, one Send: "Updates are on… Your order is ready to collect." | `whatsapp-progress` 201 | new invitation (expires 10:29:29), redeemed; second subscription active |
| Replay of that used invitation | "This update link has expired or already been used…" | | still 2 subscriptions, 1 active |
| STOP | "Done…" | | 0 active |

The collection ends at `pickup_confirmed` with `ready_at` set, which is the normal end.

## Delivery, STRK-ZHBB-24 (`--via-wa`)

| Step | Database | Peer log |
| --- | --- | --- |
| Kitchen Accept, no time tapped | 15 s fallback: `auto_accept`, pickup 10:51. Dispatches 1510 (lohithNwg) and 1511 (Rahul) | |
| One Send from the order page | "Updates are on… preparing… Restaurant pickup estimate: 10:51" (seen in chat) | |
| Rider Accept, Telegram account 2 (lohithNwg), 10:24:09 | 1510 `assigned`. Row `rider_assigned/10:51` at **10:24:15**, `accepted` (woken by the customer notifier's per-order publish, 6 s after the Accept) | `provider_accepted=True` 10:24:16 |
| Kitchen **+10 min** | `restaurant_pickuptime_adjusted`, pickup 11:01. Row `rider_assigned/11:01` at 10:27:00, `accepted`. **Revised estimate verified** | 10:27:01 |
| Kitchen Ready, rider "Picked up, restaurant code …" (10:28:09) | `ready_at` 10:27:54, dispatch `pickedup`. Row `on_its_way` at 10:29:00, `accepted` | 10:29:01 |
| Rider "Delivered, customer code …" (code read from the order page, 10:28:59) | `completed`. Row `delivered` at 10:30:00, `accepted` | 10:30:01 |

All four rows are `accepted`, in order, one per transition. I saw the opt-in reply in the chat. Before the rider-assigned message, the WhatsApp Web tab was switched to another person's chat (not by me), so I did not observe the four delivery messages arriving in the chat. The evidence for them is provider acceptance plus the peer log. Codes and phone numbers are not recorded here. Dispatch 1511 (Rahul) was left `unassigned` by the normal flow; I did not touch it.

## Sales (London day 2026-12-07, same views)

- `v_ordelo_wa_sales_daily`: delivery 2 / £38.00, takeaway 2 / £38.00 (the two 01:00 orders plus these two).
- `v_admin_sales_daily` STRK: delivery 1 / £28.50 (an earlier unattributed order) with your_cut £53.20; takeaway 0 / £0.00 with your_cut £33.70. The restaurant keeps its cut for all four; count and Gross are credited only to Ordelo.
- `v_admin_orders`: STRK-HWJX-23 takeaway £19.00, rest_cost £16.85; STRK-ZHBB-24 delivery £19.00, rest_cost £15.20. Operational Orders list both.
- Each order's only customer notification subscription is `web_page`.
- **W5.5 (owner, signed in):** WhatsApp Sales shows the same data as the views. The page had no styling; it has since been restyled to match Rider Payouts (restaurant-frontend `app/sys-admin/ordelo-wa-sales/page.tsx`).

## Offline and isolated evidence (this session)

- Isolated SQL: `tests/sql` **754 passed, 2 failed**. The 2 failures are `test_restaurant_notices_script_sql` stage-0 tests, which also failed at HEAD on 7 December. New: `test_worker_fence_grants` (no role reads the queue tables; RPCs execute for service_role only) `test_retention_purges_only_due_rows` (only due rows go, the active chat is untouched, re-running is safe, the cron row exists, no API role can run the purge) and `test_expired_invitation_is_refused_then_reissued` (an expired invitation is refused and binds nothing; the page can issue a fresh one, which works while the old secret stays dead).
- `tests/test_datamodels_standard.py`: `notifications/ordelo_wa_progress.sql` now passes the 13-section header check. `ordering/ordelo_wa_order.sql` and `admin_dashboard/ordelo_wa_sales.sql` still fail at HEAD (in `docs/to-do.md`). `tests/ordelo_datamodels/test_master_pymodels.py::test_restaurant_master_get_admins_fetches_live_column` also fails at HEAD.
- `scripts/datamodels/build_guide.py` regenerated the guide and `catalog.json`.

## Live SQL this session

- **No schema change applied yet.** A rolled-back compile and run of `ordelo_wa_purge()` on live returned 0/0/0 and left nothing behind.
- **Incident, 09:56–09:58 UTC:** my first rolled-back dry run of the whole progress file queued for an `ACCESS EXCLUSIVE` lock on `ordelo_wa_subscription` behind two `supabase_admin` `pg_dump` sessions. While queued it blocked two live `ordelo_wa_stage_progress` sweeps. I cancelled my own backend (`pg_cancel_backend` on my pid only) and the sweeps completed. The mode was `off`, so nothing was lost. Every later live statement used `lock_timeout = 3s`. Recorded in `docs/to-do.md`.
- Config writes: only `ORDELO_WA_PROGRESS_MODE` (see Mode above), through the service role after the anon update was denied (42501).

## Helper fixes (`.claude/skills/verify-test-order-local-setup/scripts/wa_chat.py`)

- `send-invite` required the box to *start* with `ORDELO-INV-`, but the order page prefills "Get Ordelo updates ORDELO-INV-…". It now looks for the token anywhere in the box.
- Each order page's WhatsApp link opens WhatsApp Web in a new tab of the run's window, so there can be several WhatsApp tabs. Added `--win`, and tab matching now ignores the "Share on WhatsApp" landing tab.

## Leftovers

- STRK-ZHBB-24's subscription is still active (not STOPped) and expires 2026-12-08 10:13 UTC. With the mode `off` it can't send, read or redeem. Its `staged_state` already equals the final `delivered` state, so turning `test` or `on` back on inside its window sends nothing. Leave it to expire. I couldn't send STOP because the remaining WhatsApp tab showed another chat.
- Chrome window `w-3657` (the delivery storefront, plus a WhatsApp Web tab) is still open, because its WhatsApp tab looked in use. My other run windows are closed. The owner's original WhatsApp tab (`w-218`) may show "WhatsApp is open in another window"; pressing **Use here** takes the session back.
- `STRK-TEST-235338` and `STRK-TEST-235349` (earlier harness rows) are untouched.
- Simulated payment: capture returns 500 by design.

## Assumptions

1. **The first Send (STRK-HWJX-23) was pressed by the owner** (confirmed afterwards). The invitation was redeemed at 10:09:27, and my first `send-invite` started at 10:09:37 and stopped at tab selection; the second stopped at the box check. Exactly one Send happened. It was most likely pressed by hand in the open tab. To confirm with the owner.
2. "A forwarded invitation redeemed from the same chat" was tested as a fresh invitation from the order page after STOP, sent from the same chat. Expiry was not forced live (as the plan asks): the invitations expire 10 minutes after issue (10:18:29 and 10:29:29). The isolated test `test_expired_invitation_is_refused_then_reissued` covers redeeming an expired invitation.
3. One message, "Status of STRK-ZAFK-22?", picked up stray keystrokes ("…;'a") during `type --headed` and was **not sent**. I cleared the box with select-all and delete, checked it was empty, and sent the clean text once.
