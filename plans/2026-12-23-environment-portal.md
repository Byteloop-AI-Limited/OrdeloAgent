# Environment control in the System dashboard

**Status:** design agreed by the owner on 23 Dec 2026. Phase 1 is being implemented (section 11.6); the phase 1 SQL and the two control settings are live since 23 Dec 2026; no code is deployed.
**Branches:** `feature/ordelo-env-portal` in both repos, from `dev` (BE `149c7b7b`, FE `872ab37`). No worktrees.
**Implementation:** Claude Sonnet workers, medium effort, through the pi-rex skill (section 11).
**Owner decisions:** collected in a grilling session on 23 Dec 2026 (section 0).
**Repos:** `BE` = this repo. `FE` = `/Users/basavaraj/bloop/restaurant-frontend`. No change is planned in `restaurant-agents`, so it has no branch.
**Production:** every SQL apply, setting change, deploy and live switch needs the owner's approval at the time (section 9).

**Goal:** Overwatch can do these from the System dashboard, on a phone, without a terminal:
- put a restaurant in live, test or closed mode;
- change its hours, closed dates and test admins;
- switch the Ordelo stack (app URLs, WhatsApp, Telegram) between test and prod;
- see when something has been left on test, and get back to prod when the laptop is off.

---

## 0. Owner decisions (resolved 23 Dec 2026)

| # | Question | Decision |
|---|---|---|
| Q1 | Who may switch | **All of Overwatch.** No separate operators list. |
| Q2 | Which services | **One Ordelo stack control, plus an individual switch for each of its 7 services.** `elas_agent`, `elas_waba`, `sfcs_agent`, `bnat_agent` and `wren_agent` are view-only in the portal and stay CLI-only. |
| Q3 | Something left on test | **Banner on every System dashboard page, and an Overwatch alert** when routing is on test and the test host is down. The alert must not depend on the laptop. |
| Q4 | Code structure | **One switching module.** The CLI, the web route and the watch are thin callers of it. |
| Q5 | Closed dates | **Follow the existing setting** `REST_DASHBOARD_HOURS_EDITS`. Turn on STRK, CRDO, CHAI and CRMS first. ELAS, CHKS, SFCS and BNAT follow once their deployed agent is known to handle dates. This also opens the control on those restaurants' own dashboards. |
| Q6 | The config editor | **Close the bypass and record every change.** Only the restaurant's own keys. `*_APP_URL` is read-only and links to the Environment page. Every change can be undone. |
| Q7 | Which restaurants | **All restaurants in the database**, with limits shown (Test is greyed out with a reason). The `restaurants` list in `environments.yaml` goes; the CLI reads the database too. |
| Q8 | Recovery | **A sign-in link in the alert**: personal, single-use, 30 minutes, opening the Environment page on `restaurant.ordelo.app`, which must accept it even during a test. |
| Q9 | How to test (added after the plan was agreed) | **Use the local servers through their Cloudflare hosts. Do not switch any service to test.** If a switch were ever unavoidable, only `ORDELO_APP_URL`. This plan needs none (section 9.2). |
| Q10 | Who implements | **Subagents through pi-rex: Claude Sonnet, medium effort.** The main chat stays small: it briefs, checks and decides. |
| Q11 | Prod backend host | **`https://rider-agent.ordelo.app`** is the right one, so it is the control host. |
| Q12 | WREN | **A test service: `wren_agent` gets the same addresses as `elas_agent`** in the YAML. The live `WREN_APP_URL` is left as it is (owner, 23 Dec: ignore WREN for now). |
| Q13 | Release (added during phase 1) | **Everything that is deployed goes live. No local environment controls a release.** See 1.5. |

---

## 1. Agreed rules

### 1.1 Switching
1. Every switch is **plan, then apply**. Apply plans again just before writing. If anything differs from what the person confirmed, it writes nothing and returns the new plan.
2. The portal can switch only the members of `ordelo_stack`, and any restaurant. The server enforces this; hiding a button is not the control.
3. The portal has no `force`. An unknown state is resolved from the CLI.
4. At most one restaurant per switch (unchanged).
5. Switching a service to test still requires its test host to be healthy (unchanged).
6. The audit actor is `sys-admin:<phone>` from the portal and the login name from the CLI.
7. **Cache resets run once, after all writes.** Today they run after each service, so on a return to prod the first one still calls the laptop and fails.
8. A lost reply is never treated as success or failure. The page re-reads the status.

### 1.2 Restaurant mode
1. The rules in ADR 0023 and ADR 0024 do not change. `restaurant_set_mode` is not modified.
2. The confirmation must state the effects outside the restaurant: entering test moves the shared rider pool to the dummy town, car and in shift; leaving test moves it to that restaurant's regular city.
3. Test is greyed out with a reason when the restaurant has no test admin or no menu table.

### 1.3 Settings
1. A config key belongs to a restaurant only if it starts with `<REST_REF>_`. The current "contains" match goes.
2. `*_APP_URL` keys are never written from the config editor.
3. Changes to hours, dates or city made while in test change only the values in force, and are discarded when the restaurant leaves test (unchanged). The page says so.

### 1.4 The control host
The portal reaches switching, and the watch runs, on a **fixed** backend that a switch never moves: the prod backend. Without it, putting the stack on test would route the "go back to prod" button to the laptop. See [ADR 0027 (proposed)](../docs/adr/0027-environment-control-runs-on-a-fixed-control-host.md).

### 1.5 Release
1. Deployed code is live. No feature flag or environment variable hides unfinished work, so a phase is deployed only when it is complete and its SQL is applied.
2. Deployed code takes its behaviour from the database settings only. The two local overrides in 4.3 are ignored in a production build, and a test proves it.
3. No switch or release depends on a check that runs on a laptop.
4. `REST_DASHBOARD_HOURS_EDITS` (Q5) stays: it is an existing database setting for each restaurant, not a release flag.

---

## 2. Starting state (checked 23 Dec 2026, read-only)

| Fact | Evidence |
|---|---|
| Every service is on prod and up, except `wren_agent`: `WREN_APP_URL` points at a test host that is down. All 10 restaurants are live. | `python -m ordelo_env status` with the environment loaded; took 11.6 s |
| Both recent returns to prod (21 and 22 Dec) recorded `reset_failed` | `ordelo_env_switch_log`; cause in `cli.py` `_apply` :165 and `_RESET_TARGETS` in `adapters/ordelo_config_url.py` |
| CHKS shows drift that is not real | `_status` :82 compares with the latest *attempt*, and that attempt failed |
| Every restaurant has a linked test admin | `restaurant_tester_membership` |
| `REST_DASHBOARD_HOURS_EDITS` is empty, so closed dates are off everywhere | `ordelo_config` |
| Overwatch has 3 people | `ordelo_config.overwatch_list` |
| Sign-in on `restaurant.ordelo.app` is refused while the frontend is on test | `FE/lib/dashboard-activation.ts:124-128`: the POST origin must equal `RESTAURANT_MENU_APP_URL` |
| The config editor can update **any** `ordelo_config` key, unaudited | `FE/app/api/sys-admin/restaurants/[rest_ref]/config/route.ts` PATCH; the key is not checked against the restaurant |
| An unknown sys-admin cookie gives a 500, not a 401 | `BE/watomation/routers/sys_admin_auth_session.py:43-70`: `maybe_single()` returns `None` for no rows. Read in the installed client's source, not reproduced |

---

## 3. Architecture

### 3.1 The switching module

**Today.** The rules for a safe switch (preconditions, order, retries, audit, resets) are private functions in `ordelo_env/cli.py`. A second caller would have to import CLI internals or copy them.

**Planned.** One deep module, `ordelo_env/switchboard.py`. Three calls hide the adapters, the audit, health checks, reset order and retry rules.

```
 CLI  ordelo_env/cli.py ────────────┐
 Web  routers/sys_admin_env.py ─────┼──> Switchboard: status / plan / apply
 Watch routers/env_hooks.py ────────┘         │
                                              │ seam: Adapter (exists, unchanged in shape)
          ┌──────────────────┬────────────────┼─────────────────┐
     ConfigUrlAdapter    WabaAdapter    TelegramAdapter   RestaurantAdapter
```

- **Leverage:** three callers, one set of rules. The stale-plan and reset-order fixes are made once.
- **Locality:** result strings, drift and retry live in one file.
- **Deletion test:** removing the module would put the same rules back in all three callers, so it earns its place.
- **Seams:** the adapter seam already has four real adapters and test fakes. No new seam is added. Tests go through the module's interface with those fakes.

```python
@dataclass(frozen=True)
class Plan:
    id: str               # sha256 of the sorted rows, see below
    rows: list[dict]      # the row shape the CLI prints today

@dataclass(frozen=True)
class Outcome:
    result: str           # applied | plan_changed
    plan: Plan            # for plan_changed: the new plan, nothing written
    rows: list[dict]
    summary: dict         # done / failed / skipped, as today

class Switchboard:
    async def status(self, names: list[str] | None = None) -> list[dict]: ...
    async def plan(self, names: list[str], to: str, *, force: bool = False) -> Plan: ...
    async def apply(self, names: list[str], to: str, *, plan_id: str, actor: str, force: bool = False) -> Outcome: ...
```

- **Plan id:** a hash over each row's name, from, to, destination, changes, result, retry flag and `Observation.raw`. It is stateless, so it survives a restart. `raw` is hashed and never returned, because it can hold a full URL.
- **Remaining race:** WhatsApp, Telegram and mode writes have no compare-and-set. Two people applying within the same second or so can still overlap. Config URL writes stay compare-and-set. Accepted.
- **Audit:** the `ok` row is appended straight after each write, so a crash cannot hide a switch. If that target's resets fail later, a second `reset_failed` row follows, and the existing retry path picks it up.
- **Drift:** compares with the latest *committed* result (`ok`, `reset_failed`). This removes the false CHKS drift.
- **Status:** targets are read concurrently with a 10 s limit each. A failed read reports a reason instead of a bare `unknown`.

### 3.2 Request path

```
Browser ─> FE /api/sys-admin/env/*  (same-origin check, sys-admin cookie)
              └─> ORDELO_CONTROL_URL /sys-admin/env/*  (require_sys_admin)
                     └─> Switchboard ─> Meta / Telegram / ordelo_config / restaurant_set_mode
```

Hours, dates, test admins and config go straight from FE to database functions, as the Restaurants page does today. Only switching needs the backend, because it holds the Meta and Telegram credentials.

### 3.3 Other candidates looked at

| Candidate | Strength | Outcome |
|---|---|---|
| One FE proxy module for backend calls. Two payout routes hold the same 40 lines; env would add three more. | Strong | In phase 1: `FE/lib/sys-admin-backend.ts` |
| One audited write path for config | Strong | In phase 1 (Q6) |
| One "what is on test" rule for the banner and the watch | Strong | In phase 1: `ordelo_env_on_test()` |
| Split `useRestaurantsEditor.ts` (363 lines: details, roster, config, save). If the re-read after a save fails, the config save is skipped (:291-297). | Worth exploring | Not in scope. New controls get their own hooks so it does not grow. |
| Server-stored plans with an expiry | Speculative | Rejected: the hash needs no storage. |

These are recorded here instead of in the separate HTML report the architecture skill usually makes.

---

## 4. Contracts

### 4.1 HTTP (BE, on the control host)

All need the sys-admin session (`Authorization: Bearer <cookie>` and `X-Dashboard-User-Agent`).

| Route | Body | Returns |
|---|---|---|
| `GET /sys-admin/env` | none | `{checked_at, stack: [names], services: [row + switchable], restaurants: [row + options]}` |
| `POST /sys-admin/env/plan` | `{names, to}` | `{plan_id, rows}` |
| `POST /sys-admin/env/apply` | `{names, to, plan_id}` | `200 {rows, summary}`, or `409 {error: "plan_changed", plan_id, rows}` with nothing written |

- `names` accepts `ordelo_stack`, a stack member or one `rest_ref`.
- Errors: `400 bad_target`, `401 sys_admin_session_required`, `403 not_switchable`, `409 plan_changed`, `422 validation_error`, `500 apply_failed`, `503 session_store_unavailable`, `503 restaurants_unavailable`.
- FE adds `unknown_outcome: true` when an apply gets no reply, an unreadable one or a server error. The page must then re-read the status, not say "failed".
- `restaurants_error` in the GET is text when the restaurant list could not be read, otherwise null.
- A partly failed switch is still 200. The rows say which part failed.

### 4.2 SQL

| Function | File | Returns |
|---|---|---|
| `restaurant_mode_options()` | `restaurant_admin/restaurant_mode.sql` | Array of `{rest_ref, rest_name, mode, mode_since, regular_city, members, testers, has_menu, test_blocked: [], live_blocked: [], closed_blocked: []}`; `members` and `testers` are counts. Reason codes match `restaurant_set_mode` (`no_testers`, `no_members`, `no_regular_city`, `bad_riders`), plus `no_menu`. |
| `ordelo_env_on_test()` | `platform/ordelo_env_switch_log.sql` | `{services: [{name, since, actor}], restaurants: [{rest_ref, since}], app_url_moved}`. A service counts when its latest committed row is `test`. `app_url_moved` catches `ORDELO_APP_URL` being changed outside `ordelo_env`. |
| `sysadmin_config_save(p_rest_ref, p_updates jsonb, p_by)` | `restaurant_admin/restaurant_settings.sql` | `ok` + `changed`, or `not_found`, `not_owned`, `read_only`, `unknown_key`, `bad_minutes`, `bad_payload` (+ `key`), `needs_defaults`. All or nothing. Keys named like a secret are `read_only`. |
| `sysadmin_hours_dates(p_rest_ref)` | `restaurant_admin/restaurant_service_hours.sql` | `{result, editable, mode, target, today, last_date, dates}` |
| `sysadmin_hours_date_save(p_rest_ref, p_date, p_action, p_intervals, p_from, p_by)` | same | `p_action`: `set`, `close`, `clear`. Results: `ok`, `unchanged`, `disabled`, `bad_date`, `bad_time`, `bad_intervals`, `not_found`, `bad_payload` |
| `env_watch_claim(p_down text[])` | `platform/ordelo_env_watch.sql` (new) | `{action: none / alert / repeat / recovered, names, recipients: [{name, tuid, tcid}]}` |
| `env_watch_record(p_ok int, p_failed int)` | same | `{result: recorded}`. If nothing was delivered, the claim is released so the next run tries again. |
| `job_env_watch()` | `platform/job_env_watch.sql` (new) | Posts to the control host only when due |

Rules for all of them: 13-section header, idempotent, `REVOKE ALL ... FROM PUBLIC, anon, authenticated`, execute for `service_role` only.

### 4.3 Settings (`ordelo_config`)

| Key | Value | Used by |
|---|---|---|
| `ORDELO_CONTROL_URL` | `https://rider-agent.ordelo.app` | FE env proxy, `job_env_watch`, `ordelo_env_on_test` |
| `ORDELO_CONTROL_PORTAL_URL` | `https://restaurant.ordelo.app` | Recovery link, FE activation |

Neither key is in `environments.yaml`, so no switch can move them. 

**FE env variables for local testing.** They go in `FE/.env.local` (ignored by git). `lib/local-override.ts` returns nothing in a production build, so they cannot affect a deployed site even if someone sets them there:

| Variable | Local value | Effect |
|---|---|---|
| `CONTROL_BACKEND_URL` | `https://rider-agent-test.ordelo.app` | The env proxy calls the local backend |
| `SYS_ADMIN_EXTRA_ORIGIN` | `https://restaurant-test.ordelo.app` | System dashboard sign-in works on the test host while routing stays on prod |

---

## 5. Code map: BE

### 5.1 Phase 1: switching module, route, SQL

| File | Change |
|---|---|
| `ordelo_env/switchboard.py` **new** | `Switchboard`, `Plan`, `Outcome`. Move in from `cli.py`: `AuditClient` :30, `Runtime` :52, `build_runtime` :59, `_status` :82, `Planned` :119, `_plan` :125, `_apply` :165. Add the plan id, final reset pass, concurrent status and `switchable(name)`. |
| `ordelo_env/cli.py` | Keep `_render` :195, `parser` :219, `run` :235, `select_names` :259, `main` :269. `run` calls the module. Interactive use passes the id of the plan it showed. Keep the lazy imports so `--help` needs no settings. Re-export `AuditClient` and `Runtime` for the tests. |
| `ordelo_env/model.py` | `Environments` :41 and `load_environments` :66: drop `restaurants` from the YAML and add `portal` (an alias name). `select` :46 takes the restaurant names as an argument. |
| `ordelo_env/adapters/__init__.py` | `Observation` :23 gains `error: str \| None`. `UrlAdapter.observe` sets it to the exception class only, never the text. `Result` :38 gains `resets`, a tuple of reset targets to run later. |
| `ordelo_env/adapters/ordelo_config_url.py` | `ConfigUrlAdapter.apply` :92+ returns its `_RESET_TARGETS` rather than calling them. `reset_cache` :56 is called by the module, deduplicated by (key, path, params). |
| `ordelo_env/adapters/restaurant.py` | `RestaurantAdapter.apply` :44-98 returns its three resets the same way. `RestaurantClient` :23 gains `options()` over `restaurant_mode_options`. Keep the lazy `ordelo.restaurant_mode` import. |
| `ordelo_env/adapters/waba_webhook.py`, `telegram_webhook.py` | Report the error class on a failed read. No change to writes. |
| `config/environments.yaml` | Delete `restaurants:` (:101 to end). Add `portal: ordelo_stack`. Move the "ELAS and CHKS share one number" note to `docs/restaurant-mode.md`. |
| `watomation/routers/sys_admin_env.py` **new** | The three routes in 4.1. Thin: validate, call `Switchboard`, map results. Builds its `httpx.AsyncClient` per request. |
| `watomation/routers/sys_admin_auth_session.py` | `require_sys_admin` :43-70: treat a `None` response as no session (401) and **return** the principal id for the audit actor. |
| `watomation/fapp_ordelo_agent.py` | Include the new router after `sys_admin_auth_session.router` (~:168). |
| `ordelo_datamodels/restaurant_admin/restaurant_mode.sql` | Add `restaurant_mode_options()` beside `restaurant_set_mode` :323. Move its menu-table check into a shared helper only if that needs no behaviour change. |
| `ordelo_datamodels/restaurant_admin/restaurant_settings.sql` | New setting `config`, keyed by `config_key`, in `restaurant_setting_value` :150, `_write` :191 (**update only, never insert**) and the allowed list in `restaurant_setting_revert` :482. Add `sysadmin_config_save` after `sysadmin_restaurant_save` :541. It checks ownership with `left(key, length(prefix)) = prefix`, not `LIKE`, because `_` is a wildcard. It sends the two pickup-minutes keys to their existing settings. |
| `ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql` | Move the "close from a time" calculation out of `rest_admin_hours_close_date` :343 into `service_hours_cut_day(p_hours, p_date, p_from)`. Add the two `sysadmin_` functions. Both use `rest_admin_hours_check` :297, `service_hours_valid_day` :165 and `restaurant_setting_change` with via `sys-admin`. |
| `ordelo_datamodels/platform/ordelo_env_switch_log.sql` | Add `ordelo_env_on_test()`. Update HOW IT FITS, CALLED BY and PYTHON MODEL. |
| `pyproject.toml` | Declare `pyyaml`. Today it is present only because langchain needs it, and the web app will now import it. |

**If the restaurant list cannot be read, service switches must still work from the CLI.** Only restaurant names then fail, with a clear message.

### 5.2 Phase 4: watch, alert and recovery link

| File | Change |
|---|---|
| `ordelo_datamodels/platform/ordelo_env_watch.sql` **new** | One-row state table and the two `env_watch_` functions. Alert after 2 failed checks, repeat every 30 minutes, one recovery message. Two fine checks in a row clear a failure or end an outage (changed after R4: a laptop that comes and goes must still alert). Recipients use the same rule as `ordelo_wa_support_recipients()` (`ordelo_wa_support_case.sql:116`), plus `tuid`. |
| `ordelo_datamodels/platform/job_env_watch.sql` **new** | pg_cron, every 5 minutes. Due when `ordelo_env_on_test()` lists a service, `app_url_moved` is true, or an outage is open. Uses `net.http_post` to `ORDELO_CONTROL_URL`, as `ordelo_wa_support_case.sql` does. Leave `app_hook_post` alone. A missing control URL raises a warning. |
| `watomation/routers/env_hooks.py` **new** | `POST /env-hooks/watch`: answers 200 and runs the check in the background, like `sweep_hooks.py`. No secret needed: the claim is in SQL, so a forged call only checks early. |
| `channels/telegram/env_alerts.py` **new** | Status for the names on test, claim, one message per person through the restaurant-admin bot (pattern: `support_alerts.py` `send_alerts`), record. Link previews off. |
| `ordelo/dashboard_links.py` | `issue(portal, actor)` :143 gains `origin: str \| None = None` and `to: str \| None = None`, for `sys_admin` only. The origin gets the same HTTPS checks as `_origin`. |

Example alert: *"Ordelo is on test and the test host is not answering: ordelo_api, telegram_rider. Orders are not being handled. Open the Environment page: …"*

---

## 6. Code map: FE

### 6.0 Phase 1: connection and sign-in

Sign-in comes first because every later check on the test host needs it. Today `restaurant-test.ordelo.app` refuses the sign-in POST with 403 (checked 23 Dec).

| File | Change |
|---|---|
| `lib/dashboard-activation.ts` | `configuredOrigin` :76 stays. For `sys_admin` only, `activateFromPost` :120+ also accepts `ORDELO_CONTROL_PORTAL_URL` and, in local development only, `SYS_ADMIN_EXTRA_ORIGIN`, and redirects to **the origin that matched**. Both must pass the same HTTPS checks. Rider and restaurant sign-in do not change. |
| `lib/sys-admin-backend.ts` **new** | `backendFetch(target, path, init)`: base URL, cookie and user-agent headers, a 28 s limit, one error shape. `target` is `app` (`getRiderAgentUrl`) or `control`. |
| `lib/config.ts` | `getControlUrl()`: `ORDELO_CONTROL_URL` (local development may override it, 4.3). No fallback to `ORDELO_APP_URL`; if missing, it fails. |
| `lib/sys-admin-origin.ts` **new** | Same-origin check for POSTs, as in `lib/web/origin.ts` |
| `app/api/sys-admin/env/route.ts`, `plan/route.ts`, `apply/route.ts` **new** | Thin proxies. `apply` passes 409 through. |
| `app/api/sys-admin/rider-payouts/report/route.ts`, `mark-paid/route.ts` | Use `backendFetch('app', …)`. No change in behaviour. |

### 6.1 Phase 2: Restaurants page

| File | Change |
|---|---|
| `components/portal/env/ModeControl.tsx`, `SwitchSheet.tsx`, `useSwitch.ts` **new** | Live / Test / Closed with reasons; the confirmation sheet; plan, confirm, apply and re-read. Used by both pages. |
| `app/sys-admin/restaurants/_sections/ModeSection.tsx` **new** | Shows `ModeControl`. Blocks a switch while the form has unsaved edits. Reloads the editor afterwards, since hours, city and roster change with the mode. |
| `app/sys-admin/restaurants/_sections/TestAdminsSection.tsx`, `_lib/useTestAdmins.ts` **new** | List, add and remove. Replaces the read-only list in `AdminsSection.tsx:126+`. |
| `app/api/sys-admin/restaurants/[rest_ref]/testers/route.ts`, `testers/[phone]/route.ts` **new** | `admin_tester_add` and `admin_tester_remove`, with `p_by: sys-admin:<phone>`. Turn a UK `07…` number into `447…` first, as `rest_update.py:67-81` does. Explain `last_tester` and `already_tester`. |
| `app/sys-admin/restaurants/_sections/ClosedDatesCard.tsx`, `_lib/useClosedDates.ts` **new** | Close all day, close early, special hours, clear. Shown inside `HoursSection.tsx`. When not enabled, shows why instead of controls. |
| `lib/hours-dates.ts` **new** | Date and interval helpers and messages moved out of `app/rest-admin/actions/_components/HoursCard.tsx`, used by both |
| `app/api/sys-admin/restaurants/[rest_ref]/dates/route.ts` **new** | GET and POST over the two `sysadmin_hours_` functions |
| `app/api/sys-admin/restaurants/[rest_ref]/config/route.ts` | GET: prefix match on `<REST_REF>_` with the wildcard escaped, and `read_only` per row. PATCH: one `sysadmin_config_save` call instead of the loop. |
| `app/sys-admin/restaurants/_sections/ConfigSection.tsx` | Read-only rows show the value and a link to Environment |
| `app/sys-admin/restaurants/_lib/useRestaurantsEditor.ts` | :302-363: send only editable keys and show the new error codes. Expose `isDirty` and `reload`. |
| `app/sys-admin/restaurants/RecentChanges.tsx` | `LABELS` :23: add `config` |
| `app/api/sys-admin/restaurants/[rest_ref]/admins/[phone]/route.ts` :36, `unlink/route.ts` :21 | `p_by` becomes `sys-admin:<phone>`, so the audit names a person |

### 6.2 Phase 3: Environment page and banner

| File | Change |
|---|---|
| `app/sys-admin/environment/page.tsx`, `_lib/{api,types,useEnvironment}.ts` **new** | Same layout as `app/sys-admin/seo` |
| `app/sys-admin/environment/_sections/StackSection.tsx` **new** | State of the whole stack, one switch, then 7 rows each with its own switch. A mixed state shows "5 of 7 on test". |
| `app/sys-admin/environment/_sections/OtherServices.tsx` **new** | The 5 view-only services with their CLI command |
| `app/sys-admin/environment/_sections/RestaurantsList.tsx` **new** | Every restaurant with `ModeControl` and a link to its settings |
| `app/sys-admin/_components/OnTestBanner.tsx` **new**, `app/sys-admin/layout.tsx` | Server-rendered from `ordelo_env_on_test()`, so it works when both backends are down. A failed read shows "could not check", not nothing. |
| `components/portal/shell/adapters.ts` | `system` titles and tabs :51-67: add Environment |
| `components/portal/shell/adapters.test.ts` | Six tabs, not five |
| `e2e/fixtures/portals/sys.ts`, `e2e/portals.spec.ts` | Env fixtures: all prod, stack on test, one restaurant blocked |

Six tabs must still fit at 320 px. If they do not, move SEO under a "More" tab as the rider portal does. Check this before building the page.

### 6.3 Phase 4: recovery sign-in

| File | Change |
|---|---|
| `lib/dashboard-activation.ts` `activationPage` and `app/sys-admin/activate/[token]/route.ts` | Accept `?to=environment` from a fixed list, keep it in the form action, and land on `/sys-admin/environment`. Anything else lands as today. Never accept a path or URL. |

### 6.4 What the person sees when switching
1. Tap Test or Prod. The page shows "Checking…" while it plans.
2. A sheet lists every change, from and to, and anything that blocks it.
3. The sheet states the rider pool move (1.2) where it applies. It does not ask for the laptop-run `deploy_probe.py` check (1.5).
4. Confirm. The result is shown per service, with Retry for failed cache resets.
5. If the plan changed, the sheet stays open with the new plan and asks again.
6. If the reply is lost, the page re-reads the status and says which services changed.

Page rules are in `FE/docs/portal-design.md`: 44 px controls, `AsyncState` with Retry, `ConfirmSheet`, cards below `sm`, no sideways scrolling from 320 px.

---

## 7. Docs and skills to update

| Phase | File | Change |
|---|---|---|
| 1 | `docs/restaurant-mode.md` §4.5, §5.2, §6, §8, §9 | Portal route, restaurants from the database, reset order. §5.2 lists only 3 restaurants and is already out of date. |
| 1 | `docs/local-testing-runbook.md` §5, §7 | Portal alternative. :220 says the Meta webhook is not switched, which is wrong. |
| 1 | `ordelo_datamodels` guide and `catalog.json` | Run `scripts/datamodels/build_guide.py`; do not hand-edit |
| 1 | `CLAUDE.md`, `agents.md`, `CONTEXT.md:389-409` | Name the switching module and its three callers |
| 1 | `docs/to-do.md` :66, :223 | Close the CHKS drift item; update the closed-dates gate |
| 1 | Skills: database-operations :339-362, ordelo-restaurant-onboarding :45 | New restaurants no longer need a YAML entry |
| 2 | Skills: ordelo-restaurant-update :127, verify-test-order-local-setup | Mention the portal. The CLI stays the documented path for agents. |
| 2, 3 | `FE/GLOSSARY.md` :271-298, `FE/docs/restaurant-mode-plan.md`, `FE/ENV_SETUP.md`, `FE/CLAUDE.md` | New page, `CONTROL_BACKEND_URL`, and the prod host named at `ENV_SETUP.md:72` |
| 4 | `docs/alerts-and-notifications.md`, `docs/telegram-layer.md` §6 and its HTML companion | The new alert and its database objects |
| 4 | ADR 0027 | Change from proposed to accepted when phase 1 ships |

---

## 8. Phases

Each phase can ship and be used on its own.

| Phase | Delivers | Depends on |
|---|---|---|
| **1. Foundation** | Switching module, web routes, SQL, FE proxy and sign-in on a second origin. The CLI is fixed at once: clean returns to prod, no false drift. | none |
| **2. Restaurants page** | Mode, test admins, closed dates, locked-down config editor | 1. To go live, 1 must be on the prod backend. |
| **3. Environment page** | Stack and service switches, banner | 2 (shared controls) |
| **4. Watch and recovery** | Overwatch alert with a sign-in link | 3 (the link opens that page) |

**Until phase 4 ships, recovery with the laptop off needs an existing portal session or the CLI.** The banner says this while the frontend itself is on test.

---

## 9. Verification

### Phase A: offline, before each phase's review
- **`tests/ordelo_env/test_switchboard.py` (new), using the existing fakes:**
  - a changed plan writes nothing;
  - resets run once, after the last write, against the new URLs;
  - the audit row exists even when a later step crashes;
  - `reset_failed` can be retried;
  - a refused attempt is not drift;
  - one slow read does not block the others.
- **`tests/ordelo_env/test_cli.py`, `test_clients.py`:** still pass. The alias test at the end of `test_cli.py` changes, because ELAS and CHKS leave the YAML.
- **`tests/watomation/routers/test_sys_admin_env.py` (new):** 401, 403 for ELAS targets and for `all`, 409, and the actor in the audit.
- **`test_sys_admin_auth_session.py`:** an unknown cookie gives 401.
- **SQL (`tests/sql`):**
  - every result value in 4.2;
  - config ownership with look-alike refs;
  - `_APP_URL` refused;
  - all-or-nothing saves;
  - undo of a config change;
  - dates in live and in test;
  - watch timing;
  - `anon` denied.
- **FE:** `NODE_OPTIONS=--no-experimental-webstorage` with vitest, then the portal e2e at 320 px and desktop.
- **Always:** `ruff check .`, `pytest`, then `python scripts/datamodels/drift_check.py`.

### Phase A2: integration through the Cloudflare hosts, no switching

The Rex tab running the local servers (`RunServices`) serves both checkouts and reloads on save, so it runs the feature branches. **No worker or check switches a service to test.**

| Local server | Public host | Checked 23 Dec |
|---|---|---|
| BE on 3100 | `https://rider-agent-test.ordelo.app` | up |
| FE on 3000 | `https://restaurant-test.ordelo.app` | up |

**Setup, once**
1. Add the two variables in 4.3 to `FE/.env.local`, then restart the frontend server.
2. The owner sends `/sysadmin` to the restaurant bot and opens the link on the test host: replace `restaurant.ordelo.app` with `restaurant-test.ordelo.app`, and do not open the original first, because the link works once. The page signs in by itself. Use the agent-chrome profile (Telegram alias `kitchen`), not the Chrome profile "10hith". A session ends after 1 hour idle or 4 hours in all.

**The database is the live one.** The local servers read and write production data. So:
- new SQL is tested on the throwaway Postgres first (skill `ordelo-sql-test-db`), and applied to live only with the owner's approval (Phase B step 1);
- before that approval, pages are checked against fixtures and the route tests.

**What can be checked without a switch**

| Check | How |
|---|---|
| Sign-in and page access | Test host, real session |
| Status of all services and restaurants | `GET /sys-admin/env` through the page; compare with `python -m ordelo_env status` |
| Planning | Plan the stack to test and to prod, and STRK to test. Planning writes nothing. |
| Applying a no-change plan | Apply prod while on prod: no address changes. Until its last failed reset is retried, `ordelo_api` shows `retry_cache_resets` instead of `unchanged`. |
| Refusals | ELAS services get 403; a stale plan id gets 409; an unknown cookie gets 401 |
| The page when the backend is down | Point `CONTROL_BACKEND_URL` at an unused port |
| Banner and alert | Fixtures and SQL tests |

**What cannot, and stays open until the owner says otherwise:** a real service switch, the reset order on a real return to prod, and a real outage alert. These are proven only by tests with fakes until Phase C.

A restaurant mode switch and any saved hours, date, admin or config change affect a live restaurant. Ask the owner first, naming the restaurant.

### Phase B: production, each step approved by the owner
1. Apply the SQL.
2. Insert the two control settings.
3. Deploy BE.
4. Check that the prod backend can read every target. `GET /sys-admin/env` must show `ordelo_agg_waba` and `elas_waba` as known. If not, its AWS credentials cannot read `restaurant-agents-env`, and phase 3 waits.
5. Deploy FE.
6. Set `REST_DASHBOARD_HOURS_EDITS` to STRK, CRDO, CHAI and CRMS.
7. Phase 4 only: schedule the cron job last.

### Phase C: live check, only when the owner asks for it

Steps 5 and 7 switch services to test, which the owner has ruled out for now. Steps 1 to 4 change one live restaurant and need an agreed time.

1. Switch STRK live → test → live from the portal. Check mode, riders, roster and audit actor.
2. Add and remove a second test admin. Try to remove the last one.
3. Close a future date, check a pre-order is refused, then clear it.
4. Change and undo one config key.
5. Switch the stack to test and back. The return must record `ok`, not `reset_failed`.
6. Open the same plan in two tabs and apply both. The second must get "plan changed".
7. Phase 4: with the stack on test, stop the test host. Expect one alert each, sign in from the link on a phone, return to prod, and expect one recovery message.

---

## 10. Risks and open items

| Item | Handling |
|---|---|
| **A person switches prod to laptop code by mistake** | The confirmation names every change; the banner stays until it is undone; the watch alerts if the laptop goes away |
| **Prod runs old code when switching back** | Deploy first, then switch back. The portal does not check this (1.5). The probe stays available to agents in the local test skill. |
| **The hosting request limit is shorter than a stack switch** (assumed about 30 s, not checked) | The final state is always re-read. Measure in phase 1; if a stack switch takes more than 20 s, return at once and poll. |
| **Prod backend itself is down** | No alert and no portal switching. The CLI still works. Accepted. |
| **Prod backend hosting** | Checked 23 Dec: AWS App Runner `OrdeloAgentRunner` (eu-west-2), running, one instance. It does not sleep like a Fly machine, but it can go idle: over 24 hours the active-instance metric read 0 in 7 of 1,377 minutes. With the stack on test it gets little traffic, so work after the 200 may be slowed; the next check, 5 minutes later, wakes it. Expect a late alert at worst, not a missing one. Prove it in phase C step 7. |
| **Which prod host is right** | Settled (Q11): `rider-agent.ordelo.app`. `ENV_SETUP.md:72` is wrong and is corrected in phase 2. |
| **Audited config values are stored in the audit table** | Service-role only. Checked 23 Dec: no live restaurant key is named like a secret, and such names are refused. |
| **The backend stops between a write and the cache resets** (deploy, crash) | The audit says `ok` and no retry is offered; caches expire within the hour. Accepted. Do not deploy during a switch. |
| **The audit actor holds a full phone number** | Overwatch may see it. Mask it wherever phases 3 and 4 show it. |
| **Closed dates on ELAS, CHKS, SFCS and BNAT** | Code that handles dates is in `restaurant-agents`; whether it is deployed is not confirmed. Keep them off until it is. |
| **CHKS cannot enter test** | Its menu table's id sequence is behind. The portal shows the error after the attempt. Fix it separately. |

**Found on the way, not in this plan:**
- `WREN_APP_URL` points at a dead test host while WREN is live. Settled (Q12): package 1A gives `wren_agent` the ELAS addresses in the YAML; the live value is left alone for now.
- `notebooks/prod_deployment_checker.py` switches services without the audit. Retire it after phase 1.
- `/internal/cache/reset` and `/restaurant-details/{rest_ref}` have no authentication, and the second returns admin phone numbers.

---

## 11. How the work is run

### 11.1 Roles
- **Main chat (conductor):** writes briefs, starts workers, reads their short reports, checks the diff where it matters, decides, commits. It does not read whole files or test logs.
- **Workers:** native Claude Code CLI in Rex panes, through the pi-rex skill. Model `claude-sonnet-5-5`, effort `medium`. Confirm the model from the run's own output.
- **Reviewers:** a fresh Sonnet session per phase that did not write the code. It gets this plan and the diff.

### 11.2 Keeping the main chat clean
1. Each brief is a file: the goal, the plan sections to read, the files it owns, the commands it may run, and what "done" means. It points at the plan instead of copying it.
2. Each worker writes its full report and test output to its run folder. Its report opens with at most 25 lines: status, files changed, test counts, deviations from the plan, blockers.
3. The main chat reads those 25 lines, `git diff --stat`, and the hunks for contracts, permissions and SQL grants. It opens more only when something disagrees.
4. The main chat reruns the test command itself and reads the summary line. A worker's "tests pass" is not evidence.
5. Failures go back to the same worker session with the error, not into the main chat.
6. After each phase, update the progress table below. A new chat can then continue from this file.

### 11.3 Rules for every worker
- Work in the existing checkout on `feature/ordelo-env-portal`. No worktrees, no branches, no commits, no pushes, no subagents.
- Edit only the files the brief gives it. Two workers never own the same file at the same time.
- No live access: no `envLoad`, no database, no `ordelo_env` commands, no reading `.env*`, no calls to Meta or Telegram. Tests use fakes or the throwaway Postgres.
- Never touch `notebooks/db_queries/CommonQueries.sql` or `config_updates.sql`; they hold the owner's uncommitted edits.
- If the plan and the code disagree, stop and report. Do not invent a contract.
- The servers reload on save, so leave the code importable at the end of each edit.

### 11.4 Work packages

| ID | Repo | Owns | Needs |
|---|---|---|---|
| **1A** Switching module | BE | `ordelo_env/**`, `config/environments.yaml`, `pyproject.toml`, `uv.lock`, `tests/ordelo_env/**` | none |
| **1B** SQL | BE | The four SQL files in 5.1 and their `tests/sql` files | none |
| **1C** FE connection and sign-in | FE | Files in 6.0 and their tests | none |
| **1D** Web route | BE | `sys_admin_env.py`, `sys_admin_auth_session.py`, `fapp_ordelo_agent.py`, their tests | 1A |
| **1E** Docs | BE | Phase 1 rows in section 7, generated guide | 1A, 1B, 1D |
| **2A** Mode control | FE | `components/portal/env/**`, `ModeSection.tsx`, `restaurants/page.tsx`, `useRestaurantsEditor.ts` | 1C |
| **2B** Test admins | FE | `TestAdminsSection.tsx`, `useTestAdmins.ts`, `AdminsSection.tsx`, `testers/**`, `admins/**` routes | 1C |
| **2C** Closed dates | FE | `ClosedDatesCard.tsx`, `useClosedDates.ts`, `HoursSection.tsx`, `lib/hours-dates.ts`, `HoursCard.tsx`, `dates/route.ts` | 1B |
| **2D** Config editor | FE | `config/route.ts`, `ConfigSection.tsx`, `RecentChanges.tsx`, then `useRestaurantsEditor.ts` | 1B, 2A |
| **3A** Environment page | FE | `app/sys-admin/environment/**` | 2A |
| **3B** Banner, tab, e2e | FE | `OnTestBanner.tsx`, `layout.tsx`, `adapters.ts` and its test, e2e fixtures | 1B |
| **4A** Watch SQL | BE | `ordelo_env_watch.sql`, `job_env_watch.sql`, their tests | 1B |
| **4B** Alert | BE | `env_hooks.py`, `env_alerts.py`, `dashboard_links.py`, `fapp_ordelo_agent.py`, their tests | 4A |
| **4C** Link destination | FE | `dashboard-activation.ts`, `activate/[token]/route.ts`, their tests | 1C |
| **R1 to R4** Review | both | Read-only, one per phase | the phase |

- **Order:** start 1A, 1B and 1C together, at most 3 workers at once. Later packages start when their needs are checked, not just reported.
- **`2A` places `ModeSection`** in `restaurants/page.tsx`. 2B shows its section inside `AdminsSection.tsx` and 2C inside `HoursSection.tsx`, so neither edits the page.
- **The main chat keeps** the contracts in section 4, SQL grants, live applies, deploys, and any answer to the owner.

### 11.5 Limits
- The workers use the same Claude Pro allowance as this chat. If it runs out, stop, report and wait. Do not change model or start paid usage without asking.
- If a package fails twice on the same problem, the main chat takes it over or asks the owner.
- Commits are made by the main chat, one per accepted package, on the feature branch. Pushing and pull requests need the owner's request.

### 11.6 Progress

| Phase | State | Notes |
|---|---|---|
| Branches | done | Created 23 Dec in both repos |
| 1 | live | SQL applied to live 23 Dec. Signed-in check on the test host passed: status 1.8 s, stack plan 0.9 s, 403 for view-only services, 409 for a stale plan, no-change apply. Failures that were there before: BE 8 (one in `test_cli.py`), SQL 2, FE 0. |
| 1A | done | 88 tests. Read-only on live: status 5 s (was 11.6 s), stack plan 2 s. **Until the SQL is applied, the CLI on this branch cannot switch restaurants.** |
| 1B | done | SQL 2,085 pass, 2 old failures. Not applied to live. |
| 1D | done | 23 route tests. Local backend: unknown cookie gives 401 `{"error": ...}`. |
| 1E | done | Docs and skills. |
| 1C | done | FE `c06736d`, `10eba5d`. 941 tests. Test host accepts the sign-in POST. |
| R1 | done | One must-fix (bot tokens in the logs) and four smaller fixes made. Accepted: resets after a crash, the 28 s limit on payout calls, and sign-in origins also allowed for switching. |
| 2A, 2B, 2C | done | FE `6c55b5c`, `83dc28a`+, `64db931`. 1,095 tests. Seen on the test host at 375 px and desktop with live data; nothing switched or saved. |
| 2D | done | FE `1c2b9ff`. Seen on the test host; each restaurant returns only its own keys. |
| 2E | done | Docs and skills: BE `50d4b64c`, FE `b1f3b24`. |
| R2 | done | No wrong-target writes or data loss. Fixed: wrong words after an unclear switch or a failed change log, and the page now locks while a switch runs. Accepted: two people editing one config key (last save wins, audited, can be undone), and internal host names visible to sys-admins. |
| 2 | live | 1,145 tests. Real check on WREN, 23 Dec (owner's OK): saved and undid Sunday hours, live → closed → live, state back as it was. Found and fixed: the form kept the undone value (FE `c24acde`). `WREN_APP_URL` does not answer, so WREN's switches report one failed cache refresh. STRK, 23 Dec 14:00 (owner's OK): live → test → live in 33 seconds; both `ok`, and a before/after snapshot of STRK, its menu, every mode and the test riders differs only in `mode_since`. |
| 3A, 3B | done | FE `6ffd685`, `dbe7b2b`. Six tabs do not fit, so Environment and SEO are under a More tab; all labels fit at 320 px. |
| R3 | done | No must-fix; the way back to prod never uses a host that a switch moves. Fixed (FE `c5af0cf`, BE `5c565d28`): wrong words about what `ordelo_api` and `restaurant_frontend` move, a cache retry shown as a switch, unfinished results that another switch could replace, a stale banner, and a lost reply read too early. |
| 3 | live | 1,219 unit tests, 112 browser checks on fixtures. Seen with live data; the stack was planned to test and cancelled. A real service switch is not proven (owner's rule). |
| 4A, 4B, 4C | done | SQL (`d04651a9`), alert (`3ca5e97a`), sign-in link that opens the Environment page (FE `0fa1832`). |
| 4E | done | Docs in both repos. |
| R4 | done | No must-fix. Fixed: a host that comes and goes never alerted and could say "recovered" too early, someone missed by one failed send waited 30 minutes, every call to the open route ran a full check, and the text sent people to the page for services it cannot switch. Accepted: a service that dies during an outage is named at the next repeat, and a service moved by hand (not through `ordelo_env`) is not watched, except the backend address. |
| 4 | live | A real outage alert is not proven (it needs a service on test). |
| Release | done 23 Dec | Backend 15:12 (PR #104), frontend 15:21 (PR #50). Production reads all 12 services. `REST_DASHBOARD_HOURS_EDITS` = STRK, CRDO, CHAI, CRMS (this also lets those restaurants' own admins edit hours). `job_env_watch` scheduled, first run 15:35. |
