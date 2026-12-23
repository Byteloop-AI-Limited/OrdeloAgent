# Ordelo ordering and delivery

Shared language for orders, customer progress, operational communication and service routing. See the [alerts and notifications guide](docs/alerts-and-notifications.md) for message flows and delivery guarantees.

## Service identities and routing

Use these names in operational requests, status reports and handoffs. The `ordelo_env` targets below match the [service registry](config/environments.yaml). See [AGENTS.md](AGENTS.md#service-identities) for the owning projects and entry points.

| Preferred name | Also known as | `ordelo_env` target | What it identifies |
| --- | --- | --- | --- |
| **Ordelo app URL** | `ordelo_api`, Ordelo backend, rider agent | `ordelo_api` | The OrdeloAgent HTTP base URL stored in `ordelo_config.ORDELO_APP_URL`. |
| **rider-waba** | Main WhatsApp, Bloop WhatsApp, former target `waba` | `ordelo-backend` | The inbound webhook for the rider/main WhatsApp number, served by OrdeloAgent. |
| **ordelo-customer waba** | `ordelo-agg-waba`, Ordelo customer agent | `ordelo_wa_api` | The customer agent's HTTP base URL stored in `ordelo_config.ORDELO_WA_APP_URL`. |
| **Ordelo customer WhatsApp webhook** | Customer WABA webhook, Meta callback | `ordelo_agg_waba` | The inbound Meta callback for the Ordelo customer WhatsApp number, served by the same `ordelo-wa-agent` app. |

The Ordelo app URL and rider-waba are independently switched routes on the same service. The name **Ordelo backend** refers to the Ordelo app URL, while the exact CLI target `ordelo-backend` selects rider-waba. For a request to switch **ordelo-customer waba**, **ordelo-agg-waba** or the **Ordelo customer agent**, use `ordelo_wa_api`. When the request explicitly names the Meta webhook, use `ordelo_agg_waba`.

**Service routing**:
Which host, test or prod, each shared address points to: the app URLs, the WhatsApp webhooks and the Telegram webhooks. It is separate from restaurant mode; one can be on test while the other is not.
_Avoid_: environment (alone), test mode, restaurant mode

**Ordelo stack**:
The seven service routes that together make Ordelo run on one side: the Ordelo app URL, the restaurant frontend, the ordelo-customer waba and its Meta webhook, rider-waba and both Telegram bots. The restaurants' own agents are not part of it.
_Avoid_: all services, everything

**Test host**:
A public address served from a developer's machine. It stops answering when that machine is off.
_Avoid_: test server, staging

**Control host**:
The fixed prod backend from which service routing and restaurant mode are switched and watched. No switch can move it (proposed, [ADR 0027](docs/adr/0027-environment-control-runs-on-a-fixed-control-host.md)).
_Avoid_: Ordelo app URL (which a switch does move)

**Drift**:
A service route or restaurant mode that differs from the last switch that took effect. A refused switch is not drift.
_Avoid_: on test, unhealthy

## Orders and participants

**Order**:
A customer's request for food from one restaurant, fulfilled by delivery or collection.
_Avoid_: transaction, conversation

**Origin channel**:
The way an order was placed: WhatsApp or web. Following the order elsewhere does not change its origin.
_Avoid_: channel without qualification

**Storefront**:
The seller-facing identity and terms under which an order is placed, such as Ordelo or a restaurant's direct offering. The storefront decides who owns the customer relationship, and therefore whether the restaurant may see customer details: an Ordelo-storefront customer is Ordelo's, a direct-storefront customer is the restaurant's. How the order was placed never decides this.
_Avoid_: origin channel

**Customer ownership**:
Which party holds an order's customer as its own relationship and data: Ordelo for the Ordelo storefront, the restaurant for its direct storefront. Customer details are shared with the restaurant only when it owns the customer.
_Avoid_: origin channel, customer contact

**Collection**:
Fulfilment in which the customer collects food from the restaurant. Takeaway is the existing internal name for this mode.
_Avoid_: pickup when the collector could be either customer or rider

**Rider**:
A person who can be offered delivery work or is carrying out a delivery. Use **assigned rider** or **inflight rider** for the rider currently on an active delivery.
_Avoid_: customer, restaurant admin

**Restaurant admin**:
A person authorized to confirm orders and manage preparation for a restaurant.
_Avoid_: restaurant app

**Restaurant acknowledgement**:
The first valid accept or decline response by a restaurant admin to an order requiring manual confirmation. It is distinct from a message being sent or read, a timeout fallback, and the later choice of pickup time.
_Avoid_: notification delivery, timeout auto-accept

**Restaurant app**:
A restaurant's customer-facing WhatsApp conversation service. It is distinct from the people operating the kitchen.
_Avoid_: restaurant admin, kitchen

**Overwatch**:
The operations audience responsible for monitoring fulfilment and investigating escalations. Membership also gives access to the system dashboard, never restaurant rights.
_Avoid_: all admins, restaurant staff

**Human takeover**:
An Overwatch member takes responsibility for a customer conversation and replies personally. Alerting Overwatch alone does not constitute a takeover.

**Overwatch rider**:
A rider who is also a member of overwatch. Membership does not by itself establish availability for a delivery.
_Avoid_: every operations contact, the ordering customer

## Events and communication

**Final progress**: An order's progress once delivered, collected or cancelled. The chat binding freezes its status and reason at staging; for a cancelled order only, the payment outcome may still move forward.

**Order event**:
A fact about an order's lifecycle, such as payment authorization or food collection. A fact exists independently of whether anyone has been told about it.
_Avoid_: message, alert

**Customer event**:
An order event selected for customer progress, such as rider assignment or readiness for collection. One customer event can inform several customer-facing updates.
_Avoid_: notification record, message

**Customer notification**:
An order update presented or communicated to a customer. Its presence does not prove that the customer has read it.
_Avoid_: customer event when referring to the communication

**Customer notifier**:
The responsibility that records customer events and routes their customer-facing updates to the intended destinations.
_Avoid_: all-alerts service

**Notification subscription**:
An instruction to make one order's customer updates available at a particular destination and detail level. It is distinct from the order's origin and from marketing consent.
_Avoid_: origin channel, opt-in

**Order progress**:
The single customer-facing status of an order, derived from its order events, together with the times a customer can act on. The order status page shows it when opened; the Ordelo chat is told when it changes. Both show the same value.
_Avoid_: display status, milestone, chat status

**Order status page**:
A private customer view of an order's current progress, payment evidence and update history.
_Avoid_: push message, payment authority

**Operational notice**:
A message informing a rider, restaurant admin or overwatch of an order or service fact, without necessarily asking for corrective action.
_Avoid_: customer event

**Operational alert**:
A communication asking a rider, restaurant admin or overwatch to attend to a condition such as a late pickup or unresolved payment.
_Avoid_: every order update

**Order-event notice**:
An operational notice about a particular order, such as its becoming inflight or being collected. It is separate from the customer-facing account of the same fact.
_Avoid_: customer notification, error alert when no error occurred

**Rider timing alert**:
An operational alert about collection or delivery progress relative to the scheduled pickup time. Its audience may be the rider, restaurant admins or overwatch.
_Avoid_: rider-only alert, pickup-only alert

**Alert checkpoint**:
A scheduled opportunity to raise a timing alert for one assignment, phase and audience.
_Avoid_: message delivery confirmation

**Alert offset**:
The signed number of minutes before or after the scheduled pickup time at which an alert checkpoint becomes due.
_Avoid_: minutes since actual collection

**Alert phase**:
The leg of fulfilment an alert concerns: awaiting pickup or picked up and awaiting delivery.
_Avoid_: notification status

**Alert audience**:
The people intended to receive an operational alert: rider, restaurant admins or overwatch.
_Avoid_: origin channel

**Restaurant-app callback**:
A communication asking the customer-facing restaurant app to process an order or customer update.
_Avoid_: restaurant phone call, admin message

**Customer support call**:
A telephone conversation initiated by the customer to seek help from the restaurant.
_Avoid_: restaurant-app callback

**Feedback notification**:
A communication conveying a customer's feedback or complaint to the restaurant's admins.
_Avoid_: order progress event

## Visibility and money

**Test order**:
An order designated for simulated payment and testing. Restaurant staff should recognise it on the receipt and should not prepare its food.
_Avoid_: live customer order, free order

**Test item**:
A normal priced order item that designates the whole order as a test order and remains visible on its receipt.
_Avoid_: hidden flag, discount, free marker

**Test payment**:
A simulated payment for testing that does not move real customer money.
_Avoid_: payment authorization when the environment is unspecified

**Live payment**:
A payment that can authorize, charge or return real customer money.
_Avoid_: web payment, production order when referring only to money

**Detail level**:
How much of an order a grant permits someone to see. **Full** can include the customer delivery confirmation code, **recovered** includes private order details with the code withheld, and **status-only** limits access to basic progress.
_Avoid_: proof of ownership

**Order access grant**:
Permission to view a particular order, carried by a private credential. Knowing an order reference is not such permission.
_Avoid_: order number, customer identity

**Payment authorization**:
Approval to hold funds for an order before they are charged.
_Avoid_: capture, payment release

**Payment capture**:
Charging funds that were previously authorized.
_Avoid_: authorization, payment-complete event

**Payment release**:
Ending an uncaptured authorization so its hold can be removed.
_Avoid_: refund

**Payment refund**:
Returning money after it has been charged.
_Avoid_: payment release

**Pickup-time boundary**:
The point at which a collection order first receives its scheduled pickup time.
_Avoid_: actual collection time

**Reconciliation**:
Establishing what happened when recorded order or payment outcomes are missing, ambiguous or inconsistent.
_Avoid_: automatic retry

## Communication outcomes

**Callback accepted**:
The recipient system has acknowledged a communication request. Work promised by that acknowledgment may still be pending.
_Avoid_: message delivered

**Message sent**:
The messaging sender has accepted the outbound message request for an intended recipient. This alone does not establish receipt or reading by that person.
_Avoid_: callback accepted, message delivered

**Message delivered**:
The communication has reached the intended recipient's messaging endpoint, supported by delivery confirmation. It is distinct from the food order being delivered and from the message being read.
_Avoid_: scheduled, sent, order delivered

**Message read**:
The recipient has read a message, supported by read confirmation. A delivered message is not necessarily a read message.
_Avoid_: sent, delivered

## Acceptance, identity and checkout

**Configured auto-accept**:
A restaurant policy that accepts new orders without asking staff to confirm each one.
_Avoid_: timeout auto-accept

**Timeout auto-accept**:
Acceptance with a default pickup time after the restaurant confirmation deadline or the grace period for an admin who already accepted and still needs to set a time.
_Avoid_: configured auto-accept

**Configured-auto order**:
An order created under a restaurant's configured auto-accept policy. Its original acceptance basis does not change when the restaurant later changes its policy.
_Avoid_: every auto-accepted order

**Delivery progress**:
The order's actual fulfilment position: awaiting rider pickup, picked up and awaiting delivery, no longer in progress, or not currently verifiable.
_Avoid_: conversation state, alert outcome

**Web order**:
An order placed through the web origin channel. Its customer-facing progress is distinct from the restaurant's own WhatsApp customer conversation.
_Avoid_: every order with a browser menu

**Customer key**:
The identifier linking an order to its customer-side records. It is not necessarily a way to contact the customer.
_Avoid_: phone number in every context

**Web customer key**:
A synthetic customer-side identifier that cannot be used to contact a person. A checkout draft and an order's fixed delivery record may have distinct keys.
_Avoid_: customer phone, verified account

**Checkout**:
The customer's preparation of one restaurant/mode choice, basket and any required delivery address for placing an order.
_Avoid_: payment authorization, conversation

**Chat thread**:
One Ordelo WhatsApp conversation with one customer number, starting with a customer message or order update. An open linked order retains the thread until the 24-hour idle cap. Other threads can close after the configured idle period. Each order update follows the destination phone’s current chat thread.
_Avoid_: web thread, session, rider thread

**Linked order**:
An order whose WhatsApp updates were set up from a particular chat thread, by an ordering link that chat sent or an invitation redeemed in it. Only that chat thread hears about the order's events, and only while it is open; an update for a closed chat thread is dropped. Sharing the customer's phone number does not link an order.
_Avoid_: customer's order (when only the phone number matches)

**Web thread**:
A correlation identity linking web checkout work with its orders and payments, without representing an agent conversation.
_Avoid_: running customer conversation

**Capture point**:
The fulfilment milestone at which an authorized payment is charged: rider assignment for delivery or the finalized pickup-time boundary for collection.
_Avoid_: checkout, actual food delivery

**Payment-complete event**:
In the order intake contract, the notice that payment has been authorized for an order awaiting fulfilment.
_Avoid_: payment captured

**Hand-off code**:
A one-time proof intended to attach a WhatsApp sender to an existing order's progress. It is distinct from the customer's delivery confirmation code.
_Avoid_: delivery code, order reference

## Dispatch and availability

**Offer**:
A delivery job proposed to one rider.
_Avoid_: assignment, job card

**Offer acceptance**:
A rider's response that they are willing to take an offered job. Several riders may accept before one is assigned.
_Avoid_: assignment

**Assignment**:
The selection of one rider to carry out the delivery, starting the inflight job.
_Avoid_: offer acceptance

**Dispatch round**:
One cycle of offering a delivery and selecting a rider. Cancelling an assignment before pickup can reopen dispatch for a new round.

**Inflight delivery**:
A delivery with an active assignment, including the leg before the rider picks up the food.

**Pre-pickup cancellation**:
Ending an assignment before the rider collects the food. The order can return to dispatch.

**Cancel reason**:
One fixed code chosen by button on a new message sent after a pre-pickup cancel (`RIDER_CANCEL_REASONS`); the label is stored; never free text; optional; NULL until given.

**Offer reminder**:
A repeat prompt to a rider who has yet to answer an offer.

**Job card**:
The assigned rider's message with pickup details, the customer's delivery notes (never the kitchen note) and job actions, including Cancel before pickup; redrawn in place on Telegram.

**Rider thread**:
The rider agent's conversation for an assignment; it closes when the job completes or is cancelled.
_Avoid_: rider account, checkout session

**Shift**:
A rider's on-duty or off-duty state.

**Pause**:
A temporary break with a required end time. A rider pause suppresses new offers, and an admin pause suppresses new alerts for the affected restaurants through channel-aware routing.
_Avoid_: shift, unlink

**Availability**:
Whether someone is currently able to receive work or operational alerts, taking their role, shift and pause into account.

**Dispatch eligibility**:
Whether a rider qualifies for a particular delivery offer given the rider's availability and the order's requirements.

## Restaurant decisions and kitchen

**Restaurant decision**:
A restaurant admin's acceptance or decline of an order. The admin can set the scheduled pickup time after accepting.

**Timeout action**:
The restaurant policy that determines whether an unanswered order is accepted or declined at the confirmation deadline.

**Timeout auto-decline**:
Declining an unanswered order because the restaurant's configured timeout action is decline.

**Default pickup time**:
The scheduled time applied by an acceptance rule when staff do not choose a time.

**Scheduled pickup time**:
When the food is expected to be ready for the rider or the collecting customer.
_Avoid_: actual pickup time

**Rider pickup**:
The rider's physical collection of the order from the restaurant.
_Avoid_: customer collection, scheduled pickup time

**Original pickup promise**:
The first scheduled pickup time an order received. Reports compare rider pickup with it.
_Avoid_: latest pickup promise

**Latest pickup promise**:
The scheduled pickup time in force when the rider collected the order, after any adjustment. It equals the original promise when the time never changed.

**Manual acceptance time**:
Minutes from an order's creation to a restaurant admin's first accept or decline. Configured and timeout auto-accepts are counted separately, not timed.

**Ready for collection**:
The order is prepared and available for the customer to collect.

**Order card**:
The restaurant admin's Telegram message showing an order and the actions available to staff.

**Order-card reminder**:
A repeated prompt to restaurant admins while an order is waiting for a decision.

**Kitchen instruction**:
A direction to hold preparation, start preparing, or stop because the order was cancelled.

**Kitchen note**:
The customer's preparation note for the restaurant, kept apart from delivery instructions. On Ordelo-storefront orders it is the only note the restaurant sees; delivery instructions go to the rider's job card.
_Avoid_: order notes (the full text, which also holds delivery instructions)

**Live order**:
A restaurant's order for today that is still in progress: awaiting confirmation, awaiting or with a rider, or accepted for collection and not yet collected. An order that is completed, declined or timed out, or that belongs to an earlier day, is not live.
_Avoid_: active order, open order

**Kitchen receipt**:
The preparation instruction sent to restaurant staff. For delivery it follows a rider assignment, and its arrival tells staff to start preparing the food.
_Avoid_: payment receipt, order card

**Payment receipt**:
The customer's record of payment: order number, restaurant, collection or delivery, items, fees and total paid. In the Ordelo chat it is the first message for a paid order, and that order's later customer notifications reply to it.
_Avoid_: kitchen receipt

**Printed receipt**:
The physical receipt produced by the payment service's print workflow.

**Pay at restaurant**:
An order payment arrangement in which the restaurant collects payment directly from the customer.

## Identity, access and tracking

**Order reference**:
A number identifying an order.
_Avoid_: order access grant

**Customer contact**:
The name and phone number of the person who placed an order, held so the order's restaurant and rider can reach them about it. A web order captures it at checkout, separately from its customer key; it is never an account identity or permission to send messages.
_Avoid_: customer key, WhatsApp destination, marketing consent

**Contact reveal**:
A restaurant admin's explicit, recorded request to see one Ordelo-storefront order's customer contact. A kitchen receipt never carries the contact in its body; it offers the request instead.
_Avoid_: receipt customer details, customer disclosure

**Order page link**:
A private link that opens the order status page under the permissions of its access grant.
_Avoid_: live map link

**Lookup postcode**:
The postcode used to find a web order. It comes from the locked delivery postcode or the optional postcode supplied for a collection order.

**Order lookup**:
Finding recent web orders for a restaurant and postcode with status-only access.

**House proof**:
Matching the house number or name saved for a delivery order when requesting recovered access.

**Order unlock**:
Using house proof to obtain a recovered grant for a found delivery order.

**Admin roster**:
The people who receive a restaurant's alerts and may act for it right now. It is never edited directly: it follows the restaurant mode, being the restaurant's regular admins in order when live or closed, and its test admins when in test.
_Avoid_: active roster, admin list (as the authority)

**Regular admin**:
A person with an active admin membership of a restaurant: a real admin of it. They are the admin roster while the restaurant is live or closed. In test mode they are not on the roster, so they get no order alerts, but they can still link to Telegram, open the dashboard and use `/demo`. A person is a regular admin of a restaurant, not of the system.
_Avoid_: admin (unqualified, when the kind matters), real admin, live admin, owner

**Admin membership**:
The lasting record that makes someone a regular admin of one restaurant, with a place in the order. Memberships are the authority on who a restaurant's regular admins are; a removed membership is kept as history. A test admin has a test admin membership instead, never this one.
_Avoid_: admin roster (who is reached right now)

**Admin record**:
The person-level record of an admin: phone, a name typed by an operator, Telegram link, messaging channels and whether they are a test admin of the restaurant asked about. It is shared by every restaurant the person is on and confers no authority by itself.

**Test admin**:
A developer an operator has added to one restaurant's test list (its test admin membership). The restaurant's test admins are its admin roster while it is in test mode; in live or closed mode the membership gives no rights. Every restaurant keeps the seed test admin (the number ending 754) so that it can always enter test. A person can be both a regular admin and a test admin of the same restaurant; the two memberships are separate.
_Avoid_: tester (in prose; it survives only in code and database names such as `restaurant_tester_membership`), overwatch, regular admin

**Admin link**:
The binding between a Telegram account and a restaurant admin's identity, proved by sharing the account's own phone number. An overwatch member who admins no restaurant may also link; they get only the system dashboard. Moving the link to another account ends that phone's dashboard sessions.

**Admin channels**:
The messaging destinations selected for an admin, which can include WhatsApp, Telegram or both.

**Rider link**:
The binding between a Telegram account and a rider's identity.

**Rider channel**:
The messaging destination used for a rider, either WhatsApp or Telegram. An assigned job keeps the channel of its offer.

**Telegram invite**:
A legacy, expiring invitation allowing a restaurant admin to link a Telegram account for one restaurant.

**Last-admin guard**:
The rule that prevents an admin pause from leaving a restaurant without an unpaused admin.

**Current-location request**:
A request for the rider to share a current position.

**Location observation**:
A recorded report of a rider's position at a point in time.

**Live tracking**:
An ongoing feed of a rider's position during a delivery.

**Zone event**:
A recorded transition in the rider's position relative to a defined area.

**Live map link**:
A link to the rider's reported position for a delivery.
_Avoid_: order page link

## Ordelo WhatsApp chat

Owner decisions behind these terms: [docs/ordelo-wa-decisions.md](docs/ordelo-wa-decisions.md). See also **Chat thread**, **Linked order**, **Order progress** and **Order page link**.

**Ordelo chat**:
The conversation with Ordelo's own WhatsApp number (app key `ORDELO_WA`), separate from any restaurant's WhatsApp service.
_Avoid_: restaurant chat, aggregator agent

**Shopping link**:
A link from the Ordelo chat to the storefront. Anyone who opens it, including someone it was forwarded to, starts their own order. It remembers which chat it was sent to, never who opens it, and gives no access to existing orders. An eligible delivery checkout started from it can fill in that chat's saved delivery address.
_Avoid_: order-update invitation, order page link

**Chat-started order**:
An order placed from a shopping link. It is credited to Ordelo and its updates go to the chat that received the link, unless the buyer unticks that at checkout. Every eligible checkout during the link's 24 hours claims it.
_Avoid_: WhatsApp order (that means a restaurant-chat order)

**Linked chat**:
The Ordelo chat that receives an order's updates. An order gets one by being chat-started, or when someone holding the full order page sends an order-update invitation.
_Avoid_: any chat holding a link

**Progress update**:
A message about where an order is, with no address, items, money, contact numbers, codes or tracking links.

**Order-update invitation**:
A one-use message issued from a page with full access to an order. Sending it links the sending chat to that order for progress updates. Opening it does nothing, and it never changes Sales credit.
_Avoid_: shopping link, order page link

**Inbound sender claim**:
The number a received message says it comes from. On its own it proves neither control of that number nor permission to see saved or private information.

**Chat code check**:
Ordelo sends a short code to the chat and the customer types it on the web page. Passing it proves that the person at the page controls that chat, for one purpose.
_Avoid_: login, identity check

**Order details in chat**:
Items, total and the restaurant's phone number for one order, sent to its linked chat only once access is proved.
_Avoid_: progress update

**Postcode hint**:
A postcode typed or pinned in the Ordelo chat and pre-filled on the storefront for the customer to confirm. It is never saved.

**Saved delivery address**:
An address the customer chose to keep for later Ordelo orders. It is offered only when its postcode matches the checkout's, and only to a checkout that claimed a shopping link sent to that chat or passed a chat code check. Using another address once does not replace it.
_Avoid_: customer master, profile import

**Fulfilment restaurant**:
The restaurant that supplies the menu and does the kitchen work. It keeps the order on its Orders report and keeps its cut, but gets no Sales credit for a chat-started order.
_Avoid_: credited business

**Credited business**:
The one business that receives an order's Sales count and item gross: Ordelo for a chat-started order, otherwise the restaurant. It changes reporting only, not payments or the restaurant's cut.
_Avoid_: fulfilment restaurant

**Marketing consent**:
A customer's explicit choice about promotional WhatsApp messages from Ordelo. It is independent of any order's updates.

**Retained thread**:
A chat thread kept open because a paid order linked to it is not yet delivered, collected or cancelled. The idle cap overrides it.

**Chat with an order in progress**:
A phone number whose current Ordelo chat thread is a retained thread. It is decided from the chat's own state, not from order rows. A shopping link sent to such a chat cannot start a new order.
_Avoid_: active order, open order

**Idle period**:
Minutes without activity after which a thread that is not retained can close (`ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES`).

**Idle cap**:
24 hours without activity. The thread closes even if it is retained, without a notice, because WhatsApp's reply window has passed.

**Order-only thread**:
A chat thread started by an order update in which the customer has not written. It closes without the inactivity notice.

**Inactivity notice**:
The fixed message sent when an idle thread that the customer wrote in is closed.

## Onboarding and reporting

**Restaurant onboarding**:
Preparing a restaurant to accept Ordelo orders in its selected ordering channels.

**Rider registration**:
An application to become a rider.
_Avoid_: rider link, shift

**Survey**:
A set of messages, with optional questions, that operations sends once to a chosen list of riders (later restaurant admins) on a Telegram bot. Every message is sent at once. Each question is answered by tapping one of its fixed options.
_Avoid_: campaign, broadcast, poll (Telegram's native poll is a different thing)

**Readiness check**:
A survey whose main purpose is to find out which people receive and react to bot messages, for example before going live. Whether a person taps matters more than which option they choose.
_Avoid_: ping, health check

**Guided demo**:
A practice session that a linked person starts by sending `/demo` to their bot. The bot sends dummy messages, each marked with a demo banner, then asks whether the person understood. It touches no real order, and real work always takes priority. There are two demos, and both run on one shared engine.
- Rider bot: a practice delivery. The rider accepts a job and types two demo codes.
- Restaurant-admin bot: a practice order. The admin accepts an order, chooses a pickup time and follows the kitchen receipt. A real order waiting for Accept or Decline takes priority.
_Avoid_: tutorial, training mode, simulation

**Demo run**:
One person's attempt at a guided demo, stored from start to answer or abandonment. A rider or an admin can have many runs, and the report shows their latest answer. A run ends when it is answered, restarted, expires, or real work starts (a live job for a rider, a real order awaiting a decision for an admin).
_Avoid_: demo session, demo attempt

**Survey recipient**:
One person a survey was addressed to, recorded before anything is sent. The record notes whether the message was sent or failed, and their responses.
_Avoid_: subscriber, target

**Survey response**:
A recipient's first tap on an option of a survey question. It is final: later taps do not change it.
_Avoid_: vote, reply (a typed message is not a response)

**Restaurant dashboard session**:
Temporary access to the operations dashboard for a restaurant.
_Avoid_: checkout session

**Portal link**:
A single-use, 30-minute link that opens one portal (rider portal, restaurant dashboard or system dashboard) for the verified person who asked for it on Telegram or WhatsApp. Opening the page does not use it; the browser's automatic confirmation does.
_Avoid_: magic link (in new text), login URL

**System dashboard**:
The operations portal for overwatch members (sys-admin). Access is re-checked against the overwatch list on every request.
_Avoid_: admin panel

**Closed date**:
A London calendar date on which a restaurant's own hours replace its weekly hours: closed all day, closing early or special hours. A closed date refuses new orders on every channel.
_Avoid_: holiday flag, pause, closed mode

**Restaurant mode**:
Whether a restaurant is live, in test or closed. Switching the mode never changes the restaurant's admin memberships, regular hours or regular city; it changes only what is in force.
_Avoid_: prod mode, test/prod switch

**Live mode**:
The normal restaurant mode: its regular admins are the admin roster, its regular hours and regular city are in force, and anyone may order.

**Test mode**:
The restaurant mode for developers' end-to-end tests: its test admins are the admin roster, the restaurant is open all day every day, it sits in the dummy town so only test riders are offered its work, and it accepts only test orders (baskets with the test item). Changes to its hours or city while in test are discarded when it leaves test.
_Avoid_: test order (an order, not a restaurant state)

**Closed mode**:
The restaurant mode that takes a restaurant offline: every new order is refused on every channel, overwatch included. Its admins still get alerts for orders already placed, and changes to its hours are kept for reopening.
_Avoid_: closed date, storefront hold (`WEB_HOLD`), web ordering paused, pause

**Regular hours**:
A restaurant's own weekly hours and closed dates, in force while it is live. A mode switch never overwrites them.
_Avoid_: service hours when the mode matters

**Regular city**:
The town a restaurant really trades in, used for rider matching while it is live or closed. A mode switch never overwrites it.

**Hidden item**:
A menu item a restaurant admin has taken off sale until an admin shows it again. Its stock status is unchanged.
_Avoid_: out of stock, deleted item

**Settings audit**:
The record of every restaurant setting changed from the restaurant dashboard (who, when, old and new value), from which sys-admin can undo a change.

**Rider payout**:
Compensation owed to a rider for delivery work.
_Avoid_: restaurant payout, customer delivery fee

**Restaurant payout**:
Funds transferred to the restaurant for an order.
_Avoid_: rider payout, payment capture

**Delivery fee**:
The delivery charge presented to the customer.
_Avoid_: rider payout
