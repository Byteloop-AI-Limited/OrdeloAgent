# Ordelo WhatsApp customer support • five phases, one run

12 December 2026 · Implementation handoff · OrdeloAgent `8539e85` · restaurant-agents `9449418` · plan revised after the adversarial review ([REVIEW.md](REVIEW.md), [HANDOFF-review.md](HANDOFF-review.md))

**Release shape (owner, 12 December, overrides the earlier "one release gate" and the handoff's "each slice ships on its own").** Five phases, 0 to 4, run one after another in **one implementation run**. There are no interim releases, no safe checkpoints and no rollback plan. Fail forward: diagnose any failure, fix it, then verify again. Normal ordering and both agents keep working throughout. This document specifies the implementation. The plan pack itself changes no application code, SQL, routing or deployment.

[Code and integration examples](CODE.md) · [Pi Rex conductor](CONDUCTOR.md) · [Verification loop](VERIFY.md) · [43 decisions](../2026-12-12-ordelo-agg-interview.md) · [12 original probes](../2026-12-12-ordelo-agg-mid-journey.md) · [Earlier architecture review](../2026-12-12-agent-communications.md)

## Start here • implementing agent

> Act as conductor and stay in this main chat. Keep it clean: workers write full reports and logs to files under `$RUN` and return only a short verdict (DONE, PARTIAL or BLOCKED, files, test counts, open issues). Read a file only when you need it. Read this whole pack, including the decision register. Run phases 0 to 4 in order, in one run. Per phase: workers implement in parallel in isolated git worktrees (`$OA_WT` and `$P_WT`) → you integrate into the live checkouts → unit and SQL tests green → apply that phase's SQL to the live shared Supabase database (the owner authorised this) → Chrome smoke run with the `verify-test-order-local-setup` skill for that phase's scenarios → commit → continue straight to the next phase. Fail forward: if anything fails, diagnose, fix and verify again. There is no rollback and no interim release. Stop to ask the owner only when input or clarification is genuinely needed. Use $pi-rex:pi-rex with `anthropic/claude-sonnet-5-5` at medium thinking for implementation workers, as set out in CONDUCTOR.md. If Pi or that model is unavailable, use the native Agent tool with model `sonnet` and effort `medium`, and nothing else. The reviewer is read-only. Create branch `feature/wa-support` in both repositories. One commit per phase per repository touched, "wa-support phase N: <summary>". Never commit the owner's unrelated changes. No push, no pull request and no production deploy unless the owner asks. Never claim deployed success from local evidence.

## Owner decisions (12 December 2026)

1. **Decision 23 governs rider scope.** Consent per assignment, one-time pins and conditional ETA (decisions 29–33) and the human-takeover UI (decision 4) are Future work. Rider work is delivery-instruction updates and the optional acknowledgement.
2. **Two new tables, and only two:** `ordelo_wa_support_case` and `rider_instruction_update` (see [New tables](#new-tables)). If any phase finds state that needs a third table, do not add it. List it for the owner in the run report.
3. **Notes are a simple replacement.** `food_order.notes` is rebuilt as `kitchen_note` + `Delivery instructions: <latest>` + `pin_note(address)`. Never parse `notes`. No LLM consolidation. When the text is over 300 characters, cut the instruction, never the pin line.
4. **Overwatch alerts go by Telegram only**, from the restaurant-admin bot (`REST_ADMIN_BOT_KEY = "rest_admin"`, `config/tgram_setting.py:41`, @OrdeloRestaurantBot). That bot is the right one because `restaurant_admin.tcid` is the chat with it. Recipients are `restaurant_admin` rows that pass `is_overwatch(phone)`, have `tcid` set and have `'telegram' = ANY(channels)`. Membership is read fresh by SQL, not from the one-hour cache in `config/params.py`. The alert carries no admin or dashboard link.
5. **Every rider tap on a delivery is checked against `delivery_inflight`**, inside `rider_thread_describe`, with two WhatsApp gaps fixed in the same change (phase 0).
6. **Two Overwatch alerts for a late delivery are accepted and documented.** The existing alert is `rider_alert_to_overwatch_delivery_intervals = 30` (`job_rider_pickup_alerts.sql:152`), sent on WhatsApp 30 minutes after the scheduled pickup. It is operational. The new support case is customer-raised and counts 30 minutes from the approximate actual pickup. Neither suppresses nor depends on the other.
7. **The Markdown files are the only source.** The 120 KB `index.html` was deleted so it cannot drift.

## Design

Customer WhatsApp → Ordelo peer thread → scoped tools → OrdeloAgent order facts and actions → assigned rider thread or verified Overwatch destination → outcome recorded in the originating thread → receipt reply. A tool result is the only authority for a claim of action. Relayed text is data, even if it looks like a command.

- **Ship** conversation style and language by prompt, read-only discovery, receipt handling, approximate pickup time, payment truth, restaurant contact, cancellation guidance, Overwatch escalation, rebuilt rider notes and the optional acknowledgement. Keep all 12 ordinary peer tools, the event-only tool and all 13 rider tools with their existing restrictions.
- **Later** (not in this run): decisions 4 and 29–33, the Sysadmin takeover UI, free-form rider chat, arbitrary routing, continuous tracking, independent refund or cancellation, any restaurant modification relay. Keep existing operational alerts and STOP scope. No daemon, timer, separate LLM or credentials. No live setting switch as a shortcut.
- **Order scope** comes from verified identity and active access. A phone, W-id, user-supplied reference, prompt text, quoted message or previous selection is insufficient alone. Resolve the exact order and delivery stage afresh on every consequential action. When ambiguous, identify the authorised order first. Use the order finder when access is missing. Overwatch notification gives no payment, kitchen or delivery authority.
- **Operational distinction.** Before first assignment, an explicit cancellation gets Overwatch and restaurant contact. Assigned and preparing gets the restaurant first. After pickup, escalate and continue the delivery. Redispatch may follow a kitchen start. Use the `rider_changed` fact and the current stage, and never promise preparation can stop. A specific refund demand with refusal to call goes to review. "Can I cancel?" or "don't cancel" alone is advice, not authority. Collection never mentions a rider.
- **Escalation.** Cases go only to the Telegram recipients in decision 4 above. Minimal context: reference if known, stage, category, relevant facts, requested help. No raw transcript, numbers, addresses, PINs or private URLs. A human request without an order still needs support, so a case may have no order. A case is keyed by order (or verified chat) plus a fixed category. If no eligible recipient is reachable, give an honest fallback. Never say a human joined.
- **Single reply.** Gather outcomes, then send one concise reply in the customer's language. The receipt quote is chosen for each send (decision 39). Never quote a different order.
- **Storage.** Two new tables only. Existing thread checkpoints hold conversational context and language. A new receipt store is not needed once the quote is chosen for each send.

## Phases

Each phase ends with a commit and flows straight into the next. Worker allocation per phase is in [CONDUCTOR.md](CONDUCTOR.md). Smoke scenarios per phase are in [VERIFY.md](VERIFY.md). After phase 4 comes one final end-to-end pass.

| Phase | Name | Decisions | Repositories and database |
|---|---|---|---|
| **0** | Bug fixes | 38, 39 (quote), rider taps | Peer, OrdeloAgent, one SQL function change (live apply) |
| **1** | Conversation | 1, 2, 5–8, 12–13 (advice), 24–27 (advice), 34, 41, 42 | Peer only, no SQL |
| **2** | Facts | 9, 10 (facts), 15 (wording) | OrdeloAgent SQL (live apply) and peer |
| **3** | Escalation | 3, 9–11, 14–16, 24–26 (escalation), 35–37, 40 | OrdeloAgent SQL (new table, live apply), OrdeloAgent router and sender, peer tool |
| **4** | Rider instructions | 17–20, 28 | OrdeloAgent SQL (new table, live apply), OrdeloAgent rider and notes, peer tool |
| **Later** | Not in this run | 4, 29–33 | Cross-repository location route, new requester type |

### Phase 0 • Bug fixes

1. **Receipt quote chosen for each send (B5).** `send.py` stores the quote once per run (`send.py:9, 16-17`) and attaches it to every send. A chat reuses one active thread and the one-order check fails open, so order B's receipt can quote order A's. Make the sender take the quote as an argument for each send. `status_button` (`graph.py:819-821`) must check that the stored `order_number` matches the order it quotes for. Test with two receipts in one chat.
2. **Graph routing keeps every tool call (B4).** `graph.py:629-632` treats any tool not in `sends` as a read and drops all the others when `order_status` is present. The survivors run concurrently. Rule (a): an explicit set of read-only tools, everything else counts as mutating, at most one mutating tool per model step, loop until no tool calls remain, then send once. Keep every existing tool. Add a test with three or more tool calls in one model message that fails on today's code.
3. **Runner fallback reply (S9, part 1).** `runner.py:152-153` swallows every exception and the customer gets no reply. Send one honest fallback instead.
4. **Rider tap check (owner decision 5).** Add `EXISTS (SELECT 1 FROM delivery_inflight WHERE dispatch_id = d.dispatch_id AND rider_id = t.recipient)` to `rider_thread_describe` (`rider_threads.sql:100`) as a new `inflight` field. `_job_actor` (`jobs.py:155`) already calls it on every tap, so there is no extra round trip. Reject the tap when it is false. Apply it to job-card `rj1`, cancel-confirm `rc1` and WhatsApp `/riderLocationRequest` and `/riderCancelConfirm`. The acknowledgement added in phase 4 uses the same check. Leave offer taps `ro1` (before assignment) and cancel-reason taps `rr1` (after the row is deleted) as they are. The dispatch ID is already in every callback and in the rider state (`rider_agent.py:108`), so the state needs no change. In the same change fix two WhatsApp gaps: `/riderLocationRequest` trusts the phone in the button payload over the real sender (`on_callback_wa_handler.py:145-170`), and the WhatsApp offer Accept or Decline does not check the offer belongs to the sender (`:118-139`, `dispatch_actions.py:143`; Telegram does at `jobs.py:106`).
5. **Port guard (S14).** `tests/sql/conftest.py` `_assert_local` accepts any localhost port, then runs `DROP SCHEMA public CASCADE`. Its docstring example is 5432, the owner's everyday Postgres. Require port 5544.
6. **`docs/to-do.md` entries** (conductor writes them; do not fix these live):
   - the stale offer Decline starts the cancel flow (`dispatch_actions.py:97-105`);
   - the delivery capture failure leaves no record: `capture_delivery_payment` (`delivery_hooks.py:217-257`) logs and returns, with no `payment_event`, no status change and no alert. Local simulated orders stay "authorised" because of this, not because of the W-id gate. A non-storefront order with a phone-number recipient would never show as captured;
   - `RESTAURANTS` is a hard-coded phone registry keyed by order prefix (`utils_common/web_ordering/common.py:10-17`), with a copy in restaurant-agents `apps/elas/.../identity.py:65`, and `restaurant_master` has no public phone column (S8);
   - the peer's inbound de-duplication is in memory only and marks a message seen before the run (`inbound.py:21, 32-34`), so Meta's retry after a crash is ignored (S9, part 2).

### Phase 1 • Conversation

Peer only, no SQL. Everything here uses existing tools and facts.

- Prompt written as a **diff** against `graph.py:81-110` (CODE.md section 2). Keep the `update_customer`, `send_welcome_message`, `confirm_stop`, `capture_marketing_consent`, `terminate_conversation` and URL and credential rules.
- Language and style set by the prompt. No `set_reply_language` tool and no checkpoint field.
- Read-only discovery while an order is open. Keep the menu-link guard (ADR 0030) and the `graph.py:298` "order in progress" seam.
- Cancellation and contact advice from existing facts. Escalation wording waits for phase 3, so phase 1 never claims an escalation.
- Restaurant phone. The peer gets it today only from unlocked order details (`progress.py:159-170`, `ordelo_wa_rich.details`). Use that when present, otherwise the receipt's Track order → help route (decision 2). See [open item 1](#open-items-for-the-owner).

### Phase 2 • Facts

- **Approximate pickup time** from the `food_collected` event (`min(occurred_at)`), delivery timing object only, never the milestone JSON used to de-duplicate events. `occurred_at` is the insert time and the publish can fail silently (`customer_notifier.py:304-309`), so say "approximate pickup time; unknown if missing". That is enough for a 30-minute threshold.
- **Payment state** as additive JSON on `order_progress` and `ordelo_wa_status` (`payment.state` already exists in `order_progress.sql`; add it to the per-order projection). The peer's `_PAYMENT` map covers only the four cancelled-order states (`progress.py:79-84`), so add wording for `captured` and `authorised`.
- **Payment wording is proved by fixtures only** (B8). Local simulated orders stay "authorised" after pickup because capture fails (see the to-do entry in phase 0). Fixtures: authorised → captured → released, and the refund states.

### Phase 3 • Escalation

- `ordelo_wa_support_case` and its RPCs (raise, remind, close), service-only.
- Telegram Overwatch sender returning a result for each recipient, from the restaurant-admin bot (owner decision 4).
- Reminder claimed by one conditional `UPDATE ... WHERE last_reminder_at <= now() - interval '5 minutes' RETURNING`, so duplicate taps and parallel workers are absorbed without extra bookkeeping.
- Peer tool `escalate_to_overwatch(category, summary=None)`. The `summary` is optional (decision 35). The case key is order or verified chat plus a category, not a "normalised concern" (decision 37).
- Authenticated peer-to-OrdeloAgent call reuses the existing ticket-header pattern (`X-Ordelo-Details` at `app.py:231-237` and the `ordelo_wa_receipt_claim` ticket RPC). Do not design a new signed-command system.
- Prompt additions for escalation, explicit cancellation, human request, delivered-but-missing, address change, refund request and payment reconciliation.

### Phase 4 • Rider instructions

- `rider_instruction_update` and its RPCs (save, mark notified, acknowledge once).
- Deterministic notes rebuild (CODE.md section 3). Pin line wording is the one `web_checkout.pin_note(address)` writes, so a rebuild equals what checkout wrote.
- Rider tool that resends the job card with the latest instructions, and the optional acknowledgement tap (checked against `delivery_inflight`).
- Peer tool `update_delivery_instructions` and the acknowledgement's receipt reply.
- Every newly assigned rider, including a replacement, reads the latest notes through the existing job-card read (`agent_app_handlers.py:437`).

## New tables

Both go in capability SQL files in `ordelo_datamodels/`, idempotent, with the standard 13-section header, RLS on, `REVOKE ALL ... FROM PUBLIC, anon, authenticated`, called with `client_ordelo_service`.

| Table | Columns | Phase |
|---|---|---|
| `ordelo_wa_support_case` | case key, order (nullable, for chats with no order), verified chat, category (fixed enum), status, raised_at, last_reminder_at, recipients_ok, recipients_failed | 3 |
| `rider_instruction_update` | order, dispatch (nullable before assignment, no foreign key so it survives dispatch-row deletes), revision, text, saved_at, notified_at, acknowledged_at | 4 |

These replace the earlier plans for `food_order.instruction_revision` and for acknowledgement or consent columns on `delivery_dispatch` and `ordelo_wa_subscription`. Do not add columns to those tables.

## Git, worktrees and database rules

- **Branches.** In OrdeloAgent: `git switch -c feature/wa-support` from `dev` (clean at start, HEAD `30ae829`). In restaurant-agents: create `feature/wa-support` from the current HEAD (`feature/switch-mode` at `9449418`). One commit per phase per repository touched, message `wa-support phase N: <summary>`, followed by the attribution trailer the implementing session requires. Stage by explicit path and commit with `git commit --only -- <paths>`. Never commit the owner's unrelated changes (for example `GLOSSARY.md` or `plans/`). No push, no pull request, no production deploy unless the owner asks.
- **Worktrees.** Workers use isolated git worktrees in **both** repositories, `$OA_WT` and `$P_WT`, created per phase from `feature/wa-support`. Each worker starts in the repository it owns. The conductor applies the finished diff to the live checkouts, which the local servers on 3100, 3101 and 3000 serve through the Cloudflare tunnels, before testing. Details in CONDUCTOR.md.
- **Live database.** The owner authorised applying each phase's SQL to the shared Supabase database. Rules still hold: idempotent capability files in `ordelo_datamodels/`; compare the live definition of every object you replace (read-only) before replacing it; **no bare session `SET` over the pooler**, use `BEGIN READ ONLY` or `SET LOCAL` (a bare `SET` leaks to the live app's backends); run `python scripts/datamodels/build_guide.py` after any header change; update the docstring cross-references both ways in the same change. `scripts/datamodels/drift_check.py` **cannot run against the local 5544 cluster**, which has no pgvector or PostGIS. Say so in the report and compare each touched object read-only against live instead.
- **SQL tests** run only on the disposable cluster on port 5544 (`ordelo-sql-test-db` skill). New SQL files are invisible to tests until the conductor lists them in `tests/sql/conftest.py` `MIGRATION_FILES`.

## Call-site map

Paths beginning P are under [the peer](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py) (`restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/`). OA is this repository. FE is restaurant-frontend. Anchors were checked against the named symbol on 12 December. Recheck symbols against current heads before patching.

| Phase | Current path and entry | Required change and test |
|---|---|---|
| 0, 3 • customer turn | [P inbound](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/inbound.py#L53) → [runner](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/runner.py#L123) → [graph](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L565) | Keep hold, commands, STOP and marketing isolated. Fallback reply on failure. Test duplicate inbound, stale buttons and cross-order quotes. |
| 0, 1 • prompt and routing | [PROMPT](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L81), [menu seam](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L298), [tool selection](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L629) | Routing rule (a). Prompt as a diff. Preserve the event-only binding ([L601](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L601)) and fallback. |
| 0 • rider taps | [rider_thread_describe](../../ordelo_datamodels/agent_threads/rider_threads.sql#L100) → [_job_actor](../../channels/telegram/rider/jobs.py#L139) → WhatsApp [offer](../../watomation/on_callback_wa_handler.py#L118) and [location request](../../watomation/on_callback_wa_handler.py#L145) | Inflight check on every delivery tap. Sender checks for the two WhatsApp gaps. |
| 2 • facts | [order_progress](../../ordelo_datamodels/notifications/order_progress.sql#L94) → [ordelo_wa_status](../../ordelo_datamodels/notifications/ordelo_wa_progress.sql#L457) → [P progress](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L196) → [timing](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/timing.py#L128) | Additive projections. Milestone comparison and rich access unchanged. Test early, late, missing, out-of-order and DST cases. |
| 1, 2 • payment and contact | [capture](../../watomation/routers/delivery_hooks.py#L217), [customer view phone](../../utils_common/web_ordering/customer_order_view.py#L96), [FE help card](../../../restaurant-frontend/components/order-status/RestaurantHelpCard.tsx#L42) | Expose only the public contact. Never infer captured from assignment. Verify conditional Call and fallback. |
| 0 • receipt | [P progress](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/progress.py#L267), [redeem](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/graph.py#L691), [sender](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/send.py#L6) | Quote chosen for each send. Only an exact match quotes, otherwise a verified unquoted fallback. |
| 3 • support | [Overwatch membership](../../ordelo_datamodels/restaurant_admin/admin_roster.sql#L127), [bot key](../../config/tgram_setting.py#L41), [existing sysadmin link](../../channels/telegram/rest_admin/sysadmin.py#L44), [peer ticket header](../../../restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/app.py#L231), [app registration](../../watomation/fapp_ordelo_agent.py) | New router and sender. Per-recipient outcomes. No implied live handoff. |
| 4 • notes | [checkout](../../utils_common/web_ordering/web_checkout.py#L493) → [read](../../ordelo/rider_job_card.py#L50) → [initial card](../../ordelo/agent_app_handlers.py#L437) → [redraw](../../ordelo/rider_job_card.py#L113) | Deterministic rebuild under a row lock. Preserve job buttons and card state. Read latest on every new assignment. |
| 4 • rider | [dispatch resolver](../../ordelo/agents/agent_runner.py#L152) → [rider tools](../../ordelo/agents/rider_agent.py#L1365) → [channel](../../ordelo/rider_messaging/factory.py#L117) → [Telegram](../../ordelo/rider_messaging/telegram.py#L111) | In-flight update tool and optional tap. Keep [existing contact](../../ordelo/agents/rider_agent.py#L616) unchanged. |
| Later • location | [request](../../ordelo/wa_location.py#L102) → [agent prompt](../../ordelo/wa_location.py#L253) → [Telegram pin](../../channels/telegram/rider/location.py#L48) → [result](../../ordelo/wa_location.py#L534) | Not in this run. Needs a new authenticated wake route, a new requester type, retries and a bounded driving helper ([L423](../../utils_common/maps_service/address_resolver.py#L423)). |

## Open items for the owner

The run does not wait for these. Each has a default.

1. **Restaurant phone source (phase 1).** The registry is OrdeloAgent Python (`RESTAURANTS`), the peer is another repository, and `ordelo_wa_status` has no phone column. Default: use the phone from unlocked order details when present, otherwise the Track order → help route. Choices for full coverage: (a) a copy of the registry kept in the peer, or (b) an additive `restaurant_phone` projection in `ordelo_wa_status` as part of the phase 2 SQL.
2. **How the rider's acknowledgement reaches the customer chat (phase 4).** Default: the existing order-event path (`customer_notifier.publish`, as `food_collected` does at `agent_app_handlers.py:498`), provided it can carry a new event without changing the milestone JSON. If it cannot, a new authenticated peer wake route is needed, and that is the one case where the conductor stops and asks.
3. **Retention of the verified chat stored on a support case.** Default: the same retention as `ordelo_wa_subscription` (`docs/ordelo-wa-operations.md`).
4. **Possible third table.** Durable inbound de-duplication (S9, part 2). Not added. Recorded as a to-do.
5. **Legacy orders** with `kitchen_note` NULL and `notes` set (before 11 December 2026): the rebuild cannot split them without parsing, so the tool returns `unclear` and the agent offers an Overwatch case.

## Run report

Release report with scenario IDs, code refs, local versus deployed labels, commands and counts, redacted evidence, unresolved defects, fixes made and residual risk. Per phase and repository: commit SHA. Update both Telegram guides, SQL headers and the capability index, the peer guide, the glossary where needed and test cross-references. List any state that needs a third table.
