# Ordelo Domain Context

Canonical business vocabulary: [GLOSSARY.md](GLOSSARY.md). Communication implementation and outcome semantics: [alerts and notifications](docs/alerts-and-notifications.md).

## Configured auto-accept

A restaurant-level policy stored as `restaurant_master.auto_accept`. When true,
new delivery and takeaway summaries receive a configured pickup time at creation
and bypass manual restaurant confirmation.

## Timeout auto-accept

The default outcome when a manually confirmed order reaches the restaurant-confirmation timeout
(`{REF}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION` absent or not `decline`): `restaurant_timedout`, then
auto-accepted with the default pickup time. It is not a configured auto-accept order, which never asks the
restaurant at all. An order an admin accepted but gave no pickup time is always timeout auto-accepted, 15 seconds after the accept
(a fixed grace in `process_restaurant_confirmation()`, not a config key), never later than the usual timeout.

## Timeout action

`{REF}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION`: what silence means for one restaurant, `accept` (default) or
`decline`. Read only through `restaurant_confirmation_policy(rest_ref)`, together with the timeout minutes.

## Timeout auto-decline

The outcome for a never-answered order when the timeout action is `decline`: `restaurant_confirmation_status =
'auto_decline'` and `status = 'declined'`, set together by `process_restaurant_confirmation()`. The customer is
told and the payment cancelled as for an admin decline; admins and ops are told that nobody answered. The web
order page shows a countdown to the deadline for these restaurants.

## Configured-auto order

An order created while configured auto-accept is enabled. It stores
`rest_confirmation_method='configured_auto'`, which keeps later notification
policy deterministic even if restaurant configuration changes.

## Order-card reminders

The repeat sends of an order card (default offsets `0,15,30,45` seconds, `TGRAM_ORDER_ALERT_OFFSETS_SECS`,
overridable per restaurant with `<REF>_TGRAM_ORDER_ALERT_OFFSETS_SECS`; a blank restaurant value falls back to the global one, use `0` for a single card) exist so an admin cannot miss an
order that is waiting for an answer. They are scheduled only for orders whose
`restaurant_confirmation_status` is `restaurant_unconfirmed`, and cancelled as soon as the order is decided on any channel.
So a *configured auto-accept* order (created already accepted) never gets reminders, only a single "auto accepted"
notice and card. A *timeout auto-accept* order is unconfirmed while it waits, so it does get reminders until it is
decided or times out. Reminders are about unanswered orders, not about restaurants that decline.

## Delivery progress

The answer to "is this delivery still in progress, and has the food been
collected?", read straight from the delivery tables rather than agent/graph
state (which goes blind once a thread closes). Resolved by
`ordelo.delivery_progress.check_delivery_progress()` as one of:

- **Not in progress** - no `delivery_inflight` row for the order (completed,
  cancelled pre-pickup, or a stale WhatsApp button naming a job the rider has
  since moved past).
- **Picked up** - `delivery_inflight` exists and its `delivery_dispatch.status`
  is `pickedup` or `completed`.
- **Awaiting pickup** - `delivery_inflight` exists and dispatch status is
  earlier than `pickedup`. The only state in which an admin action (adjust
  pickup time, notify food ready) should proceed.
- **Unknown** - the read itself failed. Treated as a block, not a pass,
  because WhatsApp buttons never expire and a stale tap must not act on
  unverified state.

Exists because admin receipt buttons (adjust pickup time, "Ready - Notify
Rider") stay tappable indefinitely; without this check a tap on a finished
order could re-fire `trigger_restaurant_updates` or nudge a rider about a job
they finished yesterday.

## Pickup alert

The legacy implementation name for a **rider timing alert**. A checkpoint can
remind the rider, notify restaurant admins, or escalate to overwatch around the
order's `pickup_time`; it is not restricted to riders or the pickup phase.

- **Alert offset** - a signed number of minutes relative to `pickup_time`.
  Negative is *before* pickup (`-15` = fifteen minutes to go), positive is
  *after* (`5` = five minutes late).
- **Checkpoint** - one offset applied to one dispatch in one phase,
  materialised as a row in `rider_pickup_alert` with the moment it comes due
  and whether it has fired (`pending` / `sent` / `superseded`).
- **Phase** - which leg of the job the alert chases. The two phases are named
  for the `DeliveryProgress` values they require, so the SQL gate and the
  Python gate are the same concept:
  - `awaiting_pickup` - dispatch is `assigned`, rider has not collected.
  - `picked_up` - dispatch is `pickedup`, rider is carrying the food but has
    not delivered.
- **Audience** - who hears about it. `rider` alerts run through the rider agent
  so the thread stays faithful; `ops` alerts go to the overwatch list, and
  `rest_admins` alerts go to the restaurant's admins - both of the latter by
  direct WhatsApp send, never reaching the rider, so the "everything through
  the agent" rule does not apply to them.

Phase x audience gives six buckets, each with its own `ordelo_config` key and
its own kill switch:

| Audience | Phase | Config key | Default |
|---|---|---|---|
| `rider` | `awaiting_pickup` | `ORDELO_APP_RIDER_PICKUP_ALERT_INTERVALS` | `-15,-5,2,5,7` |
| `rider` | `picked_up` | `ORDELO_APP_RIDER_DELIVERY_ALERT_INTERVALS` | `30,45` |
| `ops` | `awaiting_pickup` | `rider_alert_to_overwatch_pickup_intervals` | `10` |
| `ops` | `picked_up` | `rider_alert_to_overwatch_delivery_intervals` | `30` |
| `rest_admins` | `awaiting_pickup` | `rider_alert_to_rest_admins_pickup_intervals` | `-10,2,7` |
| `rest_admins` | `picked_up` | `rider_alert_to_rest_admins_delivery_intervals` | *(blank = off)* |

The two ops buckets are the escalation path: ops hears once when nobody has
collected 10 minutes past the pickup time, and once when a collected order is
still undelivered 30 minutes past it. An order the rider never collects
escalates at `+10` and then goes quiet, because the second point requires
collection.

The two `rest_admins` buckets are a separate, restaurant-facing schedule with
its own wording (no 🚨 siren): a heads-up at `-10` so the kitchen has the
order ready, then chases at `+2`/`+7`. The `picked_up` bucket ships with a
**blank** default - wired end to end but inactive until someone sets it, since
a "still not delivered" nudge to the restaurant is judged less useful than one
to ops or the rider.

**All six buckets share one anchor**, `pickup_time` - the post-collection
checkpoints are *not* measured from the moment of collection. So a rider who
collects very late finds those checkpoints already passed and gets one
immediate "you are well past pickup" nudge rather than a fresh ladder.

Scheduling is entirely in `job_rider_pickup_alerts()`
(`ordelo_datamodels/dispatch/job_rider_pickup_alerts.sql`); the FastAPI
endpoint is only called when a checkpoint is actually due. When several are due
at once - a cron outage, or a rider who collected long after the pickup time - only
the **largest** fires and the rest are marked `superseded`, because the largest
is the most-recently-passed checkpoint and therefore the truest description of
now. That collapse happens **per audience**, so a rider alert, an ops
escalation, and a rest_admins message can all fire on the same tick without
suppressing each other - even when two of them share the same offset. Alert
wording is derived from the real time to pickup, never from the offset that
triggered it.

The ledger lives in a delivery table rather than the rider's LangGraph state for
the same reason "Delivery progress" reads the delivery tables: graph state reads
back `NULL` once a thread goes inactive, which is indistinguishable from
"nothing sent" and would replay the whole sequence. Which reminders have been
sent is the scheduler's bookkeeping, not something the agent needs to believe.

## Web ordering

Terms introduced by the web ordering plan (`plans/ordelo-agg-plan-cc.md`).
Business terms are defined in the [canonical glossary](GLOSSARY.md). The [payment implementation reference](docs/glossary.md) maps them to service fields.

### Storefront

Ordelo and direct storefronts use different branding, offers and commission. The choice is fixed at order creation.

### Origin channel

The order retains its original channel when an order page link is opened or a subscription changes.

### Web order

Web orders use manual capture. See [ADR 0003](docs/adr/0003-web-orders-never-reach-restaurant-apps.md) for customer-facing callback routing.

### Order page link (WhatsApp)

OrdeloAgent issues a private `/o/<token>` link when the restaurant app builds the payment receipt. The receipt carries the Order Tracking button. The raw token is omitted from storage.

### Restaurant app

The customer-facing WhatsApp service lives in the sibling restaurant-agents repository.

### Customer key

WhatsApp orders use the WhatsApp number. Checkout starts with a draft web key and order creation mints a separate key whose record preserves the delivery address.

### Web customer key

See [the synthetic key decision](docs/adr/0005-web-orders-use-synthetic-keys-and-no-contact.md).

### Web thread

The record that ties one web checkout attempt to its order and payment. It
lives alongside conversations but is not one: no agent ever runs on it.

### Customer contact

Web checkout collects a mandatory name and phone for every order ([ADR 0025](docs/adr/0025-web-checkout-captures-customer-contact-and-the-w-id-stays-the-key.md)). It is contact data for the order's restaurant and rider, not a customer key or a messaging destination. Restaurants see it for Ordelo-storefront orders only through an audited contact reveal ([ADR 0026](docs/adr/0026-restaurants-see-ordelo-customer-contact-only-by-an-audited-reveal.md)). Until implemented, web orders carry no contact.

### Capture point

Delivery capture is scheduled by the assignment webhook. Collection capture follows the first scheduled pickup time.

### Payment release

See [the payment flow](docs/payment_and_order_flow.md) for release handling.

### Payment-complete event

Stripe's notice that a customer has authorised payment for an order. Ordelo
receives it straight from Stripe, unsigned, and applies it at most once per
order.

### Post-payment redirect

Where Stripe sends the customer's browser after paying or cancelling. Fixed per
restaurant, not per order.
The frontend has a payment-return view, but the provider's configured redirect
is a separate contract; the existence of that view does not prove it is used.

### Customer event

A change in an order that the customer cares about, such as "rider assigned" or
"ready for collection". Recorded once per order and event key, however many places it is
later presented or communicated to. Different pickup times can have different keys.

### Notification subscription

A standing instruction to send one order's customer events to one destination
at one detail level. An order's origin channel and its subscriptions are
independent of each other.

### Customer notifier

The main boundary that records customer events and routes subscription updates.
Web subscribers read the order page; WhatsApp subscribers invoke their restaurant
app. It is not the owner of every operational message. The current WhatsApp
collection-decline handler remains a direct-send exception.

### Detail level

The order view projects `full`, `recovered` or `status_only` under [ADR 0016](docs/adr/0016-orders-are-found-by-postcode-and-unlocked-by-house.md).

### Order access grant

The browser presents an order-bound token. The grant determines the detail level. See [order access](utils_common/web_ordering/order_access.py).

### Hand-off code

See the [canonical glossary](GLOSSARY.md#acceptance-identity-and-checkout) for the intended hand-off. Check current route support before describing it as an active workflow.

### Restaurant-admin bot

The Telegram bot (`bot_key` `rest_admin`) restaurant admins use for order
actions and notifications alongside WhatsApp. It is deterministic and never
runs a LangGraph agent. It is not a customer channel.

### Admin roster

Who a restaurant reaches and who may act for it right now: one entry per person per restaurant, keyed by the person's
phone number (`restaurant_master.admins`, read through the `admin_roster` view). It is derived, never edited directly
(ADRs 0023 and 0024): in live and closed mode it is the restaurant's regular admins in order; in test mode it is that restaurant's test admins in added order.
A person may be on several restaurants' rosters and is an admin only while on at least one. Every channel's reach and
every admin action is checked against the roster.

### Regular admin

A person with an active admin membership of a restaurant: a real admin of it. Regular admins are the restaurant's
roster while it is live or closed. In test mode they are off the roster, so they receive no order alerts, but they can
still link to Telegram (the link does not depend on the mode), open `/manage` and run `/demo`; the bot tells them the
restaurant is not active yet. Authority is per restaurant: the same person may be a regular admin of one restaurant and
only a test admin of another. Contrast **Test admin**.

### Admin membership

The lasting record that makes someone a regular admin of one restaurant (`restaurant_admin_membership`, ADR 0023):
restaurant, phone, place in the order, who added it and when, and when it was removed. Memberships are the authority on
a restaurant's regular admins; removing one keeps it as history. Only an operator adds or removes memberships. A test
admin has a test admin membership (`restaurant_tester_membership`, ADR 0024), never this one.

### Admin record

One restaurant admin as a person, keyed by phone and shared by every restaurant they are on: a name typed by an operator
(separate from the Telegram first name), their Telegram link and how they want to be reached. An operator creates it when adding a first regular or test admin membership (WhatsApp only until they link); linking creates it if missing. It confers no authority by itself; a record on no restaurant's roster receives nothing. Only linking writes the Telegram fields.

### Test admin

A person on one restaurant's test list (`restaurant_tester_membership`, ADR 0024; "tester" survives only as the code and
database name). That list is the restaurant's roster while it is in test; the membership alone gives no rights in live or
closed mode and is not overwatch. Every restaurant keeps the seed test admin (the number ending 754) so it can always
enter test, and test entry is refused with none. A person can be a regular admin and a test admin of the same restaurant;
the memberships are independent, and removing one leaves the other. Contrast **Regular admin**.

### Admin link

The binding of one Telegram account to one admin record. It is created only by the person sharing their own phone
number through the restaurant bot, and only when that number is on at least one restaurant's admin roster (or is
overwatch); a real admin of a restaurant in test mode is not on its roster then. An unknown
number is refused and ops is told. It covers every restaurant the person is on.

### Admin channels

Where Ordelo's messages reach one restaurant admin: WhatsApp, Telegram or both, never none. It belongs to the admin
record, so it is the same for every restaurant they are on. An admin with no Telegram link is on WhatsApp only;
linking Telegram moves them to Telegram only (WhatsApp stops), and an operator can change it later. It decides where messages go,
not what the admin may do: a linked admin may act from Telegram whatever their channels are.

### Telegram invite

Being retired: admin links replace it at a single cut-over, with no carry-over of claimed invites.

A single-use, expiring link the operator sends privately so one restaurant
admin can link their Telegram account to one restaurant (`t_invites`: phone
number, restaurant, generated code). The person confirms in the bot; the first
confirmation wins. `phone_verified` is reserved for a later contact-share flow.

### Restaurant decision

An admin's Accept or Decline of an order, and the pickup time chosen after an accept,
recorded by one database function per step (`restaurant_order_decide`,
`restaurant_order_set_pickup`) that every channel uses. The first decision wins; a later
tap is told who decided. A decline is terminal: the delivery order's status becomes
`declined` in the same update, so it can never be dispatched.

### Telegram inbox

The `t_inbox` table: one row per selected consequential Telegram update the bot has
claimed, keyed by `(bot_key, update_id)`. Protected handlers claim before doing their
work; a retry of that update is skipped (at-most-once). Read-only, fallback and
unmatched updates have no inbox row. `tuid` is the sender's Telegram user id.

### Order card

The Telegram message an admin sees for one order: a status line, the order number, total,
type and items, and Accept / Decline or pickup-time buttons. It is an immutable value
changed only by events (reminded, accepted, declined, pickup chosen, auto-accepted,
vanished) and always rebuilt from the order in the database, so it can never show a state
the database is not in. Each admin's chat holds at most one live copy; the `t_sent_messages`
ledger only remembers where copies are so they can be edited or deleted.
The buttons are authorised per tap by Telegram user id (never chat id), so the same card works in a private chat or a group.
A delivery card with a pickup time carries the hold lines; the kitchen receipt is the start signal.

### Kitchen instruction

What the kitchen is told about an accepted order: **hold** (delivery, from the pickup time until the kitchen receipt arrives following assignment),
**start** (the kitchen receipt), or **drop** (no rider found: the order is cancelled and must not be prepared).
Takeaway is never held. The plain wording and UK pickup time live in
`utils_common/order_management/kitchen_instructions.py`; each channel adds its own markup.
The delivery order card stays terminal; a receipt threaded beneath it supersedes the hold (ADR 0015).

### Telegram identity

A Telegram user ID identifies the actor and a chat ID addresses messages. Admin authority is checked against the roster. Invite-based identity is the legacy path.

## Riders on Telegram

### Rider link

The binding of one Telegram account to one rider, stored on the rider row (Telegram user id authorises, chat id
addresses). It is created only by the rider sharing their own phone number through the bot, never from typed text, and
moves to a new account when that account proves the same number.

### Rider channel

Where the messages Ordelo starts reach a rider: WhatsApp or Telegram, one at a time. A dispatch keeps the channel it
was offered on until the job ends, so a job conversation never moves between apps.

### Rider thread

[ADR 0012](docs/adr/0012-rider-threads-follow-dispatch-assignments.md) describes dispatch-based IDs, legacy lookups, and and that a rider thread closes as soon as a pre-pickup cancel succeeds (no cancellation aftercare).

### Offer

**Offer reminder**: A repeat of an unanswered Telegram offer at configured offsets, replacing the previous copy. Stops when any rider accepts or this rider can no longer take it. A decline restarts nothing; cancellation before pickup re-offers the order and starts a complete new cycle. Overwatch is told once per dispatch round. Avoid: nag, re-dispatch (a re-dispatch is a new offer).

One delivery job proposed to one rider (one dispatch row) with Accept and Decline. When the job goes to someone else,
expires or is cancelled, the offer is closed: on Telegram it is edited in place and loses its buttons.

### Job card

The message a rider gets once a job is theirs: pickup time, restaurant, earning, distance, and Pickup
Location, Dropoff Location, Contact Customer and 🚫 Cancel job. On Telegram it is redrawn in place at each phase (confirm, picked up, cancelled, reason given, delivered); on WhatsApp it is sent once. A button tap reaches the rider agent as the rider's own words, so both apps
behave the same.

### Pause

[ADR 0013](docs/adr/0013-pauses-have-a-mandatory-end-and-are-computed.md) describes clock-based expiry and the routing changes for admin alerts.

### Last-admin guard

A restaurant admin cannot pause alerts if no other admin of that restaurant would stay unpaused, so a restaurant always has someone receiving its new Telegram order alerts.


**Cancel confirmation**: Before pickup, a rider must tap a channel button before cancellation; the callback carries a token and is marked as a trusted tap in the agent input. On Telegram the Yes/No buttons replace the job card's buttons; typed text while they show drops the confirmation and restores the card.

**Cancel reason**: One fixed code chosen by button on a new message sent after a pre-pickup cancel (`RIDER_CANCEL_REASONS`); the label is stored; never free text; optional; NULL until given.

**Post-pickup refusal**: The agent refuses rider requests to cancel or close after pickup and alerts overwatch for each attempt. Database concurrency still needs a lock to guarantee this during simultaneous pickup and cancellation.

## Order recovery (ADR 0016)

The lookup query reads `web_order_request.lookup_postcode`. Unlock uses `web_house_key()`, which normalizes the saved house number or name and excludes a flat on its own. See the [glossary](GLOSSARY.md#identity-access-and-tracking) and [ADR 0016](docs/adr/0016-orders-are-found-by-postcode-and-unlocked-by-house.md).

## Restaurant mode (ADR 0023)

Operator guide: [docs/restaurant-mode.md](docs/restaurant-mode.md).

A restaurant is `live`, `test` or `closed` (`restaurant_master.mode`, with `mode_since`). The mode decides three
derived columns that every reader keeps using: `admins` (the admin roster), `service_hours_json` and `city`. The real
values live elsewhere and a switch never overwrites them: admin memberships (`restaurant_admin_membership`), regular
hours (`regular_hours_json`) and regular city (`regular_city`). Direct writes to the derived columns are refused; an
INSERT of a new restaurant seeds the regular values and memberships from what it inserts.

| Mode | Admin roster | Hours in force | City | New orders |
|---|---|---|---|---|
| `live` | memberships, in order | regular hours | regular city | everyone |
| `test` | that restaurant's test admins | open 24 hours, every day | `dummy` | test orders only (basket has the test item) |
| `closed` | memberships, in order | closed every day | regular city | nobody, overwatch included |

Edits to hours or city change the regular value while live or closed, and only the value in force while in test (that
change is discarded on leaving test). `restaurant_set_mode(rest_ref, mode, by)` is the only switch: on each test entry it upserts the £50 test item and moves the shared riders to dummy; on each exit it moves them to that restaurant's regular city, even if another restaurant stays in test. It refuses `live` without regular members and `test` without testers. Caches are reset by its caller after commit. Callers switch through one module, `ordelo_env/switchboard.py` (plan, then apply; resets run once after all writes): the `python -m ordelo_env` CLI, the System dashboard route `/sys-admin/env` (the Environment page, for the seven `ordelo_stack` services and any restaurant; the other five services stay command line only) and the environment watch (`/env-hooks/watch`; written, not applied, not scheduled, not deployed). Restaurants are read from the database (`restaurant_mode_options`), not from `config/environments.yaml`. `closed`
is not a closed date or the town-level storefront hold (`WEB_HOLD`); it is the per-restaurant closure
checked for every channel, in `order_intake_block()`. See the [glossary](GLOSSARY.md) and
[ADR 0023](docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md).
