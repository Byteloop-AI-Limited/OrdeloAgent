"""
Thin hook woken by pg_cron for the environment watch (ADR 0019: Postgres owns the schedule; ADR 0027: it runs on the fixed
control host, the prod backend, so a stack left on test cannot send it to the laptop).
    . Answers 200 at once and runs one check in BackgroundTasks. The body is ignored.
    . Open to anyone by design, like the other pg_cron hooks: the claim in SQL (gap, repeat interval, one claim at a time)
      bounds what a forged call can do. So a call must be cheap: at most one check runs per process and none within 2 minutes of the
      last start; any other call returns 200 and does nothing.
    . Safe before the SQL is applied or the job is scheduled: the route still answers 200 and the check logs one line.
  Routes:
    . POST /env-hooks/watch -> channels/telegram/env_alerts.watch()
  Functions:
    . env_watch

Database objects (definitions under ordelo_datamodels/; overview: ordelo_datamodels/ordelo-database-guide.md):
Called by database (SQL triggers / pg_cron jobs POST to these routes):
  . env_watch(): job_env_watch() in ordelo_datamodels/platform/job_env_watch.sql via pg_cron 'job_env_watch' (*/5 * * * *, POSTs only when something is on test or an outage is open)
(end of database objects)
"""

from fastapi import APIRouter, BackgroundTasks

from channels.telegram import env_alerts

router = APIRouter(tags=["env-hooks"])


@router.post("/env-hooks/watch", include_in_schema=False)
async def env_watch(background_tasks: BackgroundTasks):
    """
    Called by database:
      . job_env_watch() in ordelo_datamodels/platform/job_env_watch.sql via pg_cron 'job_env_watch' (*/5 * * * *)
    """
    if not env_alerts.busy():
        background_tasks.add_task(env_alerts.watch)
    return {"status": "accepted"}
