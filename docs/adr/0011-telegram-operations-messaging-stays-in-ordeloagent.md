# ADR 0011: Telegram operations messaging stays in OrdeloAgent, behind an operations-messaging port

## Current implementation

The current tree contains rider messaging adapters and selective Telegram inbox claims described by Amendments 3 and 4, and the live rider job card of Amendment 6. The [roster and recipient SQL](../../ordelo_datamodels/restaurant_admin/admin_roster.sql) and [admin linking wrapper](../../channels/telegram/admin_links.py) provide local evidence for Amendment 5. Treat rollout and any remaining proposed clauses according to their own evidence.

## Status

Proposed (2026-10-14). Sequencing updated 2026-10-15: restaurant admins first;
rider migration and graph changes are deferred.

Scope: the rider, restaurant-admin and overwatch messaging that OrdeloAgent
sends and receives today over WhatsApp. Operational fulfilment covers orders
from both web and WhatsApp. Customer conversation and checkout implementations
keep their existing owners and contracts. Source brief:
[Telegram implementation handoff](../ordelo_telegram_implementation_handoff.md).

## Context

WhatsApp is not at the edge of OrdeloAgent; it runs through the middle of it.

- **The rider agent sends directly.** `ContextSchema` in
  `ordelo/agents/rider_agent.py` carries `wa_client: WhatsApp` and a phone
  `recipient`. Its tools and response node call the client directly and build
  `pywa` objects inline.
- **Business rules live inside PyWA callback handlers.**
  `on_callback_wa_handler.dispatch_response` decides the stale-tap,
  already-inflight and taken-by-another-rider outcomes, using `msg.sender` as
  `rider_id`. Other handlers in that file (pickup time, restaurant
  accept/decline, admin ready, adjust pickup time, shift availability) follow
  the same pattern.
- **Operational outbound sends extend beyond the rider agent.** The
  `delivery_hooks`, `takeaway_hooks` and `location_hooks` routers send directly
  through WhatsApp clients or `wa_senders`; `customer_hooks` uses a WhatsApp
  sender for restaurant-admin feedback. Overwatch and admin notices have the
  same coupling. Customer-facing notifications remain a separate concern.
- **Identity is the phone number.** `rider_id` is the digits-only phone
  (`VARCHAR(12)`) and the auth-session principal. It is also the recipient
  used to look up an opaque LangGraph thread ID through
  `ThreadHandler.get_or_create_thread(recipient)`.

The migration needs identity binding, job/message correlation and new
interaction rendering. Each `(bot, chat_id, message_id)` maps to the relevant
order/job and, for rider conversations, graph thread. Restaurant admins use
deterministic order actions and delivery notifications; only rider conversations
use the existing LangGraph agent. Repeat-until-acknowledged restaurant alerts
and rider operator takeover are proposed capabilities. An operations-group
relay and Telegram live-location ingestion are possible mechanisms, not settled
requirements of the transport migration.
The message index works whether graph threads are per rider or per rider and
job; Telegram does not decide that thread policy.

The handoff fixes FastAPI + Supabase + LangGraph as the system of record and
treats Telegram as a transport.

Two precedents exist in the estate:

- **restaurant-agents is a separate repository and deployment.** That works
  because each app owns an entire customer conversation and meets Ordelo
  through a defined set of HTTP hooks (ADR 0003, ADR 0006).
- **The customer notifier already has a channel seam.** It selects a channel
  adapter per subscription (`RestaurantAppWebhookAdapter`, `WebPageAdapter`).
  Operations messaging has no equivalent.

## Decision

1. **Telegram lives in OrdeloAgent.** Its webhook route joins the existing
   FastAPI app. No new repository is needed for the messaging adapter; durable
   scheduled work can run as a separate process from the same repository.
2. **Domain code reaches riders, restaurant admins and overwatch only through
   an operations-messaging port**, a deep module in `ordelo/ops_messaging/`.
   The rider agent's tools, operational sends from the DB-trigger routers,
   restaurant-admin feedback, and overwatch/admin alert senders all call the
   port. The customer notifier remains separate. None of these callers
   imports `aiogram`.
3. **The port speaks in domain intents, not messaging primitives.** The domain
   says *what* to communicate (offer this job, pickup is ready, here is the
   drop-off, ask for location, send this restaurant acknowledgement request or
   reminder). The Telegram adapter decides *how*: text, inline or reply keyboards,
   callback-data packing, `ReplyParameters` threading, and writing the message
   index. A generic `send_text(to, text, buttons)` interface is rejected
   because it would leak Telegram's shape (64-byte callbacks, the split
   between reply and inline keyboards, chat-scoped message IDs) back into
   every caller.
4. **Inbound updates become domain commands.** aiogram routers parse an update,
   resolve the actor and the conversation, and call transport-neutral command
   handlers. Stale-tap, already-on-a-job, taken-by-another-rider and
   same-dispatch pre-pickup cancellation checks currently inside
   `dispatch_response`, plus the other button-handler rules, move into those
   handlers before Telegram handlers are added. These handlers belong to the
   relevant domain module, not to `ops_messaging`. Postgres remains the owner
   of authoritative transitions, but current race safety is not established:
   callbacks read state before separate writes, and the checked-in assignment
   function does not demonstrate serialization across competing orders/riders.
   Verify and, where necessary, add conditional writes and narrow locking at
   those transitions. Keep orchestration and policy in Python.
5. **The Telegram adapter owns Telegram state**: identities, invites, the
   message index and the ops-relay index. The domain refers to riders by their
   internal rider reference and to rider/job conversations independently of
   Telegram chats or graph thread IDs. Identity binding authenticates a known
   principal; domain handlers still check current rider assignment, restaurant
   membership or operator permission for every action. A chat ID or callback
   payload alone is not authorization.
6. **Restaurant acknowledgement is a separate fulfilment module** in
   `ordelo/restaurant_acknowledgement.py`, used by delivery and collection.
   It coordinates the authoritative conditional status transition, reminder
   eligibility and stop rule, and escalation. It asks the messaging port to
   send notices; the Telegram adapter does not decide when to repeat or stop.
7. **Use two Telegram bots**, as clarified in this session: a restaurant-admin
   bot and a rider bot. Each has its own token, webhook secret, command menu,
   Dispatcher and freshly constructed router tree. They share domain modules
   and Telegram infrastructure within this repository.

### Two bots, different responsibilities

**Implementation sequence:** the first phase implements only the
restaurant-admin bot: secure staff onboarding, commands, order acceptance,
pickup-time/ready actions, restaurant-facing delivery notifications and durable
acknowledgement reminders. Both delivery and collection, and both web- and
WhatsApp-originated orders, retain their existing fulfilment rules.

Extract the restaurant action rules and route every restaurant-facing send
through the messaging port, including sends originating in DB hooks, rider
tools and admin/overwatch alert producers. Scope extraction to those intents;
the complete rider graph extraction is not a prerequisite for this phase.
Preserve the event bridge to the existing assigned-rider workflow and verify
food-ready and pickup-time-change notifications end to end.

The rider bot, rider onboarding, graph transport decoupling, job-specific
thread routing, location changes and operator takeover are later work.
[ADR 0012](0012-rider-threads-follow-dispatch-assignments.md) records the
selected dispatch-based thread design separately. Phase one requires no rider
thread-ID or checkpoint migration. The two-bot layout below describes the
target architecture, not two bots that must ship in the first phase.

| Bot | Handles | Execution path |
| --- | --- | --- |
| Restaurant-admin bot | Onboarding/help/login, order acceptance, pickup-time selection/adjustment, food-ready actions, order and delivery notifications, acknowledgement reminders | Verified restaurant admin -> deterministic fulfilment action -> authoritative state -> outbound intent; no LangGraph agent |
| Rider bot | Onboarding/help/login, availability, job offers and answers, job conversation, pickup/drop-off codes, authorized location requests and rider notifications | Verified rider -> dispatch/location action or rider-conversation module -> existing LangGraph where appropriate |

Command menus and callback namespaces are separate. Shared onboarding/help
code may be instantiated for both bots, but each receives bot-specific
dependencies and role checks. An unknown restaurant command must not fall
through to a rider graph. Menu visibility is not authorization. A person with
both roles can use both bots without merging their permissions or conversations.

Restaurant actions can produce fulfilment events that invoke the assigned
rider's existing graph, such as food-ready and pickup-time-change notices.
That is shared order coordination, not a restaurant-admin agent or forwarding
restaurant chat text into the rider conversation.

Use two explicit webhook destinations (for example `/telegram/rider/webhook`
and `/telegram/restaurant/webhook`) in the same FastAPI router module. Resolve
the bot from trusted route configuration, verify its own secret, then persist
the receipt under its `bot_key`. Select the outbound bot by the audience/intent,
not merely by the recipient's chat ID. Scope onboarding/invites and message
references to the bot while retaining shared internal principals.

Overwatch is an authorized audience, not a third bot or a new agent. Rider
takeover can use the rider bot's operator handlers if a group relay is selected;
restaurant escalation delivery belongs to the restaurant workflow. The exact
operator surface and destination configuration remain to be designed.

### Module ownership and interface

The interface expresses business intent: offer a job, communicate delivery
instructions or pickup readiness, provide a pickup/drop-off location, request
a current location, notify restaurant admins, or escalate to overwatch. Agent
replies also need an operation carrying text plus a neutral conversation
reference; requiring an intent does not mean replacing generated text with a
fixed template. Callers never construct keyboards or provider message objects.

| Module | Owns | Does not own |
| --- | --- | --- |
| Dispatch actions | Valid actor/offer, stale-tap and assignment checks, pre-pickup cancellation, eligibility | Telegram callback encoding |
| Restaurant acknowledgement | Manual attention, pickup-stage coordination, reminder eligibility, timeout races and escalation | Bot rendering or a new payment contract |
| Rider conversations | Job correlation, graph invocation, agent/operator control and send fencing | Telegram reply syntax or an implicit per-job thread policy |
| Location requests | Authorized request/response correlation and location eligibility | Telegram update parsing |
| Operations messaging | Intent-based outbound interface and neutral message references | Fulfilment decisions, graph ownership or reminder schedules |
| Telegram adapter | Provider ingress/egress, identity bindings, message/relay index and presentation | Deciding who may accept, cancel or take over a job |

Finalize the smallest interface against real callers during extraction. This
ADR does not require three separate Protocols, a command bus or a universal
event framework. A test adapter enables focused tests; it does not establish
that an independently reusable messaging product exists.

### Repository layout

```text
ordelo/
  agents/rider_agent.py        tools take the messaging interface; no transport imports
  dispatch_actions.py         extracted dispatch decisions; existing DB transitions
  restaurant_acknowledgement.py  delivery + collection acknowledgement, reminder and escalation rules
  rider_conversations.py      job/graph correlation, operator control and send fencing
  location_requests.py        evolved from wa_location.py; preserve demand/observation lifecycle
  ops_messaging/               the port, transport-neutral
    ports.py                   outbound interface
    models.py                  intents and neutral conversation/message references
channels/
  telegram/
    bots.py                    bot registry: one Bot + Dispatcher per bot_key
    rider/commands.py          rider-only command menu
    rider/router.py            factory: dispatch/location actions + rider graph routing
    restaurant/commands.py     restaurant-admin-only command menu
    restaurant/router.py       factory: deterministic actions and help; no graph
    operators.py               proposed operator relay/takeover handlers; surface undecided
    callbacks.py               CallbackData classes
    render.py                  intent -> text, keyboard, ReplyParameters
    adapter.py                 implements the ports; writes the message index
    identity.py                invite deep links, /start claim, identity lookup
    message_index.py
    inbox.py                   durable receipt/claim/completion by (bot_key, update_id)
watomation/routers/telegram_webhook.py  thin route: secret check, validated durable handoff
watomation/                    existing FastAPI app + DB-trigger routers; operational sends use the port
config/telegram_setting.py     per-bot token and webhook secret (AWS Secrets Manager / env fallback)
ordelo_datamodels/migrations/  minimal identity, message index, inbox, control and alert persistence
scripts/telegram_webhook.py    status | local | prod
tests/ordelo/                 domain actions/conversations/location through their interfaces
tests/ordelo/test_restaurant_acknowledgement.py  delivery + collection races and stop rules
tests/channels/telegram/       routers and adapter against recorded Update payloads
```

`channels/` is a new top-level package (add it to
`[tool.hatch.build.targets.wheel].packages`). The Telegram adapter lives there;
the thin FastAPI webhook route stays under `watomation/routers/`, matching the
current route layout.

Names above indicate ownership, not a requirement to create every file or table
up front. Reuse existing domain models, auth-session principals and persistence
where they already express the needed concept. Extract responsibilities as
their callers move; avoid a repository-wide rename of `watomation` or a new
top-level `services` hierarchy as part of this migration.

### Using `tgram_starter` as a reference

The starter is a disposable learning app, not the production package to import.
Reuse its patterns for FastAPI lifespan/client cleanup, typed callbacks,
keyboard construction, invite deep links and contact-ownership checks.
Webhook/command registration remains an explicit per-bot setup operation.

Do not copy its singleton `_dp` and module-level router instances into the
two-bot composition: calling `build_dispatcher` twice currently returns the
same Dispatcher and replaces its settings. Build a fresh router tree for each
bot. Replace in-memory invite/order dictionaries with authoritative persistence
and current role/assignment checks. Its webhook catches handler failures and
returns success without durable recovery; production uses the inbox described
below. Raw-update printing and demonstration echo/order handlers are not
production behaviour. Its Mini App checkout is an interaction example, not a
new customer-ordering requirement or evidence of a restaurant agent.

### Acknowledgement and durable work

Manual acknowledgement and completing pickup-time selection are different
stages. Stop initial attention reminders after the first valid acknowledgement;
do not silently abandon an accepted order with no pickup time. The later
stage's reminder/escalation policy needs an explicit decision. Preserve
creation-time configured-auto suppression (ADR 0001) and existing timeout
fallback semantics until separately changed. Every manual and timeout writer
must condition its transition on current state; delivery and collection retain
their distinct lifecycle and payment outcomes.

Do not introduce a restaurant Reject button as a transport change. The current
sender disables Decline, and the delivery decline handler reopens dispatch by
setting `unassigned`. Rejection and cancellation/payment semantics must be
resolved before exposing that action.

Restaurant alerts that repeat until acknowledged need a durable ledger and a
scheduled claim-and-send path, for example a database job calling a hook or a
separate worker from this repository. Each attempt checks current fulfilment
state and stops that stage's reminders when it is resolved or no longer eligible.
Persist the alert obligation with the qualifying order transition, or recover
it through a database sweep. A ledger created only after a fallible DB-to-HTTP
notification can lose the entire obligation. The hook may accelerate work.
Scheduling alone cannot prevent duplicate sends after an ambiguous failure;
claims, idempotency and reconciliation are required. A sender accepting a
request does not prove that an admin received or read the message. The customer
notifier's at-most-once callback policy (ADR 0006) does not apply to these
operational alerts.

The inbound-update inbox is separate from the reminder ledger. Verify the
webhook secret and atomically persist/deduplicate `(bot_key, update_id)` before
returning success; workers claim and complete that receipt with crash recovery.
Duplicate receipts must preserve unfinished work. Marking an update as seen and
then launching an in-memory task can permanently lose it. Replayed processing
still needs idempotent domain actions; this does not promise exactly-once sends.
This receipt policy follows Telegram's documented retry-on-unsuccessful-response
contract ([Bot API](https://core.telegram.org/bots/api#setwebhook)).

## Considered options

- **Separate repository and service (a "Telegram gateway") that calls
  OrdeloAgent over HTTP.** Rejected. Its interface would be nearly as wide as
  its implementation: offer accept/decline with the atomic race, pickup-time
  selection, admin ready and adjust, location ingest, rider-graph invocation,
  operator takeover with fencing, and alert acknowledgement. Each agent tool
  send would become a network call. Coordinating takeover with in-flight
  graph work and fencing its sends would cross that network seam. The
  message-index lookup and the dispatch transaction would sit on opposite
  sides of a network. Deletion test: removing the gateway would not remove
  complexity; it would move back into OrdeloAgent unchanged. The
  restaurant-agents precedent does not carry over, because those apps own
  their conversation and graph behind a narrow hook contract, whereas the
  rider conversation *is* OrdeloAgent's rider agent.
- **Separate repository published as a shared transport library.** Rejected.
  It has one consumer, so it adds versioning and release overhead with no
  leverage.
- **Keep it in this repository but call aiogram directly**, the way PyWA is
  called today (`ctx.tg_bot.send_message` inside tools, rules inside aiogram
  handlers). Rejected. It swaps PyWA coupling for aiogram coupling, copies
  `dispatch_response`-style rules into a second set of handlers, and makes
  every domain test depend on a transport fake.

## Consequences

- **Rider threads follow assigned dispatches in a later phase.**
  [ADR 0012](0012-rider-threads-follow-dispatch-assignments.md) selects
  `ordelo:rider:dispatch:<dispatch_id>` and records the required changes to
  lookup, invocation, alert cues, debug and closure. Current recipient-based
  behaviour remains the implementation until that work is undertaken.
  Telegram message indexing and simultaneous rider delivery capacity remain
  separate concerns; this decision does not enable multiple active deliveries.
- **Rider identity.** The internal rider reference stays the domain key. The
  Telegram user ID is a mapping owned by the adapter. Phone-based flows
  (`/login` and `/sysadmin` session links, auth-session principals) need
  Telegram-command equivalents that resolve through `telegram_identities`.
- **Extraction comes before the adapter.** The rules in the WA callback
  handlers move into their owning domain modules first. Test business outcomes
  through those modules' interfaces, using a messaging test adapter. Replace
  transport-coupled assertions only after equivalent behaviour is covered;
  retain adapter contract tests.
- **The webhook remains in the current FastAPI deployment.** Configuration
  gains one token and webhook secret per bot. The local testing runbook gains
  dev-bot webhook switching via `scripts/telegram_webhook.py`; webhooks are
  never set on app startup. A durable reminder worker may be deployed
  independently from the same repository.
- **Startup construction must become explicit.** `config/__init__.py`
  currently eagerly imports WABA configuration and clients. Construct channel
  dependencies at application/worker startup and close them on shutdown;
  independent process entrypoints must load only their required dependencies.
- **Location is a lifecycle, not just a send.** Evolve `WaLocation`'s existing
  demands, observations and assignment validation into a neutral module.
  Normalize provider message references and persisted source fields. Preserve
  graph history and deterministic request correlation; neither a parallel
  location store nor Telegram live-location tracking is decided here.
- **Graph decoupling includes state and effects.** Replace provider-specific
  reply IDs, location-request fields, contacts and reactions, not just
  `ContextSchema.wa_client`. Preserve `/dontRespond` behaviour and explicit
  closure of the intended conversation. Operator takeover requires durable
  control state and serialized sends or fencing against stale graph work;
  checking a flag once before a send is insufficient.
- **Payment and printer ownership remains unchanged.** Preserve collection
  capture at finalized pickup time (ADR 0002), the existing payment contract
  (ADR 0004), and pay-at-restaurant print-only behaviour. Replacing a kitchen
  receipt with Telegram does not disable external printing. Printer retirement
  requires a separate decision across the payment/printing owners.
- **Two bots share infrastructure, not command routing.** Each receives only
  its intended handlers and dependencies. Bot-scoped inbox/message keys and
  separate configuration prevent the same numeric identifiers being confused.
- **Risk:** Telegram ingress shares a process with the dispatch hooks, so a
  slow or flooded handler competes with them. Mitigation: verify the secret,
  deduplicate through the bot-scoped inbox, return after durable receipt, and
  process work with bounded concurrency and recovery. Separate domain ordering
  and locks are still needed for concurrent updates to the same job.

## Migration acceptance checks

These are implementation gates, not claims that this review tested runtime
behaviour or verified the deployed database.

**Phase-one gates:** restaurant-facing outbound coverage, restaurant identity
and command authorization, confirmation/reminder races, durable ingress and
recovery, payment/fulfilment preservation, and regression of resulting rider
notifications. Apply these to delivery and collection from both ordering
origins. Full rider outbound coverage, dispatch/thread concurrency, location
and takeover gates below apply when the rider phase is implemented; they are
not prerequisites for shipping the restaurant-admin bot.

| Area | Required evidence |
| --- | --- |
| Outbound coverage | Rider graph, all four operational DB-hook callers, restaurant/admin and overwatch sends use the interface; provider imports remain inside adapters/composition |
| Bot separation | Distinct commands, router instances, secrets and bot selection; restaurant commands are deterministic and never start a restaurant-admin agent, while resulting fulfilment events may invoke the assigned rider's graph; wrong-bot callbacks/invites are rejected; identical update IDs from different bots remain independent |
| Dispatch | Wrong actor, stale offer, two riders accepting one order, one rider competing for two orders, duplicate update and same-dispatch pre-pickup cancellation preserve allowed transitions |
| Restaurant confirmation | Competing admins and stale timeout cannot overwrite the winner; configured-auto suppression holds; initial acknowledgement and missing pickup time have distinct handling |
| Identity and control | Revoked restaurant/operator permission, old job messages and graph work completing after takeover cannot authorize stale actions |
| Location | Responses match the authorized rider/order/dispatch request and enter the right conversation; invalid and unsolicited observations follow existing eligibility rules |
| Reliability | Restart after receipt, missing DB hook and ambiguous send outcome recover without losing the obligation or claiming confirmed delivery |
| Restaurant attention | Real-device pilot measures acknowledgement and escalation with locked/backgrounded, muted, offline and battery-restricted phones before relying on Telegram operationally; backend persistence alone does not establish audible attention |
| TEST3100 | Initial offers and missed-dispatch notices recheck exact order items and current eligibility/overwatch membership using internal rider identity (ADR 0010) |
| Existing journeys | Both origin channels and fulfilment modes retain payment, customer-notifier, checkout-thread and configured-auto contracts (ADRs 0001–0010) |

## Evidence and document authority

The handoff is a proposal/discussion record. This ADR incorporates later session
clarifications; it remains Proposed. Accepted ADRs 0001–0010 govern retained
contracts. Where descriptive guides conflict, the checked-in implementation
describes current behaviour, including defects; historical plans and release
reports do not establish deployed behaviour.

Principal source checks: `on_callback_wa_handler.dispatch_response`,
`agent_app_handlers.initial_handle_of_rider_response`,
`job_assign_dispatch.sql`, `rider_agent.py`, `wa_location.py`,
`delivery_hooks._handle_restaurant_timedout`, the collection equivalent,
`wa_senders.admin_order_reciept`, `config/__init__.py`, and the reference
`tgram_starter/{app,bot_factory,invites}.py` plus its handlers and Mini App.

## Revisit when

- A second independently owned system needs the same bots and a stable remote
  interface has emerged. Shared bot use alone does not require a separate
  repository; revisit the split when ownership and release cycles diverge.
- Telegram ingress needs isolation or scaling independent of dispatch. Before
  splitting the repository, consider running the same image as a second
  process with a different entrypoint.
- A different owner takes over operations messaging.

## Amendment - 15 October 2026 (step-1 restaurant-admin scaffold)

Decided while planning [the scaffold](../../plans/telegram-rest-admin-scaffold-plan.md);
the sections above are otherwise unchanged.

- **Settings file and keys.** The settings module is `config/tgram_setting.py`
  (singular, matching `waba_setting.py`), not `config/telegram_setting.py`. One
  `TgramBotSettings` class is built per bot from AWS secret keys
  `tgram_<bot_key>_{bot_token,bot_username,webhook_secret,webhook_base_url}`.
  Keys are required (revised 15 Oct 2026): a missing or malformed bot token or webhook
  secret raises at import and the service refuses to start; it never runs silently without the bot.
- **Bot key and route.** The restaurant-admin bot's key is `rest_admin`; its
  route is `POST /telegram/rest-admin/webhook` (slug = key with `_` -> `-`).
  The rider bot later adds `tgram_rider_*` keys and `/telegram/rider/webhook`.
- **Construction timing.** aiogram `Bot` objects are built when `config` is
  imported (`from config import rest_admin_bot`), because building one opens no
  connection and it matches how `_async_wa_client` is exported. This refines
  "Startup construction must become explicit": Dispatchers and router trees are
  built in the FastAPI lifespan by `channels/telegram/bots.py` (fresh per bot),
  and bot sessions are closed on shutdown. Dispatchers stay out of `config` to
  avoid a circular import with domain modules.
- **Restaurant-admin identity (revised 15 Oct 2026, replaces the earlier contact-share plan).**
  Admins are linked by a private invite, not by matching a shared contact.
  `t_invites` rows (`rest_ref`, `phone_number`, database-generated
  `invite_code`, status, expiry) are created by the operator and sent over a
  private channel as `t.me/<bot>?start=<code>`. `/start <code>` shows the
  restaurant name and asks for confirmation; a tap on Yes claims the invite in
  one atomic `UPDATE` (`t_claim_invite`), filling `telegram_user_id`,
  `telegram_chat_id`, username and `claimed_at`. The contact-share check was
  dropped because the links go only to numbers the operator entered and
  admins were reluctant to share their number; `phone_verified` stays in the
  table (never set yet) for a later flow. The residual risk is a forwarded link
  claimed by the wrong person first: the operator sees the Telegram name on the
  claimed row and revokes (`status = 'revoked'`). A claimed invite only
  authenticates; future restaurant actions must still check the row is
  `claimed` (revocation takes effect on the next action) and the restaurant.
- **Ingress in step 1.** Step 1 handles updates inline (secret check, timeout,
  log failures, always 200) and only serves read-only commands. The durable
  inbox in "Acknowledgement and durable work" is a hard gate before the first
  state-changing handler (order acceptance, pickup time, ready).
- **Test bot.** Until a dedicated bot exists, the `tgram_starter` dev bot also
  serves as the restaurant-admin test bot. A bot has one webhook, so whichever
  URL was set last receives all updates.


## Amendment 2 - 15 October 2026 (restaurant-admin order alerts, phases 2-5)

Decided in the second grilling session of
[the plan](../../plans/telegram-rest-admin-scaffold-plan.md) (decisions D11-D27).
It supersedes "Ingress in step 1" above where they differ.

- **At-most-once inbox (D21).** Every update is claimed in `t_inbox` by
  `(bot_key, update_id)` before any handler runs (`InboxMiddleware`, an outer
  middleware on `dp.update`), and a duplicate is skipped even when the first attempt
  failed. If the inbox is unreachable the update is handled anyway (fail open): the
  state-changing SQL functions are atomic on their own, so a double delivery cannot
  double-apply an order action. The webhook route still answers 200 after the secret
  check; the real outcome is the `t_inbox` row.
- **Shared decision functions (D18).** WhatsApp and Telegram both record an
  Accept/Decline and the pickup time through `restaurant_order_decide` and
  `restaurant_order_set_pickup`, so there is one atomic rule and one result
  vocabulary. The existing `restaurant_confirmation_status` trigger still fires the
  webhook that handles payment, customer messages and WhatsApp pickup prompts.
- **Terminal delivery decline (D15/D16, fixes R1-a).** The decline sets
  `delivery_summary.status = 'declined'` in the same `UPDATE` as the decision (the
  constraint now allows it); the old handler set `'unassigned'` afterwards, which made a
  declined order dispatchable. The delivery decline handler mirrors takeaway: cancel
  the payment unless pay-at-restaurant, web customers get a `restaurant_declined`
  event (with a `queue_release` fallback), WhatsApp customers a direct text. The
  WhatsApp Decline button stays commented out (D17): Decline is Telegram-only.
- **Order cards (D24, D26).** An order alert is one deep module, `OrderCards`
  (`remind`, `refresh`; `tap` in phase 5). The database is authoritative and is read
  before every send and again after it; the `t_sent_messages` ledger is cleanup only.
  A repeated reminder is a new message and the previous copy in that chat is deleted
  (so the phone notifies); when the order is decided every open copy is edited to the
  final state, never deleted. A 5-second SQL sweep (`job_t_order_alerts`) seeds the
  reminder schedule, finds stale copies and posts to the app; checkpoints are marked
  only on a 2xx. Copies are claimed in SQL (`FOR UPDATE SKIP LOCKED`), so up to three
  workers need no shared state.
- **Order taps (D14, D25, D27).** Every tap goes through one handler, `OrderCards.tap`,
  and the SQL wrappers `t_order_decide` / `t_order_set_pickup`, which authorise the
  Telegram **user** (a claimed invite for the order's restaurant and the invite phone in
  `restaurant_master.admins`) and then call the same shared decision functions as
  WhatsApp. A chat id never authorises anything, so a group chat works unchanged. The
  tapper's own copy and everyone else's are redrawn from the database after every
  outcome, including a refused tap.

## Amendment 3 - 22 October 2026 (rider bot, phases R0-R6)

Decided in the rider design session on 22 October 2026 (decisions D39–D54). See the [Telegram guide](../telegram-layer.md) for the rollout record.
It supersedes the rider parts of this ADR where they differ.

- **Rider identity lives on the domain row (D40), not in the Telegram adapter.**
  `rider_master` gains `tuid` (unique), `tcid`, `t_username`, `t_first_name`,
  `t_linked_at`, `phone_verified` and `channel`; `rider_id` becomes `NOT NULL UNIQUE`.
  Decision 5's "the Telegram adapter owns identities" holds for restaurant admins
  (`t_invites`) but not for riders: a second identity table would duplicate the rider,
  and the owner wants one table. Writes still go only through service-role RPCs
  (`telegram/t_rider_onboarding.sql`); `tuid` authorises, `tcid` addresses (D25).
- **No invites for riders (D39).** One generic link; the rider proves the phone with
  Telegram's contact button and the bot accepts it only when
  `contact.user_id == from_user.id`. Unknown phones become `status = 'inactive'`
  riders, and dispatch now requires `status = 'active'` (D41).
- **One channel per rider, fixed per dispatch (D43, D44)**, instead of the restaurant
  "both channels" rule (D28). A job conversation never moves between apps.
- **The rider port is `RiderMessenger` (D45), deliberately not a pure intent port.**
  Decision 3 rejected a generic `send_text(to, text, buttons)`. `RiderMessenger` is
  bound to one rider and one channel, so callers never pass addresses, keyboards or
  callback data; but its operations take the text the callers already write
  (WhatsApp style), because moving 20+ messages into two adapters would risk changing
  the WhatsApp wording, which the owner ruled out. The adapters own rendering, reply
  threading, reactions, offer buttons and editing a closed offer in place (D49).
- **The rider bot is optional at start-up (D54):** registered only when its token is
  configured, unlike the restaurant bot.
- Thread and pause decisions: ADR 0012 Amendment 1 and ADR 0013.

## Amendment 4 - 22 October 2026 (selective Telegram inbox)

This supersedes Amendment 2's global inbox requirement (D21) and any earlier
description of a durable receipt queue. The webhook acknowledges a valid update
with HTTP 200 before background handling; `t_inbox` deduplicates selected work
across workers but cannot recover work lost after that acknowledgement.

- Protected handlers opt in through `channels/telegram/inbox.py:process_once`:
  restaurant order-card and kitchen buttons, invite Yes, verified rider contact
  linking, rider town/vehicle choices, rider offer Accept/Decline, rider job-card
  buttons (including the job-card Cancel tap `rj1:<d>:cx`, the cancel Yes/No `rc1`
  and the cancel-reason tap `rr1`), and rider text only after finding an active Telegram job thread.
  The rider text lookup and thread touch happen before the claim.
- Read-only commands, invite No, invalid contacts, fallback, scratchpad and
  unmatched updates run without inbox RPCs. Redelivery may repeat their reply.
- A protected first delivery claims and finishes as `done` or `failed`; a duplicate
  skips the handler. A claim failure stays fail open and does not call finish.
  For rider agent turns, `done` records that the turn was queued, not its result.
  The business RPCs retain their own atomic guards against separate button taps.
- Keep `t_inbox` and its two RPCs. No database migration is required.

## Amendment 5 - 24 October 2026 (proposed: restaurant-admin roster and phone-verified link)

Decided in the admin-roster grilling session ([plan](../../plans/restaurant-admin-roster-onboarding-plan.md),
decisions D1-D13; terms in `CONTEXT.md`: Admin roster, Admin record, Admin link, Admin channels). It supersedes the
"Restaurant-admin identity" bullet of Amendment 1 and every description of `t_invites` as the way admins join.

- **Admins prove their phone, like riders (D2).** The restaurant bot asks for Telegram's contact button and accepts a
  contact only when `contact.user_id == from_user.id`. Private per-phone invites are retired (D7): the invite's phone was
  never checked, so a mistyped or forwarded invite produced a linked admin who received nothing, or the wrong person. The
  reason contact share was dropped on 15 Oct (admins reluctant to share a number) is outweighed now that the rider bot
  runs the same flow live and operators want one link for everybody.
- **Membership stays on `restaurant_master.admins` (D3).** It is the authority on who is an admin of which restaurant; a
  person may be on several lists. A new table `restaurant_admin` (one row per phone, the admin record, D4) holds the
  Telegram link and the admin's channels and confers no authority by itself. This keeps decision 5's spirit (the domain
  row is not duplicated) while giving admins what riders have on `rider_master` (Amendment 3, D40).
- **Unknown numbers are refused (D5)**, unlike riders (D41): an admin can accept and decline real orders, so only an
  operator enrols one, by adding the phone in the sys-admin page. Ops is told about a refused number.
- **Channels per admin (D6)** replace the "both channels, always" rule (D28) for restaurant admins: WhatsApp, Telegram or
  both, never none; no record means WhatsApp only; linking sets Telegram only. Channels decide where messages go, never
  what an admin may do: authorisation stays per Telegram user (D14) through `admin_for_tuid()` / `t_order_admin_phone()`.
- **Link moves and refusals follow the rider rules (D8, D42).**
- **One WhatsApp seam.** Every restaurant-facing WhatsApp send goes through the restaurant notifier, whose WhatsApp
  adapter asks `admin_roster.whatsapp_phones()`; it falls back to `restaurant_master.admins` on any fault, so a roster
  problem can duplicate a message but never silence WhatsApp.
- **Sequence (D12):** P1 roster and link (Telegram reads admin records or claimed invites), P2 WhatsApp honours channels,
  P3 cut-over removes the invite branches and functions. The `t_*` function names and signatures stay (D11).

## Amendment 6 - 8 December 2026 (the rider job card is a live card)

The offer is unchanged: once assigned it reads "✅ The job is yours" with no buttons (D49). The job card (the delivery instructions) is redrawn in place on Telegram at each phase (assigned, confirm, picked up, cancelled, reason given, delivered) by one port method, `update_job_card`. Text and buttons come from a pure view (`ordelo/rider_messaging/job_card.py`). Cancel lives on the job card; the Yes/No confirmation swaps the card's keyboard. WhatsApp cannot edit, so `update_job_card` does nothing there. The cancelled card carries no buttons: after a confirmed cancel one new last message, sent by `ask_cancel_reason`, asks "Why did you cancel *ORDER*? Tap one:" with the reason buttons (the reason list on WhatsApp), because the old card is scrolled out of sight; the rider is not told the job went to other riders, and a Telegram tap edits that message to "Thanks, noted: <label>". The cancel reason is a fixed button (`ordelo_config.RIDER_CANCEL_REASONS`), written by the server-only RPC `rider_cancel_reason_set` without the agent. Decided 2026-12-08.
