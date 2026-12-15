# Runbook: onboarding a web-only restaurant

Last verified 2026-12-15 (CHAI).

For an Ordelo web storefront without a WhatsApp agent or restaurant-agents app. The worked example is [CHAI](../plans/onboard-chai-plan.md), with its [reviewable bundle](../notebooks/db_queries/restaurant_queries/onboarding_chai/); [CRDO](../plans/onboard-crdo-plan.md) is historical secondary evidence, not a template of current defaults. Confirm owner approval for each live write, upload, test and deployment. Mask phone numbers in all output. For a WhatsApp restaurant also inspect `notebooks/db_queries/restaurant_queries/onboarding_new_restaurant.sql` and the agent setup.

## Inputs and gates

Agree the four-character uppercase ref and lowercase slug, town, name, public phone, email, unique nullable rest_id, address and coordinates; weekly hours and cutoffs, commission, fulfilment modes, pickup and timeout settings, acceptance policy, regular admins, branding, menu, prices and offers. Confirm image reuse rights. For delivery confirm pricing quotes and rider coverage. Verify menu service support and deployed payment configuration before launch: the live `payment` service may fall back to ELAS for an unknown restaurant, misdirecting funds; `wrenPayment` is the test service and uses its test destination. Verify deployed mappings and return URLs, not merely checkout code. See [test-orders.md](test-orders.md).

Only an exact `TEST3100` item selects test payment for a new order, and test delivery offers go only to eligible overwatch riders. Restaurant test mode rejects ordinary baskets; in live mode an ordinary accepted basket uses live payment. A URL parameter or unpausing does not select test payment.

## Database and menu

Use the [database-operations skill](../.claude/skills/database-operations/SKILL.md) environment, read actual live schema and prepare standalone SQL statements with `RETURNING` or verification SELECTs. CHAI's files were each run as one transaction by a small psycopg runner using `config.pg_setting.pg_settings.db_uri`; do not print credentials or unmasked phones. Start with read-only collision, schema, existing rows and dependency checks. The pause flag fails open on lookup failure: verify it at the deployed endpoint, not just in SQL.

| Order | CHAI bundle | Purpose |
|---|---|---|
| 1 | `00_preflight_readonly.sql` | Check identifiers, schema, configuration and dependencies. |
| 2 | `mirror_images.py --apply` | Mirror approved images before seed; see pipeline below. |
| 3 | `01_ordelo_config_chai_keys.sql` | Eight keys, including `CHAI_WEB_ORDERING_PAUSED=true`, before restaurant insertion. |
| 4 | `02_restaurant_master.sql` | One INSERT, not an upsert. |
| 5 | `core/menus.sql`, `menu_seed.sql`, `menu_verify.sql` | Create, seed and verify the menu. |
| 6 | `03_test_mode.sql` | Optional authorized test window: enter test mode after menu creation; separately unpause and verify. |
| 7 | `04_go_live.sql` | Explicitly restore live mode, verify the result, then unpause when approved. |
| 8 | `99_rollback.sql` | Pause first; check orders, memberships and all other dependencies. Any deletion requires separate explicit approval. |

CHAI's approved execution mirrored 66 objects to `s3://ordelo-restaurants/chai_menu/` (public GET 200), inserted the eight keys, inserted the restaurant, created the table, seeded 93 rows and verified them. The INSERT returned `live` and triggers seeded regular hours, city and three memberships. The owner skipped 03; 04 returned `same_mode` for the live transition, then set the pause false. These database facts do not prove code is deployed or the storefront ready.

The first `restaurant_master` INSERT supplies `public_phone` (the restaurant's public number, shown in the Ordelo WhatsApp chat; never an admin's number), `admins`, `service_hours_json` and `city`; `mode` defaults to live, with `mode_since`. Triggers seed `regular_hours_json`, `regular_city` and regular admin memberships. `admins`, `service_hours_json` and `city` are effective projections; never re-upsert them. Later use `admin_membership_add`/`admin_membership_remove` or the sys-admin page for regular members, and `sysadmin_restaurant_save` or the appropriate settings writers for city and hours. In test mode hours/city edits are temporary; use live or closed to change regular values. See [restaurant mode](restaurant-mode.md).

Choose explicitly between copying another restaurant's **regular membership** and choosing its current effective projection. The latter may be global testers when the source is in test mode. CHAI's owner chose STRK's then-current effective admins (three global testers), to replace via membership RPCs or sys-admin after go-live. For manual acceptance verify Telegram phone linking, enabled destinations and `admin_roster`, then test actionable cards. `auto_accept=true` bypasses the manual confirmation timeout; with manual acceptance, `TIMEOUT_ACTION=decline` declines unanswered orders after the configured confirmation time. Check alert offsets fit inside that window.

| Per-restaurant key | Behavior / example |
|---|---|
| `_WEB_ORDERING_PAUSED` | true blocks new web orders; missing is not paused. |
| `_WEB_MAX_DISCOUNT_PERCENT` | Match frontend `ordeloOffers`; CHAI uses 5%. Audit floor is `discounted_price` when set, otherwise `price`. Missing key means 0% (`monitoring.py`), so any storefront offer would flag every order. |
| `_DEFAULT_DELIVERY_PICKUP_TIME`, `_DEFAULT_COLLECTION_PICKUP_TIME` | Per-mode pickup defaults, otherwise global defaults. |
| `_DELIVERY_TIMEOUT_TIME` | Dispatch timeout; global fallback, then 10 minutes. |
| `_RESTAURANT_CONFIRMATION_TIMEOUT_TIME` | Manual confirmation timeout; STRK example 2 minutes. |
| `_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION` | Missing defaults to accept; choose decline deliberately for manual acceptance. |
| `_TGRAM_ORDER_ALERT_OFFSETS_SECS` | STRK example `0,10,25,40,60,80,95,105,115` seconds; last offset below timeout. |
| `_APP_URL` | Omit for web-only: Python callers can raise; SQL callers skip missing URLs. |

Prefix each key with `{REF}`. CHAI leaves menu `discounted_price` NULL for the owner to set later using [ordelo-menu-refresh](../.claude/skills/ordelo-menu-refresh/SKILL.md); this is separate from its 5% storefront offer.

### Capture and mirror

Capture and validate Deliveroo data with the deliveroo-menu-downloader skill, review item availability, prices, addon limits and image rights, then adapt CHAI's `build_menu_seed.py`, `image_manifest.csv` and `mirror_images.py` to the new restaurant. Generate a reviewed seed and manifest; mirror images before applying the seed. CHAI uses the owner-chosen prefix `chai_menu/` (older restaurants use `<ref>/`) with `<id>-<sku>.jpg` keys, `image/jpeg` and public cache headers; do not hotlink Deliveroo. From the CHAI bundle directory the actual upload command was:

```sh
uv run --no-project --with boto3 --with pillow --with requests python mirror_images.py --apply
```

Review existing keys and verify public GETs. For the hero, obtain `props.initialState.menuPage.menu.header.image.url` from Deliveroo page data, strip its query to fetch the original, resize to 1920 px and upload as `<prefix>/hero.jpg`; use the S3 URL in frontend configuration. Respect source permissions and inspect cropping. CHAI's capture had 28 items without source images; don't assume every menu item has one.

Add the new table to authoritative `ordelo_datamodels/core/menus.sql` as well as the bundle's create script; adapt branch defaults and compare the actual schema, not just `CREATE TABLE IF NOT EXISTS`. Run `python scripts/datamodels/build_guide.py` to regenerate `catalog.json` and the Markdown/HTML database guides, then `python scripts/datamodels/drift_check.py` after authorized live changes. Drift check requires `ORDELO_LIVE_DB_URI` and a **local disposable** `ORDELO_TEST_DB_URI` (CHAI used port 5544, not 5432); it failed locally on pgvector, so CHAI's menu columns were compared manually with `information_schema` instead. That comparison is not a full drift check.

## Code registrations and deployment

On the coordinated `feat/onboard-chai` branches CHAI needs:

- OrdeloAgent `utils_common/web_ordering/common.py::RESTAURANTS` and `tests/utils_common/web_ordering/test_web_contract.py`; `config/environments.yaml` and `tests/ordelo_env/test_cli.py` for mode CLI; shared menu DDL and generated guide above. Restaurant-scoped availability checks reject unregistered refs, not necessarily every `/web/*` endpoint.
- restaurant-menu-manager `internal/storage/repository.go` to resolve the menu.
- restaurant-frontend `config/restaurants.ts` (S3 `heroImage`, `webOnly`, matching `ordeloOffers`), `config/storefronts/<slug>.json` and `index.ts`, and `e2e/visual.spec.ts`. Run `npm run check:storefronts`, relevant tests, lint and build.

Backend town must match frontend primary town. Eligibility determines the town from eligible requested restaurant results; inspect overlapping postcode coverage and `utils_common/web_ordering/availability.py`, rather than assuming the first restaurant in the entire registry decides it. Web-only needs no restaurant-agents change.

Deployments are manual and require owner approval: backend `./build_push_deploy_dimage.sh` builds and pushes to ECR; confirm App Runner's auto-deploy setting or initiate its rollout. Frontend uses AWS Amplify; confirm production branch/build. Menu manager `./deploy.sh` builds a ZIP, then upload it through the Lambda console. Verify each deployed version and health. Registry and menu-manager support must be deployed before the storefront can show the restaurant; paused DB rows alone do not register it. DB rows may precede deployment, but an INSERT defaults to live, so retain and verify the pause and control visibility.

## Launch checks

1. Verify live/test payment, menu API, quote/rider coverage, pause and Telegram admin linking. Test mode is `restaurant_set_mode('{REF}','test')` after the menu exists; mode machinery uses `restaurant_menu_table` to add TEST3100. Verify the RPC result and test item; unpausing alone is not a test window.
2. If authorized, run collection and delivery test baskets containing exact TEST3100, verify test payment/capture, rider eligibility, admin actions, timeout, status and pause; re-pause. Test mode refuses ordinary baskets. Skipping tests is an explicit owner decision, not proof of readiness.
3. Confirm regular roster and operational settings, explicitly set `live`, check the result and unpause only at the agreed launch. Mode projection queues backend and optional agent cache resets; also reset frontend cache. Check actual hosts because caches are process-local; flags cache 60 seconds and RestaurantMaster normally one hour. See [restaurant mode](restaurant-mode.md) for reset details.
4. For an off switch set `{REF}_WEB_ORDERING_PAUSED=true`, verify the deployed endpoint, and assess mode/other controls if the flag lookup fails. No destructive rollback without approval and dependency checks.
