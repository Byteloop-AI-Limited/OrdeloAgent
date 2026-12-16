# The Chai Place (CHAI) onboarding: web only

> 16 Dec 2026: `{REF}_WEB_ORDERING_PAUSED` and `webOrderingEnabled` were removed; mode `closed` is the per-restaurant stop and new restaurants are inserted closed, then switched to test (plans/remove-web-ordering-gates.md).

Prepared 2026-12-15. **Approved 2026-12-15 (D1–D9); implementation in progress.**
Bundle (to be written): `notebooks/db_queries/restaurant_queries/onboarding_chai/`.
Research: three read-only workers (`openai-codex/gpt-6.1-terra`, medium) on 2026-12-15 — codemap, live DB (read-only
`BEGIN READ ONLY`), Deliveroo capture. The live facts below are a snapshot from that run.

## 1. Inputs

### From the owner

| Field | Value |
| --- | --- |
| rest_ref / slug / menu table | `CHAI` / `chai` / `public.chai_menu` (not created). `rest_id` `CHAI01` (STRK01/CRDO01 pattern) |
| Name | The Chai Place |
| Address | 190 High St, Orpington, BR6 0JW → `house_number '190'`, `street_name 'High Street'`, `postcode 'BR6 0JW'` |
| Town / regular city | `orpington` (frontend + backend registry) / `Orpington` |
| Public phone | 01689497910 (`restaurant_master.public_phone`, registry `phone`, frontend `contactPhone`) |
| lat / lon | 51.377483587715574, 0.10017412883614174 |
| Regular hours (London) | Mon closed; Tue–Thu 10:00–21:00; Fri–Sun 10:00–22:00 |
| Deliveroo | https://deliveroo.co.uk/menu/London/orpington/the-chai-place |
| S3 prefix | `s3://ordelo-restaurants/chai_menu/` (exists, empty marker only) |
| Config and admins | "Similar to STRK, including admins" |
| `WEB_MAX_DISCOUNT_PERCENT` | default |

`service_hours_json` / `regular_hours_json`:

```json
{"mon": [], "tue": [["10:00","21:00"]], "wed": [["10:00","21:00"]], "thu": [["10:00","21:00"]],
 "fri": [["10:00","22:00"]], "sat": [["10:00","22:00"]], "sun": [["10:00","22:00"]]}
```

(`[]` means closed all day: `utils_common/web_ordering/availability.py:52-60`.)

### Live facts (read-only, 2026-12-15)

- **CHAI is free:** no `restaurant_master` row for `CHAI`/`CHAI%` rest_id, no `CHAI_%` config, `to_regclass('public.chai_menu')` is NULL.
- **STRK is in `test` mode** (since 2026-12-12), and so is CRDO. That means STRK's `admins`, `service_hours_json` and `city` columns hold
  the *test projection* (3 global testers, 24 h, `dummy`). The real roster is STRK's **regular membership: 1 active member, Telegram-linked**.
- **STRK operating values:** `auto_accept=false`, `collection_commission=0.1`, cutoffs 15/15, stale threads 10.
- **STRK config:** pickup 30/30, `DELIVERY_TIMEOUT_TIME=5`, `RESTAURANT_CONFIRMATION_TIMEOUT_TIME=2`,
  `RESTAURANT_CONFIRMATION_TIMEOUT_ACTION=decline`, `TGRAM_ORDER_ALERT_OFFSETS_SECS=0,10,25,40,60,80,95,105,115`,
  `WEB_MAX_DISCOUNT_PERCENT=5`. (The CRDO plan's "auto_accept true / timeout 3" values are stale.)
- **RPC signatures:** `restaurant_set_mode(p_rest_ref, p_mode, p_riders jsonb DEFAULT '[]', p_by)`,
  `admin_membership_add(p_rest_ref, p_phone, p_name, p_by, p_position)`,
  `admin_membership_remove(p_rest_ref, p_phone, p_by)`, `sysadmin_restaurant_save(p_rest_ref, p_payload, p_by)`.

### Deliveroo capture (scratchpad, 2026-12-15)

- **Size:** 14 categories, 93 items, 6 option groups, 24 options. The validator passed. No items out of stock. No discounted prices.
  28 items have no image.
- **Hero:** `https://rs-menus-api.roocdn.com/images/67646159-c12b-442b-a3a3-122dd50fb025/image.jpeg`, 2880×1620, 1.3 MB.
  Downloaded to `…/scratchpad/chai-research/deliveroo/hero.jpeg`. **No logo** was found on the page.
- **Files:** CSVs (`menu_items`, `option_groups`, `options`, `crawl_log`) are in the same scratchpad folder. Copy them into the bundle's
  `deliveroo/` folder before the scratchpad is cleared.

## 2. Decisions (owner, 2026-12-15)

| # | Decision |
| --- | --- |
| D1 | `CHAI_WEB_MAX_DISCOUNT_PERCENT=5` and frontend `ordeloOffers` 5% (same as STRK/CRDO) |
| D2 | `price` = Deliveroo list price, `discounted_price` NULL; owner sets discounted prices later |
| D3 | First INSERT `admins` = the 3 global testers (STRK's current effective `admins`); owner replaces them after go-live via membership RPCs / sys-admin page |
| D4 | Operating values = STRK live: `auto_accept=false`, commission 0.1, cutoffs 15/15, stale threads 10; config pickup 30/30, dispatch 5, confirmation 2, action `decline`, STRK alert offsets |
| D5 | Images under the owner's prefix `chai_menu/`: `<n>-<sku>.jpg` and `hero.jpg` (resized ~1920 px). S3 URLs in the seed, no Deliveroo hotlinks; 28 items keep `image_link` NULL; frontend `logo` unset |
| D6 | **Go live in this run**: end state mode `live`, `CHAI_WEB_ORDERING_PAUSED=false`. No release gates (G1–G4 dropped); the test-mode TEST3100 smoke is optional. Note: live payment-service has no checked-in CHAI mapping (unknown ref → ELAS fallback); CHAI behaves as STRK/CRDO do today |
| D7 | Menu manager: register `chai` → `chai_menu` |
| D8 | `rest_email` = hello@thechaiplace.uk |
| D9 | Work on `feat/onboard-chai` worktrees from `origin/dev`: `../OrdeloAgent-chai`, `../restaurant-frontend-chai`, `../restaurant-menu-manager-chai` |

## 3. Codemap

| # | Area | File (repo) | Change for CHAI |
| --- | --- | --- | --- |
| C1 | `restaurant_master` schema (authority) | `ordelo_datamodels/core/restaurant_master.sql:89-126` | Read only. Columns: `rest_ref` (PK), `rest_id`, `rest_name`, `rest_email`, address columns, `lat`/`lon`, `admins`, `service_hours_json`, `city`, cutoffs, `collection_commission`, `auto_accept`, `rest_stale_active_threads_minutes`, legacy start/end, **`mode`, `mode_since`, `regular_hours_json`, `regular_city`, `public_phone`**. `admins`/`service_hours_json`/`city`/`mode`/`mode_since` are projections protected on UPDATE |
| C2 | Mode triggers and RPC | `ordelo_datamodels/restaurant_admin/restaurant_mode.sql:140-207` (insert triggers seed regular hours, city and memberships), `:303`/`:366-388` (`restaurant_set_mode`, TEST3100 insert via `restaurant_menu_table`) | Read only. The first INSERT defaults to `live` |
| C3 | Menu-table resolver | `ordelo_datamodels/ordering/menu_item_visibility.sql:81-88` | None: dynamic `lower(ref)||'_menu'` |
| C4 | Memberships / roster | `ordelo_datamodels/restaurant_admin/admin_membership.sql:42-64`, `admin_roster.sql` | Used to read STRK's regular member and verify CHAI's roster/link |
| C5 | Settings writers | `ordelo_datamodels/restaurant_admin/restaurant_settings.sql`, `restaurant_service_hours.sql` | Only for later edits (never re-upsert `restaurant_master`) |
| C6 | Config readers | `availability.py:198,258` (PAUSED) · `monitoring.py:75-83` (MAX_DISCOUNT) · `resolve_initial_restaurant_acceptance.sql:60-112` (pickup) · `delivery/process_delivery.sql:115` (dispatch timeout) · `restaurant_confirmation_policy.sql:53-66` (confirmation time, action) · `telegram/t_order_alerts.sql:553-619` (offsets) | Insert the 7 `CHAI_*` keys (D1/D4). **No `CHAI_APP_URL`** (`config/params.py:90-131` raises if called; stale-thread job skips) |
| C7 | Menu DDL (authority) | `ordelo_datamodels/core/menus.sql` (`crdo_menu` at :252-280) | **Add `public.chai_menu`** in CRDO's shape: `branch_link` default = CHAI Deliveroo URL, `branch_name` `Orpington`. Update the header (C-sections) → `scripts/datamodels/build_guide.py` |
| C8 | Web registry | `utils_common/web_ordering/common.py:10-18` (`RESTAURANTS`) + docstring | `"CHAI": {"town": "orpington", "phone": "01689497910"}` |
| C9 | Registry tests | `tests/utils_common/web_ordering/test_web_contract.py:33-71` | Add the CHAI contract/eligibility assertion |
| C10 | Availability / checkout | `availability.py:142-198,240-258,431-476`, `web_checkout.py:113-132` | Read only. Town must equal frontend `towns[0]` (`orpington`) |
| C11 | Price audit | `monitoring.py:32-89`, `ordering/job_web_price_audit.sql` | None (needs `chai_menu` to exist; floor = `discounted_price` else `price`) |
| C12 | Env CLI | `config/environments.yaml:65-80` (STRK/CRDO blocks), `tests/ordelo_env/test_cli.py` | Add a `CHAI` block (rest_ref, riders shared like CRDO) so `python -m ordelo_env` can switch modes. Update the test if it lists refs |
| C13 | Cache | `watomation/fapp_ordelo_agent.py:367-399` | `POST /internal/cache/reset?rest_ref=CHAI` after roster/mode changes (mode projection queues it) |
| C14 | Menu manager (Go) | `../restaurant-menu-manager/internal/storage/repository.go:14-22,40-43,71-74` | `"chai": "chai_menu"`; `go build ./... && go test ./...` |
| C15 | Frontend config | `../restaurant-frontend/config/restaurants.ts:256-305` (STRK/CRDO entries), `:105-106` (`logo`, `heroImage`) | `chai` entry: `name`, `tagline`, `apiName`/`orderApiName` `chai`, `contactPhone`, `towns: ['orpington']`, `webOrderingEnabled: true`, `webOnly: true`, `heroImage` = S3 hero URL, no `logo`, no `ordeloOffers` |
| C16 | Frontend storefront theme | `../restaurant-frontend/config/storefronts/index.ts:8-13`, `config/storefronts/crdo.json` | Add `chai.json` (modelled on `crdo.json`) and register it |
| C17 | Frontend tests | `app/api/web/address/route.test.ts`, `e2e/visual.spec.ts` (CRDO cases) | Add CHAI only if the lists enumerate restaurants. `npm run lint && npm run build` (vitest: `NODE_OPTIONS=--no-experimental-webstorage`) |
| C18 | Live payment (Go) | `../payment-service/internal/config/config.go:53-67,131-138,223-274` | **Gate G2:** an unknown ref falls back to ELAS. No STRK/CRDO mapping in the checkout (likely the AWS secret overlay). Do not change this without the owner |
| C19 | Test payment (Go) | `../wren-payment-service/internal/config/config.go:57-71`, `wren.go:8-56` | None: every ref uses the Wren test account; TEST3100 orders work in test mode |
| C20 | Telegram admin link | `docs/telegram-layer.md:375-405`, `telegram/t_order_alerts.sql:245-315` | Verify CHAI's member appears linked and Telegram-enabled in `admin_roster` (they already are for STRK). Without that, manual + `decline` declines every order |
| C21 | restaurant-agents | — | None (web-only) |

## 4. Implementation steps

Workers: pi-rex, `openai-codex/gpt-6.1-terra` medium, one per disjoint file set. The conductor applies SQL and runs integration
checks. Branches: OrdeloAgent `feat/onboard-chai` from `dev` (not `feature/wa-support`); `feat/onboard-chai` in
restaurant-frontend and restaurant-menu-manager.

### S1 — Bundle + menu assets (worker A; files: `onboarding_chai/**` only)

1. Copy the scratchpad CSVs into `onboarding_chai/deliveroo/` and `hero.jpeg` into `onboarding_chai/assets/`.
2. Write the SQL files as standalone statements with `RETURNING` and verification SELECTs; no `BEGIN`/`DO`:
   - `00_preflight_readonly.sql`: collisions, STRK regular membership (`restaurant_admin_membership WHERE rest_ref='STRK' AND removed_at IS NULL`), STRK keys, `to_regclass`.
   - `01_ordelo_config_chai_keys.sql`: `CHAI_WEB_ORDERING_PAUSED=true` plus the 6 D4 keys, `ON CONFLICT (config_key) DO NOTHING`. Config goes **first** so the pause exists before the row.
   - `02_restaurant_master.sql`: a single INSERT with `admins` = `ARRAY(SELECT phone FROM membership … ORDER BY position)`, `public_phone`, `service_hours_json`, `city 'Orpington'`, D4 values. No `ON CONFLICT DO UPDATE`.
   - `core/menus.sql`: `chai_menu` DDL, the same text added to C7.
   - `menu_seed.sql`, from `build_menu_seed.py` (a copy of CRDO's, retargeted to CHAI): `chai_menu`, the source URL and date, S3 image URLs per D5, prices per D2.
   - `menu_verify.sql`: 93 rows, per-category counts, 28 NULL images allowed, SKU uniqueness, addons JSON shape.
   - `03_test_mode.sql`: `restaurant_set_mode('CHAI','test','[]',…)` and verification.
   - `04_go_live.sql`: verification only; mutations commented out.
   - `99_rollback.sql`: pause first; the destructive section is not executed.
3. Write `mirror_images.py`: download Deliveroo image originals and upload to `chai_menu/<n>-<sku>.jpg` with `head-object` skip-if-exists, `ContentType image/jpeg`, `CacheControl public, max-age=31536000`. Also resize the hero to `chai_menu/hero.jpg`. Default `--dry-run`.
4. Local check with the ordelo-sql-test-db skill: load 01, 02, `core/menus.sql`, seed and verify into the throwaway Postgres. A second seed run inserts 0 rows.

### S2 — Code (workers B and C in parallel; disjoint repos)

- **B (OrdeloAgent):** C7 menus.sql entry and header, C8, C9, C12. Run `pytest tests/utils_common/web_ordering tests/ordelo_env`, `ruff check .`, `python scripts/datamodels/build_guide.py`.
- **C (siblings):** C14 in restaurant-menu-manager; C15–C17 in restaurant-frontend. Run `go build/test`, `npm run lint && npm run build`.

### S3 — Apply live (conductor; authorised by the owner for SQL)

1. Run `00` and re-check the facts in §1.
2. Upload the images with `mirror_images.py` (dry-run first) and check a public GET on 2 item images and the hero.
3. Apply `01` (pause) → `02` (insert) → `core/menus.sql` → `menu_seed.sql` → `menu_verify.sql`.
4. Run `python scripts/datamodels/drift_check.py`. Expect known local noise only (see memory note on its local limits).
5. Check `admin_roster`: CHAI has 1 member, linked, Telegram enabled.
6. Apply `03_test_mode.sql`. Expect the result `ok` with TEST3100 in `chai_menu` and mode `test`. Reset the backend cache.

### S4 — Deploy (owner-approved step, not covered by the SQL authorisation)

Deploy order: menu manager → backend → frontend. Smoke checks:
- menu API `?restaurant_name=chai` returns 93+1 items.
- `/town/orpington` and `/town/orpington/chai` render with the hero.
- eligibility returns `ordering_paused`.

### S5 — Test window (verify-test-order-local-setup / ordelo-local-automatic-orders)

1. Set `CHAI_WEB_ORDERING_PAUSED=false`. Test mode refuses non-TEST3100 baskets.
2. Run one collection order and one delivery order with TEST3100. For each, check `payment_mode='test'`, the Telegram card reaches the CHAI admin, accept, decline, timeout→decline, Monday closed and the 15-minute cutoff.
3. Re-pause.

### S6 — Gates before go-live (not in this run)

- **G1:** a reachable Telegram admin (D3).
- **G2:** live payment-service maps CHAI to the correct Stripe account (otherwise ELAS gets the money).
- **G3:** pricing quote and rider cover from the CHAI coordinates.
- **G4:** image and photo rights, and a logo from the restaurant.
- **Go-live itself:** `restaurant_set_mode('CHAI','live')`, unpause, reset the cache.

### S7 — Update the onboarding guide (worker D, then conductor review)

Edit `docs/onboarding-web-only-restaurant.md`, `.claude/skills/ordelo-restaurant-onboarding/SKILL.md` and `references/onboarding.md`.
Make CHAI the worked example, replacing CRMS. Concrete edits:

1. **restaurant_master columns:** add `public_phone`, `mode`/`mode_since`, `regular_hours_json`/`regular_city`; say which columns are projections. Remove "public phone is not a column".
2. **First INSERT and later changes:** the first INSERT seeds regular hours, city and memberships, and the mode defaults to `live`. Later changes only through `admin_membership_*`, `sysadmin_restaurant_save` and the settings writers; never re-upsert.
3. **Copying another restaurant's roster:** read its regular membership, not its `admins` column (which holds testers in test mode).
4. **Test window:** it uses `restaurant_set_mode('X','test')`, which adds TEST3100 via `restaurant_menu_table`; unpausing alone is not a test window. Go-live must restore `live` explicitly.
5. **Admins:** replace "admins message the Ordelo WhatsApp number" with Telegram linking and an `admin_roster` check. Explain how `auto_accept`, `TIMEOUT_ACTION=decline` and the confirmation time interact.
6. **Key table:** update with live examples (confirmation 2, offsets list); add `TGRAM_ORDER_ALERT_OFFSETS_SECS`. `_APP_URL`: Python callers raise, SQL callers skip.
7. **Discount:** `WEB_MAX_DISCOUNT_PERCENT` must equal the frontend `ordeloOffers`. The audit floor is `discounted_price`, else `price`.
8. **Menu authority:** add the table to the shared `ordelo_datamodels/core/menus.sql`, run `build_guide.py`, then `drift_check.py`.
9. **Menu pipeline:** Deliveroo capture → `build_menu_seed.py` → S3 mirror (prefix, key naming, headers, no hotlinks) → hero resize → seed/verify.
10. **Registrations missing from the docs:** menu-manager `repository.go`, `config/environments.yaml`, frontend `storefronts/<slug>.json`.
11. **Payment gate:** live payment-service ELAS fallback versus the Wren test service; the mapping lives in deployed config, not the checkout.
12. **Cache reset:** mode projection queues it, plus the frontend cache.
13. **Rollback:** pause first; any delete needs explicit approval and a dependency check (memberships, orders).
14. **Wording fixes:** narrow "every `/web/*` call" and the "first deliverable restaurant's town" wording (`availability.py:431-476`).
15. **Fact-check:** refresh `plans/onboard-crdo-plan.md`'s stale "copied from STRK" note, or link to this plan.

Then mark §1 of this plan as executed with real outputs (masked).

## 5. Status

| Step | State |
| --- | --- |
| Research | done (2026-12-15) |
| S1–S3 | done: paused config, restaurant INSERT and 93-row menu applied and verified; 66 images mirrored |
| S4 code PRs / deploy | code PRs pending; deploy pending owner approval |
| S5–S6 | go-live SQL done: test window skipped by owner; live returned same_mode, then unpaused; deployed verification pending |
| S7 guide | updated 2026-12-15 |
