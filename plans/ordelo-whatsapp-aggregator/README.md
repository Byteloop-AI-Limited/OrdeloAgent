# Ordelo WhatsApp aggregator

**Status · 7 December 2026: built, rehearsed on the test servers, being deployed by the owner.** All SQL is live in Supabase. Code is committed on `feature/ordelo-wa-agg` in all three repos: OrdeloAgent `d530f31`, restaurant-agents `1994f37`, restaurant-frontend `5c2c0ba`. The [end-to-end Ordelo WhatsApp plan](../ordelo-wa-conversation/README.md) covers the subsequent coordinated implementation. This page describes the earlier aggregator baseline.

Read with: [decisions](decisions.md) (owner decisions; the 7 December sections are current) · [glossary](GLOSSARY.md) · [operations runbook](../../docs/ordelo-wa-operations.md) (stop, rollback, retention, worker fencing, every database object with its caller and tests) · peer [DEPLOYMENT.md](../../../restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md) · restaurant-agents ADR-0026 (Peer Application).

## What it does

Ordelo has its own WhatsApp number, served by a peer app in restaurant-agents (`apps/ordelo_agg`, app key `ORDELO_WA`, Fly `ordelo-wa-agent`). It answers with fixed replies; there is no LLM yet.

| Feature | Customer sees | Rule |
| --- | --- | --- |
| Shopping link | Any message gets a link to the storefront (`/town/<slug>?via=wa`) | Anyone opening it, including from a forward, starts their own fresh order |
| Sales credit | — | An order placed from a `?via=wa` basket is credited to Ordelo (count and item gross). The restaurant still fulfils it, keeps it on Orders and keeps its cut. Payments are unchanged |
| Chat-started updates | Progress messages in the chat, with no extra step | The link carries an entry token. The first checkout from it links the order to that chat, unless the customer unticks "Send order updates to the WhatsApp chat this link came from" |
| Updates for any web order (S5) | **Get updates on WhatsApp** on the order page → one Send of a prefilled message | One-use, 10-minute invitation from a full order page; one active chat per order; may be forwarded; no Sales credit |
| Progress messages | Paid, accepted, pickup time and changes, ready, on its way, delivered; answers to "where is my order" | No private details. 23 h 50 m reply window; STOP ends them |
| Order details (S3) | **Show order details in WhatsApp** on the order page → code sent to the chat → type it → items, total, restaurant phone in the chat | Only after the code check |
| Saved details (S1a) | **Use my saved details** at a `?via=wa` delivery checkout → code in the chat → saved address filled in | Only after the code check, and only if its postcode matches the checkout's. Remember/Forget are explicit; kept 12 months after last use |
| Postcode hints (S6) | Send a postcode or a location pin → the link opens with the postcode pre-filled | A suggestion only; never saved; 2-hour token |
| Sales reports | Restaurant Sales exclude credited orders; sys-admin **WhatsApp Sales** shows Ordelo's | Restaurant Orders unchanged |

There are **no control switches**: everything is live once deployed (owner, 7 December). The emergency stop is an RPC revoke (operations §3).

## Where it lives

| Repo | Main files |
| --- | --- |
| OrdeloAgent SQL | `ordelo_datamodels/ordering/ordelo_wa_order.sql` (credit), `ordelo_wa_entry.sql` (chat-started updates), `ordelo_wa_hint.sql` (S6), `ordelo_wa_profile.sql` (S1a); `notifications/ordelo_wa_progress.sql` (invitations, subscriptions, delivery queue, S3 details, retention); `admin_dashboard/ordelo_wa_sales.sql` (Sales views). Overview: the "Ordelo WhatsApp chat" flow in `ordelo_datamodels/ordelo-database-guide.html` |
| OrdeloAgent Python | `utils_common/ordelo_wa/{progress,profile,hint}.py`; `utils_common/web_ordering/web_checkout.py` (credit row, entry claim and subscribe in the order transaction); routes in `watomation/routers/web_hooks.py`; progress wake from the customer outbox sweep |
| restaurant-agents | `apps/ordelo_agg/src/ordelo_wa_agent/`: `inbound.py` (replies, links with entry/hint tokens), `progress.py` (STOP, status, invitation, codes, `/progress-wake` and `/details-wake` sends), `intent.py`, `location.py` |
| restaurant-frontend | `?via=wa` basket marker and entry cookie, checkout opt-out, `SavedDetails`, `WhatsAppProgress` on the order page, WhatsApp Sales page |

## Deploy (owner)

1. SQL: nothing to apply, all live. `python scripts/datamodels/drift_check.py` confirms it.
2. Merge and deploy in order: backend (App Runner) → peer (`scripts/deploy-agent.sh --app ordelo_agg` in restaurant-agents) → frontend (Amplify). Each part is live once deployed.
3. Switch routing back to production: `ORDELO_APP_URL` = `https://rider-agent.ordelo.app`, `RESTAURANT_MENU_APP_URL` = `https://restaurant.ordelo.app`, `ORDELO_WA_APP_URL` = `https://ordelo-wa-agent.fly.dev`, the Ordelo number's Meta webhook to the Fly app, and the Telegram webhooks ([local-testing-runbook.md](../../docs/local-testing-runbook.md) §5 and §7).
4. Check each component as in operations §8, then one real-phone order (iOS or Android): message the Ordelo number, order, receive updates, STOP.

## Evidence

- [First release loop](../../docs/releases/verify-test-order-local-setup-2026-12-07-ordelo-wa.md) (STRK-UQNA-21, STRK-ZAFK-22)
- [S4 rehearsal](../../docs/releases/verify-test-order-local-setup-2026-12-07-ordelo-wa-s4.md) (STRK-HWJX-23, STRK-ZHBB-24: stop, catch-up, replay refused)
- [S5, S1a, S6, S3 and chat-started updates](../../docs/releases/ordelo-wa-s5-s1a-2026-12-07.md) (STRK-DXDW-26, STRK-RCCD-28, STRK-RPKP-29)

## Known limits and follow-ups

- No outside-window template: after 23 h 50 m a chat needs a fresh invitation. `accepted` means the provider accepted the message, not that it was delivered. Several changes during an outage arrive as one message with the newest state.
- The public webhook is unsigned, so the sender number is a claim. Codes sent to the chat protect saved and private details; progress needs only the invitation or entry token. Someone opening a forwarded, never-used shopping link can claim its updates; the checkout opt-out and STOP cover this.
- Database to-dos (owner approval needed): orphan S1 objects on live, unused `ORDELO_WA_*_MODE` config rows, and the thread-fence SQL needed before the conversational agent: [docs/to-do.md](../../docs/to-do.md) "Ordelo WhatsApp peer".
- Not built: the conversational agent, menu search, rider-near messages, Ordelo membership, and the F1 finance review ([archived](../archive/ordelo-whatsapp-aggregator/finance-review.md)).

## History

The design research, phase plans (S0–S6, F1, M1), reviews and handoffs from 5–7 December 2026 are in [plans/archive/ordelo-whatsapp-aggregator/](../archive/ordelo-whatsapp-aggregator/). They record how the design got here; where they disagree with this README or the 7 December decisions, they are superseded.
