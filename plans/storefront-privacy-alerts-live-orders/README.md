# Plan: storefront customer privacy, web reminder schedule, live-order pulse

Status: **implemented, applied live and verified on the local stack** 11 December 2026 (see STATUS.md). Left: commit, deploy before restoring production routing, and the owner decisions in STATUS.md. Agreed with the owner in a grilling session.
Sub-agent model changed by the owner on 11 December 2026: `openai-codex/gpt-6.1-terra:high` (replaces Sonnet medium).

| # | Requirement | Repo | Code map |
|---|---|---|---|
| 1 | Restaurants see customer details only for direct-storefront orders | OrdeloAgent (+ one view read by restaurant-frontend) | [1-customer-disclosure-codemap.md](1-customer-disclosure-codemap.md) |
| 2 | New Telegram reminder schedule for the web storefronts CRDO, CRMS, STRK | OrdeloAgent (config + docs/tests) | [2-alert-schedule-codemap.md](2-alert-schedule-codemap.md) |
| 3 | Green pulsing border on live orders in `/rest-admin/orders` | restaurant-frontend | [3-live-order-pulse-codemap.md](3-live-order-pulse-codemap.md) |

Build **one requirement at a time, in this order (1, 2, 3)**. Each requirement passes its whole verification loop
before the next one starts. Requirements 1 and 2 both edit `docs/telegram-layer.md`, so running them one after the
other avoids that conflict.

---

## 1. Decisions (authoritative)

### Requirement 1: customer details ([ADR 0022](../../docs/adr/0022-the-storefront-decides-who-sees-customer-details.md))

- **`food_order.storefront` decides, never `origin_channel`.** `direct` means the restaurant owns the customer (its own
  WhatsApp agent: SFCS, BNAT, ELAI, ...). Anything else (`ordelo`, NULL, missing order) means Ordelo owns the customer.
  The glossary entries are **Storefront** and **Customer ownership** in [GLOSSARY.md](../../GLOSSARY.md).
- Ordelo-owned orders, on **every restaurant-facing surface** (WhatsApp and Telegram kitchen receipts and their
  callback payloads, the `/manage` dashboard, printed receipts and fallback PDFs):
  - no phone number and no street address;
  - customer line `🏠 Customer: <W-id or name> · <outward postcode>`, for example `🏠 Customer: W7K2ABCDEFGH · BR6`.
    A phone-like identifier is never shown; the line then carries only the postcode. Collection shows the ID only,
    with no postcode;
  - delivery adds `🛵 Delivered by Ordelo rider`;
  - notes show **only the customer's kitchen note**, from the new column `food_order.kitchen_note`. Delivery
    instructions and the pin note are withheld. **Correction (11 Dec 2026):** riders did not get them (nothing on the
    rider side read `food_order.notes`); they now appear on the rider job card (`job_card.rider_note`). An overnight
    stopgap that kept them on Ordelo delivery receipts was ended at 08:45; see STATUS.md;
  - a collection is handed over against the **order number** only. The collection code stays an internal number.
- Direct-storefront orders are unchanged, byte for byte.
- Enforced where data leaves the database: the SQL helper `restaurant_customer_disclosure(order_number)` is used by
  `t_receipt_snapshot` and `v_admin_orders`, and Python calls it through one wrapper.
- Out of scope: messages already sent, scrubbing free text, and the phone digits inside order references.

### Requirement 2: reminder schedule

- Set `CRDO_`, `CRMS_` and `STRK_TGRAM_ORDER_ALERT_OFFSETS_SECS` to `0,10,25,40,60,80,95,105,115`. These are the owner's
  gaps `[0,10,15,15,20,20,15,10,10,5]` as cumulative seconds, with the 120 s reminder dropped because the order is
  auto-declined at 2 minutes.
- Unchanged: the global default `0,15,30,45`; BNAT (auto-accept); the restaurant-WhatsApp restaurants and their
  30-second waits; the 2-minute `decline` timeout for CRDO, CRMS and STRK.
- Telegram only. A STRK admin who is on WhatsApp only still gets a single prompt.

### Requirement 3: live-order pulse ([GLOSSARY.md](../../GLOSSARY.md), **Live order**)

- A card is live when its status is in {`restaurant_unconfirmed`, `unassigned`, `assigned`, `pickup_confirmed`} **and**
  its London day (`pickup_time ?? created_at`, the same field the view filters by) is today. Live cards get a green
  pulsing border. `timedout`, `declined`, `completed` and unknown statuses get no pulse.
- With reduced motion, the border is steady green with no animation. The status badge text is unchanged.
- Every 30-second poll also refreshes loaded live cards beyond page 1, so an order that ends stops pulsing within
  about 30 s.

### Decisions the conductor inferred, for the owner to confirm (none blocks building)

1. The WhatsApp kitchen receipt's live-location URL is dropped for Ordelo orders, since it pinpoints the customer.
2. If the disclosure lookup fails, the Python wrapper fails closed. That **also** hides details on a direct order
   until the lookup works again.
3. The 9th reminder at 115 s is best-effort: it races the 10-second timeout sweep.
4. Ordelo orders placed before `kitchen_note` exists (that column is NULL) show the kitchen **no note**. The combined
   notes are not parsed.
5. A collection's customer line has no postcode. Its postcode is only where the customer searched.

---

## 2. Production-safety rules (hard rules for the conductor and every worker)

The local stack serves **real traffic**. Preflight on 10 December 2026 (read-only) showed:

```
ORDELO_APP_URL          = https://rider-agent-test.ordelo.app   (local uvicorn :3100, cwd /Users/basavaraj/bloop/OrdeloAgent)
RESTAURANT_MENU_APP_URL = https://restaurant-test.ordelo.app    (local next dev :3000, cwd /Users/basavaraj/bloop/restaurant-frontend)
ORDELO_WA_APP_URL       = https://rest-agent-test.ordelo.app    (local peer :3101, cwd /Users/basavaraj/bloop/restaurant-agents)
ENABLE_SIMULATE_PAYMENT = true
Telegram webhooks       rest-admin and rider -> https://rider-agent-test.ordelo.app/telegram/... (pending 0)
STRK                    city=dummy, auto_accept=false, timeout 2 min, decline; pickup defaults 30/30
Overwatch riders        Rahul, lohithNwg (town dummy); no open orders
```

The production storefront reads `ORDELO_APP_URL` from the database (`restaurant-frontend/lib/config.ts`). So **real
CRDO and CRMS customers' checkouts and triggers currently run on the local hot-reloading uvicorn**, and the database
is production.

1. **Workers never edit the running checkouts.** Each requirement gets its own git worktree
   (`git worktree add ../OrdeloAgent-wt-r1 -b feat/storefront-privacy` from the current HEAD;
   `../restaurant-frontend-wt-r3` for requirement 3). Offline and isolated-SQL tests run there.
2. The conductor **lands** a verified change into the running checkout in dependency order, during a **quiet
   window**: no pending CRDO, CRMS or STRK orders (`db_evidence.py preflight`, "open orders" empty). SQL goes first,
   and every landed file set must be importable. A plain `git diff` would drop new files such as
   `customer_disclosure.py`, and uvicorn would then fail on reload. So land a staged, path-scoped patch, which stages
   only in the worktree's index and makes no commit:
   ```sh
   git -C "$WT" add -A
   git -C "$WT" diff --cached --binary HEAD -- <stage paths> > "$RUN/land-<stage>.patch"
   git apply --check "$RUN/land-<stage>.patch" && git apply "$RUN/land-<stage>.patch"
   ```
   The stage paths are listed in §4.1 (requirement 1), §4.2 and §4.3.
3. Leave the owner's uncommitted files on `feat/10thDec-golivePrep` alone (`notebooks/db_queries/CommonQueries.sql`,
   `notebooks/telegram/tgram_setup_bot.py`, `notebooks/toDo.md`).
4. **The owner has authorised the conductor to apply the live SQL** in this plan. Workers never touch the database.
   Before every write, print the before state. Never run a `DELETE`.
5. No commits, pushes or deploys unless the owner asks. Never stop or restart the owner's servers, and never switch
   shared routing.
6. **`kitchen_note` ordering (requirement 1).** Code that writes `kitchen_note` must be live before the
   snapshot/view SQL that reads it: stage A before stage B in §4.1. **Release gate:** the deployed backend must
   contain requirement 1's code before the owner restores `ORDELO_APP_URL` to production. Otherwise real Ordelo
   orders reach the kitchen with no notes, allergy notes included.

---

## 3. Conductor and sub-agents (pi-rex)

The conductor is the Claude Code session running this plan. It loads the `pi-rex` skill and delegates each work
package to a Pi worker running **GPT 6.1 Terra at high thinking** (owner change, 11 December 2026). It then reviews, integrates, applies SQL,
lands the changes and runs the live verification itself.

- Model: `openai-codex/gpt-6.1-terra:high`. Smoke-tested 11 December 2026: `pi --model openai-codex/gpt-6.1-terra:high --no-session --no-tools --print "Reply with exactly: ok"` printed `ok`.
- Tools: `--tools +codemode` (adds to the configured tools).
- Rex is not on PATH: `REX="/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"`.
  - Load its command reference with `"$REX" __internal skill`.
  - Inside a Rex pane, `"$REX" whoami --json` gives the session and block; use that block as `$ANCHOR`.
  - Outside Rex (`$REX_BLOCK` empty), ask the owner which Rex session to use, or run the workers headless (below).
- `PIREX` is the pi-rex skill's base directory, shown when the skill loads (currently
  `~/.claude/plugins/cache/10hith-skills/pi-rex/<hash>/skills/pi-rex`).
- `RUN` is a scratch directory outside the repos for prompts, logs and reports, e.g. `$TMPDIR/storefront-plan-runs/<req>`.

Launching one worker in a pane:

```sh
"$REX" split -b "$ANCHOR" --split=right --focus=false --keep-open --json \
  --cwd "$WT" --label "$TASK" -- \
  sh "$PIREX/scripts/run_worker.sh" "$TASK" "$RUN/$TASK" -- \
  pi --model openai-codex/gpt-6.1-terra:high --tools +codemode --session-id "$TASK" \
     --print -- "$(cat "$RUN/$TASK/prompt.md")"
```

- Headless fallback: the same `sh "$PIREX/scripts/run_worker.sh" ...` command, run in the background with `nohup`.
- Wait on `$RUN/$TASK/exit` (`rex wait --for 15m <block>` in Rex). The report is `$RUN/$TASK/stdout.txt`.
- Launch the packages of one requirement in parallel when their dependencies allow. File ownership never overlaps.

**Worker prompt template** (`$RUN/$TASK/prompt.md`):

```
You are implementing work package <ID> of plans/storefront-privacy-alerts-live-orders in the git worktree <WT>.
Read README.md §1-2 and the code-map sections <sections> first. Apply the listed patches with
`git apply --recount <patch>`; place by hand the ones marked "place by hand", following the code map.
You own ONLY these files: <files>. Do not edit anything else, do not touch the database, servers, git history or
routing, and do not delegate. Follow CLAUDE.md (asyncio.to_thread around Supabase calls; SQL header standard in
agents.md; run `python scripts/datamodels/build_guide.py` after changing an SQL header).
Acceptance: <commands> must pass. Use codemode for parallel reads.
Final report: status (done/partial/blocked), files changed, test commands and results (paste the summary lines),
deviations from the code map and why, open issues.
```

### Work packages

The patches (`patches/<repo>/<section>_<nn>_<path>.patch`) were applied in the worktrees and deleted after landing on 11 December 2026, together with the worktrees, the worker logs (`runs/`) and the live backups; the landed code is the reference.

**Requirement 1** (worktree `../OrdeloAgent-wt-r1`)

| WP | Owns | Patches / code-map sections | Depends | Acceptance |
|---|---|---|---|---|
| 1A SQL + checkout | `ordelo_datamodels/ordering/food_order_additions.sql`, `ordelo_datamodels/ordering/create_food_order_with_items.sql`, new `ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql`, `utils_common/web_ordering/web_checkout.py`, new `tests/sql/test_restaurant_customer_disclosure_sql.py`, `tests/sql/test_order_intake_guard_sql.py`, checkout unit test (d1 §6), new `utils_common/order_management/customer_disclosure.py`, new `tests/utils_common/test_customer_disclosure.py` | d1 (all), d3 (wrapper) | none | isolated SQL tests (`ordelo-sql-test-db` skill) + `pytest tests/utils_common/test_customer_disclosure.py` + checkout tests |
| 1B Telegram + dashboard SQL | `ordelo_datamodels/restaurant_admin/restaurant_ready_adjust_notices.sql`, `ordelo_datamodels/admin_dashboard/v_admin_orders.sql`, `channels/telegram/rest_admin/receipts/model.py`, `tests/channels/telegram/{test_receipt_model,test_receipts,fake_receipt_store}.py`, `docs/telegram-layer.md` (+ the `docs/telegram-layer.html` companion rows) | d2 | 1A (helper names) | `pytest tests/channels/telegram/` + isolated SQL for snapshot/view |
| 1C WhatsApp + payment | `utils_common/waba_utils/wa_senders.py`, `utils_common/order_management/food_order_reciept.py`, `utils_common/order_management/food_order_pymodel.py`, `utils_common/payment_ms/payment.py`, `tests/regressions/{test_p7_wa_senders,test_p7d_test_order_safety}.py`, `tests/utils_common/order_management/{test_food_order_reciept,test_food_order_pymodel}.py`, `tests/utils_common/payment_ms/test_payment.py` | e1, e2 | 1A (wrapper) | those tests + callback Ready test without `recipient` |
| 1D integrate (conductor) | `ordelo_datamodels/ordelo-database-guide.html`, `catalog.json` (generated only) | `build_guide.py` | 1A-1C | full `pytest`, `ruff check .`, `drift_check.py` after live apply |

1B and 1C can run in parallel once 1A reports done.

**Requirement 2** (worktree `../OrdeloAgent-wt-r2`, one worker; the conductor applies the config SQL)

| WP | Owns | Patches / sections | Acceptance |
|---|---|---|---|
| 2A | the new `notebooks/db_queries/restaurant_queries/telegram_order_alert_offsets_rollout.sql`, the 4 existing operator scripts listed in c2, `docs/telegram-layer.md`, `docs/live-order-test-harness.md`, `.claude/skills/verify-test-order-local-setup/SKILL.md` ("seven alerts" becomes nine), `tests/sql/test_order_cards_sql.py`, `tests/channels/telegram/test_order_card_model.py` | c2 (place by hand: no line numbers) | isolated SQL (9-offset seeding, supersede, cancel on decide) + `pytest tests/channels/telegram/test_order_card_model.py` |

**Requirement 3** (worktree `../restaurant-frontend-wt-r3`)

| WP | Owns | Patches / sections | Depends | Acceptance |
|---|---|---|---|---|
| 3A cue | new `app/rest-admin/orders/_lib/is-live-order.ts` (+ `.test.ts`), `app/rest-admin/orders/OrderCard.tsx`, `app/globals.css` | c3 (place by hand) | none | helper tests: London-day boundary, each status, unknown status |
| 3B refresh | `app/api/rest-admin/orders/route.ts` (+ `route.test.ts`), `app/rest-admin/orders/_lib/merge.ts` (+ `merge.test.ts`), `app/rest-admin/orders/OrdersView.tsx` | e3 (applies), d4 (spec) | 3A (`isLiveOrder` import) | `NODE_OPTIONS=--no-experimental-webstorage npm test`, `npm run lint`, `npm run build` |

3A and 3B can run in parallel. 3B imports `isLiveOrder` from the path above with the signature `(order, now) => boolean`.

### Overrides to the code maps

- **Requirement 2 rollback never deletes.** c2's rollback deletes CRMS's new row. Instead, restore CRMS with
  `config_value = ''` (empty means inherit the global default, per `parse_alert_offsets`), and restore CRDO to
  `0,15,30,35` and STRK to `0,15,30,45,60,75,85`.
- Wherever a section says "owner approval", "owner applies" or "no live execution": the owner has authorised the
  conductor to apply this plan's SQL (§2 rule 4).
- Cross-checked on 10 December 2026: d1's SQL return keys (`customer_owner`, `customer_label`, `outward_postcode`,
  `address`, `phone`, `location_url_allowed`, `notes`, `ordelo_rider_line`) match d3's dataclass and d2's snapshot.
  The missing-order branch returns both booleans, so it fails closed as intended. `food_order.action` is
  `'delivery' | 'takeaway'` (`web_checkout.py:511`).
- **Decide "is delivery" from the join, not `food_order.action`.** In d1's `restaurant_customer_disclosure`, replace
  `coalesce(f.action = 'delivery', FALSE)` with `ds.order_number IS NOT NULL`. Direct orders are written by
  restaurant-agents and sfcs, not by `web_checkout.py`, so their `action` values are not guaranteed. A mismatch would
  drop the address and phone from direct delivery receipts. Add a test that a direct delivery whose `action` is not
  `'delivery'` still shows them.
- The dashboard reads `v_admin_orders` with `SUPABASE_SECRET_KEY` (`restaurant-frontend/lib/rest-admin-session.ts:101`,
  used by `orders/_lib/server-fetcher.ts`, `api/rest-admin/orders/route.ts` and `orders/summary/route.ts`), so
  making the new helpers service-only does not break those readers. Before stage B, the conductor checks whether
  `v_admin_orders_daily` / `_monthly` (used by `rest-admin/reports`) or any other view selects from `v_admin_orders`,
  and which role reads it. Postgres checks EXECUTE on a function inside a view as the querying role. If a
  non-service role reads it, grant EXECUTE on the helpers to that role, or keep the label logic inline in the view.

---

## 4. Verification loop

Each requirement runs this loop. A failed level sends its evidence back to a worker: resume the same `--session-id`
for a small fix, or start a fresh worker with the failure output for a larger one. Then repeat from L1. **After three
failed loops at the same level, stop and report to the owner.**

| Level | What | Who | Evidence |
|---|---|---|---|
| L0 | Preflight: `python .claude/skills/verify-test-order-local-setup/scripts/db_evidence.py preflight` (with `.venv` active, `PYTHONPATH="$PWD"`, `envLoad`), plus the cwd of :3100, :3000 and :3101 | conductor | Matches §2; quiet window |
| L1 | Offline tests in the worktree: targeted `pytest` + full `pytest` + `ruff check .`; frontend `NODE_OPTIONS=--no-experimental-webstorage npm test`, `npm run lint`, `npm run build` | worker, then the conductor reruns them | Summary lines; failures that predate the change noted separately |
| L2 | Isolated SQL (`ordelo-sql-test-db` skill) for every changed SQL file | worker, then conductor | pytest summary |
| L3 | Review: the conductor reads the full diff against the code map and §1; optionally the `code-review` skill | conductor | Findings fixed or recorded |
| L4 | Land and apply: SQL to live (print before state; apply; `python scripts/datamodels/drift_check.py`), then `git apply` the code into the running checkout | conductor | Before/after rows; drift clean; server log shows reload with no traceback |
| L5 | Live run (`verify-test-order-local-setup` skill, STRK `TEST3100` only, Chrome profile "10hith", reuse the existing Telegram and WhatsApp Web tabs) | conductor | Screen text + backend log line + read-only DB row per step |
| L6 | Report: `docs/releases/verify-<feature>-<date>.md`, labelled offline / isolated database / live local | conductor | File written |

### 4.1 Requirement 1 live run

Land in two stages because of `kitchen_note`:

- **Stage A:**
  - Apply live: `food_order_additions.sql` (the column), `create_food_order_with_items.sql` and
    `restaurant_customer_disclosure.sql`.
  - Land paths: those 3 SQL files, `utils_common/web_ordering/web_checkout.py`,
    `utils_common/order_management/customer_disclosure.py`, and the stage A tests.
  - Place one STRK TEST3100 order and check:
    `SELECT order_number, storefront, kitchen_note IS NOT NULL, notes FROM food_order WHERE order_number = '<O>'`.
- **Stage B:**
  - Land first: `channels/telegram/rest_admin/receipts/model.py`, `utils_common/waba_utils/wa_senders.py`,
    `utils_common/order_management/{food_order_reciept,food_order_pymodel}.py`,
    `utils_common/payment_ms/payment.py`, and their tests.
  - The renderer reads the new snapshot keys with `.get()` (d2 `model.py` patch), so the old snapshot shape is safe.
  - Then apply live: `restaurant_ready_adjust_notices.sql` and `v_admin_orders.sql`. Also land those 2 SQL files,
    the docs, and the generated guide and catalog.

| Scenario | Do | Expect |
|---|---|---|
| R1-S1 Ordelo delivery | `co order Delivery --qty 2` with kitchen note `no onions (kitchen)` and delivery instructions `ring bell twice (rider)`, postcode BR6 6DN; accept in Telegram; the rider accepts | Telegram kitchen receipt (HTML and rich): `🏠 Customer: W… · BR6`, `🛵 Delivered by Ordelo rider`, note `no onions (kitchen)`; no `ring bell`, no phone, no street, no pin note. The rider's job card still has the delivery instructions. `/manage` card shows the label. `SELECT restaurant_customer_disclosure('<O>')` gives `customer_owner = ordelo` |
| R1-S2 Ordelo collection | `co order Collection --qty 2` with a kitchen note; accept; Ready | Receipt shows the W-id only (no postcode, no rider line), the kitchen note and the order number. The WhatsApp collection button data has no `recipient` (backend log) |
| R1-S3 WhatsApp receipt | STRK's WhatsApp-only admin receives the delivery receipt. Ask the owner whether that number's chat is readable in their WhatsApp Web; if so use `wa_chat.py read` | Same rules as S1; no location link |
| R1-S4 Print/PDF payload | Simulated payment, so capture returns 500 (expected) | The backend log's capture/print payload `notes` equals the kitchen note only |
| R1-S5 Direct regression | Offline and isolated SQL cover this. Live: check the storefront of the `STRK-TEST-*` harness rows (`docs/live-order-test-harness.md`). If they are `direct`, run one receipt stage and expect today's output. Never place orders on SFCS, BNAT or ELAI | Unchanged output |

### 4.2 Requirement 2 live run

1. Quiet window. Print the before rows for the 3 keys and the global key.
2. Apply the upsert from c2's rollout script.
3. Place `co order Collection --qty 2` and **tap nothing**. Run `watch-page $STORE 110`, repeating as needed.
4. Evidence: `SELECT offset_secs, n, of_n, status, due_at - <order dtts> FROM t_order_alerts WHERE order_number = '<O>' ORDER BY offset_secs`
   shows 9 rows (0 … 115). Statuses are `sent`/`superseded`, with the 115 s row possibly `cancelled` (best-effort).
   Telegram shows "reminder n of 9". The order is `declined` / `auto_decline` about 120 s after placement, within one
   10 s sweep.
5. Check `cron.job` cadence for `job_t_order_alerts` (5 s) and the confirmation sweep (10 s).
6. Confirm CRDO and CRMS read back the new value. Do not place orders there.

### 4.3 Requirement 3 live run

Land 3A and 3B into `/Users/basavaraj/bloop/restaurant-frontend`; `next dev` hot-reloads. Then:

1. Open the dashboard: `tg-say ... "/manage"` → **Manage Strikers Sports Bar** → `OPEN` →
   `https://restaurant-test.ordelo.app/rest-admin/orders`.
2. Place `co order Collection --qty 2`. The awaiting card pulses green, and earlier finished cards do not.
3. Decline in Telegram. Within 30 s the pulse stops and the badge reads "Declined", with no reload.
4. Tail refresh: load older pages (more than 10 orders today, or a past date filter) so that a live card is beyond
   page 1. End that order and see it stop within one poll.
5. Turn on reduced motion (DevTools rendering emulation, or the macOS setting via agent-desktop with the owner's OK):
   a steady green border, no animation. Check light and dark themes. Screenshots go into the report.
6. Production `restaurant.ordelo.app` is unaffected until the frontend is deployed.

### Exit criteria

Every level passes for the requirement, the report is written, no test order awaits a decision or has an inflight
rider job, the STRK basket and settings are restored, and the owner gets a summary that names any deviations.

---

## 5. Rollback

- **R1:**
  - Re-apply the previous `t_receipt_snapshot` and `v_admin_orders` definitions from git (`git show HEAD:<file>`)
    live, then revert the landed code.
  - `kitchen_note` and the helper functions may stay; they are harmless when unused.
- **R2:** restore CRDO `0,15,30,35`, STRK `0,15,30,45,60,75,85` and CRMS `''`, as one upsert.
- **R3:** revert the landed frontend files. There is no database change.

## 6. After all three

- Owner decisions: §1, "Decisions the conductor inferred".
- Deploy the backend and frontend **before** restoring production routing (§2 rule 6).
- `docs/to-do.md`: add the deferred gaps (phone digits in order references, free-text notes, remediating messages
  already sent).
