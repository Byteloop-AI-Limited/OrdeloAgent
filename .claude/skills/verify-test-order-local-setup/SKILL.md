---
name: verify-test-order-local-setup
description: Verify Ordelo changes end to end through the local Cloudflare test hosts. Covers Strikers TEST3100 checkout and simulated payment, Telegram Web kitchen and rider actions, the Ordelo WhatsApp progress chat (ordelo-wa peer) in WhatsApp Web, pg_cron hooks and Overwatch alerts. For Stripe sandbox, Swagger or WhatsApp-agent order creation use ordelo-local-automatic-orders.
---

# Verify a test order on the local setup

Run the real journey in the owner's Chrome, then prove each step three ways: what the customer or Telegram screen shows, the backend log, and a read-only database row. First proved on 25 November 2026 ([report](../../../docs/releases/verify-test-order-local-setup-2026-11-25.md)). The WhatsApp progress chat was added on 7 December 2026 ([report](../../../docs/releases/verify-test-order-local-setup-2026-12-07-ordelo-wa.md)).

## Facts to hold on to

- **One database: production Supabase.** Local services, deployed services and both bots share it. While the shared URLs point at the test hosts, real restaurants' triggers also run on the local code.
- **The owner switches routing, never the agent.** `ordelo_config.ORDELO_APP_URL` = `https://rider-agent-test.ordelo.app` (localhost:3100) and `RESTAURANT_MENU_APP_URL` = `https://restaurant-test.ordelo.app` (localhost:3000). Switch and restore SQL: [runbook](../../../docs/local-testing-runbook.md) sections 5 and 7.
- **The two URLs do not move the bot webhooks.** Check `getWebhookInfo`. The table says which code your evidence covers.
- **The owner runs both servers** (uvicorn and `next dev`). Never stop or restart them. They reload on save and serve live traffic, so keep every save importable and apply SQL before code that calls it.
- **Only STRK, only `TEST3100`.** That exact item selects test payment and limits rider offers to overwatch riders. STRK's city is `dummy`, so only the owner's riders match. Two items (£19.00) clear the minimum.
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

## Keep runs token-efficient (owner, 12 December 2026)

Every helper prints trimmed text from the accessibility tree. Screen recording is off, so no screenshots are taken or needed. Don't switch to Claude in Chrome (the Chrome MCP) for these steps: screenshots and full page text cost far more than a few filtered lines.

- **Prove outcomes from the database and logs first.** Use the browser only for the step that needs a real tap, a real WhatsApp message, or to check what a person actually sees. Then check the screen once, at the end of the scenario, not after every step.
  - Taps: `t_inbox` status for each callback.
  - Progress messages: `ordelo_wa_order_event` `outcome`.
  - Order state: `db_evidence.py order`.
  - Local code: the hook log line.
- **Never take a raw `agent-desktop snapshot` or `find` and filter it yourself.** It pulls in bookmarks, every tab and old chat history. Use these instead:
  - `co tg-buttons WIN BOT [--order O] [--match RE]` for a bot chat's buttons, one `ORDER | label` line each. Use `CO_TG_ACCOUNT=2` for the rider pane.
  - `co buttons WIN [--match RE]` for a single page's buttons and links.
  - `co tabs` for one line per tab, and `co tab-select WIN 'right view'` to bring a split-view pane or tab forward.
  - `co dump WIN --grep RE` only when you need page text.
- **Send WhatsApp messages in batches.** Use `wa say-many "Ordelo Agg" "msg 1" "msg 2" … --gap 30`. It waits `--gap` seconds for each reply and reads once at the end. `say` and `say-many` print only from the sent text onwards. Use `wa read --since "TEXT"` for the same on a read, and `--width N` to shorten lines.
- **Keep exactly one WhatsApp Web tab.** With two, `say` refuses because it can't tell which tab holds the session. Ask the owner to close the extra tab rather than working around it.
- **Cap anything else you print.** Use `| tail -N` or `| cut -c1-300`. Never paste whole dumps, snapshots or logs into the chat.

## 1. Preflight

```zsh
cd /Users/basavaraj/bloop/OrdeloAgent && source .venv/bin/activate && export PYTHONPATH="$PWD" && envLoad
SK=.claude/skills/verify-test-order-local-setup/scripts
python $SK/db_evidence.py preflight          # URLs, webhooks, STRK policy, pickup defaults, riders, open orders
agent-desktop permissions                    # accessibility must be granted; screen recording is not needed
```

- If accessibility is denied, ask the owner to run `agent-desktop permissions --guide`. Do not route around it.
- `ENABLE_SIMULATE_PAYMENT` must be `true`, and `ORDELO_APP_URL` must be the test host.
- Say whether the code under test is deployed (`git branch -r --contains <commit>`). A local pass is a rehearsal, not a production check.
- Confirm the running backend is this checkout: `lsof -a -p $(lsof -tiTCP:3100 -sTCP:LISTEN | head -1) -d cwd`, and that the code under test is in it.
- Write down the timeout minutes and action, and any setting you will change. Expected timings come from these values.

Use [Rex CLI for Ordelo verification](../rex-cli-verification/SKILL.md) to locate `uvicorn` (3100) and `next dev` (3000), capture compact log evidence, and set up a reusable approval tab if the owner chooses Rex. Check the running checkout and commit independently of the worktree holding the implementation and SQL files.

If SQL is absent from the running checkout, resolve the files from the intended worktree and show the path and commit before approval. Check live object definitions before deciding whether an earlier migration needs applying.

## 2. Open the windows

**Run Chrome in the background (owner, 8 December 2026).** Start Chrome with the flags that keep hidden windows rendering, so every step works while Chrome sits behind the owner's other apps. The owner has agreed to a restart for this; their tabs come back with `--restore-last-session`, but windows of other profiles do not reopen:

```zsh
osascript -e 'tell application "Google Chrome" to quit'          # wait until it has exited
open -na "Google Chrome" --args --profile-directory=Default --restore-last-session \
  --disable-backgrounding-occluded-windows --disable-renderer-backgrounding --disable-background-timer-throttling
```

`chrome_order.py` then skips its window focus (it checks the running Chrome for the flag), and `wa_chat.py say` sends without keystrokes. A step that loads a URL into an existing tab (`wa_chat.py say`, `wa-tab` hand-off, `tg-tab` re-point) raises Chrome for a moment, then puts the owner's previous app back in front. Without the flags the helpers still work, but bring Chrome forward.

Keep the owner's Telegram split-view layout intact. **Chrome profile: local testing can only be done in the owner's "10hith" profile** (display name "lOhith", directory `Default`; `chrome_order.py` passes `--profile-directory=Default`). It is the only profile logged in to the kitchen and rider Telegram accounts and the WhatsApp Web chat; the other profiles belong to other people. If the run window's profile is anything else, stop. **Reuse windows and open tabs (owner, 7 December 2026):** open one window for the run, then pass `--in WIN` to `open` and `order` so each page is a new tab in it. `page()` reads the active tab, so bring the tab you need to the front before acting:

**Reuse the owner's WhatsApp Web and Telegram Web tabs (owner, 8 December 2026).** Never open a new tab or window for WhatsApp Web or Telegram Web: a second WhatsApp Web tab takes over the owner's WhatsApp session, and extra Telegram tabs pile up. For WhatsApp and single-pane Telegram, bring the existing tab forward with `wa-tab` or `tg-tab`, then act on the window it prints. For Telegram split view, use the split window as described below:

```zsh
co() { python3 $SK/chrome_order.py "$@" }
WIN=$(co tg-tab OrdeloRestaurantBot | awk '{print $NF}')   # kitchen: the account-1 tab already on that bot
co tg-tab ByteloopRidersBot --account 2                     # rider lohithNwg (see below)
co wa-tab                                                   # the single WhatsApp Web tab
```

- `tg-tab BOT [--account N]` selects the Telegram tab already showing that bot for that account. If none shows it, it re-points one existing Telegram tab of that account to the bot chat. It refuses rather than open a tab when the account has no Telegram tab: ask the owner.
- In the owner's Telegram split view (two accounts side by side, including after Chrome restores the window), `chrome_order.py` matches panes to Telegram tabs by position. For Telegram chat commands, set `CO_TG_ACCOUNT=1` or `CO_TG_ACCOUNT=2` if both panes show the same bot. `tg-tab` cannot switch tabs inside a split view. To re-point a pane, click the bot's chat-list entry in the right pane, then run the chat command against that window.
- `wa-tab` selects the one WhatsApp Web tab. If a page opened `api.whatsapp.com/send` or `wa.me` in a tab (the order page's updates button, **Use my saved details**), it loads that prefilled message in the existing WhatsApp Web tab and closes the landing tab. Then send it with `wa_chat.py send-prefill`. Never press **Continue to WhatsApp Web**.
- Both switch tabs with an accessibility press, because an AppleScript tab change does not reach the accessibility tree that `page()` reads.
- Storefront and order pages may still open as new tabs with `--in WIN`; close them at the end.

The `/k/` URL without `?account=` is the first account (`lohith`: linked STRK admin). Check its rider status in `preflight` before a delivery run: if that rider is `inactive` (as on 7 December), open the rider bot as the second account, `https://web.telegram.org/k/?account=2#@ByteloopRidersBot` (`lohithNwg`), and accept only the offer sent to that rider. Never tap another rider's offer. Confirm recent STRK or ELAS cards are in the chat. The script refuses any chat other than these two bots. Never type in a person's chat.

### Overwatch alerts on WhatsApp Web

Overwatch alerts (ops alerts, invite-claim alerts, escalations, payment and capture warnings) go to the overwatch numbers on **WhatsApp**, not Telegram. The owner keeps `https://web.whatsapp.com/` logged in as an overwatch number, as a tab (tab title `WhatsApp`, often with an unread count) in the same Chrome window as the Telegram Web split view.

- **Only the `ByteLoop Ai` chat.** Ordelo's WhatsApp Business number shows as the contact `ByteLoop Ai`. Search for that exact name, open that chat, and read only its latest messages. Never scan the chat list, open another chat, or type, react or send anything in WhatsApp.
- **Use agent-desktop first, computer use as a fallback.** Chrome tabs appear as `radiobutton` elements: `agent-desktop find --app "Google Chrome" --role radiobutton`. WhatsApp Web runs in one tab only, so do not open a second WhatsApp window. Bring the existing tab to the front, read it, then select the tab that was active before.
- **Evidence.** Record the alert text with phone numbers masked, the time and the count (for example, one message per claim and none after a replay). Cross-check with the database row (for invite claims, `t_invites.rider_alert_result` and `rider_alert_accepted`) and the local send log. If the chat looks unchanged, bring Chrome and that tab to the front and refresh the accessibility snapshot before recording an absence. Record API acceptance and the arrival observed in the monitored chat separately.

Start the watcher in the background and keep its log:

```zsh
nohup python $SK/db_evidence.py watch 2400 > "$SCRATCH/watch.log" 2>&1 &
```

## 3. Place the order

```zsh
read O STORE < <(co order Collection --qty 2); echo $O $STORE      # or Delivery; STORE = its tracking window
```

Chrome windows in the same profile share the persisted STRK basket. Record any pre-existing contents before editing them. The helper opens the basket, requires `TEST3100` as the sole item, sets the quantity, and checks the exact item line on checkout before **Continue to review**, which can create an order. It then requires the test-order notice and **Simulate payment** before simulating. Delivery needs a saved postcode (BR6 6DN works) and fills house number `1`.

If a mixed basket blocks the run, leave it intact until you have the owner's approval to edit it. Restore its original lines and quantities at the end. Confirm the basket and checkout each show exactly the intended item and quantity if driving them manually.

Each call opens its own storefront window. `--review-only` stops before payment and prints `at-review WIN`. When checking idempotency, compare the database result of two review-only runs for the same checkout. Both should resolve to the same unpaid `food_order` row. After payment the same basket must create a new order.

After an ambiguous result, look the order up in the database before retrying. If an unintended unpaid draft exists, record its order number and payment state in the report and avoid paying it.

## 4. Act as the restaurant

```zsh
co tg-tab OrdeloRestaurantBot                             # before every kitchen step
co tg-tap $WIN OrdeloRestaurantBot $O 'Accept$'          # waits for the alert (about 5 s after payment)
co tg-read $WIN OrdeloRestaurantBot --tail 20
```

| To check | Do | Expect |
| --- | --- | --- |
| Pickup fallback | Accept, leave the time buttons | About 15 s + one 10 s sweep later: `auto_accept`, `after_order` = default minutes |
| Explicit pickup | Accept, **wait 5 s**, then `tg-tap ... '^11:00 AM$'` before 15 s have passed | `restaurant_accept` stays; the chosen time survives the sweep. The window is tight: read the time buttons in the same command sequence as the Accept, or the fallback wins (it did on 7 December). A revised time (`+10 min`) after the fallback is a valid way to test a pickup change |
| Decline | `'Decline$'` | `declined` / `restaurant_decline`; shared "couldn't accept" copy |
| Silence | Tap nothing; `watch-page $STORE 110` (repeat) | With the nine-offset STRK override applied: nine checkpoints seeded, observe Telegram cards where possible, then `auto_decline` after the two-minute threshold plus sweep jitter. `sent` means hook acceptance, not confirmed delivery. |
| Ready | `'Ready'` | `ready_at` set; the rider is told (delivery) |

`watch-page` prints the tracking page's wording as it changes. Keep one call under two minutes.

## 5. Act as the rider (delivery)

```zsh
co tg-tab ByteloopRidersBot --account 2                  # before every rider step
co tg-tap $WIN ByteloopRidersBot $O 'Accept$'
python $SK/db_evidence.py order $O                             # assigned
```

1. Wait for the job card and "Thank you for accepting".
2. Read the restaurant code from the kitchen receipt and the customer code from the tracking page.
3. `tg-say $WIN ByteloopRidersBot 'Picked up, restaurant code NN'` → dispatch `pickedup`, page "On its way".
4. `tg-say $WIN ByteloopRidersBot 'Delivered, customer code NN'` → `completed`, page "Delivered".

To check the no-rider path, tap nothing: STRK times out after `STRK_DELIVERY_TIMEOUT_TIME` minutes. Never leave an accepted job unfinished.

## 6. Change a setting on purpose

Use the dashboard, not SQL, so the change is audited. `tg-say ... "/manage"`, press `link "Manage Strikers Sports Bar"` (**real restaurants are listed next to it**), then `OPEN`, then Actions. For a magic-link change also confirm the second tap of the same link is refused. "Use default" plus Save stores `''` (inherit). Capture the values first, restore them in the same session, and confirm with `preflight`. Only change a setting the user's task covers.

## 7. WhatsApp progress chat (ordelo-wa peer)

For changes to the Ordelo WhatsApp aggregator: the attributed storefront, the opt-in invitation, progress messages, chat questions, STOP and attributed Sales. The design is in [the plan README](../../../plans/ordelo-whatsapp-aggregator/README.md); operations in [docs/ordelo-wa-operations.md](../../../docs/ordelo-wa-operations.md).

**No gate (owner, 7 December 2026).** Progress, the ordinary-order opt-in and saved details are live for every eligible order as soon as the SQL and code are in place; the old `ORDELO_WA_*_MODE` rows are not read. So any web order placed on the test storefront can link a chat: keep to STRK `TEST3100` orders anyway, and send STOP in the chat at the end. To rehearse a stop, use the emergency revoke in [docs/ordelo-wa-operations.md §3](../../../docs/ordelo-wa-operations.md#3-stop-sends) (owner approval), never a config row.

**The chat.** The owner's WhatsApp Web shows the Ordelo peer number under a contact name: `Ordelo Agg` since 8 December (`Lohith Natwest` on 7 December). Confirm the name with the owner, open that chat once by hand, and use only the helper:

```zsh
wa() { python3 $SK/wa_chat.py "$@" }
wa read "Ordelo Agg"                           # last messages, numbers and ORDELO-INV tokens masked
wa say  "Ordelo Agg" "Where is my order?" --wait 10
```

The helper finds the Chrome window with a WhatsApp tab, brings it forward, refuses to act unless the open chat is the named one, and reselects the owner's previous tab. `ByteLoop Ai` (alerts) is read-only. Rules:
- Type only what the scenario needs: a question, `STOP`, or a replay of the invitation. Never send to any other chat.
- `say` never types. WhatsApp's box ignores accessibility text entry, and real keystrokes needed Chrome in front and interleaved with other typing (7–8 December). Instead `say` loads `web.whatsapp.com/send?phone=<number>&text=<text>` in the existing WhatsApp Web tab, checks that the box belongs to the named chat and holds exactly the text, then presses Send through accessibility. Each message costs a WhatsApp Web reload (about 10 s). The number defaults to the local peer's `/web-chat`; pass `--phone` for another chat. If the number opens a differently named chat, or the box holds other text, nothing is sent.

**The ADR-0029 chat (graph agent, live 7 December 2026).** Every message, STOP included, runs the peer's LangGraph conversation on the chat thread (`ORDELO_WA-<uuid>` in `thread`). A first message gets one welcome: "Hi, <WhatsApp name>! Welcome to Ordelo…", the answer to any question in it, and an **Open menu** URL button (the link carries a fresh `entry` token registered for the chat destination). Later answers come as buttons, lists or Yes/No cards; no welcome is sent while the model is down. `wa read` shows button titles as text; tap a button (Open menu, a reply option, Yes/No) with agent-desktop: snapshot the window, find the button by its name inside the last message and `click` its ref. WhatsApp may show an **Open this link?** dialog. Check the host and select **Yes, open** for the test storefront.

**Chat-started orders (7 December 2026): no Send needed.** Ask in the chat ("order"), open the reply's **Open menu** link in the run window first (its script stores the entry cookie), then `co order … --via-wa --in WIN`: checkout shows "Send order updates to the WhatsApp chat this link came from" (ticked), and the order is subscribed with no Send. Expect the first chat message after payment. The Send journey below still applies to ordinary orders and to links opened without the entry.

**Journey.**
1. `co order Collection --qty 2 --via-wa` (or Delivery). Check `ordelo_wa_order` has a credit row for the order and the basket started fresh.
2. On the tracking page, the WhatsApp updates button opens `wa.me` in a new tab; run `co wa-tab`, which moves the prefilled `ORDELO-INV-…` message into the existing WhatsApp Web tab and closes the `wa.me` tab. **Opening the link must not bind the order:** check `ordelo_wa_subscription` has no row. Then `wa send-invite "Ordelo Agg"` presses Send once (it refuses unless the box holds an invitation). Expect one reply: updates on, with the current status and pickup estimate. Never print or record the token.
3. Drive the kitchen and rider as in sections 4 and 5. For each transition expect one message, in order: rider assigned (with pickup estimate), a fresh rider-assigned message after a revised pickup, ready (collection), on its way, delivered. Correlate each with an `ordelo_wa_order_event` row (`accepted`), the backend `sweep[ordelo_wa_progress]` log (once a minute) and the peer's `/order-event-wake` log in Rex. Check that the destination’s active thread checkpoint records the order, `version` rises per order and `update_due` matches what arrived. Each claim can start a new thread after an idle close. An older pending ticket is `superseded`. Allow up to about 70 s per message.
4. Ask a question about this order (expect progress text only, no codes or address) and about another order number (expect a refusal).
5. Send `STOP`: expect a Yes/No card ("Do you want to stop Ordelo order updates and marketing messages?") and nothing changes yet (`stopped_at` still NULL; updates continue with a reminder line). Tap **Yes** on that card with agent-desktop: expect "Done. You won't get Ordelo marketing messages or order updates from this chat.", `stopped_at` set and no further message. Tapping No keeps updates on. Replay the invitation text: refused.

**Sales.** Attributed orders appear in `v_ordelo_wa_sales_daily` and are excluded from the restaurant's count and Gross in `v_admin_sales_daily`/`_monthly`, which keep `your_cut`. The views are service-role only, so an anon read must be denied. The sys-admin pages need a `/sysadmin` magic link from Telegram. Its URL button would not open under agent-desktop on 7 December (the press is ignored and screen recording is off), so either ask the owner to sign in, or check the data layer with the frontend's server key and record that the rendered page was not checked. Unauthenticated `/api/sys-admin/...` and CSV requests must return 401.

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

Before finishing, restore any grants you revoked, send STOP so no `ordelo_wa_subscription` from the run is still active, and confirm no order from this run awaits a decision or has an inflight rider job (a successful collection ends at `pickup_confirmed` with `ready_at` set). Verify any temporary schedule, basket and setting changes were restored and report the final job state. Stop your watcher, close your windows with `co close WIN`, and reselect the owner's previous Chrome tab if you switched to WhatsApp. Write the report to `docs/releases/verify-test-order-local-setup-<date>.md`. Leave shared routing for the owner to restore.

## When something goes wrong

| Symptom | Cause and action |
| --- | --- |
| `expected one page, found 0` | The window is behind another and stopped rendering. The script focuses it; run the command again. |
| `expected one page, found 2` | A single-page command saw the split view. For Telegram use the bot chat command on the split window; click the chat-list entry in the right pane if needed. Set `CO_TG_ACCOUNT=1` or `2` if both panes show the same bot. |
| Chat list row does nothing | Telegram Web listens for mouse-down there. In split view, click the row in the right pane rather than using an accessibility press. Outside split view, open the chat by URL (section 2). |
| Second tap has no effect | Telegram Web drops a tap made within about 2 s of the previous one. Check `t_inbox` for the callback, wait 5 s, tap again. Accept, Decline and pickup are first-choice-wins in SQL. |
| Countdown missing from a tree | `--compact` snapshots drop it. The script does not use it. |
| `AMBIGUOUS` or `STALE_REF` | Take a fresh read. Do not repeat the old ref. |
| `retry: unsafe` on a click | Normal for a press. Confirm by reading the page or row, never by pressing again blindly. |
| `checkout must show only TEST3100 × 2` but the page looks right | The quantity, `×` and name can be separate text nodes; the helper accepts both. If it still stops, read `dump WIN`, then finish with `co resume WIN` rather than placing a new order. |
| `wa say` reports the text is not in the box | WhatsApp Web did not finish loading the send URL in 45 s, or the number opened another chat. Nothing was sent; `wa read` to confirm, then try once more. |
| The WhatsApp box holds stray text | Left over from an older keystroke run or typed by the owner. `say` refuses to send over it; ask the owner to clear the box. |
| A WhatsApp link opened `api.whatsapp.com` or `wa.me` | Run `co wa-tab`: it loads the message in the existing WhatsApp Web tab and closes the landing tab. The page that opened it (order page, checkout) is still in its own tab. Keep exactly one WhatsApp Web tab. |
| Telegram URL button (e.g. the sys-admin link) does nothing | Telegram Web wraps the link; accessibility presses are dropped. Ask the owner to open it. |
| `drift_check.py` fails locally | It needs `ORDELO_LIVE_DB_URI` and the `vector` extension in the local Postgres. Compare the live definitions in a rolled-back transaction instead and say so. |
