---
status: accepted and applied 12 Dec 2026
---

# ADR 0023: Restaurant mode derives the admin roster, hours and city

Superseded in part by [ADR 0024](0024-testers-are-per-restaurant-and-the-rider-pool-moves-on-every-switch.md) for tester scope and rider moves (pending rollout).

16 Dec 2026: `{REF}_WEB_ORDERING_PAUSED` and `webOrderingEnabled` were removed; mode `closed` is the per-restaurant stop.

Accepted and applied to the live database on 12 December 2026. How it works and how to apply settings now:
[docs/restaurant-mode.md](../restaurant-mode.md). The decision came from an owner grilling session
(11-12 December 2026, questions Q1-Q13 below). It amends the roster plan's D3, D4 and D13
(`plans/restaurant-admin-roster-onboarding-plan.md`) and [ADR 0018](0018-restaurant-dashboard-settings-are-audited-and-enforced-at-order-creation.md)
(where a dashboard hours edit is written). Terms: [GLOSSARY.md](../../GLOSSARY.md) and [CONTEXT.md](../../CONTEXT.md),
"Restaurant mode".

## Context

To test a restaurant end to end, the owner runs a hand-written `DO` block per restaurant
(`notebooks/db_queries/switch_test_prod_queries/switch_test_prod_{strk,crdo,bnat,sfcs}.sql`). It overwrites
`restaurant_master.admins` with the developers' phones, sets `city = 'dummy'` and 24-hour `service_hours_json`, adds
the TEST3100 item to `<rest_ref>_menu`, moves the test riders to town `dummy`, and calls the cache reset. Going back
re-runs a "prod" block with hard-coded values.

What was found (read-only live query, 11 December 2026):

- **The real values are lost.** The switch overwrites the only copy of a restaurant's admins, hours and city. The
  "prod" blocks are stale: BNAT's lists 6 phones where live has 4 different ones; SFCS's names two phones that are no
  longer admins; STRK's "prod" admins are the three developers. `notebooks/prod_deployment_checker.py` hard-codes
  ELAS's values and would write Salisbury and ELAS's admins to any restaurant it is pointed at.
- **Accidental edits are also unprotected.** The sys-admin page and scripts write `admins`, `service_hours_json`
  and `city` directly; only dashboard hours edits are audited (ADR 0018), and only per key.
- **`restaurant_master.admins` is read by about 40 places** (OrdeloAgent alerts and actions, the `admin_roster` view,
  sfcs and restaurant-agents copies of `RestaurantMaster`). Changing those readers is out of scope.
- **`restaurant_admin` is one row per phone, with no `rest_ref`.** 447448440754 (real admin of CHKS, ELAS and CRMS)
  and 447446933210 (BNAT, CHKS, ELAS and SFCS) are also the developers who test; their row (Telegram link, channels) is shared by every
  restaurant. A restaurant switch must never change it.
- **Test mode today opens the restaurant 24 hours to everyone.** A real customer could place a real order (live
  payment if the basket has no TEST3100) that goes to the developers and to dummy-town riders.
- **There is no way to take a restaurant offline on every channel.** `WEB_HOLD` (frontend, per town) and
  `{REF}_WEB_ORDERING_PAUSED` cover web and the Ordelo WhatsApp aggregator only; the restaurant WhatsApp agents still
  take orders.

## Decision

### 1. Membership is the authority; `admins` becomes the derived admin roster (Q1, Q2, Q5)

- New table **`restaurant_admin_membership`** (name proposed): `rest_ref`, `phone` (FK to `restaurant_admin.phone`),
  `ord`, `added_by`, `added_at`, `removed_at`. One active row per `(rest_ref, phone)`; removing sets `removed_at`
  (history), re-adding creates a new row. Memberships hold **real admins only**.
- `restaurant_master.admins` stays, keeps its name and shape, and is **never edited directly** again. It is
  recalculated from the restaurant's mode (section 3) and is still what every alert, action and the `admin_roster`
  view read. Telegram linking keeps reading `admins` through `admin_roster`.
- This protects against both test-mode overwrites and accidental edits (Q1): the real list is a lasting database
  fact with history, not a copy in git or in a switch file.

### 2. The admin record gains a name and a tester flag (Q4, Q6)

- `restaurant_admin.name text`: typed by an operator, separate from Telegram's `t_first_name`. Labels such as
  "accepted by X" (`restaurant_admin_label`) prefer `name`, then `t_first_name`, then the legacy invite name, then
  the masked phone.
- `restaurant_admin.is_tester boolean NOT NULL DEFAULT false`. **Testers** are one global pool, not per-restaurant
  rows: testing is always done by the same developers. Initial testers: 447448440754, 447446933210, 447919202938.
- Adding a membership creates the person's `restaurant_admin` row when missing, with `channels = {whatsapp}` (the
  same as today's "no row means WhatsApp only"). New rule: **operators write `name` and `is_tester`; only linking
  writes the Telegram fields.** This reverses part of roster D4 and D13 ("rows are created only by linking").
- `overwatch_list` is not reused for testers: overwatch is the operations audience and never gives restaurant rights,
  and it contains rider 447929843965.

### 3. Restaurant mode (Q7, Q8, Q11, Q12, Q13)

`restaurant_master` gains:

- `mode text NOT NULL DEFAULT 'live' CHECK (mode IN ('live','test','closed'))` and `mode_since timestamptz`;
- `regular_hours_json jsonb` and `regular_city text`: the restaurant's real values, never overwritten by a switch.

A trigger recalculates the derived columns, each only from what it depends on: `admins` when the mode, a membership or
a person's `is_tester` changes; `service_hours_json` and `city` only when the mode changes, or when a regular value
changes while the restaurant is live or closed (so a test-mode edit survives until the restaurant leaves test):

| mode | `admins` (admin roster) | `service_hours_json` | `city` | new orders (`order_intake_block`) |
|---|---|---|---|---|
| `live` | active memberships, in `ord` order | `regular_hours_json` | `regular_city` | everyone |
| `test` | every tester | open 24 hours, every day | `'dummy'` | only baskets containing the exact item title `TEST3100` |
| `closed` | active memberships (they still get alerts for orders already placed) | closed every day | `regular_city` | nobody, overwatch included |

- Direct writes to `admins`, `service_hours_json` and `city` are **refused** unless the projection function has set
  a transaction-local guard (`set_config(..., true)`, never a session `SET`, which leaks over the pooler).
- **INSERT is allowed** (onboarding creates restaurants with an INSERT): the trigger copies the inserted `city` and
  `service_hours_json` into `regular_city` and `regular_hours_json`, creates membership rows from the inserted
  `admins` in order (creating `{whatsapp}` person rows where missing), and `mode` defaults to `live`.
- `closed` is not a closed date, not `WEB_HOLD` and not `{REF}_WEB_ORDERING_PAUSED`; it is the only closure that
  covers every channel, because it is checked in `order_intake_block()`, which both web checkout and the restaurant
  WhatsApp agents go through (`create_food_order_with_items`). Existing refusal mapping is reused
  (`utils_common/order_management/order_service.py:233-241`, `utils_common/web_ordering/web_checkout.py:522-531`).
- The trigger only recalculates columns. It never moves riders, edits menus or makes HTTP calls (a trigger fires on
  every write, before commit, and cannot undo an HTTP call).

### 4. Edits to hours and city follow the mode (Q9)

- In `live` and `closed`, an edit changes the **regular** value and the trigger recalculates the current one (during
  `closed` the edit is kept for reopening).
- In `test`, an edit changes only the **current** value and is discarded when the restaurant leaves test.
- The settings audit (ADR 0018) records which of the two was changed. This applies to every writer:
  `restaurant_setting_change` and `restaurant_setting_revert` (`restaurant_admin/restaurant_settings.sql`), the
  `rest_admin_hours_*` RPCs, and the sys-admin PATCH route (`restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/route.ts`),
  which moves to RPCs. `restaurant_setting_revert`'s "changed since" check must compare the value it wrote.

### 5. One switch function: `restaurant_set_mode` (Q7, Q10)

```
restaurant_set_mode(p_rest_ref text, p_mode text, p_riders jsonb DEFAULT '[]', p_by text DEFAULT NULL) -> jsonb
```

One transaction, service role only (`REVOKE ALL ... FROM PUBLIC, anon, authenticated`), returns `{result, ...}`:

1. Lock the restaurant row; validate `p_rest_ref` and `p_mode`.
2. Refuse `live` when the restaurant has no active memberships (an empty roster would leave orders with nobody).
3. Set `mode` and `mode_since`; the trigger recalculates `admins`, hours and city.
4. Entering `test`: make sure the TEST3100 item is in `<rest_ref>_menu`, matched by **title** (the title is what
   selects test payment). Find the table with `to_regclass(format('public.%I', lower(p_rest_ref) || '_menu'))`
   (as `ordering/menu_item_visibility.sql:85`) and handle the different menu shapes: `id` generated always (SFCS,
   BNAT), generated by default (CHKS), no default (STRK: `max(id)+1` under a table lock); no `sku` column (ELAS).
   The item stays in the menu when the restaurant leaves test.
5. Riders, from `p_riders` (`[{rider_id, vehicle_type}]`, keyed by `rider_id`, never `rider_name`):
   entering `test` sets `town = 'dummy'`, `vehicle_type = 'car'`, `is_in_shift = true`; leaving `test` sets
   `town` to the restaurant's `regular_city` and `vehicle_type` to the given home vehicle (`bicycle` unless the list
   says otherwise) and never touches `is_in_shift`. No reference counting: leaving test moves the riders back even
   if another restaurant is still in test (owner accepted). A call without `p_riders` (for example from the SQL
   editor) moves no riders.
6. No HTTP inside the function. The caller resets caches **after commit**: OrdeloAgent
   `POST /internal/cache/reset?rest_ref=` (process-local) and restaurant-frontend `/api/reset-config-cache` (hours
   cache, 60 s) and restaurant-agents `POST /internal/cache/reset?scope=restaurant_master` (its `RestaurantMaster` cache,
   5 minutes). All three are process-local.
   **Amended 12 Dec 2026 (review grilling):** in addition, the projection itself queues `pg_net` `net.http_post` resets
   whenever it really changes `admins`, hours or city, for every writer (membership edits, tester flag, dashboard,
   sys-admin, mode switch). `pg_net` sends only after commit and nothing on rollback, which removes the "HTTP fires
   before commit" objection below (that objection holds for the synchronous `http`/`ordelo_post`, which stays unused).
   Targets: `ORDELO_APP_URL` `/internal/cache/reset?rest_ref=` and, where it exists, `<REST_REF>_APP_URL`
   `/internal/cache/reset?scope=restaurant_master` (the per-restaurant restaurant-agents apps). The ordelo-wa-agent app
   (port 3101 locally) has no reset route and no restaurant-details cache.

The `ordelo-env` command-line tool is the normal caller: a restaurant entry in its git file is
`{kind: restaurant, rest_ref, riders: [...]}`; `status` reads `mode` and `mode_since`. The file holds no restaurant
admins, hours or city.

### 6. Real admins while their restaurant is in test (Q3)

Accepted with no code change: while a restaurant is in `test`, its real admins are not on its roster, so they get no
alerts for it, cannot sign in to its dashboard, and cannot link Telegram through it (`t_admin_link` returns
`not_on_roster` unless they are on another restaurant's roster or overwatch).

### 7. First fill (Q10)

- Live restaurants (BNAT, CHKS, CRMS, ELAB, ELAS, SFCS, WREN): `mode = 'live'`; memberships copied from their live
  `admins` in the current order; `regular_*` copied from the live columns, not from the stale switch files.
- STRK and CRDO: `mode = 'test'`; `regular_city` and `regular_hours_json` from their switch files' prod blocks (the
  owner confirmed STRK's file hours are its real hours); membership 447448440754 only. **Accepted risk:** that phone
  is also a tester, so the "no members" guard would let these restaurants go `live` with only him as admin; the owner
  will fix both lists before go-live.
- INDI: `mode = 'test'`, no memberships, `regular_city = 'dummy'` (its current value; both `restaurant_master.city`
  and `rider_master.town` are NOT NULL, so a null regular city would make `closed` or a rider move fail) and empty
  regular hours. `restaurant_set_mode` refuses to move riders back when `regular_city` is null or `'dummy'`.

## Considered options

- **Backup and restore snapshot** (save the real values on entering test, put them back on leaving). Rejected: it
  does not protect against accidental edits (Q1), has no names, and cannot be seeded for restaurants already in test.
- **Real values in the `ordelo-env` git file.** Rejected: the dashboard changes hours, so git would go stale, and Q1
  wants a database fact with history.
- **Every reader checks the mode itself.** Rejected: about 40 readers of `admins` and three readers of hours in three
  repositories.
- **A trigger that does the whole switch** (menu, riders, cache reset). Rejected: HTTP fires before commit and cannot
  be undone, riders are shared, and a sys-admin save that carried the column could run a full test setup by accident.
- **Per-restaurant test admin rows in the membership table.** Rejected: testers are always the same developers (Q5).
- **Reusing `overwatch_list` as the tester pool.** Rejected: overwatch never gives restaurant rights and includes a
  rider (Q6).
- **Naming the offline mode `hold`.** Rejected: clashes with `WEB_HOLD` and the ordelo_agg hold card (Q11).

## Consequences

- Every direct writer of `admins`, `service_hours_json` and `city` must change **before** direct writes are blocked:
  the sys-admin PATCH route, `restaurant_setting_change` / `restaurant_setting_revert`, the `rest_admin_hours_*` RPCs,
  `test_support` scripts and tests that write `admins`, and `restaurant-frontend/scripts/test_magic_link.sql`. The
  switch files and `prod_deployment_checker.py` are retired, not changed.
- The storefront needs one fix for `closed`: `serviceHoursToOpeningHours` returns null for a schedule with no
  windows and `useAvailability` treats null as open 24/7, so the badge would say open (INDI's `{}` already does).
  See the "Restaurants page" notes in restaurant-frontend `CLAUDE.md`.
- Switching does not undo what testing left behind: messages already sent, Telegram links, `pauses` rows, dashboard
  sessions and legacy claimed invites.
- Direct writes are refused **from the first live apply** (owner, 12 Dec 2026): no compat mode and no config switch.
  The old production sys-admin page is unused and refuses saves until the new frontend ships; frontend and backend go
  live together. [Implementation plan](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/restaurant-mode/PLAN.md) (decisions P5-P17).
- Rollout (owner, 12 Dec 2026): all database changes and the first fill are built and rehearsed locally, then applied
  to live in **one** transaction that checks every live restaurant's `admins`, hours and city against a baseline
  before `COMMIT`. Fix forward; no rollback script. Then the frontend and Python changes, the `ordelo-env` tool, and
  retiring the switch files and the database-operations skill's switching section.
- A settings undo across a mode change is refused (`mode_changed`): each audit row records the mode it was made in,
  so a test-mode edit can never be undone into regular values (owner, 12 Dec 2026).

## Open questions

- ~~What `order_intake_block` does when the mode check itself errors.~~ **Decided 12 Dec 2026 (owner):** refuse the
  order (fail closed) for the mode check only, and raise an Overwatch alert so a broken check is noticed at once. The
  existing closed-date and hidden-item checks keep failing open (plan decision P5).
