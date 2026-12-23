# Ordelo onboarding procedure

Last verified 2026-12-15 (CHAI).

Paths below are relative to the OrdeloAgent repository root unless stated otherwise. The [web-only runbook](../../../../docs/onboarding-web-only-restaurant.md) owns the CHAI worked example, image pipeline, execution and deployment gates.

## Sources and precedence

Read the relevant files before preparing a new restaurant:

| Source | Use |
| --- | --- |
| [CHAI onboarding plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/onboard-chai-plan.md) (git history) | CHAI decisions and status; distinguish restaurant-specific choices from reusable mechanisms. |
| `docs/onboarding-web-only-restaurant.md` | Current reusable runbook and execution facts. |
| `notebooks/db_queries/restaurant_queries/onboarding_chai/` | Worked bundle: 00 preflight, 01 config, 02 closed INSERT, menu capture/mirror/seed/verify, 03 test, 04 live, 99 rollback. CRDO is a historical secondary example. |
| `onboarding_crms/result_export.json` in that folder | Historical query output, not current database state or an instruction to restore those keys. |
| `ordelo_datamodels/core/menus.sql` | Authoritative schemas; add the new table here as well as in the bundle. |
| `utils_common/web_ordering/{common,availability,monitoring}.py`, `config/feature_flags.py` | Current registry, availability and price-audit contracts. |
| `docs/test-orders.md` and `utils_common/order_management/test_order_dispatch.py` | Current per-order payment selection and test rider eligibility. |
| `ordelo_datamodels/restaurant_master_pymodel.py`, `watomation/fapp_ordelo_agent.py` | Restaurant cache and `/internal/cache/reset` contract. |

As checked when this skill was created (2026-10-11), the CRMS plan/runbook and
exports contain conflicting generations of configuration. Current implementation
and current test-orders guidance take precedence; recheck them when using this skill:

- `WEB_ORDERING_ENABLED_REST_REFS`, the old rollout flags, restaurant-wide payment
  selectors, and `{REF}_WEB_DELIVERY_PAUSED` are retired. Do not generate them.
- Mode `closed` stops new orders on every channel. Empty `towns` keeps a restaurant unlisted.
- Only an accepted item named exactly `TEST3100` selects test payment for a new
  order. URL parameters, customer status and temporary restaurant windows do not.
  A normal basket uses live payment if accepted. Restaurant test mode refuses it.
- The CRMS SQL examples include `BEGIN`/`COMMIT` and a placeholder `DO` guard;
  generated manual SQL must follow the repository's standalone-statement preference.
- CRMS's timings, commission, admin numbers, town, branding, both-mode launch and
  historical branches are restaurant-specific choices, not automatic defaults.

## Collect the restaurant inputs

Record agreed values and unresolved decisions in the new plan:

- Uppercase `rest_ref` (current schema: four characters); lowercase slug/menu API
  identifier; channel (web-only or WhatsApp too); town; desired fulfilment modes.
- `rest_id` (unique, nullable; verify actual type/length), name, email, public phone,
  address components, postcode and confirmed latitude/longitude for pricing.
- Per-day service intervals, delivery/takeaway cutoffs (web enforces at least 15
  minutes), collection commission, manual versus automatic acceptance, admin
  WhatsApp numbers in international format without `+`, pickup defaults,
  dispatch/confirmation timeouts and stale-thread timeout. Test mode uses this restaurant's tester roster.
- Branding, supplied logo/hero URLs, offers and corresponding maximum discount.
- Menu source, item identifiers/SKUs, prices/currency, categories, descriptions,
  images, availability, dietary fields and the actual addon structure expected
  by the menu consumer. Separate schema creation from receipt of menu data.
- Payment account/payout destination, deployed test/live support, menu-service
  support, and delivery pricing/rider coverage where delivery is requested.

Do not borrow another restaurant's admins, Stripe destination or menu defaults. Insert the real admins; after insertion add the approved tester to this restaurant's tester membership. Test mode projects only that membership. Unconfirmed values stay open decisions.

## Generate the SQL bundle

Use a new `notebooks/db_queries/restaurant_queries/onboarding_{slug}/` directory.
Use actual confirmed identifiers and escaped literals; validate the slug before
forming a SQL table name. Do not blindly replace strings in historical SQL.

| File | Required work |
| --- | --- |
| `00_preflight_readonly.sql` | Check `rest_ref`/`rest_id` collisions, actual schema/constraints, existing restaurant keys, menu-table existence, and order/dependency history if resuming onboarding. Use `to_regclass`/catalog checks before issuing queries against a missing menu table. |
| `01_ordelo_config_{slug}_keys.sql` | Insert supported keys with verification. |
| `02_restaurant_master.sql` | Insert once with `mode = 'closed'`, real admins, hours and city. Use an `ARRAY['<REAL_ADMIN_PHONE>']::text[]` placeholder, refuse invalid phones with `admin_phone_digits(...) IS NULL`, and guard against an existing ref. Never put real admin numbers in files. |
| `core/menus.sql` | Create `public.{slug}_menu` from the current shared schema, adapting restaurant-specific defaults; add menu verification queries. |
| `menu_seed.sql` (when data is supplied) | Populate/import confirmed menu items using actual identifiers and consumer-compatible JSON. Establish the repeat-run strategy from real constraints; the reference schema has no primary/unique key. |
| `03_test_mode.sql` | After the row exists, add a tester: `python .claude/skills/ordelo-restaurant-update/scripts/rest_update.py admin-tester --rest-ref <REF> --phone 447448440754 --set on --by operator:NAME`. After the menu exists, switch closed to test with `python -m ordelo_env plan` then `apply --to test <REF>` (or `restaurant_set_mode('<REF>','test','<ref>-onboarding')`). This upserts the £50 TEST3100, projects this restaurant's testers and 24-hour/dummy place, and moves the shared pool. As raw SQL, select it `FROM restaurant_master WHERE rest_ref = '<REF>' AND mode = 'closed'` so a re-run never switches a live restaurant. |
| `04_go_live.sql` | Verify prerequisites, then use `ordelo_env plan` and `apply --to live <REF>`; check mode. Live refuses `no_members` without real admins. |
| `99_rollback.sql` | Primary action: `ordelo_env plan` and `apply --to closed <REF>`; check mode. Destructive removal needs explicit approval and dependency checks. |

Never generate a `result_export.json` as though queries ran. Save actual verified
output only after authorized execution, minimizing private information. Preserve
other restaurants' keys and global URLs.

### restaurant_master insertion

For a new insertion, inspect actual live schema and adapt these fields (the historical CRMS example predates `public_phone`):

```text
rest_ref, rest_id, rest_name, rest_email, public_phone, admins,
house_number, building_name, street_name, city, postcode, lat, lon,
rest_stale_active_threads_minutes, restaurant_start_time, restaurant_end_time,
service_hours_json, delivery_order_cutoff_minutes, takeaway_order_cutoff_minutes,
collection_commission, auto_accept, mode
```

Explicitly set `mode` to `closed` in the first INSERT (the default is live). Inserting directly in test then setting test again returns `same_mode` without adding TEST3100. It sets `mode_since` and seeds `regular_hours_json`, `regular_city` and memberships. Effective `admins`, `service_hours_json` and `city` are projections; do not directly update or re-upsert them. `public_phone` (defined in `core/restaurant_master.sql`) is the public number shown to customers, never an admin number.

`service_hours_json` is the web contract, for example
`{"mon": [["11:00", "24:00"]], ...}` with actual intervals for each day.
The legacy start/end columns use an h.mm convention; do not substitute them for
the web schedule. Follow the evaluator for closed days, overnight periods and
London time. Verify the commission's stored units against its consumer.

### ordelo_config insertion

Adapt these supported CRMS keys after checking their current readers:

```text
{REF}_DEFAULT_DELIVERY_PICKUP_TIME
{REF}_DEFAULT_COLLECTION_PICKUP_TIME
{REF}_DELIVERY_TIMEOUT_TIME
{REF}_RESTAURANT_CONFIRMATION_TIMEOUT_TIME
{REF}_RESTAURANT_CONFIRMATION_TIMEOUT_ACTION   (decline for web-only: silence declines the order; default accept)
{REF}_TGRAM_ORDER_ALERT_OFFSETS_SECS   (keep the last offset below the timeout)
{REF}_WEB_MAX_DISCOUNT_PERCENT
```

Use `(config_key, config_value, description)` and update `updated_at` when changing existing keys. Match the ceiling to frontend `ordeloOffers`; audit floor is `discounted_price` if set, otherwise `price`. The current storefront offer is CHAI-only at 5%; new restaurants get no `ordeloOffers` and no `{REF}_WEB_MAX_DISCOUNT_PERCENT` key (or an explicit `0`) unless the owner approves an offer. CHAI leaves `discounted_price` NULL pending owner pricing; menu `discounted_price` remains separate from the storefront offer. STRK example: confirmation timeout 2 minutes, offsets `0,10,25,40,60,80,95,105,115`. Manual acceptance plus decline times out unanswered orders; auto-accept bypasses that policy. Omit `{REF}_APP_URL` for web-only: Python callers may raise while SQL callers skip missing URLs.

### Creating core/menus.sql and menu data

The shared `ordelo_datamodels/core/menus.sql` currently defines:

```sql
CREATE TABLE public.crms_menu (
    id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now(),
    title text,
    sku text,
    description text,
    availability text,
    price numeric,
    currency text DEFAULT 'GBP'::text,
    branch_link text DEFAULT 'https://www.creamscafe.com/our-stores/orpington/'::text,
    image_link text,
    branch_name text DEFAULT 'Orpington'::text,
    category text,
    discounted_price text,
    sub_category text,
    addons jsonb,
    sub_category_description text,
    dietary_requirements text
);
```

Read it again for drift. Add the table to shared `ordelo_datamodels/core/menus.sql`, run `python scripts/datamodels/build_guide.py`, and after authorized live changes run `python scripts/datamodels/drift_check.py` with live and disposable local test URIs. CHAI's local test DB was on :5544; pgvector blocked drift check, so menu columns were compared manually to `information_schema` instead. Generate the new table name and confirmed branch defaults,
or omit unconfirmed optional defaults. Do not carry over the Creams link or branch.
Do not invent identity generation, a primary key or `ON CONFLICT(id)`—none exists
in this source. If these are needed, reconcile with the actual importer and menu
service before proposing a constraint. `CREATE TABLE IF NOT EXISTS` alone does not
prove an existing table has the right columns: inspect and compare its schema.

Keep the `{slug}_menu` naming contract: the web price audit constructs this table
name from the backend registry and joins `lower(trim(title))` to product names.
Check nonempty titles/categories, valid currency/prices, item counts, unique
identifiers as required by consumers, duplicate normalized titles and addon JSON.
Duplicate titles are audited using their minimum price; review differences.
For exact `TEST3100` items, preserve normal quantity, price, modifications and
receipt entries; staff must not prepare the test item's food. Menu DDL alone does
not establish that the menu service supports the new restaurant.

## Backend, frontend and additional channels

- Add `{REF}: {"town": "{town}", "phone": "{public_phone}"}` to `utils_common/web_ordering/common.py::RESTAURANTS` and update `tests/utils_common/web_ordering/test_web_contract.py`. Restaurant-scoped availability rejects unregistered refs; not every `/web/*` route necessarily consults the registry. Register it in menu-manager `internal/storage/repository.go`. `python -m ordelo_env` and the System dashboard need no registration: they read restaurants from the database.
- In sibling `restaurant-frontend/config/restaurants.ts`, add the town if needed
  and restaurant entry with correct `apiName`, `orderApiName`, `towns`, branding,
  `contactPhone` and `webOnly: true` for web-only scope. Keep `towns` empty until the TEST3100 storefront rehearsal or launch; a non-empty `towns` lists it.
  Keep it discoverable by checkout and payment return pages. Add `config/storefronts/<slug>.json`, register it in `index.ts`, update `e2e/visual.spec.ts` and run `npm run check:storefronts`.
- Check the primary storefront and legacy `/restaurant/{slug}` redirect. Backend
  town must match the frontend primary town. Eligibility derives the town from eligible requested restaurant results: examine overlapping postcode coverage before
  changing towns; do not move existing restaurants just because CRMS moved BNAT.
- Web-only needs no restaurant-agents changes. If WhatsApp-agent onboarding is
  requested, inspect `notebooks/db_queries/restaurant_queries/onboarding_new_restaurant.sql`
  and the current restaurant-agents onboarding/deployment docs. Resolve app URL,
  runtime and Meta dependencies within that authorized scope; this web-only
  example does not prove their setup.

## Verify readiness and launch

1. Verify menu-service support and returned data against the new menu table.
   The frontend's `MENU_API_URL`/menu route resolves the upstream; test upstream
   separately from rendering. An unsupported restaurant response is a service gate.
2. Inspect deployed payment mapping and return URLs: live `payment` may fall back to ELAS for unknown refs, whereas test `wrenPayment` uses its test destination. Do not infer deployed support from a DB row. See `docs/test-orders.md`.
3. Verify requested delivery pricing from the confirmed restaurant coordinates,
   usable quotes and rider coverage, including normally eligible riders in town `dummy` for test
   deliveries after rollout. Unsupported requested modes block launch; agree a narrower launch
   scope rather than using the retired delivery-only pause.
4. Confirm mode is closed before registration. Keep `towns` empty until the TEST3100 rehearsal or launch. Deploy only when authorised; smoke-test the storefront, menu and redirects.
5. Run relevant existing backend web-ordering tests and frontend lint/build for
   changed code, using the local runbook's environment setup. Distinguish baseline
   failures from regressions. These checks do not replace service verification.
6. Use the local automatic-orders skill for authorized collection/delivery test
   orders containing exact `TEST3100`. Verify saved `payment_mode='test'`, Stripe
   checkout/capture/webhook alignment, admin acceptance/decline/timeout, order-page
   progress and hours/cutoff. After rollout test deliveries must reach normally eligible dummy-town riders. Test mode refuses ordinary baskets; switch to closed after the window if needed.
7. Before authorized go-live, confirm real admins can receive actionable messages,
   operational timeout, menu/discount audit and service evidence. Reset restaurant
   cache using the current `/internal/cache/reset` authentication/parameters after
   changing admins (RestaurantMaster normally caches an hour). Mode projection queues backend and optional agent resets; also reset frontend cache and check process-local hosts. Confirm Telegram linking and actionable cards via `admin_roster`; transport success is not confirmed delivery.
8. Explicitly switch to live mode at the agreed launch step. Deployments are manual: backend image push to ECR then confirm App Runner rollout; frontend via Amplify; menu-manager `deploy.sh` packages a ZIP for Lambda console upload. Backend registry and menu manager must be deployed before the storefront shows the restaurant. An actual live payment/order,
   refund, Meta change or deployment needs authorization for that action. Report
   exactly what was verified and any pending operational evidence.
