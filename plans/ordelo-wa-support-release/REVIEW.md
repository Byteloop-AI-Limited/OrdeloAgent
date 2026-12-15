# Adversarial review of the WhatsApp support release plan

12 December 2026. Reviewed: PLAN.md, CODE.md, CONDUCTOR.md, VERIFY.md and the 43-decision register, against OrdeloAgent `8539e85`, restaurant-agents `9449418` and restaurant-frontend `325729d`.

**Method.** Five read-only Pi workers (`anthropic/claude-haiku-5-5`, high thinking, edit and write tools excluded) gathered the evidence. Each covered one area: peer graph, facts and payment, rider/notes/location, support and decisions, conductor and verification. The conductor reread the code for B4, B5, B6, B8 and B9 (`graph.py:610-652`, `send.py:6-21`, `delivery_hooks.py:217-257`, `jobs.py:139-159`, `job_card.py:93-110`) and decisions 4, 23 and 43. A sixth worker then answered ten targeted questions with quoted code, covering B2, B3, B5, B7, B8, B9 and S10. B1–B9 now rest on quoted source, not on summaries. The raw worker reports are in the session scratchpad and are not committed.

Paths starting `P/` are under `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/`. Paths starting `OA/` are in this repository.

## Verdict

The plan's description of the current code is accurate. All 14 CODE.md excerpts match the source byte for byte, and the tool counts are right (12 ordinary peer tools, 1 event-only tool, 13 rider tools). The plan as a whole should not go to an implementing agent yet:

1. It contradicts itself on scope: decision 23 against decision 43 and the Ship list.
2. The "no new tables" rule can't hold. At least 13 pieces of durable state are needed, and 7 have no defined store.
3. Three parts the plan treats as existing infrastructure don't exist: a Telegram Overwatch sender that reports success or failure, a location return path to the WhatsApp agent, and a kitchen-note "prefix".
4. Shipping all 43 decisions at once is the main source of risk. About 35–40 files across three repositories would pass or fail on a single gate.

The recommended change is at the end: split the work into four slices that can each ship alone, and defer consent and pins.

---

## Blocking: fix in the plan before implementation

### B1. Decisions 23 and 43 contradict each other on rider scope
- **Decision 23** (interview:68): "Build **only delivery instructions and optional acknowledgement** for the first rider communication use case… Defer open-ended chat, shared routing infrastructure and human takeover." Interview:64 adds "Decision 23 sets the narrower implementation scope."
- **Decision 43** (interview:110) and **PLAN.md:17** ship "number consent per assignment, one-time pins and conditional ETA" (decisions 29–33).
- **Plan change:** the owner must choose. This review recommends following decision 23 and moving decisions 29–33 to a later release (see S-plan).

### B2. "No new tables" can't hold; 13 pieces of durable state, 7 with no store
CODE.md:164 says "No new tables", yet CODE.md:168-170 adds columns to three existing tables, and CODE.md:173 keeps "new receipt storage" as a fallback. Mapped against the decisions:

| State | Decisions | Current store | Proposed store |
|---|---|---|---|
| Call consent per assignment, plus a one-use token | 29, 30 | none | new columns on `delivery_dispatch` |
| Acknowledgement and last-notified revision | 17, 20 | none | new columns on `delivery_dispatch` |
| Instruction revision | 18, 19 | none | new `food_order.instruction_revision` (the CAS SQL at CODE.md:178-184 needs it, so "if needed" in CODE.md:168 is wrong) |
| Support case, attempts per destination, reminder claim | 3, 11, 14–16, 35–37 | none | JSON "issue state" on `ordelo_wa_subscription` |
| Support case when there is no order | 35 | none | "existing thread row with bounded fields", not verified (CODE.md:173) |
| Peer as a location requester | 31–33 | `wa_location_request.location_requested_by` CHECK allows only `customer`, `restaurant_admin` (OA/ordelo_datamodels/rider_location/wa_location.sql:121) | DDL needed; not mentioned |
| Language | 42 | no field anywhere (grep for `language\|locale` in the peer finds 0 matches) | peer checkpoint |

Problems with the proposed stores:
- `ordelo_wa_subscription` **expires and is purged** (CODE.md:170: "Expire with subscription, scrub… on purge"). Support cases would disappear with it.
- A chat with no order has no subscription at all.
- `dispatch_cancel_before_pickup()` sets the cancelled dispatch to `declined` but **deletes the order's other dispatch rows** (`dispatch/dispatch_cancel_before_pickup.sql:66-70, 96-98`). Its `wa_location_request` rows go with them through `ON DELETE CASCADE` (`wa_location.sql:124`). Any consent or acknowledgement state on those rows is lost, so the plan has to say whether that is acceptable.

**Plan change:**
- Replace "no new tables" with "one new table". `ordelo_wa_support_case` would hold case key, order (nullable), verified chat, concern, status, raised_at, last_reminder_at and recipients_ok/failed counts.
- Replacing three JSON or column extensions with one table makes the rules simpler and easier to audit.
- Drop the consent and acknowledgement columns along with decisions 29–33 (see B1).

### B3. There is no Telegram Overwatch sender, and the existing one can't report outcomes
- All current Overwatch alerts are **WhatsApp**:
  - `OA/channels/telegram/ops_alerts.py:19-26`: `alert_ops` uses WALogger, catches every exception and returns `None`.
  - `OA/watomation/routers/delivery_hooks.py:361-363`: `notify_overwatch`.
- No code sends to Overwatch on Telegram. The plan's escalation results (`recorded / already_open / reminded / unavailable / unknown`, CODE.md:124) need a sender that returns a result for each recipient. That sender would be new.
- The proposed recipient query (CODE.md:190-195) ignores `restaurant_admin.channels` (admin_roster.sql:151, "where messages go"). An Overwatch admin who chose WhatsApp only would still get Telegram messages.
- Overwatch membership is an `ordelo_config.overwatch_list` row of phone numbers (admin_roster.sql:127-140). Three places check it, each differently:
  - SQL compares digits only, using `admin_phone_digits`.
  - The peer, in `storefront.py:87,100`, strips spaces and a leading `+`.
  - OA, in `config/params.py:198`, strips spaces only and caches the list for an hour (`:31`). admin_roster.sql:123 says membership is "read fresh on every call".
  - As a result, a removed member keeps getting alerts for up to an hour, and an entry starting with `+` matches in the peer but not in OA.
- **Plan change:** add a support-sender work item:
  - Telegram send through the ops bot, filtered by `channels`, with an outcome returned per recipient.
  - Name which bot sends; the plan doesn't say.
  - Read membership fresh, using the SQL check only.

### B4. Graph routing silently drops new tools and runs mutations in parallel
Confirmed at `P/graph.py:629-632`:
```python
elif any(call["name"] not in sends for call in calls):
    calls = [call for call in calls if call["name"] not in sends]
    if any(call["name"] == "order_status" for call in calls):
        calls = [next(call for call in calls if call["name"] == "order_status")]
```
- **Any tool not in `sends` counts as a read** (`graph.py:566-568`). When `escalate_to_overwatch` or `update_delivery_instructions` is in the same model message as `order_status`, it is **dropped without a ToolMessage**. The model isn't told, and the customer may then hear "I've escalated" from the next turn's text. CODE.md:148 says only that "the selector retains only order_status", which understates the problem.
- The calls that survive run concurrently: LangGraph `ToolNode` uses `asyncio.gather` (`.venv/.../langgraph/prebuilt/tool_node.py:845-846`). CODE.md:148 asks for "mutations serially", which means replacing or wrapping `ToolNode`. The plan doesn't account for that cost.
- No peer test builds a model message with more than one tool call (`P/../../tests/test_app.py:181-184` makes one call at a time).
- **Plan change:** pick the simplest rule that meets decision 38 and say so explicitly:
  - (a) Allow at most one mutating tool per model step and loop until no tool calls remain, then send once.
  - (b) Turn off parallel tool calls when mutating tools are bound.
  - Don't remove `order_status` from support turns: D23 and PLAN.md:17 keep every existing tool.

  Also add a test with three or more tool calls first, as CODE.md:148 suggests, and make it fail on today's code.

### B5. Receipt quoting can already quote the wrong order (existing bug the plan depends on)
- `P/send.py:9,16-17`: `ThreadedSender` stores `state.reply_to_msg_id` once and attaches it to **every** send in the run, without checking which order is being discussed.
- It is built from the state before the run (`runner.py:214`, `progress.py:251,273`).
- A chat has only one active thread, which is reused (`ordelo_wa_threads.sql:96-116`, result `resumed`). So when a second order's receipt arrives while the first order is still open, it quotes the first order's receipt.
- The one-order-at-a-time check (`web_checkout.py:137-141`, `utils_common/ordelo_wa/entry.py:49-58`) runs only when a basket entry token is present, and fails open, so it doesn't prevent this.
- `P/graph.py:819-821` `status_button` quotes for `orders[0]` without checking that the stored `order_number` matches.
- The redeem path stores `subscription_id=None` (`graph.py:673`), so the "order + subscription" pair in PLAN.md:35 doesn't exist today.
- **Plan change:** this breaks decision 39 ("never quote a different order") today. Fix it first as its own small change, a sender that takes the quote as an argument for each send. Don't bury it in the conductor-owned `send.py` in the middle of a large merge.

### B6. Notes: the "exact kitchen prefix" doesn't exist, and consolidation can show the kitchen note to the rider
- Checkout writes `notes = req.notes \n "Delivery instructions: …" \n pin_note` and also writes `kitchen_note = req.notes` (`OA/utils_common/web_ordering/web_checkout.py:493-507, 520-521`). Nothing marks where the kitchen text ends; the only literal marker is `"Delivery instructions: "`.
- `OA/ordelo/rider_messaging/job_card.py:102-103` removes the kitchen text only `if text.startswith(kitchen)`. Any rewrite that changes the start of `notes` will **show the kitchen note to the rider**.
- The 300-character cap cuts from the end (`job_card.py:108-109`), and `pin_note` is the last line. **The pin warning is the first thing lost.**
- The pin warning has two wordings: `web_checkout.py:335-336` ("Address not verified: …") and `rider_agent.py:456-457` ("⚠️ Map pin is on the street…"). The plan doesn't say which one to keep.
- No code updates `notes` after checkout, and there is no locking.
- **Plan change:** don't parse `notes`. Rebuild it the same way every time, as `kitchen_note` + one `Delivery instructions: <latest>` line + `pin_note(address)` (recomputed). When the cap applies, cut the instruction rather than the pin line. Most of the parsing rules in CODE.md:202 then go away.

### B7. Location results have no route back to the WhatsApp agent
- The peer exposes only `details-wake` and `order-event-wake` (`P/app.py:220-251`). The PLAN link `app.py#L232` points at `details_wake`, not a location route.
- `WaLocation.route_fulfilled_request` (`OA/ordelo/wa_location.py:534-596`) sends one POST to a stored `callback_url`. That URL must be https (`wa_location_pymodels.py:50-60`). There is no retry: on failure it records `route_error` and stops.
- `observed_at` is Telegram's `message.date`, not the time of the GPS fix (`OA/channels/telegram/rider/location.py:41-45`).
- The customer requester must equal `context.customer_id` (`wa_location.py:449-451`).
- The driving-time helper calls `requests.get` synchronously with no timeout (`address_resolver.py:458`).
- **Plan change:** pins and ETA need a new authenticated wake route between repositories, a new requester type in the database, and retry handling. That makes them a feature of their own, so move them out of this release (B1). If they stay, list these four items explicitly and drop ETA.

### B8. Payment-state verification can't pass locally, and capture failures leave no record
- `capture_delivery_payment` (`OA/watomation/routers/delivery_hooks.py:217-257`) POSTs to the payment service even for TEST3100. The cancel path skips the payment service for test orders (`:278-291`), but capture doesn't.
- When capture fails, the function logs and `return None`. It writes no `payment_event` row, makes no status change and sends no alert. The takeaway flow does alert (`takeaway_hooks.py:523`). Unlike takeaway capture (`takeaway_hooks.py:469`), there is no `requires_capture` check.
- `order_progress.payment.state` becomes `captured` only from a `payment_captured` event (`order_progress.sql:235, 262-265`). That event is published after a capture succeeds, and only for W-id recipients (`:250-251`).
- Storefront orders, TEST3100 included, use W-id recipients (`web_checkout.py:459,512`), so the W-id gate isn't the problem. The problem is capture: a simulated order has no real PaymentIntent, so the capture POST fails. Local test orders therefore stay **authorised** after pickup.
- **Plan change:**
  - State plainly that the "payment misstatement" gate is checked only by fixtures.
  - Add a fixture for authorised → captured → released.
  - Record the missing capture-failure record as its own defect in `docs/to-do.md`.
  - Note that any non-storefront order with a phone-number recipient would never show as captured.

### B9. A stale rider button tap passes validation
- `OA/channels/telegram/rider/jobs.py:155` rejects a tap only when `not thread.is_active or thread.dispatch_status == "completed"`. This depends on the thread having been closed. How threads close today:
  - **Completed:** closed (`rider_agent.py:1242, 1340`).
  - **Cancel before pickup:** closed in Python only (`rider_agent.py:1093-1096`). A failed close is logged and swallowed, and the SQL has no fallback.
  - **The same rider's next assignment:** closes the rider's earlier thread (`rider_threads.sql:161-178`).
  - **Unassigned or timed out with no new assignment, or reassigned to a *different* rider:** no close path found.
- For a consent button, a tap in one of those gaps could send the customer's phone number to a rider who no longer has the order.
- **Plan change:** if consent stays in scope, check every tap against the current rider in `delivery_inflight` rather than `thread.is_active`. If it doesn't, record this as a known gap for the acknowledgement button.

---

## Should fix

| # | Finding | Evidence | Plan change |
|---|---|---|---|
| S1 | "121 links resolve" means only that the files open; several anchors point at the wrong code | `graph.py#L615` is the event-only filter (routing is 629-632). `app.py#L232` is `details_wake`. `location.py#L78` is an import line. `customer_order_view.py#L94` is `detail_level` (phone is at 96/100). | Recheck anchors against the named symbol, not just file existence. |
| S2 | The "17 checks pass" only test themselves | The 17 asserts (CODE.md:67-84) test helper functions defined in CODE.md:9-62 that use **names the code doesn't have**: peer states `accepted_before_first_assignment` and `assigned_preparing` (actual names: `waiting_for_restaurant`, `accepted`, `preparing`, `looking_for_rider`, `rider_assigned`, `on_its_way`, progress.py:49-61); payment states `captured`/`authorised` (the peer map has only released, release_pending, refund_pending and refunded, progress.py:79-84); an "ever assigned" fact (graph.py:191 has the current state only). `delay_action(collected_at)` reuses a name that already means *takeaway collection* (`order_progress.sql:241`, `timing.py:171-173`). | Rewrite the examples using real state names, or mark them as pseudo-code. Don't present them as passing checks. |
| S3 | Pasting the prompt as a full replacement would drop existing rules | The CODE.md:93-110 block leaves out the rules for `update_customer`, `send_welcome_message`, `confirm_stop`, `capture_marketing_consent`, `terminate_conversation` and URLs/credentials (current graph.py:99-105). | Present it as a diff against graph.py:81-110. |
| S4 | The escalation tool conflicts with decisions 35 and 37 | CODE.md:136 requires `concern` and `summary`, but D35 says "no reason required". Case keys on "normalised concern" (CODE.md:198) can't tell that a reworded complaint is the same one (D37). | Make `summary` optional. Key cases by order (or verified chat) plus a fixed category enum. |
| S5 | Decision 4 against PLAN.md:21 | D4 (Future work) includes "provides an admin link"; PLAN.md:21 forbids private URLs in alerts. Any Overwatch member linked on Telegram can already mint a dashboard link (sysadmin.py:44-48). | Say explicitly that this release's alert carries no link. |
| S6 | Duplicate delay alerts | D10 escalates 30 minutes after actual pickup, while `job_rider_pickup_alerts.sql:152` already alerts Overwatch on WhatsApp 30 minutes after *scheduled* pickup. Nothing links the two. | Accept two alerts and document it, or have the support case check the existing alert. |
| S7 | "Verified food_collected timestamp" claims too much | `occurred_at DEFAULT now()` is the insert time, and publish errors are swallowed (`customer_notifier.py:304-309`); the event can be missing. | Say "approximate pickup time; unknown if missing". That's enough for a 30-minute threshold. |
| S8 | The restaurant phone isn't from a trusted registry | `RESTAURANTS` is a hard-coded dict keyed by order-number prefix (`OA/utils_common/web_ordering/common.py:10-17`), with a copy in `restaurant-agents/apps/elas/.../identity.py:65`. `restaurant_master` has no public phone column. | Reuse it as it is, but describe it accurately and add a to-do. |
| S9 | Two existing peer behaviours break "single reply" and "honest fallback" | `runner.py:152-153` swallows every exception, so the customer gets **no reply**. `inbound.py:21,32-34` dedupes in memory only and marks a message as seen *before* the run, so Meta's retry after a crash is ignored. | Add both to the facts or dialogue scope, or record them as known gaps. |
| S10 | Workers that own peer files get no peer checkout | CONDUCTOR.md:41 requires `$OA` to be "the verified isolated OrdeloAgent checkout", but the session (:42) and every worker (:50, :59) start in `$OA`. The facts, dialogue and location workers own restaurant-agents files, and no isolated peer checkout is defined. | Define isolated worktrees for both repos (`$P` as well as `$OA`), and start each worker in the repo it owns. Use `--exclude-tools edit,write` on the read-only reviewer. |
| S11 | Shared files no worker owns | `tests/sql/conftest.py` `MIGRATION_FILES` (new SQL files are invisible to tests unless listed there), `guide_content.json`, `catalog.json` and the generated guide (CLAUDE.md requires `build_guide.py`). | Assign these to the conductor. |
| S12 | VERIFY contradicts itself on time | VERIFY.md:80 says "No live time manipulation", but rows :98 (29:59/30:00) and :105 (4:59/5:00) can't be checked live. | Mark those rows "fixtures only". |
| S13 | `drift_check` can't run on the 5544 cluster | `drift_check.py:12` needs pgvector and PostGIS, which the local cluster doesn't have (see the project memory note). | Note this limit, or run it against a scratch database that has those extensions. |
| S14 | **Hazard (existing):** the tests/sql guard checks only the host | `tests/sql/conftest.py:37-41` accepts any localhost port, then runs `DROP SCHEMA public CASCADE` (:99, :248). Its docstring example uses **5432, the owner's everyday Postgres**. | Make the guard require port 5544. This matters beyond this plan. |
| S15 | Decision overlap | D28 is given to both the dialogue worker (CONDUCTOR.md:16 "24–28") and the rider worker (:17 "28–30"). | Give it to one worker. |

---

## Over-engineering: simplify

**O1. One release covering 43 decisions is the biggest risk** (D43, PLAN.md:5).
- It means about 21 edited files and 10 or more new ones across three repositories, 7 workers plus a reviewer, a candidate manifest with file hashes, and one pass/fail gate over roughly 35 live probes. Several probes need a real phone's location.
- One failure in pins blocks the receipt fix and the prompt cleanup. The rollback (PLAN.md:47) has to undo the whole release.
- The plan offers no reason why the parts can't ship separately. Most are independent.

**O2. Language-preference tool and checkpoint field** (`set_reply_language`, CODE.md:131). The conversation history in the checkpoint already persists language. A one-line prompt rule does the job: "Reply in the language of the customer's latest message unless they asked for another." Remove the tool.

**O3. LLM consolidation of rider notes** (D19, CODE.md:202). The design calls for a structured-output LLM call, injection filtering, number- and address-substitution checks, compare-and-swap on a revision column, and "ask on ambiguous edits". The value over deterministic replacement (B6) is small. Recommend: the latest instruction replaces the previous one, and the card shows "Updated instructions". Needs the owner to agree to change D19.

**O4. A new signed-command system** (CODE.md:209 "audience, operation, nonce, time window, idempotency key"). The repositories already have a ticket-header wake pattern (`X-Ordelo-Details`, `P/app.py:232`) and the `ordelo_wa_receipt_claim` ticket RPC. Reuse it rather than designing a new one.

**O5. Escalation bookkeeping** (CODE.md:198: per-recipient successes, unknown outcomes preserved, cross-process atomic claims, "no failure resends to every recipient"). This is for a handful of Overwatch phones. Simpler design:
- One case row.
- Send to every eligible recipient and record the ok and failed counts.
- A reminder is an `UPDATE … WHERE last_reminder_at < now() - interval '5 min' RETURNING`.
- Duplicate taps are absorbed by that same conditional update.

**O6. ETA** (D32). It's conditional, relies on a blocking maps call with no timeout, and has unclear cost. Drop it from this release; the pin alone meets the customer need.

**O7. Process weight.** Seven implementation workers with a three-at-a-time cap, a dependency-batch protocol, a manifest and a review worker is heavy for one owner. The **120 KB `index.html`** duplicates the four Markdown files and will drift from them. Recommendation: keep the Markdown, and generate the HTML or drop it.

---

## Recommended release shape (S-plan)

Ship each slice independently, each with its own automated tests and a short Chrome smoke test using `verify-test-order-local-setup`.

| Slice | Contents | Decisions | Repos and DB |
|---|---|---|---|
| **0. Bug fixes** | Receipt quote passed per send (B5). Graph routing fix with a multi-call test (B4). Runner fallback reply (S9). tests/sql port guard (S14). Rider taps checked against `delivery_inflight` inside `rider_thread_describe`, plus the two WhatsApp sender checks (owner decision 5). | 38, 39 | Peer, plus OA rider callbacks and one SQL function change. |
| **1. Conversation** | Prompt diff (S3). Style and language by prompt (O2). Read-only discovery. Cancellation and contact advice from existing facts. Restaurant phone from the existing registry. | 1, 2, 5–8, 12–13 (advice), 24–27 (advice), 34, 41, 42 | Peer only. No SQL. |
| **2. Facts** | Approximate pickup time and payment state in `order_progress` / `ordelo_wa_status` (additive JSON). Payment wording. Capture fixtures. | 9, 10 (facts), 15 (wording) | OA SQL plus peer timing. |
| **3. Escalation** | One `ordelo_wa_support_case` table and RPCs. Telegram Overwatch sender with outcomes, filtered by `channels`. 5-minute reminder rule. | 3, 9–11, 14–16, 24–26 (escalation), 35–37, 40 | OA SQL plus OA router plus peer tool. |
| **4. Rider instructions** | Deterministic notes rebuild (B6). Rider tool that resends the card. Optional acknowledgement with live-assignment check (B9). | 17–20, 28 | OA rider plus checkout SQL. |
| **Later** | Consent per assignment, one-time pins, ETA (B1, B7). Human takeover (D4). | 29–33, 4 | Cross-repo location route, new DB requester type. |

## What checked out
- All 14 CODE.md "Current •" excerpts match the current code. Workers diffed most of them and compared the rest (`progress.py 208–217`) by hand.
- Tool inventories are correct: the peer has 12 ordinary tools plus `update_customer`, and the rider agent has 13 registered tools. `send_start_live_tracking_link` and `end_delivery` are defined but not registered.
- The scope SQL (`ordelo_wa_status`, `ordelo_wa_progress.sql:470-476`) filters by destination, stop, expiry and enabled order, as claimed.
- The `food_collected` producer is at `agent_app_handlers.py:498-499`, as CONDUCTOR claims.
- No bare `SET` on the pooler. `db_evidence.py` uses `default_transaction_read_only`, and drift_check uses `SET TRANSACTION READ ONLY`.
- All six skills named in CONDUCTOR exist, and the pi model and flags exist.

## Owner decisions (12 December 2026)

1. **Rider scope follows decision 23.** Consent per assignment, one-time pins and conditional ETA (decisions 29–33) are not in this release. B7, O6 and most of B9 drop away.
2. **New tables are allowed where state needs them**, as long as the owner is told which ones. Proposed:
   - `ordelo_wa_support_case`: one row per case. Columns: case key, order (nullable, for chats with no order), verified chat, category, status, raised_at, last_reminder_at, recipients ok/failed.
   - `rider_instruction_update`: one row per instruction change. Columns: order, dispatch, revision, text, saved_at, notified_at, acknowledged_at. It replaces the proposed `food_order.instruction_revision` and the acknowledgement columns on `delivery_dispatch`, and it survives dispatch-row deletes.
   - Nothing else needs a table. Language comes from the prompt (O2), and the receipt pair stays in the checkpoint once quoting is chosen for each send (B5).
3. **Notes are a simple replacement** (B6, O3). `notes` is rebuilt as `kitchen_note` + `Delivery instructions: <latest>` + `pin_note(address)`. There's no LLM merging; decision 19 is changed to match.
4. **Overwatch alerts go by Telegram only.** Admins whose `channels` don't include `telegram` aren't sent the alert (B3).
5. **Rider taps (B9): check every tap on a delivery against `delivery_inflight`.**
   - **No state change is needed.** Every delivery button already carries the dispatch ID: on Telegram, `ro1`, `rj1`, `rc1` and `rr1` in `channels/telegram/callbacks.py:67-100`; on WhatsApp, the payloads at `ordelo/rider_messaging/whatsapp.py:92-161`. The rider agent's state also holds `dispatch_id` (`rider_agent.py:108`, set by `agent_runner.py:331`).
   - **Where the check goes.** `delivery_inflight` is keyed by `dispatch_id` and holds `rider_id` (`delivery_inflight.sql:167-174`). Its row exists from assignment (`job_assign_dispatch.sql:175`) until completion or cancellation (`dispatch_complete_func.sql:88`, `dispatch_cancel_before_pickup.sql:92`), and reassignment goes through cancellation. Add `EXISTS (SELECT 1 FROM delivery_inflight WHERE dispatch_id = $1 AND rider_id = $2)` to `rider_thread_describe` (`rider_threads.sql:100-122`, already called on each tap by `_job_actor`). That is one primary-key lookup inside an existing call, with **no extra round trip**. `_job_actor` (`jobs.py:155`) then rejects the tap when that check is false.
   - **Which taps.**

     | Tap | Check against `delivery_inflight`? |
     |---|---|
     | Job-card actions (`rj1`) | Yes |
     | Cancel confirmation (`rc1`) | Yes |
     | The new acknowledgement | Yes |
     | WhatsApp `/riderLocationRequest` and `/riderCancelConfirm` | Yes |
     | Offer taps (`ro1`) | No. They come before assignment, when there is no row yet. They keep their dispatch-owner check. |
     | Cancel-reason taps (`rr1`) | No. They come after the row is deleted. The RPC already checks ownership. |
     | Typed rider messages to the agent | Unchanged |

   - **Existing WhatsApp gaps found while checking:**
     - `/riderLocationRequest` takes the rider's phone from the button payload and never compares it with the sender (`on_callback_wa_handler.py:145-170`).
     - WhatsApp offer Accept/Decline doesn't check that the offer belongs to the sender (`:118-139`, `dispatch_actions.py:143`); Telegram does (`jobs.py:106`).
     - A stale offer Decline on an already-assigned job starts the cancel flow (`dispatch_actions.py:97-105`).

     Fix the first two in the same change. Record the third in `docs/to-do.md`.

## Open questions for the owner (answered above)
1. Which governs rider scope: decision 23 or decision 43 (B1)?
2. May the release add one support-case table (B2)?
3. Is replacing the LLM consolidation in D19 with deterministic replacement acceptable (O3)?
4. Which Telegram bot sends Overwatch escalations, and should members who chose WhatsApp only be excluded (B3)?
5. Should every rider tap be checked against the current rider in `delivery_inflight` (B9)? Decided: yes, for every tap on a delivery. See owner decision 5.
