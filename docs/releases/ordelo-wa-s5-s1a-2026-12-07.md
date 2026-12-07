# Ordelo WhatsApp: S5 web-order opt-in and S1a saved details, 7 December 2026

**Result:** S5 and S1a are built across the three repos and their SQL is live, with every new switch off. S1a passed a live local rehearsal (STRK, `?via=wa`, test mode, back to `off`). S5 has isolated and offline evidence only; its live rehearsal needs the owner's go to set `ORDELO_WA_WEB_OPTIN_MODE` to `test`. Nothing is deployed and nothing is committed by the agent. Owner decisions: [decisions.md](../../plans/ordelo-whatsapp-aggregator/decisions.md) (S5 mechanics, S1a mechanics, live SQL).

## What changed

| Repo | Change |
| --- | --- |
| OrdeloAgent SQL | `notifications/ordelo_wa_progress.sql`: W2 retention, S5 FK retarget to `food_order`, `ORDELO_WA_WEB_OPTIN_MODE` in `ordelo_wa_progress_enabled`, 13-section header. New `ordering/ordelo_wa_profile.sql`: `ordelo_wa_profile`, `ordelo_wa_profile_check`, 10 functions, purge job |
| OrdeloAgent Python | `utils_common/ordelo_wa/profile.py` (wrapper), `/web/profile/{status,check,verify,remember,forget}` in `watomation/routers/web_hooks.py`, `progress.peer_number()` shared by both |
| restaurant-agents | `intent.py`: `saved_details` before invitation and shopping. `progress.py`: claim and reply with a 6-digit code (never logged) |
| restaurant-frontend | `components/ordelo/SavedDetails.tsx`, `CheckoutFlow.tsx` wiring, `app/api/web/profile/[action]/route.ts`, `lib/web/api.ts` `profileRequest`; WhatsApp Sales page restyled |
| Skill helpers | `chrome_order.py`: `--in WIN` (tabs, not windows) and `--stop-at-checkout`. `wa_chat.py`: `send-prefill`, `--win`, masking for `ORDELO-ME-` tokens and codes |

## Live SQL

| When (UTC) | What | Evidence |
| --- | --- | --- |
| 11:12 | W2 + S5, one transaction, applied by a guarded retry once no `pg_dump` ran | The diff was exactly: `ordelo_wa_purge()`, `destination` nullable, cron `job_ordelo_wa_purge`, `ordelo_wa_progress_enabled`, both FKs now to `food_order` (validated) |
| ~11:13 | S1a `ordering/ordelo_wa_profile.sql` | 2 tables, 10 functions, cron `job_ordelo_wa_profile_purge` (`50 3 * * *`, `postgres`, active); anon has no table or function access; `service_role` can claim |

Switch rows afterwards: `ORDELO_WA_PROGRESS_MODE` = `off`, `ORDELO_WA_PROFILE_MODE` = `off` (row inserted for the rehearsal), `ORDELO_WA_WEB_OPTIN_MODE` absent (off).

## S1a live rehearsal (live local, 11:13–11:21 UTC)

Code under test: working trees (uncommitted S1a changes) on the three `feature/ordelo-wa-agg` checkouts, hot-reloaded by uvicorn 3100, `next dev` 3000 and the peer on 3101 (peer worker restarted 11:09:21, after the edit). Meta webhook and `ORDELO_WA_APP_URL`: the tunnel.

| Step | Page or chat | Database |
| --- | --- | --- |
| `?via=wa` delivery checkout (`--stop-at-checkout`) | **Saved details** panel with **Use my saved details** | `ordelo_wa_profile_enabled` true (mode `test`, STRK) |
| Use my saved details → wa.me → one Send | Chat: "Your Ordelo code is ‹code›. Type it on the checkout page… Ordelo will never ask you for this code." | check created 11:14:32, claimed 11:15:17 |
| Code typed, Check code | "You have no saved address yet. Tick Remember…" | verified; profile created: town `orpington`, postcode BR6 6DN, version 1 |
| House number, **Remember** ticked, Continue to review | Review page (no payment) | profile version 2; address has street/town/postcode, **no instructions, no coordinates**. Unpaid review draft **STRK-MEEQ-25** |
| Second `?via=wa` checkout (new basket, new tab) | Panel shows only **Use my saved details**: nothing revealed before its own check | — |
| Second check, code typed | "We filled in your saved address." Fields: `1`, Waring Drive, Orpington | check claimed 11:18:48, verified |
| **Forget my saved address** | "Your saved address is forgotten…" | address NULL, postcode kept, version 3 |
| Mode `off` (11:21) | — | `enabled` false and `read` = `not_verified` for both checkouts |

0 wrong codes across both checks. Codes and tokens were never printed: the helper copied the code from the chat to the page, and only took a code that arrived after the latest Send.

**Bug found and fixed during the run:** after Forget the checkbox's accessible name stayed "Replace…" because Chrome caches label names; the label is now keyed on the state and reads "Remember this address for next time".

## Isolated and offline evidence

- `tests/sql/test_ordelo_wa_sql.py`: 17 passed. S5: switch matrix (master off overrides; absent = off; restaurant WhatsApp orders and mixed baskets excluded), an ordinary web order's opt-in/progress/STOP writes **no** `ordelo_wa_order` and leaves `v_admin_sales_daily` and `v_ordelo_wa_sales_daily` unchanged, and upgrade from the live S4 shape (fixture `tests/sql/fixtures/ordelo_wa_progress_s4.sql`) keeps rows and is idempotent.
- `tests/sql/test_ordelo_wa_profile_sql.py`: 15 passed: lifecycle, one claimant, 5 wrong codes lock a check, expiry, **per-chat limits** (3 codes an hour, 10 a day, 10 wrong codes in 24 h lock the chat), session binding, versioned Remember/Forget with a stale tab losing, prefill only for the same full postcode, switch off refuses claim/verify/read/forget, grants, purge.
- Full `tests/sql`: 764 passed, 2 failed (the `test_restaurant_notices_script_sql` stage-0 failures that predate this work).
- Backend: `tests/utils_common/ordelo_wa/test_profile.py` 6 passed; web/sweep/progress suites 347 passed, 1 skipped.
- Peer: 42 passed. Frontend: vitest 432 passed (3 new route tests); `npm run lint` clean apart from existing `<img>` warnings; `tsc` clean outside stale `.next/types`.
- `tests/test_datamodels_standard.py`: both new and changed SQL files pass; `ordelo_wa_order.sql` and `ordelo_wa_sales.sql` still fail at HEAD (in `docs/to-do.md`).

## Limits and leftovers

- S1a recalls the **address on the checkout page** only. Recalling the last confirmed town/postcode on the storefront, before a restaurant is chosen, is not built yet (the pair is stored).
- S1a is offered only on `?via=wa` **delivery** checkouts (owner decision); collection has no address to recall.
- The webhook stays unsigned; the code sent to the chat is the ownership check. A forged claim can make Ordelo send a code to someone's chat (rate-limited per number) but never reveals anything.
- Leftovers: unpaid test drafts STRK-MEEQ-25 (and the second checkout created no order). Profile row for the owner's chat remains (address forgotten, postcode kept), purged after 12 months unused.

## Update 11:35 UTC: no control gates, and S6

**Gates removed (owner: "No control gates. Everything is live from the time I deploy.").** `ordelo_wa_progress_enabled` is now true for every web order, and `ordelo_wa_profile_enabled` for every live `?via=wa` delivery checkout. Applied to live at ~11:26 UTC; the guarded diff was exactly those two functions, with grants unchanged. A web order returns true; a restaurant WhatsApp order (SFCS-IEWO-20) returns false. The emergency stop is now an RPC revoke ([operations §3](../ordelo-wa-operations.md#3-stop-sends)). The `ORDELO_WA_PROGRESS_MODE` and `ORDELO_WA_PROFILE_MODE` rows are unused and left in place (deleting them needs approval). Isolated SQL tests were rewritten as no-switch eligibility tests.

**S6 postcode hints.** A postcode in the chat text, or a location pin (resolved by postcodes.io in the peer's new `location.py`), becomes an opaque 2-hour hint (`ordering/ordelo_wa_hint.sql`, applied to live ~11:30 UTC). The reply link is `/town?via=wa&hint=<token>`, and the landing page's postcode box opens pre-filled but unconfirmed. The postcode never goes in a URL, and nothing is saved to the profile. A hint can be read any number of times within its 2 hours, not just once, because WhatsApp link previews also fetch the page and would use up a one-use hint before the customer opens it.

| Evidence | Result |
| --- | --- |
| Isolated SQL `test_ordelo_wa_hint_sql.py` | 7 passed (create/read/expiry/purge, malformed input, grants) |
| Backend `test_hint.py` | 3 passed; `tests/utils_common/ordelo_wa` 98 passed |
| Peer | 52 passed: postcode text gets a hint and never puts the postcode in the URL; a failed hint store falls back to the plain link; pin found / not found; `location.py` with a fake client. The import rule now allows `httpx` only in `location.py` |
| Frontend | 434 passed (`lib/web/postcode-hint.test.ts`), lint clean |
| Live local, 11:31 UTC | "order BR6 6DN" in the peer chat → "…/town?via=wa&hint=‹redacted›… We've filled in BR6 6DN: check it and press Go." → the link opened as a tab: **Your postcode = BR6 6DN**, not submitted. Peer and backend logs contain neither the token nor that postcode for this run |

Not covered live: a real location pin (WhatsApp Web can't send one from automation). It is covered offline with a fake postcodes.io client.

## Update 11:50 UTC: S3 order details in the chat

Owner decisions: a linked chat may get **items, the total and the restaurant's phone**, and only after the order-page holder types a 6-digit code that Ordelo sends to that chat. A forwarded chat that never does this stays progress-only. Address and delivery code never go to the chat.

Built: `ordelo_wa_rich_check` and `ordelo_wa_rich` tables, `ordelo_wa_rich_{offer,start,claim,verify}`, details added to `ordelo_wa_status`, details purged with the chat number (`notifications/ordelo_wa_progress.sql`, applied ~11:38 UTC; the guarded diff contained only those objects plus `ordelo_wa_status` and `ordelo_wa_purge`). Backend: `details_offered/start/verify` in `utils_common/ordelo_wa/progress.py`, routes `POST /web/orders/{n}/whatsapp-details[/verify]`, view flag `whatsapp_details`. The backend snapshots only `{restaurant, phone, items: [{name, quantity}], total}`. Peer: `POST /details-wake` sends the code or the one-time summary; answers include the details for unlocked chats. Frontend: a **Show order details in WhatsApp** step in `WhatsAppProgress.tsx`, plus BFF routes.

| Evidence | Result |
| --- | --- |
| Isolated SQL | `test_ordelo_wa_sql.py` 13 passed (unlock lifecycle, full-grant needed, one claim, wrong codes and lockout, 5 checks a day, non-object details refused, status details, summary sent once, STOP, purge with the destination). Full `tests/sql` 781 passed, 2 failed (the same two older harness tests) |
| Backend | `test_progress_details.py` 3 passed (snapshot has no address or prices, wake only on verified, full access needed); `tests/utils_common/ordelo_wa` 101 passed |
| Peer / frontend | Peer 53 passed; frontend 434 passed, lint and tsc clean |
| Live local, STRK-DXDW-26 (11:38–11:48 UTC) | Collection `TEST3100 × 2` `?via=wa`, simulated payment, kitchen Accept (`auto_accept`, ready 12:09). Linked with one Send. **Show order details in WhatsApp** → code in the chat (masked) → typed on the page → "Done…". The chat got the summary (items, "Total £19.00", Strikers + phone). "What have I ordered for STRK-DXDW-26?" → items, total, phone and "Your address and delivery code are on your order page." STOP → 0 active subscriptions (this also stopped the leftover STRK-ZHBB-24 subscription). The DB row's details keys are exactly items/phone/restaurant/total; 0 wrong codes |

Findings:
- The order page showed **Get updates on WhatsApp** only after a reload. The order tab was in the background then (the kitchen tab was in front), and Chrome throttles background tabs: the S1a run hit the same throttling, and in W5 a foreground window showed the button without a reload. Probably a test artifact of the tabs-in-one-window setup, not a product bug. Recheck once with the order tab in front.
- `wa_chat.py say` is unreliable while other windows take keystrokes: twice the box held interleaved text and nothing was sent. The run used clear → type → **send only if the box matches exactly**. Codes and tokens were never printed.

Leftovers: STRK-DXDW-26 ends at `pickup_confirmed` (collection, Ready not pressed). Unpaid draft STRK-MEEQ-25 from the S1a run. The Chrome run windows are closed. The owner's WhatsApp tab may need **Use here**.

## Update 12:40 UTC: chat-started orders get updates by default

Owner requirement: customers who start in the Ordelo chat are subscribed by default, without pressing **Get updates on WhatsApp**, and a forwarded link must not send updates to the original shopper. The design and its residual risk are in [decisions](../../plans/ordelo-whatsapp-aggregator/decisions.md#owner-decision--7-december-2026--chat-started-orders-get-updates-by-default). SQL `ordering/ordelo_wa_entry.sql` was applied ~12:25 UTC (new objects only). Commits: OrdeloAgent `34d791d`, restaurant-agents `1994f37`, restaurant-frontend `5c2c0ba`.

| Evidence | Result |
| --- | --- |
| Isolated SQL `test_ordelo_wa_entry_sql.py` | 7 passed: only `?via=wa` checkouts claim; the first claim wins (a forwarded link can't take it again); subscribe staged at `awaiting_payment`, so no message until payment, then `waiting_for_restaurant`; refused after the chat's 24 h, and one active chat per order; purge; grants |
| Backend | `test_entry.py` 3 passed: the WhatsApp choice is outside the idempotency fingerprint, the claim hashes the token, and a failed subscribe never loses the order (savepoint). Web, ordelo_wa and router suites 473 passed (the historical-hash test now drops the new field, as it already did `lookup_postcode`) |
| Peer / frontend | Peer 55 passed (entry token per link, hint + entry together, plain link on failure); frontend 441 passed (entry cookie route, checkout start passes the entry only for `?via=wa` and clears the cookie, the orders route forwards the choice only for chat-started checkouts) |
| Live local, STRK-RCCD-28 (12:31–12:37 UTC) | "order" in the chat → reply with `/town?via=wa&entry=‹redacted›` and "Order with this link and we'll send your order updates to this chat…". Opening it set the cookie and removed `entry` from the address bar. The `?via=wa` checkout claimed the entry (12:33:50) and showed **Send order updates to the WhatsApp chat this link came from** (ticked). Simulate payment: **no invitation and no Send**; the subscription was created at order creation. Chat: "Payment is confirmed. We're waiting for the restaurant." (12:34), then "preparing… Collection estimate: 12:39" (12:35). The order page shows "Updates for this order are going to your WhatsApp chat." STOP → 0 active subscriptions |

Notes:
- The kitchen Accept for STRK-RCCD-28 did not come from automation: Telegram Web in this Chrome profile is now logged out (QR screen). It was most likely accepted on the owner's phone.
- **S5 (ordinary order) is still not run live.** It needs a kitchen Accept within 2 minutes; without Telegram Web the order would auto-decline and send seven overwatch alerts.

## Update 12:52 UTC: S5 live, ordinary web order (STRK-RPKP-29)

The run used the owner's **l0hith** Chrome profile (`--profile-directory=Default`; the helper now always passes it). The earlier logged-out Telegram was the `byteloop (blofop)` profile.

| Step | Evidence |
| --- | --- |
| Ordinary collection order, no `?via=wa`, Simulate payment | `origin_channel=web`, test payment; **0 `ordelo_wa_order` rows** |
| Kitchen Accept (automation, kitchen tab) | `auto_accept`, ready around 13:15 |
| Order page in the foreground | **Get updates on WhatsApp** appeared within 10 s without a reload. This confirms the earlier "only after reload" was background-tab throttling, not a product bug |
| One Send from the order page | "STRK-RPKP-29 · The restaurant is preparing your order. Collection estimate: 13:15 UK time." (12:47) |
| Kitchen Ready | Delivery row `ready_for_collection`, `accepted` at 12:48:00; chat: "Your order is ready to collect." |
| Sales | `v_ordelo_wa_sales_daily` takeaway count still 4 (the four `?via=wa` orders); the order is in `v_admin_orders` (restaurant credit) |
| STOP | "Done…" (12:52); 0 active subscriptions |

Leftovers: STRK-RPKP-29 and STRK-RCCD-28 end at `pickup_confirmed` (collections; RPKP has `ready_at`). Chrome run windows are closed.
