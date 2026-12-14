# Updating the verification loop: a separate agent-Chrome skill

Status (13 December 2026). Agent Chrome is installed and the dedicated profile is running. WhatsApp and both Telegram accounts are signed in, with one Telegram tab per account. Live reads work for both bots. Agent Chrome is the verification loop’s default. The delivery rehearsal reached Delivered on a hidden tracking tab. WhatsApp send and quote-ID verification are pending while the local peer is on hold.

Owner decisions (13 December 2026):

- **A new skill, agent-chrome.** It works in tandem with the verification loop: agent-chrome drives the browser, and the verification loop runs the Ordelo scenario and calls agent-chrome for every browser step.
- **Both Telegram accounts.** The agent Chrome holds both the kitchen (restaurant admin) account and the rider account in Telegram Web, plus WhatsApp Web.
- **agent-desktop is not ours.** It is a third-party skill, kept up to date by its maintainers. We never edit it, and agent-chrome does not depend on it.

## Problem

The verify-test-order-local-setup skill drives WhatsApp Web and Telegram Web through the agent-desktop accessibility tree. Its helpers are `chrome_order.py` and `wa_chat.py`.

This works, but it has four problems:

- **Cost.** Every read is a snapshot of the whole window, which spends a lot of tokens. The token-efficiency changes of 12 December help: `tg-buttons`, `buttons`, `tabs`, `tab-select`, `say-many` and `read --since`. They are still a layer over the accessibility tree.
- **Fragility.** Split view, a second WhatsApp Web tab, or a focus change breaks the helpers. One case is the `tg-tab` failure.
- **Blind spots.** The accessibility tree does not show quoted-message ids, message timestamps or button callback data. So "did the reply quote the right receipt?" (the phase 0 bug B5) can only be checked by eye.
- **The owner's own browser.** Tests run in the owner's Default profile ("10hith"). Since Chrome 136, Chrome ignores `--remote-debugging-port` on the default data folder. The agentBrowser profile is "Profile 10" in that same folder, so the same limit applies.

## Decision: make it its own skill

Browser driving is a different job from order verification, so it becomes a separate, user-level skill. It is not part of the verification loop.

| | **agent-chrome** (new, user-level) | **verify-test-order-local-setup** (existing, project) |
|---|---|---|
| Job | Launch and drive the agent's Chrome: WhatsApp Web, Telegram Web, watch mode | Run an Ordelo scenario: TEST3100 order, kitchen and rider taps, database evidence |
| Knows about | Chrome DevTools Protocol, WhatsApp and Telegram page structure | STRK, the bots, order numbers, SQL evidence, pg_cron |
| Lives in | `~/.claude/skills/agent-chrome/` | `.claude/skills/verify-test-order-local-setup/` |
| Reused by | Any project that needs WhatsApp or Telegram on the web, such as rider surveys, restaurant onboarding or other agents | Ordelo only |

Why separate:

- **Reuse.** The same WhatsApp and Telegram driving is useful outside OrdeloAgent: in restaurant-agents, for survey checks and for demos.
- **Fixed separately.** When WhatsApp Web changes its page, only one skill needs fixing. The Ordelo scenarios stay as they are.
- **Smaller context.** The verification skill becomes shorter. It names the commands to call; it doesn't teach browser mechanics.

**Relation to agent-desktop.** agent-chrome sits next to agent-desktop, not on top of it. CDP talks to the page directly, so it does not need the accessibility tree. agent-desktop is a third-party skill that its maintainers update, so we never edit it, and agent-chrome never imports or calls it. It stays available for native Mac apps. The verification loop may use it only as the fallback when the agent Chrome is not running.

### Working in tandem

```
verify-test-order-local-setup (Ordelo scenario: order, kitchen, rider, WhatsApp, database evidence)
        |  calls
        v
agent-chrome cdp.py (WhatsApp Web + Telegram Web, kitchen and rider accounts, watch mode)
        |  CDP on localhost:9222
        v
agent Chrome (~/.chrome-agent)
```

The agreement between the two skills:

- **The verification loop never touches the page directly.** Every browser step is an agent-chrome command.
- **agent-chrome never knows about orders.** It only knows about chats, bots, messages and buttons. Order numbers are passed in as plain text, such as `--order STRK-XXXX-NN`.
- **The verification loop names the accounts.** It says which account each step uses: `--as kitchen` or `--as rider`. agent-chrome maps the name to the right Telegram tab or account.
- **The account map is local configuration**, not part of the skill: `~/.chrome-agent/accounts.json` maps `kitchen`, `rider` and `whatsapp` to their tabs. Ordelo bot names live in the verification skill, not in agent-chrome.

## The agent Chrome

This is a separate Chrome instance with its own data folder. Because it is not the default folder, remote debugging works.

```bash
open -na "Google Chrome" --args --user-data-dir="$HOME/.chrome-agent" \
  --remote-debugging-port=9222 --no-first-run --no-default-browser-check \
  --disable-backgrounding-occluded-windows --disable-renderer-backgrounding \
  --disable-background-timer-throttling
```

The owner sets it up once:

1. Log in to WhatsApp Web (scan the QR code). In Telegram Web, log in to both the kitchen account and the rider account.
2. Give it a distinct theme colour so it is easy to tell apart.
3. Keep it on a second display or its own Space.

**Visibility.** It is an ordinary window, so the owner can watch every action as it happens. While a run is going, the owner watches but does not type or click in it.

**WhatsApp sessions.** WhatsApp Web here is its own linked device and does not log out the owner's other sessions. Don't open the same account in two tabs of this Chrome, because WhatsApp then shows "Use here" and one tab stops working.

## Skill contents (agent-chrome)

```
~/.claude/skills/agent-chrome/
  SKILL.md          when to use, launch, one-off setup, safety rules, command reference
  scripts/cdp.py    a single command-line tool; no dependencies beyond websockets (or the standard library)
  references/
    whatsapp.md     page selectors and how to read quoted messages, kept apart so they are easy to update
    telegram.md     the same for Telegram Web (K version)
```

### Commands (`cdp.py`)

Every command prints compact text or JSON lines, never a whole page.

| Command | What it does |
|---|---|
| `status` | Is port 9222 up? Lists the tabs: WhatsApp Web, Telegram Web and the others. |
| `launch` | Starts the agent Chrome with the flags above if it isn't already running. |
| `wa read CHAT [--since TEXT] [--last N] [--json]` | Reads messages with sender, time, text, quoted text and quoted id. |
| `wa send CHAT TEXT... [--gap S]` | Sends one or more messages without reloading the page, then returns what was sent. |
| `wa wait CHAT [--after TEXT] [--timeout S]` | Waits for the next incoming message and prints only that message. |
| `wa buttons CHAT` / `wa tap CHAT LABEL` | Lists the reply and list buttons on the last message, or taps one. |
| `tg accounts` | Lists the logged-in Telegram accounts and which tab or slot each one is in. |
| `tg read BOT --as ACCOUNT [--last N]` | Reads recent bot messages as `kitchen` or `rider`. |
| `tg buttons BOT --as ACCOUNT [--order O] [--match RE]` | Prints inline buttons as `ORDER \| label`. |
| `tg tap BOT LABEL --as ACCOUNT [--order O]` | Taps an inline button on the message for that order. |
| `tg wait BOT --as ACCOUNT [--order O] [--timeout S]` | Waits for a new or edited bot message. |
| `log [--follow]` | Shows the action log. |

### Watch mode

Watch mode is on by default and costs no tokens.

- **Highlight before acting.** The element about to be clicked or typed into gets an outline for about one second first.
- **Action log.** One line per action is written to `~/.chrome-agent/actions.log`, for example `12:04:31 WA send "Where's my order?"`. The owner can run `tail -f` on it.
- **`--slow`.** Adds a pause between steps, for live demos.
- **`--record FILE`.** Saves a screencast of a scenario to disk for the run report. Nobody looks at it unless asked.
- **`chrome://inspect`.** From the owner's normal Chrome, Configure → `localhost:9222` shows the agent's tabs and opens DevTools on them.

### Safety rules (written into SKILL.md)

- **Read-only chats.** A chat on the deny-list can be read but never sent to. The ByteLoop Ai chat is the first entry, and the list is configurable.
- **One account per tab.** Each account is open in only one tab, and the skill refuses to act if it finds two.
- **Check the account before tapping.** Before every Telegram action, agent-chrome checks that the active account is the one named by `--as`. A kitchen tap must never land on the rider account, or the other way round.
- **Port 9222 stays local.** Never expose it, because anyone who can reach it controls the logged-in sessions.
- **No other sites.** The skill does not navigate the agent Chrome to anything other than WhatsApp Web and Telegram Web, unless asked.

## Changes to verify-test-order-local-setup

1. **Preflight** runs `agent-chrome status`. If the agent Chrome is up, the run uses it. If not, the run falls back to the existing agent-desktop helpers and says so.
2. **"Open the windows"** becomes "Check the agent Chrome tabs".
3. **Restaurant and rider steps** call `tg buttons` and `tg tap` with `--as kitchen` or `--as rider`, instead of `chrome_order.py tg-buttons` and clicking through agent-desktop.
4. **WhatsApp progress chat** calls `wa send`, `wa wait` and `wa read --json`. The B5 receipt-quote check becomes a comparison of `quoted_id`, not a look at the screen.
5. **"Keep runs token-efficient"** keeps its rules (database and log evidence first, capped output) and points to agent-chrome for the browser rules.
6. **`chrome_order.py` and `wa_chat.py`** (our scripts, which call the agent-desktop CLI) stay as the fallback for one release. After that, they shrink to thin wrappers or are removed. The agent-desktop skill itself is never changed.

Two memories change with this:

- `chrome-profile-l0hith`: local testing moves from the 10hith profile to the agent Chrome (`~/.chrome-agent`), keeping 10hith as the fallback.
- `chrome-tabs-not-windows`: tabs are reused in the agent Chrome.

## Build order

1. The owner launches the agent Chrome and logs in once.
2. **`cdp.py` basics:** `status`, `launch`, `wa read`, `wa send`, `wa wait`, plus the action log and highlighting. Check them against the owner's test chat.
3. **Telegram commands:** `tg accounts`, then `tg read`, `tg buttons`, `tg tap` and `tg wait` with `--as`. First find out how the agent Chrome holds the two accounts: two tabs, or Telegram Web's own account switcher in one tab. Then write `accounts.json` to match. Check the commands against a TEST3100 order's kitchen and rider buttons.
4. **SKILL.md and references** for agent-chrome.
5. **Edit verify-test-order-local-setup** as listed above, and update the two memories.
6. **One full end-to-end run.** Compare the tokens used with the last phase run done through agent-desktop, and record the result here.
7. **Later:** `--record` and `--slow`.

## Cutover evidence

The local rehearsal covered the STRK storefront, simulated payment, kitchen acceptance, rider assignment, pickup and delivery. Agent Chrome keeps run tabs in the background and does not activate Chrome during normal commands. The first kitchen tap failed and the order auto-declined. The second order, `STRK-RZRT-21`, completed with no inflight job left. See the [run report](../docs/releases/verify-test-order-local-setup-2026-12-13.md) for the observed background behaviour and verification limits.

## Checkout output benchmark

On 13 December 2026, three live reads sampled the STRK menu, a basket of two TEST3100 items for collection, and checkout before **Continue to review**. A temporary browser context isolated the basket. No order was created and the context was disposed after measurement.

| Page state | Unfiltered limit | Unfiltered output tokens | Filtered output tokens | Reduction |
| --- | ---: | ---: | ---: | ---: |
| Menu | 94 | 3,070 | 96 | 96.9% |
| Basket | 135 | 3,639 | 94 | 97.4% |
| Checkout | 35 | 380 | 55 | 85.5% |
| **Total** | | **7,089** | **245** | **96.5%** |

The benchmark paired the old and new CLI on the same tab and page state. The old read started at the default limit of 35 per section. The menu and basket needed higher limits to expose **Add TEST3100** or **Go to checkout**, so those samples used the smallest limit of at least 35 that preserved the evidence. Each pair retained the required controls and the safety checks for all basket removals and checkout item lines. The updated CLI produced byte-for-byte equivalent unfiltered output in all three comparisons.

Counts are for raw JSON stdout encoded with `o200k_base` and exclude command text and tool overhead. The payload fell from 23,960 to 815 bytes. Equivalent shell-side projection of the old outputs also measured 245 tokens with the same JSON formatting. The new flags filter before the browser returns data to the CLI, so the model gets that compact output directly and late matches survive the limit. This benchmark compares output from Agent Chrome before and after filtering. The earlier Agent Desktop run has no equivalent token baseline.

The [checkout steps](../.claude/skills/verify-test-order-local-setup/SKILL.md#3-place-the-order) show the menu filter and give the basket and checkout patterns.

## Change-only wait benchmark

On 13 December 2026, a temporary isolated browser context replayed a tracking status through Preparing your order, Rider assigned, On its way and Delivered at 2-second intervals. The old workflow polled a scoped `web read --text-only` once a second until `Delivered`. The new workflow ran one `web wait --until '^Delivered$' --evidence FILE`.

| Workflow | Calls | Output tokens |
| --- | ---: | ---: |
| Scoped polling (old CLI) | 7 | 215 |
| `web wait` | 1 | 14 |
| **Reduction** | | **93.5%** |

The wait returned `{"from":["Preparing your order"],"to":["Delivered"]}`. The evidence file held five rows (start, three observed states, match) at mode 0600, and a timeout wrote a `wait_failed` row and exited 1 with no stdout. `--after TEXT` also caught a change that had already happened. Counts are raw stdout under `o200k_base`, excluding command text. The replay used a synthetic page, not the live tracking page, and the polling baseline is already the filtered read, so the saving against unfiltered polling is larger. `wa wait` and `tg wait` gained `--after-id` and `--evidence` but were not measured live.

## Settled points

- **Name:** agent-chrome.
- **Accounts:** the agent Chrome holds the kitchen account, the rider account and WhatsApp Web.
- **agent-desktop:** a third-party skill. We never edit it. The verification loop keeps it only as the fallback when the agent Chrome is down.
