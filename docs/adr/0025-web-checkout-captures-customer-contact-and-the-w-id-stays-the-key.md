---
status: accepted; implementation pending
---

# ADR 0025: Web checkout captures customer contact, and the W-id stays the customer key

On 18 December 2026 the owner reversed the "no name and no phone" part of [ADR 0005](0005-web-orders-use-synthetic-keys-and-no-contact.md). Restaurants need a way to reach the customer about an order. Every web order, delivery or collection, now requires a **customer contact**: a name and a phone number. Checkout explains that the restaurant may use it to reach the customer and will see it only in that case. Any valid number is accepted, with UK as the default region, and stored as digits-only E.164 (the shape of a WhatsApp `wa_id`). The number is not verified.

Contact is stored in the same `customer_master` row that WhatsApp customers use: the name in `cust_name` and the phone in a new contact-phone column. The per-order **W-id stays `cust_id` and `food_order.recipient`**. The typed phone is contact data. It is never a customer key, an account identity or permission to message the customer.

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
- The rider's Contact Customer tool sends the web customer's name and phone for the assigned delivery. Job offers, which go to several riders before one accepts, show the full delivery postcode and never the name.
- On a chat-started checkout, the phone field is prefilled with the verified chat number and can be edited. A forwarded shopping link therefore shows that number, the same accepted risk as saved details ([restaurant-agents ADR 0031](../../../restaurant-agents/docs/adr/0031-ordelo-claimed-link-proves-chat-for-saved-details.md)).
- Saved details remember name and phone together with the address, under the existing WhatsApp proofs.
- Future membership (email-code sign-in) attaches orders by explicit claim only. A matching phone never merges or identifies an account.
- `customer_master` has RLS off with default grants. Adding phone numbers increases that exposure (tracked in `docs/to-do.md`).
