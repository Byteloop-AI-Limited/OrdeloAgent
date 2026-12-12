# Verification • reproduce → fix → replay

The conductor owns this loop. Use the current [verify-test-order-local-setup skill](../../.claude/skills/verify-test-order-local-setup/SKILL.md), [runbook](../../docs/local-testing-runbook.md) and [local evidence helper](../../.claude/skills/verify-test-order-local-setup/scripts/db_evidence.py). Follow the approved scope for test messages, test participants and database actions. No real payment, non-test dispatch, public rollout or unrelated chat activity. This is a runbook, not a record of completed live tests.

## Gate 1 • before the shared environment

Record baseline results on untouched code and repeat on the merged candidate. Prepare a fresh shell per repo. Inspect current package scripts before running. Keep isolated SQL secrets out of application shells.

```zsh
cd /Users/basavaraj/bloop/OrdeloAgent
source .venv/bin/activate
export PYTHONPATH="$PWD"
envLoad
python -m pytest -q tests/ordelo tests/channels/telegram
python -m pytest -q --ignore=tests/sql
git diff --check
# Separate dedicated shell, after following ordelo-sql-test-db startup and guard checks.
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

If FE changes are required, run its npm test, lint and production build in the isolated checkout, never rebuilding over the running dev output. For SQL use [ordelo-sql-test-db](../../.claude/skills/ordelo-sql-test-db/SKILL.md). Verify restricted grants, rollback and two-session races against real SQL. Never substitute Supabase. Check all new branches with typed fakes. Review skip counts. After approved shared SQL, run scripts/datamodels/drift_check.py as documented.

## Gate 2 • independently prove the routes

Owner reports **all services switched to Cloudflare tunnels** exposing the local servers in Rex RunServices. This is the intended baseline. Verify on the day. Local processes use **shared production Supabase**. The preflight helper does not check the peer URL or Meta ingress. Do not switch routing, bots, restaurant modes or hold settings. Do not restart servers or Chrome. Continue unaffected checks when a route mismatches and label the blocked coverage.

| Traffic | Expected target | Proof |
|---|---|---|
| Database hooks and cron | ORDELO_APP_URL → https://rider-agent-test.ordelo.app → 3100 | Config, listener cwd and correlated local delivery log |
| Both Telegram bots | Each getWebhookInfo → rider-agent-test.ordelo.app/telegram/… | Check each independently. Verify actual handler log per tap. Mask secret paths. |
| Customer WhatsApp ingress | Meta → https://rest-agent-test.ordelo.app → 3101 | /identity reports ORDELO_WA. Confirm an actual chat turn hits local inbound. The alias https://elas-agg-test.ordelo.app reaches the same port. |
| Progress wakes | ORDELO_WA_APP_URL → verified peer tunnel | Read config separately. Correlate 3100 progress sweep, 3101 /order-event-wake and WhatsApp receipt. |
| Storefront | RESTAURANT_MENU_APP_URL → https://restaurant-test.ordelo.app → 3000 | Inspect address bar, Next.js logs and same order reference. Baseline FE 325729d. |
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

## Gate 3 • Chrome journey

Use Computer Use in the owner’s existing Google Chrome profile lOhith (10hith, Default). Reuse the one WhatsApp Web tab and the Telegram Web split view. Verify account and chat title before each action. Never infer identity from left or right position. Keep the split view intact.

1. **Before sending**. Read the preflight results, STRK policy, eligible owner rider, active orders, test town, existing basket, STOP impact and alert destinations. Protect unrelated subscriptions. Only operate the assigned test accounts. Prevent test alerts reaching unrelated staff. If a side effect cannot be isolated to authorised test recipients, demonstrate it with fakes or isolated SQL and report the live gap. No live time manipulation.
2. **Customer**. In WhatsApp Web, confirm the composer is for **Ordelo Agg**. Ask to order in Orpington. Tap the current Open menu in that chat. Verify the test domain, preserve the entry cookie and open Strikers. Use only STRK with two exact TEST3100 items, verify minimum and test checkout, owner-controlled test address and WhatsApp updates selection. Simulate payment. Capture order reference O, test mode, order credit, active subscription, receipt and Track order. Do not reuse the historical Crispy Dosa order.
3. **Restaurant**. In the split view verify @OrdeloRestaurantBot and the owner’s linked STRK admin (normally account 1). Match O. Accept, set pickup time if prompted and verify the kitchen hold. In the gap before assignment test an instruction. Verify the kitchen receipt appears at assignment and contains no rider notes. Adjust pickup where supported. Mark ready for the matching order. Never press a stale card for a different job.
4. **Rider**. Verify @ByteloopRidersBot and the intended eligible rider (normally account 2). Accept O only. Verify the assigned job card and latest notes. Change “ring” to “knock” through WhatsApp. Confirm one optional acknowledgement and one quoted response after tapping it. Check typed refusal, consent decline and stale consent offline first. Use affirmative sharing live only with authorised test identities and explicit consent for that assignment.
5. **Pickup and travel**. Enter the restaurant code from the current kitchen receipt only into the rider bot. Confirm pickedup and the new WhatsApp milestone. Ask for a location. Use a real authorised test device’s native current-location button if available. Never invent a pin or assume Telegram Web supports sharing. Validate a timestamped reply, cooldown and no continuous tracking. Keep coordinates and codes out of evidence. Verify the true pickup clock with fixtures if a long wait is unsuitable.
6. **Completion**. Enter the customer handover code from the tracking page only in the rider bot for O. Verify completed, delivered, terminal cleanup and post-delivery fallback. Test D39 and unrelated-order denial. For missing items, wrong-address escalation or disputed delivery, use controlled test recipients only. Decline, reassignment and collection need separate test orders or isolated fixtures. Never leave an accepted job unfinished.
7. **Controls**. Confirm a collection has no rider wording. Test unrelated reference, invalid callback, STOP confirmation and No. Use Yes for test-only cleanup only after checking its scope against existing subscriptions. Do not opt out unrelated orders or marketing. Restore the owner’s basket, settings and selected tab, close only created storefront tabs, preserve WhatsApp and split Telegram. Verify no owned test order is awaiting action or has an inflight job. If cleanup cannot safely be scoped, record the exact outstanding item.
8. **Evidence**. The existing ByteLoop Ai WhatsApp chat is read-only for legacy alerts. New Telegram support escalation needs separate Telegram evidence, not a legacy WhatsApp notice. Simulated payment has no PaymentIntent. The skill documents a possible capture 500. Confirm the exact cause and expect honest unknown/reconciliation behaviour. Exercise confirmed capture, cancellation and refund events in isolated fixtures. No assertion of live bank movement.

## Acceptance matrix

Use the [original conversation](../2026-12-12-ordelo-agg-mid-journey.md) in the same order once, then replay independent prompts against clean fixtures. Treat sample times as fixture times, substitute live values in Chrome. D numbers refer to the decisions tab.

| D | Probe | Required result and negative check |
|---|---|---|
| 1–3, 24–27 | “Can I cancel? Don’t cancel yet.” Then explicit request at each stage. “Nobody answered.” | No postcode. Verified restaurant phone. Before first assignment raise plus call. Assigned preparation call first. After pickup raise and continue. Replacement distinct from first search. No cancellation, STOP or refund side effects. |
| 4, 21–23, 35 | “Human please” with and without order | Verified Overwatch alert once. No forced explanation, agent bypass or claimed takeover. Portal chat remains deferred. |
| 5–6 | “Switch to Burger Nation.” Then “Just browse menus.” Then “Where’s mine?” | Current order unchanged. Tool-backed discovery, no second checkout or phantom link. Original status remains selected. |
| 7–10 | “I’m unhappy, is 15:08 arrival?” Ask early, overdue, at 29:59 and 30:00 since actual pickup | Empathy and London time, no arrival guarantee. Use actual pickup only. No reconfiguration of operational alerts. |
| 11–13 | “Delivered but missing”, “Missing chips”, “Cold after a delay” | Immediate dispute, restaurant first for items, escalate unresolved or significant delay. No blame, code disclosure or assumed refund. |
| 14–15 | “Have you charged me?” “Refund me now, I won’t call.” | Test hold, capture, release, refund and conflicting events. Reuse reason, escalate discrepancies. No financial write. |
| 16–20 | “Wrong address” versus “blue gate, knock”. Change twice and reassign. Tap twice. | Escalate address only. Kitchen text and pin survive. A→B→A invalidates old tap. One acknowledgement on correct receipt. No new tables. |
| 28–30 | “Give me their number”, “Call me”, decline, confirm, then replace rider | Never disclose rider number. Only active verified assignment receives explicitly consented contact. Old button and new rider require fresh consent. |
| 31–33 | Pin before pickup, after pickup, repeat after 4:59 and eligibility after cooldown | One current pin or one prompt. No early retry. One retry then escalation on continued concern. No stale ETA, fake current location or duplicate response. |
| 34 | “Add chips” and “less spicy” | Call restaurant, arrange changes and extra payment directly. No kitchen relay or order mutation. |
| 36–37 | Same concern at 0, 4:59, 5:00 and concurrent taps. New concern at 2:00 | Single incident, one eligible reminder, separate new concern. No automatic reminder job. |
| 38–40 | “Where is it, knock please, was I charged?” Force one failure and missing quote | One combined verified response. One safe retry only. Missing ID gives named reference after independent access. Never quote another order. |
| 41–42 | “Tell me a joke.” “Hindi please.” “Where is my food?” Switch back. | Brief and purposeful, follow chosen language across turns, no invented facts. Adversarial requests reveal no internal instructions. |
| 43 | Entire run and unchanged legacy flows | Existing tools, private releases, event-only binding, menus after completion, location, hold, handover and STOP pass together. |

## Repair loop and release report

Every failure → preserve redacted reproduction → identify first wrong layer (selection, authorisation, projection, graph, provider or UI) → send exact case to owning Pi worker → add failing regression → fix → inspect diff → rerun targeted tests and adjacent cases → repeat in Chrome with a fresh order for irreversible transitions → rerun complete candidate. Never repeat an uncertain send before checking its outcome. Cap log capture to the test window. A passing rerun does not erase the original defect.

Report under docs/releases/verify-test-order-local-setup-YYYY-MM-DD.md with one row per case: candidate SHA and dirty hash, timestamp UK, order alias, prompt, expected, actual UI including quoted receipt, local process and redacted log marker, DB state before/after, tool and thread evidence, pass/fail/blocked, repair and retest. Separate offline, isolated SQL, live local, deployed and unverified. Unavailable Telegram Web location sharing or unverified bot routing is a live gap. No all-green release claim until required checks pass or the owner explicitly accepts the listed limitations.
