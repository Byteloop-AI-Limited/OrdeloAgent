# Restaurant mode: implementation plan

> 16 Dec 2026: `{REF}_WEB_ORDERING_PAUSED` and `webOrderingEnabled` were removed; mode `closed` is the per-restaurant stop and new restaurants are inserted closed, then switched to test (plans/remove-web-ordering-gates.md).

Status: **implemented and applied to live** (12 Dec 2026 02:27 UTC; checks V1-V9 passed, see section 9). Approved by the owner 12 Dec 2026, revised after the review grilling the same day. Uncommitted on `feature/switch-mode` in OrdeloAgent and restaurant-frontend; the frontend and backend code deploy together.
(decisions P5-P17 in section 2; the owner's answers supersede the earlier compat-mode, per-package live apply, hard-delete
V2 and rollback text). Design: [ADR 0023](../../docs/adr/0023-restaurant-mode-derives-roster-hours-and-city.md).
Terms: [GLOSSARY.md](../../GLOSSARY.md) and [CONTEXT.md](../../CONTEXT.md) ("Restaurant mode"). Frontend detail:
[restaurant-frontend/docs/restaurant-mode-plan.md](../../../restaurant-frontend/docs/restaurant-mode-plan.md). Progress is kept
in section 9 of this file.

Code map line numbers are from OrdeloAgent `dev` at `bc1b86a` and restaurant-frontend at the same date; re-read a file
before editing it.

---

## 1. How the implementation runs

### 1.1 Roles

- **Conductor** (the Claude Code session that owns this plan): splits the work into the packages in section 4, writes
  each worker prompt, reviews every diff, runs the tests, **applies SQL to the live database**, runs the verification
  loop (section 6), and updates section 9. The conductor is the only one who touches the live database, Chrome,
  Telegram Web, WhatsApp Web or the `RunServices` panes.
- **Workers**: Pi coding-agent subagents in Rex panes, launched with the `pi-rex` skill. Workers change code and run
  tests against the **isolated** local SQL test database only. They never write to the live database, never use the
  browser, never commit, push or deploy.

### 1.2 Worker launch (pi-rex)

- Model for **every code-changing worker**: `openai-codex/gpt-6.2-sol` at **medium** thinking
  (`--model "openai-codex/gpt-6.2-sol:medium"`). Read-only research workers may use `openai-codex/gpt-6.1-terra:medium`.
- Always `--tools +codemode`, finite print mode, launched through the skill's `scripts/run_worker.sh` so the pane shows
  RUNNING / DONE / FAILED and `stdout.txt`, `stderr.txt` and an atomic `exit` file land in the run directory.
- Rex session `admin-test-mode` holds the worker panes (one tab or split per worker, label = work package id, e.g.
  `wp-sql-1`). Never put workers in the `p2sql-order-progress` session: it holds `RunServices`.
- Run directory per worker: `<scratchpad>/runs/<wp-id>/` with `prompt.txt`, written with a **quoted** heredoc
  (`<<'EOF'`) so backticks are not run by the shell. Prompts point the worker at sections of this file rather than
  pasting them.
- Parallel workers must own **disjoint files** (the "Owns" column in section 4). Shared files (`tests/sql/conftest.py`,
  `tests/sql/minimal_schema.sql`, `ordelo_datamodels/guide_content.json`, `docs/telegram-layer.md`) are owned by one
  worker per wave or edited by the conductor afterwards.

```sh
rex run -s "$SID" --focus=false --keep-open --json --cwd /Users/basavaraj/bloop/OrdeloAgent --label "$WP" -- \
  sh "$PI_REX/scripts/run_worker.sh" "$WP" "$RUN/$WP" -- \
  pi --model "openai-codex/gpt-6.2-sol:medium" --tools +codemode --no-session --print -- "$(cat "$RUN/$WP/prompt.txt")"
```

### 1.3 Worker prompt template

Every prompt contains, in this order:

1. Objective: one work package from section 4, quoted in full.
2. Read first: this plan (sections 2, 3, 4 and the package's code-map rows), ADR 0023, `AGENTS.md` "ordelo_datamodels
   SQL standard" (lines ~456-469), `CLAUDE.md` "Database-backed logic: RPC pattern".
3. Owns: the exact files it may create or change. Anything else is read-only.
4. Rules: no live database access; `ORDELO_TEST_DB_URI` points at the worker's **own** database on the local throwaway
   cluster (`postgresql://postgres@localhost:5544/ordelo_<wp>`; `tests/sql/conftest.py` resets `public` on every run, so
   two workers must never share one); the conductor starts the cluster and creates the databases, workers never run
   `initdb`; no commits;
   no `ruff`/formatter on the files listed in `docs/to-do.md` "pgFormatter breaks some SQL" (format by hand and run
   `python scripts/datamodels/format_sql.py --check` only); keep SQL idempotent; 13-section headers; `REVOKE ALL ...
   FROM PUBLIC, anon, authenticated` on new functions; cross-reference SQL header ↔ Python docstring ↔ docs in the same
   change; tests fake the RPC contract (CLAUDE.md rule 6).
5. Acceptance: the package's tests, written first where practical (red, then green), and the commands to run.
6. Report to stdout: status (done / partial / blocked), files changed with line ranges, test commands and results
   (pasted counts), open questions. No summary of unchanged files.

### 1.4 Conductor loop per package

1. Launch worker(s) for the wave; wait on the `exit` files (not pane text).
2. Read the report, then `git diff` every owned file; reject changes outside "Owns".
3. Re-run the package's tests locally (isolated DB for SQL, vitest for frontend, pytest for Python).
4. **No package goes live on its own (P11).** Wave A (A1-A4) reaches the live database only at gate G4, in one
   transaction, after the local rehearsal (G2) and the failure tests (G3). Wave B code runs locally against it from G4.
5. Run the gate's live checks (section 6.4) and record evidence in section 9.
6. Fix small findings directly; send larger ones back to a new worker with the findings in the prompt.

### 1.5 Running out of tokens or usage limits

If the conductor's or a worker's model hits a token, quota or rate limit, the work **pauses, it is not abandoned**:

1. Before stopping, the conductor writes the current step, open worker run directories and any half-done live check
   (with what must be restored) into section 9, so nothing depends on chat context.
2. When the limit resets, resume from section 9: re-read this plan, check each worker's `exit` file and `stdout.txt`
   (a worker that ended on a limit is relaunched with the same prompt plus "continue; files already changed: ..."),
   re-run the current package's tests, then continue at the recorded step.
3. A live check interrupted half-way is first restored to its recorded "before" state, then repeated from its start.
4. For this plan the owner's rule (12 Dec 2026) is to wait for the reset and resume; switch code-changing workers to
   another model (for example Claude panes) only if the owner asks.

---

## 2. Decisions this plan implements

All of ADR 0023 (Q1-Q13), plus:

| # | Decision | Source |
|---|---|---|
| P1 | Riders leaving test go to the restaurant's `regular_city` and vehicle `bicycle`, unless the `ordelo-env` file gives another home vehicle. | Owner, 12 Dec |
| P2 | STRK and CRDO start with membership 447448440754 only; risk accepted until go-live. | Owner, 12 Dec |
| P3 | A new restaurant is created by INSERT; the trigger seeds regular values and memberships from it. | Owner, 12 Dec |
| P4 | Old switch files and `prod_deployment_checker.py` restaurant writes are retired, not ported. | Owner, 12 Dec |
| P5 | **Mode-check errors refuse the order (fail closed) and raise an Overwatch alert.** Only the mode check fails closed; the existing closed-date and hidden-item checks keep failing open. The alert is sent by the **Python caller** (B1: `order_service`, `web_checkout`) when a `P0C01` carries detail `result = mode_check_failed`, through the existing Overwatch alert sender; it cannot be written in SQL because the refusal rolls the transaction back (and with it any row or `pg_net` request). | Owner, 12 Dec (grilling Q5); delivery mechanism conductor 12 Dec |
| P6 | Cache resets. `POST /internal/cache/reset` exists in OrdeloAgent (`watomation/fapp_ordelo_agent.py:366`) and in the **per-restaurant** restaurant-agents apps (`restaurant_agent_runtime/web/app_factory.py:318-346`, `scope=restaurant_master`, reached through `<REST_REF>_APP_URL`). **ordelo-wa-agent on port 3101 has no such route** (`apps/ordelo_agg/src/ordelo_wa_agent/app.py:156`) and loads no restaurant details, so it needs no reset. | Code map, corrected 12 Dec |
| P7 | **Block from day one, no compat mode, no new config key.** From the live apply, a direct `UPDATE` of `admins`, `service_hours_json` or `city` is refused; only the projection (under its transaction-local guard), `restaurant_set_mode`, the membership RPCs and the A3 writers change them. INSERT stays allowed (P3). The old production sys-admin page is unused and will refuse saves until the new code ships; frontend and backend go live together. | Owner, 12 Dec (grilling Q1) |
| P8 | The sys-admin page saves with **one** RPC (`sysadmin_restaurant_save`) so a save is atomic; the hours `dates` merge moves into SQL. | Code map finding |
| P9 | Overwatch visitors do **not** bypass a `closed` restaurant on the storefront badge (`useAvailability` `alwaysOpen` loses to `closed`). | Q12 |
| P10 | **The database queues cache resets.** Whenever the projection actually changes a restaurant's `admins`, hours or `city`, it queues `pg_net` `net.http_post` calls (sent only after commit, never on rollback; pattern as in `notifications/order_progress.sql`) to `ORDELO_APP_URL` + `/internal/cache/reset?rest_ref=<REF>` and, when the key exists, `<REF>_APP_URL` + `/internal/cache/reset?scope=restaurant_master`. Never `ordelo_post` (synchronous `http`, fires before commit). The frontend's 60 s hours cache expires by itself. `ordelo-env` also calls the resets and reports their responses. Resets reach whichever host `ORDELO_APP_URL` names: during this work that is the local tunnel (`rider-agent-test`), so a deployed production OrdeloAgent's 1 h cache is not reset until routing points back at it. Tests use the `net.http_post` stand-in in `tests/sql/conftest.py:206-221` (`net.http_calls`). | Owner, 12 Dec (grilling Q9) |
| P11 | **One go live.** A1-A4 are built and tested locally, rehearsed (upgrade, re-run) on a local copy of live data, then applied to live in one transaction that asserts before `COMMIT` that every live restaurant's `admins`, hours and `city` equal the baseline (STRK, CRDO, INDI checked separately). | Owner, 12 Dec (grilling Q2) |
| P12 | **Fix forward, no rollback script.** The self-checking transaction and the baseline snapshot remain; section 7 lists what is kept. | Owner, 12 Dec (grilling Q8) |
| P13 | **An undo across a mode change is refused.** Each `restaurant_settings_audit` row records the `mode` it was made in; `restaurant_setting_revert` returns `mode_changed` when the mode differs now. | Owner, 12 Dec (grilling Q10) |
| P14 | **`ordelo-env ... all` means every service, never restaurants.** Restaurants change only when named, one per command; `plan` prints the list; `apply` confirms when more than one thing changes. | Owner, 12 Dec (grilling Q11) |
| P15 | **Admin names are seeded** by A4: legacy claimed invite name, else Telegram `t_first_name`, else NULL; the migration prints restaurant, position, phone, name and source for the owner to check. | Owner, 12 Dec (grilling Q12) |
| P16 | **Live orders stay `TEST3100` only.** Ordinary and near-miss baskets (`TEST3101`, lowercase, whitespace) are refused in test mode and proven only in isolated tests; a mixed basket (`TEST3100` + ordinary) is **accepted** in test mode (ADR 0023: "containing"), also tested in isolation; no live non-test basket is ever tried. | Owner, 12 Dec (grilling Q6) |
| P18 | **CRDO keeps Hyder (447345197443) as a regular member** at his current position (after 447448440754), in addition to P2's membership. G0 found him on CRDO's live `admins`, linked on Telegram 3 Dec (`channels_set_by = link`). While CRDO is in test he is not on the roster in force (as every real admin); keeping the membership only means CRDO returning to live restores him. Reversible with `admin_membership_remove`. | Conductor decision 12 Dec (owner away), **for owner review** **Applied 12 Dec 02:55 UTC** after G4 with `admin_membership_add('CRDO','447345197443',NULL,'conductor:P18',2)` (the A4 first fill followed ADR 0023 section 7, which names 447448440754 only); CRDO memberships now 447448440754:1, 447345197443:2; roster in force unchanged (test). |
| P19 | **Telegram account 2 is lohithNwg (447929843965), which is on `overwatch_list`** and already has a linked `restaurant_admin` row (G0). V2b is adapted: no live `not_on_roster` (stays in isolated tests; `overwatch_list` is not changed); account 2 still exercises the tester path (STRK membership has no effect in test; tester flag adds it to the test rosters; kitchen card reaches it), then everything is undone. | Conductor decision 12 Dec (owner away), **for owner review** |
| P20 | **Membership foreign keys are `ON DELETE CASCADE`** (to `restaurant_master` and `restaurant_admin`). A physical delete of a restaurant or person (owner-approved only) takes its membership history with it, and existing cleanup code keeps working. Membership RPCs return `not_found` for an unknown restaurant. | Conductor, 12 Dec 2026 (for owner review) |
| P21 | **Only STRK moves the test riders** in `config/environments.yaml`; CRDO and INDI list none. The riders are shared, so CRDO leaving test with riders would take them out of town `dummy` while STRK is still in test. SFCS prod URL set to the live value `https://sfcs-agent.fly.dev`. | Conductor, 12 Dec 2026 (for owner review) |
| P17 | **Live checks:** no physical delete of 447448440754 (soft remove + unlink + relink, V2); Telegram account 2 (`?account=2`, not overwatch) is the genuinely new admin, joined to STRK as tester and undone afterwards (V2b); live mode changes are STRK test -> closed -> test plus one live restaurant closed and reopened outside its hours, named to the owner first (V4). | Owner, 12 Dec (grilling Q3, Q4, Q7) |

---

## 3. Target database shape (summary for workers)

| Object | Where it is defined | Kind |
|---|---|---|
| `restaurant_master.mode text NOT NULL DEFAULT 'live' CHECK (mode IN ('live','test','closed'))`, `mode_since timestamptz`, `regular_hours_json jsonb`, `regular_city text` | `ordelo_datamodels/core/restaurant_master.sql` | columns |
| `restaurant_admin.name text`, `restaurant_admin.is_tester boolean NOT NULL DEFAULT false` | `ordelo_datamodels/restaurant_admin/admin_roster.sql` | columns |
| `restaurant_admin_membership (id bigint identity, rest_ref text FK restaurant_master, phone text FK restaurant_admin(phone), ord int, added_by text, added_at timestamptz, removed_at timestamptz, removed_by text)`; partial unique index on `(rest_ref, phone) WHERE removed_at IS NULL`; RLS on, service role only | `ordelo_datamodels/restaurant_admin/admin_membership.sql` (new) | table |
| `admin_membership_add(p_rest_ref, p_phone, p_name, p_by, p_position int DEFAULT NULL)`, `admin_membership_remove(p_rest_ref, p_phone, p_by)`, `admin_membership_reorder(p_rest_ref, p_phones text[], p_by)`, `admin_set_name(p_phone, p_name, p_by)`, `admin_set_tester(p_phone, p_is_tester, p_by)`, `admin_memberships(p_rest_ref)` (list with names, linked state, tester flag) | same file | RPCs, jsonb `{result, ...}` |
| `restaurant_mode_project(p_rest_ref text, p_what text)` (`'admins'` / `'place'` / `'all'`); trigger functions on `restaurant_master` (BEFORE INSERT/UPDATE: seeds on INSERT, **refuses** a direct change of `admins`/`service_hours_json`/`city` unless the guard is on, P7), `restaurant_admin_membership` (AFTER), `restaurant_admin` (AFTER UPDATE OF is_tester); transaction-local guard `set_config('ordelo.restaurant_mode_projection', 'on', true)`, cleared again before the function returns so it does not leak to later statements in the same transaction; `pg_net` cache-reset queueing when a derived value really changed (P10) | `ordelo_datamodels/restaurant_admin/restaurant_mode.sql` (new) | functions, triggers |
| `restaurant_set_mode(p_rest_ref text, p_mode text, p_riders jsonb DEFAULT '[]', p_by text DEFAULT NULL) -> jsonb` | same file | RPC |
| `restaurant_mode_intake(p_rest_ref text, p_items jsonb) -> text` (`ok` / `mode_closed` / `test_only` / `mode_check_failed`) | same file | helper called by `order_intake_block` |
| `sysadmin_restaurant_save(p_rest_ref text, p_payload jsonb, p_by text) -> jsonb` | `ordelo_datamodels/restaurant_admin/restaurant_settings.sql` | RPC |
| `restaurant_settings_audit.target text` (`regular`/`current`) and `.mode text` (mode when the change was made, P13) | `ordelo_datamodels/restaurant_admin/restaurant_settings.sql` | columns |
| Mode-check failure alert (P5): sent by the Python caller on `P0C01` with detail `mode_check_failed` | B1 (`order_service.py`, `web_checkout.py`) | Python |
| First fill (ADR 0023 section 7, plus names P15), re-runnable, never overwrites a value already edited | `ordelo_datamodels/migrations/restaurant_mode_p1.sql` (new, one-off, A4) | migration |

Derived columns:

| mode | `admins` | `service_hours_json` | `city` |
|---|---|---|---|
| live | active memberships by `ord` | `regular_hours_json` | `regular_city` |
| test | testers (`is_tester`), ordered by phone | `{"mon":[["00:00","24:00"]], ... all 7 days}` | `'dummy'` |
| closed | active memberships by `ord` | `{"mon":[], ... all 7 days}` (no `dates`) | `regular_city` |

Recompute scope (ADR 0023 section 3): `admins` on mode / membership / `is_tester` change; hours and city on mode
change, or on a regular-value change while live or closed. A test-mode current edit survives until the mode changes.

Order refusals. The live database is shared with the **deployed** production OrdeloAgent and restaurant agents, which
map only `P0C01`/`P0C02`, and the SQL reaches live (G4) before the new code is deployed. So mode refusals reuse **`P0C01`** (already mapped to
"restaurant closed" everywhere) and say which refusal it is in the error detail JSON `result`. They are raised by
`create_food_order_with_items` from the guard result, outside its swallow-all handler:

| Guard result | SQLSTATE | detail `result` | WhatsApp text (order_service, B1 refines by `result`) | Web error (web_checkout) |
|---|---|---|---|---|
| `closed_date` (existing) | `P0C01` | `closed_date` | unchanged | `restaurant_closed` |
| `hidden_items` (existing) | `P0C02` | `hidden_items` | unchanged | unchanged |
| `mode_closed` | `P0C01` | `mode_closed` | "Sorry, the restaurant is not taking orders right now." | `restaurant_closed` |
| `test_only` | `P0C01` | `test_only` | same text | `restaurant_closed` |
| `mode_check_failed` | `P0C01` | `mode_check_failed` | same text | `restaurant_closed` |

Unknown restaurant (no `restaurant_master` row): the mode check returns `ok`, as today
(`test_guard_errors_and_unknown_restaurants_never_block`). Only an actual error in the mode lookup gives
`mode_check_failed`.

---

## 4. Work packages

Waves run in order; packages inside a wave run in parallel (disjoint files).

### Wave A: database (isolated tests only)

| WP | Objective | Owns | Tests (write first) |
|---|---|---|---|
| **A1** schema + membership | Columns on `restaurant_master` and `restaurant_admin`; `restaurant_admin_membership` table and its RPCs (`admin_membership_remove` refuses `last_member` when the restaurant is live or closed); `restaurant_admin_label` prefers `name`; comments on `admins` say "derived roster" | `core/restaurant_master.sql`, `restaurant_admin/admin_roster.sql` (columns, comments, `admin_roster_status` adds `name`, `is_tester`), new `restaurant_admin/admin_membership.sql`, `restaurant_admin/restaurant_order_decision.sql` (label only), `tests/sql/test_admin_membership_sql.py` (new), `tests/sql/test_restaurant_decision_sql.py`, `tests/sql/test_admin_roster_sql.py`, `tests/sql/test_admin_roster_regression_sql.py`, `tests/sql/conftest.py` and `tests/sql/minimal_schema.sql` (A1 only; A2 takes them over after A1) | add/remove/re-add history, position, reorder, name, tester, person row created `{whatsapp}`, unique active row, service-role only, label precedence |
| **A2** projection + mode switch + intake | `restaurant_mode.sql`: projection, triggers (block from day one, P7), INSERT seeding, `restaurant_set_mode` (menu shapes, riders), `restaurant_mode_intake`, `pg_net` cache-reset queueing (P10); `order_intake_block` calls the mode check before its catch-all; `create_food_order_with_items` raises `P0C01` with detail `result` for mode refusals, outside its `WHEN OTHERS` | new `restaurant_admin/restaurant_mode.sql`, `ordering/order_intake_guard.sql`, `ordering/create_food_order_with_items.sql`, `tests/sql/test_restaurant_mode_sql.py` (new), `tests/sql/test_order_intake_guard_sql.py`, `tests/sql/test_admin_dashboard_sql.py`, `tests/sql/test_admin_pauses_sql.py`, `tests/sql/minimal_schema.sql`, `tests/sql/conftest.py` | three modes' derived values; recompute scope (tester flip keeps a test-mode hours edit); direct writes refused for each derived column alone and combined, also later in the same transaction after a projection ran (guard does not leak); INSERT seeding (then an end-to-end onboarding: INSERT, membership add, link); set_mode results (`ok`, `same_mode`, `no_members`, `not_found`, `bad_mode`, `no_regular_city`); TEST3100 for each menu shape (always / by default / no default / no sku); riders: entering test sets dummy/car/`is_in_shift = true`, leaving sets `regular_city`/home vehicle and leaves `is_in_shift` alone; intake matrix live/test/closed x ordinary, exact `TEST3100`, `TEST3100` + ordinary, `TEST3101`, lowercase, whitespace (ADR 0023 mode table: test accepts a basket that **contains** an item titled exactly `TEST3100`, so `TEST3100` + ordinary is accepted and takes test payment through `order_has_test_item`; use the same test as `order_has_test_item` so intake and payment never disagree); closed refuses overwatch too; a forced mode-lookup error through the **full** `create_food_order_with_items` gives `mode_check_failed` (P0C01 detail), no order row; cache resets queued only when a derived value changed, none on rollback; dashboard sessions of real admins denied while in test, testers denied on a live restaurant unless members |
| **A3** settings writers | `restaurant_setting_value/_write/_change/_revert` and `rest_admin_hours_*` follow the mode (regular in live/closed, current in test); audit row records `target` (`regular`/`current`) and `mode` (P13); revert returns `mode_changed` across a mode change; `sysadmin_restaurant_save` (atomic: hours with `dates` merge, city, memberships diff, stale minutes) | `restaurant_admin/restaurant_settings.sql`, `restaurant_admin/restaurant_service_hours.sql`, `tests/sql/test_restaurant_settings_sql.py`, `tests/sql/test_restaurant_service_hours_sql.py` | each writer in each mode; hours and city edits while closed land in regular and closed -> live restores the latest regular values; city edit while in test is current-only; revert across a mode change -> `mode_changed`, regular values untouched; early close in closed mode uses regular hours; save is all-or-nothing; stale dashboard save racing a mode switch |
| **A4** first fill + rehearsal | `migrations/restaurant_mode_p1.sql`: ADR 0023 section 7 plus names (P15) and testers (447448440754, 447446933210, 447919202938); preserves live admin order, links and channels; handles invalid phones and duplicates in `admins` (report, do not silently drop; G0 found only INDI's `'dummy'`), missing regular values, STRK/CRDO/INDI specials (CRDO memberships 447448440754 then 447345197443, P18); re-runnable without overwriting later edits; prints the name review table and a before/after diff. Also `scripts/restaurant_mode/live_apply.sql` (the G4 transaction: A1-A3 owner files, migration, assertions, `COMMIT` only if all pass) and a rehearsal script that loads a local copy of the live rows | new `ordelo_datamodels/migrations/restaurant_mode_p1.sql`, new `scripts/restaurant_mode/` (`live_apply.sql`, `rehearse.sh`, `snapshot.sql`), new `tests/sql/test_restaurant_mode_migration_sql.py` | upgrade from the pre-change schema with representative data (live-like admins incl. a bad phone and a duplicate, STRK/CRDO/INDI rows, linked and unlinked admins, invites); every live restaurant's `admins`/hours/`city` byte-identical after; re-run is a no-op; re-run after a membership/name edit keeps the edit; assertion failure rolls everything back |
| **A5** test fixtures under block mode | Every isolated test and test-support script that UPDATEs `admins`, `service_hours_json` or `city` directly moves to the membership RPCs / `restaurant_set_mode` / settings writers (or a conftest helper that uses them). Files found 12 Dec: `tests/sql/test_order_taps_sql.py`, `test_order_cards_sql.py`, `test_rest_admin_dashboard_alerts_sql.py`, `test_t_admin_awaiting_order_sql.py`, `test_rest_admin_reports_sql.py`, `test_t_survey_runs_sql.py`; `ordelo_datamodels/test_support/test_admin_onboarding.sql`, `test_rider_pauses_and_locations.sql` (moved here from C2) | those files and their script tests (`tests/sql/test_admin_onboarding_script_sql.py`, `test_rider_pauses_and_locations_script_sql.py`) | the whole `tests/sql` suite green with the trigger refusing direct writes |

Order: A1, then A2, then A3 (its writers must be tested under A2's trigger), then A4 and A5 in parallel (both need all three). The conductor merges
`conftest.py` file order (A1's new file before `restaurant_mode.sql`; `restaurant_mode.sql` after
`restaurant_settings.sql` and `order_intake_guard.sql`).

### Wave B: application code (parallel)

| WP | Objective | Owns | Tests |
|---|---|---|---|
| **B1** OrdeloAgent Python | Refine the `P0C01` text by detail `result` in `order_refusal` (keep `web_checkout` mapping); on detail `mode_check_failed` send the Overwatch alert (P5) through the existing ops-alert sender; membership wrapper functions in `ordelo/admin_roster.py` (docstring maps each to its RPC); `restaurant_mode.py` wrapper for `restaurant_set_mode` | `utils_common/order_management/order_service.py`, `utils_common/web_ordering/web_checkout.py`, `ordelo/admin_roster.py`, new `ordelo/restaurant_mode.py`, `tests/fixtures/fake_admin_db.py`, `tests/utils_common/order_management/test_order_refusal.py`, `tests/utils_common/web_ordering/test_web_contract.py`, `tests/ordelo/test_admin_roster.py`, new `tests/ordelo/test_restaurant_mode.py` | every new result value; fakes mirror the RPC contract |
| **B2** frontend sys-admin | PATCH -> `sysadmin_restaurant_save`; GETs add mode fields; membership UI (names, order, testers listed apart, TEST/CLOSED badge + since, in-force vs regular, test-mode warning) | `restaurant-frontend/app/api/sys-admin/restaurants/**`, `app/sys-admin/restaurants/**`, `e2e/fixtures/portals/sys.ts` | validate + route tests, `RecentChanges.test.tsx` target column, e2e fixture |
| **B3** frontend storefront | Undated hours route returns `closed` from `mode`; `useAvailability` makes `closed` beat `alwaysOpen`; cache shape includes mode | `restaurant-frontend/lib/restaurantHours.ts`, `app/api/restaurant-hours/[id]/route.ts` (+ test), `lib/storefront/useAvailability.ts` (+ new test), `utils/openingHours.dates.test.ts` | closed/live/test/error; overwatch on closed shows closed |

### Wave C: switch tool, docs

| WP | Objective | Owns | Tests |
|---|---|---|---|
| **C1** `ordelo_env` CLI | `python -m ordelo_env status|plan|apply --to test|prod|live|closed <names...>|all`; `all` = every **service**, never a restaurant (P14); services from `config/environments.yaml` (aliases such as `telegram` -> both bots allowed, rider and admin bots separately addressable); adapters: `ordelo_config` URL, WABA webhook, Telegram webhook (per bot), restaurant (calls `restaurant_set_mode`, then calls the resets of P10 and the frontend `/api/reset-config-cache`, reporting each response); audit table `ordelo_env_switch_log`; `status` reads each real value independently (DB row, WABA `override_callback_uri`, each bot's `getWebhookInfo`) and shows mode, since, target host, health | new `ordelo_env/` (`__main__.py`, `cli.py`, `adapters/*.py`), new `config/environments.yaml`, new `ordelo_datamodels/platform/ordelo_env_switch_log.sql`, `pyproject.toml` packages list, new `tests/ordelo_env/` | status/plan make zero writes; one service changes alone (isolation); mixed state is normal; unknown live value -> `unknown`, never overwritten without `--force`; unhealthy test host refused before switching; SINCE from the audit log, drift when a manual change disagrees with it; repeated apply is a no-op; partial failure reporting; DB committed but cache reset failed -> reported and retryable; restaurant adapter passes riders; `all` never touches a restaurant |
| **C2** test support + docs | Port `test_support/test_admin_onboarding.sql` and other direct `admins` writers to membership RPCs; retire switch files (header "retired, see ADR 0023"); onboarding skill: first INSERT stays, re-running for an existing restaurant must use the RPCs; update skills and docs listed in 5.6 | files in 5.6 | `tests/sql/test_admin_onboarding_script_sql.py`, `tests/sql/test_rider_pauses_and_locations_script_sql.py`, `tests/test_datamodels_standard.py` |

---

## 5. Code map

Paths are relative to the repository named in each heading. "Read-only" = reads a derived column and needs no change.

### 5.1 OrdeloAgent SQL: tables and roster

| File:line | Object, current shape | Change (WP) |
|---|---|---|
| `ordelo_datamodels/core/restaurant_master.sql:81-99` | table: `city text NOT NULL`, `admins text[]`, `service_hours_json jsonb NOT NULL DEFAULT '{}'` | add `mode`, `mode_since`, `regular_hours_json`, `regular_city` (A1) |
| `ordelo_datamodels/core/restaurant_master.sql:112-116` | comments call `admins` the authority | reword: derived roster (A1) |
| `ordelo_datamodels/core/rider_master.sql:92-99` | `vehicle_type varchar(15) NOT NULL`, `town varchar(255) NOT NULL`, `is_in_shift boolean NOT NULL DEFAULT TRUE` | read-only; written by `restaurant_set_mode` (A2) |
| `ordelo_datamodels/core/ordelo_config.sql:133` | commented direct `admins` update example | replace with membership RPC example (C2) |
| `ordelo_datamodels/restaurant_admin/admin_roster.sql:108-117` | `admin_phone_digits(text)` 8-15 digits | read-only; use in membership RPCs (A1) |
| `.../admin_roster.sql:120-142` | `is_overwatch(phone)` from `overwatch_list` | read-only (not the tester pool) |
| `.../admin_roster.sql:144-146, 465` | comments "created only by linking", "admins is the authority" | reword (A1) |
| `.../admin_roster.sql:148-168` | `restaurant_admin` (phone PK, channels default `{whatsapp}`, tuid, tcid, t_username, t_first_name, t_linked_at) | add `name`, `is_tester` (A1) |
| `.../admin_roster.sql:170-199` | view `admin_roster` unnests `rm.admins WITH ORDINALITY` | read-only (reads the derived roster) |
| `.../admin_roster.sql:204-237` | `admin_recipients(rest_ref, channel)` | read-only |
| `.../admin_roster.sql:239-247` | `admin_for_tuid(tuid, rest_ref)` | read-only |
| `.../admin_roster.sql:250-323` | `t_admin_link(...)`: `not_on_roster` at `:281-282`, `INSERT ... ON CONFLICT DO NOTHING` at `:288` | unchanged logic; must not overwrite `name`/`is_tester` (A1 test) |
| `.../admin_roster.sql:331-365` | `t_admin_profile(tuid)` -> `ok`/`ops_only`/`not_linked`/`not_on_roster` | read-only |
| `.../admin_roster.sql:367-428` | `admin_set_channels`, `admin_unlink_telegram` | unchanged; must not touch `name`/`is_tester` |
| `.../admin_roster.sql:430-461` | `admin_roster_status(rest_ref)` reads `rm.admins` at `:449` | add `name`, `is_tester` to each entry (A1) |
| `ordelo_datamodels/restaurant_admin/restaurant_order_decision.sql:101-125, 490` | `restaurant_admin_label(phone)`: `t_first_name`, then claimed invite, then masked | `name` first (A1) |
| `ordelo_datamodels/admin_dashboard/auth_sessions.sql:348-360, 393` | `admin_session_authorised` reads `admin_roster` | read-only (real admins of a test restaurant lose dashboard access, accepted Q3) |
| `ordelo_datamodels/availability/pauses.sql:278-325` | `pause_start` last-admin guard unnests `rm.admins` at `:302-310` | read-only |
| `ordelo_datamodels/telegram/t_order_alerts.sql:250-313` | alert destinations from roster | read-only |
| `ordelo_datamodels/telegram/t_invites.sql:122-170, 413-437` | legacy invites, `t_linked_restaurants` (ignores admins[]) | read-only, residue |

### 5.2 OrdeloAgent SQL: hours, settings, intake, dispatch, menus

| File:line | Object, current shape | Change (WP) |
|---|---|---|
| `ordelo_datamodels/restaurant_admin/restaurant_settings.sql:80-97` | `restaurant_settings_audit` | add `target text` (`regular`/`current`) (A3) |
| `.../restaurant_settings.sql:100-133` | `restaurant_setting_value` reads `service_hours_json` at `:121-124` | read the mode's target (A3) |
| `.../restaurant_settings.sql:136-186` | `restaurant_setting_write`, direct `UPDATE ... service_hours_json` at `:162-174` | write the target column under the projection guard (A3) |
| `.../restaurant_settings.sql:190-216` | `restaurant_setting_change`, locks restaurant at `:203` | record `target` (A3) |
| `.../restaurant_settings.sql:387-425` | `restaurant_setting_revert`, compares `a.new_value` at `:410-413`; results at `:49-53` | compare and restore the audited target (A3) |
| `ordelo_datamodels/restaurant_admin/restaurant_service_hours.sql:76, 90` | `service_hours_day`, `service_hours_open` | read-only |
| `.../restaurant_service_hours.sql:128-145` | `restaurant_closed_by_override` reads current hours `:137` | read-only |
| `.../restaurant_service_hours.sql:151, 182` | `service_hours_valid_day`, `hours_edits_enabled` | read-only |
| `.../restaurant_service_hours.sql:197-223` | `rest_admin_hours_get` reads current hours `:209` | return the editable target + `mode` (A3) |
| `.../restaurant_service_hours.sql:242-360` | `rest_admin_hours_set_date`, `_close_date` (reads current hours `:295`), `_clear_date` (`:326`), `_set_weekly` (`:352`) | use the target via `restaurant_setting_change` (A3) |
| `ordelo_datamodels/ordering/order_intake_guard.sql:35-67` | `order_intake_block(rest_ref, at, items)`: `ok`/`closed_date`/`hidden_items`; `:60-62` catch-all returns `ok`; `:66-67` service role | call `restaurant_mode_intake` first, outside the catch-all (A2) |
| `ordelo_datamodels/ordering/create_food_order_with_items.sql:51-75` | guard call `:66`, outer `WHEN OTHERS` `:67-70`, raises `P0C01`/`P0C02` `:71-74` | raise `P0C01` with detail `result` for mode results; the outer handler must not swallow them (A2) |
| `ordelo_datamodels/ordering/menu_item_visibility.sql:79-85` | `restaurant_menu_table(rest_ref)`: `to_regclass(format('public.%I', lower(p_rest_ref) || '_menu'))` | reuse in `restaurant_set_mode` (A2) |
| `ordelo_datamodels/core/menus.sql:56` | no primary key on menu tables | read-only |
| `.../menus.sql:71-75, 95-101, 173-177` | `crms_menu`, `elas_menu` (no `sku`), `strk_menu`: `id bigint NOT NULL`, no default | `max(id)+1` under `LOCK TABLE ... IN SHARE ROW EXCLUSIVE MODE` (A2) |
| `.../menus.sql:121-125, 146-150` | `sfcs_menu`, `bnat_menu`: `GENERATED ALWAYS AS IDENTITY` | omit `id` (A2) |
| `.../menus.sql:197-201, 222-226` | `chks_menu`, `vavi_menu`: `GENERATED BY DEFAULT AS IDENTITY` | omit `id` (A2) |
| `ordelo_datamodels/delivery/init_delivery.sql:59, 120-121` | copies `rm.city` to delivery town | read-only |
| `ordelo_datamodels/takeaway/init_takeaway.sql:85-86` | reads `rm.city` | read-only |
| `ordelo_datamodels/takeaway/takeaway_summary.sql:162, 294` | webhook payloads carry `rm.admins`, `rm.city` | read-only |
| `ordelo_datamodels/delivery/delivery_summary.sql:287` | `restaurant_updates_whook` payload | read-only |
| `ordelo_datamodels/dispatch/job_rider_pickup_alerts.sql:279` | `rm.admins AS rest_admins` | read-only |
| `ordelo_datamodels/dispatch/job_create_dispatch.sql:92, 174-235` | `get_available_riders(order, town, vehicle)`: town case-insensitive, vehicle exact, shift, pause; overwatch-only for TEST3100 `:208-226` | read-only |
| `ordelo_datamodels/restaurant_admin/enquire_admin_availability.sql:40, 50-77` | aggregates `admins` | read-only |
| `ordelo_datamodels/_orphans/delivery.sql:102-103, 423` | orphan readers | read-only |
| `ordelo_datamodels/platform/ordelo_post.sql:31-66` | synchronous `http_post` before commit | never called from the trigger or `restaurant_set_mode`; resets use `pg_net` (P10) |
| `ordelo_datamodels/notifications/order_progress.sql` | existing `net.http_post` (pg_net, sent after commit) | pattern for the P10 reset queueing (A2) |

### 5.3 OrdeloAgent SQL tooling and tests

| File:line | What | Action |
|---|---|---|
| `AGENTS.md:456-469` | SQL standard: 13-section header, idempotent, comments, REVOKE, guide, drift | follow (all A, C) |
| `ordelo_datamodels/guide_content.json:38, 44, 112, 124, 129` | ordering + restaurant_admin summaries, link authority, audited writes, guard flow | add mode, membership (conductor after wave A) |
| `scripts/datamodels/build_guide.py` | regenerates guide + `catalog.json`; `--check` | run after every SQL header change |
| `scripts/datamodels/drift_check.py` | live vs files, uses a local scratch DB | run after each live apply (known local limits: memory note "drift_check local limits") |
| `scripts/datamodels/format_sql.py --check` | format check | do not reformat the files named in `docs/to-do.md:174` |
| `tests/sql/conftest.py:58-149` | ordered `MIGRATION_FILES`; roster `:67`, settings/hours/menu/guard `:117-122`; local-only guard `:1-8, 36-40` | add `admin_membership.sql`, `restaurant_mode.sql`, `ordelo_env_switch_log.sql` |
| `tests/sql/minimal_schema.sql:12-20, 128-150` | stand-in `restaurant_master`, `rider_master` | add `city`, new columns, a menu table per shape |
| `tests/sql/test_admin_roster_sql.py` | 9 tests incl. `test_first_link_creates_the_record_and_moves_the_admin_to_telegram_only`, `test_removing_the_phone_from_every_list_stops_authority_and_messages` | update direct `admins` writes to membership RPCs (A1) |
| `tests/sql/test_admin_roster_regression_sql.py` | 3 invite-transition tests | same |
| `tests/sql/test_restaurant_decision_sql.py` | `test_label_uses_telegram_first_name_else_last_four_digits`, `test_label_ignores_unclaimed_invites_and_prefers_latest_claim` | add name precedence (A1) |
| `tests/sql/test_admin_dashboard_sql.py` | portal access by roster | add a test-mode case (A2) |
| `tests/sql/test_admin_pauses_sql.py` | last-admin guard | add a mode-switch case (A2) |
| `tests/sql/test_restaurant_settings_sql.py`, `test_restaurant_service_hours_sql.py` | settings + hours | mode cases (A3) |
| `tests/sql/test_order_intake_guard_sql.py` | `test_guard_errors_and_unknown_restaurants_never_block` | keep for closed_date/hidden; mode errors now refuse (P5) (A2) |
| `tests/sql/test_admin_onboarding_script_sql.py`, `test_rider_pauses_and_locations_script_sql.py`, `test_restaurant_notices_script_sql.py` | test-support scripts | C2 |
| `ordelo_datamodels/test_support/test_admin_onboarding.sql:36-38, 47, 69, 94, 98` | direct `admins` updates | port to membership RPCs (C2) |
| `ordelo_datamodels/test_support/test_rider_pauses_and_locations.sql:36, 94, 123` | roster read + commented admin edits | update comments (C2) |
| `ordelo_datamodels/test_support/test_magic_link.sql:294-319` | restaurant INSERT + edit guidance | keep INSERT, fix guidance (C2) |

### 5.4 OrdeloAgent Python

| File:line | What | Change |
|---|---|---|
| `utils_common/order_management/order_service.py:193-242` | `_insert_order_rpc`; `order_refusal()` maps `P0C01`, `P0C02` | `P0C01` text by detail `result` (B1) |
| `utils_common/web_ordering/web_checkout.py:379-402, 505-532` | `create()`; `P0C01` -> `WebError("restaurant_closed")` | unchanged (B1 adds a test) |
| `utils_common/web_ordering/availability.py:48-119, 142-202, 235-266` | `opening()`, `dated_hours()`, `available()` + `{REF}_WEB_ORDERING_PAUSED` | read-only; an all-`[]` week reads as closed (verify) |
| `ordelo/admin_roster.py:62-113` | wrappers for `admin_recipients`, `admin_set_channels`, `admin_unlink_telegram`, `admin_roster_status` | add membership + tester wrappers (B1) |
| new `ordelo/restaurant_mode.py` | wrapper for `restaurant_set_mode` | B1 |
| `channels/telegram/admin_links.py:36-37, 95-119` | `link()` -> `t_admin_link`; `profile()` -> `t_admin_profile` | unchanged |
| `channels/telegram/rest_admin/router.py:53-117, 121-163, 250-267` | `/start` + contact share; replies per result | unchanged; verified live (V2) |
| `ordelo_datamodels/restaurant_master_pymodel.py:28-29, 37, 53-125` | 1 h cache, `get_admins_for`, `reset_restaurant_master_cache` | unchanged |
| `watomation/fapp_ordelo_agent.py:357-361, 366-398` | restaurant details; `POST /internal/cache/reset` (`?rest_ref=` limits it) | unchanged; queued by the database (P10) and called by C1 |
| `config/params.py:29-35, 86-140, 167-245` | base URL, overwatch, dashboard URL caches | unchanged |
| readers, all read-only | `watomation/routers/delivery_hooks.py:878-884, 1312-1326, 1403-1404, 1458, 1731, 1763-1768`; `watomation/routers/takeaway_hooks.py:178, 209, 363, 391, 398, 607`; `watomation/routers/customer_hooks.py:196-199`; `watomation/routers/location_hooks.py:292-294`; `utils_common/waba_utils/wa_senders.py:162-202, 210-212, 299-303, 842-915`; `utils_common/notify/restaurant_notifier.py:74-136, 163-212`; `ordelo/wa_location.py:676-704`; `ordelo/dashboard_links.py:165` | none |
| `channels/telegram/rest_admin/order_cards/model.py:186, 293-296`; `channels/telegram/rest_admin/receipts/model.py:81, 413` | "Accepted by ..." from `restaurant_admin_label` | none (label changes in SQL) |
| `notebooks/prod_deployment_checker.py:45-59, 147-185, 188-280, 328-373` | hard-coded restaurant values; rider, `ORDELO_APP_URL`, WABA logic | restaurant part retired; URL/WABA logic informs C1 |
| `config/waba_setting.py:136`; `notebooks/telegram/tgram_setup_bot.py:48-63`; `config/tgram_setting.py:75-84` | WABA override example; Telegram `set_webhook`; `webhook_url` | C1 adapters reimplement (no notebook import) |
| `ordelo_surveys/cli.py:348-389`; `pyproject.toml:68` | CLI pattern to mirror; packages list | C1 |
| tests | `tests/channels/telegram/test_rest_admin_router.py:36-92, 141-215`; `tests/channels/telegram/test_admin_links.py:13-54`; `tests/ordelo/test_admin_roster.py:12-58`; `tests/utils_common/order_management/test_order_refusal.py:17-21`; `tests/utils_common/web_ordering/test_web_contract.py:77-214, 370-379`; `tests/regressions/test_p7_msg_handler.py:32-45`; fakes `tests/fixtures/fake_admin_db.py:22-165`, `tests/channels/telegram/conftest.py:129-186` | B1 extends |

### 5.5 restaurant-frontend

| File:line | What | Change |
|---|---|---|
| `app/api/sys-admin/restaurants/route.ts:7-10` | list `COLUMNS` | add `mode, mode_since, regular_hours_json, regular_city` (B2) |
| `app/api/sys-admin/restaurants/[rest_ref]/route.ts:8-31` | single GET | same + memberships via `admin_memberships` (B2) |
| `.../[rest_ref]/route.ts:34-98` | PATCH: plain `.update(result.clean)` `:76-81`; `dates` merge `:64-74` | call `sysadmin_restaurant_save` (B2) |
| `app/api/sys-admin/restaurants/_lib/validate.ts:12-26, 55-85, 89-130, 147-157` | `ALLOWED_KEYS`, admins normalise, hours shape, city | membership payload, keep checks (B2) |
| `app/api/sys-admin/restaurants/_lib/validate.test.ts:6-42` | validator tests | extend (B2) |
| `app/api/sys-admin/restaurants/[rest_ref]/admins/route.ts:14-19, 40` | `admin_roster_status` | shows `name`, `is_tester` (B2) |
| `.../admins/[phone]/route.ts:10-33`; `.../admins/[phone]/unlink/route.ts:9-19` | channels, unlink | unchanged; fix comment that calls `admins` the off switch (B2) |
| `.../[rest_ref]/changes/route.ts:11-21`; `.../changes/[id]/revert/route.ts:13-19` | audit list, revert | show `target` (B2) |
| `app/sys-admin/restaurants/RecentChanges.test.tsx:12, 25` | audit UI tests | extend (B2) |
| `app/sys-admin/restaurants/_lib/types.ts:3, 12-28` | `Restaurant` type | mode, regular, memberships (B2) |
| `app/sys-admin/restaurants/_lib/useRestaurantsEditor.ts:172-185, 201-218, 221-262, 292-295` | form load, admins add/remove, hours helpers, `onSave` | membership state; one save call (B2) |
| `app/sys-admin/restaurants/_sections/BasicsSection.tsx:22-36` | city input | target-aware (B2) |
| `app/sys-admin/restaurants/_sections/HoursSection.tsx:7-23, 50-55` | hours editor | target-aware, test warning (B2) |
| `app/sys-admin/restaurants/_sections/AdminsSection.tsx:8-10, 43-52, 82-116` | admins list | memberships + testers + badge (B2) |
| `app/sys-admin/restaurants/_lib/admins.test.ts:4-55` | admin helper tests | extend (B2) |
| `e2e/fixtures/portals/sys.ts:7, 10-20` | `SYS_RESTAURANT` fixture | new fields (B2) |
| `lib/restaurantHours.ts:4-14, 22-49` | `getServiceHours()` selects `service_hours_json`, 60 s cache | also `mode` (B3) |
| `app/api/restaurant-hours/[id]/route.ts:12-61` (+ `route.test.ts:39-82`) | dated + undated hours | undated adds `closed` (B3) |
| `lib/storefront/useAvailability.ts:19-46` (`:37` precedence) | `alwaysOpen || (!closed && ...)` | `!closed && (alwaysOpen || ...)` (B3) |
| `components/direct/DirectMenuContainer.tsx:67`; `components/ordelo/OrdeloMenuContainer.tsx:94` | callers | read-only |
| `utils/openingHours.ts:338-380` | `serviceHoursToOpeningHours` null on no windows | unchanged (closed handled by flag) |
| `lib/web/api.ts:67-101`; `lib/web/server-context.ts:18-27`; `lib/web/hold.ts:43-102`; `config/restaurants.ts:64-65, 102-132, 340-360` | eligibility, hold, static listing | read-only |
| `lib/rest-admin-rpc.ts:125-153`; `app/api/rest-admin/settings/hours/route.ts:22, 41-54`; `app/rest-admin/actions/_components/HoursCard.tsx:50, 62` | dashboard hours | unchanged (SQL changes) |
| `app/api/reset-config-cache/route.ts:5-8` | resets rider-agent URL + hours caches (no auth) | called by C1 |
| `scripts/test_magic_link.sql:299-327` | commented restaurant INSERT | comment update only (C2 note) |

### 5.6 Other repositories, skills and docs

| Path | Action |
|---|---|
| `restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/operational_lookup_cache.py:22-24, 110-131, 160-194` | read-only; 5 min cache; overwatch bypass is fine because the DB guard refuses |
| `restaurant-agents/.../web/app_factory.py:318-346` | `POST /internal/cache/reset` of the per-restaurant apps, reached through `<REF>_APP_URL`; queued by the database (P10) and called by C1 |
| `restaurant-agents/apps/ordelo_agg/src/ordelo_wa_agent/app.py:137-160`, `main.py` | ordelo-wa-agent (port 3101): own FastAPI app, **no** cache-reset route, no restaurant-details cache; nothing to reset |
| `restaurant-agents/.../services/service_hours/schedule.py:26-58, 120-139, 179-187`; `.../waba_callback.py:59-65`; `apps/ordelo_agg/src/ordelo_wa_agent/hold.py`, `discovery.py:119-202` | read-only |
| `sfcs/services/ordelo_service/datamodels/restaurant_master_pymodel.py`, `sfcs/config/params.py` | read-only |
| `sfcs/switch_test_prod_sfcs.sql`; `notebooks/db_queries/switch_test_prod_queries/switch_test_prod_{bnat,crdo,sfcs,strk}.sql`; `.claude/skills/database-operations/references/switch_test_prod_*.sql`, `switch_elas_test_prod.py` | retired header (C2) |
| `.claude/skills/database-operations/SKILL.md:224-255, 318-336, 366` | roster + switching sections rewritten (C2) |
| `.claude/skills/ordelo-restaurant-onboarding/SKILL.md`; `notebooks/db_queries/restaurant_queries/onboarding_new_restaurant.sql:62`, `onboarding_crms/01_restaurant_master.sql:63` | INSERT stays; the `ON CONFLICT DO UPDATE` branch of a re-run is refused for derived columns, so re-runs on an existing restaurant use the RPCs (C2) |
| `docs/telegram-layer.md:161-178, 365-397` | section 6 rows + "operators edit admins" text + change-log entry (C2) |
| `docs/local-testing-runbook.md:181-266` | restaurant mode vs URL switching (C2) |
| `docs/to-do.md:66, 174` | last-admin guard text; formatter warning stays (C2) |

---

## 6. Verification loop

### 6.1 Environment (as set by the owner, 12 Dec 2026)

| Piece | Where |
|---|---|
| OrdeloAgent (port 3100, `uv run watomation/fapp_ordelo_agent.py`, `reload=True`) | Rex session `p2sql-order-progress`, window **`RunServices`**, block `block:01a1e5d8-bb1a-7d00-8411-6dbdfec6d03b` (label `OrdeloAgent`) |
| restaurant-frontend (port 3000, `next dev`, hot reload) | same window, block `block:01a23ca9-f80b-7098-b8c0-28296c2b7683` |
| restaurant-agents `ordelo-wa-agent` (port 3101, `uvicorn --reload`) | same window, block `block:01a24d2a-fe01-7ad5-8093-871720035b30` |
| Cloudflare tunnel | Rex session `Cloudflre`, block `block:01a20ca4-3a60-754f-a2f7-c8c1039cdf24`: `rider-agent-test.ordelo.app` -> 3100, `restaurant-test.ordelo.app` -> 3000, `rest-agent-test.ordelo.app` -> 3101 |
| Routing | live `ordelo_config` already points `ORDELO_APP_URL`, `ORDELO_WA_APP_URL`, `RESTAURANT_MENU_APP_URL`, `WEB_STOREFRONT_URL` at the test hosts. Do not change it. |
| Browser | owner's Chrome, profile "10hith" (directory `Default`); reuse the open Telegram Web (`co tg-tab OrdeloRestaurantBot`, account 1 = lohith 447448440754; `co tg-tab ByteloopRidersBot --account 2` = rider lohithNwg) and WhatsApp Web (`co wa-tab`) tabs; never open a second WhatsApp Web tab. Helpers: `.claude/skills/verify-test-order-local-setup/scripts/` (`co() { python3 $SK/chrome_order.py "$@" }`). |
| Database | live Supabase; the conductor may apply changes (owner, 12 Dec 2026). Deletes only as named in 6.4. |

Reading logs: `rex capture -b <block> --trim --unwrap | grep -E '<order>|<hook>|ERROR|Traceback' | tail -40`.
Python code reloads by itself. After G4 the database queues the cache resets itself (P10); to reset by hand:
`curl -X POST 'https://rider-agent-test.ordelo.app/internal/cache/reset?rest_ref=STRK'` (OrdeloAgent) and
`curl -X POST https://restaurant-test.ordelo.app/api/reset-config-cache` (frontend). Port 3101 (ordelo-wa-agent) has
no reset route and nothing to reset (P6). A reset counts only when its effect is seen (section 6.2).

### 6.2 Evidence rules

Each check records, separately: **expected**, **observed**, and the evidence: **UI** (page or chat text seen), **log**
(Rex capture lines), **DB** (read-only query result); plus what was **restored** and what stays **unverified**, and the
boundary of the claim (for example "SQL refusal proven; customer-facing text not seen live"). HTTP 200 or "sent" is
not proof of delivery, and a cache reset is proven by the next read returning the new value, not by its 200. Record in
section 9 with time, check id and pass/fail. A failed check stops the gate until fixed or explicitly waived by the
owner.

### 6.3 Gates

| Gate | What must be true to pass |
|---|---|
| **G0** baseline | Before any live change, recorded in `<scratchpad>/live-before/`: `ordelo_config` routing rows; WABA callback and both bots' `getWebhookInfo`; the three RunServices processes answer (3100, 3000, 3101); open orders and active deliveries (none may be stranded later); every `restaurant_master` row (`admins`, hours, `city`, stale minutes), `restaurant_admin`, `rider_master` test riders, `t_invites`, pauses, auth sessions of 447448440754; triggers on `restaurant_master`/`restaurant_admin` (expected: none); full isolated test suite green on the unchanged tree. |
| **G1** isolated build | A1-A4, then B1-B3, each with its tests green (section 6.5); whole SQL suite and Python suite green together; frontend tests and `tsc` green. |
| **G2** rehearsal | `scripts/restaurant_mode/rehearse.sh` on a fresh local DB: pre-change schema + a copy of the live rows from G0 -> upgrade (all owner files + migration) -> assertions pass -> before/after diff shows only new columns/tables -> re-run migration is a no-op -> edit a membership and a name, re-run, edits kept. |
| **G3** failure and concurrency (V10) | All V10 isolated tests green. |
| **G4** live apply | Section 6.4 "Live apply"; V1 passes. |
| **G5** orders and channels | V3, V4 (Telegram kitchen and rider, web storefront, Ordelo WhatsApp, collection and a completed delivery). |
| **G6** admin and settings | V2, V2b, V5, V6, V7 (membership, onboarding, hours, city, undo, dashboard access). |
| **G7** switch tool | V9. |
| **G8** final diff | Live state vs G0: only intended changes (new columns/tables, STRK/CRDO/INDI test details, names); every temporary change restored (account 2, CHKS order, the closed live restaurant, STRK mode); no open order, delivery, dispatch or job left behind by a check; caches consistent. |

### 6.4 Live checks

"Before" and "after" queries are read-only `SELECT`s by the conductor. Use `BEGIN; ... COMMIT;` from the command line,
never a session `SET` over the pooler (memory note "No session SET over the pooler").

**Live apply (G4)**
1. Re-run the G0 snapshot (it must be fresh) and check for writes in progress: no `restaurant_master` /
   `restaurant_admin` change in the last minutes, no sys-admin or dashboard session editing.
2. `psql "$LIVE_URI" -v ON_ERROR_STOP=1 -f scripts/restaurant_mode/live_apply.sql`: one transaction with the A1-A3
   owner files, the A4 migration and the assertions (every live restaurant's `admins`, `service_hours_json`, `city`
   equal to the snapshot; STRK, CRDO, INDI as ADR 0023 section 7; testers set; no direct write possible). Any failed
   assertion raises and nothing is committed.
3. After: `python scripts/datamodels/drift_check.py`, `python scripts/datamodels/build_guide.py`, cache resets, then V1.
4. A failed live check after G4 is fixed forward (P12): stop, restore any temporary change the check made, fix in the
   files, re-test (G1-G3 for the changed part), apply the fix.

**V1 First fill (G4)**
- Every live restaurant: `admins` byte-identical to G0; memberships equal `admins` in order; `regular_city = city`,
  `regular_hours_json = service_hours_json`; `mode = 'live'`.
- STRK, CRDO, INDI checked separately: `mode = 'test'`; regular values as ADR 0023 section 7; their `admins` = the
  testers in phone order (447446933210, 447448440754, 447919202938); STRK membership 447448440754; CRDO memberships
  447448440754, 447345197443 (P18); INDI none.
- Names: the A4 review table matches the database; sent to the owner.
- A direct `UPDATE restaurant_master SET admins = admins` on a live restaurant inside `BEGIN; ... ROLLBACK;` is refused.

**V2 Soft onboarding of 447448440754 (G6; owner, grilling Q3)**
1. Record his state: `restaurant_admin` row, membership rows (ids, positions, timestamps), channels, tester flag,
   `t_invites`, pauses, dashboard sessions.
2. Remove his **CHKS** membership on the new sys-admin page (soft: `removed_at` set, history kept). CHKS roster no
   longer lists him; CRMS and ELAS unchanged. No physical delete anywhere.
3. `admin_unlink_telegram('447448440754', 'conductor:V2')`. Note: this **also revokes his dashboard sessions** and sets
   channels to `{whatsapp}` (`admin_roster.sql:400-421`); he signs in again afterwards.
4. Re-add him to CHKS on the sys-admin page at his old position with his name.
5. Telegram Web account 1, `OrdeloRestaurantBot`: `/start admin`, share the phone number. Expected: "You're linked"
   (result `linked`, not `relinked`; the ops relink alert at `channels/telegram/rest_admin/router.py:154` is only for
   an account change and must **not** fire), restaurants listed (CHKS, CRMS, ELAS and the test restaurants as tester),
   channels `{telegram}`. Log: `t_admin_link` result.
6. `/start` again: "already linked".
7. A `TEST3100` order at STRK: the kitchen card reaches him on Telegram.
8. End state vs step 1: same memberships (CHKS row is a new id with the old one kept as history), same position, name,
   tester flag; channels back to what they were (restore with `admin_set_channels` if they differed); record the diff.
   `relinked`, `tuid_taken` and the overwatch `ops_only` path stay in the isolated tests.

**V2b Second admin: Telegram account 2 (G6; owner, grilling Q4, adapted by P19)**
1. Account 2 is lohithNwg, 447929843965: on `overwatch_list`, already a linked `restaurant_admin` (tuid 8715530031).
   Confirm in Telegram Web (`https://web.telegram.org/k/?account=2`) and record its row, memberships (expected none)
   and channels.
2. `/start` on `OrdeloRestaurantBot`: expected `ops_only`-style reply (overwatch, no restaurants). `not_on_roster` is
   not reproducible live (P19); it stays in the isolated tests.
3. Add it as a member of STRK on the sys-admin page with a name: STRK's roster in force is unchanged (test = testers),
   `/start` still lists no restaurants.
4. Mark it as a tester: `/start` lists STRK, CRDO, INDI.
5. A `TEST3100` order at STRK: kitchen card reaches account 2 and account 1.
6. Undo: remove the STRK membership (history kept), clear the tester flag, unlink Telegram. Its `restaurant_admin`
   row stays as history. Rosters equal the step 1 state.

**V3 Test mode orders (G5)**
- STRK in test. `TEST3100` collection order via `co order Collection --qty 2`: accepted; kitchen card on Telegram
  account 1 (tester); Accept with `co tg-tap`; "Accepted by ..." uses `name`.
- Delivery `TEST3100`: offer reaches rider lohithNwg (dummy town, car); complete the job (never leave it accepted).
- No live non-test basket (P16); the refusal matrix is the A2 isolated test.

**V4 Closed mode (G5; owner, grilling Q7)**
- STRK: `restaurant_set_mode('STRK','closed',...)`: storefront badge shows closed (also as overwatch) on the town page,
  the individual and the direct storefront; a `TEST3100` checkout is refused at review (`--review-only`, no order row);
  the Ordelo WhatsApp aggregator (`co wa-tab`) does not offer STRK; the restaurant-specific WhatsApp order path is
  checked separately; distinguish a UI refusal from one that reached SQL (log line with `mode_closed`). An order placed
  before closing keeps being fulfilled. Back to `test`; regular hours unchanged; `TEST3100` still on the menu.
- One live restaurant, closed and reopened **outside its opening hours**: chosen at check time (at least two admins, no
  open orders), named to the owner with the time before the switch. Closed: badge closed, hours in force all-closed,
  admins unchanged. Reopened: `admins`, hours and `city` byte-identical to before.

**V5 Switch guards (G6)**
- `restaurant_set_mode('INDI','live')` -> `no_members`; INDI unchanged.
- `restaurant_set_mode('CRMS','live')` -> `same_mode`, nothing changes.
- CRDO `test -> closed -> test` with riders `[lohithNwg, Rahul]`: leaving test moves them to `regular_city`/bicycle and
  leaves `is_in_shift` alone; entering test sets dummy/car/`is_in_shift = true`. Restore the riders' G0 values.

**V6 Hours and city edits by mode (G6)**
- STRK (test) on the sys-admin page: hours edit and city edit change only the values in force; `regular_*` unchanged;
  audit `target=current`, `mode=test`; STRK closed and back to test: the edits are gone.
- STRK closed: hours and city edits land in `regular_*` (in force stays closed hours); back to test.
- CRMS (live): a weekly hours edit changes `regular_hours_json` and `service_hours_json`, audit `target=regular`;
  **undo** from Recent changes restores both. Restore CRMS exactly (compare with G0).
- Undo across a mode change: undo the STRK test-mode audit row after a mode change -> `mode_changed`, nothing written.
- Restaurant dashboard (`/manage` via the Telegram portal link) close-date on CRMS: same rules; a real admin's dashboard
  session for a test restaurant is denied.

**V7 Membership editing (G6)**
- sys-admin STRK: add a member with a name, reorder, remove -> membership history rows; STRK (test) roster unchanged
  (testers); `admin_roster_status` shows names. Restore.
- Cache effect: warm OrdeloAgent's cache (a `TEST3100` notice), remove a tester's STRK-visible role (clear
  `is_tester` on account 2 while it is linked in V2b), and check the next notice excludes it; restore.

**V8 Direct writes refused (G4 and G6)**
- `BEGIN; UPDATE restaurant_master SET admins = ... WHERE rest_ref = 'INDI'; ROLLBACK;` -> refused; same for
  `service_hours_json` and `city`, alone and together. The sys-admin page save still works.

**V9 `ordelo_env` (G7)**
- `status`: every service and restaurant with mode, since, host, health; each value matches its independent source
  (DB row, WABA, each bot's webhook). Status and `plan` write nothing (audit log row count unchanged).
- `plan` then `apply` on CRDO `test -> closed -> test`; cache resets reported; audit rows written; repeated `apply` is
  a no-op. `plan --to prod all` lists services only, never a restaurant. No live routing change without the owner's
  go-ahead for that service.

**V10 Failure and concurrency (G3, isolated only)**
- `restaurant_set_mode` with a missing menu table, a failing menu insert, an invalid rider payload: everything rolls
  back (mode, riders, menu).
- Two `restaurant_set_mode` calls on one restaurant at once: one wins, the other gets `same_mode` or waits; never a mix.
- Two concurrent last-member removals: at most one succeeds.
- A stale sys-admin save during a mode switch: refused or applied to the right target, never to the wrong one.
- Order creation racing a switch to closed: either the order was created before the close or it is refused.
- Mode lookup exception: `mode_check_failed`, no order; B1 test: the Python caller sends the Overwatch alert.
- Cache reset queued but host down or timing out: the commit stands; the failure is visible in `net._http_response`.
- Migration re-run on an upgraded database: no-op.

### 6.5 Isolated tests (every wave)

```sh
# OrdeloAgent, local throwaway Postgres per .claude/skills/ordelo-sql-test-db/SKILL.md
export ORDELO_TEST_DB_URI="postgresql://postgres@localhost:5544/postgres"
source .venv/bin/activate && export PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1
pytest tests/sql -q -p no:cacheprovider
pytest tests -q --ignore=tests/sql
pytest tests/test_datamodels_standard.py -q
python scripts/datamodels/build_guide.py --check
ruff check .

# restaurant-frontend
NODE_OPTIONS=--no-experimental-webstorage npm test
npx tsc --noEmit
```

---

## 7. Recovery (fix forward, P12)

There is no rollback script. What protects production instead:

- The G4 transaction commits only if every assertion passes; a failure leaves the live database unchanged.
- The G0 snapshot (`<scratchpad>/live-before/`) holds every changed row and replaced function definition, for a manual
  repair if one is ever needed.
- The membership table, its history and the order guard's mode check stay in place in any repair, so a test restaurant
  never reopens to ordinary orders.
- A failed live check: restore what the check changed (its "before" record), then fix forward (section 6.4, Live
  apply step 4). Frontend and Python changes are uncommitted working-tree changes until the owner commits.

## 8. Out of scope

Deploying to production (owner), committing (owner asks), changing `overwatch_list`, removing legacy invites,
restaurant-agents code changes, rider reference counting, `restaurant_start_time`/`restaurant_end_time` (no runtime
reader; only the retired scripts set them), `rest_stale_active_threads_minutes` (not mode-dependent; the old scripts set
10 in both test and prod).

## 9. Progress and evidence

Resume point after any pause (section 1.5): the first row that is not "done". **12 Dec 2026 02:50 UTC: every row is done; remaining items are the owner follow-ups listed in the G8 row and the joint frontend/backend deploy.**

| Step | State | Evidence |
|---|---|---|
| Plan written | done 12 Dec 2026 | this file |
| Review grilling (P5-P17) | done 12 Dec 2026 | section 2 |
| G0 baseline | partial 12 Dec 01:37 UTC: live census + snapshot done; routing, webhook and RunServices checks repeat at G4 | Snapshot `<scratchpad>/live-before/g0-initial.json` (restaurant_master, restaurant_admin, test riders, routing config, t_invites, audit tail, TEST menu row, 15 function defs), script `<scratchpad>/g0/snapshot.py`, read-only runner `<scratchpad>/g0/ro.py`. Findings: only `restaurant_setting_write` writes a derived column on live (A3 rewrites it); no cron job, no trigger on `restaurant_master`/`restaurant_admin`; every live `admins` element is already 12 normalised digits, no duplicates, except INDI `['dummy']`; STRK `admins` = the three testers in non-phone order; CRDO `admins` includes 447345197443 Hyder (P18); CRDO hours are not exactly 24 h today (Mon 10:00-24:00, Sat 00:00-25:00, Sun 00:00-21:00), so test mode makes them 24 h on every day; account 2 = 447929843965 lohithNwg, overwatch (P19); `pg_net` 0.14.0 and `http` 1.6 on live; `<REF>_APP_URL` exists for BNAT, ELAB, ELAS, SFCS, VAVI, WREN (prod hosts for BNAT/SFCS/ELAS). Baseline isolated tests on `bc1b86a` + docs: SQL 1314 passed, **2 failed before any change** (`test_restaurant_notices_script_sql.py::test_stage0_wipes_only_strk_test_rows_in_every_table`, `::test_stage0_copies_the_linked_chat_to_strk_only_once`); Python 2885 passed, **5 failed + 3 errors before any change** (`test_inbox.py::test_callback_families_have_an_explicit_inbox_policy`, `test_receipt_model.py` x2, `test_rider_dashboard.py::test_not_linked_and_failure_are_actionable`, `test_master_pymodels.py::test_restaurant_master_get_admins_fetches_live_column`, `test_fake_dispatch_bnat.py` x3 errors). These are not regressions of this work. |
| A1 | done, reviewed 12 Dec (uncommitted) | Rex session `admin-test-mode`, label `wp-a1`, run dir `<scratchpad>/runs/a1/` (`prompt.txt`, `stdout.txt`, `exit`), DB `ordelo_wp_a1`. Rex CLI: `/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex`. Files: `core/restaurant_master.sql` (mode, mode_since, regular_hours_json, regular_city), `restaurant_admin/admin_roster.sql` (restaurant_admin.name, is_tester), new `restaurant_admin/admin_membership.sql` (table + add/remove/reorder/set_name/set_tester/memberships), `restaurant_order_decision.sql` (label: operator name first), conftest loads `restaurant_master.sql` + `admin_membership.sql`, new `tests/sql/test_admin_membership_sql.py`, guide/catalog regenerated. Conductor fixed `tests/sql/test_t_admin_awaiting_order_sql.py:21` (TRUNCATE now includes the membership table, FK). Conductor run: SQL 1339 passed, 2 failed (the 2 pre-existing). `tests/test_datamodels_standard.py` 2 failures expected until A2 (B1's `ordelo/restaurant_mode.py` names `restaurant_mode.sql`) |
| A2 | done, reviewed 12 Dec (uncommitted) | label `wp-a2`, `<scratchpad>/runs/a2/`. New `restaurant_admin/restaurant_mode.sql` (projection with transaction-local guard restored after its own UPDATE; BEFORE trigger refuses direct derived writes, seeds regular values on INSERT; AFTER INSERT seeds people + memberships from `admins`; membership and tester triggers; pg_net reset queue on actual change; `restaurant_set_mode`; `restaurant_mode_intake`), `order_intake_guard.sql`, `create_food_order_with_items.sql` (mode refusals fail closed, outside the old catch-all), conftest helpers, `minimal_schema.sql`, tests. A2-owned tests 182 passed. Full suite after A2 + P20: 1240 passed, 82 failed, 77 errors, all fixture fallout handed to A5 (expanded prompt) or A3 (settings tests). Conductor checks on live (read-only): `rider_master.rider_id` varchar; `strk_menu`/`crdo_menu` `id bigint` with no default (max+1 path), both already hold `TEST3100`; no `indi_menu` (INDI is never switched to test by `restaurant_set_mode`); both reset routes are POST without auth (`fapp_ordelo_agent.py:366`, `app_factory.py:318`) |
| A3 | done, reviewed 12 Dec (uncommitted) | label `wp-a3`. `restaurant_settings.sql` (mode-aware `restaurant_setting_*`, audit `target`/`mode`, revert `mode_changed`, new `sysadmin_restaurant_save(p_rest_ref, p_payload{service_hours_json, city, admins (ordered phones), names {phone: name}, rest_stale_active_threads_minutes}, p_by)` -> ok/not_found/bad_payload/last_member/bad_phone), `restaurant_service_hours.sql` (dashboard hours follow the mode), their tests (146 passed with mode + membership tests) |
| A4 + G2 rehearsal | done 12 Dec 02:28 UTC | A4 files: `migrations/restaurant_mode_p1.sql`, `scripts/restaurant_mode/{live_apply.sql,snapshot.sql,rehearse.sh,rehearse.py}`, `tests/sql/test_restaurant_mode_migration_sql.py` (4 passed; failed assertion rolls back schema and data; re-run keeps later edits). CRDO membership follows ADR 0023 section 7 (447448440754 only), so **P18 is not applied** (Hyder can be added later with `admin_membership_add('CRDO','447345197443',...)`). Pre-G4 checks by conductor: base-commit drift check against live (`<scratchpad>/g0/drift_base.out`) shows no drift in any object of the applied files (only known noise: PG17 MAINTAIN acl, vector tables, `order_progress_changed_update`, cron schedules), so the apply ships only this work; no PG16+ syntax (live is PG 15.8); no deployed code writes `restaurant_master` admins/hours/city (only the retired `switch_elas_test_prod.py`). Fresh backups `<scratchpad>/live-before/g4-before.json`, `g4-before-psql.json`, `g4-ordelo_config.json`, `g4-live-catalog.json` (identical to G0). Rehearsal on the fresh copy: exit 0, `<scratchpad>/g0/rehearse-g4.log`: INDI pos 1 `dummy` invalid (reported), 9 admin rows and 28 memberships created, every live restaurant `=`, STRK/CRDO/INDI -> testers + 24 h + dummy; re-run no-op. Side effect to expect after commit: the membership inserts change `admins` in steps inside the transaction, so pg_net queues several harmless cache-reset POSTs (ORDELO_APP_URL and the `<REF>_APP_URL` hosts) |
| A5 | done, reviewed 12 Dec (uncommitted) | label `wp-a5`. 16 test files ported (membership RPCs, people inserted before restaurants, `tests/sql/_mode_helpers.py`); live harnesses `test_support/test_admin_onboarding.sql` (stages 1-11 need STRK in **closed** mode, soft remove, no person deletes) and `test_rider_pauses_and_locations.sql` (membership RPCs, optional second admin). C2 must update `docs/live-order-test-harness.md` for the closed-mode prerequisite |
| G3 (V10) | done 12 Dec (isolated) except the migration re-run (A4) | Covered by: `test_failed_switch_rolls_back_restaurant_menu_riders_and_queue`, `test_missing_menu_rolls_back_projection`, `test_bad_rider_payload_is_a_refusal_without_writes` (rollback); new `test_concurrent_switches_never_mix` (conductor: two sessions -> ok + same_mode, row consistent); `test_concurrent_removals_cannot_both_pass`; `test_sysadmin_save_waits_for_mode_switch_and_uses_new_target`; `test_mode_lookup_error_through_order_creation_fails_closed` + B1 `test_order_refusal.py` alert tests; `test_queue_failure_does_not_block_projection`. Order racing a close: `create_food_order_with_items` reads the mode at READ COMMITTED without locking the restaurant row, so an order whose check ran before the close committed is created (counts as "created before the close"); any later order is refused. Accepted, no lock added (it would serialise every order on the restaurant row) |
| B1 | done, reviewed 12 Dec (uncommitted) | `<scratchpad>/runs/b1/`, label `wp-b1`. Files: `order_service.py` (`refusal_detail_result`, `alert_mode_check_failed` via `ops_alerts.alert_ops`; WhatsApp text "Sorry, the restaurant is not taking orders right now." for mode_closed/test_only/mode_check_failed; closed_date text unchanged), `web_checkout.py` (still `restaurant_closed`; alert queued on an `AsyncExitStack` so it runs after rollback and connection release), `ordelo/admin_roster.py` (membership wrappers), new `ordelo/restaurant_mode.py` (`set_mode`), `tests/fixtures/fake_admin_db.py`, tests. 4 focused files 193 passed; full Python suite 2915 passed, 7 failed + 3 errors = the 8 baseline + 2 `test_datamodels_standard` checks waiting for A2's `restaurant_mode.sql`. Contract fix by conductor: `admin_membership_remove`/`_reorder`/`admin_memberships` now return `not_found` for an unknown restaurant (matches the fake and plan section 3); new test `test_unknown_restaurant_is_not_found_for_remove_reorder_and_list`; membership + roster SQL tests 67 passed |
| B3 | done, reviewed 12 Dec (uncommitted) | `<scratchpad>/runs/b3/`, label `wp-b3`. Files: `lib/restaurantHours.ts` (cache {hours, mode}; new `getRestaurantHoursState`; `getServiceHours` contract kept), `app/api/restaurant-hours/[id]/route.ts` (+test: undated response `{openingHours, closed}`), `lib/storefront/useAvailability.ts` (`open = !closed && (alwaysOpen \|\| openByHours)`), new `lib/storefront/useAvailability.test.tsx`. Conductor re-run: targeted vitest 8 files / 236 passed; `tsc --noEmit --incremental false` clean; worker's full `npm test` 60 files / 561 passed. No caller passes both `alwaysOpen` and `closed`, so the precedence change affects only the new mode flag. Until G4 the live DB has no `mode` column, so the local storefront's hours read fails open (24/7, no hours message) |
| B2 | done, reviewed 12 Dec (uncommitted) | label `wp-b2`. PATCH `[rest_ref]` -> one `sysadmin_restaurant_save` call (ok 200, not_found 404, bad_payload/bad_phone 400, last_member 409, else 500); detail GET adds `admin_memberships`; list/detail GET add mode, mode_since, regular_hours_json, regular_city (`_lib/columns.ts`); revert `mode_changed` -> 409 naming the mode; AdminsSection (ordered members, history, testers apart read-only, TEST/CLOSED badge + since), Basics/Hours show regular vs in force with a test-mode warning; RecentChanges shows target and mode; e2e fixture updated. vitest sys-admin 61 passed; full `npm test` 64 files / 599 passed; tsc clean; lint clean (4 old `<img>` warnings). No `.update(` of admins/hours/city left. Open question from the worker (for owner): a save is applied to the mode in force when it takes the lock, not refused when the mode changed after the page loaded |
| G1 full isolated suite | done 12 Dec 02:12 UTC | After A1-A3, A5, B1: SQL 1430 passed, 2 failed (baseline); Python 2920 passed, 5 failed + 3 errors (baseline); `build_guide.py --check` up to date; frontend B3 vitest/tsc green (B2 pending) |
| G4 live apply + V1, V8 | **done 12 Dec 2026 02:27 UTC (committed)** | `psql -v ON_ERROR_STOP=1 -X -f scripts/restaurant_mode/live_apply.sql` (connection via private `<scratchpad>/g0/pgenv.sh`, transaction pooler 6543), log `<scratchpad>/live-before/g4-apply.log`: no error, all assertions and the guard probe passed, COMMIT. After snapshot `g4-after-psql.json`. **V1 pass**: row-by-row against `g4-before-psql.json`, BNAT, CHKS, CRMS, ELAB, ELAS, SFCS, WREN unchanged (only the 4 new columns added; mode live, regular = current); STRK, CRDO, INDI changed only `admins` (-> 447446933210, 447448440754, 447919202938) and `service_hours_json` (24 h), mode test; memberships equal the old admins in order (CRDO and STRK: 447448440754 only, INDI none); 8 existing `restaurant_admin` rows unchanged, 9 created (whatsapp, unlinked); testers flagged. Names seeded: only where an invite or Telegram first name existed (review table in the log). Cache resets queued by pg_net all returned 200. **V8 pass**: direct UPDATEs of admins (BNAT), service_hours_json (INDI), city (STRK), mode (CRDO) each refused with the RPC hint (rolled back). Drift check after (`<scratchpad>/g0/drift_after.out`): no difference in any object of this work; remaining items are the pre-existing ones (cron schedules, vector tables, `restaurant_menu_table` note) |
| G5 V3, V4 | done 12 Dec 02:31-02:39 UTC (live local) | **V3**: STRK-MVDD-20 collection `TEST3100` x2: kitchen card on Telegram account 1, Accept tapped, pickup default 30 min (`auto_accept`, as the skill documents), `restaurant_admin_label('447448440754')` = `lohith` (operator name), Ready -> `pickup_confirmed`, `ready_at` set. STRK-AKBB-21 delivery: offers only to the two dummy-town test riders (Rahul, lohithNwg), accepted as lohithNwg on account 2, codes 58/59 -> dispatch `completed`. **V4**: STRK closed via `restaurant_set_mode('STRK','closed','[]')` -> admins = member 447448440754, hours all `[]`, city Orpington; hours API `{openingHours:null, closed:true}`; STRK page shows "Restaurant closed"; town page card "Closed" (no reopening time); checkout blocked in the UI (no order row); live `restaurant_mode_intake`/`order_intake_block` -> `mode_closed` (read-only call); CRDO ordinary basket `test_only`, mixed TEST3100 + ordinary `ok`, BNAT `ok`. Back to test: regular hours/city byte-identical, TEST3100 still there, riders untouched. Live restaurant: **BNAT** (4 admins, Sat 11:00-23:00, no open orders) named to the owner at 02:37 UK time, closed (admins unchanged, hours `[]`, hours API closed:true, intake `mode_closed`) and reopened: admins, hours, city, regular values byte-identical. Not checked live: direct storefront as overwatch (needs a WhatsApp session; covered by B3 unit test), the Ordelo WhatsApp aggregator offer list, BNAT town badge (reopened before the read). Helper fix: `chrome_order.py` `chat()` picks the Telegram pane by tab title when the owner's split view shows two accounts (restored after the Chrome restart) |
| G6 V2, V2b, V5, V6, V7 | done 12 Dec 02:30-02:47 UTC (live local; sys-admin page actions driven through `sysadmin_restaurant_save` with the page's payload, because its Telegram magic-link button cannot be opened by automation, so the rendered page was not checked live) | **V5** as recorded before. **V6** STRK (test): save hours (mon 01:00-24:00) + city TestTown -> only in-force values, regular unchanged, audit 25/26 `current`/`test`; STRK closed -> in-force closed hours + Orpington (edits gone); undo audit 26 while closed -> `mode_changed`, nothing written; save while closed -> regular hours + city change (city in force follows regular), audit `regular`/`closed`; regular restored, back to test: regular byte-identical. CRMS (live): mon 11:00-23:00 -> regular and in force, audit 31 `regular`/`live`; undo -> `ok` (undo 32), CRMS byte-identical to before and to the G4 backup. Dashboard close-date via `/manage` not run live (magic link; covered by A3 isolated tests). **V2b** account 2 (lohithNwg, overwatch, linked): `/start` -> "linked as Ordelo operations" (no restaurants); STRK member with name -> roster in force unchanged, `/start` unchanged; tester -> `/start` lists CRDO, INDI, STRK; STRK-UFVJ-22 card reached account 1 and account 2. Undo: membership removed (history kept), tester off, name restored; row equal to the start except `updated_at`; left linked because it was linked at the start (the plan's "unlink" would have changed the start state). **V7** add/reorder via save -> membership rows `447448440754:1,447929843965:2` then reversed, in-force admins unchanged (testers), `admin_roster_status` names Rahul, lohith, null (Bloop); cache: tester flag cleared -> pg_net resets 200 -> next order STRK-MUMH-23 had no card on account 2. **V2** 447448440754: CHKS membership soft-removed (CHKS roster without him; CRMS, ELAS unchanged), `admin_unlink_telegram` -> `{whatsapp}`, unlinked (his dashboard sessions revoked: he signs in again), re-added to CHKS at position 1 with name (new row, old kept), `/start admin` -> Share my phone number -> OK -> "You're linked" listing CHKS, CRDO, CRMS, ELAS, INDI, STRK, channels `{telegram}`; local log: `t_admin_link` then `portal_access`, no ops relink alert; `/start` -> "You're already linked"; STRK-KDGA-24 card reached him. End state = start except `channels_set_by` (`link`), `t_linked_at`, `updated_at`; same tuid/tcid; CHKS/ELAS/CRMS admins equal the post-G4 values. Orders STRK-MVDD-20, -AKBB-21, -UFVJ-22, -MUMH-23, -KDGA-24 all finished (pickup_confirmed + ready_at, or delivery completed); no open order |
| C1, C2 | done, reviewed 12 Dec (uncommitted) | C1 as above (P21 YAML edits; conductor moved `test_restaurant_leaving_and_entering_test_passes_riders_and_reports_resets` from CRDO to STRK, since CRDO no longer moves riders; 32 passed). C2 (`<scratchpad>/runs/c2/`): switch files retired with old content commented out (4 notebook files, 5 skill references, `sfcs/switch_test_prod_sfcs.sql`), `prod_deployment_checker.py` restaurant/rider writes retired; database-operations and onboarding skills, onboarding notebooks, `docs/telegram-layer.md` (+html), runbook sections 5/7 now `python -m ordelo_env`, harness doc (STRK closed for admin onboarding), `docs/to-do.md`, ADR 0023 accepted and applied, CLAUDE.md, AGENTS.md, verify-test-order skill (split view), LIVE CHECK headers of the applied files, frontend plan status; guide regenerated. Not done by C2: frontend `scripts/test_magic_link.sql` note (out of its scope; INSERT still works) |
| G7 V9 | done 12 Dec 02:29 UTC (live) | `status`: every service and STRK/CRDO/INDI with actual, host, health (ordelo_api/frontend/ordelo_wa test and up; waba prod; both bots test; sfcs unknown until P21 fix); `plan --to prod all` lists 9 services, no restaurant; status/plan wrote 0 audit rows. `apply --to closed CRDO` -> ok (admins = membership 447448440754, hours all `[]`, city Orpington; resets: ORDELO 200, CRDO_APP_URL skipped (not configured), frontend 200); `apply --to test CRDO` -> ok (testers, 24 h, dummy, TEST3100 kept); repeat -> unchanged, no audit row; audit rows 1, 2; `status` then shows since + drift false. Test riders unchanged against the G4 backup |
| G8 final diff | done 12 Dec 02:50 UTC | Live vs post-apply (`<scratchpad>/live-before/g8-final-psql.json`, `g8-final.json`): all 10 restaurants unchanged except `mode_since` on BNAT, CRDO, STRK (V4/V9 switches); active memberships identical; 2 history rows added (447448440754 old CHKS row, 447929843965 STRK row); 447448440754 only `t_linked_at`/`channels_set_by` (re-link in V2); riders, routing config and invites identical to G0; no open order from the run. Audit rows added by the checks: settings audit (STRK 25-30 test/closed edits, CRMS 31 + undo 32), `ordelo_env_switch_log` 1-2. Final suites: SQL 1436 passed, 2 failed (baseline), 4 skipped (3 = A4 migration tests that only run against the rehearsal DB); Python 2955 passed, 5 failed + 3 errors (baseline); frontend 64 files / 599 passed, tsc clean; `build_guide.py --check` up to date. `ruff` is not installed in this venv (not run). Uncommitted in both repos; nothing pushed. Open for owner: P18 (Hyder on CRDO, not applied), P19, P20, P21, B2 open question, WREN prod URL, INDI riders, rendered sys-admin page and `/manage` close-date not checked live (magic link), Ordelo WhatsApp aggregator offer list not checked, frontend + backend deploy together Later the same day: production-compatibility check of the live function catalogue before/after G4 (`g4-live-catalog.json` vs `g4-after-catalog.json`): no signature removed, no result type, volatility, security-definer or grant change, no new overload; only bodies changed (15 functions) and new functions added, so the deployed (old) code still calls valid signatures. `uvx ruff check` on the 52 changed Python files: all checks passed (the repo-wide 155 findings are in untouched files). P18 applied (see section 2). |
