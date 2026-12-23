-- =============================================================================================
-- ordelo_datamodels/platform/job_env_watch.sql
-- Every 5 minutes: wake the environment watch on the control host when something is on test or an outage is open.
-- =============================================================================================
-- LIVE CHECK    not applied yet (environment portal phase 4). The function is applied first; the pg_cron job is NOT scheduled
--               by applying this file: see OPERATOR STEP at the end. The owner schedules it last.
-- OBJECTS       fn     job_env_watch() -> boolean
--                   POST {ORDELO_CONTROL_URL}/env-hooks/watch when due; true when the POST was queued.
-- REQUIRES      platform/ordelo_env_switch_log.sql (ordelo_env_on_test), platform/ordelo_env_watch.sql (ordelo_env_watch_state),
--               core/ordelo_config.sql (ORDELO_CONTROL_URL), extension pg_net (net.http_post).
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent. No BEGIN/COMMIT. Safe to apply before the backend has the route:
--               nothing runs until the schedule is created, and a 404 from the route changes no state (the next run tries again).
-- SIDE EFFECTS  At most one pg_net POST per run, none when nothing is due. Writes nothing.
-- HOW IT FITS   pg_cron every 5 minutes -> job_env_watch() -> due when ordelo_env_on_test() lists a service, or app_url_moved
--                 is true, or an outage is open (ordelo_env_watch_state: failed_checks > 0 or alerted_at set) ->
--                 POST {ORDELO_CONTROL_URL}/env-hooks/watch -> the backend checks the test hosts and calls env_watch_claim.
--               A restaurant in test mode alone is not due: it needs no test host.
--               The POST goes to the control host (the prod backend, fixed), not to ORDELO_APP_URL, so a stack left on test
--               cannot send the watch to the laptop (ADR 0027). app_hook_post is not used for that reason.
-- LIFECYCLE     none: this job keeps no state; the state is in ordelo_env_watch_state.
-- CALLED BY     job_env_watch:
--                 cron      'job_env_watch' */5 * * * * (not scheduled until the operator step below is run)
-- PYTHON MODEL  watomation/routers/env_hooks.py: POST /env-hooks/watch; channels/telegram/env_alerts.py
-- SECURITY      SECURITY DEFINER with a pinned search_path; PUBLIC, anon and authenticated revoked; EXECUTE for service_role only.
--               The POST carries no secret: the route is open, and the claim in SQL bounds what a forged call can do.
-- TESTS         tests/sql/test_ordelo_env_watch_sql.py
-- GOTCHAS       No ORDELO_CONTROL_URL: a WARNING is raised on every run and nothing is posted.
--               pg_net posts after the transaction commits and gives no answer here, so the function returns true for "queued",
--                 not "accepted". A lost or refused POST changes no state; the next run, 5 minutes later, tries again.
--               The local test server has no pg_cron and no pg_net: tests/sql/conftest.py stands in for both.
-- SEE ALSO      platform/ordelo_env_watch.sql, platform/ordelo_env_switch_log.sql, docs/adr/0027-environment-control-runs-on-a-fixed-control-host.md,
--               docs/adr/0019-scheduled-work-is-owned-by-pg-cron.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function job_env_watch() -> boolean
--   Due when ordelo_env_on_test() lists at least one service, or its app_url_moved is true, or an outage is open
--   (ordelo_env_watch_state has failed_checks > 0 or alerted_at set). Restaurants in test mode alone are not due.
--   Due: POST {"event_type": "env_watch"} to ORDELO_CONTROL_URL + '/env-hooks/watch' with net.http_post; true.
--   Not due: no call; false. No control URL: RAISE WARNING, no call; false. A failed queueing is a WARNING and false.
--   Data: reads ordelo_config, ordelo_env_switch_log (through ordelo_env_on_test), restaurant_master, ordelo_env_watch_state.
--   HTTP: POST {ORDELO_CONTROL_URL}/env-hooks/watch.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.job_env_watch ()
    RETURNS boolean
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_base text;
    v_on jsonb;
    v_due boolean;
BEGIN
    SELECT
        nullif(rtrim(btrim(config_value), '/'), '') INTO v_base
    FROM
        public.ordelo_config
    WHERE
        config_key = 'ORDELO_CONTROL_URL';
    IF v_base IS NULL THEN
        RAISE WARNING 'job_env_watch: ORDELO_CONTROL_URL is not set; the environment watch does nothing';
        RETURN FALSE;
    END IF;
    v_on := public.ordelo_env_on_test ();
    v_due := jsonb_array_length(v_on -> 'services') > 0
        OR coalesce((v_on ->> 'app_url_moved')::boolean, FALSE)
        OR EXISTS (
            SELECT
                1
            FROM
                public.ordelo_env_watch_state
            WHERE
                failed_checks > 0
                OR alerted_at IS NOT NULL);
    IF NOT v_due THEN
        RETURN FALSE;
    END IF;
    PERFORM
        net.http_post (url := v_base || '/env-hooks/watch', body := jsonb_build_object('event_type', 'env_watch'), headers := jsonb_build_object('Content-Type', 'application/json'));
    RETURN TRUE;
EXCEPTION
    WHEN OTHERS THEN
        RAISE WARNING 'job_env_watch: could not queue the POST: %', SQLERRM;
        RETURN FALSE;
END;
$$;

REVOKE ALL ON FUNCTION public.job_env_watch () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.job_env_watch () TO service_role;

COMMENT ON FUNCTION public.job_env_watch () IS 'Every 5 minutes: POST ORDELO_CONTROL_URL/env-hooks/watch only when a service is on test, ORDELO_APP_URL moved, or an outage is open.';

-- ---------------------------------------------------------------------------------------------
-- OPERATOR STEP (separate from applying this file; the owner runs it LAST, after the backend route is deployed and checked)
--   Everything above is safe to apply early. The schedule is commented out on purpose. To start the watch run:
--
--     -- pg_cron job 'job_env_watch': runs every 5 minutes, active on live.
--     SELECT cron.schedule('job_env_watch', '*/5 * * * *', 'SELECT public.job_env_watch()');
--
--   After scheduling, remove the comment marks from the two lines above (keep the annotation line exactly as written) so that
--   the file matches live, and run python scripts/datamodels/drift_check.py.
--   Inspect:    SELECT jobid, jobname, schedule, active FROM cron.job WHERE jobname = 'job_env_watch';
--               SELECT status, start_time, return_message FROM cron.job_run_details
--                 WHERE jobid = (SELECT jobid FROM cron.job WHERE jobname = 'job_env_watch') ORDER BY start_time DESC LIMIT 10;
--   State:      SELECT * FROM public.ordelo_env_watch_state;
--   Stop:       SELECT cron.unschedule('job_env_watch');
--   Drop all:   SELECT cron.unschedule('job_env_watch');   -- only if scheduled
--               DROP FUNCTION IF EXISTS public.job_env_watch ();
--               (then the objects of platform/ordelo_env_watch.sql, see the end of that file)
-- ---------------------------------------------------------------------------------------------
