# Menu allergens with a legend (all restaurants, CHAI first)

Status: plan, not started. Date: 2026-12-16. Research: three gpt-6-luna (high) workers (frontend, menu API/data, backend/docs), reports checked by the conductor.
Base: both `restaurant-frontend` and `OrdeloAgent` were read on branch `release/15-dec`; all file:line citations refer to that checkout. menu-manager on `dev`.

## 0. Scope decision (owner, 2026-12-16): no menu-service change now

Build only the **frontend** now. The allergen data stays where it is: a trailing `Allergens: G, M.` at the end of each item's `description`, in a fixed format. The storefront reads that suffix, shows the chips and the key, and hides the raw text. This needs no change to menu-manager and no database schema change.

Now: **P1 + P5 (docs and skills)**. The design in §2 items 3–5 applies; item 5, the description parser, is the primary path, not a stopgap.

Deferred to the to-do list (`notebooks/toDo.md`): **P2, P3 and P4**, the structured `allergens` column, the menu-manager DTO field and the CHAI backfill. The menu-manager item DTO (`internal/domain/items.go:25-43`) drops unknown columns, so a structured field cannot reach the storefront without a Go change and a zip upload. Pick these up when allergen data needs to be queryable or editable, or when the description convention becomes a problem.

Data convention while deferred, for all restaurants:
- The format is `<description text> Allergens: <CODE>, <CODE>.`, using that restaurant's codes. Each code must appear in the restaurant's `allergenCodes` in `config/restaurants.ts`.
- If there is no prose, the description is just `Allergens: G, M.`.
- No suffix means not captured, so nothing is shown.
- `menu_verify.sql`-style checks: every suffix parses, and no unknown codes appear.

## 1. Problem

CHAI menu items show `Allergens: M, G.` at the end of the description, with no key to say what the codes mean. Allergens are only stored as text inside `description` (added on 2026-12-15 from the restaurant's PDF). No menu table has an allergen field, the menu API does not return one, and the storefront has no allergen component.

The same is needed for future restaurants, which may use different codes. CHAI's own PDF uses `S` = Soya and `SD` = Sulphites, so codes cannot be guessed from initials.

CHAI's legend, from the PDF: CE celery, C crustaceans, E egg, F fish, G gluten, L lupin, M milk, MO molluscs, MU mustard, N tree nuts, P peanuts, SE sesame, S soya, SD sulphites. These are the UK's 14 regulated allergens.

## 2. Target design

1. **Data.** Add a nullable `allergens text[]` column to every menu table that the menu API serves (9 tables). It holds **canonical UK-14 keys**: `celery, crustaceans, eggs, fish, gluten, lupin, milk, molluscs, mustard, tree_nuts, peanuts, sesame, soya, sulphites`. It never holds a restaurant's codes.
   - `NULL` means not captured.
   - `'{}'` means the restaurant confirmed the item has none of the 14.
   - A CHECK constraint limits the column to the 14 keys.
2. **API.** menu-manager adds `allergens` to its item DTO. The response shape is unchanged apart from the new optional key.
3. **Legend.** The legend is display data and lives in the frontend.
   - **Shared dictionary:** `lib/allergens.ts` defines the 14 keys in FSA order, with each allergen's full name and a default short code.
   - **Per-restaurant codes:** an optional `allergenCodes` map in `RestaurantConfig` (`config/restaurants.ts`) overrides the default codes for one restaurant. CHAI's map matches its PDF.
   - **No database storage:** no legend in `ordelo_config` or `restaurant_master`. Add that later only if owners need to edit legends themselves.
4. **UI (option A).**
   - **Cards:** each card shows a "Contains" row of short code chips, such as `M` and `G`.
   - **Chip names:** every chip carries the full name in `aria-label` and `title`. Hover is not the only way to read it.
   - **Item details:** the modal lists the full names, for example "Contains: Milk, Gluten".
   - **Allergen key:** a menu-level "Allergen key" `<details>` disclosure sits after the category nav and before the first category. It lists only the allergens present on this menu, as `M Milk`.
   - **Jump link:** the existing allergy notice (`StorefrontMenu.tsx:224-233`) gains a link to the key.
   - **Safety wording:** the key includes a line such as "Made in a kitchen that handles all 14 allergens. Ask the restaurant if you have an allergy."
   - **Missing data:** when `allergens` is `NULL`, nothing is shown. The UI never implies "allergen-free".
   - Allergens stay separate from `DietaryBadges` and the dietary filter.
5. **Transition fallback.** If `allergens` is absent, the frontend parses a trailing `Allergens: G, M.` from the description.
   - The parser matches only at the end of the description, maps restaurant codes to keys with that restaurant's code map, and strips the suffix from the displayed text.
   - Unknown codes are dropped and logged. A structured field, including `[]`, always wins.
   - This lets the frontend ship first and fix CHAI's display before the API and data change. It is removed after the CHAI backfill.
6. **Out of scope:**
   - Allergens on order lines, receipts, kitchen tickets or delivery. Order lines carry only `sku`, `product_name`, `quantity`, `price` and `modifications` (`web_checkout.py:55-62`, `create_food_order_with_items.sql:93-108`).
   - WhatsApp agents, which only send the storefront link (`rest_menu_wa_template.py:193-208`).

   See §8 for the at-delivery requirement.

## 3. Codemap

### restaurant-frontend (Next.js, Amplify)

| File | Role today | Change |
|---|---|---|
| `lib/allergens.ts` (new) | none | UK-14 dictionary (key, name, default code, order), `resolveCodes(config)` (config is key→code; build the inverse code→key map for the parser and reject duplicate codes), `parseAllergenSuffix(description, codeMap)` returning `{description, allergens, unknown}`, `legendFor(items, codeMap)` |
| `lib/allergens.test.ts` (new) | none | parser, mapping, precedence, unknown codes, description-only suffix → empty description |
| `types/menu.ts:16-29` | `MenuItem` (and `CartItem` extends it, `:31-58`) | add `allergens?: AllergenKey[]` |
| `lib/menuProjection.ts:63-108` | maps API rows to UI items (`description`, `dietaryRequirements`, `addons`) | map `item.allergens` (validate keys); otherwise use the suffix parser with `restaurantConfig.allergenCodes`; set the stripped description |
| `app/api/menu/route.ts:8-76, 117-137` | GET (storefront) and POST (WhatsApp branch) proxies, both call `projectMenuCategories` | none expected; check the new field survives `withoutHidden` (POST) |
| `config/restaurants.ts:106-160` (type), `:272-284` (CHAI) | `RestaurantConfig`, CHAI has `hideVegetarianFilter`, `webOnly` | add optional `allergenCodes?: Partial<Record<AllergenKey,string>>`; CHAI: `{soya:'S', sulphites:'SD', ...}` per the PDF |
| `components/ItemCard.tsx:155-164, 212-234` | description and `DietaryBadges` on compact and regular cards (its group is labelled "Dietary and allergen information") | new `AllergenChips` next to `DietaryBadges`; codes come from the config passed down; rename the `DietaryBadges` aria-label to "Dietary information" so screen readers don't hear two allergen groups |
| `components/ItemDetails.tsx:31-33` | modal description and badges | "Contains: Milk, Gluten" line, full names |
| `components/storefront/menu/StorefrontMenu.tsx:224-243, 271-285` | allergy notice, restaurant info `<details>`, sticky dietary toolbar | `AllergenKey` disclosure after nav with `id="allergen-key"`; link from the notice; rendered only if any item has allergens |
| `components/ordelo/OrdeloMenuContainer.tsx:47-71` | client fetch, passes config to `StorefrontMenu` | pass `allergenCodes` through |
| `components/storefront/basket/StorefrontBasket.tsx:160-209` | basket lines and notes that mention allergies | no change in this plan |
| `components/*.test.tsx` (new or extended) | e.g. `AddonCustomizationModal.test.tsx` pattern | chips have accessible names, key opens by keyboard, no key when there is no data |
| `e2e/visual.spec.ts:20-36` | `PAGES` screenshot list | add `/town/orpington/chai`, plus a key-open screenshot |

### restaurant-menu-manager (Go Lambda, manual zip upload)

| File | Role today | Change |
|---|---|---|
| `internal/domain/items.go:25-43` | item DTO with explicit tags; unknown DB columns are **dropped** | add `Allergens []string \`json:"allergens,omitempty"\``, nil-safe |
| `internal/storage/repository.go:14-24, 40-90` | 9-table allowlist, PostgREST `select=*` | none; the column must exist in all 9 tables |
| `internal/handler/handler.go:13-17, 82-143` | groups items by category and sub-category | none |
| `internal/domain/items_test.go`, `internal/handler/handler_test.go` (new; repo has no tests) | none | JSON round-trip (present / null / absent), and a handler test with a fake `Repository` |
| `deploy.sh:3-18` | builds `bootstrap` and `function.zip` | run it; the owner uploads the zip |

### OrdeloAgent (SQL, docs, skills)

| File | Role today | Change |
|---|---|---|
| `ordelo_datamodels/core/menus.sql:1-80` (header), table blocks (e.g. `chai_menu:289-307`) | canonical DDL for the 9 menu tables | add `allergens text[]` and a CHECK to every table, plus header notes (null vs empty, the 14 keys) |
| `ordelo_datamodels/migrations/menu_allergens.sql` (new) | none | standalone statements: 9 `ALTER TABLE … ADD COLUMN IF NOT EXISTS`, 9 `ADD CONSTRAINT … CHECK (allergens <@ ARRAY[...]::text[])` (NOT VALID then VALIDATE) |
| `notebooks/db_queries/restaurant_queries/onboarding_chai/allergens_backfill.sql` (new) | none | CHAI: set `allergens` from the description suffix via a `VALUES` code→key map, then strip the suffix (`NULLIF(btrim(...),'')`); guarded `WHERE allergens IS NULL` |
| `notebooks/.../onboarding_chai/menu_verify.sql` | row, image and SKU checks | add: no `Allergens:` left in descriptions, the count with allergens, no invalid keys |
| `tests/sql/test_menu_allergens_sql.py` (new) | none | isolated DB: CHECK rejects unknown keys; backfill maps `S`→soya and `SD`→sulphites and strips the text; rerunning is a no-op |
| `.claude/skills/ordelo-restaurant-onboarding/references/onboarding.md:115-148` (the `CREATE TABLE` template), `docs/onboarding-web-only-restaurant.md:56`, `notebooks/.../onboarding_*/core/menus.sql` | the `<ref>_menu` template new restaurants copy | add `allergens text[]` + the CHECK to the template so every future menu table has it from day one |
| `scripts/datamodels/build_guide.py` | generates the guide and `catalog.json` | run after the header change |
| `utils_common/web_ordering/monitoring.py` | price audit reads menu tables | none (extra column is ignored); run its tests |
| `.claude/skills/ordelo-restaurant-onboarding/SKILL.md`, `references/onboarding.md:48-53` | intake list | require a restaurant-supplied allergen legend and per-item allergens, stored as keys in `allergens`, never in `description`; add `allergenCodes` to the frontend config step |
| `.claude/skills/ordelo-menu-refresh/SKILL.md` | Deliveroo re-pricing | never overwrite `allergens` from Deliveroo; new items get `NULL` until the owner confirms |
| `docs/onboarding-web-only-restaurant.md:9-56` | web-only runbook | an allergens step and a launch check (legend visible) |
| [CHAI onboarding plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/onboard-chai-plan.md) | CHAI history | note the move from description text to the column |

## 4. Phases

| # | Phase | Owner | Depends on |
|---|---|---|---|
| P1 (now) | Frontend: dictionary, description parser, chips, key, config, tests | worker (frontend files only) | none |
| P2 (deferred, to-do) | SQL: DDL for 9 tables + CHECK, `menus.sql` header, guide regen, SQL tests | conductor (shared schema) | none |
| P3 (deferred, to-do) | menu-manager DTO + first Go tests, `deploy.sh` → zip | worker (Go repo only) | P2 applied live before upload |
| P4 (deferred, to-do) | CHAI backfill and description strip (live) | conductor | **P1 deployed to Amplify and P3 uploaded**, and prod verified to render structured `allergens` |
| P5 (now) | Docs and skills: the description convention, the legend in the frontend config, a verify check for codes. If P2–P4 happen later, they switch the docs to the column. | worker (docs) + conductor review | P1 |

P1 alone fixes CHAI's display, because the parser reads today's text, so it can ship to Amplify first. P2 is additive and safe on the live database. Do not run P4 until both the new frontend is live on Amplify and the new menu-manager zip is uploaded. If either is still old, stripping the descriptions makes the allergens vanish from the live storefront (the old API drops the column, the old frontend ignores it).

## 5. Local verification loop

Run the loop per phase. Each step must pass before the next one.

**Frontend (P1)**, in `restaurant-frontend`:
0. Baseline, proven 2026-12-16 on `release/15-dec`: `npx next dev -p 3456` (port 3000 was taken); `/town/orpington/chai` → 200; `/api/menu?restaurant=chai` → 59 descriptions containing `Allergens:`. Use a free port the same way.
1. Unit tests: `NODE_OPTIONS=--no-experimental-webstorage npx vitest run lib/allergens.test.ts lib/menuProjection` and the new component tests, then the full `npm test`.
2. `npm run lint` (includes `check:storefronts`), then `npm run build`.
3. Start the app against the live menu: `.env.local` has `MENU_API_URL=https://restaurant.byteloop.ai/api/menu`, and fixtures mode must be off. Run `npm run dev` and open `http://localhost:3000/town/orpington/chai`.
4. Check these items:

   | Item | Expected |
   |---|---|
   | Veg Biryani | description without "Allergens", chip `M` |
   | An item with `SD` or `S` | Sulphites / Soya |
   | An item with no allergens | no chips |
   | Item modal | full names |
   | Allergen key | opens by keyboard; lists only the allergens present |
   | Notice link | jumps to the key |
5. Repeat at 390px and desktop widths with the dev preview tools.
6. Run `/town/.../strk` and `/town/.../crdo`: they show no key and no chips, and nothing else changes.
7. Run `npx playwright test e2e/visual.spec.ts` and update the CHAI baselines on purpose.

**SQL (P2, P4)**, in `OrdeloAgent` with `.venv` and `PYTHONPATH`:
0. Grants: checked 2026-12-16, `anon` and `authenticated` have table-level SELECT on all 9 menu tables, so PostgREST `select=*` returns the new column without grant changes. Re-run that `information_schema.role_table_grants` query as a P2 acceptance check.
1. Start the isolated database with the ordelo-sql-test-db skill, then run `pytest tests/sql/test_menu_allergens_sql.py -q -p no:cacheprovider`.
2. Live dry run: apply the migration and backfill in one transaction that is rolled back, using the session runner (`apply_menu.py --dry` pattern). Report the matched count (expected about 59 CHAI rows), the unknown codes (expected 0) and an example before/after.
3. Apply for real, then run `menu_verify.sql`, `python scripts/datamodels/build_guide.py` and `python scripts/datamodels/drift_check.py`. drift_check has known local limits (no pgvector/PostGIS), so compare `information_schema` by hand if it can't run.
4. `pytest tests/utils_common/web_ordering tests/ordelo_env -q` (price audit unaffected).

**Go (P3)**, in `restaurant-menu-manager`:
1. Run `go test ./...` with the new DTO and handler tests, then `go build ./...` and `./deploy.sh`.
2. The owner uploads `function.zip`.
3. Run `curl -s 'https://restaurant.byteloop.ai/api/menu?restaurant_name=chai'`: items carry `allergens`, and the item count is unchanged (120). CRDO (147) and STRK (41) are unchanged.

**Before P4 (gate):** P1 is live on Amplify and P3 is uploaded. On `https://restaurant.ordelo.app/town/orpington/chai` (200 on 2026-12-16), check that chips and the key render; they still come from the parser. Locally, with the parser disabled, confirm the structured path renders against a dry-run copy of the data.

**After P4, end to end:** the API shows no `Allergens:` in CHAI descriptions, and 59 items have `allergens`. Repeat steps 4–6 on prod; the structured path is now what renders.

## 6. Rollback

- **Frontend:** revert the commit. CHAI then falls back to raw description text.
- **Go:** re-upload the previous zip. The extra key is optional, so older clients are unaffected.
- **Data:**
  - Before P4, save a JSON snapshot of `id, description, allergens`.
  - Rollback restores the descriptions from that snapshot and sets `allergens = NULL`.
  - The DDL rollback is `ALTER TABLE … DROP COLUMN allergens`, only on owner approval.

## 7. Decisions for the owner

- **D1. How allergens are stored:**
  - canonical keys in the database plus per-restaurant display codes in the frontend (recommended);
  - or the restaurant's codes stored as-is.
- **D2. CHAI items with no codes in the PDF:**
  - leave `NULL`, shown as nothing (recommended unless the PDF is complete);
  - or set `'{}'` as "confirmed none".
- **D3. UI:**
  - option A, chips on cards plus the key (recommended);
  - or option B, an "Allergen info" disclosure only in the item modal.
- **D4. The key lists:**
  - only the allergens present on the menu (recommended);
  - or all 14.
- **D5. Release order:** ship P1 to Amplify first so CHAI is readable now (recommended), or wait for all phases.

## 8. Notes and follow-ups

- **UK at-delivery rule (unverified, not legal advice):** UK guidance for food sold at a distance is that allergen information must be available before purchase and again at delivery. This plan covers before purchase. At delivery (a receipt note or kitchen ticket) would be a separate change to the order contract. Confirm with the restaurant and FSA guidance.
- **WhatsApp agents:** restaurant-agents prompts already route item-level allergen questions to staff (`bnat triage_agent_prompt.md:16-23`). Check that the other brands say the same.
- **Menu-refresh tooling:** the bnat menu-refresh script (`build_menu_update.py:234-271`) does targeted updates. Confirm it never writes `allergens`.
