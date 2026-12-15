-- =============================================================================================
-- ordelo_datamodels/agent_threads/ordelo_wa_threads.sql
-- Ordelo WhatsApp peer (ORDELO_WA) conversation threads: one active thread per chat, allocated atomically.
-- =============================================================================================
-- LIVE CHECK    New in the conversational release (plans/ordelo-wa-conversation, S0/S1). Original allocator applied 7 Dec 2026.
--               Destination resolution applied and verified live 8 Dec 2026.
--               Checkout grace (ordelo_wa_checkout_grace_minutes, ordelo_wa_thread_close_due) applied live 14 Dec 2026 ~18:05 UTC.
-- OBJECTS       index  thread_ordelo_wa_active_recipient_uq   at most one active ORDELO_WA row per recipient.
--               fn     ordelo_wa_thread_for_turn(p_recipient text, p_touch boolean) -> jsonb
--                   Resume the chat's active peer thread or create one; optionally mark the turn as activity.
--               fn     ordelo_wa_thread_for_destination(p_recipient text) -> jsonb
--                   Resolve the current thread for an outbound claim without touching it.
--               fn     ordelo_wa_thread_current(p_recipient text) -> jsonb
--                   The chat's active peer thread under the same lock, without creating or touching anything.
--               fn     ordelo_wa_thread_close(p_thread_id text) -> jsonb
--                   Close exactly this peer thread (never another agent's row, never every thread of the phone).
--               fn     ordelo_wa_stale_minutes() -> integer
--                   Idle minutes before a peer thread is stale: ordelo_config ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES
--                   (integer 1-1440), else 10.
--               fn     ordelo_wa_checkout_grace_minutes() -> integer  checkout grace (0-30, default 15).
--               fn     ordelo_wa_thread_close_due(text, text) -> boolean  shared idle and checkout deadline.
-- REQUIRES      ordering/ordelo_wa_entry.sql, notifications/ordelo_wa_progress.sql, food_order;
--               ordelo_config (ordelo_wa_stale_minutes); notifications/ordelo_wa_consent.sql (a touching turn supersedes a pending marketing prompt).
--               restaurant-agents: public.thread, with recipient varchar(15)
--                 (restaurant-agents packages/restaurant-agent-runtime/.../thread_management/thread_recipient_width.sql).
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (CREATE ... IF NOT EXISTS / OR REPLACE).
--               The index build takes a brief SHARE lock on thread: apply with SET LOCAL lock_timeout = '3s'.
-- SIDE EFFECTS  none when applied (index and functions only; no row is written).
-- HOW IT FITS   Inbound turns allocate and touch via the peer GraphRunner. Order sends resolve the
--               subscription's destination with the same allocator and lock, without touching an existing thread.
--               The peer writes the LangGraph checkpoint after allocation.
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, ...})
--                 ordelo_wa_thread_for_turn: created | resumed (+ thread_id) | invalid (recipient not 7-15 digits)
--                                            | malformed (an active ORDELO_WA row with a non-canonical id: fail closed)
--                 ordelo_wa_thread_current:  active (+ thread_id) | none | invalid
--                 ordelo_wa_thread_close:    closed | not_active (+ thread_id)
--               created -> active (each qualifying inbound turn touches last_access_dtts) -> closed. A closed thread is
--                 never reopened: the next turn creates a new one.
-- CALLED BY     ordelo_wa_thread_for_destination: the four sending claims in notifications/ordelo_wa_progress.sql.
--               ordelo_wa_thread_for_turn, ordelo_wa_thread_current, ordelo_wa_thread_close:
--                 restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/runner.py: ThreadDatabase
--                 (allocate(), current(), close()), over the peer's psycopg pool (PgSetting.get_pool).
--               ordelo_wa_thread_close_due and ordelo_wa_stale_minutes: agent_threads/job_terminate_stale_active_threads.sql (which threads to post)
--                 and restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/runner.py ThreadDatabase.stale()
--                 (the peer's re-check before closing), so both always use the same timeout.
-- PYTHON MODEL  restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/runner.py (ThreadDatabase)
-- SECURITY      All functions: REVOKE ALL FROM PUBLIC, anon, authenticated, service_role. Only the owner role used by the
--                 peer's direct DSN executes them. No REST exposure.
-- TESTS         tests/sql/test_ordelo_wa_stale_threads_sql.py; tests/sql/test_ordelo_wa_threads_sql.py; tests/sql/test_ordelo_wa_order_event_sql.py
--               restaurant-agents apps/ordelo_agg/tests/test_conversation.py
-- GOTCHAS       last_access_dtts is a UTC wall-clock timestamp; activity timestamps are timestamptz.
--               The recipient is the exact 7-15 digit WhatsApp id, stored as text; no country or length rule beyond that.
--               The allocator never adopts or mutates a row of another agent or a NULL agent.
--               Serialised per chat with pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || recipient, 0)).
--               It does not close an idle thread: the idle/consent flow owns closing (a plain elapsed-time rollover here
--                 would skip the consent opportunity).
-- SEE ALSO      agent_threads/rider_threads.sql; agent_threads/job_close_thread.sql;
--               plans/ordelo-wa-conversation/agent-and-threads.md (Thread ownership, reuse and SQL)
-- =============================================================================================

CREATE UNIQUE INDEX IF NOT EXISTS thread_ordelo_wa_active_recipient_uq ON public.thread (recipient)
WHERE
    agent = 'ORDELO_WA' AND is_active IS TRUE;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_thread_for_turn(p_recipient text, p_touch boolean) -> jsonb
--   Under the chat's advisory lock: the active ORDELO_WA row for exactly this recipient ('resumed'), else a new
--   'ORDELO_WA-<uuid>' row ('created'). p_touch advances last_access_dtts on a resumed row and supersedes any pending
--   marketing prompt for the chat (a read-only snapshot passes false).
--   Data: reads/writes thread; writes ordelo_wa_marketing_consent (prompt columns only).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_thread_for_turn (p_recipient text, p_touch boolean DEFAULT TRUE)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    v_thread text;
BEGIN
    IF p_recipient IS NULL OR p_recipient !~ '^[1-9][0-9]{6,14}$' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_recipient, 0));
    IF p_touch THEN
        -- New customer activity supersedes any pending marketing prompt (its buttons become stale).
        UPDATE
            public.ordelo_wa_marketing_consent
        SET
            generation = generation + 1,
            prompt_yes_hash = NULL,
            prompt_no_hash = NULL,
            prompt_thread_id = NULL,
            prompt_expires_at = NULL,
            prompt_message_id = NULL,
            updated_at = now()
        WHERE
            sender = p_recipient
            AND prompt_yes_hash IS NOT NULL;
    END IF;
    SELECT
        t.thread_id INTO v_thread
    FROM
        public.thread AS t
    WHERE
        t.agent = 'ORDELO_WA'
        AND t.recipient = p_recipient
        AND t.is_active IS TRUE;
    IF FOUND THEN
        IF v_thread !~ '^ORDELO_WA-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
            RETURN jsonb_build_object('result', 'malformed');
        END IF;
        IF p_touch THEN
            UPDATE
                public.thread
            SET
                last_access_dtts = CURRENT_TIMESTAMP
            WHERE
                thread_id = v_thread;
        END IF;
        RETURN jsonb_build_object('result', 'resumed', 'thread_id', v_thread);
    END IF;
    v_thread := 'ORDELO_WA-' || lower(gen_random_uuid()::text);
    INSERT INTO public.thread (thread_id, agent, recipient, is_active, retain_thread, last_access_dtts)
        VALUES (v_thread, 'ORDELO_WA', p_recipient, TRUE, FALSE, CURRENT_TIMESTAMP);
    RETURN jsonb_build_object('result', 'created', 'thread_id', v_thread);
END;
$$;

-- Resolve the destination for an outbound claim without recording customer activity.
-- A NULL result means the allocator rejected the destination or its active thread.
CREATE OR REPLACE FUNCTION public.ordelo_wa_thread_for_destination (p_recipient text)
    RETURNS jsonb
    LANGUAGE sql
    SET search_path = public
    AS $$
    SELECT jsonb_build_object('chat_thread_id', allocation ->> 'thread_id',
        'thread_started', allocation ->> 'result' = 'created')
    FROM public.ordelo_wa_thread_for_turn(p_recipient, FALSE) AS allocation
    WHERE allocation ->> 'result' IN ('created', 'resumed');
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_thread_for_destination (text) FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON FUNCTION public.ordelo_wa_thread_for_destination (text) IS 'Resolve or start the current destination thread for a progress claim without touching customer activity.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_thread_current(p_recipient text) -> jsonb
--   Under the chat's advisory lock: 'active' + thread_id, or 'none'. Never creates, reopens or touches a row.
--   Data: reads thread.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_thread_current (p_recipient text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    v_thread text;
BEGIN
    IF p_recipient IS NULL OR p_recipient !~ '^[1-9][0-9]{6,14}$' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_recipient, 0));
    SELECT
        t.thread_id INTO v_thread
    FROM
        public.thread AS t
    WHERE
        t.agent = 'ORDELO_WA'
        AND t.recipient = p_recipient
        AND t.is_active IS TRUE;
    IF FOUND THEN
        RETURN jsonb_build_object('result', 'active', 'thread_id', v_thread);
    END IF;
    RETURN jsonb_build_object('result', 'none');
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_thread_close(p_thread_id text) -> jsonb
--   Close exactly this ORDELO_WA thread: 'closed', or 'not_active' (already closed, unknown, or another agent's row).
--   Data: writes thread.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_thread_close (p_thread_id text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    UPDATE
        public.thread
    SET
        is_active = FALSE
    WHERE
        thread_id = p_thread_id
        AND agent = 'ORDELO_WA'
        AND is_active IS TRUE;
    IF FOUND THEN
        RETURN jsonb_build_object('result', 'closed', 'thread_id', p_thread_id);
    END IF;
    RETURN jsonb_build_object('result', 'not_active', 'thread_id', p_thread_id);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_thread_for_turn (text, boolean) FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.ordelo_wa_thread_current (text) FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.ordelo_wa_thread_close (text) FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON FUNCTION public.ordelo_wa_thread_for_turn (p_recipient text, p_touch boolean) IS 'Resume or create the chat''s one active ORDELO_WA thread, serialised per recipient.';

COMMENT ON FUNCTION public.ordelo_wa_thread_current (p_recipient text) IS 'The chat''s active ORDELO_WA thread, read under the allocator lock; never writes.';

COMMENT ON FUNCTION public.ordelo_wa_thread_close (p_thread_id text) IS 'Close exactly this ORDELO_WA thread.';

CREATE OR REPLACE FUNCTION public.ordelo_wa_stale_minutes ()
    RETURNS integer
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        coalesce((
            SELECT
                btrim(config_value)::integer
            FROM ordelo_config
            WHERE
                config_key = 'ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES'
                AND btrim(config_value) ~ '^[0-9]{1,4}$'
                AND btrim(config_value)::integer BETWEEN 1 AND 1440), 10);
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_stale_minutes () FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON FUNCTION public.ordelo_wa_stale_minutes () IS 'ORDELO_WA idle minutes: ordelo_config ORDELO_WA_STALE_ACTIVE_THREADS_MINUTES (1-1440), else 10.';

-- Checkout grace in minutes, with zero disabling it. Reads ordelo_config; invalid values default to 15.
CREATE OR REPLACE FUNCTION public.ordelo_wa_checkout_grace_minutes ()
    RETURNS integer
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT coalesce((SELECT btrim(config_value)::integer FROM ordelo_config
        WHERE config_key = 'ORDELO_WA_CHECKOUT_GRACE_MINUTES'
        AND CASE WHEN btrim(config_value) ~ '^0*[0-9]{1,2}$'
            THEN btrim(config_value)::integer BETWEEN 0 AND 30 ELSE FALSE END), 15);
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_checkout_grace_minutes () FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON FUNCTION public.ordelo_wa_checkout_grace_minutes () IS 'ORDELO_WA checkout grace minutes (0-30), else 15; zero disables grace.';

-- True only after both the idle and latest qualifying checkout deadlines; false for a missing/mismatched thread.
-- Reads thread, entry claims, subscriptions, unpaid web orders and their events. The 24-hour cap is handled by callers.
CREATE OR REPLACE FUNCTION public.ordelo_wa_thread_close_due (p_thread_id text, p_recipient text)
    RETURNS boolean
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT coalesce((
        SELECT now() > greatest(
            (t.last_access_dtts AT TIME ZONE 'UTC') + make_interval(mins => public.ordelo_wa_stale_minutes()),
            activity.last_at + make_interval(mins => public.ordelo_wa_checkout_grace_minutes()))
        FROM public.thread t
        LEFT JOIN LATERAL (
            SELECT max(a.at) AS last_at FROM (
                SELECT c.claimed_at AS at
                FROM public.ordelo_wa_entry_checkout c
                JOIN public.ordelo_wa_entry e ON e.token_hash = c.token_hash
                WHERE e.destination = p_recipient
                UNION ALL
                SELECT f.order_dtts
                FROM public.ordelo_wa_subscription s
                JOIN public.food_order f ON f.order_number = s.order_number
                WHERE s.destination = p_recipient AND f.origin_channel = 'web'
                    AND f.payment_status = 'requires_payment' AND now() < f.order_dtts + interval '35 minutes'
                UNION ALL
                SELECT ev.created_at
                FROM public.ordelo_wa_subscription s
                JOIN public.food_order f ON f.order_number = s.order_number
                JOIN public.ordelo_wa_order_event ev ON ev.subscription_id = s.id AND ev.order_number = f.order_number
                WHERE s.destination = p_recipient AND f.origin_channel = 'web'
                    AND f.payment_status = 'requires_payment' AND now() < f.order_dtts + interval '35 minutes'
            ) a WHERE public.ordelo_wa_checkout_grace_minutes() > 0
        ) activity ON TRUE
        WHERE t.thread_id = p_thread_id AND t.recipient = p_recipient
            AND t.agent = 'ORDELO_WA' AND t.is_active IS TRUE AND t.last_access_dtts IS NOT NULL
    ), FALSE);
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_thread_close_due (text, text) FROM PUBLIC, anon, authenticated, service_role;

COMMENT ON FUNCTION public.ordelo_wa_thread_close_due (text, text) IS 'ORDELO_WA idle deadline with checkout grace; the 24-hour cap is applied by callers.';
