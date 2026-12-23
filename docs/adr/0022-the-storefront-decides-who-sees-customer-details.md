---
status: accepted; amended by ADR 0026 (2026-12-18) for Ordelo customer contact
---

# The storefront decides who sees customer details

Decision: 10 December 2026. A customer who orders through the **Ordelo storefront** is Ordelo's customer and a
data asset; a customer who orders through a restaurant's **direct storefront** (its own WhatsApp agent, e.g. SFCS,
BNAT, ELAI) is the restaurant's. Restaurants see customer details only for direct-storefront orders. The rule
keys on `food_order.storefront`, never on `origin_channel`: plain web checkout and checkout reached from the Ordelo
WhatsApp aggregator are both `storefront = 'ordelo'` today, and a future restaurant-branded web page (`web` +
`direct`) or an Ordelo WhatsApp ordering line (`whatsapp` + `ordelo`) must fall on the correct side by ownership,
not by how the order arrived. A missing or unknown storefront is treated as Ordelo (fail closed).

For Ordelo-storefront orders, on **every restaurant-facing surface** (WhatsApp and Telegram kitchen receipts and
their callback payloads, the `/manage` rest-admin dashboard, printed receipts and fallback PDFs):

- no customer phone number and no street address;
- the customer is shown only by the order's customer identifier (the random W-id, or a name if one exists, never a
  phone number) and the **outward postcode** of the delivery address (e.g. `BR6`); delivery orders add a line
  saying an Ordelo rider delivers;
- notes carry only the customer's kitchen note; delivery instructions and the pin note are withheld from the
  restaurant and go to the rider instead: the rider job card shows the order's notes minus the kitchen note
  (`ordelo/rider_messaging/job_card.py` `rider_note`). Before 11 December 2026 nothing on the rider side read
  `food_order.notes`, so the kitchen receipt had been the only path for delivery instructions (history in
  the [release report](../releases/verify-storefront-privacy-alerts-live-orders-2026-12-11.md));
- a collection is handed over against the **order number** alone; the collection confirmation code stays an
  internal number because customers are never shown it.

The rule is enforced where data leaves the database for restaurants (receipt snapshot, dashboard view), not only
in message text. Direct-storefront orders are unchanged.

## Considered options

- **Key on origin channel** (web hides, WhatsApp shows). Rejected: it describes how an order arrived, not who owns
  the customer, and inverts for a restaurant web page or an Ordelo WhatsApp line.
- **Hide all notes.** Rejected: allergy and preparation notes must reach the kitchen.
- **Show the collection code to the customer for handover.** Deferred; order number is enough for launch.
- **"Ordelo customer" placeholder instead of the identifier.** Rejected by the owner in favour of the identifier
  plus outward postcode.

## Consequences

Messages and printed receipts sent before this change are not remediated. Free-text kitchen notes and item
modifications are not scrubbed, so a customer can still type contact details into them. Order references derived
from a phone number still embed part of it; this is a known, deferred gap.
