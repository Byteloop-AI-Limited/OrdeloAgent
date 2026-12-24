---
status: accepted; code merged and SQL live (19 Dec 2026); revised 18 Dec 2026 after the adversarial design review
---

# ADR 0025: Web checkout captures customer contact, and the W-id stays the customer key

On 18 December 2026 the owner reversed the "no name and no phone" part of [ADR 0005](0005-web-orders-use-synthetic-keys-and-no-contact.md). Restaurants need a way to reach the customer about an order. Every web order, delivery or collection, now requires a **customer contact**: a name and a phone number. Checkout explains that the restaurant may ask for it to resolve a query about this order, and that the assigned delivery rider can ask for it; otherwise nobody sees it. Any valid number is accepted, with UK as the default region. It crosses the network as `+`-prefixed E.164 and is stored as digits-only E.164, so a stored value is never re-read as a GB national number. The number is not verified.

Contact is stored in the same `customer_master` row that WhatsApp customers use: the name in `cust_name` and the phone in a new contact-phone column. The per-order **W-id stays `cust_id` and `food_order.recipient`**. The typed phone is contact data. It is never a customer key, an account identity or permission to message the customer. It does not change which chat receives order updates, which customer row is written, decline routing or delivery-code permission.

The contact travels on the **create-order request** and is validated by the backend in the same transaction that writes the order's customer row and idempotency fingerprint. There is no separate contact draft, so the contact on the order is exactly the one the customer reviewed, and an abandoned checkout leaves no contact behind.

## Considered options

- **The phone becomes `cust_id`, as for direct-storefront WhatsApp customers.** Rejected for three reasons:
  - Typing a WhatsApp customer's number would merge into that customer's row, and the two channels would overwrite each other's name and address.
  - Each order would lose its own address snapshot.
  - Order references would again be derived from the phone.

  It would also flip every guard that infers a web order from the key's shape. The restaurant-decline path, for example, would send a WhatsApp message to an unverified typed number.
- **A separate contact table.** Rejected: the owner wants the WhatsApp channel's customer model reused.

## Consequences

- Code must not infer reachability from the shape of the customer key (`isdigit`, `is_web_customer_key`, `cust_name ≠ cust_id`). It asks one customer-contact projection instead (`order_customer_contact`).
- A WhatsApp customer key is opaque. Meta's business-scoped user IDs (BSUIDs) mean a WhatsApp user may be identified without a phone number. `cust_phone` is therefore never copied from `wa_id` by assumption. Treating a digit-shaped WhatsApp key as the phone is one transitional rule inside the projection, so that it can be removed in one place.
- The rider's Contact Customer tool sends the web customer's name and phone for the assigned delivery.
- On a chat-started checkout, the phone field is prefilled with the verified chat number and can be edited. A forwarded shopping link therefore shows that number, the same accepted risk as saved details ([restaurant-agents ADR 0031](../../../restaurant-agents/docs/adr/0031-ordelo-claimed-link-proves-chat-for-saved-details.md)).
- Saved details remember name and phone together with the address, under the existing WhatsApp proofs. Collection checkouts get a contact-only path; remembering a contact never discards a saved delivery address.
- Future membership (email-code sign-in) attaches orders by explicit claim only. A matching phone never merges or identifies an account.
- **Release blocker:** `customer_master` has RLS off with default anon and authenticated grants. Raw reads and writes must be restricted, with every required server caller preserved, **before the first real contact is written**. The fulfilment summaries (`delivery_summary`, `takeaway_summary`) are also readable with the anon key, so for web orders they keep the W-id placeholder in `customer_name`. The real name stays only in the protected customer row.
- Rider job offers, which go to several riders before one accepts, show the full delivery postcode and street address, never the name. The contact lookup for the rider checks the current assignment. A WhatsApp contact card for a checkout phone carries no `wa_id`, because a typed number is not a known WhatsApp identity.
- Retention is defined separately for the per-order contact, the opted-in saved-details profile and the reveal audit. Name and phone are deleted together.
