# Ordelo WhatsApp conversation, discovery and threads

Design for conductor review. Source traced in the current bloop workspace at `9376bbf`. The work order and proposed SQL below are for implementation after the conductor instructs it. Live database definitions, rollout state and provider delivery were outside this review.

## Owner decisions, 7 December 2026: the SFCS pattern

Agreed in a grilling session; recorded as restaurant-agents [ADR-0029](../../../restaurant-agents/docs/adr/0029-ordelo-peer-conversation-follows-sfcs-agent-pattern.md). The "As built" section below describes what shipped at the ADR-0029 cutover (7 December 2026). Terms: **chat thread** and **linked order** ([glossary](../../GLOSSARY.md)).

The [8 December thread resolution and retention amendment](thread-resolution-and-retention.md) supersedes
the original routing and retention decisions below. The operational sections describe the amended behaviour.

### Decisions

| # | Decision |
| --- | --- |
| D1 | Every inbound customer message, STOP included, enters the peer's LangGraph and is recorded in the chat thread. The webhook handler only validates, deduplicates and passes the message and `wa_name` (`msg.from_user.name`). |
| D2 | Mirror SFCS: app-owned `AgentState` with raw `messages` (`add_messages`), `wa_name`, `retain_thread`, `ask_for_consent`, saved details, per-linked-order fields (order number, milestone, SFCS-style flags, version) and the private secrets; compiled with `AsyncPostgresSaver(pool)` like `agent_runner.run_rest_graph_with_custom_msg`, including its tool-tail repair. The bespoke turns store, ingress gate and egress screens are deleted. Old-shape ORDELO_WA threads are closed at release. |
| D3 | A new thread is seeded with `wa_name` and a system message to call `send_welcome_message(answer)`: one message with "Hi, {wa_name}! Welcome to Ordelo…", the answer to the first message if any, and the app-built **Open menu** URL button. Generic greeting without a usable name. No deterministic welcome fallback: during a model outage the turn fails, as in SFCS. |
| D4 | Every reply goes through an action tool returning `/DoNotRespond`: menu link (one URL button), up to 3 reply options, a list (≤10 rows), Yes/No cards. Button payloads use the shared `CallbackButtonData`; taps re-enter the graph. Plain text only when a tool fails. |
| D5 | Lookups are LangChain tools run in the graph, their structured results passed back to the model, which writes the answer: list towns, restaurants in a town, menu search, opening hours, delivery/collection eligibility (public storefront reads, no shared key; postcode passed out-of-band), and order status via `ordelo_wa_status(sender)` (existing authorisation; S3 details only after the order-page check). Replaces `render_discovery`. |
| D6 | STOP (and soft requests to stop): the agent sends a Yes/No card; the callback runs the opt-out on Yes. During a model outage the graph fallback sends the same card. Untapped: updates continue, with a reminder line on the next update. Supersedes ADR-0028's immediate STOP. |
| D7 | One-use tokens (`ORDELO-INV-`, `ORDELO-ME-`, `ORDELO-RETURN-`) are routed by the graph straight to their tool with the token out-of-band; the thread records a placeholder; the model writes the conversational part from the tool's outcome. Invitation redemption resolves the chat thread so the order is linked to it. |
| D8 | Association: the chat thread id is recorded on the ordering link's entry when the agent creates it and on invitation redemption, and carried onto the order's subscription (`chat_thread_id`); the linked order is also kept in `AgentState`. Never inferred from a phone number. |
| D9 | Order events: one durable queue stages a graph event for every milestone change (`ordelo_wa_progress_state`) or new customer event (`order_customer_event`), with a monotonic version. `/order-event-wake` (ticket) replaces `/progress-wake`; the claim returns the linked chat thread, version, milestone, new events and whether an update is due. The graph runs `persist_only` on that thread: updates the order fields and `retain_thread`, records an authoritative system message, and sends the existing update text (with buttons) when due. Late or duplicate versions change nothing. An event whose chat thread is closed is recorded as dropped. No legacy (unlinked) send path. |
| D10 | `/details-wake`: the check code, private order-page link and handover code are put into `AgentState` via `state_update_dict` and the tool sends them. Supersedes ADR-0027's hash-only property for chat sends (owner: the database is access-controlled). |
| D11 | `retain_thread` is true while any linked order is open, false once all are delivered, collected or cancelled. ORDELO_WA threads join `job_terminate_stale_active_threads` selection by the checkpoint's `retain_thread` and are posted to an SFCS-style `/thread-hooks/ORDELO_WA/terminate-stale-active-threads`; the agent calls `capture_marketing_consent` (when `ask_for_consent`) or `terminate_conversation`. Delete `/conversation-idle-wake`, `ordelo_wa_idle_threads`, `ordelo_wa_thread_held`, `ordelo_wa_idle_claim`. |
| D12 | The peer may import and reuse shared `restaurant_agent_runtime.rest_agent` primitives and tools from SFCS/BNAT (ADR-0026 amended; its isolation test relaxed). It still constructs no `RestaurantRuntime`, `GraphAdapter` or Operational Lookup Cache (constitution); tools needing the restaurant `ContextSchema` are mirrored. |

**D11 amended (owner, 7 Dec 2026):** for ORDELO_WA threads the stale-thread job decides retention from database facts, not the checkpoint. A thread is retained while a live subscription on that chat thread (`ordelo_wa_subscription.chat_thread_id` = thread, not stopped, not expired) has an open order (`ordelo_wa_progress_state` not delivered, collected or cancelled), or while an unused ordering link issued from it (`ordelo_wa_entry.chat_thread_id` = thread, unclaimed, unexpired, created under 2 hours ago) exists; otherwise it is eligible after 10 minutes idle. Restaurant threads keep the checkpoint rule. The peer keeps `retain_thread` in `AgentState` for the agent's own reasoning, but the job no longer reads it for ORDELO_WA. Never matched by phone number. Why: a customer who checks out more than 10 minutes after their last chat message would otherwise have a closed chat thread and get no order updates. Implemented in `ordelo_datamodels/agent_threads/job_terminate_stale_active_threads.sql`.

### Work order

1. **SQL (OrdeloAgent, isolated DB first).** `chat_thread_id` on `ordelo_wa_entry` and `ordelo_wa_subscription`; `ordelo_wa_entry_create` and `ordelo_wa_redeem_invitation` take it (old signatures dropped in the same transaction); `ordelo_wa_entry_subscribe` copies it. New order-event queue with stage, claim and finish RPCs (version, dropped/superseded outcomes, retention). Stale-thread job selects ORDELO_WA by checkpoint `retain_thread` and posts to the peer route; drop the idle selector, hold and claim. Remove the `/progress-wake` staging. Headers, grants, tests (`tests/sql`), guide build.
2. **OrdeloAgent Python.** `wake_pending` stages order events and posts `/order-event-wake`; remove the progress wake; tests.
3. **Peer graph (restaurant-agents).** `AgentState`, runner with checkpointer and repair, seeded welcome, action tools with `CallbackButtonData`, lookup and status tools, token routing, STOP Yes/No card and callback, consent and terminate tools, order-event and details `persist_only` runs, stale-thread route. Delete the turns store, text screens, intent classifier routes, fixed reply paths, `/progress-wake` and `/conversation-idle-wake`. Relax the isolation test.
4. **Tests.** The five acceptance checks: first message (named welcome + link, question answered), hours tool result composed by the model ("What time does BNAT open tomorrow?"), linked event runs the graph with no send due and informs the next turn, duplicate/out-of-order versions and another customer's order never enter the thread, STOP card and event processing during a model outage. Full suites in both repos.
5. **Docs.** Rewrite the superseded sections of this plan and `docs/ordelo-wa-operations.md`, peer `DEPLOYMENT.md`, glossaries, SQL headers and docstrings both ways.
6. **Live.** Guarded SQL apply with drift check, close old-shape ORDELO_WA threads, then TEST3100 checks through WhatsApp Web and Telegram (verify-test-order-local-setup).

## As built (ADR-0029 cutover, 7 December 2026)

The decisions above are implemented. The SQL was applied live on 7 December 2026 (22:4x UTC). The earlier design in this file (deterministic menu branch, turns store, ingress and egress text screens, idle wake and its hold, claim and selector) was replaced and is in git history. Operations: [ordelo-wa-operations.md](../../docs/ordelo-wa-operations.md). Peer deployment: [DEPLOYMENT.md](../../../restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md).

### Graph execution and conversation data

- **Inbound.** [`inbound.py`](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/inbound.py) only validates (bound client, sender), deduplicates and passes the text and `wa_name` to the runner. STOP enters the graph like any other message.
- **Runner.** [`runner.py`](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py) `GraphRunner` takes the chat thread from `ordelo_wa_thread_for_turn`, compiles with `AsyncPostgresSaver(pool)`, holds a per-sender lock, repairs a malformed tool-call tail (`_repair_malformed_tool_call_tail`, as in SFCS), and runs event work `persist_only` with `state_update_dict`. A new thread is seeded with `wa_name` and the instruction "Call tool send_welcome_message".
- **State.** [`graph.py`](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py) owns `AgentState`: `messages` (`add_messages`), `wa_name`, `welcomed`, `retain_thread`, `ask_for_consent`, `linked_orders` keyed by order number (milestone, version, subscription id, flags), `private_details`, `pending_stop`, `consent_prompt_until`. No restaurant `RestaurantRuntime`, `GraphAdapter` or lookup cache is built (D12).
- **Model outage.** There is no deterministic welcome or menu reply; the turn sends nothing, as in SFCS. Exceptions: a STOP card is still sent, and order events and private details are processed without the model.

### Discovery authority and interfaces

Lookup tools return structured results to the model, which writes the answer: `list_towns`, `restaurants_in_town`, `search_menu`, `opening_hours`, `order_eligibility` (delivery or collection; a postcode in the text is passed out of band and masked in the model history) and `order_status` (`ordelo_wa_status`, the existing chat authorisation). They read the public storefront and availability endpoints, with no shared key.

### Replies and action tools

Every reply goes through an action tool that returns `/DoNotRespond`; buttons carry `CallbackButtonData` payloads and taps re-enter the graph.

| Tool | Sends |
| --- | --- |
| `send_welcome_message` | "Hi, {wa_name}! Welcome to Ordelo…" (generic without a usable name), the answer to the first message and an **Open menu** URL button. The link's entry token is stored with `ordelo_wa_entry_create(token, sender)`. |
| `send_menu_link` | The answer with an **Open menu** button (town-scoped when known). |
| `send_options`, `send_list`, `send_yes_no` | Up to 3 reply buttons, a list of up to 10 rows, a Yes/No question. |
| `confirm_stop` | The STOP Yes/No card (below). |
| `capture_marketing_consent`, `terminate_conversation` | Only on a stale-thread run (below). |

### Voluntary returning-customer journey

One-use tokens `ORDELO-INV-`, `ORDELO-ME-` and `ORDELO-RETURN-` go to a `redeem` node out of band; the thread records "[one-use Ordelo token]" and the node's outcome as a system message. INV redeems the invitation for the destination, then the graph adds the order to the current thread’s `linked_orders`. ME issues the checkout saved-details code. RETURN claims the pre-checkout saved-address code by calling `ordelo_wa_return_challenge_claim` directly (peer `profile_return.py`) ([`profile_return.py`](../../utils_common/ordelo_wa/profile_return.py), [`ordelo_wa_profile_return.sql`](../../ordelo_datamodels/ordering/ordelo_wa_profile_return.sql)); the browser shows the saved address only after that code and the full postcode match.

### Chat thread association

Each sending claim resolves the subscription destination's current ORDELO_WA thread under the allocator lock.
It starts a thread when needed and returns the resolved `chat_thread_id` and `thread_started`. The peer puts the
order context in that thread, sets `welcomed` and skips the greeting. The legacy stored fields are pending cleanup.

### Order events

1. OrdeloAgent [`wake_pending()`](../../utils_common/ordelo_wa/progress.py) calls `ordelo_wa_stage_order_events` and posts each ticket to `POST /order-event-wake` (`X-Ordelo-Event`; 204, handled in the background).
2. Staging ([`ordelo_wa_progress.sql`](../../ordelo_datamodels/notifications/ordelo_wa_progress.sql), table `ordelo_wa_order_event`) writes a row on a milestone change or new customer events. Versions are monotonic per order; a superseding ticket carries every unclaimed event; new events are those not yet in any event row for the order.
3. `ordelo_wa_order_event_claim` returns `claimed`, `superseded`, `dropped` (subscription or destination ineligible) or `missing`, with the subscription, order, chat thread, version, current milestone, events, `update_due` (decided at claim against `sent_state`), destination and `town` (the storefront town slug from the order's checkout session, `web_session_meta.town_slug`, or null; the peer builds the order-page URL `/town/{town}/orders/{order}` from it).
4. The peer runs the graph `persist_only` on that chat thread: an authoritative system message, `linked_orders` and `retain_thread` updated. A version not above the stored one for that order changes nothing. When `update_due`, it sends the update text ending "Reply STOP to stop updates." as a link card with one **Track order** button when `order_pages` holds the order-page URL, else as plain text (a reminder line replaces the STOP line while a STOP card is pending; 8 Dec 2026 in-progress-chat-fixes), then `ordelo_wa_order_event_finish` (accepted or unconfirmed), then `ordelo_wa_handover_claim` for rider assigned or on its way. All order-event handling runs under one app lock.

Rows move through `pending`, `attempted`, `accepted`/`unconfirmed`, `superseded` or `dropped` and are purged after 90 days by `ordelo_wa_purge`.

### Private details

`POST /details-wake` (`X-Ordelo-Details`) is unchanged on the OrdeloAgent side. `ordelo_wa_rich_claim`, `ordelo_wa_private_link_claim` and `ordelo_wa_handover_claim` return the destination's resolved `chat_thread_id` and `thread_started` after their proof checks pass. The peer writes the check code, private order-page link or handover code into that thread's `private_details` with `state_update_dict`, and a graph node sends them (D10).

### STOP

Bare STOP (marketing and updates) and soft requests such as "stop updates" (updates only) get a Yes/No card from `confirm_stop`; its one-use hashed tokens live in `pending_stop` for 24 hours. **Yes** runs `ordelo_wa_dual_stop` or `ordelo_wa_stop` and clears the linked orders; **No** keeps updates. If the card is not answered, updates continue with a reminder line.

### Retention, stale close and consent

The shared `job_terminate_stale_active_threads_new()` uses the latest root checkpoint's `retain_thread`
and the configured idle period from `ordelo_wa_stale_minutes()` (default 10 minutes). The peer rechecks both
before asking for consent when due or closing the thread. Normal closure sends an inactivity notice only when
the thread contains a customer message. An idle period of 24 hours overrides retention and pending cards.
At that cap the peer closes directly and sends nothing. The hook uses the same request body as SFCS.

### Removed

Peer: the turns store (`ConversationStore`), `privacy.py` ingress and egress text screens, the `intent.py` classifier, the deterministic menu branch, `idle.py`, `/progress-wake` and `/conversation-idle-wake`. SQL ([`ordelo_wa_order_event_cleanup.sql`](../../ordelo_datamodels/migrations/ordelo_wa_order_event_cleanup.sql)): `ordelo_wa_delivery`, `ordelo_wa_stage_progress`, `ordelo_wa_claim`, `ordelo_wa_finish`, `ordelo_wa_idle_threads`, `ordelo_wa_thread_held`, `ordelo_wa_idle_claim`.

### Tests

- restaurant-agents: [`apps/ordelo_agg/tests/`](../../../restaurant-agents/apps/ordelo_agg/tests/) (`test_conversation.py`, `test_app.py`, `test_progress.py`, `test_consent.py`, `test_discovery.py`, `test_postgres.py`) and the relaxed [isolation test](../../../restaurant-agents/tests/test_ordelo_wa_runtime_isolation.py).
- OrdeloAgent: [`tests/sql/test_ordelo_wa_order_event_sql.py`](../../tests/sql/test_ordelo_wa_order_event_sql.py), [`test_ordelo_wa_stale_threads_sql.py`](../../tests/sql/test_ordelo_wa_stale_threads_sql.py), [`test_ordelo_wa_entry_sql.py`](../../tests/sql/test_ordelo_wa_entry_sql.py), [`test_ordelo_wa_sql.py`](../../tests/sql/test_ordelo_wa_sql.py), [`test_stale_thread_job_sql.py`](../../tests/ordelo_datamodels/test_stale_thread_job_sql.py) and [`test_progress_wake.py`](../../tests/utils_common/ordelo_wa/test_progress_wake.py).
