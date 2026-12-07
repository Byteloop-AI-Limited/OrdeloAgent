# Ordelo WhatsApp, membership and settlement

The existing [Ordelo chat glossary](../ordelo-whatsapp-aggregator/GLOSSARY.md) defines the shopping link, chat-started order, linked chat, postcode hint and saved delivery address. These distinctions apply to the proposed extension.

**Order-page chat code check.** The customer enters a code sent to the linked Ordelo chat on the full page for that order. Passing the check establishes that the page holder controls that chat for the stated purpose.

**Delivery handover code.** The code the customer gives the rider to complete delivery of a particular order. The customer may receive it in the linked chat after the order-page chat code check and once the delivery is eligible.

**Full order-page link.** A private link that opens the full customer view for one order. The linked chat can receive it after the order-page chat code check. A holder can forward it, so its lifetime and the order it opens matter.

**Marketing consent.** A customer's explicit choice about receiving promotional WhatsApp messages from Ordelo. It applies to that brand independently of any individual order.

**Retained thread.** A conversation kept open while it owns an active order flow. Once its final hold is released, it can close after the idle period.

**Idle period.** The time a released conversation must remain without customer activity before Ordelo begins closing it. An eligible customer can receive the marketing question as part of that close.

**Bare STOP.** The immediate, confirmation-free command that suppresses Ordelo marketing and ends the sender’s current Ordelo order-progress subscriptions in the same transaction. A marketing-card No affects marketing only. [Consent and STOP](marketing-consent.md#capture-and-opt-out-plan)

**Member.** A shopper with an optional Ordelo account. In the approved future offering, members sign in by email code and can keep a private history of eligible orders they explicitly claim.

**History claim.** An authenticated buyer’s explicit choice to associate one eligible web order placed in their browser with their member account.

**Verified chat connection.** A link between a member account and an Ordelo chat after the customer proves control of both. It is independent of any one order’s subscription or chat proof.

**Sales credit.** The party to which a sale’s item gross and order count are attributed. A restaurant can fulfil an order credited to Ordelo.

**Merchant cut.** The amount due to the fulfilling restaurant under the terms applying to that order. A future change in the cut has an effective time.

**Merchant transfer.** Movement of money into the restaurant’s connected Stripe account.

**Bank payout.** Movement from a connected account to its bank. A payout can combine several orders, fees and adjustments. Finance can attribute a share of a bank payout to one order when provider records show the allocation.
