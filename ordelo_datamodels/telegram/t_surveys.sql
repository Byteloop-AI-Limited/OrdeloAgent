-- =============================================================================================
-- ordelo_datamodels/telegram/t_surveys.sql
-- Telegram surveys: a list of messages sent to recipients at once, tap-to-answer questions, first tap final.
-- =============================================================================================
-- LIVE CHECK    applied to live 9 Dec 2026 (3 tables incl. t_survey_run, t_survey.kind, 17 functions; RLS on, service_role only);
--               restaurant-demo changes (t_demo_identity, run RPCs by bot_key) applied to live 10 Dec 2026. drift_check pending (local scratch Postgres lacks pgvector).
--               Restaurant-bot rider survey RPCs applied to shared Supabase and smoke-tested on the local webhook 16 Dec 2026.
--               PENDING OWNER ROLLOUT (restaurant demo, plans/telegram-restaurant-demo-plan.md section 6): t_demo_identity (new) and the
--               changed bodies of t_survey_run_start / _active / _advance / _answer / _report. Not applied to live; apply this file
--               (and restaurant_admin/t_admin_awaiting_order.sql) before the code that calls them is deployed.
-- OBJECTS       table  t_survey
--                   One survey: slug, bot, audience, kind ('survey' | 'guided_demo'), definition jsonb, closes_at / closed_at.
--               table  t_survey_recipient
--                   One row per survey recipient: Telegram ids, send state, message ids and answers.
--               table  t_survey_run
--                   One guided-demo run per person (rider or restaurant admin) and attempt: step, state, Telegram message ids, answers, expiry.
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
--               fn     t_survey_respond(p_survey_id integer, p_tuid bigint, p_qid text, p_opt text, p_bot_key text) -> jsonb
--                   Record a button tap on the campaign's bot; the first tap per question is final.
--                   The four-argument overload keeps deployed rider-bot callers working.
--               fn     t_survey_remind_targets(p_survey_id integer) -> jsonb
--                   Sent recipients with at least one unanswered question.
--               fn     t_survey_mark_reminded(p_survey_id integer, p_recipient_ref text, p_message_ids jsonb) -> jsonb
--                   Record a reminder send.
--               fn     t_survey_close(p_survey_id integer) -> jsonb
--                   Close a survey now.
--               fn     t_survey_report(p_slug text) -> jsonb
--                   Counts and one row per recipient for the operator (and the survey kind), with tcid and message_ids.
--                   Python: ordelo_surveys.storage.survey_report (--report; the sim_offer runner reads answers, tcid and message_ids).
--               alter  t_survey ADD COLUMN IF NOT EXISTS kind
--                   Applies the new column to the live table.
--               fn     t_demo_identity(p_bot_key text, p_tuid bigint) -> TABLE (ref text, name text, tcid bigint)
--                   Who a Telegram user is for a demo run: a linked rider, or a linked admin who is on a restaurant's admin list.
--               fn     t_survey_run_start(p_slug text, p_definition jsonb, p_definition_sha text, p_tuid bigint, p_created_by text) -> jsonb
--                   Upsert the guided-demo survey, abandon the person's active run and open a new one (bot from definition.bot_key).
--               fn     t_survey_run_active(p_slug text, p_tuid bigint) -> jsonb
--                   The person's active run (lazy expiry).
--               fn     t_survey_run_advance(p_run_id bigint, p_tuid bigint, p_from_step text, p_to_step text, p_message_ids jsonb) -> jsonb
--                   Compare-and-set step change; merges message ids and extends the expiry.
--               fn     t_survey_run_answer(p_run_id bigint, p_tuid bigint, p_qid text, p_opt text) -> jsonb
--                   Record the recap answer and complete the run.
--               fn     t_survey_run_abandon(p_run_id bigint, p_tuid bigint, p_reason text) -> jsonb
--                   Abandon an active run (for example a live job started).
--               fn     t_survey_run_report(p_slug text, p_invite_slug text DEFAULT NULL) -> jsonb
--                   Counts and one row per person for the operator, joined to the invite survey (rider demo only).
-- REQUIRES      core/rider_master.sql (rider_id, rider_name, tuid, tcid)
--               restaurant_admin/admin_roster.sql (restaurant_admin, admin_roster: read by t_demo_identity, a LANGUAGE sql body checked at create time)
--               restaurant_admin/admin_membership.sql (restaurant_admin_membership: read by t_demo_identity, checked at create time)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: IF NOT EXISTS / CREATE OR REPLACE. No BEGIN/COMMIT.
-- SIDE EFFECTS  creates three empty tables and eighteen functions; adds t_survey.kind (existing rows become 'survey'); nothing is sent.
-- HOW IT FITS   python -m ordelo_surveys FILE --send -> t_survey_upsert -> t_survey_add_recipients -> t_survey_pending -> the bot
--                 sends every message to each recipient -> t_survey_mark_sent | t_survey_mark_failed.
--               Rider taps a SurveyTap button -> t_survey_respond (row-locks the recipient, so two taps cannot both record).
--               --remind -> t_survey_remind_targets -> t_survey_mark_reminded.   --close -> t_survey_close.   --report -> t_survey_report.
--               Guided demo (kind 'guided_demo', plans/telegram-rider-demo-plan.md): /demo -> t_survey_run_start (upserts the survey,
--                 abandons an active run, opens run N) -> t_survey_run_advance per step (compare-and-set on step) -> t_survey_run_answer
--                 (completes the run). t_survey_run_abandon on a live job; t_survey_run_report for the operator. Demo definitions are
--                 never locked: the JSON ships in the image and each run stores the sha it saw. A survey RPC refuses a demo slug
--                 (wrong_kind) and a run RPC refuses a survey slug.
--               Surveys use bot 'rider' or 'rest_admin' with audience 'rider'. The bot is fixed for each slug.
--               Guided demos serve two bots: the run functions read definition.bot_key ('rider' when absent; 'rest_admin' for the
--                 restaurant demo) and resolve the person through t_demo_identity. Audience follows the bot (rider -> rider,
--                 rest_admin -> restaurant_admin) and t_survey_run.recipient_ref is the rider id or the admin phone digits.
--               definition = {"messages": [{"id", "text", "options"?: [{"key", "label"}]}], "reminder_text"}; a message with
--                 options is a question and its id is the qid. Ids and option keys match ^[a-z0-9]{1,8}$, 1-6 options.
--                 A message may include demo_button {label, target: "rider_demo"} to open the rider walkthrough.
-- LIFECYCLE     survey: open -> closed (closed_at set, or closes_at passed). recipient: pending -> sent | failed (-> pending by
--                 t_survey_retry_failed). A question: unanswered -> answered (final).
--               RESULT VOCABULARY (jsonb {result, ...})
--                 upsert: created | updated | unchanged | definition_locked | invalid_definition (+ error) | unsupported_audience | wrong_kind
--                 add_recipients: ok | unknown_survey | closed | wrong_kind (+ added, existing, not_linked, unknown, duplicate_tuid)
--                 pending: ok | unknown_survey | closed | wrong_kind      remind_targets: ok | unknown_survey | closed
--                 mark_sent / mark_failed: ok | unknown_recipient | not_pending      mark_reminded: ok | unknown_recipient
--                 retry_failed: ok | unknown_survey      close: closed | already_closed | unknown_survey      report: ok | unknown_survey
--                 respond: recorded | already_answered | closed | not_recipient | unknown_survey | unknown_question | unknown_option
--                 run_start: started | not_linked | invalid_definition (+ error; also an unknown or changed bot_key) | wrong_kind
--                 run_active: active | none | expired
--                 run_advance: ok | bad_step | unknown_run | not_owner | not_active | expired | stale
--                 run_answer: recorded | already_answered | unknown_run | not_owner | not_active | expired | stale | unknown_question | unknown_option
--                 run_abandon: abandoned | unknown_run | not_owner | not_active     run_report: ok | unknown_survey | wrong_kind
--                 RUN STATE: run: active -> completed (answer) | abandoned (restarted | expired | live_job | live_order | unlinked | caller reason)
--                 t_demo_identity returns no row (never an error) for an unknown bot, an unlinked person or, for 'rest_admin', a phone
--                 that is on no roster in force and holds no active regular membership; run_start turns that into not_linked.
-- CALLED BY     all functions:
--                 python    ordelo_surveys/storage.py: upsert_survey(), add_recipients(), pending_recipients(), mark_sent(),
--                           mark_failed(), retry_failed(), record_response(), remind_targets(), mark_reminded(), close_survey(),
--                           survey_report()
--                           (from ordelo_surveys/cli.py, the survey sender and the rider router's SurveyTap handler)
--               run functions:
--                 python    ordelo_surveys/demo/runs.py: start_run(), active_run(), advance(), answer(), abandon(), run_report()
--                           (from the demo engine ordelo_surveys/demo/engine.py: /demo, the DemoTap handler and Replay; the rider
--                           adapter ordelo_surveys/demo/rider/router.py: typed codes and the auto-advance; the restaurant adapter
--                           ordelo_surveys/demo/restaurant/router.py; and ordelo_surveys/cli.py)
--               t_demo_identity:
--                 sql       t_survey_run_start(), t_survey_run_active(), t_survey_run_answer(), t_survey_run_report()
-- PYTHON MODEL  ordelo_surveys/storage.py (UpsertOutcome, RegisterOutcome, Batch, Recipient, ResponseOutcome, Report)
--               ordelo_surveys/demo/runs.py (run outcome dataclasses; generic ref / name for both bots)
-- SECURITY      RLS on all three tables; PUBLIC, anon and authenticated revoked; service role only (client_ordelo_service).
-- TESTS         tests/sql/test_t_surveys_sql.py
--               tests/sql/test_t_survey_runs_sql.py
--               tests/ordelo_surveys/demo/test_runs.py
--               tests/ordelo_surveys/test_storage.py
--               tests/ordelo_surveys/test_send.py
--               tests/ordelo_surveys/test_router.py
--               tests/ordelo_surveys/test_cli.py
-- GOTCHAS       t_survey_retry_failed puts failed rows back to pending and the next send resends ALL messages of the survey to those
--               riders (message_ids of the partial send are merged, but nothing resumes). t_survey_add_recipients puts a ref whose
--               tuid another recipient already holds in duplicate_tuid (not registered) instead of calling it existing.
--               Text, label and reminder_text need a non-whitespace char (~ '\S'); ids and keys fullmatch ^[a-z0-9]{1,8}$;
--               reminder_text may be absent or JSON null. ordelo_surveys/definition.py applies the same rules.
--               t_survey_run: a run is lazily expired (an RPC that finds state 'active' and expires_at <= now() abandons it with reason
--               'expired'); every successful start / advance sets expires_at = now() + definition.run_ttl_minutes (default 30). Demo codes
--               live in the JSON, never here. One active run per (survey_id, tuid) (partial unique index). A person who is both a rider
--               and a restaurant admin has two independent runs: the rider and restaurant demos are different surveys.
--               Runs now serve rider AND rest_admin; surveys proper stay rider-only. t_survey_run_advance accepts any step matching
--               ^[a-z0-9_]{1,12}$ except 'done' (only t_survey_run_answer completes a run); the adapters own their step vocabulary
--               (rider: intro offer card pickup dropoff question; restaurant: intro order pickup finding receipt pickedup question).
--               A restaurant admin's name is restaurant_admin.t_first_name and may be NULL. The run report's invite branch is rider-only
--               (t_survey_recipient registers riders only). The report's name comes from t_demo_identity, so a person whose link was
--               removed since the run has a NULL name there.
--               No purge: rows are the audit trail. A survey is closed when closed_at IS NOT NULL or closes_at <= now(); a tap on a
--               closed survey records nothing, but an already-answered tap still reports the stored answer. Only the sender
--               (a send_state of pending) may change a definition: once anything was sent the definition is locked.
-- SEE ALSO      core/rider_master.sql
--               restaurant_admin/admin_roster.sql
--               restaurant_admin/t_admin_awaiting_order.sql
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
    kind text NOT NULL DEFAULT 'survey' CHECK (kind IN ('survey', 'guided_demo')), -- guided_demo: a /demo practice run, see t_survey_run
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

-- Live t_survey predates kind: add it (existing rows become 'survey'). Skipped when the column exists.
ALTER TABLE public.t_survey
    ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'survey' CHECK (kind IN ('survey', 'guided_demo'));

-- ---------------------------------------------------------------------------------------------
-- table t_survey_run
--   One guided-demo run: a person's attempt at /demo (a rider, or a restaurant admin). run_no counts attempts per (survey, person).
--   step is the position in the demo: the rider demo uses intro, offer, card, pickup, dropoff, question; the restaurant demo uses
--   intro, order, pickup, finding, receipt, pickedup, question; a completed run is at 'done'. Lazy expiry: see the header GOTCHAS.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.t_survey_run (
    run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    survey_id integer NOT NULL REFERENCES public.t_survey (survey_id) ON DELETE CASCADE,
    recipient_ref text NOT NULL, -- who: rider_master.rider_id for the rider demo, the admin phone digits for the restaurant demo
    tuid bigint NOT NULL, -- Telegram user id: authorises every tap and typed code
    tcid bigint NOT NULL, -- Telegram chat id
    run_no integer NOT NULL, -- 1, 2, 3... per (survey_id, recipient_ref)
    definition_sha text NOT NULL, -- sha256 of the demo JSON this run saw
    step text NOT NULL DEFAULT 'intro', -- ^[a-z0-9_]{1,12}$, owned by the adapter (see above); 'done' once answered
    state text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'completed', 'abandoned')),
    abandon_reason text, -- restarted | expired | live_job (rider) | live_order | unlinked (restaurant) | send_failed | caller reason
    message_ids jsonb NOT NULL DEFAULT '{}' ::jsonb, -- {"offer": 101, "card": 102}
    answers jsonb NOT NULL DEFAULT '{}' ::jsonb, -- {"q1": {"opt": "y", "at": "<timestamptz>"}}
    started_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    completed_at timestamptz,
    UNIQUE (survey_id, recipient_ref, run_no)
);

CREATE UNIQUE INDEX IF NOT EXISTS t_survey_run_one_active ON public.t_survey_run (survey_id, tuid)
WHERE
    state = 'active';

ALTER TABLE public.t_survey_run ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.t_survey_run FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.t_survey_run TO service_role;
COMMENT ON TABLE public.t_survey_run IS 'Guided-demo run: one rider or restaurant-admin attempt at /demo with step, state, Telegram message ids, answers and expiry.';
COMMENT ON COLUMN public.t_survey_run.recipient_ref IS 'Who ran the demo: rider_master.rider_id (rider demo) or the admin phone digits (restaurant demo).';
COMMENT ON COLUMN public.t_survey_run.step IS 'Position in the demo (^[a-z0-9_]{1,12}$, owned by the adapter): rider intro/offer/card/pickup/dropoff/question; restaurant intro/order/pickup/finding/receipt/pickedup/question; done once answered.';
COMMENT ON COLUMN public.t_survey_run.abandon_reason IS 'Why an active run ended: restarted | expired | live_job (rider) | live_order | unlinked (restaurant) | send_failed | free text from the caller.';
COMMENT ON COLUMN public.t_survey.kind IS 'survey (list of messages sent to recipients) or guided_demo (rider or restaurant /demo practice run, see t_survey_run).';

ALTER TABLE public.t_survey ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.t_survey_recipient ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.t_survey, public.t_survey_recipient FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.t_survey, public.t_survey_recipient TO service_role;
COMMENT ON TABLE public.t_survey IS 'Telegram survey or guided demo: definition, optional deadline, closed_at. Surveys proper are rider-only; guided demos serve the rider and rest_admin bots.';
COMMENT ON TABLE public.t_survey_recipient IS 'Survey recipient: Telegram ids, send state, Telegram message ids and answers (first tap per question is final).';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_upsert(p_slug, p_bot_key, p_audience, p_definition, p_closes_at, p_created_by) -> jsonb
--   Create or update a survey by slug.
--   Returns {result, survey_id?, error?}: 'created' | 'updated' | 'unchanged' | 'definition_locked' (the definition differs and a
--     recipient is no longer pending; closes_at is still updated) | 'invalid_definition' (+ error text) | 'unsupported_audience'
--     (anything except rider or rest_admin bot with rider audience) | 'wrong_kind' (the slug is a guided demo).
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
    IF p_bot_key IS NULL OR p_bot_key NOT IN ('rider', 'rest_admin') OR p_audience IS DISTINCT FROM 'rider' THEN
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
        IF v_msg ? 'demo_button' AND (
            jsonb_typeof(v_msg -> 'demo_button') IS DISTINCT FROM 'object'
            OR (v_msg -> 'demo_button' ->> 'target') IS DISTINCT FROM 'rider_demo'
            OR jsonb_typeof(v_msg -> 'demo_button' -> 'label') IS DISTINCT FROM 'string'
            OR (v_msg -> 'demo_button' ->> 'label') !~ '\S'
        ) THEN
            RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'demo_button needs a label and target rider_demo');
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
    IF FOUND AND v_row.kind <> 'survey' THEN
        RETURN jsonb_build_object('result', 'wrong_kind', 'survey_id', v_row.survey_id);
    END IF;
    IF FOUND AND v_row.bot_key <> p_bot_key THEN
        RETURN jsonb_build_object('result', 'definition_locked', 'survey_id', v_row.survey_id);
    END IF;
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
--   Register riders as recipients ('wrong_kind' for a guided_demo). Never updates an existing row. Duplicates in the input are ignored.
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
    IF v_survey.kind <> 'survey' THEN
        RETURN jsonb_build_object('result', 'wrong_kind');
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
--   Returns {result: 'ok' | 'unknown_survey' | 'closed' | 'wrong_kind', survey_id, definition, recipients: [{recipient_ref, tuid, tcid}]}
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
    IF v_survey.kind <> 'survey' THEN
        RETURN jsonb_build_object('result', 'wrong_kind');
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
--   Check order: unknown_survey (also wrong bot or kind), not_recipient, already_answered (even if now closed), closed, unknown_question,
--     unknown_option, recorded. Row-locks the recipient (FOR UPDATE) so two concurrent taps cannot both record.
--   Data: reads t_survey; writes t_survey_recipient.answers and first_responded_at.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_respond (p_survey_id integer, p_tuid bigint, p_qid text, p_opt text, p_bot_key text)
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
    WHERE survey_id = p_survey_id
        AND kind = 'survey'
        AND bot_key = p_bot_key;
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

REVOKE ALL ON FUNCTION public.t_survey_respond (integer, bigint, text, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_respond (integer, bigint, text, text, text) TO service_role;
COMMENT ON FUNCTION public.t_survey_respond (integer, bigint, text, text, text) IS 'Record the first answer to a survey question for the receiving bot.';

-- Keep deployed rider bot callers working during rollout.
CREATE OR REPLACE FUNCTION public.t_survey_respond (p_survey_id integer, p_tuid bigint, p_qid text, p_opt text)
    RETURNS jsonb
    LANGUAGE sql
    SET search_path = public, pg_temp
    AS $$
    SELECT public.t_survey_respond(p_survey_id, p_tuid, p_qid, p_opt, 'rider');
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
--   Returns {result: 'ok' | 'unknown_survey', survey (includes kind), counts, recipients}. counts = {recipients, pending, sent, failed,
--   responded (first_responded_at set), no_response (sent and never responded)}. recipients carry rider_master.rider_name as
--   name (LEFT JOIN, may be null), plus tcid and message_ids (the simulated-offer runner finds each rider's last card with them),
--   ordered by recipient_ref. Read-only.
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
    RETURN jsonb_build_object('result', 'ok', 'survey', jsonb_build_object('survey_id', v_survey.survey_id, 'slug', v_survey.slug, 'kind', v_survey.kind, 'bot_key', v_survey.bot_key, 'audience', v_survey.audience, 'closes_at', v_survey.closes_at, 'closed_at', v_survey.closed_at, 'is_open', (v_survey.closed_at IS NULL
                AND (v_survey.closes_at IS NULL OR v_survey.closes_at > now())), 'created_at', v_survey.created_at, 'definition', v_survey.definition), 'counts', (
            SELECT jsonb_build_object('recipients', count(*), 'pending', count(*) FILTER (WHERE send_state = 'pending'), 'sent', count(*) FILTER (WHERE send_state = 'sent'), 'failed', count(*) FILTER (WHERE send_state = 'failed'), 'responded', count(*) FILTER (WHERE first_responded_at IS NOT NULL), 'no_response', count(*) FILTER (WHERE send_state = 'sent'
                    AND first_responded_at IS NULL))
            FROM t_survey_recipient
            WHERE survey_id = v_survey.survey_id), 'recipients', coalesce((
            SELECT jsonb_agg(jsonb_build_object('recipient_ref', r.recipient_ref, 'name', rm.rider_name, 'send_state', r.send_state, 'send_error', r.send_error, 'sent_at', r.sent_at, 'first_responded_at', r.first_responded_at, 'reminder_count', r.reminder_count, 'answers', r.answers, 'tcid', r.tcid, 'message_ids', r.message_ids) ORDER BY r.recipient_ref)
            FROM t_survey_recipient r
            LEFT JOIN rider_master rm ON rm.rider_id = r.recipient_ref
            WHERE r.survey_id = v_survey.survey_id), '[]'::jsonb));
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_report (text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_report (text) TO service_role;
COMMENT ON FUNCTION public.t_survey_report (text) IS 'Operator report for one survey: counts and one row per recipient with answers.';

-- ---------------------------------------------------------------------------------------------
-- function t_demo_identity(p_bot_key, p_tuid) -> TABLE (ref text, name text, tcid bigint)
--   Who a Telegram user is for a guided-demo run. At most one row; no row means "not linked" (never an error).
--     'rider'      rider_master where tuid = p_tuid and tcid IS NOT NULL: ref = rider_id, name = rider_name.
--     'rest_admin' restaurant_admin where tuid = p_tuid and tcid IS NOT NULL AND the phone is on at least one restaurant's admin
--                  list (an admin_roster row) or holds an active regular membership (a real admin of a restaurant in test may
--                  practise before go-live; owner decision 2026-12-16): ref = phone digits, name = t_first_name (may be NULL),
--                  tcid = the private chat. The record alone confers no authority, so an ops-only phone (overwatch but on no
--                  restaurant's list) gets no row. The demo is a practice order: it never touches a real one.
--     any other p_bot_key (or NULL) returns no row.
--   Data: read-only (STABLE) on rider_master, restaurant_admin, admin_roster, restaurant_admin_membership.
--   Why: the run functions need one place that decides who may run a demo, so the rider path and the restaurant path cannot drift.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_demo_identity (p_bot_key text, p_tuid bigint)
    RETURNS TABLE (
        ref text,
        name text,
        tcid bigint
    )
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    (SELECT rm.rider_id::text, rm.rider_name::text, rm.tcid
        FROM rider_master rm
        WHERE p_bot_key = 'rider'
            AND rm.tuid = p_tuid
            AND rm.tcid IS NOT NULL
        LIMIT 1)
    UNION ALL
    (SELECT ra.phone, ra.t_first_name, ra.tcid
        FROM restaurant_admin ra
        WHERE p_bot_key = 'rest_admin'
            AND ra.tuid = p_tuid
            AND ra.tcid IS NOT NULL
            AND (EXISTS (
                    SELECT 1
                    FROM admin_roster ro
                    WHERE ro.phone = ra.phone)
                OR EXISTS (
                    SELECT 1
                    FROM restaurant_admin_membership m
                    WHERE m.phone = ra.phone
                        AND m.removed_at IS NULL))
        LIMIT 1)
$$;

REVOKE ALL ON FUNCTION public.t_demo_identity (text, bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_demo_identity (text, bigint) TO service_role;
COMMENT ON FUNCTION public.t_demo_identity (text, bigint) IS 'Who a Telegram user is for a guided-demo run: a linked rider, or a linked admin on a roster in force or with an active regular membership; no row when not linked.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_run_start(p_slug, p_definition, p_definition_sha, p_tuid, p_created_by) -> jsonb
--   Start a guided-demo run for the person linked to p_tuid (a rider, or a restaurant admin).
--   The bot is p_definition ->> 'bot_key' ('rider' when the key is absent); the audience follows it (rider -> rider,
--     rest_admin -> restaurant_admin).
--   Returns {result, run_id, run_no, survey_id, ref, name, tcid, abandoned_run_id, error?, + rider_id and rider_name for the rider bot only}:
--     'started' | 'not_linked' (t_demo_identity returns no row: no link, no tcid, or an admin not on any restaurant's list) |
--     'invalid_definition' (+ error: not an object, kind <> 'guided_demo', steps not a non-empty array, question not an object with a
--     non-empty options array, bad run_ttl_minutes, a bad slug, a bot_key other than rider / rest_admin, or a bot_key that differs
--     from the existing survey's) | 'wrong_kind' (the slug is a plain survey).
--   Data: advisory lock (81072, hashtext(slug)), then (81073, hashtext(tuid)); upserts t_survey (bot and audience from the
--     definition, kind guided_demo; definition and updated_at on change; NEVER definition_locked); abandons the active run of this
--     survey and tuid (abandon_reason 'restarted', returned as abandoned_run_id) and inserts run max(run_no) + 1 at step 'intro'.
--     recipient_ref is the rider id or the admin phone digits.
--   Why: the JSON ships in the image, so a deploy may reword a demo; each run keeps the sha it saw.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_run_start (p_slug text, p_definition jsonb, p_definition_sha text, p_tuid bigint, p_created_by text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_q jsonb;
    v_ttl integer;
    v_survey t_survey%ROWTYPE;
    v_bot text;
    v_audience text;
    v_ref text;
    v_name text;
    v_tcid bigint;
    v_abandoned bigint;
    v_run_no integer;
    v_run_id bigint;
BEGIN
    IF p_slug IS NULL OR p_slug !~ '^[a-z0-9][a-z0-9-]{2,63}$' THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'slug must match ^[a-z0-9][a-z0-9-]{2,63}$');
    END IF;
    IF p_definition IS NULL OR jsonb_typeof(p_definition) <> 'object' THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'definition must be an object');
    END IF;
    IF p_definition ->> 'kind' IS DISTINCT FROM 'guided_demo' THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'kind must be guided_demo');
    END IF;
    IF jsonb_typeof(p_definition -> 'steps') IS DISTINCT FROM 'array' OR jsonb_array_length(p_definition -> 'steps') = 0 THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'steps must be a non-empty array');
    END IF;
    v_q := p_definition -> 'question';
    IF jsonb_typeof(v_q) IS DISTINCT FROM 'object' OR jsonb_typeof(v_q -> 'options') IS DISTINCT FROM 'array' OR jsonb_array_length(v_q -> 'options') = 0 THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'question must be an object with a non-empty options array');
    END IF;
    IF p_definition ? 'run_ttl_minutes' AND (jsonb_typeof(p_definition -> 'run_ttl_minutes') <> 'number' OR (p_definition ->> 'run_ttl_minutes') !~ '^[0-9]{1,5}$' OR (p_definition ->> 'run_ttl_minutes')::integer < 1) THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'run_ttl_minutes must be a positive integer');
    END IF;
    v_ttl := coalesce((p_definition ->> 'run_ttl_minutes')::integer, 30);
    v_bot := CASE WHEN p_definition ? 'bot_key' THEN
        p_definition ->> 'bot_key'
    ELSE
        'rider'
    END;
    IF v_bot IS NULL OR v_bot NOT IN ('rider', 'rest_admin') THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'bot_key must be rider or rest_admin');
    END IF;
    v_audience := CASE v_bot WHEN 'rest_admin' THEN
        'restaurant_admin'
    ELSE
        'rider'
    END;

    PERFORM pg_advisory_xact_lock(81072, hashtext(p_slug));
    SELECT * INTO v_survey
    FROM t_survey
    WHERE slug = p_slug
    FOR UPDATE;
    IF FOUND AND v_survey.kind <> 'guided_demo' THEN
        RETURN jsonb_build_object('result', 'wrong_kind', 'survey_id', v_survey.survey_id);
    END IF;
    IF v_survey.survey_id IS NOT NULL AND v_survey.bot_key <> v_bot THEN
        RETURN jsonb_build_object('result', 'invalid_definition', 'error', 'bot_key cannot change');
    END IF;

    SELECT i.ref, i.name, i.tcid INTO v_ref, v_name, v_tcid
    FROM t_demo_identity (v_bot, p_tuid) i;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_linked');
    END IF;

    IF v_survey.survey_id IS NULL THEN
        INSERT INTO t_survey (slug, bot_key, audience, kind, definition, created_by)
            VALUES (p_slug, v_bot, v_audience, 'guided_demo', p_definition, p_created_by)
        RETURNING * INTO v_survey;
    ELSIF v_survey.definition IS DISTINCT FROM p_definition THEN
        UPDATE t_survey
        SET definition = p_definition, updated_at = now()
        WHERE survey_id = v_survey.survey_id;
    END IF;

    PERFORM pg_advisory_xact_lock(81073, hashtext(p_tuid::text));
    UPDATE t_survey_run
    SET state = 'abandoned', abandon_reason = 'restarted', updated_at = now()
    WHERE survey_id = v_survey.survey_id
        AND tuid = p_tuid
        AND state = 'active'
    RETURNING run_id INTO v_abandoned;
    SELECT coalesce(max(run_no), 0) + 1 INTO v_run_no
    FROM t_survey_run
    WHERE survey_id = v_survey.survey_id
        AND recipient_ref = v_ref;
    INSERT INTO t_survey_run (survey_id, recipient_ref, tuid, tcid, run_no, definition_sha, expires_at)
        VALUES (v_survey.survey_id, v_ref, p_tuid, v_tcid, v_run_no, coalesce(p_definition_sha, ''), now() + make_interval(mins => v_ttl))
    RETURNING run_id INTO v_run_id;
    RETURN jsonb_build_object('result', 'started', 'run_id', v_run_id, 'run_no', v_run_no, 'survey_id', v_survey.survey_id, 'ref', v_ref, 'name', v_name, 'tcid', v_tcid, 'abandoned_run_id', v_abandoned) || CASE WHEN v_bot = 'rider' THEN
        jsonb_build_object('rider_id', v_ref, 'rider_name', v_name)
    ELSE
        '{}'::jsonb
    END;
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_run_start (text, jsonb, text, bigint, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_run_start (text, jsonb, text, bigint, text) TO service_role;
COMMENT ON FUNCTION public.t_survey_run_start (text, jsonb, text, bigint, text) IS 'Start a guided-demo run for a rider or restaurant admin (bot from definition.bot_key): upsert the guided_demo survey, abandon the active run and open the next run.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_run_active(p_slug, p_tuid) -> jsonb
--   Returns {result, run_id, run_no, step, message_ids, ref, name, tcid, definition_sha, + rider_id and rider_name for the rider bot only}:
--     'active' | 'none' (no such survey, a plain survey, or no active run) | 'expired' (the active run was past expires_at: it is
--     now abandoned with reason 'expired'; only run_id is returned). ref is the run's recipient_ref; name comes from
--     t_demo_identity (the survey's bot, the run's tuid) and is NULL when the person is no longer linked.
--   Data: reads t_survey, t_demo_identity; may update t_survey_run (lazy expiry).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_run_active (p_slug text, p_tuid bigint)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_run t_survey_run%ROWTYPE;
    v_bot text;
    v_name text;
BEGIN
    SELECT r.* INTO v_run
    FROM t_survey_run r
    JOIN t_survey s ON s.survey_id = r.survey_id
    WHERE s.slug = p_slug
        AND s.kind = 'guided_demo'
        AND r.tuid = p_tuid
        AND r.state = 'active'
    FOR UPDATE OF r;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'none');
    END IF;
    IF v_run.expires_at <= now() THEN
        UPDATE t_survey_run
        SET state = 'abandoned', abandon_reason = 'expired', updated_at = now()
        WHERE run_id = v_run.run_id;
        RETURN jsonb_build_object('result', 'expired', 'run_id', v_run.run_id);
    END IF;
    SELECT s.bot_key INTO v_bot
    FROM t_survey s
    WHERE s.survey_id = v_run.survey_id;
    SELECT i.name INTO v_name
    FROM t_demo_identity (v_bot, v_run.tuid) i;
    RETURN jsonb_build_object('result', 'active', 'run_id', v_run.run_id, 'run_no', v_run.run_no, 'step', v_run.step, 'message_ids', v_run.message_ids, 'ref', v_run.recipient_ref, 'name', v_name, 'tcid', v_run.tcid, 'definition_sha', v_run.definition_sha) || CASE WHEN v_bot = 'rider' THEN
        jsonb_build_object('rider_id', v_run.recipient_ref, 'rider_name', v_name)
    ELSE
        '{}'::jsonb
    END;
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_run_active (text, bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_run_active (text, bigint) TO service_role;
COMMENT ON FUNCTION public.t_survey_run_active (text, bigint) IS 'The person''s active guided-demo run for a slug; an overdue run is abandoned as expired.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_run_advance(p_run_id, p_tuid, p_from_step, p_to_step, p_message_ids) -> jsonb
--   Compare-and-set step change, so double taps and redeliveries are safe.
--   Returns {result, step}: 'ok' | 'bad_step' | 'unknown_run' | 'not_owner' | 'not_active' | 'expired' | 'stale'.
--   Check order: bad_step (p_to_step does not match ^[a-z0-9_]{1,12}$, or is 'done': that one is set only by t_survey_run_answer;
--     checked before any lock, so a caller typo fails loudly; the adapters own the step vocabulary), unknown_run, not_owner (tuid differs), not_active (state <> active), expired (abandons the run, reason 'expired'),
--     stale (step <> p_from_step), ok. ok sets step = p_to_step, merges p_message_ids, updated_at = now() and
--     expires_at = now() + the survey's run_ttl_minutes (default 30). p_from_step = p_to_step is allowed (records ids, touches).
--   Data: row-locks the run (FOR UPDATE); reads t_survey.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_run_advance (p_run_id bigint, p_tuid bigint, p_from_step text, p_to_step text, p_message_ids jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_run t_survey_run%ROWTYPE;
    v_ttl integer;
BEGIN
    IF p_to_step IS NULL OR p_to_step !~ '^[a-z0-9_]{1,12}$' OR p_to_step = 'done' THEN
        RETURN jsonb_build_object('result', 'bad_step');
    END IF;
    SELECT * INTO v_run
    FROM t_survey_run
    WHERE run_id = p_run_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_run');
    END IF;
    IF v_run.tuid <> p_tuid THEN
        RETURN jsonb_build_object('result', 'not_owner');
    END IF;
    IF v_run.state <> 'active' THEN
        RETURN jsonb_build_object('result', 'not_active', 'step', v_run.step);
    END IF;
    IF v_run.expires_at <= now() THEN
        UPDATE t_survey_run
        SET state = 'abandoned', abandon_reason = 'expired', updated_at = now()
        WHERE run_id = p_run_id;
        RETURN jsonb_build_object('result', 'expired', 'step', v_run.step);
    END IF;
    IF v_run.step IS DISTINCT FROM p_from_step THEN
        RETURN jsonb_build_object('result', 'stale', 'step', v_run.step);
    END IF;
    SELECT coalesce((definition ->> 'run_ttl_minutes')::integer, 30) INTO v_ttl
    FROM t_survey
    WHERE survey_id = v_run.survey_id;
    UPDATE t_survey_run
    SET step = p_to_step, message_ids = message_ids || coalesce(p_message_ids, '{}'::jsonb), updated_at = now(), expires_at = now() + make_interval(mins => coalesce(v_ttl, 30))
    WHERE run_id = p_run_id;
    RETURN jsonb_build_object('result', 'ok', 'step', p_to_step);
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_run_advance (bigint, bigint, text, text, jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_run_advance (bigint, bigint, text, text, jsonb) TO service_role;
COMMENT ON FUNCTION public.t_survey_run_advance (bigint, bigint, text, text, jsonb) IS 'Compare-and-set a guided-demo run from one step to the next, merging Telegram message ids and extending the expiry.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_run_answer(p_run_id, p_tuid, p_qid, p_opt) -> jsonb
--   Record the recap answer; the run completes (state 'completed', step 'done', completed_at).
--   Returns {result, qid, opt, label, run_no, ref, name, + rider_id and rider_name for the rider bot only}: 'recorded' | 'already_answered' (opt / label are the STORED
--     answer, in any run state) | 'unknown_run' | 'not_owner' | 'not_active' | 'expired' | 'stale' | 'unknown_question' |
--     'unknown_option'.
--   Check order: unknown_run, not_owner, already_answered, not_active, expired (abandons the run), stale (step <> 'question'),
--     unknown_question (p_qid is not definition.question.id), unknown_option, recorded. The label comes from the definition.
--   Data: row-locks the run; reads t_survey, t_demo_identity. ref is the run's recipient_ref; name is NULL when the person is no
--     longer linked.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_run_answer (p_run_id bigint, p_tuid bigint, p_qid text, p_opt text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_run t_survey_run%ROWTYPE;
    v_def jsonb;
    v_question jsonb;
    v_label text;
    v_stored text;
    v_name text;
    v_bot text;
    v_who jsonb;
BEGIN
    SELECT * INTO v_run
    FROM t_survey_run
    WHERE run_id = p_run_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_run');
    END IF;
    IF v_run.tuid <> p_tuid THEN
        RETURN jsonb_build_object('result', 'not_owner');
    END IF;
    SELECT s.definition, s.bot_key INTO v_def, v_bot
    FROM t_survey s
    WHERE s.survey_id = v_run.survey_id;
    v_question := v_def -> 'question';
    SELECT i.name INTO v_name
    FROM t_demo_identity (v_bot, v_run.tuid) i;
    v_who := jsonb_build_object('ref', v_run.recipient_ref, 'name', v_name) || CASE WHEN v_bot = 'rider' THEN
        jsonb_build_object('rider_id', v_run.recipient_ref, 'rider_name', v_name)
    ELSE
        '{}'::jsonb
    END;
    IF v_run.answers ? p_qid THEN
        v_stored := v_run.answers -> p_qid ->> 'opt';
        SELECT o ->> 'label' INTO v_label
        FROM jsonb_array_elements(coalesce(v_question -> 'options', '[]'::jsonb)) AS o
        WHERE o ->> 'key' = v_stored;
        RETURN jsonb_build_object('result', 'already_answered', 'qid', p_qid, 'opt', v_stored, 'label', v_label, 'run_no', v_run.run_no) || v_who;
    END IF;
    IF v_run.state <> 'active' THEN
        RETURN jsonb_build_object('result', 'not_active');
    END IF;
    IF v_run.expires_at <= now() THEN
        UPDATE t_survey_run
        SET state = 'abandoned', abandon_reason = 'expired', updated_at = now()
        WHERE run_id = p_run_id;
        RETURN jsonb_build_object('result', 'expired');
    END IF;
    IF v_run.step <> 'question' THEN
        RETURN jsonb_build_object('result', 'stale', 'step', v_run.step);
    END IF;
    IF p_qid IS DISTINCT FROM (v_question ->> 'id') THEN
        RETURN jsonb_build_object('result', 'unknown_question', 'qid', p_qid);
    END IF;
    SELECT o ->> 'label' INTO v_label
    FROM jsonb_array_elements(v_question -> 'options') AS o
    WHERE o ->> 'key' = p_opt;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_option', 'qid', p_qid, 'opt', p_opt);
    END IF;
    UPDATE t_survey_run
    SET answers = answers || jsonb_build_object(p_qid, jsonb_build_object('opt', p_opt, 'at', now())), state = 'completed', step = 'done', completed_at = now(), updated_at = now()
    WHERE run_id = p_run_id;
    RETURN jsonb_build_object('result', 'recorded', 'qid', p_qid, 'opt', p_opt, 'label', v_label, 'run_no', v_run.run_no) || v_who;
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_run_answer (bigint, bigint, text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_run_answer (bigint, bigint, text, text) TO service_role;
COMMENT ON FUNCTION public.t_survey_run_answer (bigint, bigint, text, text) IS 'Record the guided-demo recap answer (first tap final) and complete the run.';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_run_abandon(p_run_id, p_tuid, p_reason) -> jsonb
--   Returns {result: 'abandoned' | 'unknown_run' | 'not_owner' | 'not_active'}. Sets state 'abandoned' and abandon_reason.
--   Data: row-locks the run.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_run_abandon (p_run_id bigint, p_tuid bigint, p_reason text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_run t_survey_run%ROWTYPE;
BEGIN
    SELECT * INTO v_run
    FROM t_survey_run
    WHERE run_id = p_run_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_run');
    END IF;
    IF v_run.tuid <> p_tuid THEN
        RETURN jsonb_build_object('result', 'not_owner');
    END IF;
    IF v_run.state <> 'active' THEN
        RETURN jsonb_build_object('result', 'not_active');
    END IF;
    UPDATE t_survey_run
    SET state = 'abandoned', abandon_reason = p_reason, updated_at = now()
    WHERE run_id = p_run_id;
    RETURN jsonb_build_object('result', 'abandoned');
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_run_abandon (bigint, bigint, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_run_abandon (bigint, bigint, text) TO service_role;
COMMENT ON FUNCTION public.t_survey_run_abandon (bigint, bigint, text) IS 'Abandon an active guided-demo run with a reason (for example live_job).';

-- ---------------------------------------------------------------------------------------------
-- function t_survey_run_report(p_slug, p_invite_slug DEFAULT NULL) -> jsonb
--   Returns {result: 'ok' | 'unknown_survey' | 'wrong_kind', survey: {survey_id, slug, kind, updated_at},
--     counts: {people, riders (= people, kept for old callers), runs, completed_runs, in_progress, latest_yes, latest_no, invited,
--       invited_not_run},
--     riders: [{ref, name, runs, completed_runs, latest_answer, latest_answer_at, last_started_at, active, invited, + rider_id (= ref)
--       for the rider bot only}]}. The row list keeps the key 'riders' for both bots (one row per person).
--   people (count) = people with at least one run; in_progress = active runs not yet past expires_at; latest_answer = the answer to
--     definition.question.id in the person's most recent COMPLETED run; latest_yes / latest_no count people whose latest_answer is
--     'y' / 'n'. invited = recipient of the invite survey p_invite_slug with send_state 'sent' (NULL or unknown invite slug: none);
--     rider bot only, because t_survey_recipient registers riders only. Invited riders who never ran the demo are listed with runs 0.
--     Ordered by ref. name comes from t_demo_identity(the survey's bot, the person's latest run tuid, or the invite recipient's tuid),
--     so it is NULL for a person who is no longer linked (and may be NULL for an admin with no Telegram first name).
--   Data: read-only (STABLE).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_survey_run_report (p_slug text, p_invite_slug text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_survey t_survey%ROWTYPE;
    v_qid text;
    v_people jsonb;
    v_ran integer;
    v_counts jsonb;
BEGIN
    SELECT * INTO v_survey
    FROM t_survey
    WHERE slug = p_slug;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_survey');
    END IF;
    IF v_survey.kind <> 'guided_demo' THEN
        RETURN jsonb_build_object('result', 'wrong_kind');
    END IF;
    v_qid := v_survey.definition -> 'question' ->> 'id';
    SELECT coalesce(jsonb_agg(((to_jsonb(x) - 'sort_ref') || CASE WHEN v_survey.bot_key = 'rider' THEN
                    jsonb_build_object('rider_id', x.ref)
                ELSE
                    '{}'::jsonb
                END) ORDER BY x.sort_ref), '[]'::jsonb) INTO v_people
    FROM (
        SELECT u.ref AS sort_ref, u.ref AS ref, ident.name AS name, (
                SELECT count(*)
                FROM t_survey_run r
                WHERE r.survey_id = v_survey.survey_id
                    AND r.recipient_ref = u.ref) AS runs, (
                SELECT count(*)
                FROM t_survey_run r
                WHERE r.survey_id = v_survey.survey_id
                    AND r.recipient_ref = u.ref
                    AND r.state = 'completed') AS completed_runs, l.answers -> v_qid ->> 'opt' AS latest_answer, l.answers -> v_qid ->> 'at' AS latest_answer_at, (
                SELECT max(r.started_at)
                FROM t_survey_run r
                WHERE r.survey_id = v_survey.survey_id
                    AND r.recipient_ref = u.ref) AS last_started_at, EXISTS (
                SELECT 1
                FROM t_survey_run r
                WHERE r.survey_id = v_survey.survey_id
                    AND r.recipient_ref = u.ref
                    AND r.state = 'active'
                    AND r.expires_at > now()) AS active, EXISTS (
                SELECT 1
                FROM t_survey_recipient ir
                JOIN t_survey i ON i.survey_id = ir.survey_id
                WHERE v_survey.bot_key = 'rider'
                    AND i.slug = p_invite_slug
                    AND ir.recipient_ref = u.ref
                    AND ir.send_state = 'sent') AS invited
        FROM (
            SELECT DISTINCT ON (c.ref)
                c.ref, c.tuid
            FROM (
                SELECT r.recipient_ref AS ref, r.tuid, r.run_id AS ord
                FROM t_survey_run r
                WHERE r.survey_id = v_survey.survey_id
                UNION ALL
                SELECT ir.recipient_ref, ir.tuid, 0
                FROM t_survey_recipient ir
                JOIN t_survey i ON i.survey_id = ir.survey_id
                WHERE v_survey.bot_key = 'rider'
                    AND i.slug = p_invite_slug
                    AND ir.send_state = 'sent') c
            ORDER BY c.ref, c.ord DESC) u
    LEFT JOIN LATERAL (
        SELECT d.name
        FROM t_demo_identity (v_survey.bot_key, u.tuid) d) ident ON TRUE
    LEFT JOIN LATERAL (
        SELECT r.answers
        FROM t_survey_run r
        WHERE r.survey_id = v_survey.survey_id
            AND r.recipient_ref = u.ref
            AND r.state = 'completed'
        ORDER BY r.completed_at DESC, r.run_id DESC
        LIMIT 1) l ON TRUE) x;
    SELECT count(*) INTO v_ran
    FROM jsonb_array_elements(v_people) e
    WHERE (e ->> 'runs')::integer > 0;
    v_counts := jsonb_build_object('people', v_ran, 'runs', (
            SELECT count(*)
            FROM t_survey_run
            WHERE survey_id = v_survey.survey_id), 'completed_runs', (
            SELECT count(*)
            FROM t_survey_run
            WHERE survey_id = v_survey.survey_id
                AND state = 'completed'), 'in_progress', (
            SELECT count(*)
            FROM t_survey_run
            WHERE survey_id = v_survey.survey_id
                AND state = 'active'
                AND expires_at > now()), 'latest_yes', (
            SELECT count(*)
            FROM jsonb_array_elements(v_people) e
            WHERE e ->> 'latest_answer' = 'y'), 'latest_no', (
            SELECT count(*)
            FROM jsonb_array_elements(v_people) e
            WHERE e ->> 'latest_answer' = 'n'), 'invited', (
            SELECT count(*)
            FROM jsonb_array_elements(v_people) e
            WHERE (e ->> 'invited')::boolean), 'invited_not_run', (
            SELECT count(*)
            FROM jsonb_array_elements(v_people) e
            WHERE (e ->> 'invited')::boolean
                AND (e ->> 'runs')::integer = 0));
    RETURN jsonb_build_object('result', 'ok', 'survey', jsonb_build_object('survey_id', v_survey.survey_id, 'slug', v_survey.slug, 'kind', v_survey.kind, 'updated_at', v_survey.updated_at), 'counts', v_counts || jsonb_build_object('riders', v_ran), 'riders', v_people);
END;
$$;

REVOKE ALL ON FUNCTION public.t_survey_run_report (text, text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_survey_run_report (text, text) TO service_role;
COMMENT ON FUNCTION public.t_survey_run_report (text, text) IS 'Operator report for a guided demo (rider or restaurant): counts and one row per person (latest answer, runs, invited), joined to the invite survey for the rider demo.';
