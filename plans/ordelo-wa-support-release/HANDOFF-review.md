# Handoff: review findings and owner decisions for the WhatsApp support plan

To the planning agent. An adversarial review of this plan pack is in [REVIEW.md](REVIEW.md). Read it in full; every finding cites file:line evidence from OrdeloAgent `8539e85` and restaurant-agents `9449418`. The owner has decided the open questions below. Update the plan pack to match. **This step changes the plan only:** no application code, SQL, routing or deployment changes, and no messages sent on WhatsApp or Telegram.

## Owner decisions (12 December 2026, these override the 43-decision register where they conflict)

1. **Decision 23 governs rider scope.** Remove consent per assignment, one-time pins and conditional ETA (decisions 29–33) from this release and mark them Future work. Rider work in this release is delivery-instruction updates and the optional acknowledgement only. Update decision 43 to match.
2. **New tables are allowed where state needs them; name each one to the owner.** Replace "No new tables" with these two:
   - `ordelo_wa_support_case`: case key, order (nullable for chats with no order), verified chat, category (fixed enum), status, raised_at, last_reminder_at, recipients_ok, recipients_failed.
   - `rider_instruction_update`: order, dispatch, revision, text, saved_at, notified_at, acknowledged_at. This replaces `food_order.instruction_revision` and the acknowledgement or consent columns proposed on `delivery_dispatch` and `ordelo_wa_subscription`.

   If you find state that genuinely needs another table, list it for the owner instead of adding columns to existing tables.
3. **Notes are a simple replacement.** Rebuild `food_order.notes` the same way every time, as `kitchen_note` + `Delivery instructions: <latest>` + `pin_note(address)`, recomputing the pin line. Don't parse `notes`. When text has to be cut to fit the 300-character card, cut the instruction and never the pin line. Remove the LLM consolidation from decision 19 and CODE.md.
4. **Overwatch alerts go by Telegram only.** Recipients are `restaurant_admin` rows that pass `is_overwatch(phone)`, have `tcid` set, and have `'telegram' = ANY(channels)`. Admins who chose WhatsApp only are excluded. Read membership fresh, with the SQL check only (not the 1-hour cache in `config/params.py`). The alert carries no admin or dashboard link. Name the sending bot.
5. **Check every rider tap on a delivery against `delivery_inflight`.**
   - Add `EXISTS (SELECT 1 FROM delivery_inflight WHERE dispatch_id = $1 AND rider_id = $2)` inside `rider_thread_describe`. `_job_actor` already calls it on every tap, so there's no extra round trip.
   - Reject the tap when that check is false.
   - Apply it to job-card `rj1`, cancel-confirm `rc1`, the new acknowledgement, and WhatsApp `/riderLocationRequest` and `/riderCancelConfirm`.
   - Leave offer taps `ro1` (before assignment) and cancel-reason taps `rr1` (after the row is deleted) as they are.
   - The dispatch ID is already in every callback and in the rider agent state (`rider_agent.py:108`), so the state needs no change.
   - In the same change, fix two WhatsApp gaps:
     - `/riderLocationRequest` trusts the phone number in the button payload over the actual sender.
     - WhatsApp offer Accept/Decline doesn't check that the offer belongs to the sender.
   - Add the stale offer-Decline-starts-cancel issue (`dispatch_actions.py:97-105`) to `docs/to-do.md`.

## Release shape: replace the single big-bang gate with independent slices

Each slice gets its own tests and a short Chrome smoke run with `verify-test-order-local-setup`, and ships on its own:

| Slice | Contents |
|---|---|
| **0. Bug fixes** | Receipt quote chosen for each send (B5). Graph routing that keeps every tool call, with at most one mutating tool per step (B4). Runner fallback reply. Rider tap check (decision 5). Port guard on the tests/sql test database. |
| **1. Conversation** | Prompt written as a diff against `graph.py:81-110`. Language and style set by the prompt, with no `set_reply_language` tool. Read-only discovery. Cancellation and contact advice. Restaurant phone from the existing registry. |
| **2. Facts** | Approximate pickup time from `food_collected` (unknown if missing). Payment state as additive JSON on `order_progress` / `ordelo_wa_status`. Payment-wording fixtures. |
| **3. Escalation** | `ordelo_wa_support_case` and its RPCs. Telegram Overwatch sender returning a result for each recipient. Reminder claimed by a conditional `UPDATE` at least 5 minutes after the last one. |
| **4. Rider instructions** | `rider_instruction_update`, deterministic notes rebuild, a rider-tool card resend and the optional acknowledgement. |
| **Later** | Decisions 4 and 29–33. |

## Must also fix in the pack (from REVIEW.md)

- **B4:** `graph.py:629-632` treats every non-send tool as a read and drops them all when `order_status` is in the same model message. The surviving calls run concurrently. Keep every existing tool (D23). Add a test with three or more tool calls that fails on today's code.
- **B5:** `send.py` quotes the stored receipt on every send. A chat reuses one active thread, and the one-order check fails open, so order B's receipt can quote order A's.
- **B8:** local test orders stay "authorised" because capture fails for simulated payments, not because of the W-id gate. Prove the payment wording with fixtures only. Add the capture failure that leaves no record to `docs/to-do.md`.
- **S2:** the CODE.md §1 helpers use state names that don't exist. Rewrite them with the peer's real states (`progress.py:49-61, 79-84`) or label them pseudo-code. Stop presenting "17 checks pass" as evidence.
- **S4:** make `summary` optional on `escalate_to_overwatch` (D35). Key a case by order or chat plus a category enum, not by "normalised concern" (D37).
- **S6:** decide how D10's escalation relates to the existing 30-minute WhatsApp alert in `job_rider_pickup_alerts.sql:152`.
- **S10:** define isolated worktrees for both repositories (`$OA` and `$P`), and start each worker in the repository it owns.
- **S11:** the conductor owns `tests/sql/conftest.py` `MIGRATION_FILES`, `build_guide.py` output and `catalog.json`.
- **S12:** mark VERIFY rows that need time windows (29:59/30:00, 4:59/5:00) as fixtures only.
- **S13:** `drift_check` can't run on the 5544 cluster, which lacks pgvector and PostGIS. Say so.
- **S1:** recheck link anchors against the named symbol: `graph.py#L615`, `app.py#L232`, `location.py#L78` and `customer_order_view.py#L94` are wrong.
- **O7:** drop or regenerate the 120 KB `index.html` so it can't drift from the Markdown.

## Deliverables

Update PLAN.md, CODE.md, CONDUCTOR.md, VERIFY.md and `2026-12-12-ordelo-agg-interview.md` to match the above. Keep the decision numbering, and mark changed decisions "(owner revision, 12 Dec)". Then report:
- each file changed;
- every finding in REVIEW.md you chose not to apply, with the reason;
- any new table beyond the two named here.
