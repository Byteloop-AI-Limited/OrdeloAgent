# Search and food discovery: data side

Reference for the database, route and rollout of search discovery. Product plan: [plans/ordelo-search-discovery.md](../plans/ordelo-search-discovery.md). The SQL file is authoritative for every shape and `result` value: [ordelo_datamodels/ordering/search_discovery.sql](../ordelo_datamodels/ordering/search_discovery.sql).

The menu tables stay the only source of dishes, prices, photos and availability. Discovery stores only classifications and editorial copy, joined to the menu being shown by `menu_item_key(title)` (lower case, single spaces), because menu row ids are replaced on refresh.

## 1. Tables

| Table | Holds |
|---|---|
| `discovery_term` | Cuisines and foods (`cuisine/south-indian`, `food/dosa`) with synonyms and a parent |
| `discovery_item` | Terms for a dish, by `rest_ref` and item key; `variant` groups sizes; `review` set = not public; `manual` = syncs keep it |
| `discovery_area` | A town's delivery areas, coverage evidence per restaurant, and whether the area earns a page |
| `discovery_doc` | Editorial copy (`restaurant/CHAI`, `page/orpington/food/dosa`): one draft, one published version, `enabled`, `revision` |
| `discovery_doc_version` | Append-only publication history of a doc |
| `discovery_release` | One row per initial release batch, so a retried launch cannot publish over later decisions |

All tables have RLS on and no policies; the functions are granted to `service_role` only.

## 2. Database objects, callers and tests

| Object | Defined in | Caller | Tests |
|---|---|---|---|
| `discovery_public` | `ordering/search_discovery.sql` | `utils_common/web_ordering/discovery.py` `published()` via `POST /web/discovery` | `tests/utils_common/web_ordering/test_discovery.py`, `tests/sql/test_search_discovery_route.py`, `tests/sql/test_search_discovery_sql.py` |
| `discovery_sync` | same | `.claude/skills/ordelo-seo/scripts/seo.py sync` | `tests/sql/test_search_discovery_sql.py` |
| `discovery_doc_set`, `discovery_item_set`, `discovery_admin`, `discovery_doc_history` | same | `restaurant-frontend/app/api/sys-admin/seo/` (System Admin, `app/sys-admin/seo`) | `tests/sql/test_search_discovery_sql.py` |
| `discovery_doc_error` | same | called by the functions above | same |

`POST /web/discovery` (header `X-Ordelo-Web-Key`, body `{town?, rest_ref?, paths_only?}`) returns `discovery_public()` unchanged. A town limits restaurants and dishes to that town's restaurants from the `RESTAURANTS` registry. Errors: 400 `unknown_town` / `unknown_restaurant`, 503 `discovery_unavailable`, 401 without the key. The frontend reads it in `restaurant-frontend/lib/web/discovery/`. Drafts, sources, notes, review text and actors are never returned.

## 3. Lifecycle

- **Publish (first release).** `seo.py sync --initial <batch>` validates, writes terms, items, areas and docs, and publishes the explicit launch inventory once. A repeat of the same batch returns `already_released` and changes nothing.
- **Incremental.** Later syncs refresh classifications whose input fingerprint changed, keep manual ones, and queue new pages and copy changes as drafts with a `review` note. The published version stays live while a draft waits. A draft last touched by a person is never replaced by the skill.
- **Approve.** A person saves, publishes, disables or enables in System Admin (`discovery_doc_set`, with the stale-edit check on `revision`).
- **Roll back one doc.** `rollback` with a version from `discovery_doc_history` makes that content live as a new version. `disable` hides a page without losing it.
- **Closures and menu failures** never remove a page; only an editorial change does.

## 4. The switch

`ordelo_config` key `DISCOVERY_ENABLED` is an emergency off switch, not a release gate: the SQL file creates it as `true`, and a re-run never changes an existing value. Anything but `true` makes `discovery_public()` return `{"result":"off"}` and the site drops pages, links and menu markup within its one-minute cache. Menus and orders are not involved.

## 5. Rollout order

1. Apply `ordelo_datamodels/ordering/search_discovery.sql` (Supabase SQL editor); run `python scripts/datamodels/drift_check.py`.
2. Deploy the backend (`POST /web/discovery`).
3. Deploy the frontend.
4. Run `seo.py sync --initial <batch>` (dry run first).
5. Check: `seo.py check` and `seo.py coverage`, the sitemap, one page, one restaurant menu.

Steps 1 and 4 were done on 22 December 2026 (batch `launch-2026-12`, 7 profiles and 63 pages).

**Emergency off:** set `DISCOVERY_ENABLED` to `false`. Nothing else needs to change.
