# Ordelo WhatsApp: owner decisions

What the owner decided for the Ordelo WhatsApp chat (`ORDELO_WA`), and why. Operations are in [ordelo-wa-operations.md](ordelo-wa-operations.md), terms in the [glossary](../GLOSSARY.md#ordelo-whatsapp-chat), and later decisions in the restaurant-agents ADRs [0027 to 0038](../../restaurant-agents/docs/adr/). Where two entries conflict, the later one governs, and an accepted ADR governs over this file.

Moved here on 23 December 2026 from the aggregator plan. The full register, with the superseded proposals and quotes, is in [git history](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/ordelo-whatsapp-aggregator/decisions.md).

**Changed since:** customers are no longer told to reply STOP ([ADR-0035](../../restaurant-agents/docs/adr/0035-retire-ordelo-whatsapp-stop-shortcut.md)), and unpaid checkouts do not hold a chat ([ADR-0033](../../restaurant-agents/docs/adr/0033-ordelo-unpaid-checkouts-not-chat-orders.md)).

## Still in force from 5 December 2026

- **App identity.** The chat is its own app, `ORDELO_WA`, in restaurant-agents, with its own thread namespace and `ORDELO_WA_APP_URL`. It needs no `restaurant_master` row. The restaurant named by the order prefix still cooks and delivers the order.
- **Only Ordelo messages the customer.** For an order that started in the Ordelo chat, Ordelo sends every customer WhatsApp message. The restaurant's own chat is never used, not even as a fallback or on an error.
- **Ordelo gets the Sales credit** for those orders: order count and item gross. An ordinary web order that is linked to a chat later stays credited to the restaurant.
- **Money does not change.** Same payment path, same receiving entity, same restaurant cut. Credit is reporting only. A finance review of cut, reports and refunds is separate work and is not started.
- **One Send links one order.** Only a page with full access to the order can issue the invitation. Opening it does nothing; sending it links that chat to that order for progress and timing. It gives no address, items, money, contacts, map, private links or codes.
- **The webhook is unsigned.** A sender's number is a claim, not proof. Accepted risk: a forged message can start unsolicited progress updates. Anything private needs a proof of its own (a claimed shopping link or a code sent to the chat).
- **Saved details are the customer's choice.** Offer the last confirmed town and postcode, and a delivery address only if the customer chose to save it. Never save an address from a past or current order automatically. Using another address once does not replace the saved one.
- **Guest ordering stays.** Membership is a possible later addition, separate from a linked chat, saved details and access to one order.

## Owner decision — 6 December 2026: plain shopping link, no entry code

**Accepted 6 December 2026, governs over every earlier J3 entry-proof statement in this plan.** Owner: “Remove the six-digit code because starting a new order doesn’t require proving ownership of the WhatsApp chat. The Ordelo number is a public entry point. Anyone can message it, open the shopping link, and place a fresh order using the details they provide at checkout.” Forwarding is useful: a forwarded link lets the recipient start their own order and carries no customer identity, saved details or access to existing orders. The code added friction before browsing and made the menu depend on a second message arriving. **Verification belongs where it protects something.** Follow-up choice, same day: the plain link, not an opaque attribution token.

**Accepted flow:** message Ordelo → open the link → browse → check out. Anyone opening the link starts a fresh order.

- **The link.** The peer replies with the storefront town page, `<storefront>/town/<slug>?via=wa` (or `/town?via=wa` with no recognised town). No per-message backend record, opaque reference, stored sender number, browser credential, code or challenge. The peer makes no backend call to issue it.
- **Reporting credit.** `via=wa` is the J3 entry marker that S2 carries to order creation for the accepted exclusive Ordelo reporting credit. It is not authentication: anyone can add it, and the only effect is that order’s reporting bucket. Payee, payment path and cut are unchanged (finance answer above), so nobody gains from adding it. A forwarded link also credits Ordelo, which is intended.
- **Verification moves to the step it protects**, each decided in its own phase:
  - **Saved details (S1a).** Recall of a confirmed town/postcode or remembered address, and Save/Replace/Forget, need ownership of the chat checked at that step. Mechanism open.
  - **Private existing orders.** Unchanged: the existing order-page grants.
  - **Linking an order to a WhatsApp chat for updates (S2/S3).** The order no longer carries a chat at checkout, so the order is linked afterwards, for example by a “Get updates on WhatsApp” prefilled message from the order page, as in the accepted J4 one-Send flow. Whether rich J3 updates and answers need an ownership check at that step is open.
- **Supersedes:** the J3 Continue/code/browser-proof protocol (README “Proof for each new context”, roadmap “J3 proposal remains distinct”, unsigned-entry J3 steps 1–2, the S1 challenge deliverables and the 6 December “fresh proof for a new context” correction); the decision-3 note “a generic town link is insufficient” (automatic updates still require a link to the chat, now made after checkout); the “Ben opens Alice’s link in her recognised browser” acceptance case (Ben simply starts his own fresh order); and the S1 ORDELO_WA peer-command claim (`shopping_claim.issue`) and backend→peer code delivery.
- **Unchanged:** unsigned public webhook; `ORDELO_WA` peer home and key; exclusive Ordelo J3 sending and reporting credit; payments/cut; J4 single-Send; returning-customer recall *content* (now gated at the recall step); STOP; guest checkout.

## Owner decision · 7 December 2026 · progress only for the current release

> Superseded later the same day: the owner added saved details (S1a) and order details in the chat (S3), both behind a code sent to the chat. See the sections below for that baseline and the [current combined release](../plans/ordelo-wa-conversation/README.md) for its successor.

The owner chose to keep private details on the order page. A single WhatsApp Send from a full-order-page invitation enables progress and timing in that chat. The shop link remains public. Do not add rich order answers, saved-address access or an ownership challenge to this release. See the implementation handoff (archived plan) for source, database and rehearsal state.

## Owner decisions · 7 December 2026 · S4 release

Collected in one question in the S4 release session (s4-release-handoff.md (archived plan) section 5).

| Decision | Answer |
| --- | --- |
| Retention (W2) | The recommended defaults: clear `ordelo_wa_subscription.destination` 30 days after `stopped_at` or `expires_at`; delete invitations 7 days after they expire (used ones expire 10 minutes after issue too); keep `ordelo_wa_delivery` for 90 days; keep `ordelo_wa_order` with the order. Implemented as `ordelo_wa_purge()` plus pg_cron `job_ordelo_wa_purge` in `notifications/ordelo_wa_progress.sql`. Since ADR-0029 (7 December 2026) `ordelo_wa_delivery` and its `ordelo_wa_stage_progress` / `ordelo_wa_claim` / `ordelo_wa_finish` RPCs are dropped (`migrations/ordelo_wa_order_event_cleanup.sql`); their replacement `ordelo_wa_order_event` is purged by `ordelo_wa_purge()` after the same 90 days. |
| Merge path and deploy order (W4) | The owner merges and deploys. The agent records the commit each component runs and verifies each deploy afterwards. |
| Outside-window template | Not in this release. The limit is documented in [docs/ordelo-wa-operations.md](ordelo-wa-operations.md). |
| Real-device iOS and Android check | The owner does one on their own phone during W6. |
| Orphan S1 objects (`docs/to-do.md`) | Separate approval, not part of this release. |

## Owner answers · 7 December 2026 · after the S4 local rehearsal

- The 10:09:27 Send on STRK-HWJX-23 was pressed by the owner. Exactly one Send happened.
- W5.5: WhatsApp Sales shows the right data, but the page had no formatting. It was restyled to match Rider Payouts (restaurant-frontend `app/sys-admin/ordelo-wa-sales/page.tsx`).
- The owner stopped the `pg_dump` sessions at their end. The live sessions still lingered, and the `postgres` role cannot terminate `supabase_admin` backends, so the W2 apply waits behind a guarded retry.
- **No deploy yet.** The owner wants more features finished before the release, tested on the tunnelled test servers. Order: **S5** web-order opt-in, then **S1a** saved details, then **S6** chat location, then **S3** rich updates and answers. W4, W6 and W7 wait until then.
- **S5 mechanics (7 Dec):** one active chat per order, as in S4 (a forwarded unused invitation binds whoever Sends first; STOP frees the order). Invitation lifetime stays 10 minutes. Ordinary web orders get their own switch, `ORDELO_WA_WEB_OPTIN_MODE` (off/test/on), under the master `ORDELO_WA_PROGRESS_MODE`. Opting in never writes Ordelo credit.
- **S1a mechanics (7 Dec):** (1) ownership check = **code back in the chat**. The customer Sends a prefilled message from the checkout page, Ordelo replies in that chat with a 6-digit code, and the customer types it on the page. The webhook stays unsigned (ADR 0022 unchanged), and a forger never sees the code. (2) Storage = a **dedicated `ordelo_wa_profile` table** (service-role-only RPCs, retention purge), not `customer_master` scoped rows; legacy phone/W rows stay untouched. (3) Offered only on **`?via=wa` baskets**, so the code reply is always inside the 24-hour window and needs no template.
- **Live SQL (7 Dec, owner-approved):** W2 retention plus S5 applied to live at 11:12 UTC in one transaction, after the backups ended; the live diff was exactly the six expected objects. S1a (`ordering/ordelo_wa_profile.sql`) applied at about 11:13 UTC. Profile retention: **12 months after last use**; checks are deleted after 1 day. Every new switch (`ORDELO_WA_WEB_OPTIN_MODE`, `ORDELO_WA_PROFILE_MODE`) is absent, which means off.

## Owner decision · 7 December 2026 · no control gates

"I dont want these control gates. I want to go live with this… Everything is live from the time I deploy. No control gates." So `ORDELO_WA_PROGRESS_MODE`, `ORDELO_WA_WEB_OPTIN_MODE` and `ORDELO_WA_PROFILE_MODE` are no longer read. `ordelo_wa_progress_enabled` is true for every web order, and `ordelo_wa_profile_enabled` for every live `?via=wa` delivery checkout. W7's "set the mode to `on`" step no longer exists. The emergency stop is now an RPC revoke, an owner action documented in `docs/ordelo-wa-operations.md` §3, or a peer, webhook or frontend rollback. The existing `ORDELO_WA_PROGRESS_MODE` and `ORDELO_WA_PROFILE_MODE` rows are unused; deleting them needs separate approval.
- **S6 (7 Dec, owner approved as proposed):** a postcode in the chat, or a location pin resolved by postcodes.io, gives an opaque 2-hour hint link; the storefront postcode box opens pre-filled but unconfirmed; nothing is saved to the profile. The hint can be read several times within its lifetime (link previews fetch the page). Applied to live ~11:30 UTC.
- **S3 (7 Dec, owner):** a linked chat may get **items, the total and the restaurant phone** (not the address, delivery code or rider map), and only after the order-page holder types a code Ordelo sends to that chat; other chats stay progress-only. Applied to live ~11:38 UTC.

## Owner decision · 7 December 2026 · chat-started orders get updates by default

"Customers who message the conversational agent … are subscribed for updates by default. They don't need 'Get updates on WhatsApp'." A forwarded link must still let the recipient place their own order without sending updates to the original shopper.

Mechanism (`ordering/ordelo_wa_entry.sql`, live ~12:25 UTC):
- Every shopping link carries an opaque **entry** token for the chat that asked for it.
- The storefront page's script stores the token in a cookie. Link previews run no script, so they never hold it.
- The **first** `?via=wa` checkout started with that cookie claims the entry. A later opener of a forwarded link gets nothing.
- Order creation subscribes the chat in the same transaction as the credit row. The subscription is staged at the current state, so an unpaid draft never messages; the first message is the payment confirmation.
- Checkout shows "Send order updates to the WhatsApp chat this link came from" (on by default), so someone else can untick it. The order page then shows "Updates are going to your WhatsApp chat" instead of the button.

Residual risk: someone who opens a forwarded link that was never used can claim it. The opt-out and STOP cover that case. Order details (S3) still need the code check.

## Owner decisions · 8 December 2026 · one order at a time, chat-link saved details

Bug that prompted it: a customer reopened an old "Open menu" link while `STRK-ZFTM-29` was in progress and placed `CRDO-YNPY-30`; the first-wins entry claim gave the second order no subscription, so the chat never learned about it.

- **One order in progress per chat** ([ADR-0030](../../restaurant-agents/docs/adr/0030-ordelo-one-order-in-progress-per-chat.md)). While the chat's current thread is retained (`retain_thread`), its shopping link shows "One order at a time" and checkout start is refused. Decided from the chat agent's state only; fails open.
- **Every checkout claims the link** during its 24 hours, replacing "the first `?via=wa` checkout claims the entry" above. Each order subscribes the chat.
- **A claimed link proves the chat for saved details** ([ADR-0031](../../restaurant-agents/docs/adr/0031-ordelo-claimed-link-proves-chat-for-saved-details.md)): no code on chat-link delivery checkouts; every other delivery checkout gets the code option. Forwarded-link exposure of the saved address is accepted.
- **The pre-checkout `profile_return` preflight is retired** before going live.

Live SQL and verification: [release report](releases/in-progress-block-and-saved-details-2026-12-08.md).
