-- =============================================================================================
-- ordelo_datamodels/agent_threads/ordelo_wa_idle.sql
-- Ordelo WhatsApp peer idle close: which ORDELO_WA threads are idle, and the per-thread claim that asks or closes.
-- =============================================================================================
-- LIVE CHECK    New in the conversational release (owner decisions, 7 Dec 2026). Applied to live 7 Dec 2026.
-- OBJECTS       fn     ordelo_wa_thread_held(p_recipient text) -> boolean
--                   A paid order linked to this chat holds its conversation open.
--               fn     ordelo_wa_idle_threads(p_limit integer) -> text[]
--                   Idle, unheld, unretained active ORDELO_WA threads with no live prompt (oldest first).
--               fn     ordelo_wa_idle_claim(p_thread_id text) -> jsonb
--                   Recheck one thread under the chat lock, then 'ask' (consent due) or close it now ('closed').
-- REQUIRES      agent_threads/ordelo_wa_threads.sql, notifications/ordelo_wa_consent.sql,
--               notifications/ordelo_wa_progress.sql (ordelo_wa_subscription, ordelo_wa_progress_state),
--               the langgraph checkpoints table, restaurant-agents public.thread.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (functions only).
-- SIDE EFFECTS  none when applied. Scheduling: the existing every-minute cron 'jobTerminateStaleActiveThreadsNew'
--                 (agent_threads/job_terminate_stale_active_threads.sql) has a separate peer branch that calls
--                 ordelo_wa_idle_threads() and posts the ids to ORDELO_WA_APP_URL || '/conversation-idle-wake'.
-- HOW IT FITS   cron -> job_terminate_stale_active_threads_new() peer branch -> ordelo_wa_idle_threads(50) ->
--                 POST {thread_ids} to the peer's /conversation-idle-wake (one hop; skipped when ORDELO_WA_APP_URL is
--                 empty; its own result entry and exception handler, so restaurant batches are never affected).
--               peer idle.IdleWake -> ordelo_wa_idle_claim(thread_id) per id (REST, service_role):
--                 'ask'    -> consent.ConsentIssuer.issue() (ordelo_wa_consent_issue rechecks thread and due) sends the
--                             Yes/No card; the live prompt keeps the thread out of the next scans; a tap closes it, an
--                             expired prompt makes it idle again and the next claim closes it (cooldown_attempt).
--                 'closed' -> the claim already closed the thread (consent suppressed, settled or in cooldown).
--               The wake body is an unsigned claim: the peer trusts only what ordelo_wa_idle_claim re-derives.
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, ...})
--                 ordelo_wa_idle_claim: ask (+ recipient, thread_id) | closed (+ thread_id) | pending (a live prompt)
--                                       | not_idle (active again, held, retained, too recent, no checkpoint or not a
--                                       peer thread)
--               Idle = last_access_dtts at least 10 minutes old. Hold = a live (not stopped, not expired) order-update
--                 subscription for the chat on a paid order whose delivery is not finished, or whose takeaway is still
--                 waiting for its pickup time to be confirmed (state waiting_for_restaurant or accepted). A release
--                 starts the wait from the later of release and the last customer message, because activity is
--                 measured from last_access_dtts and the scan re-evaluates the hold each minute.
-- CALLED BY     ordelo_wa_idle_threads: job_terminate_stale_active_threads_new() (agent_threads/job_terminate_stale_
--                 active_threads.sql), pg_cron only.
--               ordelo_wa_idle_claim: restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/idle.py IdleWake.
--               ordelo_wa_thread_held: ordelo_wa_idle_threads, ordelo_wa_idle_claim.
-- PYTHON MODEL  none
-- SECURITY      ordelo_wa_idle_claim: SECURITY DEFINER, EXECUTE for service_role only (emergency stop: revoke it, see
--                 docs/ordelo-wa-operations.md section 3). The other two: owner only.
-- TESTS         tests/sql/test_ordelo_wa_idle_sql.py; tests/ordelo_datamodels/test_stale_thread_job_sql.py;
--               restaurant-agents apps/ordelo_agg/tests/test_idle.py
-- GOTCHAS       Never closes a thread that is held, retained or has a live prompt. Never opens a thread.
--               The hold is per chat (subscription destination), so a chat with a live paid order keeps its one
--                 conversation open; a threadless invitation creates no conversation and so no prompt.
-- SEE ALSO      agent_threads/ordelo_wa_threads.sql; notifications/ordelo_wa_consent.sql;
--               plans/ordelo-wa-conversation/agent-and-threads.md (Retain, release and idle consent)
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_thread_held(p_recipient text) -> boolean
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_thread_held (p_recipient text)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        EXISTS (
            SELECT
                1
            FROM
                public.ordelo_wa_subscription AS s
                JOIN public.food_order AS f ON f.order_number = s.order_number
                CROSS JOIN LATERAL public.ordelo_wa_progress_state (s.order_number) AS st (state)
            WHERE
                s.destination = p_recipient
                AND s.stopped_at IS NULL
                AND s.expires_at > now()
                AND f.payment_status IS DISTINCT FROM 'requires_payment'
                AND CASE WHEN (st.state ->> 'collection')::boolean THEN
                    st.state ->> 'state' IN ('waiting_for_restaurant', 'accepted')
                ELSE
                    st.state ->> 'state' NOT IN ('delivered', 'cancelled', 'collected', 'awaiting_payment')
                END);
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_idle_threads(p_limit integer) -> text[]
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_idle_threads (p_limit integer DEFAULT 50)
    RETURNS text[]
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        coalesce(array_agg(x.thread_id ORDER BY x.last_access_dtts, x.thread_id), '{}')
    FROM (
        SELECT
            t.thread_id,
            t.last_access_dtts
        FROM
            public.thread AS t
        WHERE
            t.agent = 'ORDELO_WA'
            AND t.is_active IS TRUE
            AND t.retain_thread IS NOT TRUE
            AND t.last_access_dtts <= CURRENT_TIMESTAMP - interval '10 minutes'
            AND EXISTS (
                SELECT
                    1
                FROM
                    public.checkpoints AS c
                WHERE
                    c.thread_id = t.thread_id
                    AND c.checkpoint_ns = '')
            AND NOT EXISTS (
                SELECT
                    1
                FROM
                    public.ordelo_wa_marketing_consent AS m
                WHERE
                    m.sender = t.recipient
                    AND m.prompt_yes_hash IS NOT NULL
                    AND m.prompt_expires_at > now())
            AND NOT public.ordelo_wa_thread_held (t.recipient)
        ORDER BY
            t.last_access_dtts,
            t.thread_id
        LIMIT greatest(1, least(coalesce(p_limit, 50), 200))) AS x;
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_idle_claim(p_thread_id text) -> jsonb
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_idle_claim (p_thread_id text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_recipient text;
BEGIN
    SELECT
        t.recipient INTO v_recipient
    FROM
        public.thread AS t
    WHERE
        t.thread_id = p_thread_id
        AND t.agent = 'ORDELO_WA';
    IF v_recipient IS NULL OR v_recipient !~ '^[1-9][0-9]{6,14}$' THEN
        RETURN jsonb_build_object('result', 'not_idle');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || v_recipient, 0));
    IF EXISTS (
        SELECT
            1
        FROM
            public.ordelo_wa_marketing_consent AS m
        WHERE
            m.sender = v_recipient
            AND m.prompt_yes_hash IS NOT NULL
            AND m.prompt_expires_at > now()) THEN
    RETURN jsonb_build_object('result', 'pending');
END IF;
    IF NOT (p_thread_id = ANY (public.ordelo_wa_idle_threads (200))) THEN
        RETURN jsonb_build_object('result', 'not_idle');
    END IF;
    IF public.ordelo_wa_consent_due (v_recipient) ->> 'result' = 'due' THEN
        RETURN jsonb_build_object('result', 'ask', 'recipient', v_recipient, 'thread_id', p_thread_id);
    END IF;
    UPDATE
        public.thread
    SET
        is_active = FALSE
    WHERE
        thread_id = p_thread_id
        AND agent = 'ORDELO_WA'
        AND is_active IS TRUE;
    RETURN jsonb_build_object('result', 'closed', 'thread_id', p_thread_id);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_thread_held (text), public.ordelo_wa_idle_threads (integer), public.ordelo_wa_idle_claim (text) FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_idle_claim (text) TO service_role;

COMMENT ON FUNCTION public.ordelo_wa_thread_held (p_recipient text) IS 'A paid order linked to this chat holds its Ordelo conversation open.';

COMMENT ON FUNCTION public.ordelo_wa_idle_threads (p_limit integer) IS 'Idle, unheld ORDELO_WA threads with no live prompt, for the stale-thread job.';

COMMENT ON FUNCTION public.ordelo_wa_idle_claim (p_thread_id text) IS 'Recheck an idle ORDELO_WA thread: ask for consent, or close it.';
