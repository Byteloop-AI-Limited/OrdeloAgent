# Ordelo WhatsApp, membership and settlement

> **14 Dec 2026: Only paid, non-terminal orders retain or block a chat; unpaid checkouts are not chat orders. Checkout grace extends close due, subject to the 24-hour cap. See [ADR-0033](../../../restaurant-agents/docs/adr/0033-ordelo-unpaid-checkouts-not-chat-orders.md).**

The existing [Ordelo chat glossary](../ordelo-whatsapp-aggregator/GLOSSARY.md) defines the shopping link, chat-started order, linked chat, postcode hint and saved delivery address. These distinctions apply to the proposed extension.

**Order-page chat code check.** The customer enters a code sent to the linked Ordelo chat on the full page for that order. Passing the check establishes that the page holder controls that chat for the stated purpose.

**Delivery handover code.** The code the customer gives the rider to complete delivery of a particular order. The customer may receive it in the linked chat after the order-page chat code check and once the delivery is eligible.

**Full order-page link.** A private link that opens the full customer view for one order. The linked chat can receive it after the order-page chat code check. A holder can forward it, so its lifetime and the order it opens matter.

**Marketing consent.** A customer's explicit choice about receiving promotional WhatsApp messages from Ordelo. It applies to that brand independently of any individual order.

**Retained thread.** An Ordelo chat thread the stale-thread job keeps open because its `retain_thread` flag is set: at least one order linked to it is not yet delivered, collected or cancelled, and the sender has not sent STOP. The same rule as the restaurant agents (owner, 8 Dec 2026; replaces the A6 subscription and ordering-link rules). The idle cap overrides it.

**Chat with an order in progress.** A phone number whose current Ordelo chat thread is a retained thread. It is decided only from the chat's own state, never from order rows, so it agrees with what the chat itself treats as in progress (owner, 8 Dec 2026). A shopping link sent to such a chat cannot start a new order.
_Avoid_: active order, open order (those describe order rows)

**Idle period.** Minutes without activity after which a thread that is not retained can close: `ordelo_config` `ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES`, default 10. The peer then asks the marketing question (when due) or closes it.

**Idle cap.** 24 hours without activity. The thread closes even if it is retained, silently: no inactivity notice and no marketing question, because the customer is not expecting a message and WhatsApp's 24-hour window has passed.

**Customer's current chat thread.** The one active Ordelo chat thread for a phone number. Order updates, order details, private order links and handover codes for an order go to its destination phone's current chat thread, which is started if none is open (owner, 8 Dec 2026; replaces "the chat thread saved on the subscription").

**Order-only thread.** A chat thread started by an order update, in which the customer has not written. It starts with the order instead of a greeting and closes without the inactivity notice.

**Inactivity notice.** The fixed message sent when an idle thread the customer wrote in is closed: "We're ending this chat due to inactivity. Send us a message any time to start again."

**Bare STOP.** The message `STOP` on its own. Since ADR-0029 (D6) it gets a Yes/No card; Yes suppresses Ordelo marketing and ends the sender's current Ordelo order-progress subscriptions in one transaction (`ordelo_wa_dual_stop`). Softer requests ("stop updates") get a card that stops order updates only. A marketing-card No affects marketing only. [Consent and STOP](marketing-consent.md#capture-and-opt-out-plan)

**Member.** A shopper with an optional Ordelo account. In the approved future offering, members sign in by email code and can keep a private history of eligible orders they explicitly claim.

**History claim.** An authenticated buyer’s explicit choice to associate one eligible web order placed in their browser with their member account.

**Verified chat connection.** A link between a member account and an Ordelo chat after the customer proves control of both. It is independent of any one order’s subscription or chat proof.

**Sales credit.** The party to which a sale’s item gross and order count are attributed. A restaurant can fulfil an order credited to Ordelo.

**Merchant cut.** The amount due to the fulfilling restaurant under the terms applying to that order. A future change in the cut has an effective time.

**Merchant transfer.** Movement of money into the restaurant’s connected Stripe account.

**Bank payout.** Movement from a connected account to its bank. A payout can combine several orders, fees and adjustments. Finance can attribute a share of a bank payout to one order when provider records show the allocation.
