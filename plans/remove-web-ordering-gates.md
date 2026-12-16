# Remove `webOrderingEnabled` and `{REST}_WEB_ORDERING_PAUSED`

Status: implemented locally, not committed or deployed (16 Dec 2026). Owner: platform. Repos: OrdeloAgent, restaurant-frontend (one line in
restaurant-agents). Inventory: two read-only Pi workers (GPT-6.1 Terra, medium) plus conductor checks, 16 Dec 2026.

## Why

Restaurant mode `closed` (`python -m ordelo_env ... --to closed <REF>`) already stops new orders on every channel
(web, restaurant WhatsApp agents, Ordelo WhatsApp peer) with no redeploy (`docs/restaurant-mode.md` §2). Two older
switches overlap with it and are removed:

- `webOrderingEnabled` (restaurant-frontend `config/restaurants.ts`): every storefront restaurant sets it `true`, and
  the two that leave it out (CHKS, WREN) also have no `towns`. It decides nothing that `towns` does not.
- `{REST}_WEB_ORDERING_PAUSED` (`ordelo_config`): web-only stop with a 60 s cache that fails open on lookup errors.
  Live rows on 16 Dec: `CHAI_`, `CRDO_`, `ELAS_WEB_ORDERING_PAUSED`, all `false`.

## Decisions (owner, 16 Dec 2026)

| # | Decision |
|---|---|
| D1 | `ENABLE_SIMULATE_PAYMENT` stays as it is. Out of scope for this plan. |
| D2 | A restaurant is on the web storefront when it has a non-empty `towns`. Today's listed set is unchanged. |
| D3 | A new restaurant is never live by default and starts in test before it is listed. Amended 16 Dec 2026 during implementation: the INSERT sets `mode = 'closed'` (the column default is `live`) with the real admins, hours and city, so it takes no orders. Once the menu table exists, `ordelo_env --to test` (or `restaurant_set_mode(..., 'test')`) adds `TEST3100`, projects the tester roster, 24-hour hours and city `dummy`, and moves the test riders. Inserting with `mode = 'test'` does not work: a later `restaurant_set_mode(..., 'test')` returns `same_mode` before it adds `TEST3100` (`restaurant_mode.sql`). Launch is `--to live`; rollback is `--to closed`. |
| D4 | After the code is deployed, delete the 3 live `*_WEB_ORDERING_PAUSED` rows. Show the rows and get approval for that exact delete at that time. |
| D5 | Rewrite the finished onboarding folders (`onboarding_{chai,crdo,crms,strk}`) too, so no current file uses the pause. |
| D6 | One plan, here, linked from `docs/to-do.md`. |

Conductor defaults (change if you disagree):

- Keep the backend `RESTAURANTS` registry (`utils_common/web_ordering/common.py:10`). It is a payment-safety allowlist and
  the town/phone source for checkout, lookup and monitoring, not a gate.
- Keep the module name `config/feature_flags.py` (only `config_str` remains in it). Renaming touches `return_urls.py`,
  `conftest.py` and docs for no behaviour change; do it later if wanted.
- Keep `WEB_HOLD` and its "Ordering paused" downtime copy (`lib/web/hold.ts:34-38`): that is the town hold, not this flag.
- Unrelated "pause" features stay: rider and restaurant-admin pauses (`availability/pauses.sql`, Telegram `/off`).
- Completed plans, ADRs, release reports and `onboarding_crms/result_export.json` (captured output) are records. They get a
  dated one-line note, not a rewrite.

## Step 0: preconditions (read-only)

1. In production `ordelo_config`, confirm that no `*_WEB_ORDERING_PAUSED` row has the value `true`. If one does, that
   restaurant is paused on purpose: switch it to `closed` with `ordelo_env` first. Removing the reader would otherwise reopen it.
2. Note the deployed backend and frontend revisions for rollback.

## Step 1: OrdeloAgent backend code and tests

| File | Change |
|---|---|
| `utils_common/web_ordering/availability.py:17` | Remove `from config.feature_flags import flag_enabled`. |
| `availability.py:198-199` | Delete the `paused` branch; `online_order_state` becomes `accepting` / `closed` / `unknown` only. |
| `availability.py:247-259` | Delete the pause check in `available()` and fix the docstring and the `R3.1 (D35)` comment ("the only switch is the emergency pause"). `ordering_paused` is no longer raised anywhere. |
| `config/feature_flags.py` | Delete `flag_enabled`, `_read_flag`, `_FLAG_CACHE`, `_TRUE_VALUES`. Keep `config_str` and `_read_str` (used by `utils_common/payment_ms/return_urls.py:21,37`). `reset_feature_flag_cache` clears `_STR_CACHE` only. Rewrite the module docstring and the comment at lines 28-33. |
| `tests/conftest.py:185-197` | Delete the autouse `feature_flags` fixture; keep `config_values`. |
| `tests/utils_common/web_ordering/test_web_contract.py` | Delete `test_emergency_pause_stops_new_web_orders` (385-392). Rewrite the pause stubs at 129 and 172-190 to cover the remaining states. Drop the `feature_flags` argument at 376, 584, 681, 688, 741. |
| `tests/watomation/routers/test_payment_hooks.py:135,166`, `tests/utils_common/test_customer_notifier.py:123,142`, `tests/watomation/test_customer_notification_contracts.py:63` | Drop the unused `feature_flags` argument. |
| `ordelo_datamodels/core/ordelo_config.sql:19,36` | Header: the Python reader is `config/feature_flags.py: _read_str()` only. Then run `python scripts/datamodels/build_guide.py`; do not hand-edit `ordelo-database-guide.*` or `catalog.json`. |

Acceptance: `pytest`, `ruff check .`, and `grep -rn "flag_enabled\|WEB_ORDERING_PAUSED\|ordering_paused"` over code and
tests return nothing.

## Step 2: OrdeloAgent onboarding, notebooks and skills

New onboarding flow, to be used everywhere below:

- Config keys: no pause key.
- `02_restaurant_master.sql`: the INSERT sets `mode = 'closed'` and carries the restaurant's **real** admins, hours and
  city. The seed trigger turns the inserted `admins` into regular memberships, so do not insert the tester pool there
  (the old CHAI insert copied STRK's testers). Admins come from a placeholder array that the WHERE clause refuses until
  real phones replace it; phone numbers are never written into the repo.
- `03_test_mode.sql`, after the menu table exists: `python -m ordelo_env plan|apply --to test <REF>` or
  `SELECT restaurant_set_mode('<REF>', 'test', '[]', '<ref>-onboarding')`. This real closed-to-test switch creates the
  `TEST3100` menu item (`restaurant_mode.sql:391-407`) and moves the test riders.
- Listing: a test-mode restaurant with `towns` is shown on the storefront as open 24 hours, and public baskets fail only
  at order creation. Add the frontend `towns` entry only when you are ready for the `TEST3100` storefront rehearsal or
  launch. Under D2, empty `towns` is the "not listed yet" state that the pause used to give.
- `04_go_live.sql`: a note to run `python -m ordelo_env plan|apply --to live <REF>` (calls `restaurant_set_mode`), plus a
  read-only verification query on `restaurant_master.mode`.
- `99_rollback.sql`: primary action is `ordelo_env --to closed <REF>`. Any destructive removal stays commented, as today.

| File | Change |
|---|---|
| `.claude/skills/ordelo-restaurant-onboarding/references/onboarding.md:18,28,75,113,165` (and `SKILL.md` if it repeats them) | Use the flow above. Frontend registration lists `towns` (D2), not `webOrderingEnabled`. |
| `docs/onboarding-web-only-restaurant.md:21,36,76` | Same. |
| `notebooks/.../onboarding_chai/01,02,04,99` | Rewrite to the flow above (`02:13` is the pause precondition). |
| `notebooks/.../onboarding_crdo/02,03,04,99` | Same (`03_prod_test_enable.sql:8,12,22`, `04:19`, `99:6,10`). |
| `notebooks/.../onboarding_crms/02,03,04,99` | Same (`02:4,23`, `03:4,15`, `04:35`, `99:10,12`). Leave `result_export.json`. |
| `notebooks/.../onboarding_strk/02_ordelo_config_strk_keys.sql:4`, `onboard-strikers-plan.md` | Same. |
| `notebooks/db_queries/adhoc_queries.sql:87-90`, `ordelo-agg-db-switch.sql:12,17`, `switch_test_prod_queries/switch_test_prod_crdo.sql:49,76,77` | Remove the pause queries. |
| `restaurant-agents/notebooks/db_queries/switch_test_prod_elas.sql:118` | Remove `ELAS_WEB_ORDERING_PAUSED` from the comment. |
| `.claude/skills/ordelo-local-automatic-orders/SKILL.md:26` | Drop `config/feature_flags.py` from the routing list, or say it now only holds `config_str`. |

Acceptance:
- No SQL file in `notebooks/` reads or writes `_WEB_ORDERING_PAUSED`.
- On the isolated database (`ordelo-sql-test-db` skill), run the rewritten template for a dummy restaurant (`01`, `02`,
  menu table, `03`). After `02`: closed, real admins in force and as members, every day closed. After `03`: in-force `admins` = tester pool, active memberships = the real admins,
  hours open 24 hours, city `dummy`, `TEST3100` in the menu.
- Then `--to live` restores the real admins, hours and city.

## Step 3: OrdeloAgent docs

| File | Change |
|---|---|
| `docs/restaurant-mode.md:35`, `CONTEXT.md:401` | Remove the pause from the "closed is not ..." lists. Mode `closed` is the only per-restaurant stop, and `WEB_HOLD` is the town-level stop. |
| `docs/adr/0023-...md:38,89` | Add a dated note: "16 Dec 2026: `{REF}_WEB_ORDERING_PAUSED` removed (plans/remove-web-ordering-gates.md)." |
| `docs/web-ordering-playground.md:46,48,318` and its HTML twin | Remove the pause row and the flag-reader text. |
| `plans/ordelo-agg-plan-cc.md` (rows at 64, 68) | One dated note: the pause and `webOrderingEnabled` were removed. Leave the history. |
| `docs/to-do.md`, section "Web storefront launch" | Point to this plan. Change "Rehearse the per-restaurant web pause" to "Rehearse `ordelo_env --to closed` on one restaurant". |

## Step 4: restaurant-frontend

| File | Change |
|---|---|
| `config/restaurants.ts:152` and `:180,214,246,260,275,290,304` | Delete the field and the 7 values. |
| `config/restaurants.ts:365` | Filter on `(config.towns?.length ?? 0) > 0` only, and update the doc comment. |
| `app/api/web/eligibility/route.ts:71` | Pass `status` through; drop the `ordering_paused` → `paused` mapping. |
| `components/ordelo/CheckoutFlow.tsx:366-367` | Delete the `ordering_paused` case; the generic message stays. |
| `components/ordelo/OrdeloMenuContainer.tsx:247`, `components/ordelo/town/RestaurantCard.tsx:47` | Drop the paused-specific copy and keep the generic "unavailable" text. |
| `app/api/restaurant-hours/[id]/route.test.ts:146-149` | Replace the `paused` passthrough example with `accepting` and keep the absent-field assertion. |
| `.claude/skills/onboard-storefront/SKILL.md:16` | "Keep web ordering paused" becomes "the restaurant stays in mode `test` until launch (ordelo-restaurant-onboarding). Leave `towns` empty until the storefront rehearsal or launch; adding a town lists it". |

Acceptance: `npm run lint`, `NODE_OPTIONS=--no-experimental-webstorage npm test` and `npm run check:storefronts` pass.
`grep -rn "webOrderingEnabled\|ordering_paused"` over `app components lib config` returns nothing.

## Step 5: release order

1. Step 0 checks.
2. Deploy OrdeloAgent (Steps 1-3). After this the backend never emits `ordering_paused` / `paused`. The deployed frontend
   still handles them, which is harmless.
3. Deploy restaurant-frontend (Step 4) on Amplify (`dev` branch serves `restaurant.ordelo.app`).
4. Live check: `GET /api/web/catalogue` lists the same 7 restaurants (ELAS, SFCS, BNAT, CRMS, STRK, CHAI, CRDO).
   Eligibility for one open restaurant answers normally. A checkout probe without a postcode returns `422 needs_postcode`.
5. D4: select and show the three `*_WEB_ORDERING_PAUSED` rows, then delete them on explicit approval through
   `scripts/ordelo_delete.py`. The same step can take the unused `ORDELO_WA_PROGRESS_MODE` / `ORDELO_WA_PROFILE_MODE` rows if
   the owner approves those too.
6. Rehearse the remaining emergency stop at a quiet time with owner approval: `ordelo_env --to closed` on one
   restaurant, confirm the storefront shows it closed and refuses checkout, then `--to live`.

Rollback: redeploy the recorded revisions. Live data changes nothing unless Step 5.5 ran; if it did, re-insert the rows
with `false`.

## Execution

Three Pi workers (GPT-6.1 Terra, medium) with disjoint files: W1 Step 1, W2 Steps 2-3, W3 Step 4. The conductor runs
`build_guide.py`, the cross-repo grep, the test suites and the live checks. No commits, pushes, deploys or database
writes without the owner's say-so.
