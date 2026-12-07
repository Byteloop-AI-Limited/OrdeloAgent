-- =============================================================================================
-- ordelo_datamodels/agent_threads/ordelo_wa_threads.sql
-- Ordelo WhatsApp peer (ORDELO_WA) conversation threads: one active thread per chat, allocated atomically.
-- =============================================================================================
-- LIVE CHECK    New in the conversational release (plans/ordelo-wa-conversation, S0/S1). Applied to live 7 Dec 2026.
-- OBJECTS       index  thread_ordelo_wa_active_recipient_uq   at most one active ORDELO_WA row per recipient.
--               fn     ordelo_wa_thread_for_turn(p_recipient text, p_touch boolean) -> jsonb
--                   Resume the chat's active peer thread or create one; optionally mark the turn as activity.
--               fn     ordelo_wa_thread_current(p_recipient text) -> jsonb
--                   The chat's active peer thread under the same lock, without creating or touching anything.
--               fn     ordelo_wa_thread_close(p_thread_id text) -> jsonb
--                   Close exactly this peer thread (never another agent's row, never every thread of the phone).
-- REQUIRES      notifications/ordelo_wa_consent.sql (a touching turn supersedes a pending marketing prompt).
--               restaurant-agents: public.thread, with recipient varchar(15)
--                 (restaurant-agents packages/restaurant-agent-runtime/.../thread_management/thread_recipient_width.sql).
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent (CREATE ... IF NOT EXISTS / OR REPLACE).
--               The index build takes a brief SHARE lock on thread: apply with SET LOCAL lock_timeout = '3s'.
-- SIDE EFFECTS  none when applied (index and functions only; no row is written).
-- HOW IT FITS   WhatsApp "hi" -> peer InboundHandler sends the Ordelo menu card at once and, independently,
--                 ordelo_wa_agent.conversation.ConversationStore.record_menu() -> ordelo_wa_thread_for_turn in a short
--                 transaction on the peer's own pool connection, then writes the deterministic menu event to the
--                 LangGraph checkpoint on that same connection and commits.
--               Free text -> ConversationStore.read() (resume + snapshot) -> model outside any transaction ->
--                 ConversationStore.followup() re-locks (ordelo_wa_thread_current), rechecks the exact thread and the
--                 latest root checkpoint, and only then writes the screened exchange; otherwise the answer is dropped.
--               Thread ids are 'ORDELO_WA-<lowercase uuid>' (utils_common/ordelo_wa/keys.py format_peer_thread_id).
--               Legacy jobs and rider SQL fence this namespace out (job_close_thread, job_terminate_stale_active_
--               threads_new, rider_thread_describe/touch/close).
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, ...})
--                 ordelo_wa_thread_for_turn: created | resumed (+ thread_id) | invalid (recipient not 7-15 digits)
--                                            | malformed (an active ORDELO_WA row with a non-canonical id: fail closed)
--                 ordelo_wa_thread_current:  active (+ thread_id) | none | invalid
--                 ordelo_wa_thread_close:    closed | not_active (+ thread_id)
--               created -> active (each qualifying inbound turn touches last_access_dtts) -> closed. A closed thread is
--                 never reopened: the next turn creates a new one.
-- CALLED BY     ordelo_wa_thread_for_turn, ordelo_wa_thread_current, ordelo_wa_thread_close:
--                 restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/conversation.py: ConversationStore
--                 (_allocate(), _current(), close()), over the peer's psycopg pool (PgSetting.get_pool).
-- PYTHON MODEL  restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/conversation.py (Turn)
-- SECURITY      Both functions: REVOKE ALL FROM PUBLIC, anon, authenticated, service_role. Only the owner role used by the
--                 peer's direct DSN executes them. No REST exposure.
-- TESTS         tests/sql/test_ordelo_wa_threads_sql.py
--               restaurant-agents apps/ordelo_agg/tests/test_conversation.py
-- GOTCHAS       The recipient is the exact 7-15 digit WhatsApp id, stored as text; no country or length rule beyond that.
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
