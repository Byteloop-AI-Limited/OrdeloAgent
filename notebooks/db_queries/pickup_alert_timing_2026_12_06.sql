-- Owner-approved pickup reminder timings, 6 December 2026.
-- New awaiting-pickup buckets only; existing ledger rows keep their schedule.
-- After-pickup and picked-up/undelivered offsets are unchanged.
-- Run as the existing cron job owner; abort on unexpected values or job state.
-- Applied and read back live on 2026-12-06: jobid 61, owner postgres, active.
-- No pending awaiting-pickup checkpoints on active deliveries before application.
-- Isolated checks: seed defaults, rollout, idempotence and unexpected-config guard passed.
-- Full isolated SQL suite: 746 passed, 1 skipped; two previously documented failures:
-- test_restaurant_notices_script_sql.py::test_stage0_wipes_only_strk_test_rows_in_every_table
-- test_restaurant_notices_script_sql.py::test_stage0_copies_the_linked_chat_to_strk_only_once
-- Live configuration/cadence verification only; notification delivery was not exercised.
BEGIN;

DO $$
DECLARE
    v_value text;
    v_job record;
BEGIN
    SELECT config_value INTO STRICT v_value FROM public.ordelo_config
    WHERE config_key = 'ORDELO_APP_RIDER_PICKUP_ALERT_INTERVALS' FOR UPDATE;
    IF v_value IS DISTINCT FROM '-15,-5,2,5,7' AND v_value IS DISTINCT FROM '-7,-2,2,5,7' THEN
        RAISE EXCEPTION 'Unexpected rider pickup alert config: %', v_value;
    END IF;
    SELECT config_value INTO STRICT v_value FROM public.ordelo_config
    WHERE config_key = 'rider_alert_to_rest_admins_pickup_intervals' FOR UPDATE;
    IF v_value IS DISTINCT FROM '-10,2,7' AND v_value IS DISTINCT FROM '-10,-5,-2,2,7' THEN
        RAISE EXCEPTION 'Unexpected restaurant pickup alert config: %', v_value;
    END IF;
    SELECT jobid, schedule, command, active INTO STRICT v_job FROM cron.job
    WHERE jobname = 'job_rider_pickup_alert';
    IF v_job.schedule NOT IN ('*/5 * * * *', '* * * * *')
       OR v_job.command IS DISTINCT FROM 'select job_rider_pickup_alerts();'
       OR v_job.active IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Unexpected pickup alert cron state';
    END IF;

    UPDATE public.ordelo_config SET config_value = '-7,-2,2,5,7'
    WHERE config_key = 'ORDELO_APP_RIDER_PICKUP_ALERT_INTERVALS';
    UPDATE public.ordelo_config SET config_value = '-10,-5,-2,2,7'
    WHERE config_key = 'rider_alert_to_rest_admins_pickup_intervals';
    PERFORM cron.alter_job(v_job.jobid, schedule := '* * * * *');
END;
$$;

SELECT config_key, config_value FROM public.ordelo_config
WHERE config_key IN ('ORDELO_APP_RIDER_PICKUP_ALERT_INTERVALS',
                     'rider_alert_to_rest_admins_pickup_intervals');
SELECT jobid, jobname, schedule, command, username, active FROM cron.job
WHERE jobname = 'job_rider_pickup_alert';
COMMIT;

-- Rollback of config/cadence only (does not rewrite existing ledger rows):
-- BEGIN;
-- UPDATE public.ordelo_config SET config_value = '-15,-5,2,5,7'
-- WHERE config_key = 'ORDELO_APP_RIDER_PICKUP_ALERT_INTERVALS';
-- UPDATE public.ordelo_config SET config_value = '-10,2,7'
-- WHERE config_key = 'rider_alert_to_rest_admins_pickup_intervals';
-- SELECT cron.alter_job(jobid, schedule := '*/5 * * * *') FROM cron.job
-- WHERE jobname = 'job_rider_pickup_alert';
-- COMMIT;
