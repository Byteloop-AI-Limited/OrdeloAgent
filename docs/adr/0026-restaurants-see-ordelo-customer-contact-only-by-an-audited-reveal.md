---
status: accepted; implementation pending
---

# ADR 0026: Restaurants see an Ordelo customer's contact only through an audited reveal

On 18 December 2026 the owner amended [ADR 0022](0022-the-storefront-decides-who-sees-customer-details.md) for Ordelo-storefront orders. Restaurants may now reach these customers, but only on request. The Telegram kitchen receipt never shows the customer contact in its body. It carries a **Contact customer** button. Tapping it is a **contact reveal**: the name and phone are sent privately to the admin who tapped, and the database records who asked and when. A reveal is allowed from the moment the receipt is sent until 24 hours after the order is completed. Afterwards the button replies that the contact is no longer available.

For Ordelo orders the receipt body and the `/manage` dashboard show only the outward postcode (with the Ordelo-rider line for deliveries). They no longer show a name or W-id, so a stored real name does not leak through the customer label. WhatsApp kitchen receipts, printed receipts and the dashboard have no reveal. Street address and live-location links remain withheld, as ADR 0022 requires.

**Direct-storefront orders are unchanged.** A customer of the restaurant's own WhatsApp agent (for example SFCS) belongs to the restaurant, and their details are the restaurant's own data. Their receipts keep the full address and phone in the body, with no button.

## Considered options

- **Print name and phone on every receipt.** Rejected: checkout promises that the contact is shared only when the restaurant needs to reach the customer.
- **Show the first name in the body.** Rejected in favour of postcode only.
- **Add the button to WhatsApp receipts and the dashboard too.** Not chosen for this release.

## Consequences

The reveal is decided in SQL, like the rest of ADR 0022, and every attempt is audited, including refusals. A Telegram receipt refresh redraws existing receipts under the new body rule.
