# Ordelo WhatsApp aggregator

Research checkpoint · 5 December 2026 · branch `feature/ordelo-wa-agg` in all three repositories. Source revisions: OrdeloAgent `3db0a509`, restaurant-agents `df128c4a`, restaurant-frontend `290388f4`. These findings describe the checkouts. Deployed configuration and live customer journeys were outside this analysis.

## Decisions from the owner

1. The aggregator has no restaurant reference. A sale by SFCS retains SFCS for the order, pricing, kitchen, payment and dispatch.
2. The first release priority is ordering from the new WhatsApp conversation through the existing Ordelo storefront. Town and postcode are optional. Location sharing and address capture may follow. Status-page subscription for an independently placed web order is secondary.
3. **Automatic WhatsApp progress is required for orders started from the Ordelo chat.** The owner confirmed this during the interview. A generic town URL alone cannot meet phase one.
4. **A forwarded shopping link must not authorize the recipient to use the originating chat.** The owner corrected the earlier answer about Alice and Ben. If Ben opens Alice’s link, offer “Start a new order”. Ben’s order must never subscribe Alice or expose her saved location. Allow ordinary web ordering from the fresh start.

5. **Minimise customer effort.** The owner delegated the verification choice. The selected design remembers a browser after one WhatsApp confirmation. Test the app-to-browser round trip on real phones before treating the experience as verified.

## Existing paths and design pressure

| Customer journey | Checkout and restaurant | Customer updates |
|---|---|---|
| Direct restaurant chat | Restaurant-specific link carries recipient, thread, mode and minimum. Thread belongs to that restaurant app. | Existing restaurant callback and conversation rules. |
| Ordelo web today | Town → restaurant → web checkout. Checkout writes `origin_channel=web`, `storefront=ordelo`, W-id and web thread. | Order status page reads durable customer events. |
| Proposed Ordelo chat entry | Same web flow, with a durable association to the chat that issued the shopping link. | Page plus automatic `whatsapp_agg` subscription at order creation. |
| Proposed ordinary web order with later subscription | Existing order and existing grant. | Page plus an explicit per-order subscription after the sender sends the prefilled message. |

The glossary already defines origin channel, storefront, subscription, customer event and order access grant. “WhatsApp order” alone cannot select a callback. Recommendation pending approval: retain the existing web checkout semantics and record WhatsApp entry separately. Preserve this provenance for reporting. Setting the old origin to WhatsApp would also select direct restaurant behavior in existing callers. Inspect [web checkout](../../utils_common/web_ordering/web_checkout.py), [customer notifier](../../utils_common/notify/customer_notifier.py), [ADR 0003](../../docs/adr/0003-web-orders-never-reach-restaurant-apps.md) and [glossary](../../GLOSSARY.md).

The [earlier plan](../ordelo-agg-plan-cc.md) already records D15 (one notifier), D20 (same storefront and offers), D24 (no checkout phone) and D27 (web orders skip restaurant apps). Its R4 put tracking first. The owner now wants entry first, including automatic updates. Q15’s phone-match approach has no input. [ADR 0016](../../docs/adr/0016-orders-are-found-by-postcode-and-unlocked-by-house.md) governs lookup today. Neither a recovered page nor possession of a shopping link establishes the identity of the purchasing person.

## Candidate release sequence

**1. Chat entry and shopping link.** Use a dedicated Ordelo WhatsApp identity. An incoming conversation can issue an opaque, expiring shopping reference with a server-side link creator and optional town/postcode. Possession alone establishes no identity. Proposed proof: the browser starts a short-lived challenge and the customer sends its challenge text to Ordelo from the original WhatsApp account. Ordelo matches the authenticated inbound sender and challenge to the issuing chat and browser. Only the verified browser receives the shopping context and clean town URL. A different sender or unverified visitor can start fresh immediately. A first-click-wins link cannot distinguish Ben from Alice. Link previews must not consume the reference or subscribe anyone. Avoid global browser attribution across unrelated tabs, subsequent direct visits or new orders. Show who will receive progress before purchase without exposing their full number. Resolve expiry, reuse and simultaneous baskets in the interview.

**First visit.** Show “Continue with WhatsApp” and “Start a new order”. Continue opens a prefilled message; Alice taps Send and returns to the same browser, which automatically resumes after confirmation. She types no code and enters no phone number. Bind the challenge to a private cookie in that browser and the chat that issued the shopping link. A failed attempt in Ben’s browser must leave Alice’s link usable.

**Return visits.** A fresh shopping link from the same verified chat goes straight to the storefront while the browser’s revocable recognition credential is valid. Scope recognition to the chat and browser. Each order still requires its own valid shopping context. An ordinary web visit does not inherit WhatsApp updates. New browsers, expired recognition and cleared cookies repeat the short confirmation. Offer a way to forget a shared browser.

**Usability checks.** Exercise iOS and Android WhatsApp, opening in an external browser, back navigation after Send, slow confirmation, and a forwarded link opened first. If WhatsApp returns the customer to a different browser, explain how to resume the original tab or start fresh. Verify that Ben can start independently in one tap without seeing Alice’s postcode or notifying her.

| Inputs from chat | Proposed landing |
|---|---|
| Neither | Existing /town chooser, with the shopping association preserved |
| Town only | Configured /town/{slug}, e.g. /town/salisbury |
| Postcode only | Validate through existing eligibility, resolve a supported town. If unavailable, keep the chooser usable. |
| Both | Use selected town and validated postcode when consistent. On disagreement present the choices before checkout. |
| Pin or address (optional) | Resolve a suggested postcode and let the customer correct it. Keep address text editable at checkout. Avoid copying the old restaurant pricing or customer record into the town flow. |

A bare postcode query has no consumer. Web eligibility already writes signed location and mode cookies, and checkout locks the approved postcode. Route chat hints through those rules; a valid postcode or nearby town alone promises no restaurant delivery. Preserve collection, closed restaurants, storefront holds and existing basket handling. See [storefront research](storefront.md).

**2. Deliver automatic updates in the primary release.** Bind the resolved original chat to the actual order as part of idempotent order creation. Persist a recoverable association if an order commits before notification setup finishes. Keep the page subscription. One customer event should reach both destinations. Add the aggregator adapter to the existing notifier, with explicit message fields per event and detail level. The current dispatcher falls through to “Channel adapter unavailable until R4” for this channel. Audit the sweep as well as publish: its current historical event × active subscription join can send old events on a late bind. Handle duplicates, restarts, failed sends, withdrawal and catch-up intentionally. A callback acknowledgement alone never establishes delivery. [Notification schema](../../ordelo_datamodels/notifications/order_notification_subscription.sql) · [ADR 0006](../../docs/adr/0006-customer-notifications-at-most-once-callbacks.md).

**3. Status-page subscription.** A private order page requests a short-lived one-use handoff grant. The prefilled message could read “I want updates for SFCS-ASDF-20. Code <one-use code>”. Sending it to Ordelo binds the authenticated inbound sender to that order; opening the link alone has no effect. Atomically check order, purpose, expiry, consumption and eligible detail level. Keep the ordinary page credential out of the message. A bare order number gives no access. The checked-in [grant schema](../../ordelo_datamodels/ordering/order_access_grant.sql) admits wa_handoff, but [current grant code](../../utils_common/web_ordering/order_access.py) issues page credentials. Confirm which page holders can initiate, number of destinations, stop/revoke rules and late-bind summary.

**4. Hosting and release.** A peer app with its own number and webhook can own chat UX while OrdeloAgent owns subscriptions and customer events. The [restaurant runtime constitution](../../../restaurant-agents/CONSTITUTION.md) requires a real restaurant identity, one bound client and restaurant-prefixed routes. ELAS’s brand switch changes its menu choice while retaining a canonical restaurant. A fake ORDELO restaurant or a global SFCS URL override would break those assumptions. Compare a separate peer entrypoint in the workspace with an isolated OrdeloAgent-hosted receiver before choosing deployment. Verify inbound sender authenticity, message-window/template handling and delivery evidence for the new number before rollout.

## Verification and handover

Exercise direct SFCS, ordinary web, web with later subscription and chat entry for the same SFCS restaurant. Compare delivery and collection, checkout replay, two open shopping links, a forwarded link, expired context, duplicate inbound messages, same event delivered twice, a late bind and an unavailable messaging adapter. Verify destination and permitted fields, no direct restaurant callback on aggregator checkout, correct kitchen routing, web status continuity and unchanged offers and payment selection. Use fixtures and fake senders before an owner-authorized local end-to-end run. No migration was applied. Schema work for shopping context, atomic binds and recovery depends on the remaining decisions.

Resume with the owner decisions above and the two research notes. Next resolve permitted WhatsApp detail, shopping-link lifetime/reuse, conflict with a previously saved location, initial pin/address scope, runtime placement and provider delivery rules. Do not promote a proposal to an accepted ADR without recording the owner’s answer. The requested grill-with-docs wrapper exists; its referenced grilling skill was missing from the installed skills searched. The interview here uses its domain-modeling guidance and concrete scenarios directly.

**Provider requirements.** The chat interaction should clearly obtain permission for subsequent order updates and support stopping them. Outside the 24-hour customer service window only approved message templates can be used. An order event or a link click does not reset that window. [WhatsApp Business Messaging Policy](https://whatsappbusiness.com/policy/)

**Address reuse.** The restaurant app currently opens a restaurant-specific web address form. Its shared-location handler reverse-geocodes for diagnostics and does not save the result in conversation state. Reuse the resolver where suitable, then explicitly confirm and carry the postcode through web eligibility. [Address and maps guide](../../../restaurant-agents/docs/address_maps_service.md)

[Storefront evidence](storefront.md) · [Messaging evidence](messaging.md) · [Architecture candidates](architecture.html)
