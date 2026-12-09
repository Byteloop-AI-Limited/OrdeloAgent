-- =============================================================================================
-- ordelo_datamodels/telegram/t_surveys.sql
-- Telegram surveys: a list of messages sent to recipients at once, tap-to-answer questions, first tap final.
-- =============================================================================================
-- LIVE CHECK    applied to live 9 Dec 2026 (2 tables, 11 functions; RLS on, service_role only). drift_check pending (local scratch Postgres lacks pgvector).
-- OBJECTS       table  t_survey
--                   One survey: slug, bot, audience, definition jsonb, closes_at / closed_at.
--               table  t_survey_recipient
--                   One row per survey recipient: Telegram ids, send state, message ids and answers.
--               fn     t_survey_upsert(p_slug text, p_bot_key text, p_audience text, p_definition jsonb, p_closes_at timestamptz, p_created_by text) -> jsonb
--                   Create or update a survey after validating its definition.
--               fn     t_survey_add_recipients(p_survey_id integer, p_recipient_refs text[]) -> jsonb
--                   Register recipients (riders) from rider_master; never updates an existing row.
--               fn     t_survey_pending(p_survey_id integer) -> jsonb
--                   The definition and the recipients still to be sent.
--               fn     t_survey_mark_sent(p_survey_id integer, p_recipient_ref text, p_message_ids jsonb) -> jsonb
--                   Record a completed send.
--               fn     t_survey_mark_failed(p_survey_id integer, p_recipient_ref text, p_error text, p_message_ids jsonb) -> jsonb
--                   Record a failed (possibly partial) send.
--               fn     t_survey_retry_failed(p_survey_id integer) -> jsonb
--                   Put failed recipients back to pending.
--               fn     t_survey_respond(p_survey_id integer, p_tuid bigint, p_qid text, p_opt text) -> jsonb
--                   Record a button tap; the first tap per question is final.
--               fn     t_survey_remind_targets(p_survey_id integer) -> jsonb
--                   Sent recipients with at least one unanswered question.
--               fn     t_survey_mark_reminded(p_survey_id integer, p_recipient_ref text, p_message_ids jsonb) -> jsonb
--                   Record a reminder send.
--               fn     t_survey_close(p_survey_id integer) -> jsonb
--                   Close a survey now.
--               fn     t_survey_report(p_slug text) -> jsonb
--                   Counts and one row per recipient for the operator.
-- REQUIRES      core/rider_master.sql (rider_id, rider_name, tuid, tcid)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: IF NOT EXISTS / CREATE OR REPLACE. No BEGIN/COMMIT.
-- SIDE EFFECTS  creates two empty tables and eleven functions; nothing is sent.
-- HOW IT FITS   scripts/send_survey.py FILE --send -> t_survey_upsert -> t_survey_add_recipients -> t_survey_pending -> the bot
--                 sends every message to each recipient -> t_survey_mark_sent | t_survey_mark_failed.
--               Rider taps a SurveyTap button -> t_survey_respond (row-locks the recipient, so two taps cannot both record).
--               --remind -> t_survey_remind_targets -> t_survey_mark_reminded.   --close -> t_survey_close.   --report -> t_survey_report.
--               Only audience 'rider' on bot_key 'rider' is implemented; the columns allow 'restaurant_admin' / 'rest_admin' later.
--               definition = {"messages": [{"id", "text", "options"?: [{"key", "label"}]}], "reminder_text"}; a message with
--                 options is a question and its id is the qid. Ids and option keys match ^[a-z0-9]{1,8}$, 1-6 options.
-- LIFECYCLE     survey: open -> closed (closed_at set, or closes_at passed). recipient: pending -> sent | failed (-> pending by
--                 t_survey_retry_failed). A question: unanswered -> answered (final).
--               RESULT VOCABULARY (jsonb {result, ...})
--                 upsert: created | updated | unchanged | definition_locked | invalid_definition (+ error) | unsupported_audience
--                 add_recipients: ok | unknown_survey | closed (+ added, existing, not_linked, unknown, duplicate_tuid)
--                 pending / remind_targets: ok | unknown_survey | closed
--                 mark_sent / mark_failed: ok | unknown_recipient | not_pending      mark_reminded: ok | unknown_recipient
--                 retry_failed: ok | unknown_survey      close: closed | already_closed | unknown_survey      report: ok | unknown_survey
--                 respond: recorded | already_answered | closed | not_recipient | unknown_survey | unknown_question | unknown_option
-- CALLED BY     all functions:
--                 python    channels/telegram/surveys.py: upsert_survey(), add_recipients(), pending_recipients(), mark_sent(),
--                           mark_failed(), retry_failed(), record_response(), remind_targets(), mark_reminded(), close_survey(),
--                           survey_report()
--                           (from scripts/send_survey.py, the survey sender and the rider router's SurveyTap handler)
-- PYTHON MODEL  channels/telegram/surveys.py (UpsertOutcome, RegisterOutcome, Batch, Recipient, ResponseOutcome, Report)
-- SECURITY      RLS on both tables; PUBLIC, anon and authenticated revoked; service role only (client_ordelo_service).
-- TESTS         tests/sql/test_t_surveys_sql.py
--               tests/channels/telegram/test_surveys.py
-- GOTCHAS       t_survey_retry_failed puts failed rows back to pending and the next send resends ALL messages of the survey to those
--               riders (message_ids of the partial send are merged, but nothing resumes). t_survey_add_recipients puts a ref whose
--               tuid another recipient already holds in duplicate_tuid (not registered) instead of calling it existing.
--               Text, label and reminder_text need a non-whitespace char (~ '\S'); ids and keys fullmatch ^[a-z0-9]{1,8}$;
--               reminder_text may be absent or JSON null. channels/telegram/survey_definition.py applies the same rules.
--               No purge: rows are the audit trail. A survey is closed when closed_at IS NOT NULL or closes_at <= now(); a tap on a
--               closed survey records nothing, but an already-answered tap still reports the stored answer. Only the sender
--               (a send_state of pending) may change a definition: once anything was sent the definition is locked.
-- SEE ALSO      core/rider_master.sql
--               telegram/t_rider_invites.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table t_survey
--   One survey. definition holds {"messages": [...], "reminder_text": "..."} (no slug, no recipients).
--   Closed when closed_at IS NOT NULL or closes_at <= now().
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.t_survey (
    survey_id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{2,63}$'),
    bot_key text NOT NULL CHECK (bot_key IN ('rider', 'rest_admin')),
    audience text NOT NULL CHECK (audience IN ('rider', 'restaurant_admin')),
    definition jsonb NOT NULL CHECK (jsonb_typeof(definition) = 'object'),
    closes_at timestamptz, -- NULL = no deadline
    closed_at timestamptz, -- set by t_survey_close
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz
);

-- ---------------------------------------------------------------------------------------------
-- table t_survey_recipient
--   One row per (survey, recipient). tuid / tcid are copied from rider_master at registration.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.t_survey_recipient (
    survey_id integer NOT NULL REFERENCES public.t_survey (survey_id) ON DELETE CASCADE,
    recipient_ref text NOT NULL, -- rider_master.rider_id for audience 'rider'
    tuid bigint NOT NULL, -- Telegram user id: authorises a tap
    tcid bigint NOT NULL, -- Telegram chat id: where the messages go
    send_state text NOT NULL DEFAULT 'pending' CHECK (send_state IN ('pending', 'sent', 'failed')),
    send_error text, -- short reason when failed
    message_ids jsonb NOT NULL DEFAULT '{}' ::jsonb, -- {"m1": 101, "q1": 102, "r1": 150, "q1#2": 151}
    answers jsonb NOT NULL DEFAULT '{}' ::jsonb, -- {"q1": {"opt": "y", "at": "<timestamptz>"}}
    registered_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    first_responded_at timestamptz,
    reminded_at timestamptz,
    reminder_count integer NOT NULL DEFAULT 0,
    PRIMARY KEY (survey_id, recipient_ref),
    UNIQUE (survey_id, tuid)
);

ALTER TABLE public.t_survey ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.t_survey_recipient ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.t_survey, public.t_survey_recipient FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.t_survey, public.t_survey_recipient TO service_role;
COMMENT ON TABLE public.t_survey IS 'Telegram survey: definition (messages, questions), optional deadline, closed_at. Only audience rider on bot rider is implemented.';
COMMENT ON TABLE public.t_survey_recipient IS 'Survey recipient: Telegram ids, send state, Telegram message ids and answers (first tap per question is final).';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_upsert(p_slug, p_bot_key, p_audience, p_definition, p_closes_at, p_created_by) -> jsonb
--   Create or update a survey by slug.
--   Returns {result, survey_id?, error?}: 'created' | 'updated' | 'unchanged' | 'definition_locked' (the definition differs and a
--     recipient is no longer pending; closes_at is still updated) | 'invalid_definition' (+ error text) | 'unsupported_audience'
--     (anything except bot rider / audience rider).
--   Data: takes advisory lock (81072, hashtext(slug)); reads and writes t_survey; reads t_survey_recipient.
--   Why: the operator re-runs the same file; the first send freezes the wording so every rider saw the same questions.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_upsert (p_slug text, p_bot_key text, p_audience text, p_definition jsonb, p_closes_at timestamptz, p_created_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_msgs jsonb;
    v_msg jsonb;
    v_opt jsonb;
    v_ids text[] := '{}';
    v_keys text[];
    v_row t_survey%ROWTYPE;
    v_id integer;
BEGIN
    IF p_bot_key IS DISTINCT FROM 'rider' OR p_audience IS DISTINCT FROM 'rider' THEN
        RETURN jsonb_build_object('result', 'unsupported_audience');
    END IF;
    IF p_slug IS NULL OR p_slug !~ '^[a-z0-9][a-z0-9-]{2,63}$' THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'slug must match ^[a-z0-9][a-z0-9-]{2,63}$');
    END IF;
    IF p_definition IS NULL OR jsonb_typeof(p_definition) <> 'object' THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'definition must be an object');
    END IF;
    v_msgs := p_definition -> 'messages';
    IF v_msgs IS NULL OR jsonb_typeof(v_msgs) <> 'array' OR jsonb_array_length(v_msgs) = 0 THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'messages must be a non-empty array');
    END IF;
    IF p_definition ? 'reminder_text' AND jsonb_typeof(p_definition -> 'reminder_text') <> 'null' AND (jsonb_typeof(p_definition -> 'reminder_text') <> 'string' OR (p_definition ->> 'reminder_text') !~ '\S') THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'reminder_text must be non-empty text or omitted');
    END IF;
    FOR v_msg IN
    SELECT *
    FROM jsonb_array_elements(v_msgs)
    LOOP
        IF jsonb_typeof(v_msg) <> 'object' THEN
            RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'each message must be an object');
        END IF;
        IF jsonb_typeof(v_msg -> 'id') IS DISTINCT FROM 'string' OR (v_msg ->> 'id') !~ '^[a-z0-9]{1,8}$' THEN
            RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'message id must match ^[a-z0-9]{1,8}$');
        END IF;
        IF (v_msg ->> 'id') = ANY (v_ids) THEN
            RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'duplicate message id ' || (v_msg ->> 'id'));
        END IF;
        v_ids := v_ids || (v_msg ->> 'id');
        IF jsonb_typeof(v_msg -> 'text') IS DISTINCT FROM 'string' OR (v_msg ->> 'text') !~ '\S' THEN
            RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'message ' || (v_msg ->> 'id') || ' needs non-empty text');
        END IF;
        IF v_msg ? 'options' THEN
            IF jsonb_typeof(v_msg -> 'options') <> 'array' OR jsonb_array_length(v_msg -> 'options') NOT BETWEEN 1 AND 6 THEN
                RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'message ' || (v_msg ->> 'id') || ' needs 1-6 options');
            END IF;
            v_keys := '{}';
            FOR v_opt IN
            SELECT *
            FROM jsonb_array_elements(v_msg -> 'options')
            LOOP
                IF jsonb_typeof(v_opt) <> 'object' OR jsonb_typeof(v_opt -> 'key') IS DISTINCT FROM 'string' OR (v_opt ->> 'key') !~ '^[a-z0-9]{1,8}$' THEN
                    RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'option key must match ^[a-z0-9]{1,8}$ in ' || (v_msg ->> 'id'));
                END IF;
                IF (v_opt ->> 'key') = ANY (v_keys) THEN
                    RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'duplicate option key ' || (v_opt ->> 'key') || ' in ' || (v_msg ->> 'id'));
                END IF;
                v_keys := v_keys || (v_opt ->> 'key');
                IF jsonb_typeof(v_opt -> 'label') IS DISTINCT FROM 'string' OR (v_opt ->> 'label') !~ '\S' THEN
                    RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'option ' || (v_opt ->> 'key') || ' in ' || (v_msg ->> 'id') || ' needs a label');
                END IF;
            END LOOP;
        END IF;
    END LOOP;

    PERFORM pg_advisory_xact_lock(81072, hashtext(p_slug));
    SELECT * INTO v_row
    FROM t_survey
    WHERE slug = p_slug
    FOR UPDATE;
    IF NOT FOUND THEN
        INSERT INTO t_survey (slug, bot_key, audience, definition, closes_at, created_by)
            VALUES (p_slug, p_bot_key, p_audience, p_definition, p_closes_at, p_created_by)
        RETURNING survey_id INTO v_id;
        RETURN jsonb_build_object('result', 'created', 'survey_id', v_id);
    END IF;
    IF v_row.definition IS DISTINCT FROM p_definition THEN
        IF EXISTS (
            SELECT 1
            FROM t_survey_recipient
            WHERE survey_id = v_row.survey_id
                AND send_state <> 'pending') THEN
            IF v_row.closes_at IS DISTINCT FROM p_closes_at THEN
                UPDATE t_survey
                SET closes_at = p_closes_at, updated_at = now()
                WHERE survey_id = v_row.survey_id;
            END IF;
            RETURN jsonb_build_object('result', 'definition_locked', 'survey_id', v_row.survey_id);
        END IF;
        UPDATE t_survey
        SET definition = p_definition, closes_at = p_closes_at, updated_at = now()
        WHERE survey_id = v_row.survey_id;
        RETURN jsonb_build_object('result', 'updated', 'survey_id', v_row.survey_id);
    END IF;
    IF v_row.closes_at IS DISTINCT FROM p_closes_at THEN
        UPDATE t_survey
        SET closes_at = p_closes_at, updated_at = now()
        WHERE survey_id = v_row.survey_id;
        RETURN jsonb_build_object('result', 'updated', 'survey_id', v_row.survey_id);
    END IF;
    RETURN jsonb_build_object('result', 'unchanged', 'survey_id', v_row.survey_id);
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_upsert (text, text, text, jsonb, timestamptz, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_upsert (text, text, text, jsonb, timestamptz, text) TO service_role;
COMMENT ON FUNCTION public.t_survey_upsert (text, text, text, jsonb, timestamptz, text) IS 'Create or update a survey by slug after validating the definition; the definition locks once anything was sent.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_add_recipients(p_survey_id, p_recipient_refs text[]) -> jsonb
--   Register riders as recipients. Never updates an existing row. Duplicates in the input are ignored.
--   Returns {result: 'ok' | 'unknown_survey' | 'closed', added, existing, not_linked, unknown} (arrays of refs):
--     unknown = no rider_master row; not_linked = tuid or tcid NULL; existing = this ref is already registered;
--     duplicate_tuid = the rider's tuid already belongs to ANOTHER recipient of this survey (two rider ids share a Telegram
--     user, so UNIQUE (survey_id, tuid) would drop it): not registered, the operator must fix rider_master.
--   Data: reads t_survey, rider_master; inserts t_survey_recipient ON CONFLICT (survey_id, recipient_ref) DO NOTHING.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_add_recipients (p_survey_id integer, p_recipient_refs text[])
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_survey t_survey%ROWTYPE;
    v_ref text;
    v_rider rider_master%ROWTYPE;
    v_added text[] := '{}';
    v_existing text[] := '{}';
    v_not_linked text[] := '{}';
    v_unknown text[] := '{}';
    v_dup text[] := '{}';
    v_n integer;
BEGIN
    SELECT * INTO v_survey
    FROM t_survey
    WHERE survey_id = p_survey_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    IF v_survey.closed_at IS NOT NULL OR (v_survey.closes_at IS NOT NULL AND v_survey.closes_at <= now()) THEN
        RETURN jsonb_build_object('result', 'closed', 'added', '[]'::jsonb, 'existing', '[]'::jsonb, 'not_linked', '[]'::jsonb, 'unknown', '[]'::jsonb, 'duplicate_tuid', '[]'::jsonb);
    END IF;
    FOR v_ref IN
    SELECT DISTINCT r
    FROM unnest(coalesce(p_recipient_refs, '{}')) AS r
    ORDER BY 1
    LOOP
        SELECT * INTO v_rider
        FROM rider_master
        WHERE rider_id = v_ref;
        IF NOT FOUND THEN
            v_unknown := v_unknown || v_ref;
        ELSIF v_rider.tuid IS NULL OR v_rider.tcid IS NULL THEN
            v_not_linked := v_not_linked || v_ref;
        ELSIF EXISTS (
            SELECT 1
            FROM t_survey_recipient
            WHERE survey_id = p_survey_id
                AND tuid = v_rider.tuid
                AND recipient_ref <> v_ref) THEN
            v_dup := v_dup || v_ref;
        ELSE
            INSERT INTO t_survey_recipient (survey_id, recipient_ref, tuid, tcid)
                VALUES (p_survey_id, v_ref, v_rider.tuid, v_rider.tcid)
            ON CONFLICT (survey_id, recipient_ref)
                DO NOTHING;
            GET DIAGNOSTICS v_n = ROW_COUNT;
            IF v_n = 1 THEN
                v_added := v_added || v_ref;
            ELSE
                v_existing := v_existing || v_ref;
            END IF;
        END IF;
    END LOOP;
    RETURN jsonb_build_object('result', 'ok', 'added', to_jsonb(v_added), 'existing', to_jsonb(v_existing), 'not_linked', to_jsonb(v_not_linked), 'unknown', to_jsonb(v_unknown), 'duplicate_tuid', to_jsonb(v_dup));
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_add_recipients (integer, text[]) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_add_recipients (integer, text[]) TO service_role;
COMMENT ON FUNCTION public.t_survey_add_recipients (integer, text[]) IS 'Register riders as survey recipients and classify each ref as added, existing, not_linked or unknown.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_pending(p_survey_id) -> jsonb
--   Returns {result: 'ok' | 'unknown_survey' | 'closed', survey_id, definition, recipients: [{recipient_ref, tuid, tcid}]}
--   for recipients with send_state 'pending', ordered by recipient_ref. Read-only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_pending (p_survey_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_survey t_survey%ROWTYPE;
BEGIN
    SELECT * INTO v_survey
    FROM t_survey
    WHERE survey_id = p_survey_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    IF v_survey.closed_at IS NOT NULL OR (v_survey.closes_at IS NOT NULL AND v_survey.closes_at <= now()) THEN
        RETURN jsonb_build_object('result', 'closed', 'survey_id', p_survey_id);
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'survey_id', p_survey_id, 'definition', v_survey.definition, 'recipients', coalesce((
            SELECT jsonb_agg(jsonb_build_object('recipient_ref', recipient_ref, 'tuid', tuid, 'tcid', tcid) ORDER BY recipient_ref)
            FROM t_survey_recipient
            WHERE survey_id = p_survey_id
                AND send_state = 'pending'), '[]'::jsonb));
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_pending (integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_pending (integer) TO service_role;
COMMENT ON FUNCTION public.t_survey_pending (integer) IS 'The survey definition and its recipients still pending a send.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_mark_sent(p_survey_id, p_recipient_ref, p_message_ids jsonb) -> jsonb
--   Returns {result: 'ok' | 'unknown_recipient' | 'not_pending'}. Sets send_state 'sent', sent_at = now(), merges
--   message_ids and clears send_error. Only a pending row changes.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_mark_sent (p_survey_id integer, p_recipient_ref text, p_message_ids jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_state text;
BEGIN
    SELECT send_state INTO v_state
    FROM t_survey_recipient
    WHERE survey_id = p_survey_id
        AND recipient_ref = p_recipient_ref
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_recipient');
    END IF;
    IF v_state <> 'pending' THEN
        RETURN jsonb_build_object('result', 'not_pending');
    END IF;
    UPDATE t_survey_recipient
    SET send_state = 'sent', sent_at = now(), send_error = NULL, message_ids = message_ids || coalesce(p_message_ids, '{}'::jsonb)
    WHERE survey_id = p_survey_id
        AND recipient_ref = p_recipient_ref;
    RETURN jsonb_build_object('result', 'ok');
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_mark_sent (integer, text, jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_mark_sent (integer, text, jsonb) TO service_role;
COMMENT ON FUNCTION public.t_survey_mark_sent (integer, text, jsonb) IS 'Mark a pending survey recipient as sent and store the Telegram message ids.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_mark_failed(p_survey_id, p_recipient_ref, p_error text, p_message_ids jsonb) -> jsonb
--   Returns {result: 'ok' | 'unknown_recipient' | 'not_pending'}. Sets send_state 'failed', send_error = left(p_error, 500)
--   and merges message_ids (a partial send is recorded). Not retried automatically: see t_survey_retry_failed.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_mark_failed (p_survey_id integer, p_recipient_ref text, p_error text, p_message_ids jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_state text;
BEGIN
    SELECT send_state INTO v_state
    FROM t_survey_recipient
    WHERE survey_id = p_survey_id
        AND recipient_ref = p_recipient_ref
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_recipient');
    END IF;
    IF v_state <> 'pending' THEN
        RETURN jsonb_build_object('result', 'not_pending');
    END IF;
    UPDATE t_survey_recipient
    SET send_state = 'failed', send_error = left(p_error, 500), message_ids = message_ids || coalesce(p_message_ids, '{}'::jsonb)
    WHERE survey_id = p_survey_id
        AND recipient_ref = p_recipient_ref;
    RETURN jsonb_build_object('result', 'ok');
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_mark_failed (integer, text, text, jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_mark_failed (integer, text, text, jsonb) TO service_role;
COMMENT ON FUNCTION public.t_survey_mark_failed (integer, text, text, jsonb) IS 'Mark a pending survey recipient as failed with a short error and any partially sent message ids.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_retry_failed(p_survey_id) -> jsonb
--   Returns {result: 'ok' | 'unknown_survey', reset}: failed recipients go back to pending and send_error is cleared.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_retry_failed (p_survey_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_n integer;
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM t_survey
        WHERE survey_id = p_survey_id) THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    UPDATE t_survey_recipient
    SET send_state = 'pending', send_error = NULL
    WHERE survey_id = p_survey_id
        AND send_state = 'failed';
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RETURN jsonb_build_object('result', 'ok', 'reset', v_n);
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_retry_failed (integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_retry_failed (integer) TO service_role;
COMMENT ON FUNCTION public.t_survey_retry_failed (integer) IS 'Put failed survey recipients back to pending so the next send retries them.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_respond(p_survey_id, p_tuid, p_qid, p_opt) -> jsonb
--   Record a button tap. The first tap per question is final.
--   Returns {result, qid, opt, label}: 'recorded' | 'already_answered' (opt / label are the STORED answer) | 'closed' |
--     'not_recipient' | 'unknown_survey' | 'unknown_question' | 'unknown_option'.
--   Check order: unknown_survey, not_recipient, already_answered (even if now closed), closed, unknown_question,
--     unknown_option, recorded. Row-locks the recipient (FOR UPDATE) so two concurrent taps cannot both record.
--   Data: reads t_survey; writes t_survey_recipient.answers and first_responded_at.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_respond (p_survey_id integer, p_tuid bigint, p_qid text, p_opt text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_survey t_survey%ROWTYPE;
    v_rec t_survey_recipient%ROWTYPE;
    v_question jsonb;
    v_label text;
    v_stored text;
BEGIN
    SELECT * INTO v_survey
    FROM t_survey
    WHERE survey_id = p_survey_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    SELECT * INTO v_rec
    FROM t_survey_recipient
    WHERE survey_id = p_survey_id
        AND tuid = p_tuid
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_recipient');
    END IF;
    SELECT m INTO v_question
    FROM jsonb_array_elements(v_survey.definition -> 'messages') AS m
    WHERE m ->> 'id' = p_qid
        AND m ? 'options';
    IF v_rec.answers ? p_qid THEN
        v_stored := v_rec.answers -> p_qid ->> 'opt';
        SELECT o ->> 'label' INTO v_label
        FROM jsonb_array_elements(coalesce(v_question -> 'options', '[]'::jsonb)) AS o
        WHERE o ->> 'key' = v_stored;
        RETURN jsonb_build_object('result', 'already_answered', 'qid', p_qid, 'opt', v_stored, 'label', v_label);
    END IF;
    IF v_survey.closed_at IS NOT NULL OR (v_survey.closes_at IS NOT NULL AND v_survey.closes_at <= now()) THEN
        RETURN jsonb_build_object('result', 'closed');
    END IF;
    IF v_question IS NULL THEN
        RETURN jsonb_build_object('result', 'unknown_question', 'qid', p_qid);
    END IF;
    SELECT o ->> 'label' INTO v_label
    FROM jsonb_array_elements(v_question -> 'options') AS o
    WHERE o ->> 'key' = p_opt;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_option', 'qid', p_qid, 'opt', p_opt);
    END IF;
    UPDATE t_survey_recipient
    SET answers = answers || jsonb_build_object(p_qid, jsonb_build_object('opt', p_opt, 'at', now())), first_responded_at = coalesce(first_responded_at, now())
    WHERE survey_id = p_survey_id
        AND recipient_ref = v_rec.recipient_ref;
    RETURN jsonb_build_object('result', 'recorded', 'qid', p_qid, 'opt', p_opt, 'label', v_label);
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_respond (integer, bigint, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_respond (integer, bigint, text, text) TO service_role;
COMMENT ON FUNCTION public.t_survey_respond (integer, bigint, text, text) IS 'Record a survey button tap from a recipient; the first tap per question is final.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_remind_targets(p_survey_id) -> jsonb
--   Returns {result: 'ok' | 'unknown_survey' | 'closed', definition, recipients: [{recipient_ref, tuid, tcid, unanswered: [qid]}]}
--   for recipients with send_state 'sent' and at least one unanswered question (in definition order). Read-only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_remind_targets (p_survey_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_survey t_survey%ROWTYPE;
BEGIN
    SELECT * INTO v_survey
    FROM t_survey
    WHERE survey_id = p_survey_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    IF v_survey.closed_at IS NOT NULL OR (v_survey.closes_at IS NOT NULL AND v_survey.closes_at <= now()) THEN
        RETURN jsonb_build_object('result', 'closed');
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'definition', v_survey.definition, 'recipients', coalesce((
            SELECT jsonb_agg(jsonb_build_object('recipient_ref', x.recipient_ref, 'tuid', x.tuid, 'tcid', x.tcid, 'unanswered', x.unanswered) ORDER BY x.recipient_ref)
            FROM (
                SELECT r.recipient_ref, r.tuid, r.tcid, (
                        SELECT jsonb_agg(m.msg ->> 'id' ORDER BY m.ord)
                        FROM jsonb_array_elements(v_survey.definition -> 'messages')
                        WITH ORDINALITY AS m (msg, ord)
                        WHERE m.msg ? 'options'
                            AND NOT (r.answers ? (m.msg ->> 'id'))) AS unanswered
                FROM t_survey_recipient r
                WHERE r.survey_id = p_survey_id
                    AND r.send_state = 'sent') x
            WHERE x.unanswered IS NOT NULL), '[]'::jsonb));
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_remind_targets (integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_remind_targets (integer) TO service_role;
COMMENT ON FUNCTION public.t_survey_remind_targets (integer) IS 'Sent survey recipients who still have unanswered questions, with the qids.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_mark_reminded(p_survey_id, p_recipient_ref, p_message_ids jsonb) -> jsonb
--   Returns {result: 'ok' | 'unknown_recipient'}. Sets reminded_at = now(), reminder_count + 1 and merges message_ids.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_mark_reminded (p_survey_id integer, p_recipient_ref text, p_message_ids jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_n integer;
BEGIN
    UPDATE t_survey_recipient
    SET reminded_at = now(), reminder_count = reminder_count + 1, message_ids = message_ids || coalesce(p_message_ids, '{}'::jsonb)
    WHERE survey_id = p_survey_id
        AND recipient_ref = p_recipient_ref;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    IF v_n = 0 THEN
        RETURN jsonb_build_object('result', 'unknown_recipient');
    END IF;
    RETURN jsonb_build_object('result', 'ok');
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_mark_reminded (integer, text, jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_mark_reminded (integer, text, jsonb) TO service_role;
COMMENT ON FUNCTION public.t_survey_mark_reminded (integer, text, jsonb) IS 'Record a reminder sent to a survey recipient.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_close(p_survey_id) -> jsonb
--   Returns {result: 'closed' | 'already_closed' | 'unknown_survey'}. Sets closed_at = now() when it is NULL.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_close (p_survey_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_closed timestamptz;
BEGIN
    SELECT closed_at INTO v_closed
    FROM t_survey
    WHERE survey_id = p_survey_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    IF v_closed IS NOT NULL THEN
        RETURN jsonb_build_object('result', 'already_closed');
    END IF;
    UPDATE t_survey
    SET closed_at = now(), updated_at = now()
    WHERE survey_id = p_survey_id;
    RETURN jsonb_build_object('result', 'closed');
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_close (integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_close (integer) TO service_role;
COMMENT ON FUNCTION public.t_survey_close (integer) IS 'Close a survey now; later taps record nothing.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_report(p_slug) -> jsonb
--   Returns {result: 'ok' | 'unknown_survey', survey, counts, recipients}. counts = {recipients, pending, sent, failed,
--   responded (first_responded_at set), no_response (sent and never responded)}. recipients carry rider_master.rider_name as
--   name (LEFT JOIN, may be null), ordered by recipient_ref. Read-only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_report (p_slug text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_survey t_survey%ROWTYPE;
BEGIN
    SELECT * INTO v_survey
    FROM t_survey
    WHERE slug = p_slug;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'survey', jsonb_build_object('survey_id', v_survey.survey_id, 'slug', v_survey.slug, 'bot_key', v_survey.bot_key, 'audience', v_survey.audience, 'closes_at', v_survey.closes_at, 'closed_at', v_survey.closed_at, 'is_open', (v_survey.closed_at IS NULL
                AND (v_survey.closes_at IS NULL OR v_survey.closes_at > now())), 'created_at', v_survey.created_at, 'definition', v_survey.definition), 'counts', (
            SELECT jsonb_build_object('recipients', count(*), 'pending', count(*) FILTER (WHERE send_state = 'pending'), 'sent', count(*) FILTER (WHERE send_state = 'sent'), 'failed', count(*) FILTER (WHERE send_state = 'failed'), 'responded', count(*) FILTER (WHERE first_responded_at IS NOT NULL), 'no_response', count(*) FILTER (WHERE send_state = 'sent'
                    AND first_responded_at IS NULL))
            FROM t_survey_recipient
            WHERE survey_id = v_survey.survey_id), 'recipients', coalesce((
            SELECT jsonb_agg(jsonb_build_object('recipient_ref', r.recipient_ref, 'name', rm.rider_name, 'send_state', r.send_state, 'send_error', r.send_error, 'sent_at', r.sent_at, 'first_responded_at', r.first_responded_at, 'reminder_count', r.reminder_count, 'answers', r.answers) ORDER BY r.recipient_ref)
            FROM t_survey_recipient r
            LEFT JOIN rider_master rm ON rm.rider_id = r.recipient_ref
            WHERE r.survey_id = v_survey.survey_id), '[]'::jsonb));
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_report (text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_report (text) TO service_role;
COMMENT ON FUNCTION public.t_survey_report (text) IS 'Operator report for one survey: counts and one row per recipient with answers.';
