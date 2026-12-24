# Verification: remove `webOrderingEnabled` and `{REST}_WEB_ORDERING_PAUSED` (16 Dec 2026)

Change: [plans/remove-web-ordering-gates.md](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/remove-web-ordering-gates.md). Local working trees only: OrdeloAgent
`release/15-dec` (base `ca0dc32`), restaurant-frontend `release/15-dec` (base `62588e1`), one comment line in
restaurant-agents `feature/wa-support`. Nothing committed or deployed.

## Offline

| Check | Result |
|---|---|
| OrdeloAgent `pytest --ignore=tests/sql` | 3132 passed, 3 failed, 3 errors. The same 6 fail on a clean HEAD worktree (Telegram inbox policy, rider dashboard, `get_admins`, `test_fake_dispatch_bnat`). |
| `ruff check .` | 156 findings, the same count on clean HEAD. Changed files: clean. |
| `build_guide.py` | Rebuilt; `test_committed_guide_is_current` passes. |
| Frontend `tsc --noEmit`, `npm run lint`, vitest, `npm run check:storefronts` | Pass; vitest 628/628. |
| Grep for `flag_enabled`, `WEB_ORDERING_PAUSED`, `ordering_paused`, `webOrderingEnabled` | None in code, tests or SQL files (OrdeloAgent, restaurant-frontend, restaurant-agents apps, sfcs). Remaining hits are dated notes in plans, ADR 0023 and records. |

## Isolated database (port 5544)

- `tests/sql`: 1665 passed, 3 failed. Two `test_restaurant_notices_script_sql` failures also fail on HEAD.
  `test_marker_order_offers_go_only_to_eligible_dummy_riders` is new in the owner's uncommitted work. It passes when run
  alone, so it fails only because of test order, not this change.
- CHAI template (rolled back): the placeholder admin inserts 0 rows. With a valid admin: `closed`, admin in force and as a
  member, all days closed, intake `mode_closed`. Then `03`: `ok`, `TEST3100` added, testers in force, 24 h, city `dummy`.
  Then `live` and `closed` both restore the real admin, hours and city.
- CRDO and CRMS `01`, `02`, `03`: insert `closed`, then switch to `test` (`ok`). Re-running the guarded `03` changes nothing.

## Live local (01:00 GMT, all restaurants closed)

The uvicorn worker on 3100 restarted at 00:55:33, after the last backend edit (00:55:01). The local frontend calls
`rider-agent-test.ordelo.app`, which is this local backend.

- `GET restaurant-test.ordelo.app/api/web/catalogue`: ELAS, SFCS, BNAT, CRMS, STRK, CHAI, CRDO, all `listed`.
- Read-only eligibility (collection, and delivery to BR6 6DN): every restaurant `closed`, as expected at this hour.
  `paused` does not appear.
- `restaurant-hours/strk`: `online_order_state: closed`.
- Checkout probe without a postcode: `422 needs_postcode`.

Not run: the STRK `TEST3100` storefront order with Telegram actions. STRK is live (city Orpington) and `TEST3100` is hidden
in live mode, so the run needs `ordelo_env --to test STRK` on production (owner approval). `RESTAURANT_MENU_APP_URL`
points at the production storefront. Only the closed branch of `available()` ran live; unit tests cover the accepting path.
