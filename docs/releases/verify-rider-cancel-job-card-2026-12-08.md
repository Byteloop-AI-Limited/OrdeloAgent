# Verify: Telegram rider "Cancel job" on the job card (2026-12-08)

Plan: [telegram-rider-cancel-job-card-plan.md](https://github.com/Byteloop-AI-Limited/OrdeloAgent/blob/761bdf3001b27460ed41568aa665fb34a8109825/plans/telegram-rider-cancel-job-card-plan.md) (slice S7). Code: branch `feature/tg-rider-cancel-job-card`, copied
uncommitted into the running checkout `/Users/basavaraj/bloop/OrdeloAgent` (uvicorn on 3100 reloaded at 20:01:33).
Not deployed: this is a local rehearsal on the shared production database.

## Database (live)

- Applied 2026-12-08 ~20:00 UTC, each file in one transaction with `lock_timeout = 3s`:
  `dispatch/dispatch_cancel_before_pickup.sql`, then `dispatch/rider_cancel_reason.sql`.
- The `RIDER_CANCEL_REASONS` seed row was not inserted. `rider_cancel_reasons()` returns the five default reasons.
- `rider_cancel_reasons` and `rider_cancel_reason_set` are executable only by `postgres` and `service_role`.
- `dispatch_cancel_before_pickup` keeps its PUBLIC grant (R12, `docs/to-do.md`).
- `drift_check.py` ran against a local `supabase/postgres:17.6.1.136` container. That image has pgvector and PostGIS,
  which the Homebrew Postgres lacks.
  - The cancel and reason functions show no drift.
  - The 89 reported differences are all outside this change:
    - most are PG17 `MAINTAIN` (`m`) ACL noise on tables and views;
    - plus 5 cron-schedule entries and 1 trigger that already differed from live.

## Routing (preflight)

- `ORDELO_APP_URL` and both Telegram webhooks pointed at `rider-agent-test.ordelo.app`, so the local code handled every tap.
- `ENABLE_SIMULATE_PAYMENT` was `true`.
- The rider was lohithNwg (Telegram account 2), with overwatch rider Rahul also on shift.

## Scenarios (live local)

| # | Order | Steps | Screen | Log / row |
|---|---|---|---|---|
| A | STRK-PCRB-36 | Accept, then 🚫 Cancel job, then No, keep it | The card swaps to "Cancel this job? It will go to other riders." with Yes / No. No restores Pickup / Dropoff / Contact / 🚫 Cancel job and sends no extra message. | `run_rider_agent_w_custom_msg ... [cancel tap` and `[cancel req`; dispatch 1535 stays `assigned` |
| B | STRK-PCRB-36 | 🚫 Cancel job, then Yes, cancel job | "Job cancelled, it has gone to other riders."; the card reads "You cancelled this job" with 5 reason buttons | `rpc/dispatch_cancel_before_pickup` 200, then `Rider thread ORDELO-dispatch-1535 closed=True`. Dispatch 1535 is `declined`, the summary is back to `unassigned` (20:05:12), new dispatch 1537 goes to the other rider (20:05:25), and `thread.is_active=false` |
| B2 | STRK-PCRB-36 | Tap "Too far / wrong area" | The card reads "You cancelled · Too far / wrong area" | `cancel reason far for 1535 ... recorded`; `reason_for_decline='Too far / wrong area'`; overwatch WhatsApp sends 200 (graph API) |
| C | STRK-ZMTC-37 | Accept, then "Picked up, restaurant code 57" | The card shows "Picked up 8:09 PM", only Dropoff / Contact, and no Cancel | dispatch 1539 `pickedup` |
| D | STRK-ZMTC-37 | "Delivered, customer code 60" | The card shows "Delivered 8:09 PM" with no buttons | dispatch 1539 `completed` |

## End state

- **STRK-PCRB-36:** no other rider accepted, so the order timed out (`timedout`) under STRK's delivery timeout.
- **STRK-ZMTC-37:** completed.
- **Payment capture:** a 500 for both orders, which is expected with simulated payment.
- **Errors:** no other ERROR lines or tracebacks.
- **Watcher:** stopped.
- **Not exercised live:**
  - the WhatsApp reason list and Decline re-tap (covered by offline tests only);
  - a typed "cancel";
  - a stale card after a later cancel;
  - the pickup/cancel race (covered by isolated-database tests).
