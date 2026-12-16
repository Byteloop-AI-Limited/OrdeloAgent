# Test mode: per-restaurant testers, normalised TEST3100 and one rider pool

**Status:** plan only, nothing implemented or applied. Written 16 Dec 2026 on branch `release/15-dec`.
**Owner decisions** were collected in a grilling session on 16 Dec 2026 (section 1).
**Implementation:** one pi-rex worker (`openai-codex` terra, medium effort) runs sequentially. A second worker reviews (section 7).
**Production:** nothing touches production until the owner approves Phase B (section 6).

---

## 0. Owner decisions (resolved 16 Dec 2026)

| # | Question | Decision |
|---|---|---|
| Q1/Q2 | INDI (Vasantha Vilas) has city `dummy` and no `indi_menu` | **INDI is removed from `restaurant_master`** (owner, 16 Dec). The single-row delete is a separate owner-approved operation done before this plan runs (section 2.1). After it, **no restaurant is in test mode**, so turning on the rider pool needs no "don't move now" special case. Remove the `INDI` entry from `config/environments.yaml` (3.7). ELAB and WREN have no `<ref>_menu` table, so `restaurant_set_mode(…,'test')` keeps raising `Missing menu table` for them. That stays a documented limitation. |
| Q3 | Worker model | **Pinned: `openai-codex/gpt-6.1-terra`, `--thinking medium`** (Pi 1.10.0, ChatGPT OAuth `ready` on 16 Dec). |
| Q4 | New restaurants inserted directly in test mode | **OK.** Onboarding adds a tester with `admin_tester_add` before the restaurant enters test mode. Update the onboarding skill (section 4). |
| Q6 | Should a live restaurant refuse a TEST3100 basket at intake? (Found in 5.2: `order_intake_block` checks only `menu_item_hidden`, not `menu_hidden_keys`.) | **No: keep today's behaviour** (owner, 16 Dec). Live mode only hides TEST3100 from menus. The intake guard is unchanged (`order_intake_guard.sql` not modified), and the live-order harness (`test_restaurant_notices.sql`) keeps creating STRK TEST3100 orders while STRK is live. Known risk: a crafted basket can still place a test-payment order at a live restaurant. |
| Q5 | Missing or empty `ordelo_config.test_riders` | **Refuse the switch** (`bad_riders`, no writes). The owner keeps `test_riders` always populated in `ordelo_config`. |

---

## 1. Agreed rules (target behaviour)

### 1.1 Test admins for each `rest_ref`
1. New table `restaurant_tester_membership`. It holds one active row per (`rest_ref`, phone) and keeps history (`added_by`/`added_at`, `removed_by`/`removed_at`), like `restaurant_admin_membership`.
2. In test mode, `restaurant_master.admins` is that restaurant's active testers, ordered by `added_at, id`. In live and closed mode, it is the regular members (unchanged).
3. `restaurant_set_mode(..., 'test')` returns `{result: 'no_testers'}` and writes nothing when the restaurant has no active tester.
4. Removing the last active tester while the restaurant is in test returns `last_tester`. Removal is allowed in live and closed mode.
5. Seed: `447448440754` is the tester for every restaurant in `restaurant_master` at seed time. After INDI is removed that is 10: BNAT, CHAI, CHKS, CRDO, CRMS, ELAB, ELAS, SFCS, STRK and WREN.
6. `restaurant_admin.is_tester`, `admin_set_tester()`, `restaurant_mode_tester_changed_fn()` and trigger `restaurant_mode_tester_changed` are dropped in this rollout. The column is dropped last in Phase B.
7. **The API contract is kept.** `admin_memberships()` and `admin_roster_status()` still return the key `is_tester`. It is now computed as "is an active tester of this `rest_ref`". The deployed sys-admin frontend (`AdminsSection.tsx:21-24, :65`, `admins.ts:66`) keeps working unchanged.
8. Testers are managed one `rest_ref` at a time through the ordelo-restaurant-update skill. The database-operations skill's switch section names the table as part of the mode switch.

### 1.2 TEST3100
1. Only the **exact title `TEST3100`** matters to code:
   - storefront `payment_mode` (`restaurant-frontend/lib/web/api.ts:176`);
   - `order_has_test_item()` (`ordering/order_has_test_item.sql:49`);
   - `restaurant_mode_basket_has_test_item()` (`restaurant_mode.sql:424-431`);
   - the live hide rule `menu_hidden_keys()` (`ordering/menu_item_visibility.sql:71-84`).

   `sku` is never read: orders use the menu row `id`.
2. The normalised row is:
   - title `TEST3100`, sku `test_3100`, description `Test item`;
   - availability `in stock`, price `50.00`, `discounted_price` NULL, currency `GBP`;
   - category `Test`, `sub_category` NULL, `image_link` NULL, addons `{}`.
3. A one-off script normalises BNAT, CHAI, CRDO, CRMS and STRK. It updates CRDO (id 147, £40, `Any Timers`) and STRK (id 67, £10, sku `test_3101`, `Star Burgers`), and inserts into BNAT, CHAI and CRMS.
4. From now on every switch **into** test **upserts** the normalised row. It inserts the row if the title is missing, otherwise it resets the columns listed above.
5. Live mode keeps hiding it through `menu_hidden_keys()`, which is already live. The row is never deleted.

### 1.3 One rider pool
1. The pool exists only in `ordelo_config.test_riders` as JSON `[{"rider_id": "...", "vehicle_type"?: "..."}]`. It holds riders `447446933210`, `447448440754` and `447929843965`.
2. Changes elsewhere:
   - The per-restaurant `riders` lists in `config/environments.yaml` and the `p_riders` argument are removed.
   - The new signature is `restaurant_set_mode(p_rest_ref text, p_mode text, p_by text DEFAULT NULL)`.
3. **Every** switch into test moves the pool to `town='dummy'`, `vehicle_type='car'` and `is_in_shift=true`.
4. **Every** switch out of test (to live or closed) moves the pool to **that restaurant's `regular_city`**, with `vehicle_type = coalesce(vehicle_type, 'bicycle')` and `is_in_shift` unchanged.
   - Other restaurants still being in test does not matter.
   - If `regular_city` is NULL or `dummy`, the switch returns `no_regular_city` (see Q1).
5. A missing, invalid or empty pool returns `bad_riders` and writes nothing:
   - invalid JSON, a non-object entry, a non-numeric `rider_id`, duplicates, or an unknown rider;
   - an empty pool when a move is due.
6. Test delivery offers go only to otherwise eligible riders whose town is `dummy`. No `overwatch_list` check. This is already done locally and uncommitted (section 2.2).
7. **Activation does not move anyone.** The Phase B script writes the config row only. Riders move on the next switch. With INDI removed, no restaurant is in test at activation, so this matches the rule.
8. Accepted consequences:
   - Switching a Salisbury restaurant out of test sends all three riders to Salisbury.
   - After an exit, the riders stay in shift on bicycles in a real town, so they can receive live customer offers.

---

## 2. Starting state

### 2.1 Production, read-only check on 16 Dec 2026
- Modes: BNAT, CHAI, CHKS, CRDO, CRMS, ELAB, ELAS, SFCS, STRK and WREN are live. INDI (Vasantha Vilas) is in test with `city = regular_city = 'dummy'`, 1 admin (…754), 0 memberships, 0 `cust_rest_map`/`t_invites` rows, 0 hidden items, 8 historical `food_order` rows (no FK), config key `VAVI_APP_URL`. The owner asked on 16 Dec for it to be deleted from `restaurant_master` (a separate approved delete before Phase B).
- Global testers: only `…754` (`is_tester = true`).
- `ordelo_config.test_riders`: absent. `restaurant_set_mode` in production has no `test_riders` logic.
- The `menu_hidden_keys` live-hide rule **is live**.
- TEST3100 rows: CRDO id 147 (£40, `test_3100`, `Any Timers`), STRK id 67 (£10, `test_3101`, `Star Burgers`). BNAT, CHAI and CRMS have none.
- Menu tables share one column shape:
  - `bnat_menu.id` is an identity column;
  - `chai_menu`, `crdo_menu`, `crms_menu` and `strk_menu` have `id bigint NOT NULL` with no default, so inserts need `max(id)+1` under a lock;
  - none has a unique constraint on title.

### 2.2 Work this plan builds on (keep, then adjust)
Committed on `release/15-dec` as `b4981b7` "Shared test rider pool, dummy-town test dispatch and TEST3100 hiding (in progress)". It is not yet applied to production, except the `menu_hidden_keys` rule.
| File | State | Action in this plan |
|---|---|---|
| `ordelo_datamodels/dispatch/job_create_dispatch.sql:215-218` | TEST3100 → `lower(town)='dummy'` (overwatch removed) | keep |
| `utils_common/order_management/test_order_dispatch.py` (`read_dummy_riders`) | dummy-town send check | keep |
| `watomation/routers/delivery_hooks.py:130-133, 472-496` | uses `read_dummy_riders` | keep |
| `ordelo/offer_reminders.py:112` | comment only | keep |
| `ordelo_datamodels/ordering/menu_item_visibility.sql:71-84` | live hide rule (already live) | keep |
| `ordelo_datamodels/restaurant_admin/restaurant_mode.sql:316-418` | shared pool with **first-in/last-out**, per-rider `town`, Orpington return | **rewrite** to section 1.3 |
| `tests/sql/test_restaurant_mode_sql.py:164` `test_shared_riders_return_only_after_the_last_restaurant_exits_test` | asserts the old rule | **invert / replace** |
| `scripts/restaurant_mode/shared_test_riders.sql` | stores `town`; moves riders if any restaurant is in test | **rewrite**: config only, no move |
| `.claude/skills/database-operations/SKILL.md:339-343`, `docs/restaurant-mode.md:12`, `docs/test-orders.md:65` | describe the old "last leaving → Orpington" rule | **rewrite** |

At launch (16 Dec, HEAD `b4981b7`) the tree was clean apart from this plan. **Workers must not revert or reformat files outside the plan** (section 7.2 baseline).

---

## 3. Code map

Line numbers are from 16 Dec 2026. Re-read each file before editing.

### 3.1 SQL: `ordelo_datamodels/restaurant_admin/restaurant_mode.sql` (479 lines)
| Lines | Object | Change |
|---|---|---|
| 1-58 | 13-section header | OBJECTS: drop tester trigger/fn, add tester-change trigger on the new table. Update `restaurant_set_mode` signature. LIFECYCLE adds `no_testers`. REQUIRES adds `restaurant_admin/tester_membership.sql`. SIDE EFFECTS describes `test_riders` (`rider_id`, optional `vehicle_type`; no `town`). CALLED BY / TESTS updated. |
| 76-130 `restaurant_mode_apply_projection` | `:103` `v_admins := ARRAY(SELECT phone FROM restaurant_admin WHERE is_tester ORDER BY phone)` | → `ARRAY(SELECT phone FROM restaurant_tester_membership WHERE rest_ref = p_rest_ref AND removed_at IS NULL ORDER BY added_at, id)` |
| 143-182 `restaurant_mode_master_before_fn` | `:150-153` advisory lock on INSERT in test | keep the lock name `ordelo.restaurant_mode_testers` (still serialises tester writes vs switches) |
| 214-231 `restaurant_mode_membership_changed_fn` | pattern to copy | new `restaurant_mode_tester_membership_changed_fn()`: same shape, projects `admins` for OLD/NEW `rest_ref` |
| 233-248 `restaurant_mode_tester_changed_fn` | global flag fan-out | **DROP FUNCTION** |
| 286-294 | triggers | **DROP TRIGGER `restaurant_mode_tester_changed` ON restaurant_admin**. Add `restaurant_mode_tester_membership_changed AFTER INSERT OR UPDATE OR DELETE ON restaurant_tester_membership`. |
| 304-422 `restaurant_set_mode` | full rewrite, see 3.1.1 | `DROP FUNCTION IF EXISTS public.restaurant_set_mode(text, text, jsonb, text);` then `CREATE` with `(text, text, text)` |
| 455-463 | REVOKE/GRANT lists | swap the signatures. Remove `restaurant_mode_tester_changed_fn`, add the new trigger fn. |
| 464-478 | COMMENT ON lists | same |

#### 3.1.1 New `restaurant_set_mode(p_rest_ref text, p_mode text, p_by text DEFAULT NULL) RETURNS jsonb`
Order of checks. Each refusal returns before any write.
1. `bad_mode` if `p_mode` is not one of live, test or closed.
2. `pg_advisory_xact_lock(hashtextextended('ordelo.restaurant_mode_testers', 0))`.
3. `SELECT … FROM restaurant_master … FOR UPDATE`, or return `not_found`.
4. `same_mode` if unchanged.
5. `no_members` if `p_mode = 'live'` and there is no active regular member (existing rule).
6. `no_testers` if `p_mode = 'test'` and there is no active `restaurant_tester_membership` row for `p_rest_ref`.
7. `v_move := p_mode = 'test' OR v_rest.mode = 'test'`. If set:
   - read `ordelo_config.test_riders`. NULL, non-array, empty array, or invalid entries → `bad_riders`. Validation: object, `rider_id` string `^[0-9]{1,12}$`, distinct, optional `vehicle_type` NULL or a non-blank string of ≤15 characters. Reject any `town` key so stale config is caught.
   - when leaving test and `regular_city` is NULL or `'dummy'` → `no_regular_city`.
   - lock the rider rows `FOR UPDATE` and compare the count → `bad_riders`.
8. `PERFORM restaurant_mode_apply_projection(p_rest_ref, 'all', p_mode)`.
9. If `p_mode = 'test'`, run the TEST3100 upsert:
   - `v_table := restaurant_menu_table(p_rest_ref)`, or raise `Missing menu table` (existing behaviour, rolls back);
   - `LOCK TABLE … IN SHARE ROW EXCLUSIVE MODE`;
   - if a row with `title = 'TEST3100'` exists, `UPDATE` sku, description, availability, price, discounted_price, currency, category, sub_category, image_link and addons to the normalised values. Only touch columns that exist: check `pg_attribute` as the current code does for `sku`.
   - otherwise `INSERT` with the same values and the existing `id` handling (identity/default vs `max(id)+1`).
   - put the normalised values in one place: a small `IMMUTABLE` SQL function `restaurant_mode_test_item()` returning `jsonb`, used by both the upsert and the one-off script, or constants at the top of the function body. The worker chooses and documents the choice in the header.
10. Rider move:
    - into test: `UPDATE rider_master SET town='dummy', vehicle_type='car', is_in_shift=true` for the pool;
    - out of test: `SET town = v_rest.regular_city, vehicle_type = coalesce(r->>'vehicle_type','bicycle')`, leaving `is_in_shift` alone.
11. Return `{result: 'ok'}`.

`COMMENT ON FUNCTION`: "Atomically switch mode, require testers for test, upsert the normalised TEST3100 and move the shared rider pool on every test entry/exit."

### 3.2 SQL: new file `ordelo_datamodels/restaurant_admin/tester_membership.sql`
Use the full 13-section header from the `agents.md` SQL standard. Copy patterns from `admin_membership.sql` (table `:42-61`, remove `:107-141`, list `:209-237`).
- `CREATE TABLE IF NOT EXISTS public.restaurant_tester_membership`:
  - `id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY`;
  - `rest_ref text NOT NULL REFERENCES restaurant_master(rest_ref) ON DELETE CASCADE`;
  - `phone text NOT NULL REFERENCES restaurant_admin(phone) ON DELETE CASCADE`;
  - `added_by text`, `added_at timestamptz NOT NULL DEFAULT now()`, `removed_at timestamptz`, `removed_by text`.
- Partial unique index on `(rest_ref, phone) WHERE removed_at IS NULL`. RLS enabled, `REVOKE ALL … FROM PUBLIC, anon, authenticated`, `GRANT SELECT, INSERT, UPDATE … TO service_role`.
- `admin_tester_add(p_rest_ref text, p_phone text, p_name text, p_by text) RETURNS jsonb`. Results: `ok | bad_phone | not_found | already_tester`.
  - Lock the `restaurant_master` row and take the testers advisory lock.
  - Normalise with `admin_phone_digits`.
  - Create a WhatsApp-only `restaurant_admin` row if missing, like `admin_membership_add`, so the person can link Telegram.
  - A non-NULL `p_name` sets the name.
- `admin_tester_remove(p_rest_ref text, p_phone text, p_by text) RETURNS jsonb`. Results: `ok | not_found | not_tester | last_tester` (`last_tester` only when `mode = 'test'`). Soft remove.
- `admin_testers(p_rest_ref text) RETURNS jsonb`. Returns `{result, testers:[{phone, name, linked, channels, added_at, added_by}], history:[...]}`, or `not_found`.
- Every function: `SET search_path = public`, REVOKE from PUBLIC/anon/authenticated, GRANT EXECUTE to service_role, `COMMENT ON`.
- Header CALLED BY: `ordelo/admin_roster.py` (`tester_add`, `tester_remove`, `testers`), the `rest_update.py` `admin-tester` command, and the `restaurant_mode.sql` projection.

### 3.3 SQL: `ordelo_datamodels/restaurant_admin/admin_membership.sql`
| Lines | Change |
|---|---|
| 5-38 header | remove `admin_set_tester`. HOW IT FITS: testers are now per `rest_ref` in `tester_membership.sql`. |
| 189-204 `admin_set_tester` | `DROP FUNCTION IF EXISTS public.admin_set_tester(text, boolean, text);` (keep the DROP in the file so a re-run converges) |
| 223 `admin_memberships` | `'is_tester', EXISTS (SELECT 1 FROM restaurant_tester_membership t WHERE t.rest_ref = m.rest_ref AND t.phone = m.phone AND t.removed_at IS NULL)` |

### 3.4 SQL: `ordelo_datamodels/restaurant_admin/admin_roster.sql`
| Lines | Change |
|---|---|
| 169 | Delete `ADD COLUMN IF NOT EXISTS is_tester`, so a fresh install never has the column. The production `DROP COLUMN` lives only in `scripts/restaurant_mode/2026-12-16_drop_is_tester.sql` (3.6.4). It runs last in Phase B (section 6, step 9), so re-applying this file never drops anything. |
| 430-453 `admin_roster_status` | `:444` → `'is_tester', p.phone IS NOT NULL AND EXISTS (SELECT 1 FROM restaurant_tester_membership t WHERE t.rest_ref = rm.rest_ref AND t.phone = p.phone AND t.removed_at IS NULL)`. **Apply-order trap:** this is `LANGUAGE sql`, so Postgres checks the body at CREATE time. The new table cannot exist yet at that point, because its FK target `restaurant_admin` and `admin_phone_digits` are created in this same file. **Fix: convert `admin_roster_status` to `LANGUAGE plpgsql`** (`RETURN (SELECT …)`), whose body is only checked when called. Keep it `STABLE` with the same grants and result shape. The order everywhere is `admin_roster.sql` → `tester_membership.sql` → `admin_membership.sql` → `restaurant_mode.sql`. Prove it with a fresh-schema run in the isolated DB. |
| 465-475 comments | `COMMENT ON TABLE restaurant_admin`: drop "tester flag". Delete `COMMENT ON COLUMN … is_tester`. |
| 181-200 view `admin_roster` | does not reference `is_tester`. Confirm in Phase B with `pg_depend` before the DROP. |

### 3.5 SQL: other files
| File | Change |
|---|---|
| `ordelo_datamodels/core/ordelo_config.sql` header | document key `test_riders` (shape, writer `scripts/restaurant_mode/shared_test_riders.sql`, reader `restaurant_set_mode`) |
| `ordelo_datamodels/core/menus.sql:53-56, 262, 287` | notes say `restaurant_set_mode` "inserts TEST3100" → "upserts the normalised TEST3100 (£50, category Test)" |
| `ordelo_datamodels/dispatch/job_create_dispatch.sql` | already changed (2.2). Verify the header TESTS line. |
| `ordelo_datamodels/ordering/order_has_test_item.sql:13` | HOW IT FITS still says "overwatch riders" → "riders in town dummy" |
| `ordelo_datamodels/migrations/restaurant_mode_p1.sql` | history, **do not edit** |
| `scripts/restaurant_mode/live_apply.sql:14, 58, 89, 100` | historical rollout script that reads `is_tester`. Add a top comment "superseded 2026-12-16; do not re-run after is_tester is dropped" (no logic change). |
| `tests/sql/conftest.py` `MIGRATION_FILES` (`:84+`) | add `tester_membership.sql` after `admin_roster.sql` and before `admin_membership.sql`/`restaurant_mode.sql`. Use the same order in every REQUIRES header and in Phase B. |

### 3.6 New one-off SQL scripts: `scripts/restaurant_mode/`
1. **`2026-12-16_testers_seed.sql`**:
   - `BEGIN`; take the testers advisory lock;
   - insert `restaurant_admin('447448440754')` if missing;
   - `INSERT INTO restaurant_tester_membership (rest_ref, phone, added_by) SELECT rest_ref, '447448440754', 'migration:2026-12-16' FROM restaurant_master ON CONFLICT DO NOTHING` (target the partial index);
   - `COMMIT`. There is no reproject here: at this point production's projection still reads the global flag, so an INDI check would prove nothing.
1b. **`2026-12-16_testers_reproject.sql`** (run after the new `restaurant_mode.sql`):
   - `SELECT restaurant_mode_project(rest_ref,'admins') FROM restaurant_master WHERE mode='test'`;
   - assert that each test-mode restaurant's `admins` equals its active `restaurant_tester_membership` phones. With INDI gone, expect no test-mode restaurant, so also assert `admin_roster_status` and `admin_memberships` return the per-`rest_ref` `is_tester` for STRK.
2. **`2026-12-16_test3100_normalise.sql`**:
   - one transaction; `SET LOCAL` only, never a bare `SET`, because a session SET leaks over the pooler;
   - for each of `bnat_menu`, `chai_menu`, `crdo_menu`, `crms_menu`, `strk_menu`: `LOCK TABLE … IN SHARE ROW EXCLUSIVE MODE`, then update-or-insert the normalised row (bnat uses identity `id`; the others use `max(id)+1`);
   - end with a `SELECT` that shows the five rows;
   - include a commented **rollback** block that restores CRDO (£40, `Any Timers`) and STRK (£10, `test_3101`, `Star Burgers`) and deletes the three inserted rows by id.
3. **`shared_test_riders.sql`** (rewrite):
   - store `[{"rider_id":"447446933210"},{"rider_id":"447448440754"},{"rider_id":"447929843965"}]` (vehicle defaults to bicycle on exit) with an upsert;
   - lock and verify that all three riders exist;
   - **no rider UPDATE**.
4. **`2026-12-16_drop_is_tester.sql`**:
   - `pg_depend` check: refuse if any view or function still depends on the column;
   - `DROP TRIGGER IF EXISTS restaurant_mode_tester_changed ON restaurant_admin`;
   - `DROP FUNCTION IF EXISTS restaurant_mode_tester_changed_fn(), admin_set_tester(text,boolean,text), restaurant_set_mode(text,text,jsonb,text)`;
   - `ALTER TABLE restaurant_admin DROP COLUMN IF EXISTS is_tester`;
   - `NOTIFY pgrst, 'reload schema'`.

### 3.7 Python
| File | Lines | Change |
|---|---|---|
| `ordelo/restaurant_mode.py` | 18-41 | delete `ModeRider` and the `riders` param. `set_mode(rest_ref, mode, by=None)` sends `{p_rest_ref, p_mode, p_by}`. Docstring names the new signature. |
| `ordelo/admin_roster.py` | 1-35 docstring, 85, 192-201 | remove `set_tester`. Add `tester_add(rest_ref, phone, name, by)`, `tester_remove(rest_ref, phone, by)` and `testers(rest_ref)` (`asyncio.to_thread`, outcome dataclasses). `MembershipEntry.is_tester` keeps its meaning (this restaurant). Map each function to its RPC in the module docstring. |
| `ordelo_env/model.py` | 14-17, 44, 98 | delete `Rider`. `Restaurant` keeps only `rest_ref`, so `Restaurant(row["rest_ref"])`. Reject a `riders` key in YAML with a clear error so stale config fails loudly. |
| `ordelo_env/adapters/restaurant.py` | 13, 20, 37-41, 85-89 | drop the `riders` plumbing: `set_mode(ref, mode, actor)`. Surface `no_testers` and `no_regular_city` results unchanged. |
| `config/environments.yaml` | 64-87 | remove every `riders:` list and the P21 comments, and remove the `INDI` restaurant entry (`:84-87`). Add a comment that the pool lives in `ordelo_config.test_riders`. |
| `utils_common/order_management/test_order_dispatch.py`, `watomation/routers/delivery_hooks.py`, `ordelo/offer_reminders.py` | — | already done (2.2) |

### 3.8 Ops skill script: `.claude/skills/ordelo-restaurant-update/scripts/rest_update.py`
| Lines | Change |
|---|---|
| 52 `RPC` map | replace `admin_set_tester` with `admin_tester_add`, `admin_tester_remove` and `admin_testers` |
| 276 `person()` select | drop `is_tester` from the column list |
| 336, 356, 370 leftovers | "is_tester" leftovers → "is a tester of any `rest_ref`" (`select restaurant_tester_membership` where `phone` and `removed_at is null`) |
| 409-431 `cmd_admin_tester` | rewrite: `admin-tester --rest-ref REF --phone P --set on\|off [--name N] --by …`, which requires `--rest-ref`. Preflight lists the restaurant's current testers and mode. Warn and expect `last_tester` when removing the last tester in test. Make it idempotent. |
| 626 parser | `rest_ref=True` |

### 3.9 Tests
| File | Change |
|---|---|
| `tests/sql/test_restaurant_mode_sql.py` | `:40` helper `admin_set_tester` → `admin_tester_add/remove`. Replace `:155`, `:164`, `:181` and `:192` with the new rider tests (below). Update `:117` for upsert. Add the `no_testers` and per-`rest_ref` roster tests. Update every `restaurant_set_mode(…, riders…)` call to 3 args. |
| new `tests/sql/test_tester_membership_sql.py` | every `result` of the 3 RPCs; history; re-add after removal; projection only touches that `rest_ref`; `last_tester` only in test; service_role-only grants |
| `tests/sql/test_admin_membership_sql.py:57, 104-143, 187` | `is_tester` now per `rest_ref`; delete the `admin_set_tester` cases |
| `tests/sql/test_admin_roster_sql.py:222-224`, `test_admin_roster_regression_sql.py:79-92`, `test_admin_dashboard_sql.py:244`, `test_admin_pauses_sql.py:89`, `test_restaurant_service_hours_sql.py:198` | `admin_set_tester(phone,true)` → `admin_tester_add(ref, phone, NULL, 'test')` |
| `tests/sql/test_restaurant_mode_migration_sql.py` | replays `migrations/restaurant_mode_p1.sql`, which writes `is_tester`. **Retire it** (delete, plus a note in the plan log) because the migration is history and its target column is gone. If the worker finds the fixture can pin the old schema cheaply, keep it pinned instead. Record the choice in the report. |
| `tests/sql/test_order_intake_guard_sql.py` | Q6: **no guard change.** Add a test that **pins today's behaviour**: a live restaurant accepts a TEST3100 basket (payment_mode test), so a future change has to be deliberate. |
| `tests/sql/test_rider_onboarding_sql.py` | already covers dummy-town eligibility (2.2). Keep it. |
| `tests/ordelo/test_restaurant_mode.py:10-40` | 3-arg contract; remove the riders params; `no_testers` refusal case |
| `tests/ordelo/test_admin_roster.py:126-133` | tester wrappers |
| `tests/fixtures/fake_admin_db.py:53, 234, 274` | fake `restaurant_tester_membership` plus the 3 RPC contracts; `is_tester` computed per `rest_ref` |
| `tests/scripts/test_rest_update_skill.py:60, 209-279` | per-`rest_ref` `admin-tester` |
| `tests/ordelo_env/test_cli.py:95-96, 297-304`, `tests/ordelo_env/test_clients.py:153-162` | no riders. Add a YAML-with-`riders` rejection test. |
| `tests/utils_common/order_management/test_test_order_dispatch.py`, `tests/watomation/routers/test_delivery_hooks.py` | already updated (2.2). Re-run. |

New SQL test cases (isolated DB):
1. Two restaurants in test:
   - A → live moves the pool to A's `regular_city` (bicycle, shift unchanged) while B stays in test;
   - B → live moves it to B's city;
   - A → test moves it back to dummy/car/in shift.
2. A Salisbury restaurant leaving test sends the pool to Salisbury.
3. No `test_riders` row, empty array, a `town` key, an unknown rider id → `bad_riders` with no writes (restaurant, menu and riders unchanged).
4. Leaving test with `regular_city` NULL or `dummy` → `no_regular_city`, no writes.
5. `no_testers`: no write, `admins` unchanged.
6. A tester added to CRDO does not appear on STRK's test roster.
7. TEST3100 upsert:
   - an edited row (price 10, other category) is reset to the normalised values on test entry;
   - a missing row is inserted for both id shapes (identity and manual);
   - live hides it (`menu_hidden_keys`).
8. The old 4-arg `restaurant_set_mode` overload does not exist after applying the files.

### 3.10 restaurant-frontend (no change required; verify only)
- `app/sys-admin/restaurants/_sections/AdminsSection.tsx:21-24, 65`, `app/api/sys-admin/restaurants/_lib/admins.ts:66`, `app/sys-admin/restaurants/_lib/types.ts:31`: the `is_tester` key is kept (1.1 point 7).
- Optional follow-up, **not in this plan**: a per-restaurant tester editor in sys-admin.
- `lib/hiddenMenuItems.ts:29` already filters with `menu_hidden_keys`.

### 3.11 Other readers of menu tables (worker must check, read-only)
- `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/discovery.py` and `graph.py:687` `search_menu`, and the `bnat`/`elas` agents' `enquiry_menu`. Confirm they filter `menu_hidden_keys()`, or that they can never surface `TEST3100` for a live restaurant.
- If any reader does not filter, **stop and report before Phase B step 5**: inserting TEST3100 into live BNAT, CHAI and CRMS would show it there.

---

## 4. Docs and skills to update (same change)

| File | Change |
|---|---|
| `.claude/skills/database-operations/SKILL.md` §"Switching Test/Production Environments" (`:326-343`) | Rewrite the bullets to section 1. Name `restaurant_tester_membership` as part of every mode switch (owner request): the roster in force in test comes from it; `no_testers` refusal; how to add a tester (update skill). Describe `test_riders` (enter = dummy/car/in shift; exit = that restaurant's regular city/bicycle, shift kept; no "last one out" rule). TEST3100 upsert at £50. Delete the "rollout pending" paragraph once Phase B is done. |
| `.claude/skills/ordelo-restaurant-update/SKILL.md:128-140` + `references/rpc-contracts.md:21, 37, 48, 64` | per-`rest_ref` tester pool, new RPCs and results |
| `.claude/skills/ordelo-restaurant-onboarding/SKILL.md` (+ `references/onboarding.md`) | before test mode: `admin-tester --rest-ref NEW --phone 447448440754 --set on`; menu table needed for TEST3100 (Q4) |
| `.claude/skills/verify-test-order-local-setup/SKILL.md:16` | "limits rider offers to overwatch riders" → "riders in town dummy"; any restaurant (not only STRK); 2 × £50 |
| `docs/restaurant-mode.md` (`:12`, `:50`, `:83`, `:251-252`, and the rider section) and `docs/restaurant-mode-playground.html` | new table, RPCs, rules, results, cross-reference rows |
| `docs/test-orders.md` (`:65`) and `docs/test-orders.html` | rider pool and £50 item |
| `docs/telegram-layer.md:182` and `docs/telegram-layer.html` | RPC list: drop `admin_set_tester`, add the tester RPCs |
| `docs/adr/0024-testers-are-per-restaurant-and-the-rider-pool-moves-on-every-switch.md` (new) | supersedes ADR 0023 "testers are one global pool" and the STRK-only rider move. Add a one-line "superseded in part by 0024" note to ADR 0023. |
| `CONTEXT.md:266-270` "Tester" | a person on a restaurant's tester list; that list is the roster while it is in test |
| `docs/to-do.md:81` | tester RPCs are audited by `added_by`/`removed_by`; keep the item for regular memberships if still open |
| `docs/local-testing-runbook.md` | rider pool note and TEST3100 price |
| `ordelo_datamodels/ordelo-database-guide.*` and `catalog.json` | **regenerate** with `python scripts/datamodels/build_guide.py`; never edit by hand |
| memory `strk-menu-table-authoritative.md` | after Phase B: STRK TEST3100 sku is `test_3100`, £50, category Test |

---

## 5. Implementation order (one worker, sequential, tests after each step)

Each step ends with the targeted tests green and a short log line in `plans/2026-12-16-…-worklog.md`. Step 5.1 is required first because 5.2 and 5.3 change the same function.

5.1 **Rider pool.** Rewrite `restaurant_set_mode` to the 3-arg signature with the rider rules (3.1.1 steps 7 and 10). Rewrite `shared_test_riders.sql`. Change the Python/`ordelo_env`/YAML plumbing (3.7). Rider SQL tests 1-4 and 8. Run `pytest tests/ordelo_env tests/ordelo/test_restaurant_mode.py`.

5.2 **TEST3100.** Upsert in `restaurant_set_mode` (3.1.1 step 9) and the one-off normalise script (3.6.2). Tests 7 and the intake P0C02 test. `core/menus.sql` notes. Read-only check of the 3.11 readers.

5.3 **Per-`rest_ref` testers.** New `tester_membership.sql`, projection change, `no_testers`, drops, `admin_memberships`/`admin_roster_status` key kept, seed script and drop script, `admin_roster.py`, `rest_update.py`, fakes, all tests in 3.9, then tests 5 and 6.

5.4 **Docs and skills** (section 4). Run `python scripts/datamodels/build_guide.py`.

5.5 **Full offline gate** (section 6, Phase A). Write the report.

---

## 6. Verification loop

### Phase A: offline and isolated (worker; no production access)
```bash
cd /Users/basavaraj/bloop/OrdeloAgent
source .venv/bin/activate && export PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1
# isolated Postgres (ordelo-sql-test-db skill): port 5544, never Supabase
export PGTEST_DIR="$HOME/.cache/ordelo-pgtest" PGTEST_PORT=5544
export ORDELO_TEST_DB_URI="postgresql://postgres@localhost:$PGTEST_PORT/postgres"
pg_ctl -D "$PGTEST_DIR" -o "-p $PGTEST_PORT -c listen_addresses=localhost" -l "$PGTEST_DIR/server.log" -w start || true
pg_isready -h localhost -p $PGTEST_PORT

pytest tests/sql -q -p no:cacheprovider                       # whole SQL suite, not only touched files
pytest tests/ordelo tests/ordelo_env tests/scripts tests/utils_common/order_management tests/watomation/routers/test_delivery_hooks.py -q -p no:cacheprovider
pytest -q -p no:cacheprovider                                 # full suite
ruff check .
python scripts/datamodels/build_guide.py && git diff --stat ordelo_datamodels/ordelo-database-guide.md ordelo_datamodels/catalog.json
pytest tests/test_datamodels_standard.py -q -p no:cacheprovider   # 13-section header standard

# frontend contract check (no code change expected)
cd /Users/basavaraj/bloop/restaurant-frontend
NODE_OPTIONS=--no-experimental-webstorage npx vitest run app/sys-admin app/api/sys-admin
```
**Gate: no new failures compared with the baseline.**
- `release/15-dec` is dirty, so before launch the conductor runs the same Phase A commands on the untouched tree and saves `$RUN/phaseA_baseline.txt` (section 7.2).
- Any failure missing from the baseline is a regression. Every test this plan adds or changes must pass.
- Report pass/fail counts and the exact failing test names, labelled **isolated database**.

### Phase B: production apply (conductor only, after explicit owner approval)
Prepare the shell as in `docs/local-testing-runbook.md` §1. Apply through the database-operations skill. Use `BEGIN READ ONLY` for checks and `SET LOCAL` only.
0. Check that the INDI row is gone (`SELECT count(*) FROM restaurant_master WHERE rest_ref='INDI'` = 0) and no restaurant is in test mode.
1. Pre-checks (read only):
   - `SELECT proname FROM pg_proc WHERE prosrc ILIKE '%is_tester%'`: only the known functions;
   - `pg_depend` on `restaurant_admin.is_tester`: no views;
   - current modes;
   - the five TEST3100 rows (snapshot for rollback).
2. Apply `admin_roster.sql` (plpgsql `admin_roster_status`; the column stays until step 9), then `restaurant_admin/tester_membership.sql`. Run `scripts/restaurant_mode/2026-12-16_testers_seed.sql`. Check: one active tester row per `restaurant_master` row (10).
3. Apply `admin_membership.sql` and `restaurant_mode.sql`, then run `2026-12-16_testers_reproject.sql` (asserts every test-mode restaurant's roster comes from the **new** table). Run `NOTIFY pgrst, 'reload schema'`. Check that only the 3-arg `restaurant_set_mode` exists and grants are `service_role` only. From now on, run `python -m ordelo_env` only from the new checkout; it runs locally and is the only caller of `restaurant_set_mode`.
4. **Dispatch rule: backend deploy plus SQL, together.**
   - The deployed backend does not call `restaurant_set_mode`, but it does run the TEST3100 send-time filter (`delivery_hooks.py`, `test_order_dispatch.py`, `offer_reminders.py`).
   - The conductor prepares a commit or PR of the reviewed change set (only the files this plan touched, not the unrelated dirty files). The owner approves and merges it, and the owner deploys OrdeloAgent by the usual release route.
   - In the same window, apply `ordelo_datamodels/dispatch/job_create_dispatch.sql` (`get_available_riders`: dummy town, no overwatch).
   - Pre-check (read-only): no open TEST3100 dispatch is in flight (`delivery_dispatch` × `order_has_test_item`). Otherwise wait.
   - Post-check: `pg_get_functiondef('get_available_riders'::regproc)` has no `overwatch_list`, and the deployed app's version or commit matches.
5. Run `scripts/restaurant_mode/shared_test_riders.sql` (config only). Check: three rider rows unchanged (town and vehicle as before).
6. Run `scripts/restaurant_mode/2026-12-16_test3100_normalise.sql`. Check: five rows normalised. Storefront for BNAT/CHAI/CRMS/CRDO/STRK (live) does **not** list TEST3100.
7. `python scripts/datamodels/drift_check.py`. Expect only the known pre-existing drift (memory `drift-check-local-limits`).
8. `python -m ordelo_env status --json`.
9. Run `scripts/restaurant_mode/2026-12-16_drop_is_tester.sql`. Re-run `drift_check`.

Rollback:
- steps 2-3: re-apply the 16 Dec committed versions of the three SQL files, then drop the new table;
- step 4: redeploy the previous backend release and re-apply the committed `job_create_dispatch.sql`;
- step 5: `DELETE FROM ordelo_config WHERE config_key='test_riders'` (owner approval needed for the delete);
- step 6: the commented rollback block in the normalise script;
- step 9 cannot be undone except by re-adding the column and re-flagging `754`. That is why it runs last.

### Phase C: live end-to-end loop (verify-test-order-local-setup skill)
**Production impact (owner sign-off needed):**
- While STRK or CRDO is in test, real customers cannot order there, because test mode refuses baskets without TEST3100.
- After C6 and C7, the three pool riders are in shift in Orpington and get real offers.
- C2 adds a real tester to production CRDO.

Agree a time window with the owner first. C9 undoes all of this.

Follow `docs/local-testing-runbook.md` §2-§5 (local OrdeloAgent on 3100, restaurant-frontend, Cloudflare hosts, `python -m ordelo_env apply --to test` for services), then the verify-test-order-local-setup skill. Use Chrome profile "10hith" and reuse the `tg-tab`/`wa-tab` tabs.

| Step | Action | Expected evidence (DB + UI) |
|---|---|---|
| C1 | `python -m ordelo_env apply --to test STRK` | `restaurant_master.STRK`: `mode=test`, `city=dummy`, `admins={447448440754}`. Three pool riders: `town=dummy`, `vehicle_type=car`, `is_in_shift=true`. STRK TEST3100 row normalised (£50, Test). Storefront shows TEST3100 under "Test". |
| C2 | Admin-tester negative: `admin-tester --rest-ref CRDO --phone <owner-picked> --set on`. That number is **not** in STRK's `admins`. Then `--set off` straight away. | `admin_testers('STRK')` excludes it. After cleanup, `admin_testers('CRDO')` is back to `754` only. |
| C3 | Place a TEST3100 × 1 delivery order (£50 clears the minimum), simulate payment | `food_order.payment_mode='test'`; Telegram kitchen alert reaches only 754 |
| C4 | Accept in Telegram, set pickup time | dispatch created with town `dummy`; offers only to pool riders in dummy (`delivery_dispatch` rows); no offer to an Orpington rider |
| C5 | Rider accepts, picks up, delivers (codes) | dispatch `completed`; tracking page "Delivered" |
| C6 | `python -m ordelo_env apply --to live STRK` | STRK live, regular admins, regular hours and city. Pool riders `town=Orpington`, `vehicle_type=bicycle`, `is_in_shift` **unchanged** from C5. TEST3100 hidden on the storefront. |
| C7 | Multi-restaurant rule: CRDO → test, STRK → test, then STRK → live | after STRK → live the pool is in Orpington **even though CRDO is still in test**. Then return CRDO → live. |
| C8 | `no_testers`: in the isolated DB only (do not empty a production list) | covered by Phase A |
| C9 | Restore routing: `python -m ordelo_env apply --to prod …` (runbook §7) and `status --json`. If the owner asks, take the pool riders off shift. | all services prod; STRK and CRDO **live**; no restaurant in test; no extra CRDO tester; pool rider shift state as the owner decided |

Record the order number, dispatch ids, and before/after rider rows (mask phone numbers to the last 3 digits) in the work log.

---

## 7. pi-rex launch (after the owner says go; not done yet)

### 7.1 Preflight (conductor)
```bash
rex __internal skill | head -50          # installed Rex guide; rex --version printed nothing on 16 Dec
rex list --json                          # pick session + anchor block explicitly
pi --version                             # 1.10.0 on 16 Dec
pi --list-models | grep -i terra         # confirm openai-codex/gpt-6.1-terra (Q3)
pi auth check --provider openai-codex --no-refresh --json   # expect status ready, authType oauth
```
Record billing as **ChatGPT subscription (OAuth)**. If it is not `ready`, hold the launch and report.

### 7.2 Baseline (protect unrelated work)
```bash
cd /Users/basavaraj/bloop/OrdeloAgent
RUN=/private/tmp/claude-501/-Users-basavaraj-bloop-OrdeloAgent/bcc0beb5-6310-4c1a-85d6-093cb42e943d/scratchpad/runs/test-mode-v2
mkdir -p "$RUN" && chmod 700 "$RUN"
git rev-parse HEAD > "$RUN/base_head.txt"
git diff > "$RUN/baseline.patch"; git status --short > "$RUN/baseline_status.txt"
# Phase A on the untouched tree -> failures that already exist
{ pytest -q -p no:cacheprovider; ruff check .; } > "$RUN/phaseA_baseline.txt" 2>&1 || true
```
The worker edits in place on `release/15-dec`. A worktree is not used because the uncommitted rider/visibility work in 2.2 is the starting point. The reviewer diffs against `baseline.patch`.

### 7.3 Worker record (private, `$RUN/attempt-1.json`)
| Field | Value |
|---|---|
| task_id | `test-mode-v2-impl` |
| route | `non_routine_implementation` (owner-named model overrides catalog preference) |
| harness / model / effort | Pi, `openai-codex/gpt-6.1-terra`, `--thinking medium`, `--tools +codemode` |
| cwd | `/Users/basavaraj/bloop/OrdeloAgent` (read-only access to `../restaurant-frontend`, `../restaurant-agents`) |
| file ownership | everything in section 3 and 4. **Not:** `migrations/`, unrelated modified files, generated guide (only via `build_guide.py`) |
| allowed | edit files, run Phase A commands, local Postgres on 5544 |
| forbidden | any Supabase/production connection, `ordelo_env apply`, `git commit/push`, deleting rows, editing `agent-desktop` |
| time limit | 3 h; checkpoint report after each of 5.1, 5.2 and 5.3 |
| deliverables | code + tests + docs, `plans/2026-12-16-…-worklog.md`, final report (done/partial/blocked, file:line evidence, test counts, open issues) |

### 7.4 Launch command (finite JSON job)
```bash
skill_dir=/Users/basavaraj/.claude/plugins/cache/10hith-skills/pi-rex/983074a3aa9f/skills/pi-rex
prompt_file="$RUN/brief.md"   # = Appendix A below, plus this plan's path
rex split -s "$rex_session" -b "$anchor" --focus=false --keep-open --json \
  --cwd /Users/basavaraj/bloop/OrdeloAgent --label test-mode-v2-impl -- \
  sh "$skill_dir/scripts/run_worker.sh" test-mode-v2-impl "$RUN/impl" -- \
  pi --model openai-codex/gpt-6.1-terra --thinking medium --tools +codemode \
     --session-id test-mode-v2-impl --mode json \
     "@$prompt_file" "Complete the assignment in the attached brief."
```
Monitoring:
- Poll `$RUN/impl/exit`. A missing file means the outcome is unknown, not failed. Check the Rex pane before relaunching.
- Parse the JSONL for the final assistant error.
- Check that the effective model in the events is `gpt-6.1-terra`. Stop if it differs.
- Follow-ups reuse `--session-id test-mode-v2-impl` in the same cwd. Never use `--continue`.

### 7.5 Review worker (after the impl report)
- task_id `test-mode-v2-review`, route `result_validation`, an independent model family. Sonnet runs on the Claude subscription through native Claude Code in Rex (pi-rex `references/claude.md`).
- Tools are read-only, plus running Phase A.
- Brief:
  - diff the current tree against `baseline.patch`;
  - check every rule in section 1 against the code and tests;
  - check the drops, grants and `REVOKE`;
  - check the 13-section headers and the cross-references both ways;
  - re-run Phase A and report findings.

The conductor fixes small findings directly, then runs Phase A itself before asking the owner for Phase B.

---

## Appendix A: worker brief (copy into `$RUN/brief.md`)

> You are implementing `plans/2026-12-16-test-mode-testers-test-item-rider-pool.md` in `/Users/basavaraj/bloop/OrdeloAgent`. Read the plan fully, then `CLAUDE.md`, `agents.md` (the ordelo_datamodels SQL standard), `.claude/skills/ordelo-sql-test-db/SKILL.md` and `docs/restaurant-mode.md`.
>
> Do sections 5.1 → 5.2 → 5.3 → 5.4 → 5.5 in order. After each, run the targeted tests and add a dated entry to `plans/2026-12-16-test-mode-testers-test-item-rider-pool-worklog.md`. Section 1 is the source of truth for behaviour. Section 3 lists the files and lines to change. Re-read each file first, because line numbers drift.
>
> Hard rules:
> - Never connect to Supabase or any non-local database. SQL tests only against `ORDELO_TEST_DB_URI` on localhost:5544.
> - Never run `ordelo_env apply`, `git commit` or `git push`.
> - Do not revert, reformat or stage files you did not need to change. The tree has unrelated uncommitted work (`git status`).
> - Do not edit `ordelo_datamodels/migrations/`, `ordelo-database-guide.*` or `catalog.json` by hand (use `scripts/datamodels/build_guide.py`).
> - Supabase calls in `async def` go through `asyncio.to_thread`.
> - Keep the `is_tester` key in `admin_memberships()` and `admin_roster_status()` output (now per `rest_ref`).
> - `restaurant_set_mode` becomes `(text, text, text)`. The SQL file must `DROP FUNCTION IF EXISTS` the old `(text, text, jsonb, text)`.
> - The one-off scripts use one transaction and `SET LOCAL` only.
> - If a menu reader in 3.11 does not filter `menu_hidden_keys()`, or a decision is not covered by the plan, stop and report instead of guessing.
>
> Finish with Phase A (section 6) showing no new failures compared with `$RUN/phaseA_baseline.txt`, and all new or changed tests passing. Final report:
> - status (done/partial/blocked);
> - per-step changes with file:line;
> - test commands and pass/fail counts (labelled isolated database);
> - the `test_restaurant_mode_migration_sql.py` decision;
> - the 3.11 findings;
> - anything left for the conductor.
