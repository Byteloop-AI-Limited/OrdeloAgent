---
name: verify-test-order-local-setup
description: Verify Ordelo changes end to end through the local Cloudflare test hosts. Covers Strikers TEST3100 checkout and simulated payment, Telegram Web kitchen and rider actions, the Ordelo WhatsApp progress chat (ordelo-wa peer) and the ELAS restaurant agent in WhatsApp Web, pg_cron hooks and Overwatch alerts. For Stripe sandbox, Swagger or WhatsApp-agent order creation use ordelo-local-automatic-orders.
---

# Verify a test order on the local setup

Run the real journey in the dedicated Agent Chrome, then prove each step three ways: what the customer or Telegram screen shows, the backend log, and a read-only database row. First proved on 25 November 2026 ([report](../../../docs/releases/verify-test-order-local-setup-2026-11-25.md)). The WhatsApp progress chat was added on 7 December 2026 ([report](../../../docs/releases/verify-test-order-local-setup-2026-12-07-ordelo-wa.md)).

## Facts to hold on to

- **One database: production Supabase.** Local services, deployed services and both bots share it. While the shared URLs point at the test hosts, real restaurants' triggers also run on the local code.
- **Routing goes through `python -m ordelo_env`** ([config/environments.yaml](../../../config/environments.yaml)). The local loop needs these six services on `test` (alias `local_loop`); `status local_loop` shows them:

  | Service | What it moves | `test` value (local) |
  | --- | --- | --- |
  | `ordelo_api` | `ordelo_config.ORDELO_APP_URL`: database triggers, cron, hooks | `https://rider-agent-test.ordelo.app` (3100) |
  | `restaurant_frontend` | `RESTAURANT_MENU_APP_URL`: storefront, checkout, tracking | `https://restaurant-test.ordelo.app` (3000) |
  | `ordelo_wa_api` | `ORDELO_WA_APP_URL`: order-event, details and handover wakes to the Ordelo Agg peer | `https://rest-agent-test.ordelo.app` (peer, 3101) |
  | `ordelo_agg_waba` | the Ordelo Agg number's Meta inbound webhook: customer chat messages to the peer (prod `https://ordelo-wa-agent.fly.dev/`) | `https://rest-agent-test.ordelo.app/` (peer, 3101) |
  | `telegram_rider`, `telegram_rest_admin` (alias `telegram`) | both bot webhooks (taps, typed messages) | `https://rider-agent-test.ordelo.app/telegram/...`, pending 0 |

  Switching routing moves **every** restaurant's live traffic (CRDO, CHAI, BNAT are `live`) onto the local code, so the owner switches it, or the agent only with the owner's approval for that run: `python -m ordelo_env plan --to test local_loop`, then `apply --to test local_loop --yes`; restore with `--to prod local_loop`. Leave the others alone: `ordelo-backend` (formerly `waba`) is the rider/main WhatsApp number (stays `prod`), the `*_agent` rows are restaurant agents, and `bnat_agent`'s `test` value is the same host as the peer. `ordelo_agg_waba` reads the number's keys from `restaurant-agents-env` and has no app-id check (one subscription); still prove inbound by sending a chat message and seeing the reply and the 3101 `POST /` log line.
- **The restaurant under test is the agent's to switch for the run:** `python -m ordelo_env apply --to test STRK --yes` (resets the backend and frontend caches), and back to its earlier mode (`--to closed`) at the end. Record both times. The owner can also switch a restaurant on the System dashboard's Restaurants page (test host only until release), so check the mode before you start; agents keep using the CLI.
- **The owner runs the three servers** (backend uvicorn on 3100, Ordelo Agg peer uvicorn on 3101, `next dev` on 3000). Never stop or restart them. They reload on save and serve live traffic, so keep every save importable and apply SQL before code that calls it.
- **Only exact `TEST3100` for the test basket.** Any configured restaurant can be tested with owner approval; the browser steps below use STRK. After the pending rider rollout, test offers go only to normally eligible riders in town `dummy`, not specifically overwatch. The normalised item is £50; two items total £100 before fees. Before rollout, verify the deployed rule and actual menu price.
- **Open the configured storefront:** `https://restaurant-test.ordelo.app/town/orpington/strk`.

| Step | Runs on the local code when |
| --- | --- |
| Storefront, checkout, tracking page, dashboard links | You are on `restaurant-test.ordelo.app` |
| Restaurant and rider hooks fired by database triggers and cron (timeout sweep, default pickup, dispatch, pickup set, alerts) | `ORDELO_APP_URL` is the test host |
| Telegram taps, commands and typed messages | That bot's webhook is `rider-agent-test.ordelo.app/telegram/...`; otherwise the **deployed** bot handles them and calls the same SQL |
| WhatsApp messages to the Ordelo peer number, and progress sends | Inbound: the number's Meta webhook points at the tunnel (`rest-agent-test.ordelo.app`, peer on 3101) rather than the Fly app `ordelo-wa-agg`. Sends: `ordelo_config.ORDELO_WA_APP_URL` is the tunnel. Check both; the identity route on 3101 answering `ORDELO_WA` only proves the local peer is up |

If the change is in a Telegram handler and the webhook is still on production, the live run cannot verify it. Say so and ask the owner to switch the webhook.

Run cheaper evidence first, and note failures that already existed before your change:
1. offline tests (`pytest`; frontend `vitest`, `lint`, `build`)
2. isolated SQL (`ordelo-sql-test-db` skill)
3. this live run. For kitchen and rider journeys that need no storefront order, the fake `STRK-TEST-*` rows in [live-order-test-harness.md](../../../docs/live-order-test-harness.md) are lighter.

## Keep runs token-efficient

Check the database and local logs first. Agent Chrome runs in background tabs and leaves the foreground app alone. Use Agent Chrome for a tap, a message, or the exact page or chat evidence the scenario needs. Read the affected card by order marker, keep chat reads short, and filter storefront reads to relevant text. Correlate Telegram callbacks with `t_inbox`, WhatsApp progress with `ordelo_wa_order_event`, and the final state with `db_evidence.py order`. Keep confirmation codes and invitation tokens out of the run report.

## 1. Preflight

**Required local and Cloudflare gate before live work and at handback.** Use the database-operations skill to read only ORDELO_APP_URL, ORDELO_WA_APP_URL and RESTAURANT_MENU_APP_URL from ordelo_config. Compare with python -m ordelo_env status local_loop including the separate inbound Meta and Telegram routes. Record each independently. Check cloudflared is running and its ingress maps the test hosts to the intended ports. For each listener record PID, cwd and revision and verify it serves the intended edits.

| Local origin | Cloudflare HTTPS host | Required GET evidence |
| --- | --- | --- |
| 127.0.0.1:3100 | rider-agent-test.ordelo.app | /openapi.json includes /web/eligibility |
| 127.0.0.1:3101 | rest-agent-test.ordelo.app | /identity identifies ORDELO_WA |
| 127.0.0.1:3000 | restaurant-test.ordelo.app | /api/web/catalogue returns expected towns and restaurants in live mode |

Use bounded requests on both loopback HTTP and remote HTTPS, no redirects. Require 200 and matching application content, not just a socket, DNS, or Cloudflare response. Check a feature-specific probe too: `python $SK/deploy_probe.py check --env test <markers>` (markers below, section 8) proves the local servers reloaded with the change. Record time, host and outcome without customer data or secrets. A production route, wrong checkout, hold bypass or failed probe blocks the affected live claim. Continue offline and isolated checks. Never switch routing or restart shared services implicitly.

```zsh
cd /Users/basavaraj/bloop/OrdeloAgent && source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad
SK=.claude/skills/verify-test-order-local-setup/scripts
ac() { uv run --script "$HOME/.codex/skills/agent-chrome/scripts/cdp.py" "$@"; }
python "$SK/db_evidence.py" preflight
python -m ordelo_env status          # local_loop services on test (status local_loop), the restaurant's mode
curl -s http://127.0.0.1:3101/identity   # {"app":"ORDELO_WA",...}
ac status
H="$SK/live_helpers.py"              # CDP helpers used below
```

- If the dedicated Chrome is down, record that the run uses the [Agent Desktop fallback](references/agent-desktop.md). If Chrome is up but an account or tab is missing, fix the dedicated setup before running.
- Require `ENABLE_SIMULATE_PAYMENT=true` and the six `local_loop` services on `test` (table above; SQL fallback in the [runbook](../../../docs/local-testing-runbook.md) sections 5 and 7). Check the Telegram webhook pending counts (0). For WhatsApp, confirm both routing directions and the peer's release or hold state for this scenario.
- Confirm the running backend checkout with `lsof -a -p $(lsof -tiTCP:3100 -sTCP:LISTEN | head -1) -d cwd`. Record the commit and whether it is deployed, current timeout and pickup defaults, and the intended eligible rider.

- **The running code is your code.** The servers reload on save (uvicorn `StatReload`, `next dev`). Check the process started after your last edit: `ps -o lstart= -p $(lsof -tiTCP:3101 -sTCP:LISTEN | head -1)` (same for 3100), or the last `Reloading...` / `Application startup complete` lines in its pane.
- **Logs.** The services run in Rex panes labelled `OrdeloAgent` (3100), `restaurant-agents` (3101) and `restaurant-frontend` (3000): find them with `rex block ls -A`, read with `rex capture -b <id> --trim`. Captured lines wrap at the pane width, so join lines (`tr -d '\n'`) before searching for a phrase, and cut from the run's first timestamp.

Use [Rex CLI for Ordelo verification](../rex-cli-verification/SKILL.md) to locate the local services and capture compact logs. If SQL is part of the change, check the live definition against the intended worktree and commit before deciding whether an earlier migration needs applying.

## 2. Check the Agent Chrome tabs

```zsh
ac tg accounts
ac tg read OrdeloRestaurantBot --as kitchen --last 3
ac tg read ByteloopRidersBot --as rider --last 3
```

Use `ac tg latest BOT --as ACCOUNT` if the chat is showing older cards. Confirm the enrolled kitchen admin, the enrolled rider and one WhatsApp Web tab in the dedicated profile. Check that the rider mapped to `rider` is eligible in preflight before a delivery run. Use the same tabs throughout. Keep the normal Chrome profile for fallback runs.

### Overwatch alerts on WhatsApp Web

Read only the latest messages from the exact ByteLoop Ai chat with `ac wa read 'ByteLoop Ai' --last 5 --json`. Record the alert count and masked text, time, database outcome and local send log. Record API acceptance and arrival observed in WhatsApp as separate evidence.

Start the watcher in the background and keep its log:

```zsh
nohup python $SK/db_evidence.py watch 2400 > "$SCRATCH/watch.log" 2>&1 &
```

## 3. Place the order

```zsh
ORIGIN=https://restaurant-test.ordelo.app
TAB=$(ac web open "$ORIGIN/town/orpington/strk" | jq -r .tab)
ac web read "$TAB" --origin "$ORIGIN" --controls-only \
  --control-match '^(Collection|Delivery|Add TEST3100|View basket)$'
```

**Storefront hold.** When the frontend's `.env.local` sets `WEB_HOLD` (it did on 17 Dec 2026: `WEB_HOLD=orpington`), menus show **ORDERING PAUSED** and checkout is refused. Open the run tab, then set the preview cookie in that same tab: `python $H preview "$TAB" /town/orpington/strk` (runs `npm run preview-link` with the frontend's env, token masked). The banner stays on the page while previewing, but checkout works. Clear it at the end with `python $H preview-exit "$TAB"`. For a chat-started order, set the preview before opening the chat's menu link.

Use a filtered read for the current controls, `ac web click "$TAB" SELECTOR --label 'Exact label' --origin "$ORIGIN"`, and `ac web fill "$TAB" SELECTOR VALUE --origin "$ORIGIN"`. Narrow the selector to one visible control. Keep the same tab for checkout, review and tracking.

For a basket read, scope the text with `--selector '[role="dialog"],dialog'` and use `--control-match '^(Remove .+|Go to checkout)$'`. Include every **Remove** control so mixed baskets remain visible. At checkout, read every quantity line with `--text-match '^[0-9]+ × '` and request `--control-match '^Continue to review$'`. Expand the read if the expected controls or item summary are missing.

1. Select Delivery or Collection. For Delivery use the agreed test address (postcode BR6 6DN and house number 1).
2. Record any existing basket contents. If mixed, leave them intact and stop. Add only exact `TEST3100` and set quantity to 2. Check the basket and checkout each show exactly `TEST3100 × 2` before pressing **Continue to review**, which can create an unpaid order.
3. On review, require the test-order notice and **Simulate payment**. Stop here for a review-only case. Otherwise simulate once, then record the order number `O` from tracking.
4. If the result is ambiguous, look up the order before retrying. Record any unintended unpaid draft and leave it unpaid. Restore the basket if the run changed pre-existing test lines.

## 4. Act as the restaurant

```zsh
ac tg buttons OrdeloRestaurantBot --as kitchen --order "$O"
ac tg tap OrdeloRestaurantBot 'Accept' --as kitchen --order "$O"
ac tg read OrdeloRestaurantBot --as kitchen --last 5 --json
```

| To check | Do | Expect |
| --- | --- | --- |
| Pickup fallback | Accept, leave the time buttons | About 15 s + one 10 s sweep later: `auto_accept`, `after_order` = default minutes |
| Explicit pickup | Accept, **wait 5 s**, then tap the exact pickup label with `--as kitchen --order "$O"` before 15 s have passed | `restaurant_accept` stays; the chosen time survives the sweep. The window is tight: read the time buttons in the same command sequence as the Accept, or the fallback wins (it did on 7 December). A revised time (`+10 min`) after the fallback is a valid way to test a pickup change |
| Decline | Exact `Decline` label | `declined` / `restaurant_decline`; shared "couldn't accept" copy |
| Silence | Tap nothing; Read the tracking tab at the configured timeout | With the nine-offset STRK override applied: nine checkpoints seeded, observe Telegram cards where possible, then `auto_decline` after the two-minute threshold plus sweep jitter. `sent` means hook acceptance, not confirmed delivery. |
| Ready | `'Ready'` | `ready_at` set; the rider is told (delivery) |

Wait for tracking status changes with `ac web wait "$TAB" --origin "$ORIGIN" --selector <status selector> --until '^Delivered$' --evidence "$HOME/.chrome-agent/evidence/<run>.jsonl"` instead of polling `web read`; it prints only the from/to change and keeps every observed state in the evidence file. Use a scoped `web read` once to learn the selector and status wording. If several reminders carry the same button, pass the current card’s ID from `tg buttons` as `--message-id`. Use the exact printed label, including any emoji.

## 5. Act as the rider (delivery)

```zsh
ac tg buttons ByteloopRidersBot --as rider --order "$O"
ac tg tap ByteloopRidersBot 'Accept' --as rider --order "$O"
python "$SK/db_evidence.py" order "$O"                             # assigned
```

1. Wait for the job card and "Thank you for accepting".
2. Read the restaurant code from the kitchen receipt and the customer code from the tracking page.
3. `ac tg send ByteloopRidersBot 'Picked up, restaurant code NN' --as rider` → dispatch `pickedup`, page "On its way".
4. `ac tg send ByteloopRidersBot 'Delivered, customer code NN' --as rider` → `completed`, page "Delivered".

To check the no-rider path, tap nothing: STRK times out after `STRK_DELIVERY_TIMEOUT_TIME` minutes. Never leave an accepted job unfinished.

## 6. Change a setting on purpose

Use the dashboard for its audit trail. Send `ac tg send OrdeloRestaurantBot "/manage" --as kitchen` and verify the **Manage Strikers Sports Bar** link before opening the dashboard. Other restaurants are listed alongside STRK. Open an authorized dashboard URL with Agent Chrome and use Actions. For a magic-link change also confirm the second tap of the same link is refused. "Use default" plus Save stores `''` (inherit). Capture the values first, restore them in the same session, and confirm with `preflight`. Only change a setting the user's task covers.

## 7. WhatsApp progress chat (ordelo-wa peer)

For changes to the Ordelo WhatsApp aggregator: the attributed storefront, the opt-in invitation, progress messages, chat questions, STOP and attributed Sales. The design is in [the plan README](../../../plans/ordelo-whatsapp-aggregator/README.md); operations in [docs/ordelo-wa-operations.md](../../../docs/ordelo-wa-operations.md).

**No gate (owner, 7 December 2026).** Progress, the ordinary-order opt-in and saved details are live for every eligible order as soon as the SQL and code are in place; the old `ORDELO_WA_*_MODE` rows are not read. So any web order placed on the test storefront can link a chat: keep to STRK `TEST3100` orders anyway, and send STOP in the chat at the end. To rehearse a stop, use the emergency revoke in [docs/ordelo-wa-operations.md §3](../../../docs/ordelo-wa-operations.md#3-stop-sends) (owner approval), never a config row.

**The chat.** Use only the confirmed `Ordelo Agg` customer chat for messages. Keep `ByteLoop Ai` read-only.

```zsh
ac wa read 'Ordelo Agg' --last 5 --json
ac wa send 'Ordelo Agg' 'Where is my order?'
ac wa wait 'Ordelo Agg' --after 'Where is my order?' --timeout 70 --evidence "$HOME/.chrome-agent/evidence/<run>.jsonl"
```

**Chat-started order** (proved 17 Dec 2026, [report](../../../docs/releases/verify-test-order-local-setup-2026-12-17-agent-delivery-code.md)):

1. `ac wa send 'Ordelo Agg' 'Hi, I want to order food in Orpington'`, then `ac wa wait ... --after '<that text>'`. The welcome carries an **Open menu** link button.
2. `ac wa tap 'Ordelo Agg' 'Open menu'` opens WhatsApp Web's "Open this link?" dialog (no new tab). `python $H wa-menu-link "$S/menu_url"` saves the private URL (`/town/orpington?via=wa&entry=…`) and cancels the dialog.
3. In the run tab (preview already set if the hold is on): `python $H goto "$TAB" @"$S/menu_url"`. The page posts the entry token (`/api/web/entry`, OA log `entry_status result=clear`).
4. Go to the restaurant **with attribution**: `python $H goto "$TAB" "$ORIGIN/town/orpington/strk?via=wa"`. It redirects to `?via=wa&basket=<32 hex>`, a separate WhatsApp basket. A plain `/town/orpington/strk` link (such as the preview's `next`) drops it: checkout then has no WhatsApp boxes and the entry stays unclaimed.
5. Build `TEST3100 × 2`, **Go to checkout**, and check `python $H checkboxes "$TAB"`: "Send order updates to the WhatsApp chat…" (on by default) and "Share my delivery code…" (off). Tick what the scenario needs (a CDP `click()` on the checkbox works). If the boxes are missing, a reused checkout session is the other cause: `python $H cookies "$TAB" --delete ordelo_co`, then reopen checkout from the `?via=wa` basket.
6. Review must read "WhatsApp updates: On · Delivery code sharing: On/Off". After **Simulate payment**, `ordelo_wa_subscription` for the order has `source=entry` and the chosen `share_delivery_code`; the receipt and "waiting" messages follow within about 10 s.

**Storefront-started order.** Use `?via=wa` if attribution is in scope. The tracking page's WhatsApp link contains a one-time invitation. Opening the link alone must leave `ordelo_wa_subscription` absent. Pipe the exact private text to `ac wa send 'Ordelo Agg' --invite-stdin`; keep it out of terminal output, logs and the report. Expect one updates-on reply. Replay only in a scenario expressly checking replay rejection.

**Progress.** Correlate each expected transition with `ordelo_wa_order_event`, the local sweep and peer logs, and observed chat messages. Allow about 70 s. Use `wa buttons` and `wa tap` for reply controls. For a status response that should quote a receipt, read both rows as JSON and compare the response's `quoted_id` with that receipt's `id` for this order. If the rendered page omits the quote ID, record the assertion as unverified.

**Delivery code.** With sharing on, the rider-found update carries the customer code, written by the agent (`update_customer`), and the agent repeats it when asked ("what's my delivery code?"). With sharing off, the agent says the code is on the order page. `python $H code-check "$O"` shows which recent chat messages carry the order's real code (booleans only) and how many checkpoint rows hold `Delivery code for <order>: <code>.`; search the joined 3100 and 3101 logs for `code is <code>` / `Delivery code for <order>` (expect 0). Never print the code: compare in a script.

**Stop.** Send `STOP` and verify that the confirmation appears while the subscription remains active. Tap the exact **Yes** reply and verify `stopped_at` and the final text. Only stop a subscription created for the run.

**Sales.** Attributed orders appear in `v_ordelo_wa_sales_daily` and are excluded from the restaurant's count and Gross in `v_admin_sales_daily`/`_monthly`, which keep `your_cut`. The views are service-role only, so an anon read must be denied. The sys-admin pages need a `/sysadmin` magic link from Telegram. Use the authorized URL and check the dashboard origin before opening it. If dashboard sign-in cannot be completed, check the data layer and record the missing rendered evidence. Unauthenticated `/api/sys-admin/...` and CSV requests must return 401.

## 8. Evidence and finish

```zsh
python $SK/db_evidence.py order $O
```

For each scenario record: order number, what the page and chat showed, the log line that proves local code ran, and the row. Label evidence **offline**, **isolated database** or **live local**, and name the code that handled Telegram taps.

### Scheduled work

For a cron-backed change, capture the target job's schedule and active flag in `cron.job` and correlate actual ticks in `cron.job_run_details` with the local hook and the durable result. A successful cron run or HTTP 200 shows one boundary completed. Use the background completion log and the affected row to check work was processed. Use `cron.job` for the actual cadence and check the job's SQL for its due condition.

- **Idle and due cases.** For a due-only job (invite alerts or price audit), prove quiet ticks with no work due and observe a due tick separately. An already-completed price audit proves the skip case. The customer outbox and web lifecycle jobs POST even when idle by design. A `web_page` outbox row may be `skipped` while the tracking page shows the event through polling.
- **Recovery.** Prove scheduled retry in isolated tests first. When the live plan calls for an approved outage, bound it to the target job and an agreed restoration time. Capture unchanged pending work during the pause, followed by the first restored tick, local sweep completion, final row state and subsequent quiet ticks. For invite claims, follow the [Telegram invite verification steps](../telegram-vertification-loop/SKILL.md#rider-invites-and-overwatch-alerts).

Limits of simulated payment:
- No PaymentIntent exists, so capture returns 500 and logs `Payment capture failed` (overwatch is alerted). This is expected. Any other `ERROR` or traceback is not.
- A decline showing “Payment released” proves simulated order and customer state. The test decline releases inline and creates no `web_payment_release` row. To claim scheduled release recovery, show a due queue row, a lifecycle tick that processes it, and the resulting row transition. Use isolated tests for the queued path and `ordelo-local-automatic-orders` for real Stripe sandbox evidence.
- Test orders appear in the STRK dashboard and the nightly price audit.

Before finishing, restore any grants you revoked, stop any `ordelo_wa_subscription` created for the run, and confirm no order from this run awaits a decision or has an inflight rider job (a successful collection ends at `pickup_confirmed` with `ready_at` set). Verify any temporary schedule, basket and setting changes were restored and report the final job state. Stop your watcher and close only the run’s storefront and tracking tabs with `ac web close "$TAB" --origin "$ORIGIN"`. Keep both Telegram tabs and WhatsApp Web open. Clear the storefront preview cookie and set the restaurant back to its earlier mode (`python -m ordelo_env apply --to closed STRK --yes`). A chat-started order's subscription stays open after delivery: stop it with `ordelo_wa_stop_order(order, reason)` (service role), never a delete helper. Write the report to `docs/releases/verify-test-order-local-setup-<date>.md`. Leave shared routing for the owner to restore unless they asked you to.

### Deployed-code gate (before routing goes back to prod)

Routing back to prod (`ordelo_env apply --to prod local_loop` / `ordelo_stack`) is safe only when each prod host runs code that matches what the other prod hosts send. Deploys are separate: the storefront auto-deploys from `dev`, the backend does not. This is a check for the agent, not a release gate: no switch depends on it, and going back to prod to end an outage never waits for it. Otherwise, before `--to prod` after a code change, and in the report, run the probe with one marker per new contract (a field, route or page text that only the new code has):

```zsh
python $SK/deploy_probe.py check \
  api:ordelo_api:OrderInput.contact \
  api:ordelo_api:ProfileRequest.scope \
  "web:restaurant_frontend:/checkout:Your contact details"
```

It reads `/openapi.json` (FastAPI: schema property or path) and the Next.js page plus its `/_next/static/chunks/*.js` (text), on the test and prod host of each `ordelo_env` service, and prints `present` / `missing` per host. Exit 0: deployed everywhere; 1: missing somewhere; 2: a host could not be probed (unknown, not deployed).

- A sender that is new on prod (prod storefront `present`) while its receiver is old (prod backend `missing`) breaks prod as soon as routing switches: request models use `extra="forbid"`, so the old backend refuses the new field (422 on every web order). Do not switch; tell the owner which service to deploy first, then probe again.
- Both `missing` on prod is safe only if the change is backward compatible both ways; say so in the report.
- The markers only prove those fields and texts, not the exact build. Pick markers that exist only in the new code, and record the probe output with its time.

## 9. Restaurant WhatsApp agent (ELAS)

For changes to the shared restaurant agent (`restaurant-agents`, `apps/elas`, also `apps/sfcs` and `apps/bnat`): address confirmation, order support, refunds, Failed Delivery. Design: restaurant-agents `plans/elas-move-and-delivery-support.md`.

**Where ELAS runs now (21 Dec 2026).** ELAS is deployed as the Fly app `elas-agent` (`https://elas-agent.fly.dev`); `elas_agent` and `elas_waba` `prod` point there (`config/environments.yaml`), and legacy `elai` (`elas-agg.ordelo.app`) is the rollback. `ordelo_env ... --to prod` therefore restores the Fly app, not legacy. A local run still needs the two routes on `test`, then back to `prod`. On a deployed ELAS, test with `TEST3100` orders after `python -m ordelo_env apply --to test ELAS`, and put it back to `live` only when the owner says so.

**What makes this run different**

- **ELAS has one WhatsApp number, the live one.** While its callback is on `test`, every customer who writes to Elai or Wings and Things (CHKS) reaches the laptop, and the local app uses the live threads. The owner picks a quiet time and approves the switch, the test mode and each thread close, for that run.
- **Port 3101 holds one app at a time.** `elas-agg-test.ordelo.app` and `rest-agent-test.ordelo.app` (peer and BNAT test host) both reach it. Before starting ELAS, `ordelo_wa_api`, `ordelo_agg_waba` and `bnat_agent` must be on `prod`; otherwise their traffic lands in the ELAS app. `/identity` tells which app answers; `/healthz` does not.
- **CHKS follows ELAS**: same number, app and URL row. Its orders keep the `CHKS-` prefix.
- **Not covered by an alias.** `elas_agent` (hooks from the backend to the app) and `elas_waba` (messages from Meta) are always named explicitly. Both directions must move, or half of each conversation goes to the other app.

**Start**

1. Record the baseline: `python -m ordelo_env status elas_agent elas_waba ordelo_wa_api ordelo_agg_waba bnat_agent ELAS CHKS`.
2. No ELAS or CHKS order may be in progress: no recent unpaid checkout, waiting takeaway or active delivery. `python $SK/elas_run.py open-work` lists the ones from the last 24 hours (order numbers and statuses only) and exits 1 if there are any; older open rows are abandoned and only counted.
3. `python -m ordelo_env apply --to test ELAS --yes`, then the same for `CHKS`. Real orders for both brands stop on every channel, web included, until the mode is restored. Customers can still chat.
4. Start the app and check it:

   ```zsh
   cd <restaurant-agents checkout or worktree with the code under test>; git rev-parse --short HEAD   # record it
   set -a; . ~/bloop/restaurant-agents/.env; set +a
   uv run --package elas-agent uvicorn elas_agent.main:app --host 127.0.0.1 --port 3101
   curl -s http://127.0.0.1:3101/identity; curl -s https://elas-agg-test.ordelo.app/identity   # both ELAS
   ```

5. Close the open ELAS threads: the new graph cannot safely load threads written by the legacy app. `python $SK/elas_run.py threads` prints the exact count and the thread IDs (phone numbers masked); the owner approves that count; `python $SK/elas_run.py close-threads --expect N` closes them and refuses if the count changed. Do it just before step 6 and list again right after: a message in between opens a new legacy thread.
6. `python -m ordelo_env plan --to test elas_agent elas_waba`, then `apply ... --yes`, and read back with `status`. Send one message in the chat and expect the 3101 log line; then prove a hook by the first order.

`scripts/run-agent.sh --app elas` runs the checkout it sits in, needs a `.env` there and uses `--reload`: a file saved during a turn restarts the app and drops the reply. The commands above avoid both.

**Drive it.** The chat is in WhatsApp Web (`ac wa ... 'CHAT'`; check the exact title first), kitchen and rider in Telegram as in sections 4 and 5. Basket: only `TEST3100`. Pay with `/paid3100` in the chat (it pays the sender's latest unpaid order, and only when that order belongs to the running app and holds `TEST3100`). Evidence per scenario: chat, `python $SK/db_evidence.py order $O`, and the thread (`scripts/thread_messages.py` in the database-operations skill). Keep phone numbers and codes out of reports.

| # | Do | Expect |
| --- | --- | --- |
| S1 | New customer: delivery, address form, back by the link | Chat opens with nothing prefilled; one fresh card that shows the building name |
| S2 | Type `ok` to the card | Not a confirmation; the model asks again |
| S3 | Type `yes` to the card | `confirm_delivery_address_reply`, outcome confirmed, menu offered |
| S4 | Tap Yes, change the address, then tap Yes and Update on the old card | Confirmation reset; the old card changes nothing; no menu until the new card is confirmed |
| S5 | Pay, rider accepts, customer sends floor and entry notes | `update_delivery_instructions` saved; the rider sees the note in Telegram |
| S6 | "I want a refund", then "any news on my refund?" | One `refund_request` case, one Overwatch alert; each reply says the customer service team has been notified and will be in touch; no refund or time promised |
| S6b | Refund mixed with another question; after a no-rider cancellation; after the order ended; an unknown order | One reply per turn; "notified" only when the case result supports it |
| S7 | Rider sends the bare restaurant code; on a second job `77`, later `44` | Verify tool runs at once; accepted |
| S8 | Rider types `Yes` to an unrelated question; then a real cancel request | No cancel prompt for the first; buttons for the second; unrelated text clears them |
| S9 | Operator records a Failed Delivery after pickup, with and without a Support Case | See below |
| S10 | Wings and Things selection; Elai dine-in | Unchanged; support tools accept the CHKS order |
| S11 | SFCS and BNAT smoke, one order each (S3 + S6) | Same behaviour. One app at a time on 3101, with that app's own routes; restore before the next |

**Failed Delivery (S9).** After pickup: `python -m ordelo_ops failed-delivery ORDER --dispatch-id N --operator NAME` previews, `--apply` records it. There is no on/off switch. Expect: dispatch, detail and summary `failed`; no inflight row or pending reminder; the rider thread closed; the customer released and told once; the order page says the delivery was not completed and never mentions a refund. In `delivery_failure`: `customer_released_at` and `rider_closed_at` set within about two minutes, both notices `sent`.

**Finish, on every exit including a failed run**

1. Finish or cancel each test order; list and close the threads the new app opened (same approval).
2. `python -m ordelo_env apply --to prod elas_agent elas_waba --yes`; restore ELAS and CHKS to their recorded modes.
3. `status` must equal the baseline. Send one message and confirm that the legacy app answers.
4. Stop the ELAS app. The peer's side (S6 and S9 wording on `ORDELO_WA`) needs its own short run on 3101 afterwards, with its two routes on `test` and then back.

## When something goes wrong

| Symptom | Action |
| --- | --- |
| Missing identity or duplicate Telegram account | Verify one signed-in tab per enrolled alias in Agent Chrome. Confirm the active bot and order before acting. |
| Unknown or ambiguous button | Re-read the bot with the order marker, check its exact label and select one matching card. |
| Tap or send returned an uncertain result | Check `t_inbox`, the order row and the live chat before retrying. Do not re-click blindly. |
| Checkout summary is unclear | Read the basket and checkout again. If review might have created a draft, find it before trying again. |
| Storefront shows **ORDERING PAUSED** / checkout refused (`storefront_on_hold`) | `WEB_HOLD` is on: set the preview cookie in the run tab (`live_helpers.py preview`). |
| Checkout has no WhatsApp boxes on a chat-started order | The tab lost `?via=wa&basket=`, or a reused `ordelo_co` session predates the entry. Reopen `/town/<town>/<rest>?via=wa`; delete `ordelo_co` if needed. Check `ordelo_wa_entry.claimed_at` after checkout. |
| `ac tg send`: "Telegram composer already contains a draft" | `live_helpers.py tg-draft` shows it (digits masked). A stray in the test rider/kitchen account can be cleared with `--clear`; record it. Ask first if it looks like the owner's text. |
| WhatsApp draft already exists | Leave the draft in place, verify the chat and ask the owner to clear it if appropriate. |
| Missing WhatsApp quote ID | Record the check as unverified and use the visible quote text for diagnosis. |
| Owner asks to switch routing back to prod | Run the deployed-code gate (section 8) first. Any prod `missing` for a contract the other prod hosts already use: stop and name the service to deploy. |
| `drift_check.py` fails locally | It needs `ORDELO_LIVE_DB_URI` and the `vector` extension in local Postgres. Compare live definitions in a rolled-back transaction and say so. |
