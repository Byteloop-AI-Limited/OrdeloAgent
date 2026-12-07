# Ordelo chat ordering and updates

Business terms for this plan, read alongside the [canonical OrdeloAgent glossary](../../GLOSSARY.md). The [6 December 2026 plain-link decision](decisions.md#owner-decision--6-december-2026-plain-shopping-link-no-entry-code) (no entry proof; anyone opening the shopping link starts a fresh order) and the [latest owner answers, 5 December 2026](decisions.md#latest-owner-answers--5-december-2026) take precedence over earlier identity, invitation and restaurant-sale attribution wording; the [accepted unchanged-payment boundary and scheduled F1 review](finance-review.md#accepted-boundary-and-schedule) distinguish reporting credit from proceeds; the final single-Send J4 decision supersedes extra-proof proposals in the [unsigned-entry comparison](unsigned-entry.md).

**Shopping link**:
A plain link from Ordelo chat to the existing storefront town page, marked as a WhatsApp entry, to choose food and place a fresh order. It carries no identity, so anyone opening it, including someone it was forwarded to, starts their own order; it gives no chat association, saved details or access to existing orders.
_Avoid_: order-update invitation, private order-page link

**Verified originating chat**:
The Ordelo conversation an order has been linked to for updates (since 6 December, by a linking step after checkout, not by the shopping link), with that order association authorized. It receives updates exclusively from Ordelo WhatsApp, with direct-restaurant-style rich detail where authorized; the order is credited exclusively to Ordelo in accounting/reporting.
_Avoid_: any chat holding a link, invited update recipient

**Shareable order-update invitation**:
An invitation issued only with full access to that order page, which its holder may deliberately share. One Send with a valid invitation immediately activates that order’s progress/timing for the message’s claimed sending number, without another confirmation or proof of control. Opening alone grants nothing; updates/answers exclude private details, links, credentials and the delivery code. This is not a proved destination or buyer/profile relationship.
_Avoid_: shopping link, private order-page link

**Private order-page link**:
A link permitting someone to view one order page at the detail level of its order access grant. It is separate from an invitation to receive progress and timing in WhatsApp.
_Avoid_: order-update invitation, order number

**Fulfilment restaurant**:
The restaurant supplying the menu/pricing and doing kitchen/fulfilment work; SFCS remains this reference in SFCS-ASDF-20. For J3 this does not confer sales/reporting credit or customer WhatsApp sending.
_Avoid_: credited business, unqualified “owns the sale”

**Originating app/source**:
The customer entry service. Ordelo WhatsApp uses the app key `ORDELO_WA`, distinct from a restaurant’s own WhatsApp service. It identifies where shopping began, separately from fulfilment and reporting credit; later ordinary-web invitation opt-in does not change the original attribution.
_Avoid_: fulfilment restaurant, credited business

**Credited business**:
The sole business receiving the existing order count and existing sales Gross in accounting/reporting: Ordelo for J3, without also crediting SFCS. This changes attribution, not the Gross measure or formula, and does not rename it as proceeds or cut. Fulfilment workload and proceeds are separate: current payment path, receiving entity and existing restaurant-cut behavior stay unchanged; Ordelo credit does not mean Ordelo retains all proceeds.
_Avoid_: fulfilment restaurant, optional analytics tag

**Customer WhatsApp sender**:
The app that sends the customer’s WhatsApp updates: exclusively Ordelo for J3, addressed through that order’s subscription. SFCS customer chat is neither a fallback nor a retry path, including errors/offline cases; staff/kitchen messaging is separate.

**Inbound sender claim**:
The identity a received message says it comes from; that claim alone establishes neither control of the destination nor permission to use saved information.
_Avoid_: proved destination, verified originating chat

**Proved WhatsApp destination**:
A WhatsApp destination whose current control has been independently demonstrated for an authorized purpose. This does not establish the same historical person, ownership of an order or permission for every later message.
_Avoid_: inbound sender claim

**Returning Ordelo customer information**:
The last town and postcode confirmed for Ordelo, with a delivery address only when the customer explicitly chose to remember it. It is separate from unconfirmed hints, legacy restaurant details and individual order records.

**Ordelo shopper profile**:
The established Ordelo relationship holding a shopper's confirmed return choices, separate from restaurant customer details and order records. Having an established profile does not prove that a later holder of the same phone number is the same person.

**Saved delivery address**:
An address the customer explicitly chose to remember for future Ordelo orders, with its own postcode independent of the last confirmed town/postcode choice. Using a different address once is separate from choosing to replace or forget the saved address; forgetting ends reusable address recall.

**Guest ordering**:
Buying without signing in to a membership account. A member may also buy as a guest; membership alone does not make a guest order part of that account's history.

**Optional membership**:
A possible future signed-in relationship with Ordelo, separate from a verified chat, saved information or permission for one order. A shared invitation does not confer membership or connect accounts.
