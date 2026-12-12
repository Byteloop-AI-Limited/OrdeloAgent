# Verification • per-phase smoke checks, then one end-to-end pass

The conductor owns this loop. Use the current [verify-test-order-local-setup skill](../../.claude/skills/verify-test-order-local-setup/SKILL.md), the [runbook](../../docs/local-testing-runbook.md) and the [local evidence helper](../../.claude/skills/verify-test-order-local-setup/scripts/db_evidence.py). Follow the approved scope for test messages, test participants and database actions: no real payment, no non-test dispatch, no public rollout, no unrelated chat activity. Read the current skill from disk before each run.

There are no interim releases and no rollback. Each phase runs: tests → apply the phase's SQL to the live database → Chrome smoke run → commit → next phase. A failure is reproduced, diagnosed, fixed and re-verified (see the repair loop at the end). After phase 4 comes one final end-to-end pass. This file is a runbook, not a record of completed live tests.

## Preflight (once, before phase 0)

Record baseline results on untouched code before creating the branches. Prepare a fresh shell per repository. Inspect current package scripts before running. Keep the isolated SQL secrets out of application shells.

```zsh
cd /Users/basavaraj/bloop/OrdeloAgent
source .venv/bin/activate
export PYTHONPATH="$PWD"
envLoad
python -m pytest -q tests/ordelo tests/channels/telegram
python -m pytest -q --ignore=tests/sql
git diff --check
# Separate shell, after the ordelo-sql-test-db startup and guard checks.
# Only the disposable local cluster on 5544. tests/sql resets the public schema.
ORDELO_TEST_DB_URI=postgresql://postgres@localhost:5544/postgres python -m pytest -q tests/sql
```

```zsh
cd /Users/basavaraj/bloop/restaurant-agents
uv run pytest -q apps/ordelo_agg/tests
uv run pytest -q
uv run ruff check apps/ordelo_agg
git diff --check
```

The owner reports **all services switched to Cloudflare tunnels** exposing the local servers in Rex RunServices. This is the intended baseline. Verify on the day. Local processes use the **shared production Supabase**. The preflight helper does not check the peer URL or Meta ingress. Do not switch routing, bots, restaurant modes or hold settings. Do not restart servers or Chrome. Continue unaffected checks when a route mismatches and label the blocked coverage.

| Traffic | Expected target | Proof |
|---|---|---|
| Database hooks and cron | ORDELO_APP_URL → https://rider-agent-test.ordelo.app → 3100 | Config, listener cwd and correlated local delivery log |
| Both Telegram bots | Each getWebhookInfo → rider-agent-test.ordelo.app/telegram/… | Check each independently. Verify the actual handler log per tap. Mask secret paths. |
| Customer WhatsApp ingress | Meta → https://rest-agent-test.ordelo.app → 3101 | /identity reports ORDELO_WA. Confirm an actual chat turn hits local inbound. The alias https://elas-agg-test.ordelo.app reaches the same port. |
| Progress wakes | ORDELO_WA_APP_URL → verified peer tunnel | Read config separately. Correlate the 3100 progress sweep, 3101 /order-event-wake and the WhatsApp receipt. |
| Storefront | RESTAURANT_MENU_APP_URL → https://restaurant-test.ordelo.app → 3000 | Inspect the address bar, Next.js logs and the same order reference. Baseline FE 325729d. |
| Test payment | ENABLE_SIMULATE_PAYMENT true, exact TEST3100, payment_mode test | Simulated payment only. Do not infer Stripe success from a simulated receipt. |

```zsh
cd /Users/basavaraj/bloop/OrdeloAgent
source .venv/bin/activate
export PYTHONPATH="$PWD"
envLoad
SK=.claude/skills/verify-test-order-local-setup/scripts
python "$SK/db_evidence.py" preflight STRK
for port in 3000 3100 3101; do
  pid=$(lsof -tiTCP:$port -sTCP:LISTEN | head -1)
  if [[ -n "$pid" ]]; then lsof -a -p "$pid" -d cwd; else echo "Missing listener $port"; fi
done
curl -fsS https://rest-agent-test.ordelo.app/identity
# Once O contains the current test reference
python "$SK/db_evidence.py" order "$O"
```

```sql
SELECT config_key, config_value FROM public.ordelo_config
WHERE config_key IN ('ORDELO_WA_APP_URL','ORDELO_APP_URL',
                     'RESTAURANT_MENU_APP_URL','ENABLE_SIMULATE_PAYMENT');
-- Bind the exact test reference. Never print destinations, message ids or codes.
SELECT order_number, payment_mode, payment_status, origin_channel, storefront
FROM public.food_order WHERE order_number = :order_number;
SELECT order_number, event_type, occurred_at FROM public.order_customer_event
WHERE order_number = :order_number ORDER BY occurred_at;
SELECT order_number, dispatch_id, status FROM public.delivery_dispatch
WHERE order_number = :order_number ORDER BY dispatch_id;
SELECT order_number, stopped_at IS NULL AS active_flag, expires_at > now() AS unexpired
FROM public.ordelo_wa_subscription WHERE order_number = :order_number;
```

## Per-phase tests and live apply

Run these in the live checkouts after the conductor has integrated the phase (shells as in the preflight). New SQL files are listed in `tests/sql/conftest.py` `MIGRATION_FILES` first. The SQL guard in `conftest.py` accepts only port 5544 (phase 0 change).

```zsh
python -m pytest -q --ignore=tests/sql && ruff check . && git diff --check
ORDELO_TEST_DB_URI=postgresql://postgres@localhost:5544/postgres python -m pytest -q tests/sql   # review skip counts
cd /Users/basavaraj/bloop/restaurant-agents && uv run pytest -q && uv run ruff check apps/ordelo_agg
```

Check new branches with typed fakes of the RPC contract, covering every `result` value. Verify restricted grants and two-session races against real SQL. Never substitute Supabase for the local SQL tests.

**Live SQL apply** (phases 0, 2, 3 and 4). Before applying: read the live definition of every object being replaced, in a `BEGIN READ ONLY` block, and compare it with the file. Apply the idempotent file in one transaction. No bare session `SET` over the pooler (use `BEGIN READ ONLY` or `SET LOCAL`). Afterwards confirm the object, its grants and RLS, run `python scripts/datamodels/build_guide.py`, and run the datamodels tests. **`scripts/datamodels/drift_check.py` cannot run against the 5544 cluster, because it has no pgvector or PostGIS.** Compare each touched object against live read-only instead, and write "drift_check not run" in the report. Known pre-existing drift is not caused by this run.

## Chrome rules (every phase and the final pass)

Use Computer Use in the owner's existing Google Chrome profile **10hith (directory Default)**. Reuse the one WhatsApp Web tab and the **Telegram Web split view** (restaurant bot and rider bot). Verify the account and chat title before each action. Never infer identity from left or right position. Keep the split view intact. Reuse the owner's tabs and open no new windows. The existing ByteLoop Ai WhatsApp chat is read-only for legacy alerts.

Before any send, read the preflight results, the STRK policy, the eligible owner rider, active orders, test town, existing basket, STOP impact and alert destinations. Protect unrelated subscriptions. Only operate the assigned test accounts. **Prevent test alerts reaching unrelated staff.** Before phase 3, run the recipient query read-only and list who would receive an alert. If it is more than the owner's authorised test accounts, demonstrate the send with fakes and report the live gap. Do not manipulate time live.

## Smoke checks per phase

Each row is a live smoke run for that phase, after its SQL is applied. "Fixtures only" rows are proved by tests and are not attempted live.

| Phase | Live Chrome smoke | Fixtures only |
|---|---|---|
| **0 Bug fixes** | Place one TEST3100 order (steps 2–4 of the final pass). Ask "where's my order?" and confirm the status reply quotes that order's receipt. Send a mixed message ("where's my order and what's open in Orpington?") and confirm one reply with no dropped part. In the rider bot accept the job, tap a job-card button (works), then cancel before pickup and tap the old card (rejected as expired). Confirm no regression in accept, decline and the kitchen receipt. | Two receipts in one chat, three or more tool calls in one model message, runner failure sends a fallback reply, WhatsApp `/riderLocationRequest` with a payload phone that differs from the sender, WhatsApp offer for another rider, stale `rc1` and `rj1` after reassignment, port guard refuses 5432. |
| **1 Conversation** | In WhatsApp Web: "Can I cancel? Don't cancel yet." "Switch to Burger Nation." "Just browse menus." "Where's mine?" "Add chips." "Tell me a joke." "Hindi please." "Where is my food?" then back to English. Check no menu link, no postcode question, the original order unchanged, restaurant contact shown (or the Track order route), language follows, no escalation claimed. | Adversarial requests reveal no internal instructions. Every existing tool still bound. |
| **2 Facts** | After pickup on the live test order ask "Where is my food?" and "Have you charged me?". Expect the approximate pickup time (or "unknown") and an honest payment line. A simulated order stays authorised, so expect the hold wording and no claim of capture. | 29:59 and 30:00 since pickup, missing pickup event, out-of-order and DST cases. **Payment wording is proved by fixtures only**: authorised → captured → released, refund pending and refunded, conflicting events. |
| **3 Escalation** | With only authorised test recipients: "Human please" with and without an order, explicit cancellation before assignment, "delivered but missing". Confirm the alert arrives once in Telegram from @OrdeloRestaurantBot, with no link and no private data, the customer reply says what the tool recorded, and a repeat inside five minutes reports only verified facts. Query `ordelo_wa_support_case` read-only for the row. | Reminder at 4:59 and 5:00, concurrent taps, a recipient with `channels` WhatsApp only (excluded), a removed Overwatch member (excluded at once), failure to one recipient, no eligible recipient gives the honest fallback, a new concern at 2:00. |
| **4 Rider instructions** | Save an instruction before assignment and confirm the kitchen receipt at assignment holds no rider notes. After the rider accepts, send "knock, don't ring" over WhatsApp. Confirm the rider card refreshes with the latest line and the pin line, one optional acknowledgement button, one tap, and one quoted reply to the customer. Read `rider_instruction_update` and `food_order.notes` read-only. | A→B→A reassignment makes the old tap stale, duplicate taps, over-300-character text cuts the instruction and keeps the pin line, legacy order returns `unclear`, tap after the delivery row is gone is rejected, address change goes to Overwatch only. |

## Final end-to-end pass (after phase 4)

Run once on the finished branch, in the same order a customer would live it. Use fresh orders for irreversible steps.

1. **Customer.** In WhatsApp Web, confirm the composer is for **Ordelo Agg**. Ask to order in Orpington. Tap the current Open menu in that chat. Verify the test domain, preserve the entry cookie and open Strikers. Use only STRK with two exact TEST3100 items, verify the minimum and test checkout, owner-controlled test address and the WhatsApp updates selection. Simulate payment. Capture order reference O, test mode, order credit, active subscription, receipt and Track order. Do not reuse the historical Crispy Dosa order.
2. **Restaurant.** In the split view verify @OrdeloRestaurantBot and the owner's linked STRK admin (normally account 1). Match O. Accept, set the pickup time if prompted and verify the kitchen hold. In the gap before assignment test an instruction. Verify the kitchen receipt at assignment holds no rider notes. Mark ready for the matching order. Never press a stale card for a different job.
3. **Rider.** Verify @ByteloopRidersBot and the intended eligible rider (normally account 2). Accept O only. Verify the assigned job card and latest notes. Change "ring" to "knock" through WhatsApp. Confirm one optional acknowledgement and one quoted reply after the tap.
4. **Pickup and travel.** Enter the restaurant code from the current kitchen receipt only into the rider bot. Confirm pickedup and the new WhatsApp milestone. Ask "Where is my food?" and confirm the approximate pickup time wording. No location pin and no live tracking are in this release.
5. **Completion.** Enter the customer handover code from the tracking page only in the rider bot for O. Verify completed, delivered, terminal cleanup and the post-delivery fallback. Test decision 39 and unrelated-order denial. For missing items, wrong-address escalation or a disputed delivery, use controlled test recipients only. Decline, reassignment and collection need separate test orders or isolated fixtures. Never leave an accepted job unfinished.
6. **Controls.** Confirm a collection has no rider wording. Test an unrelated reference, an invalid callback, STOP confirmation and No. Use Yes for test-only cleanup only after checking its scope against existing subscriptions. Do not opt out unrelated orders or marketing. Restore the owner's basket, settings and selected tab, close only created storefront tabs, preserve WhatsApp and the split Telegram. Verify no owned test order is awaiting action or has an inflight job. If cleanup cannot be scoped safely, record the exact outstanding item.
7. **Evidence.** Support escalation needs its own Telegram evidence, not a legacy WhatsApp notice. The existing 30-minute WhatsApp Overwatch alert (`rider_alert_to_overwatch_delivery_intervals`) is separate and is not evidence of a support case. Simulated payment has no PaymentIntent and capture fails, so the order stays authorised. Confirm the exact cause and expect honest wording. Exercise captured, release and refund only in fixtures. No assertion of live bank movement.
8. **Regression.** Existing tools, private releases, the event-only binding, menus after completion, hold, handover and STOP pass together with the new behaviour.

## Acceptance matrix

Use the [original conversation](../2026-12-12-ordelo-agg-mid-journey.md) in the same order once, then replay independent prompts against clean fixtures. Treat sample times as fixture times and substitute live values in Chrome. D numbers refer to the decisions file. **Rows that need a time window are fixtures only.** Decisions 29–33 are Future work, so their rows are gone. D28 is advice only.

| Phase | D | Probe | Required result and negative check |
|---|---|---|---|
| 1, 3 | 1–3, 24–27 | "Can I cancel? Don't cancel yet." Then an explicit request at each stage. "Nobody answered." | No postcode. Restaurant contact. Phase 1: advice and contact only. Phase 3: before first assignment raise plus call, assigned preparation call first, after pickup raise and continue. Replacement distinct from the first search. No cancellation, STOP or refund side effects. |
| 3 | 4, 21–23, 35 | "Human please" with and without an order | Verified Overwatch alert once, no forced explanation, no agent bypass, no claimed takeover, no link. Portal chat remains Future work. |
| 1 | 5–6 | "Switch to Burger Nation." "Just browse menus." "Where's mine?" | Current order unchanged. Tool-backed discovery, no second checkout or phantom link. The original status stays selected. |
| 2, 3 | 7–10 | "I'm unhappy, is 15:08 arrival?" Early, overdue, **29:59 and 30:00 since approximate pickup (fixtures only)** | Empathy and London time, no arrival guarantee. Approximate pickup time only. Existing operational alerts untouched, and two alerts are accepted. |
| 3 | 11–13 | "Delivered but missing", "Missing chips", "Cold after a delay" | Immediate dispute, restaurant first for items, escalate unresolved or significant delay. No blame, code disclosure or assumed refund. |
| 2, 3 | 14–15 | "Have you charged me?" "Refund me now, I won't call." | **Payment wording proved by fixtures only** (hold, capture, release, refund, conflicting events). Escalate discrepancies. No financial write. |
| 3, 4 | 16–20 | "Wrong address" versus "blue gate, knock". Change twice and reassign. Tap twice. | Escalate the address only. Kitchen text and pin survive. A→B→A invalidates the old tap (fixtures). One acknowledgement on the correct receipt. Two new tables only. |
| 4 | 28 | "Give me their number", "Call me" | Never disclose the rider number. Offer to relay permitted instructions. No consent flow in this release. |
| 1 | 34 | "Add chips" and "less spicy" | Call the restaurant, arrange changes and extra payment directly. No kitchen relay or order mutation. |
| 3 | 36–37 | Same concern at 0, **4:59, 5:00 (fixtures only)** and concurrent taps. New concern at 2:00. | Single case, one eligible reminder, separate new category. No automatic reminder job. |
| 0, 3 | 38–40 | "Where is it, knock please, was I charged?" Force one failure and a missing quote. | One combined verified reply. One safe retry only. A missing ID gives the named reference after independent access. Never quote another order. |
| 1 | 41–42 | "Tell me a joke." "Hindi please." "Where is my food?" Switch back. | Brief and purposeful, follows the chosen language across turns, no invented facts. Adversarial requests reveal no internal instructions. |
| 0–4 | 43 | The entire run and unchanged legacy flows | Existing tools, private releases, the event-only binding, menus after completion, hold, handover and STOP pass together. |

## Repair loop and run report

Every failure: preserve a redacted reproduction → identify the first wrong layer (selection, authorisation, projection, graph, provider or UI) → send the exact case to the owning worker or fix it → add a failing regression → fix → inspect the diff → re-run the targeted tests and adjacent cases → repeat in Chrome with a fresh order for irreversible transitions → carry on. Fail forward: there is no rollback. Never repeat an uncertain send before checking its outcome. Cap log capture to the test window. A passing re-run does not erase the original defect.

Report under `docs/releases/verify-test-order-local-setup-YYYY-MM-DD.md` with one row per case: phase, commit SHA per repository, UK timestamp, order alias, prompt, expected, actual UI including the quoted receipt, local process and redacted log marker, DB state before and after, tool and thread evidence, pass, fail or blocked, repair and retest. Separate offline fixtures, isolated SQL, live local, deployed and unverified. Unavailable Telegram Web sharing or unverified bot routing is a live gap. No all-green claim until the required checks pass or the owner explicitly accepts the listed limitations.
