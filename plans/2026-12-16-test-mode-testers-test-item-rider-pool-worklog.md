# Test mode v2 work log

## 2026-12-16 — preflight, partial

Removed INDI from `config/environments.yaml` and adjusted the status test's expected restaurant set. `pytest tests/ordelo_env -q -p no:cacheprovider`: 32 passed (no database configured). The initial run failed the old INDI expectation (31 passed, 1 failed); it passed after the test update.

Read-only early inspection of plan §3.11: aggregator search delegates to the frontend `/api/menu?view=available`, which uses strict hidden-menu filtering. The BNAT/ELAS `enquiry_menu` instances are static enquiry options rather than menu table readers. Further investigation of indirect menu readers is still needed before rollout.

Steps 5.1–5.5 are not complete; no SQL implementation, isolated database suite, full gate, or production actions were performed.

## 2026-12-16 — step 5.1 in progress

Started the 3-argument mode RPC, shared rider validation and move logic, YAML and Python plumbing, and config-only shared rider setup. This is incomplete and unverified; do not apply or deploy. Targeted Python tests: 23 passed, 16 failed, because existing tests and fakes still use the removed riders argument. No isolated database tests run yet.

## 2026-12-16 — step 5.1 complete

Implemented the three-argument mode RPC, per-transition shared-pool validation and movement, config-only activation script, Python/YAML contract and fakes. Added isolated-database coverage for both transitions with another restaurant in test, Salisbury exit, malformed/missing/empty/unknown pools, missing regular city, the removed overload and activation without movement. A standard inactive test rider is restored in the isolated DB fixture for unrelated mode tests; stale YAML rider entries are rejected.

- `pytest tests/ordelo tests/ordelo_env tests/sql/test_restaurant_mode_sql.py -q -p no:cacheprovider`: **480 passed** (SQL against isolated localhost:5544).
- Full isolated DB `pytest tests/sql -q -p no:cacheprovider`: **1670 passed, 3 failed, 4 skipped**. The three failures match `phaseA_baseline.txt`: `test_restaurant_notices_script_sql.py::test_stage0_wipes_only_strk_test_rows_in_every_table`, `test_stage0_copies_the_linked_chat_to_strk_only_once`, and `test_rider_onboarding_sql.py::test_marker_order_offers_go_only_to_eligible_dummy_riders`.
- `uvx ruff check . --output-format concise`: **156 pre-existing errors**, output identical to `ruff_baseline.txt`.
- Steps 5.2 onward are not implemented; do not apply or deploy.

## 2026-12-16 — step 5.2 blocked: live test-harness compatibility decision

Implemented canonical TEST3100 item function, mode upsert, one-off normalisation script, menu notes and tests (uncommitted, not approved for deployment). Investigation proved the existing `order_intake_block` checks only `menu_item_hidden`, not `menu_hidden_keys`: the requested live TEST3100 P0C02 test initially failed. Switching the guard to `menu_hidden_keys` makes the new acceptance test pass, but breaks the existing `ordelo_datamodels/test_support/test_restaurant_notices.sql` live-order harness: it deliberately creates STRK TEST3100 orders while STRK is live. The plan does not decide whether this harness should require test mode (blocking real orders), receive a narrowly authorised exemption (conflicting with the unconditional live refusal), or be replaced. It also omits the changed guard from the Phase B rollout. Owner/conductor decision required; do not deploy this partial change.

- Isolated database: `pytest tests/sql/test_restaurant_mode_sql.py tests/sql/test_order_intake_guard_sql.py -q -p no:cacheprovider` **78 passed**.
- Full isolated database `pytest tests/sql -q -p no:cacheprovider`: **1666 passed, 11 failed, 4 skipped**; eight new failures in `test_restaurant_notices_script_sql.py` are the harness incompatibility, plus the three pre-existing baseline failures.
- `uvx ruff check . --output-format concise`: 156 findings, identical to ruff baseline. Generated database guide with `python scripts/datamodels/build_guide.py` after SQL header changes.

## 2026-12-16 — step 5.2 complete after owner Q6

Owner decided that live restaurants continue accepting TEST3100 baskets as test-payment orders; the menu hides the item, but the intake guard is unchanged. Reverted `ordelo_datamodels/ordering/order_intake_guard.sql` and replaced the refusal test with a live-acceptance regression test. The canonical TEST3100 function, shape-aware mode upsert, one-off five-menu normalisation script, menu notes, and isolated tests remain. The earlier 3.11 inspection was accepted by the owner: aggregator search goes through frontend menu filtering; BNAT/ELAS enquiry menus are static options.

- Isolated database: `pytest tests/sql/test_restaurant_mode_sql.py tests/sql/test_order_intake_guard_sql.py -q -p no:cacheprovider`: **78 passed**.
- Full isolated database: `pytest tests/sql -q -p no:cacheprovider`: **1674 passed, 3 failed, 4 skipped**; the only failures are the three previously recorded baseline failures (two stage-0 notices tests and the rider-onboarding dummy-rider test). The eight additional notices-harness failures are gone.
- `python scripts/datamodels/build_guide.py`: completed. `pytest tests/test_datamodels_standard.py -q -p no:cacheprovider`: **412 passed, 1 skipped**.
- `uvx ruff check . --output-format concise`: **156 findings**, identical to `ruff_baseline.txt`.
- Steps 5.3–5.5 remain; nothing has been applied to a non-local database.

## 2026-12-16 — step 5.3 complete

Added `restaurant_tester_membership` and its service-only add/remove/list RPCs; projected test admins by restaurant; added `no_testers` and `last_tester` checks, per-restaurant `is_tester` in both retained API outputs, retired the global setter and trigger, and converted `admin_roster_status` to deferred PL/pgSQL. Added seed, reproject and dependency-checked drop scripts; updated wrappers, operator CLI, fakes and affected SQL/Python tests. Fresh isolated fixture applies `admin_roster.sql` → `tester_membership.sql` → `admin_membership.sql` → `restaurant_mode.sql`.

Migration test decision: retired `tests/sql/test_restaurant_mode_migration_sql.py`; it replays historical migration against the current owner files and global `is_tester` column, so it is no longer a valid test of the new schema. The historical migration itself remains untouched. The new SQL tests exercise seed, reproject and drop scripts and verify that a view dependency blocks the drop.

- Isolated database plus Python: `pytest tests/sql tests/ordelo tests/scripts -q -p no:cacheprovider`: **2132 passed, 3 failed, 1 skipped**; only the three previously documented baseline failures remain.
- Targeted new/changed SQL and Python tests: **136 passed**, isolated database on localhost:5544.
- `python scripts/datamodels/build_guide.py` completed; standard tests: **415 passed, 1 skipped**.
- `uvx ruff check . --output-format concise`: **156 baseline findings**, unchanged. SQL formatter check was unavailable (`pg_format not found`).
- No production access, apply, commit or push. Documentation rollout and full Phase A remain steps 5.4–5.5.

## 2026-12-16 — step 5.4 complete

Updated restaurant mode, test-order and Telegram Markdown/HTML guides, the interactive mode simulator, local-testing runbook, database operations/update/onboarding/verification skills and RPC reference, CONTEXT, to-do, and ADR 0023/0024. Documented pending rollout rather than claiming production changes; recorded per-restaurant testers, every-entry/exit shared rider movement, £50 upsert and Q6 live-basket acceptance. Updated `ordelo_config.sql` and `order_has_test_item.sql` documentation headers and regenerated the database guide. The historical STRK menu memory is intentionally deferred until Phase B, as specified.

- `python scripts/datamodels/build_guide.py`: completed.
- `pytest tests/test_datamodels_standard.py -q -p no:cacheprovider`: **415 passed, 1 skipped** (one pre-existing SyntaxWarning).
- Node parsed inline JavaScript in `docs/restaurant-mode-playground.html` and `docs/telegram-layer.html`: **2 files passed syntax check**; no browser/live verification performed.
- `uvx ruff check . --output-format concise`: **156 baseline findings**, unchanged. No non-local database connection or production change.

## 2026-12-16 — step 5.5 Phase A complete

Full offline and isolated gate run on localhost:5544; exact `FAILED`/`ERROR` names match `phaseA_baseline.txt` (no new failures). All new/changed tests passed.

- `pytest tests/sql -q -p no:cacheprovider`: **1680 passed, 3 failed, 1 skipped** (isolated database; all three failures pre-existing).
- `pytest tests/ordelo tests/ordelo_env tests/scripts tests/utils_common/order_management tests/watomation/routers/test_delivery_hooks.py -q -p no:cacheprovider`: **685 passed**.
- `pytest -q -p no:cacheprovider`: **4819 passed, 6 failed, 2 skipped, 3 errors** (isolated database; same six failures and three errors as baseline). The historical migration test was retired in step 5.3, explaining changed skip count.
- `uvx ruff check . --output-format concise`: **156 baseline findings**, output identical to `ruff_baseline.txt`.
- `python scripts/datamodels/build_guide.py` completed; `pytest tests/test_datamodels_standard.py -q -p no:cacheprovider`: **415 passed, 1 skipped**.
- In sibling frontend, `NODE_OPTIONS=--no-experimental-webstorage npx vitest run app/sys-admin app/api/sys-admin`: **9 files, 61 tests passed**.
- No non-local database access, service rerouting, deployment, commit or push. Phase B and C remain owner-approved conductor work.

## 2026-12-16: conductor verification (Claude)

- Independent full run on a separate isolated database (`localhost:5544/ordelo_conductor`): `pytest -q` gave 4,819 passed, 6 failed, 3 errors. The failure and error names are identical to `phaseA_baseline.txt`. Ruff output is identical to `ruff_baseline.txt` (156).
- Independent review (Claude Sonnet, read-only) found no blocking issues. Nits:
  - `docs/dispatch_flow.md:103` still described overwatch-only test offers. Fixed by the conductor.
  - Historical lines in `docs/telegram-layer.md:486` and `scripts/restaurant_mode/live_apply.sql` are left as history.
  - On exit, pool riders take the vehicle from `test_riders` (default bicycle), not the vehicle they had before. This matches the owner decision.
- Baseline failure `test_rider_onboarding_sql.py::test_marker_order_offers_go_only_to_eligible_dummy_riders` came from test-state leakage: other files leave `RIDER01`/`RIDER02` in `dummy`. The assertion is now scoped to the test's own riders. Full `pytest tests/sql` gives 1,681 passed, 2 failed. The 2 remaining failures are the pre-existing `test_restaurant_notices_script_sql.py` stage-0 failures and are unrelated.
- Not done: Phase B (production apply), Phase C (live loop), commit. These wait for owner approval.
