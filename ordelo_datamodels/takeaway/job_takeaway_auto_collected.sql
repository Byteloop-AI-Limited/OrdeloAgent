-- =============================================================================================
-- ordelo_datamodels/takeaway/job_takeaway_auto_collected.sql
-- Every 5 minutes: mark web takeaways that are still ready 2 hours after ready_at as collected (channel 'auto').
-- =============================================================================================
-- LIVE CHECK    NEW 2026-12-08 (plans/ordelo-wa-conversation/agent-run-order-events.md P5, owner decision Q16): not applied live yet.
--               Apply restaurant_admin/restaurant_ready_adjust_notices.sql (restaurant_order_collected) first.
-- OBJECTS       fn     job_takeaway_auto_collected() -> integer
--                   Mark web takeaways still ready 2 h after ready_at as collected through restaurant_order_collected(..., 'auto'); returns how many.
--               cron   job_takeaway_auto_collected (*/5 * * * *) -> SELECT public.job_takeaway_auto_collected()
-- REQUIRES      takeaway/takeaway_summary.sql
--               restaurant_admin/restaurant_ready_adjust_notices.sql (restaurant_order_collected)
--               notifications/order_customer_event.sql
--               restaurant-agents: food_order (origin_channel)
--               pg_cron
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE OR REPLACE / cron.schedule() updates a job of the same name.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  Applying registers the cron job. Each run may complete takeaway orders (status 'completed') and record their
--               'collected' customer event. It makes no HTTP call (ADR 0019: SQL-only work stays in SQL).
-- HOW IT FITS   Collection completion (P5): the kitchen taps Collected on the Telegram receipt or WhatsApp (restaurant_order_collected).
--                 When nobody taps, this job is the fallback: a WEB takeaway (food_order.origin_channel = 'web') whose status is
--                 still 'pickup_confirmed' 2 hours after ready_at is completed with channel 'auto' and no admin.
--                 The order progress change signal (notifications/order_progress.sql) then gives the chat its terminal update,
--                 and job_t_receipt_refresh() redraws the Telegram receipts (status key ready@ -> done).
--                 WhatsApp-origin takeaways are left alone (no web page or chat follows them).
-- LIFECYCLE     takeaway_summary.status: pickup_confirmed (ready_at set, >= 2 h ago) -> completed
-- CALLED BY     job_takeaway_auto_collected:
--                 cron      'job_takeaway_auto_collected' */5 * * * *
-- PYTHON MODEL  none
-- SECURITY      Revoked from PUBLIC/anon/authenticated: only pg_cron (postgres) and the service key can run it.
--               Concurrency: candidate rows are locked FOR UPDATE SKIP LOCKED; restaurant_order_collected's conditional UPDATE
--                 decides each order, so a kitchen tap racing the job is told 'already_collected' (or wins).
-- TESTS         tests/sql/test_takeaway_collected_sql.py
-- GOTCHAS       The 2-hour delay and the 200-order batch are constants in the function (no ordelo_config key).
-- SEE ALSO      restaurant_admin/restaurant_ready_adjust_notices.sql
--               takeaway/takeaway_summary.sql
--               docs/adr/0019-scheduled-work-is-owned-by-pg-cron.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function job_takeaway_auto_collected() -> integer
--   Mark web takeaways still ready 2 h after ready_at as collected through restaurant_order_collected(..., 'auto'); returns how many.
--   Data: reads food_order, takeaway_summary; calls restaurant_order_collected().
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.job_takeaway_auto_collected ()
    RETURNS integer
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    v_order text;
    v_done integer := 0;
BEGIN
    FOR v_order IN
    SELECT
        t.order_number
    FROM
        public.takeaway_summary t
        JOIN public.food_order f ON f.order_number = t.order_number
    WHERE
        f.origin_channel = 'web'
        AND t.status = 'pickup_confirmed'
        AND t.ready_at IS NOT NULL
        AND t.ready_at <= now() - interval '2 hours'
    ORDER BY
        t.ready_at
    LIMIT 200
    FOR UPDATE
        OF t SKIP LOCKED LOOP
            IF (public.restaurant_order_collected (v_order, NULL, 'auto') ->> 'result') = 'ok' THEN
                v_done := v_done + 1;
            END IF;
        END LOOP;
    RETURN v_done;
END
$$;

REVOKE ALL ON FUNCTION public.job_takeaway_auto_collected () FROM PUBLIC, anon, authenticated;

-- pg_cron job 'job_takeaway_auto_collected': every 5 minutes (new; not on live yet).
-- cron.schedule() with an existing job name updates that job in place, so re-running is safe.
SELECT
    cron.schedule ('job_takeaway_auto_collected', '*/5 * * * *', 'SELECT public.job_takeaway_auto_collected()');

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them. Applied to live with this file.
-- ---------------------------------------------------------------------------------------------
COMMENT ON FUNCTION public.job_takeaway_auto_collected () IS 'Every 5 minutes: mark web takeaways still ready 2 h after ready_at as collected (channel ''auto''); returns how many.';

-- =============================================================================================
-- EXAMPLES AND OPERATOR SQL (commented out: applying this file never runs them; copy what you need)
-- =============================================================================================

-- 1. What the next run would complete.
-- SELECT t.order_number, t.ready_at
-- FROM public.takeaway_summary t JOIN public.food_order f ON f.order_number = t.order_number
-- WHERE f.origin_channel = 'web' AND t.status = 'pickup_confirmed' AND t.ready_at <= now() - interval '2 hours';

-- 2. Run it once by hand.
-- SELECT public.job_takeaway_auto_collected();

-- 3. Pause / inspect the job.
-- SELECT cron.unschedule('job_takeaway_auto_collected');
-- SELECT * FROM cron.job_run_details d JOIN cron.job j USING (jobid)
-- WHERE j.jobname = 'job_takeaway_auto_collected' ORDER BY d.start_time DESC LIMIT 20;
