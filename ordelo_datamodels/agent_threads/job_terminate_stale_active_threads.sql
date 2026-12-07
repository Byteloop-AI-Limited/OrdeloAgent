-- =============================================================================================
-- ordelo_datamodels/agent_threads/job_terminate_stale_active_threads.sql
-- Every minute: per restaurant, find idle agent threads and ask restaurant-agents to terminate them.
-- =============================================================================================
-- LIVE CHECK    Base matched live 2026-10-16. ORDELO_WA peer-thread exclusion in the _new selector added 2026-12-06 (S1), not yet applied.
-- OBJECTS       fn     job_terminate_stale_active_threads_new() -> jsonb
--                   Batch idle threads per restaurant and POST them to restaurant-agents for termination; post idle ORDELO_WA
--                   threads to the peer (ORDELO_WA_APP_URL + /conversation-idle-wake); returns a jsonb report.
--               fn     job_terminate_stale_active_threads() -> boolean
--                   Old version (cron inactive): POST stale threads to OrdeloAgent /thread-hooks/terminate-stale-active-threads.
-- REQUIRES      agent_threads/ordelo_wa_idle.sql (ordelo_wa_idle_threads, for the peer branch only; a missing function is
--                 caught by that branch's own exception handler and reported in ordelo_wa_result).
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  Each run POSTs to restaurant-agents once per restaurant with stale threads, and at most once to the Ordelo
--                 WhatsApp peer when it has idle threads (the peer may then send a marketing Yes/No card or close them).
-- HOW IT FITS   Agent threads (the LangGraph conversation per WhatsApp user and agent):
--                 thread (owned by restaurant-agents) maps (recipient, agent) to a LangGraph thread_id; the checkpoint tables are
--                 written by LangGraph's AsyncPostgresSaver. OrdeloAgent reads the latest state for debugging and closes idle threads:
--                   job_close_thread()                       idle OrdeloAgent threads -> POST /delivery-hooks/close-threads
--                   job_terminate_stale_active_threads_new() idle restaurant threads  -> POST <REST>_APP_URL/thread-hooks/<rest>/terminate-stale-active-threads
--                                                            (restaurant-agents), per restaurant, every minute
--                   get_latest_state(_by_thread)()           read a thread's latest checkpoint as JSON (debug endpoints, rider agent)
--                 job_terminate_stale_active_threads_new(): for each restaurant, active threads idle longer than
--                 restaurant_master.rest_stale_active_threads_minutes (no retained checkpoint) are batched and POSTed to the
--                 restaurant's <REST>_APP_URL + /thread-hooks/<rest>/terminate-stale-active-threads; returns a jsonb report
--                 (counts, HTTP successes/failures, restaurants with no URL).
--                 Peer branch (owner decision, 7 Dec 2026): idle ORDELO_WA threads (agent_threads/ordelo_wa_idle.sql) are
--                 POSTed as {job_run_id, thread_ids} to ORDELO_WA_APP_URL + /conversation-idle-wake (restaurant-agents
--                 apps/ordelo_agg idle.IdleWake), never in a restaurant batch; own result 'ordelo_wa_result' and own
--                 exception handler; skipped when ORDELO_WA_APP_URL is empty.
-- LIFECYCLE     none
-- CALLED BY     job_terminate_stale_active_threads_new:
--                 cron      'jobTerminateStaleActiveThreadsNew' * * * * *
--               job_terminate_stale_active_threads:
--                 cron      'job_terminate_stale_active_threads' */3 * * * * (INACTIVE)
-- PYTHON MODEL  none
-- SECURITY      job_terminate_stale_active_threads_new(): executable by PUBLIC (default)
--               job_terminate_stale_active_threads(): executable by PUBLIC (default)
-- TESTS         tests/ordelo_datamodels/test_stale_thread_job_sql.py
-- GOTCHAS       Two versions are live: job_terminate_stale_active_threads() (old, OrdeloAgent /thread-hooks, cron INACTIVE) and
--                 job_terminate_stale_active_threads_new() (active). Only the new one is used.
--               The index from migrations/add_stale_thread_dispatch_index.sql was never created (docs/to-do.md).
--               ORDELO_WA peer threads are excluded explicitly (2026-12-06, S1, not yet applied to live), although the four-character
--                 restaurant_master join already drops them: the peer app is not a restaurant and owns its own expiry.
-- SEE ALSO      agent_threads/job_close_thread.sql
--               restaurant-agents thread_hooks.py
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function job_terminate_stale_active_threads_new() -> jsonb
--   Batch idle threads per restaurant and POST them to restaurant-agents for termination; returns a jsonb report.
--   Data: reads checkpoints, ordelo_config, restaurant_master, thread.
--   HTTP: POST /terminate-stale-active-threads -> restaurant-agents (per-restaurant <REST>_APP_URL); POST /thread-hooks/
-- ---------------------------------------------------------------------------------------------
/*
Direct stale-thread termination dispatcher.

The existing pg_cron schedule calls job_terminate_stale_active_threads() every
five minutes. This function now owns stale-thread selection and persisted-state
retention checks, then posts one batch directly to each restaurant service.

Routing and eligibility rules:
  * rest_ref is the uppercase prefix before the first '-' in thread.thread_id.
  * restaurant_master.rest_stale_active_threads_minutes supplies the timeout.
  * only the latest root checkpoint (checkpoint_ns = '') is inspected.
  * only JSON boolean true at channel_values.retain_thread retains a thread.
  * missing checkpoints are skipped; missing/null/malformed retain_thread values
    are treated as false.
  * thread.retain_thread is intentionally not used: LangGraph checkpoint state is
    the source of truth.

The function returns dispatch-level JSONB. Restaurant services trust the selected
batch and execute termination asynchronously, so this result does not represent
confirmed conversation closure.
*/
DROP FUNCTION IF EXISTS job_terminate_stale_active_threads_new ();

CREATE OR REPLACE FUNCTION job_terminate_stale_active_threads_new ()
    RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
DECLARE
    v_job_run_id uuid := gen_random_uuid ();
    v_started_at timestamptz := clock_timestamp();
    v_selection jsonb;
    v_restaurant_batch jsonb;
    v_restaurant_results jsonb := '[]'::jsonb;
    v_response http_response;
    v_webhook_url text;
    v_http_success_count integer := 0;
    v_http_failure_count integer := 0;
    v_peer_url text;
    v_peer_threads text[];
    v_peer_result jsonb := jsonb_build_object('skipped', 'no ORDELO_WA_APP_URL');
BEGIN
    WITH stale_active AS (
        SELECT
            t.thread_id,
            t.agent,
            t.recipient,
            t.last_access_dtts,
            upper(split_part(t.thread_id, '-', 1)) AS rest_ref
        FROM
            public.thread AS t
            JOIN public.restaurant_master AS rm ON rm.rest_ref = upper(split_part(t.thread_id, '-', 1))
        WHERE
            t.is_active IS TRUE
            AND t.last_access_dtts IS NOT NULL
            AND t.last_access_dtts < (CURRENT_TIMESTAMP - make_interval(mins => rm.rest_stale_active_threads_minutes))
            AND t.agent IS DISTINCT FROM 'ORDELO_WA'
            AND upper(split_part(t.thread_id, '-', 1)) <> 'ORDELO_WA'
),
with_checkpoint AS (
    SELECT
        s.*,
        cp.checkpoint_id,
        cp.checkpoint -> 'channel_values' -> 'retain_thread' AS retain_thread_value,
        app_config.base_url
    FROM
        stale_active AS s
        LEFT JOIN LATERAL (
            SELECT
                c.checkpoint_id,
                c.checkpoint
            FROM
                public.checkpoints AS c
            WHERE
                c.thread_id = s.thread_id
                AND c.checkpoint_ns = ''
            ORDER BY
                c.checkpoint_id DESC
            LIMIT 1) AS cp ON TRUE
    LEFT JOIN LATERAL (
        SELECT
            NULLIF (btrim(oc.config_value), '') AS base_url
    FROM
        public.ordelo_config AS oc
    WHERE
        oc.config_key = s.rest_ref || '_APP_URL'
    LIMIT 1) AS app_config ON TRUE
),
evaluated AS (
    SELECT
        w.*,
        (w.checkpoint_id IS NULL) AS checkpoint_missing,
        (w.retain_thread_value = 'true'::jsonb) IS TRUE AS is_retained,
        (w.checkpoint_id IS NOT NULL
            AND (w.retain_thread_value = 'true'::jsonb) IS NOT TRUE) AS is_eligible,
        (upper(w.agent) IS DISTINCT FROM w.rest_ref) AS agent_prefix_mismatch
    FROM
        with_checkpoint AS w
),
restaurant_batches AS (
    SELECT
        e.rest_ref,
        e.base_url,
        jsonb_agg(jsonb_build_object('thread_id', e.thread_id, 'recipient', e.recipient)
        ORDER BY e.last_access_dtts, e.thread_id) AS threads
    FROM
        evaluated AS e
    WHERE
        e.is_eligible
        AND e.base_url IS NOT NULL
    GROUP BY
        e.rest_ref,
        e.base_url
),
batch_summary AS (
    SELECT
        COALESCE(jsonb_agg(jsonb_build_object('rest_ref', rb.rest_ref, 'base_url', rb.base_url, 'threads', rb.threads)
            ORDER BY rb.rest_ref), '[]'::jsonb) AS batches
    FROM
        restaurant_batches AS rb
),
missing_url_summary AS (
    SELECT
        COALESCE(jsonb_agg(jsonb_build_object('rest_ref', missing.rest_ref, 'thread_count', missing.thread_count)
            ORDER BY missing.rest_ref), '[]'::jsonb) AS missing_url_restaurants
    FROM (
        SELECT
            e.rest_ref,
            count(*) AS thread_count
        FROM
            evaluated AS e
        WHERE
            e.is_eligible
            AND e.base_url IS NULL
        GROUP BY
            e.rest_ref) AS missing
),
counts AS (
    SELECT
        count(*) AS stale_active_count,
        count(*) FILTER (WHERE e.checkpoint_missing) AS missing_checkpoint_count,
        count(*) FILTER (WHERE e.is_retained) AS retained_count,
        count(*) FILTER (WHERE e.is_eligible) AS eligible_count,
        count(*) FILTER (WHERE e.is_eligible
            AND e.base_url IS NULL) AS missing_url_thread_count,
        count(*) FILTER (WHERE e.is_eligible
            AND e.base_url IS NOT NULL) AS dispatchable_count,
        count(*) FILTER (WHERE e.agent_prefix_mismatch) AS agent_prefix_mismatch_count
    FROM
        evaluated AS e
)
SELECT
    jsonb_build_object('stale_active_count', counts.stale_active_count, 'missing_checkpoint_count', counts.missing_checkpoint_count, 'retained_count', counts.retained_count, 'eligible_count', counts.eligible_count, 'missing_url_thread_count', counts.missing_url_thread_count, 'dispatchable_count', counts.dispatchable_count, 'agent_prefix_mismatch_count', counts.agent_prefix_mismatch_count, 'missing_url_restaurants', missing_url_summary.missing_url_restaurants, 'batches', batch_summary.batches) INTO v_selection
FROM
    counts
    CROSS JOIN batch_summary
    CROSS JOIN missing_url_summary;

    FOR v_restaurant_batch IN
    SELECT
        value
    FROM
        jsonb_array_elements(v_selection -> 'batches')
        LOOP
            v_webhook_url := rtrim(v_restaurant_batch ->> 'base_url', '/') || '/thread-hooks/' || (v_restaurant_batch ->> 'rest_ref') || '/terminate-stale-active-threads';

            BEGIN
                SELECT
                    * INTO v_response
                FROM
                    http_post (v_webhook_url, jsonb_build_object('job_run_id', v_job_run_id, 'threads', v_restaurant_batch -> 'threads')::text, 'application/json');

                IF v_response.status BETWEEN 200 AND 299 THEN
                    v_http_success_count := v_http_success_count + 1;
                ELSE
                    v_http_failure_count := v_http_failure_count + 1;
                END IF;

                v_restaurant_results := v_restaurant_results || jsonb_build_array(jsonb_build_object('rest_ref', v_restaurant_batch ->> 'rest_ref', 'thread_count', jsonb_array_length(v_restaurant_batch -> 'threads'), 'webhook_url', v_webhook_url, 'http_status', v_response.status, 'response_content', v_response.content, 'success', v_response.status BETWEEN 200 AND 299));
            EXCEPTION
                WHEN OTHERS THEN
                    v_http_failure_count := v_http_failure_count + 1;
                    v_restaurant_results := v_restaurant_results || jsonb_build_array(jsonb_build_object('rest_ref', v_restaurant_batch ->> 'rest_ref', 'thread_count', jsonb_array_length(v_restaurant_batch -> 'threads'), 'webhook_url', v_webhook_url, 'success', FALSE, 'error', SQLERRM));
            END;
END LOOP;

-- ORDELO_WA peer branch (owner decision, 7 Dec 2026): idle peer threads go straight to the peer, never in a
-- restaurant batch (those stay fenced above). Its own result and exception handler: a peer error never affects the
-- restaurant handling, and an empty ORDELO_WA_APP_URL skips it. The peer re-derives everything per thread through
-- ordelo_wa_idle_claim (agent_threads/ordelo_wa_idle.sql), so the posted ids are only a hint.
BEGIN
    SELECT
        NULLIF (btrim(oc.config_value), '') INTO v_peer_url
    FROM
        public.ordelo_config AS oc
    WHERE
        oc.config_key = 'ORDELO_WA_APP_URL'
    LIMIT 1;
    IF v_peer_url IS NOT NULL THEN
        v_peer_threads := public.ordelo_wa_idle_threads (50);
        IF cardinality(v_peer_threads) = 0 THEN
            v_peer_result := jsonb_build_object('thread_count', 0);
        ELSE
            v_webhook_url := rtrim(v_peer_url, '/') || '/conversation-idle-wake';
            SELECT
                * INTO v_response
            FROM
                http_post (v_webhook_url, jsonb_build_object('job_run_id', v_job_run_id, 'thread_ids', to_jsonb(v_peer_threads))::text, 'application/json');
            v_peer_result := jsonb_build_object('thread_count', cardinality(v_peer_threads), 'webhook_url', v_webhook_url, 'http_status', v_response.status, 'success', v_response.status BETWEEN 200 AND 299);
        END IF;
    END IF;
EXCEPTION
    WHEN OTHERS THEN
        v_peer_result := jsonb_build_object('thread_count', cardinality(v_peer_threads), 'success', FALSE, 'error', SQLERRM);
END;

RETURN (v_selection - 'batches') || jsonb_build_object('job_run_id', v_job_run_id, 'started_at', v_started_at, 'completed_at', clock_timestamp(), 'restaurant_batch_count', jsonb_array_length(v_selection -> 'batches'), 'http_success_count', v_http_success_count, 'http_failure_count', v_http_failure_count, 'restaurant_results', v_restaurant_results, 'ordelo_wa_result', v_peer_result);
END;

$$;

-- ---------------------------------------------------------------------------------------------
-- function job_terminate_stale_active_threads() -> boolean
--   Old version (cron inactive): POST stale threads to OrdeloAgent /thread-hooks/terminate-stale-active-threads.
--   Data: reads ordelo_config.
--   HTTP: POST /thread-hooks/terminate-stale-active-threads -> restaurant-agents (per-restaurant <REST>_APP_URL)
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.job_terminate_stale_active_threads ()
    RETURNS boolean
    LANGUAGE plpgsql
    AS $function$
DECLARE
    response json;
    notified boolean := FALSE;
    ordelo_app_url text;
    webhook_url text;
BEGIN
    -- Get webhook URL from config
    SELECT
        config_value INTO ordelo_app_url
    FROM
        ordelo_config
    WHERE
        config_key = 'ORDELO_APP_URL';
    IF ordelo_app_url IS NULL OR ordelo_app_url = '' THEN
        ordelo_app_url := 'https://rider-agent.ordelo.app';
    END IF;
    webhook_url := ordelo_app_url || '/thread-hooks/terminate-stale-active-threads';

    response := (
        SELECT
            content
        FROM
            http_post (webhook_url, '{}'::text, 'application/json'));
    RAISE NOTICE 'Response from terminate-stale-active-threads: %', response;
    notified := TRUE;

    RETURN notified;
END;
$function$;

-- pg_cron job 'job_terminate_stale_active_threads': runs every */3 * * * *, INACTIVE (re-disabled by the next statement) on live.
-- cron.schedule() with an existing job name updates that job in place, so re-running is safe.
SELECT
    cron.schedule ('job_terminate_stale_active_threads', '*/3 * * * *', 'SELECT public.job_terminate_stale_active_threads()');

SELECT
    cron.alter_job (jobid, active := FALSE)
FROM
    cron.job
WHERE
    jobname = 'job_terminate_stale_active_threads';

-- pg_cron job 'jobTerminateStaleActiveThreadsNew': runs every * * * * *, active on live.
-- cron.schedule() with an existing job name updates that job in place, so re-running is safe.
SELECT
    cron.schedule ('jobTerminateStaleActiveThreadsNew', '* * * * *', 'SELECT job_terminate_stale_active_threads_new();');

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them. Applied to live only with owner approval (plan Gate 2); until then they exist only in this file.
-- ---------------------------------------------------------------------------------------------
COMMENT ON FUNCTION public.job_terminate_stale_active_threads_new () IS 'Batch idle threads per restaurant and POST them to restaurant-agents for termination; returns a jsonb report.';

COMMENT ON FUNCTION public.job_terminate_stale_active_threads () IS 'Old version (cron inactive): POST stale threads to OrdeloAgent /thread-hooks/terminate-stale-active-threads.';

-- =============================================================================================
-- EXAMPLES AND OPERATOR SQL (commented out: applying this file never runs them; copy what you need)
-- =============================================================================================

-- The existing pg_cron registration continues to call:
-- SELECT job_terminate_stale_active_threads_new();

----------------------------- DEBUG QUERY -----------------------------

-- 1. Evaluate both threads exactly against the dispatcher criteria.
-- WITH target_threads(thread_id) AS (
--     SELECT DISTINCT thread_id
--     FROM public.thread
--     WHERE is_active = TRUE
-- ),
-- evaluated AS (
--     SELECT
--         target.thread_id AS requested_thread_id,
--         t.thread_id,
--         t.agent,
--         t.recipient,
--         t.is_active,
--         t.retain_thread AS legacy_thread_retain_value,
--         t.dtts,
--         t.last_access_dtts,
--         CURRENT_TIMESTAMP AS database_time,
--         CURRENT_TIMESTAMP - t.last_access_dtts AS thread_age,
--         upper(split_part(t.thread_id, '-', 1)) AS derived_rest_ref,
--         rm.rest_stale_active_threads_minutes AS stale_after_minutes,
--         t.last_access_dtts
--             + make_interval(
--                 mins => rm.rest_stale_active_threads_minutes
--             ) AS became_stale_at,
--         cp.checkpoint_id AS latest_root_checkpoint_id,
--         cp.checkpoint
--             -> 'channel_values'
--             -> 'retain_thread' AS checkpoint_retain_value,
--         jsonb_typeof(
--             cp.checkpoint
--                 -> 'channel_values'
--                 -> 'retain_thread'
--         ) AS checkpoint_retain_type,
--         app_config.base_url
--     FROM target_threads AS target
--     LEFT JOIN public.thread AS t
--       ON t.thread_id = target.thread_id
--     LEFT JOIN public.restaurant_master AS rm
--       ON rm.rest_ref = upper(split_part(t.thread_id, '-', 1))
--     LEFT JOIN LATERAL (
--         SELECT
--             c.checkpoint_id,
--             c.checkpoint
--         FROM public.checkpoints AS c
--         WHERE c.thread_id = t.thread_id
--           AND c.checkpoint_ns = ''
--         ORDER BY c.checkpoint_id DESC
--         LIMIT 1
--     ) AS cp ON TRUE
--     LEFT JOIN LATERAL (
--         SELECT NULLIF(btrim(oc.config_value), '') AS base_url
--         FROM public.ordelo_config AS oc
--         WHERE oc.config_key =
--             upper(split_part(t.thread_id, '-', 1)) || '_APP_URL'
--         LIMIT 1
--     ) AS app_config ON TRUE
-- )
-- SELECT
--     *,
--     thread_id IS NOT NULL AS thread_exists,
--     (
--         is_active IS TRUE
--         AND last_access_dtts IS NOT NULL
--         AND last_access_dtts < (
--             CURRENT_TIMESTAMP
--             - make_interval(mins => stale_after_minutes)
--         )
--     ) AS is_stale,
--     latest_root_checkpoint_id IS NULL AS checkpoint_missing,
--     (
--         checkpoint_retain_value = 'true'::jsonb
--     ) IS TRUE AS is_retained,
--     (
--         latest_root_checkpoint_id IS NOT NULL
--         AND (
--             checkpoint_retain_value = 'true'::jsonb
--         ) IS NOT TRUE
--     ) AS checkpoint_eligible,
--     base_url IS NOT NULL AS has_app_url,
--     upper(agent) IS DISTINCT FROM derived_rest_ref
--         AS agent_prefix_mismatch,
--     (
--         is_active IS TRUE
--         AND last_access_dtts IS NOT NULL
--         AND last_access_dtts < (
--             CURRENT_TIMESTAMP
--             - make_interval(mins => stale_after_minutes)
--         )
--         AND latest_root_checkpoint_id IS NOT NULL
--         AND (
--             checkpoint_retain_value = 'true'::jsonb
--         ) IS NOT TRUE
--         AND base_url IS NOT NULL
--     ) AS should_be_dispatched_now,
--     CASE
--         WHEN thread_id IS NULL
--             THEN 'thread_not_found'
--         WHEN is_active IS NOT TRUE
--             THEN 'already_inactive'
--         WHEN stale_after_minutes IS NULL
--             THEN 'restaurant_or_timeout_missing'
--         WHEN last_access_dtts IS NULL
--             THEN 'last_access_missing'
--         WHEN last_access_dtts >= (
--             CURRENT_TIMESTAMP
--             - make_interval(mins => stale_after_minutes)
--         )
--             THEN 'not_stale_yet'
--         WHEN latest_root_checkpoint_id IS NULL
--             THEN 'skipped_missing_checkpoint'
--         WHEN (
--             checkpoint_retain_value = 'true'::jsonb
--         ) IS TRUE
--             THEN 'skipped_retained'
--         WHEN base_url IS NULL
--             THEN 'skipped_missing_app_url'
--         ELSE 'eligible_and_dispatchable'
--     END AS selection_result
-- FROM evaluated
-- ORDER BY requested_thread_id;

-- 2. Check which old/new dispatcher functions are deployed.
-- SELECT
--     p.oid::regprocedure::text AS function_signature,
--     pg_get_function_result(p.oid) AS return_type,
--     l.lanname AS language,
--     md5(p.prosrc) AS source_hash,
--     p.prosrc ILIKE '%rest_stale_active_threads_minutes%'
--         AS uses_restaurant_timeout,
--     p.prosrc ILIKE '%checkpoint_ns = ''''%'
--         AS reads_root_checkpoint,
--     p.prosrc ILIKE '%/terminate-stale-active-threads%'
--         AS posts_to_restaurant_endpoint,
--     p.prosrc ILIKE '%http_post%'
--         AS performs_http_post
-- FROM pg_proc AS p
-- JOIN pg_namespace AS n
--   ON n.oid = p.pronamespace
-- JOIN pg_language AS l
--   ON l.oid = p.prolang
-- WHERE n.nspname = 'public'
--   AND p.proname IN (
--       'job_terminate_stale_active_threads',
--       'job_terminate_stale_active_threads_new'
--   )
-- ORDER BY p.proname;

-- 3. Confirm which dispatcher function pg_cron actually calls.
-- SELECT
--     jobid,
--     jobname,
--     schedule,
--     command,
--     database,
--     username,
--     active
-- FROM cron.job
-- WHERE command ILIKE '%terminate_stale_active_threads%'
--    OR jobname ILIKE '%terminate%stale%thread%'
-- ORDER BY jobid;

-- 4. Inspect recent executions, including the period after 17:45 UTC.
-- SELECT
--     details.jobid,
--     job.jobname,
--     job.command,
--     details.runid,
--     details.status,
--     details.return_message,
--     details.start_time,
--     details.end_time,
--     details.end_time - details.start_time AS duration
-- FROM cron.job_run_details AS details
-- JOIN cron.job AS job
--   ON job.jobid = details.jobid
-- WHERE (
--         job.command ILIKE '%terminate_stale_active_threads%'
--         OR job.jobname ILIKE '%terminate%stale%thread%'
--     )
--   AND details.start_time >= TIMESTAMPTZ '2026-07-25 17:35:00+00'
-- ORDER BY details.start_time DESC
-- LIMIT 50;

----------------------------- END DEBUG QUERY -----------------------------
