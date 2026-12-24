# Database functions and code map

Read this when a result is unexpected, when the owner asks how a change is stored, or before changing the script.
Paths are from the OrdeloAgent repo root unless prefixed `restaurant-frontend/`. Line numbers checked 15 Dec 2026.

## Contents

1. Storage
2. Write functions the script calls
3. Read functions
4. Why direct writes fail (projection and triggers)
5. The portal paths this mirrors
6. Python wrappers
7. Decisions and docs

## 1. Storage

| Object | Defined at | Notes |
|---|---|---|
| `restaurant_master`: `city`, `regular_city`, `admins text[]`, `service_hours_json`, `regular_hours_json`, `auto_accept`, `mode` | `ordelo_datamodels/core/restaurant_master.sql:97,103,120,129` | `admins`, `city`, `service_hours_json` are derived from the mode (ADR 0023). |
| `restaurant_admin`: one row per phone (`name`, `channels`, `tuid`, `tcid`) | `ordelo_datamodels/restaurant_admin/admin_roster.sql:149` | Phone CHECK `^[0-9]{8,15}$`. No function deletes a row. |
| `restaurant_admin_membership`: who admins what (`rest_ref`, `phone`, `ord`, `added_by`, `removed_at`, `removed_by`) | `ordelo_datamodels/restaurant_admin/admin_membership.sql:42` | One active row per pair; removes are soft. |
| `restaurant_tester_membership`: per-restaurant testers and history | `ordelo_datamodels/restaurant_admin/tester_membership.sql` | One active row per pair; removes are soft. |
| `admin_roster` view: the roster in force | `admin_roster.sql:181` | Every authority check (Telegram link, portal, alerts) reads this. |
| `restaurant_settings_audit` | `ordelo_datamodels/restaurant_admin/restaurant_settings.sql:93` | `by_who` / `via` documented at `:100-101`. Membership changes do not write here (known gap, `docs/to-do.md`). |
| `ordelo_config` keys used: `TGRAM_REST_ADMIN_BOT_USERNAME`, `<REF>_DEFAULT_DELIVERY_PICKUP_TIME`, `<REF>_DEFAULT_COLLECTION_PICKUP_TIME`, `overwatch_list` | `admin_roster.sql:464-466`, `restaurant_settings.sql:178-185`, `admin_roster.sql:127` | Pickup keys are written only by `restaurant_acceptance_apply`; NULL leaves the row as `''`. |

## 2. Write functions the script calls

All are `REVOKE … FROM PUBLIC, anon, authenticated` and granted to `service_role`.

| Function | File:line | Returns | Writes |
|---|---|---|---|
| `admin_membership_add(p_rest_ref, p_phone, p_name, p_by, p_position)` | `admin_membership.sql:64` (grant `:101`) | `ok{position}`, `bad_phone`, `not_found`, `already_member` | Upserts the person (a non-null name overwrites, `:86-88`), inserts the membership; trigger re-projects `admins`. |
| `admin_membership_remove(p_rest_ref, p_phone, p_by)` | `admin_membership.sql:107` | `ok`, `not_found`, `not_member`, `last_member` (live/closed only) | Soft remove, closes the order gap. |
| `admin_membership_reorder(p_rest_ref, p_phones[], p_by)` | `admin_membership.sql:145` | `ok`, `not_found`, `mismatch` | `ord`. |
| `admin_set_name(p_phone, p_name, p_by)` | `admin_membership.sql:176` | `ok`, `not_found` | `restaurant_admin.name`. |
| `admin_tester_add(p_rest_ref, p_phone, p_name, p_by)` | `tester_membership.sql` | `ok`, `bad_phone`, `not_found`, `already_tester` | Creates the person if needed, then adds a per-restaurant tester. |
| `admin_tester_remove(p_rest_ref, p_phone, p_by)` | `tester_membership.sql` | `ok`, `not_found`, `not_tester`, `last_tester` | Soft-removes; the last tester is protected in test. |
| `admin_set_channels(p_phone, p_channels[], p_by)` | `admin_roster.sql:372` | `ok`, `not_found`, `bad_channels`, `not_linked` | `restaurant_admin.channels`. |
| `admin_unlink_telegram(p_phone, p_by)` | `admin_roster.sql:405` | `ok`, `not_found`, `not_linked` | Clears Telegram fields, channels to `{whatsapp}`, revokes sessions. |
| `restaurant_setting_change(p_rest_ref, p_setting, p_key, p_new, p_by, p_via, p_session)` | `restaurant_settings.sql:250` (grant `:684-690`) | boolean (false = no change); raises 22023 for an unknown restaurant | Through `restaurant_setting_write` (`:162-247`) plus one audit row. Settings used: `city` (key NULL), `hours_weekly` (key day or NULL for the week; stored dates kept, `:209-212`), `hours_date` (key `YYYY-MM-DD`, value NULL clears). In `test`, hours/city change only the current value (`:270`). |
| `restaurant_acceptance_apply(p_rest_ref, p_auto_accept, p_delivery_minutes, p_collection_minutes, p_version, p_by, p_via, p_session)` | `restaurant_settings.sql:349` | `ok`, `stale` (`:366`), `bad_minutes` (`:370`), `needs_defaults` (`:377-384`), `not_found` | `restaurant_master.auto_accept` and the two pickup keys, audited. |

## 3. Read functions

| Function | File:line | Used for |
|---|---|---|
| `admin_phone_digits(p_phone)` | `admin_roster.sql:109` | The database's phone rule (strip non-digits, 8-15). The script's normaliser is stricter. |
| `admin_memberships(p_rest_ref)` | `admin_membership.sql:209` (grant `:236`) | `{result, members[{phone, ord, name, is_tester, linked, channels, added_at, added_by}], history[]}` |
| `admin_testers(p_rest_ref)` | `tester_membership.sql` | Active testers and history; `ok`, `not_found`. |
| `admin_roster_status(p_rest_ref)` | `admin_roster.sql:435` | Roster in force with `linked`, `channels`, `paused`, `legacy_invite`. |
| `is_overwatch(p_phone)` | `admin_roster.sql:127` (grant `:143`) | Overwatch can link Telegram without a restaurant. |
| `restaurant_acceptance_state(p_rest_ref)` | `restaurant_settings.sql:317` | `{auto_accept, delivery{minutes, inherited, own}, collection{…}, version}`. Use `own`, never `minutes`, for fields you are not changing, or an inherited default gets pinned. |
| `service_hours_valid_day(p_intervals)` | `ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql:156` (grant `:397-402`) | ≤ 6 windows, `HH:MM`, start < 24:00, start < end ≤ 48:00, no overlap. |
| `service_hours_day(p_hours, p_date, p_use_dates)` | `restaurant_service_hours.sql:81` | That date's windows; the early-close cut copies `rest_admin_hours_close_date` (`:298-339`). |
| `restaurant_settings_changes(p_rest_ref, p_limit)` | `restaurant_settings.sql:431` | Recent audited changes (not a script command; use database-operations). |
| `restaurant_setting_revert(p_audit_id, p_by)` | `restaurant_settings.sql:453` | Undo one audited change in the same mode (not a script command). |

## 4. Why direct writes fail

| Function | File:line |
|---|---|
| `restaurant_mode_hours`: test = 24/7, closed = all days empty | `ordelo_datamodels/restaurant_admin/restaurant_mode.sql:60` |
| `restaurant_mode_apply_projection`: test roster = this restaurant's active testers, otherwise active members (`:105`); test city = `dummy` (`:110`) | `restaurant_mode.sql:75` |
| `restaurant_mode_master_before_fn`: refuses direct writes, messages at `:161-167` | `restaurant_mode.sql:142` |
| `restaurant_mode_membership_changed_fn`, `restaurant_mode_tester_membership_changed_fn` | `restaurant_mode.sql:213`, `:232` |
| `restaurant_mode_queue_reset_fn`: pg_net cache resets to `ORDELO_APP_URL` and `<REF>_APP_URL` | `restaurant_mode.sql:249` |
| `restaurant_set_mode` (used by `ordelo_env`, not this skill) | `restaurant_mode.sql:303` |
| `t_admin_link` roster check → `not_on_roster` | `admin_roster.sql:286-287` |

## 5. The portal paths this mirrors

| Portal | Frontend | Function chain |
|---|---|---|
| Actions → Accepting orders | `restaurant-frontend/app/rest-admin/actions/_components/AcceptanceCard.tsx`, `app/api/rest-admin/settings/acceptance/route.ts` | `rest_admin_acceptance_set` → `restaurant_acceptance_apply` |
| Actions → Closed dates and hours | `…/HoursCard.tsx`, `…/settings/hours/route.ts` | `rest_admin_hours_set_date/close_date/clear_date/set_weekly` (`restaurant_service_hours.sql:270-389`) → `restaurant_setting_change` |
| Actions → My alerts | `…/AlertsCard.tsx` | `rest_admin_alerts_*` (`restaurant_admin/rest_admin_dashboard_alerts.sql`) → `admin_set_channels`, `pause_start` |
| sys-admin → Restaurants (admins, city, weekly hours) | `restaurant-frontend/app/api/sys-admin/restaurants/[rest_ref]/route.ts` | `sysadmin_restaurant_save` (`restaurant_settings.sql:509`) → membership functions and `restaurant_setting_change` |

The `rest_admin_*` functions need a signed-in portal session id (`rest_admin_session_actor`,
`ordelo_datamodels/admin_dashboard/auth_sessions.sql:534`), so the script calls the functions they delegate to. The
sys-admin save sends the whole admin list at once; the script changes one admin per call instead.

## 6. Python wrappers (`ordelo/admin_roster.py`)

`set_channels` `:141`, `unlink_telegram` `:146`, `roster_status` `:151`, `membership_add` `:170`, `membership_remove`
`:178`, `membership_reorder`, `set_name`, `tester_add`, `tester_remove`, `testers`, `memberships`. Async, through
`client_ordelo_service` and `asyncio.to_thread` (`_rpc`, `:103`). The script runs them with `asyncio.run`; the
mapping is `WRAPPERS` in `scripts/rest_update.py`.

## 7. Decisions and docs

- ADR 0023 (`docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md`): derived roster, hours and city; no direct edits. ADR 0024 supersedes its global tester and rider-pool decisions.
- ADR 0018 (`docs/adr/0018-restaurant-dashboard-settings-are-audited-and-enforced-at-order-creation.md`): audited settings.
- ADR 0017: portal access is decided per request in SQL. ADR 0001: auto-accept needs defaults.
- `docs/restaurant-mode.md` §4 (how settings apply), §5.2 (`ordelo_env`), §6 (caches), §13 (troubleshooting).
- `docs/telegram-layer.md` "Onboarding a restaurant admin (operator SOP)".
- Plan and decision log: [git history](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/restaurant-update-skill-plan.md).
