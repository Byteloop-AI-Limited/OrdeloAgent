# One order at a time per chat, chat-link saved details: release and live local verification (8 Dec 2026)

Operations: [One order at a time and chat-link saved details](../ordelo-wa-operations.md#one-order-at-a-time-and-chat-link-saved-details).
The implementation plan (decisions D1–D7, codemap) was deleted once complete; its decisions are in the ADRs below.
ADRs: restaurant-agents `docs/adr/0030-ordelo-one-order-in-progress-per-chat.md` and
`0031-ordelo-claimed-link-proves-chat-for-saved-details.md`.

## Live SQL (production Supabase, owner approved, ~16:22 UTC)

Applied in one transaction each, `lock_timeout` 3 s, no `pg_dump` running: `ordering/ordelo_wa_entry.sql`,
`ordering/ordelo_wa_profile.sql`, `notifications/ordelo_wa_receipt.sql`,
`migrations/drop_ordelo_wa_profile_return.sql` (a no-op on live).

Checked read-only afterwards: every function in the three files matches the working tree; 9 legacy claims backfilled
into `ordelo_wa_entry_checkout`; RLS on; `anon`, `authenticated` and `service_role` cannot execute
`ordelo_wa_entry_destination` or `ordelo_wa_profile_proof` or read the claim table; no `ordelo_wa_return*` object
remains. `drift_check.py` cannot run locally (no pgvector); a targeted body comparison was used instead.

## Code under test

Uncommitted working trees on `feature/ordelo-wa-chat-agent` in OrdeloAgent, restaurant-agents and
restaurant-frontend, served by the owner's processes in Rex `RunServices` (backend :3100, storefront :3000, peer
:3101, cloudflared). Routing: `ORDELO_APP_URL`, `RESTAURANT_MENU_APP_URL` and `ORDELO_WA_APP_URL` on the test hosts;
the peer's Meta webhook reached the local peer (inbound `POST /` from Meta in the peer log); the kitchen and rider
bots pointed at the local backend from V5 on. Not deployed: a **live local** rehearsal, not a production check.

Offline before the run: SQL 165 passed (ordelo_wa), OA 298 passed, peer 231 passed, storefront 489 passed + lint +
build. Failures that also fail on a clean HEAD copy: `test_restaurant_notices_script_sql.py` (2),
`test_master_pymodels.py::test_restaurant_master_get_admins_fetches_live_column`, `test_fake_dispatch_bnat.py` (3).

## Scenarios (live local, STRK TEST3100 × 2, simulated payment, chat "Ordelo Agg")

| # | Result | Evidence |
|---|---|---|
| V1 | Pass | Tapped **Open menu** in the chat. The button used was the 14:44 link that started STRK-ZFTM-29 earlier, i.e. the bug's own link. Menu shown. Logs: storefront `entry status=clear`, backend `ordelo_wa entry_status result=clear reason=ok`, peer `ordelo_wa: entry_status result=clear`. Order **STRK-RRAQ-31** (collection). DB: a second `ordelo_wa_entry_checkout` row on the same token (`WEB-f0b6…` 14:45, `WEB-de69…` 16:47), a subscription and an `ordelo_wa_order` credit row for STRK-RRAQ-31. Chat: order summary, "waiting for the restaurant", "ready to collect at 16:52". Before this change the re-claim was refused and the order got no subscription. |
| V2 | Pass | Reopened the same link while STRK-RRAQ-31 was open: full-page "One order at a time … You already have an order in progress (STRK-RRAQ-31)", no menu. Logs: `entry status=in_progress` in all three services. `retain_thread` is shown by the peer's `in_progress` answer (it reads that flag); `/debug` was not sent (typing garbled, nothing sent). |
| V3 | Pass | With the entry cookie, `POST /api/web/checkout-sessions` (new basket, collection) on the test host: 409 `{"error":"order_in_progress","order_number":"STRK-RRAQ-31","whatsapp_url":"https://wa.me/<peer>"}`. Backend `web_checkout start refused=order_in_progress`; storefront `request.api_error status 409 order_in_progress`. DB: no `web_session_meta` row created. Run with curl rather than a second browser tab (the race needs order 1 unpaid). |
| V4 | Pass | STRK-RRAQ-31 marked ready, then collected by the owner with `restaurant_order_collected('STRK-RRAQ-31', NULL, 'manual')`; link then `clear`. Reopened the old link and placed **STRK-BPEF-32**. DB: three claim rows on one token (14:45, 16:47, 17:10), STRK-BPEF-32 has its own subscription and credit. Chat: order summary and "waiting for the restaurant" for order 2; "What is my order number?" → "Your order number is STRK-BPEF-32." Order 2 then auto-declined (STRK 2-minute timeout). |
| V5 | Pass (Forget not run) | Chat-link delivery checkout (BR6 6DN): "We filled in your saved address. You can change it for this order.", Replace and Forget offered, no code button. Ticked Replace with the same address, paid **STRK-EJUK-33**: `ordelo_wa_profile.version` 2 → 3, backend `POST /web/profile/remember 200`, no `ordelo_wa_profile_check` row (link proof). Forget was not run live because it deletes the owner's saved address; it is covered by the SQL tests. |
| V6 | Pass | Plain web delivery checkout (no `via=wa`): "Ordered with Ordelo on WhatsApp before? Get a code in WhatsApp…". "Use my saved details" opened WhatsApp with the prefilled `ORDELO-ME-` message; the chat replied with the code; entering it filled the saved address. Paid **STRK-EVGK-34**. DB: the check is claimed and verified; no claim row, **no** subscription, **no** `ordelo_wa_order` credit. EVGK-34 then auto-declined. |
| V7 | Pass | Plain web collection checkout: no Saved details panel. Stopped at checkout (no order). |
| V8 | Offline only | Fail-open is covered by offline tests (OA `test_entry_status.py`: 500, 503, bad JSON, connect error, read timeout, 2 s budget; storefront entry route: backend error → clear; peer: DB or snapshot error → 503). The live dead-port test was not run (needs a temporary `ORDELO_WA_APP_URL` change). |
| V9 | Pass | `/saved-delivery` 404; `/api/web/profile/return/start` 404 (GET and POST); no `ORDELO-RETURN`/`profile_return` in the peer source or OA `watomation`/`utils_common`; live has no `ordelo_wa_return*` object. |
| V10 | Pass | STRK-EJUK-33 (delivery): kitchen Accept in the local bot, pickup default (auto_accept, 30 min), rider lohithNwg accepted dispatch 1529, "Picked up, restaurant code" accepted, "Delivered, customer code" → dispatch `completed`, order `completed`, progress `delivered`. Chat: rider assigned (collect 17:44), picked up, delivered. |

## Findings

- **First block after a peer restart can lack the WhatsApp button.** The peer allows 0.5 s for its own number; the
  first V2 request came back without `whatsapp_url`, so the notice had no **Back to WhatsApp**. The lookup continues in
  the background and every later request had the number. Option: warm the number at peer startup.
- **The kitchen card showed no Collected button** while the kitchen bot pointed at the deployed backend: P5's Python
  is not deployed. Not part of this change.
- Typing `/debug` into WhatsApp Web interleaved with other keystrokes and left unsent text in the box (owner cleared
  it). Known `wa_chat.py say` issue in `docs/to-do.md`.

## Left as is

- Subscriptions for STRK-RRAQ-31, STRK-BPEF-32 and STRK-EJUK-33 were not stopped: all three orders are terminal, and
  a STOP "Yes" would also opt the owner's number out of marketing.
- The owner restores routing (runbook section 7), including the two bot webhooks.
- Tabs opened in the owner's Chrome window during the run were left open.
