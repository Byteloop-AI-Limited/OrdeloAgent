---
status: accepted
---

# ADR 0027: Environment control runs on a fixed control host

Overwatch will switch service routing and restaurant mode from the System dashboard. The dashboard normally calls the backend named by `ordelo_config.ORDELO_APP_URL`, but that is one of the addresses being switched. With the stack on test, the way back to prod would run on the developer's laptop, and would disappear with it. So switching, and the scheduled check that something was left on test, run on a **control host**: the prod backend, named by `ORDELO_CONTROL_URL`, which no switch can change.

This amends two earlier decisions:

- **ADR 0019** posts scheduled work to `ORDELO_APP_URL`. The environment watch alone posts to the control host. Every other job is unchanged.
- **ADR 0017** issues dashboard links only on request, and sign-in works only on the currently configured dashboard origin. The outage alert carries an unrequested, personal, single-use, 30-minute System dashboard link, and the prod dashboard origin (`ORDELO_CONTROL_PORTAL_URL`) accepts System dashboard sign-in even while the frontend is on test. Rider and restaurant sign-in are unchanged, and access is still checked per request.

## Considered options

- **A separate HTML page on the backend.** It would need its own sign-in and would repeat the hours, admin and undo controls the System dashboard already has.
- **Follow `ORDELO_APP_URL`.** No new setting, but the return to prod fails exactly when it is needed.
- **Switch from the frontend directly.** It would put the Meta and Telegram credentials in a second place.

## Consequences

- Changes to the switching code take effect in the portal only after a prod deploy, even while testing locally. An environment variable overrides the control host for local work on that code.
- If the prod backend is down, neither the portal nor the watch can act. The `ordelo_env` CLI remains the way in.

See [the implementation plan](../../plans/2026-12-23-environment-portal.md).
