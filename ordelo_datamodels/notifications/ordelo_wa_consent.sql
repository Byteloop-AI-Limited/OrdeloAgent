-- =============================================================================================
-- ordelo_datamodels/notifications/ordelo_wa_consent.sql
-- Ordelo WhatsApp marketing consent (Ordelo brand, not a restaurant), STOP suppression and the one-use Yes/No prompt.
-- =============================================================================================
-- LIVE CHECK    New in the conversational release (plans/ordelo-wa-conversation/marketing-consent.md, ADR-0028).
--               Applied to live 7 Dec 2026.
-- OBJECTS       table  ordelo_wa_marketing_consent       one row per exact 7-15 digit sender: choice, STOP, pending prompt.
--               fn     ordelo_wa_dual_stop(p_sender text) -> jsonb
--                   Bare STOP: suppress Ordelo marketing and stop every live order-progress subscription, atomically.
--               fn     ordelo_wa_marketing_withdraw(p_sender text) -> jsonb
--                   "No more offers": suppress Ordelo marketing only; order updates, receipts and tracking untouched.
--               fn     ordelo_wa_consent_due(p_sender text) -> jsonb
--                   Whether an idle close may ask (due) or must close without a card (suppressed/settled/cooldown).
--               fn     ordelo_wa_consent_issue(p_sender, p_thread_id, p_yes_hash, p_no_hash, p_ttl_minutes) -> jsonb
--                   Record a new prompt for the chat's exact active thread (supersedes any earlier prompt).
--               fn     ordelo_wa_consent_sent(p_sender text, p_generation bigint, p_message_id text) -> boolean
--                   Bind the provider message id of the prompt actually sent (the callback context must match it).
--               fn     ordelo_wa_consent_choose(p_sender text, p_token_hash bytea, p_context_id text) -> jsonb
--                   A tapped button: store Yes/No and close exactly the prompt's original thread, or 'stale'.
-- REQUIRES      notifications/ordelo_wa_progress.sql (ordelo_wa_subscription); restaurant-agents public.thread.
--               agent_threads/ordelo_wa_threads.sql (applied after this file) clears a pending prompt on new activity.
-- HOW TO RUN    Supabase SQL editor, whole file, one transaction. Idempotent. New table only.
-- SIDE EFFECTS  none when applied.
-- HOW IT FITS   Bare STOP -> peer Progress.reply("stop") -> ordelo_wa_dual_stop (REST, service_role). Legacy: kept for
--                 already-issued STOP cards (retire-stop-plan.md step 2.3); no new STOP cards are issued.
--               Marketing withdrawal ("no more offers") -> peer withdraw_marketing tool -> Progress.withdraw_marketing()
--                 -> ordelo_wa_marketing_withdraw (REST, service_role), no confirmation card, ack after the write.
--               Idle close (later slice) -> ordelo_wa_consent_due -> ordelo_wa_consent_issue -> peer sends the Yes/No card
--                 -> ordelo_wa_consent_sent. Tap -> pywa CallbackButtonHandler -> peer consent.ConsentCallback ->
--                 ConversationStore.consent() -> ordelo_wa_consent_choose and the deterministic close event on the same
--                 connection, one transaction; the acknowledgement is sent only after commit.
--               Every function takes pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || sender, 0)), the
--                 same lock as the thread allocator, so STOP, a tap and a new inbound turn are serialised per chat.
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, ...})
--                 ordelo_wa_dual_stop:      stopped (+ subscriptions: n stopped now) | invalid
--                 ordelo_wa_marketing_withdraw: withdrawn (+ already: suppressed before this call) | invalid
--                 ordelo_wa_consent_due:    due | suppressed | settled | cooldown_no | cooldown_attempt | invalid
--                 ordelo_wa_consent_issue:  issued (+ generation) | no_thread | suppressed | settled | cooldown_no |
--                                           cooldown_attempt | invalid
--                 ordelo_wa_consent_choose: yes | no (+ thread_id closed) | stale | invalid
--               choice: NULL (never answered) -> true | false (decided_at). A No re-asks after 30 days; an unanswered
--                 prompt suppresses asking for 30 days from the attempt. STOP sets suppressed_at, which never expires and
--                 overrides an earlier Yes. Silence, purchases, invitations and order proof never write a choice.
--               prompt: issued (generation n) -> consumed by the first valid tap | superseded (new prompt, new inbound
--                 activity, STOP) | expired (prompt_expires_at). Every change bumps generation.
-- CALLED BY     ordelo_wa_dual_stop: restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py Progress.reply().
--               ordelo_wa_marketing_withdraw: restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/progress.py
--                 Progress.withdraw_marketing().
--               ordelo_wa_consent_due, _issue, _sent, _choose: restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/
--                 conversation.py ConversationStore (consent_due(), consent_issue(), consent_sent(), consent()),
--                 over the peer's direct pool.
-- PYTHON MODEL  restaurant-agents apps/ordelo_agg/src/ordelo_wa_agent/consent.py (ConsentData)
-- SECURITY      RLS on, no policies; table revoked from PUBLIC, anon, authenticated, service_role. ordelo_wa_dual_stop:
--                 SECURITY DEFINER, service_role only (the peer's REST client, like ordelo_wa_stop); likewise
--                 ordelo_wa_marketing_withdraw. The consent
--                 functions: owner only (the peer's direct DSN). Only token hashes are stored.
-- TESTS         tests/sql/test_ordelo_wa_consent_sql.py; restaurant-agents apps/ordelo_agg/tests/test_consent.py
-- GOTCHAS       No restaurant, customer_master or cust_rest_map row is read or written: a restaurant Yes gives no Ordelo
--                 permission and an Ordelo choice changes no restaurant preference.
--               'unsubscribe', 'stop updates', 'cancel updates' stay order-progress-only (ordelo_wa_stop), per ADR-0028.
-- SEE ALSO      notifications/ordelo_wa_progress.sql; agent_threads/ordelo_wa_threads.sql;
--               plans/ordelo-wa-conversation/marketing-consent.md
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_marketing_consent (
    sender text PRIMARY KEY CHECK (sender ~ '^[1-9][0-9]{6,14}$'),
    choice boolean,
    decided_at timestamptz,
    copy_version text,
    suppressed_at timestamptz,
    generation bigint NOT NULL DEFAULT 0,
    prompt_yes_hash bytea,
    prompt_no_hash bytea,
    prompt_thread_id text,
    prompt_expires_at timestamptz,
    prompt_message_id text,
    prompt_attempted_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ordelo_wa_consent_decision CHECK ((choice IS NULL) = (decided_at IS NULL)),
    CONSTRAINT ordelo_wa_consent_prompt CHECK (
        (prompt_yes_hash IS NULL) = (prompt_no_hash IS NULL)
        AND (prompt_yes_hash IS NULL) = (prompt_thread_id IS NULL)
        AND (prompt_yes_hash IS NULL) = (prompt_expires_at IS NULL))
);

ALTER TABLE public.ordelo_wa_marketing_consent ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.ordelo_wa_marketing_consent FROM PUBLIC, anon, authenticated, service_role;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_dual_stop(p_sender text) -> jsonb
--   Bare STOP. One transaction: marketing suppressed (kept from the first STOP), any pending prompt invalidated, and
--   every live order-progress subscription of this chat stopped (the ordelo_wa_stop semantics).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_dual_stop (p_sender text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_stopped integer;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_sender, 0));
    INSERT INTO public.ordelo_wa_marketing_consent AS c (sender, suppressed_at, generation)
        VALUES (p_sender, now(), 1)
    ON CONFLICT (sender)
        DO UPDATE SET
            suppressed_at = coalesce(c.suppressed_at, now()), generation = c.generation + 1, prompt_yes_hash = NULL,
            prompt_no_hash = NULL, prompt_thread_id = NULL, prompt_expires_at = NULL, prompt_message_id = NULL,
            updated_at = now();
    UPDATE
        public.ordelo_wa_subscription
    SET
        stopped_at = now()
    WHERE
        destination = p_sender
        AND stopped_at IS NULL;
    GET DIAGNOSTICS v_stopped = ROW_COUNT;
    RETURN jsonb_build_object('result', 'stopped', 'subscriptions', v_stopped);
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_marketing_withdraw(p_sender text) -> jsonb
--   Marketing-only withdrawal. Same sender lock and prompt invalidation as dual STOP, but no subscription is touched,
--   so order updates, receipts and tracking keep working. Idempotent: suppressed_at keeps its first timestamp.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_marketing_withdraw (p_sender text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_already boolean;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_sender, 0));
    SELECT
        suppressed_at IS NOT NULL INTO v_already
    FROM
        public.ordelo_wa_marketing_consent
    WHERE
        sender = p_sender;
    INSERT INTO public.ordelo_wa_marketing_consent AS c (sender, suppressed_at, generation)
        VALUES (p_sender, now(), 1)
    ON CONFLICT (sender)
        DO UPDATE SET
            suppressed_at = coalesce(c.suppressed_at, now()), generation = c.generation + 1, prompt_yes_hash = NULL,
            prompt_no_hash = NULL, prompt_thread_id = NULL, prompt_expires_at = NULL, prompt_message_id = NULL,
            updated_at = now();
    RETURN jsonb_build_object('result', 'withdrawn', 'already', coalesce(v_already, FALSE));
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_consent_due(p_sender text) -> jsonb
--   suppressed (STOP) > settled (Yes) > cooldown_no (No within 30 days) > cooldown_attempt (asked within 30 days)
--   > due. Read-only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_consent_due (p_sender text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        CASE WHEN p_sender IS NULL
            OR p_sender !~ '^[1-9][0-9]{6,14}$' THEN
            jsonb_build_object('result', 'invalid')
        ELSE
            jsonb_build_object('result', coalesce((
                    SELECT
                        CASE WHEN c.suppressed_at IS NOT NULL THEN
                            'suppressed'
                        WHEN c.choice IS TRUE THEN
                            'settled'
                        WHEN c.choice IS FALSE
                            AND c.decided_at > now() - interval '30 days' THEN
                            'cooldown_no'
                        WHEN c.prompt_attempted_at > now() - interval '30 days' THEN
                            'cooldown_attempt'
                        ELSE
                            'due'
                        END
                    FROM public.ordelo_wa_marketing_consent AS c
                    WHERE
                        c.sender = p_sender), 'due'))
        END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_consent_issue(p_sender, p_thread_id, p_yes_hash, p_no_hash, p_ttl_minutes) -> jsonb
--   Under the chat lock: the thread must be the chat's active ORDELO_WA thread and a prompt must be due. Stores both
--   token hashes, the thread, the deadline and the attempt time; bumps generation (supersedes any earlier prompt).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_consent_issue (p_sender text, p_thread_id text, p_yes_hash bytea, p_no_hash bytea, p_ttl_minutes integer DEFAULT 60)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    v_due text;
    v_generation bigint;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$' OR p_yes_hash IS NULL OR p_no_hash IS NULL OR p_yes_hash = p_no_hash OR length(p_yes_hash) <> 32 OR length(p_no_hash) <> 32 OR coalesce(p_ttl_minutes, 0) NOT BETWEEN 1 AND 1440 THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_sender, 0));
    IF NOT EXISTS (
        SELECT
            1
        FROM
            public.thread AS t
        WHERE
            t.thread_id = p_thread_id
            AND t.agent = 'ORDELO_WA'
            AND t.recipient = p_sender
            AND t.is_active IS TRUE) THEN
    RETURN jsonb_build_object('result', 'no_thread');
END IF;
    v_due := public.ordelo_wa_consent_due (p_sender) ->> 'result';
    IF v_due <> 'due' THEN
        RETURN jsonb_build_object('result', v_due);
    END IF;
    INSERT INTO public.ordelo_wa_marketing_consent AS c (sender, generation, prompt_yes_hash, prompt_no_hash, prompt_thread_id, prompt_expires_at, prompt_attempted_at)
        VALUES (p_sender, 1, p_yes_hash, p_no_hash, p_thread_id, now() + make_interval(mins => p_ttl_minutes), now())
    ON CONFLICT (sender)
        DO UPDATE SET
            generation = c.generation + 1, prompt_yes_hash = excluded.prompt_yes_hash, prompt_no_hash = excluded.prompt_no_hash,
            prompt_thread_id = excluded.prompt_thread_id, prompt_expires_at = excluded.prompt_expires_at,
            prompt_message_id = NULL, prompt_attempted_at = excluded.prompt_attempted_at, updated_at = now()
        RETURNING
            generation INTO v_generation;
    RETURN jsonb_build_object('result', 'issued', 'generation', v_generation);
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_consent_sent(p_sender text, p_generation bigint, p_message_id text) -> boolean
--   After the provider accepted the card: bind its message id to that exact generation (false if superseded).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_consent_sent (p_sender text, p_generation bigint, p_message_id text)
    RETURNS boolean
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    IF p_message_id IS NULL OR length(p_message_id) NOT BETWEEN 1 AND 256 THEN
        RETURN FALSE;
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_sender, 0));
    UPDATE
        public.ordelo_wa_marketing_consent
    SET
        prompt_message_id = p_message_id,
        updated_at = now()
    WHERE
        sender = p_sender
        AND generation = p_generation
        AND prompt_yes_hash IS NOT NULL
        AND prompt_message_id IS NULL;
    RETURN FOUND;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_consent_choose(p_sender text, p_token_hash bytea, p_context_id text) -> jsonb
--   The first valid tap on the current prompt: the token hash selects Yes or No (a forged choice cannot match), the
--   prompt must be live, the original thread still the chat's active one, no STOP since, and the callback's context
--   must be the sent card when its id is known. Stores the choice, consumes the prompt and closes that thread.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_consent_choose (p_sender text, p_token_hash bytea, p_context_id text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    c public.ordelo_wa_marketing_consent%ROWTYPE;
    v_choice boolean;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$' OR p_token_hash IS NULL OR length(p_token_hash) <> 32 THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_thread:' || p_sender, 0));
    SELECT
        * INTO c
    FROM
        public.ordelo_wa_marketing_consent
    WHERE
        sender = p_sender
    FOR UPDATE;
    IF NOT FOUND OR c.prompt_yes_hash IS NULL OR c.suppressed_at IS NOT NULL OR c.prompt_expires_at <= now() THEN
        RETURN jsonb_build_object('result', 'stale');
    END IF;
    IF p_token_hash = c.prompt_yes_hash THEN
        v_choice := TRUE;
    ELSIF p_token_hash = c.prompt_no_hash THEN
        v_choice := FALSE;
    ELSE
        RETURN jsonb_build_object('result', 'stale');
    END IF;
    IF c.prompt_message_id IS NOT NULL AND c.prompt_message_id IS DISTINCT FROM p_context_id THEN
        RETURN jsonb_build_object('result', 'stale');
    END IF;
    UPDATE
        public.thread
    SET
        is_active = FALSE
    WHERE
        thread_id = c.prompt_thread_id
        AND agent = 'ORDELO_WA'
        AND recipient = p_sender
        AND is_active IS TRUE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'stale');
    END IF;
    UPDATE
        public.ordelo_wa_marketing_consent
    SET
        choice = v_choice,
        decided_at = now(),
        copy_version = 'ordelo-wa-consent-v1',
        generation = generation + 1,
        prompt_yes_hash = NULL,
        prompt_no_hash = NULL,
        prompt_thread_id = NULL,
        prompt_expires_at = NULL,
        prompt_message_id = NULL,
        updated_at = now()
    WHERE
        sender = p_sender;
    RETURN jsonb_build_object('result', CASE WHEN v_choice THEN 'yes' ELSE 'no' END, 'thread_id', c.prompt_thread_id);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_dual_stop (text), public.ordelo_wa_marketing_withdraw (text), public.ordelo_wa_consent_due (text), public.ordelo_wa_consent_issue (text, text, bytea, bytea, integer), public.ordelo_wa_consent_sent (text, bigint, text), public.ordelo_wa_consent_choose (text, bytea, text) FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_dual_stop (text) TO service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_marketing_withdraw (text) TO service_role;

COMMENT ON TABLE public.ordelo_wa_marketing_consent IS 'Ordelo-brand WhatsApp marketing choice, STOP suppression and the pending one-use Yes/No prompt, per sender.';

COMMENT ON FUNCTION public.ordelo_wa_dual_stop (p_sender text) IS 'Bare STOP: suppress Ordelo marketing and stop all live order-progress subscriptions, atomically.';

COMMENT ON FUNCTION public.ordelo_wa_marketing_withdraw (p_sender text) IS 'No more offers: suppress Ordelo marketing only; order subscriptions untouched.';

COMMENT ON FUNCTION public.ordelo_wa_consent_due (p_sender text) IS 'Whether an idle close may ask for marketing consent.';

COMMENT ON FUNCTION public.ordelo_wa_consent_issue (p_sender text, p_thread_id text, p_yes_hash bytea, p_no_hash bytea, p_ttl_minutes integer) IS 'Record a one-use Yes/No prompt for the chat''s exact active thread.';

COMMENT ON FUNCTION public.ordelo_wa_consent_sent (p_sender text, p_generation bigint, p_message_id text) IS 'Bind the sent card''s provider message id to its prompt generation.';

COMMENT ON FUNCTION public.ordelo_wa_consent_choose (p_sender text, p_token_hash bytea, p_context_id text) IS 'Store a tapped Yes/No and close exactly the prompt''s original thread, or stale.';
