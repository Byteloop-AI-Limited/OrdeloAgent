# Restaurant mode: how it works and how to apply settings

Status: built and applied to the live database on 12 Dec 2026 (02:27 UTC). The live checks are recorded in
[plans/restaurant-mode/PLAN.md](../plans/restaurant-mode/PLAN.md) section 9. The decision is
[ADR 0023](adr/0023-restaurant-mode-derives-roster-hours-and-city.md). Interactive companion:
[restaurant-mode-playground.html](restaurant-mode-playground.html).

This page is the operator and developer guide. It covers what the database does, which function to call for each
change, the `ordelo_env` tool, what the storefront and sys-admin page show, and how to rebuild the database objects from
the files.

**Rollout status as of 16 December 2026.** The production database uses per-restaurant testers, the £50 test item and the shared rider pool. All restaurants remained live through the migration. Supabase backups blocked removal of the legacy tester column. Its trigger now does nothing, and the new rules do not use the column. Live order verification is pending.
Use the [database-operations skill](../.claude/skills/database-operations/SKILL.md#switching-testproduction-environments) for switch and verification steps.

## 1. The idea in one paragraph

Every restaurant has a **mode**: `live`, `test` or `closed`. The real admin list, hours and city are stored once and are
never overwritten by testing. The columns every reader already uses (`restaurant_master.admins`, `service_hours_json`
and `city`) are now **values in force**. The database recalculates them from the mode, so no reader had to change. A
direct UPDATE of those columns is refused. You change the mode with one function, `restaurant_set_mode`, normally
through `python -m ordelo_env`.

## 2. What each mode does

| mode | `admins` (who gets order cards) | `service_hours_json` | `city` | new orders |
|---|---|---|---|---|
| `live` | active memberships, in order | `regular_hours_json` | `regular_city` | everyone |
| `test` | this restaurant's active testers, in added order | open 24 hours, every day | `dummy` | only baskets that contain an item titled exactly `TEST3100` |
| `closed` | active memberships (they still get alerts for orders already placed) | closed every day | `regular_city` | nobody, overwatch included |

- A test basket may also contain ordinary items: `TEST3100` plus a burger is accepted in test mode. The `TEST3100`
  title is also what selects test payment.
- `closed` is the per-restaurant stop across every channel. A closed date is separate, and `WEB_HOLD` is a town-level stop.
  Web checkout and the restaurant WhatsApp agents both create orders through
  `create_food_order_with_items`, which runs the mode check.
- While a restaurant is in test, a regular admin is on its roster only if also an active tester for that restaurant. Other regular admins get no order cards for it, but they can link Telegram, open its dashboard with `/manage` and run the `/demo` practice order. WhatsApp `/login` uses the same database rule, but it has not been tested live yet (`docs/to-do.md`).
- **Who can open the restaurant dashboard** (owner decision 2026-12-16): whoever is on the roster in force, or any active regular admin whatever the mode (`admin_session_authorised` in `admin_dashboard/auth_sessions.sql`). A tester who is not a regular admin cannot open a live restaurant's dashboard.

## 3. Where the data lives

| Column or table | Meaning | Written by |
|---|---|---|
| `restaurant_master.mode`, `mode_since` | Current mode and when it started | `restaurant_set_mode` only |
| `restaurant_master.regular_hours_json`, `regular_city` | The real hours and city | settings writers in live/closed, INSERT |
| `restaurant_master.admins`, `service_hours_json`, `city` | Values in force (what every reader uses) | the projection only (triggers) |
| `restaurant_admin_membership` | Ordered real admins per restaurant, with history (`removed_at`) | `admin_membership_*`, `sysadmin_restaurant_save`, INSERT |
| `restaurant_admin.name` | Operator-typed name, used in "accepted by X" labels | `admin_set_name`, `sysadmin_restaurant_save` |
| `restaurant_tester_membership` | Per-restaurant testers with added/removed history | `admin_tester_add`, `admin_tester_remove` |
| `restaurant_settings_audit.target`, `mode` | Which value an edit changed (`regular` or `current`) and the mode at the time | `restaurant_setting_change` |
| `ordelo_env_switch_log` | One row per change `ordelo_env` made (`ok`), plus a `reset_failed` row when its cache resets failed, and one per refused or failed attempt | `ordelo_env apply`, System dashboard route |

Regular memberships hold real admins. Tester memberships are independent and scoped to a restaurant; both retain history. The seed tester for restaurant-admin tests is `447448440754` (ending **754**): the production seed added it to every restaurant present at seed time, and onboarding adds it to each new restaurant. A person row is shared by every restaurant, so a mode switch never touches Telegram links or channels. `admin_memberships()` and `admin_roster_status()` retain their `is_tester` output key, now computed for the requested restaurant.

## 4. How a setting is applied

### 4.1 Hours and city follow the mode

| mode at the time of the edit | what the edit changes | what happens later |
|---|---|---|
| `live` | the regular value; the value in force follows at once | stays |
| `closed` | the regular value; the value in force stays closed | used when the restaurant reopens |
| `test` | only the value in force | discarded when the restaurant leaves test |

This applies to the sys-admin save, the audited writer `restaurant_setting_change` and the operator tool. One exception,
on the restaurant dashboard hours page (`rest_admin_hours_*`): in test, an active **regular admin** edits the regular
hours, kept for go-live, while the 24-hour test hours stay in force (owner decision 2026-12-16). A tester who is not a
regular admin edits the value in force. `rest_admin_hours_get` returns the mode and `target` (`regular` or `current`)
and shows the value the next edit will change. The rule is `restaurant_setting_target` (`restaurant_settings.sql`); the
dashboard asks for the regular copy through the transaction-local `ordelo.setting_target`, and the audit row records
the target, so sys-admin undo works on the copy that was changed.

Date overrides (a closed date, special hours on one day) are stored inside the hours JSON under `dates`. A weekly
sys-admin save replaces the weekly schedule and keeps the stored dates.

### 4.2 Admins

| Task | Call | Notes |
|---|---|---|
| See the list and history | `admin_memberships(rest_ref)` | `{result, members[], history[]}`; `not_found` for an unknown restaurant |
| Add an admin | `admin_membership_add(rest_ref, phone, name, by, position)` | creates the person row (`channels = {whatsapp}`) when missing; `already_member`, `bad_phone`, `not_found` |
| Remove an admin | `admin_membership_remove(rest_ref, phone, by)` | soft remove (history kept); `last_member` in live and closed; `not_member`, `not_found` |
| Reorder | `admin_membership_reorder(rest_ref, phones[], by)` | must list exactly the active members; `mismatch`, `not_found` |
| Name a person | `admin_set_name(phone, name, by)` | the label prefers this name over the Telegram first name; `not_found` when the person has no row |
| List testers | `admin_testers(rest_ref)` | active testers and history; `not_found` for an unknown restaurant |
| Add a tester | `admin_tester_add(rest_ref, phone, name, by)` | `ok`, `bad_phone`, `not_found`, `already_tester`; creates the person if needed |
| Remove a tester | `admin_tester_remove(rest_ref, phone, by)` | `ok`, `not_found`, `not_tester`, `last_tester`; last tester is protected only in test |

Python wrappers: `ordelo/admin_roster.py` (`membership_add`, `membership_remove`, `membership_reorder`, `set_name`,
`tester_add`, `tester_remove`, `testers`, `memberships`). An admin links Telegram by sharing their phone with the restaurant-admin bot
(`/start admin`), whatever the restaurant's mode: a regular member of a restaurant in test links now and is told it is not
active yet (`pending`); cards and `/manage` start when it goes live. See the [operator SOP](telegram-layer.md#onboarding-a-restaurant-admin-operator-sop).
For operator changes from Claude Code use the [ordelo-restaurant-update skill](../.claude/skills/ordelo-restaurant-update/SKILL.md),
which calls these functions (and the settings writers in §4.1) one restaurant at a time and builds the link-up message.

### 4.3 The sys-admin save

The sys-admin page (`restaurant-frontend/app/sys-admin/restaurants`) saves through one RPC:

```
sysadmin_restaurant_save(p_rest_ref, p_payload, p_by) -> {result, restaurant}
p_payload keys (all optional): service_hours_json (weekly), city, admins (ordered phones),
                              names {phone: name|null}, rest_stale_active_threads_minutes
```

- One transaction. It locks the restaurant and applies hours and city by the rules in 4.1, adds new admins first, then
  removes and reorders (so replacing the last admin never leaves the list empty), then sets names.
- Results: `ok` (with the saved row) | `not_found` | `bad_payload` | `last_member` | `bad_phone`. `last_member` rolls
  back the whole save, audit rows included.
- The save applies to the mode in force when it takes the lock. It does not check whether the mode changed after the
  page loaded (open question for the owner).
- Undo from "Recent changes" calls `restaurant_setting_revert`. It returns `mode_changed` (HTTP 409 on the page) when
  the restaurant's mode differs from the mode the change was made in. This check runs before `already_reverted`, so a
  test-mode edit can never be undone into the regular values. Other results: `ok`, `not_found`, `already_reverted`,
  `changed_since`, `not_revertible`.

### 4.4 Refused direct writes

A direct UPDATE raises an error (SQLSTATE P0001) with the function to use:

| You tried to change | Error text says | Use instead |
|---|---|---|
| `mode`, `mode_since` | `restaurant_master.mode and mode_since are derived; use restaurant_set_mode` | `python -m ordelo_env apply --to <mode> <REF>` |
| `admins` | `restaurant_master.admins is derived; use admin_membership_add, admin_membership_remove or admin_membership_reorder` | 4.2 or the sys-admin page |
| `service_hours_json`, `city` | `restaurant_master.service_hours_json and city are derived; use sysadmin_restaurant_save or restaurant_setting_change` | 4.1 or the sys-admin page |

Other columns of `restaurant_master` (name, address, `auto_accept`, ...) can still be updated as before. An UPDATE of
`regular_hours_json` or `regular_city` by hand is accepted and projected, but it is not audited; prefer the writers.

### 4.5 A new restaurant

An INSERT still works (the onboarding skill uses one). The trigger copies the inserted `service_hours_json` and `city`
into `regular_hours_json` and `regular_city`, creates one membership per inserted admin in order (and the person rows),
and projects the inserted mode. The column default is `live`, so always set `mode` in the INSERT. A new restaurant
is inserted with `mode = 'closed'` and its real admins, hours and city: it takes no orders on any channel. Add a tester with the restaurant-update skill, create the `<rest_ref>_menu` table. No registry entry is needed: `python -m ordelo_env` reads its restaurants from the database (`restaurant_mode_options`, section 5.2). Then use `python -m ordelo_env apply --to test <REF>` or `restaurant_set_mode('<REF>', 'test', ...)`. That switch upserts `TEST3100` and moves the
test riders. Inserting with `mode = 'test'` is not enough: the later `restaurant_set_mode(..., 'test')` returns
`same_mode` before it adds `TEST3100`. An `ON CONFLICT DO UPDATE` that sets `admins`, hours or city is refused for an existing row; use
4.1 and 4.2 for re-runs.

## 5. Switching modes

### 5.1 `restaurant_set_mode`

```
restaurant_set_mode(p_rest_ref, p_mode, p_by DEFAULT NULL) -> {result}
```

One transaction, service role only. Checks, in this order:

1. `bad_mode`: the mode is not live, test or closed.
2. `not_found`: no such restaurant.
3. `same_mode`: already in that mode (nothing changes).
4. `no_members`: going `live` with no active regular membership.
5. `no_testers`: going `test` with no active tester for this restaurant.
6. If entering or leaving test, `bad_riders` for a missing, malformed, empty or invalid shared pool; `no_regular_city` when leaving test without a real regular city; `bad_riders` if a pool rider cannot be locked.
7. `ok`: the mode is set and the values in force are recalculated atomically.

Every entry into test upserts the exact-title `TEST3100`: sku `test_3100`, description `Test item`, in stock, £50, GBP, category `Test`, no discount/subcategory/image, addons `{}`. Live storefronts hide it; the row remains. **The intake guard does not enforce that live hide:** a crafted live basket containing TEST3100 is accepted with test payment (owner decision Q6).

The shared pool exists only in `ordelo_config.test_riders`, a nonempty JSON array of `{rider_id, vehicle_type?}` (no `town`). Every entry into test moves all pool riders to `dummy`, sets `car` and in-shift. Every exit to live or closed moves them to **that restaurant's** `regular_city`, with the configured vehicle or `bicycle` and shift unchanged, even if another restaurant remains in test. This can put in-shift riders in a real town for live offers. The [setup script](../scripts/restaurant_mode/shared_test_riders.sql) records riders ending **210**, **754**, **965** without moving anyone; movement occurs on a later switch. Missing/empty/invalid pools refuse without writes. ELAB and WREN have no menu table, so entry to test raises `Missing menu table`.

### 5.2 `python -m ordelo_env`

The normal way to switch. The rules (plan, apply, audit, resets, drift) live in one module,
`ordelo_env/switchboard.py`; the CLI (`ordelo_env/cli.py`) and the web route in 5.3 are thin callers of it. Services
come from [config/environments.yaml](../config/environments.yaml) (no secrets, no admins, hours or city). Restaurants do
**not** come from the file: they are read from the database, so the CLI needs `restaurant_mode_options` applied there
(`ordelo_datamodels/restaurant_admin/restaurant_mode.sql`). Until it is applied, restaurant names fail with
"the restaurant list could not be read" and `status` shows one `restaurants` row with that reason; service names,
aliases and `all` still work. Targets are of two kinds:

- **services** (`test` | `prod`): `ordelo_config` URL rows (`ordelo_api`, `restaurant_frontend`, `ordelo_wa_api`,
  `elas_agent`, `sfcs_agent`, `bnat_agent`, `wren_agent`), the WhatsApp Business webhooks (`ordelo-backend`, the Bloop number, formerly `waba`; `ordelo_agg_waba`, the Ordelo Agg number, keys in
  `restaurant-agents-env`; `elas_waba`, the ELAS number) and the two Telegram bot webhooks (`telegram_rider`, `telegram_rest_admin`; alias `telegram`).
  Alias `local_loop` names the six services the local verification loop needs; alias `ordelo_stack` names the seven services
  of the owner's usual full switch (`local_loop` plus `ordelo-backend`): `plan|apply --to prod ordelo_stack`, or `--to test` to return. After every change, report a table of the services with their status and values (from `status`).
  `wren_agent` uses the same hosts as `elas_agent` (`elas-agg-test` and `elas-agent.fly.dev`);
- **restaurants** (`live` | `test` | `closed`): every row of `restaurant_master`, by `rest_ref`. ELAS and CHKS share one
  WhatsApp number and one restaurant-agents app, so for an ELAS run switch both restaurants (one per command).

```bash
python -m ordelo_env status                    # every service and restaurant: actual, expected, since, host, health, drift
python -m ordelo_env plan --to test STRK       # shows the change list, writes nothing
python -m ordelo_env apply --to test STRK      # calls restaurant_set_mode using the shared DB pool, then resets caches
python -m ordelo_env apply --to test ordelo_api restaurant_frontend --yes
python -m ordelo_env status --json
```

Rules:

- `status` and `plan` never write.
- `all` means every **service**, never a restaurant. Restaurants change only when named.
- `apply` asks before changing more than one thing (`--yes` skips the question).
- Apply plans again just before it writes and compares that plan with the one it showed. If anything moved in between
  it writes nothing, prints "The plan changed since it was shown. Nothing was written." with the new plan, and exits 1
  (`plan_changed`); run it again.
- An `unknown` actual value is never overwritten without `--force`.
- Switching a service to test first checks that the test host is healthy.
- Repeating a successful apply is a no-op (`unchanged`, no audit row). A committed change with failed cache resets can be retried without repeating the write.
- Each change is applied and reported on its own; the exit code is non-zero if any failed.
- Each write appends its `ok` row to `ordelo_env_switch_log` straight after it. Cache resets then run **once, after all
  writes** of the command (section 6), so on a return to prod they go to the hosts now in force, not to the laptop. A
  target whose resets fail gets a second row, `reset_failed`.
- `drift` compares the actual value with the latest *committed* row (`ok` or `reset_failed`), not the latest attempt, so
  a refused or failed attempt is not drift.
- `status` reads every target at once, 10 seconds each; a target that cannot be read shows `unknown` and an `error`
  (the exception class only).
- For a restaurant, `same_mode` is reported as `unchanged`; `no_members`, `no_testers`, `no_regular_city` and `bad_riders` as failed
  with the reason. After `ok` the tool resets three caches (section 6). A failed reset is reported as `reset_failed`;
  run the same apply again to retry the resets.

The shared rider list lives only in `ordelo_config.test_riders`; stale YAML rider lists are rejected.

### 5.3 Web route and the Environment page

The same module is served to the System dashboard by `watomation/routers/sys_admin_env.py`, behind the sys-admin
session (`require_sys_admin`): `GET /sys-admin/env`, `POST /sys-admin/env/plan` and `POST /sys-admin/env/apply`. The
audit actor is `sys-admin:<phone>`. The portal may switch only the `ordelo_stack` members (`portal:` in the YAML) and
one restaurant; any other service is `403 not_switchable`, and there is no `force`. Apply sends back the `plan_id` the
person saw; if the plan changed it answers `409 plan_changed` with the new plan and writes nothing.

The frontend proxy (`restaurant-frontend/app/api/sys-admin/env/*`), the mode control on the Restaurants page, the
Environment page (`app/sys-admin/environment`, under the More tab) and the on-test banner on every System page are built.
The SQL of phases 1 and 2 was applied to live on 23 Dec 2026, but no code of this branch is deployed and the pages are
reachable only on the test host, so until release the CLI is the only way to switch on production. The design is in the
[plan](../plans/2026-12-23-environment-portal.md) and [ADR 0027](adr/0027-environment-control-runs-on-a-fixed-control-host.md) (proposed).

The Environment page switches the seven members of `ordelo_stack` (`ordelo_api`, `restaurant_frontend`, `ordelo_wa_api`,
`ordelo_agg_waba`, `ordelo-backend`, `telegram_rider`, `telegram_rest_admin`), as one stack or one by one, and any
restaurant. `elas_agent`, `elas_waba`, `sfcs_agent`, `bnat_agent` and `wren_agent` are shown but stay **command line only**
(the server answers `403 not_switchable`). Only one switch runs at a time: the page locks every other control until the
result has been read. What the two addresses move:

| Service | Address | What it moves |
| --- | --- | --- |
| `ordelo_api` | `ORDELO_APP_URL` | web checkout and order sessions, the portals' own data, and the database triggers, scheduled jobs and hooks |
| `restaurant_frontend` | `RESTAURANT_MENU_APP_URL` | the base of every link sent out: order pages, the return from payment and portal sign-in |

The route is served by the control host, `ORDELO_CONTROL_URL` (the prod backend, `https://rider-agent.ordelo.app`), and the page
by the frontend at `ORDELO_CONTROL_PORTAL_URL` (`https://restaurant.ordelo.app`). Both are in `ordelo_config` and no switch moves them, so the way back to prod never goes through a host that a switch moved. The banner
reads `ordelo_env_on_test()` from the database on the server, so it shows even when both backends are down.

Service routing and restaurant mode are separate. Switching a service to test does not change any restaurant, and a
restaurant in test still uses whatever hosts the services point at. The full local-testing sequence is in the
[local testing runbook](local-testing-runbook.md) sections 5 and 7.

### 5.4 The environment watch (written, not applied, not scheduled, not deployed)

While something is on test and its test host stops answering, Overwatch gets a Telegram message that opens the Environment
page. **Status:** `platform/ordelo_env_watch.sql` and `platform/job_env_watch.sql` are not applied to live, the pg_cron job is
not scheduled (a separate operator step the owner runs last), and the backend route is not deployed. The frontend part (the
`?to=environment` sign-in destination) is built and not deployed.

```
pg_cron job_env_watch (every 5 min, only when due)
  -> POST {ORDELO_CONTROL_URL}/env-hooks/watch          watomation/routers/env_hooks.py (200 at once, work in the background)
  -> status of the services on test, health of their test hosts, `down` = on test AND not answering
  -> env_watch_claim(down)  ->  one Telegram message per recipient through the restaurant-admin bot (channels/telegram/env_alerts.py)
  -> env_watch_record(ok, failed)
```

- **Due** when `ordelo_env_on_test()` lists a service, `app_url_moved` is true, or an outage is open. A restaurant in test
  alone is not due: it needs no test host. No `ORDELO_CONTROL_URL` means a warning and no call.
- **Alert** on the 2nd failed check. One fine check in between does not reset the count, two in a row do. **Repeat** about every 30 minutes (29 minutes or more since the last delivered
  message, so schedule jitter does not skip a tick), naming what is down at that moment. **One recovery message** on the 2nd
  all-fine check in a row after an alert was really delivered; no alert delivered means no recovery message. A check the watch could not
  run counts as neither failed nor fine. Checks closer than 4 minutes count once, and a claim not recorded within 4 minutes is
  dropped, so a backend that died cannot silence the alert for ever. Delivery is at least once.
- **Who:** Overwatch admins with a linked Telegram chat (the `ordelo_wa_support_recipients()` rule, plus the Telegram user id).
- **Reach:** someone the message did not reach is tried once more in the same run. A service that is command line only gets its
  `python -m ordelo_env` command in the message, not the link.
- **The link:** each alert carries a personal sign-in link, single use, valid 30 minutes, on `ORDELO_CONTROL_PORTAL_URL`
  (`https://restaurant.ordelo.app`), ending in `?to=environment` so it opens the Environment page. The sign-in on that host
  must accept it during a test (frontend `lib/dashboard-activation.ts`). Link previews are off.
- **Not covered:** the prod backend itself being down (nothing can send the alert or switch from the portal; the CLI still
  works), and a restaurant left in test mode (the banner shows it; no alert).
  Also `ORDELO_APP_URL` set by hand to a host that is not in `config/environments.yaml`: it has no health path to probe, so it
  counts as "could not check" and the banner is the only sign.

Rules, grants and operator SQL (state, reset, drop, the schedule line) are in the headers of the two SQL files.

## 6. Caches

The projection queues cache resets with `pg_net` whenever it really changes `admins`, hours or city, for every writer.
`pg_net` sends only after commit, and nothing on rollback. Targets:

- `ORDELO_APP_URL` + `/internal/cache/reset?rest_ref=<REF>` (OrdeloAgent restaurant cache, one hour);
- `<REF>_APP_URL` + `/internal/cache/reset?scope=restaurant_master`, when that key exists (restaurant-agents apps).

`ordelo_env` also calls those two and the frontend's `/api/reset-config-cache` (hours cache, 60 seconds) after a mode
switch. Service URL changes also invoke the dependent resets, but only after **every** write of the command has
committed, each distinct reset once (`Switchboard._reset_all` in `ordelo_env/switchboard.py`). Earlier the resets ran
after each service, so on a return to prod the first one still called the laptop and failed:

| Changed configuration | Reset endpoints |
| --- | --- |
| `ORDELO_APP_URL` | Frontend `/api/reset-config-cache` |
| `ORDELO_WA_APP_URL` | OrdeloAgent `/internal/cache/reset` |
| `RESTAURANT_MENU_APP_URL` | Both endpoints |

The backend reset includes the five-minute Ordelo customer API URL cache; the frontend reset includes the rider agent URL, flags and restaurant hours. A failed reset returns `reset_failed` with the individual HTTP outcomes (a second audit row follows the `ok` row); repeat the same apply to retry without writing the URL again.

All caches are per process. The resets go to the host the `ordelo_config` row names at that moment: while
`ORDELO_APP_URL` points at the local tunnel, production OrdeloAgent keeps its cache until it expires.

## 7. Order intake

`order_intake_block` (inside `create_food_order_with_items`) asks `restaurant_mode_intake` first:

| result | when | customer sees |
|---|---|---|
| `ok` | live, or test with a `TEST3100` item, or an unknown restaurant (old behaviour) | order goes ahead |
| `mode_closed` | the restaurant is closed | "Sorry, the restaurant is not taking orders right now." |
| `test_only` | test mode and no `TEST3100` item | the same message |
| `mode_check_failed` | the mode check itself errored | the same message, and an Overwatch alert |

Refusals write nothing and raise SQLSTATE P0C01 with the guard JSON in DETAIL. The mode check fails closed; the older
closed-date and hidden-item checks still fail open. The Overwatch alert names only the restaurant code, never the order
reference (`utils_common/order_management/order_service.py` `alert_mode_check_failed`; web checkout sends it after the
transaction rolls back).

## 8. What the storefront and sys-admin page show

- `GET /api/restaurant-hours/<id>` returns `{openingHours, closed}`. `closed` is true when the restaurant's `mode` is
  `closed` (`lib/restaurantHours.ts` `getRestaurantHoursState`, cached 60 seconds). Before this change a schedule with
  no windows was read as "open 24/7". `lib/storefront/useAvailability.ts` computes `open = !closed && (alwaysOpen || openByHours)`, so a closed restaurant
  shows "Closed" and checkout is blocked in the page (the database refuses anyway).
- The sys-admin page shows the mode, the regular and in-force hours and city, the ordered admins (from
  `admin_memberships`) with names, and "Recent changes" with undo. The built, not yet deployed version also has the live / test / closed
  control, test admins, closed dates and special hours, and a config editor for the restaurant's own keys (`_APP_URL`
  read-only, secrets never shown). Closed dates stay off until `REST_DASHBOARD_HOURS_EDITS` lists the restaurant. The CLI
  stays the documented path for agents.
- Frontend and backend must be deployed together. The old production sys-admin page writes `admins` directly, which is
  now refused.

## 9. Database objects

| Object | Defined in | Python / frontend caller | Tests |
|---|---|---|---|
| `restaurant_master` mode and regular columns | `ordelo_datamodels/core/restaurant_master.sql` | every reader of `admins`, hours, city | `tests/sql/test_restaurant_mode_sql.py` |
| `restaurant_admin.name`, `admin_roster_status` | `restaurant_admin/admin_roster.sql` | `ordelo/admin_roster.py` | `tests/sql/test_admin_roster_sql.py` |
| `restaurant_admin_membership`, `admin_membership_*`, `admin_set_name`, `admin_memberships` | `restaurant_admin/admin_membership.sql` | `ordelo/admin_roster.py`; sys-admin GET | `tests/sql/test_admin_membership_sql.py` |
| `restaurant_tester_membership`, `admin_tester_add/remove`, `admin_testers` | `restaurant_admin/tester_membership.sql` | `ordelo/admin_roster.py`, `rest_update.py` | `tests/sql/test_tester_membership_sql.py`, `tests/ordelo/test_admin_roster.py` |
| projection, 5 triggers, `restaurant_set_mode`, `restaurant_mode_intake` | `restaurant_admin/restaurant_mode.sql` | `ordelo/restaurant_mode.py` `set_mode`; `ordelo_env/adapters/restaurant.py` | `tests/sql/test_restaurant_mode_sql.py`, `tests/ordelo/test_restaurant_mode.py` |
| `restaurant_settings_audit.target/mode`, `restaurant_setting_change/revert`, `sysadmin_restaurant_save` | `restaurant_admin/restaurant_settings.sql` | sys-admin PATCH and revert routes | `tests/sql/test_restaurant_settings_sql.py` |
| `rest_admin_hours_*` | `restaurant_admin/restaurant_service_hours.sql` | restaurant dashboard hours page | `tests/sql/test_restaurant_service_hours_sql.py` |
| `order_intake_block` | `ordering/order_intake_guard.sql` | `create_food_order_with_items` | `tests/sql/test_order_intake_guard_sql.py` |
| `create_food_order_with_items` | `ordering/create_food_order_with_items.sql` | `order_service.py`, `web_checkout.py` | `tests/utils_common/order_management/test_order_refusal.py` |
| `restaurant_admin_label` (prefers `name`) | `restaurant_admin/restaurant_order_decision.sql` | order cards | `tests/sql/test_restaurant_decision_sql.py` |
| `restaurant_menu_table`, `<ref>_menu` | `ordering/menu_item_visibility.sql`, `core/menus.sql` | `restaurant_set_mode` (TEST3100 item) | `tests/sql/test_restaurant_mode_sql.py` |
| `restaurant_mode_options`, `restaurant_mode_pool_state` | `restaurant_admin/restaurant_mode.sql` | `ordelo_env/adapters/restaurant.py` `RestaurantClient.options` (the CLI's restaurant list; `GET /sys-admin/env`) | `tests/sql/test_restaurant_mode_sql.py` |
| `ordelo_env_switch_log` | `platform/ordelo_env_switch_log.sql` | `ordelo_env/switchboard.py` `AuditClient` | `tests/sql/test_ordelo_env_switch_log_sql.py`, `tests/ordelo_env/` |
| `ordelo_env_on_test` | `platform/ordelo_env_switch_log.sql` | `job_env_watch` and `env_hooks.py` (watch, not applied); frontend `app/sys-admin/_components/onTest.ts` (the banner) | `tests/sql/test_ordelo_env_switch_log_sql.py` |
| table `ordelo_env_watch_state`, `env_watch_recipients`, `env_watch_claim`, `env_watch_record` (not applied to live) | `platform/ordelo_env_watch.sql` | `channels/telegram/env_alerts.py` (claim, send, record) through `watomation/routers/env_hooks.py` `POST /env-hooks/watch` | `tests/sql/test_ordelo_env_watch_sql.py`, `tests/channels/telegram/test_env_alerts.py`, `tests/watomation/routers/test_env_hooks.py` |
| `job_env_watch` (not applied, not scheduled) | `platform/job_env_watch.sql` | none (SQL only: pg_cron every 5 minutes, POSTs `{ORDELO_CONTROL_URL}/env-hooks/watch` only when due) | `tests/sql/test_ordelo_env_watch_sql.py` |
| `sysadmin_config_save`, `sysadmin_hours_dates`, `sysadmin_hours_date_save` | `restaurant_admin/restaurant_settings.sql`, `restaurant_admin/restaurant_service_hours.sql` | the Restaurants page (`restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/config`, `dates`) | `tests/sql/test_restaurant_settings_sql.py`, `tests/sql/test_restaurant_service_hours_sql.py` |

All new functions are `REVOKE ALL ... FROM PUBLIC, anon, authenticated` and granted to `service_role`. The new tables
have RLS on with no policies.

## 10. Rebuilding from the files

The owner files above hold every schema object of this module. `ordelo_datamodels/migrations/restaurant_mode_p1.sql`
contains no schema changes: it is the one-off **data** fill that gave the existing restaurants their modes, regular
values, memberships, testers and names. Nothing in it needs folding back into the owner files.

**What was proven.** `python scripts/datamodels/drift_check.py` (12 Dec 2026, after the rollout) builds a throwaway
local database from the files and compares it with live, object by object (functions, tables, columns, constraints,
indexes, grants, RLS, policies, views, triggers, cron jobs). For every object of this module there is no difference
apart from the local `MAINTAIN` grant noise (PostgreSQL 17 locally adds `m` to table grants; live is 15) that every
table shows. The total still reports differences: those are that noise plus older, unrelated items listed in
[to-do.md](to-do.md#rebuild-from-files-gaps-drift-check-12-dec-2026).

**How to rebuild the objects on an empty database** (the path the drift check uses):

1. Create the extensions and Supabase schemas first: `pg_net` (schema `net`, needed by the mode triggers'
   cache resets), `pg_cron`, `pgcrypto`, `uuid-ossp`, `vector`, `postgis`, the `pgmq` schema, and the Supabase roles `anon`, `authenticated`, `service_role`
   (`scripts/datamodels/drift_stubs.sql` shows the minimum).
2. Create the objects other repositories own (`ordelo_datamodels/external_objects.json`).
3. Apply every `.sql` file under `ordelo_datamodels/` except `migrations/`, `_archive/` and the `test_support/`
   fixtures. File order does not have to be exact: apply statement by statement and re-run the failed statements until
   none fail (dependencies resolve on a later pass). For this module the relative order is: `core/` files
   (`restaurant_master`, `ordelo_config`, `menus`, `rider_master`) → `admin_roster` → `tester_membership` → `admin_membership` →
   `auth_sessions`, `restaurant_settings`, `restaurant_service_hours` → `menu_item_visibility`, `order_intake_guard`,
   `create_food_order_with_items` → `restaurant_mode` → `platform/ordelo_env_switch_log`.
4. Cron schedules that the files keep only as commented operator SQL are not created by step 3; see to-do.md.

`tests/sql/conftest.py` `MIGRATION_FILES` is a different list: it applies a subset on top of the test stand-ins in
`tests/sql/minimal_schema.sql`, so it is not a rebuild order.

The first-fill migration and `scripts/restaurant_mode/live_apply.sql` are historical; the latter is superseded and must not be re-run after the old `is_tester` column is dropped. Follow the approved ADR 0024 plan and its ordered scripts for the rollout and remaining legacy cleanup.


## 11. Historical live state after the rollout (12 Dec 2026)

This snapshot predates the 16 December changes; INDI was subsequently removed. Do not use it as current state.

- Live restaurants (BNAT, CHKS, CRMS, ELAB, ELAS, SFCS, WREN): mode `live`, admins, hours and city unchanged.
- STRK, CRDO, INDI: mode `test`. STRK's and CRDO's regular hours and city came from their old switch files' production
  blocks. CRDO's members are 447448440754 and Hyder (447345197443, added 02:55 UTC, plan P18). INDI has no members and
  `regular_city = dummy`, so it cannot go live and cannot move riders back.
- Testers: the three developers named in ADR 0023 section 2.
- The old switch files (`notebooks/db_queries/switch_test_prod_queries/`, the database-operations skill's references,
  the copies in restaurant-agents and sfcs) are retired: their content is commented out under a RETIRED header.

## 12. Testing a restaurant end to end

1. Put the restaurant in test: `python -m ordelo_env apply --to test STRK` (after the ADR 0024 rollout, every switch
   into test moves the shared `test_riders` pool to `dummy`). Switch services to the local hosts only if you are testing local code (runbook section 5).
2. Place a `TEST3100` order and act on it in Telegram with the
   [verify-test-order-local-setup skill](../.claude/skills/verify-test-order-local-setup/SKILL.md). Its
   `chrome_order.py` works with Telegram Web's split view (two accounts side by side): panes are matched to Telegram
   tabs by position, and `CO_TG_ACCOUNT=1|2` picks the account when both panes show the same bot.
3. Cards go to that restaurant's testers (the roster in force), including any regular admin who is also a tester.
4. Put the restaurant back to the mode you found it in (`status` shows it), and services back to prod (runbook
   section 7).

## 13. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `... is derived; use ...` error | A direct UPDATE of a derived column | Use the function the error names (4.4) |
| `no_members` | Going live with no active membership | Add an admin (4.2) first |
| `no_regular_city` | Leaving test while `regular_city` is null or `dummy` | Correct the regular city through the approved operator procedure before switching |
| `no_testers` | Entering test without a tester for this restaurant | Add one with `admin-tester --rest-ref REF --phone PHONE --set on --by operator:NAME` |
| `last_tester` | Removing the last tester while in test | Add a replacement first |
| `bad_riders` | Shared pool missing, empty, invalid or contains unknown riders | Correct `ordelo_config.test_riders` through an approved change |
| `last_member` | Removing the last admin of a live or closed restaurant | Add the replacement in the same save |
| Undo returns `mode_changed` | The change was made in another mode | Make the edit again in the current mode |
| Real admin gets no cards | The restaurant is in test | Expected; switch it to live or closed (they can still link to Telegram meanwhile) |
| Storefront still shows old hours | Process cache (60 s frontend, 1 h OrdeloAgent) | Re-run the same `ordelo_env apply` to retry resets, or wait |
| Order refused "not taking orders right now" | closed, or test without `TEST3100`, or `mode_check_failed` | Check `mode`; an Overwatch alert means the check errored |
| `ordelo_env` shows `drift` | The actual value differs from the last *committed* switch (`ok` or `reset_failed`) | Someone changed it outside the tool; check before applying |
| "the restaurant list could not be read" | `restaurant_mode_options` is not applied in the database, or the read failed | Apply `restaurant_admin/restaurant_mode.sql` (with approval); services still switch meanwhile |
| "The plan changed since it was shown" | Something moved between showing and applying | Nothing was written; read the new plan and apply again |
