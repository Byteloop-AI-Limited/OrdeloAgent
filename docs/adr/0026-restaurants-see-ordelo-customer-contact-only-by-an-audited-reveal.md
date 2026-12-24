---
status: accepted; code merged and SQL live (19 Dec 2026); revised 18 Dec 2026 after the adversarial design review
---

# ADR 0026: Restaurants see an Ordelo customer's contact only through an audited reveal

On 18 December 2026 the owner amended [ADR 0022](0022-the-storefront-decides-who-sees-customer-details.md) for Ordelo-storefront orders. Restaurants may now reach these customers, but only on request. The Telegram kitchen receipt never shows the customer contact in its body. It carries a **Contact customer** button. Tapping it is a **contact reveal**: the name and phone are sent privately to the admin who tapped, and the database records who asked and when. A reveal is allowed once a kitchen receipt for the order has been sent, until 24 hours after the order is completed, cancelled or declined. A rider withdrawing while the order continues does not start that clock. An order whose terminal time is unknown is refused, never treated as open. Afterwards the button replies that the contact is no longer available.

For Ordelo orders the receipt body and the `/manage` dashboard show only the outward delivery postcode (with the Ordelo-rider line for deliveries); an Ordelo collection shows no customer line. They no longer show a name or W-id, so a stored real name does not leak through the customer label. WhatsApp kitchen receipts, printed receipts and the dashboard have no reveal. Street address and live-location links remain withheld, as ADR 0022 requires.

**Direct-storefront orders are unchanged.** A customer of the restaurant's own WhatsApp agent (for example SFCS) belongs to the restaurant, and their details are the restaurant's own data. Their receipts keep the full address and phone in the body, with no button.

## Considered options

- **Print name and phone on every receipt.** Rejected: checkout promises that the contact is shared only when the restaurant needs to reach the customer.
- **Show the first name in the body.** Rejected in favour of postcode only.
- **Add the button to WhatsApp receipts and the dashboard too.** Not chosen for this release.

## Consequences

- The reveal is decided in SQL, like the rest of ADR 0022. The admin is authorised against the current restaurant roster on every tap, and stale buttons still meet the live window check.
- Every attempt is audited, including refusals. The audit row is written in the same transaction that returns the contact, so if it cannot be written, no contact is released. Whether the private message was then delivered is recorded separately.
- The contact goes only to the tapping admin's private chat. If that message cannot be delivered, the admin gets a private notice (the tap's own alert) and nothing falls back to the shared chat.
- The 24-hour limit governs new reveals only. It does not erase a contact already delivered in a Telegram message.
- A Telegram receipt refresh redraws existing receipts under the new body rule.
