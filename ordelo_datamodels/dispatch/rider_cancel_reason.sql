-- =============================================================================================
-- ordelo_datamodels/dispatch/rider_cancel_reason.sql
-- The reasons a rider can give for cancelling an assigned job, and the RPC that records the one they chose.
-- =============================================================================================
-- LIVE CHECK    matched live 2026-12-08 (drift_check, applied that day; plans/telegram-rider-cancel-job-card-plan.md D4, D5). Seed row not inserted: the function default is used.
-- OBJECTS       fn     rider_cancel_reasons() -> jsonb
--                   The reasons in display order, from ordelo_config RIDER_CANCEL_REASONS, else the default list.
--               fn     rider_cancel_reason_set(p_dispatch_id bigint, p_rider_id text, p_code text) -> jsonb
--                   Record the rider's chosen reason (its label) on the cancelled dispatch; first reason wins.
--               config RIDER_CANCEL_REASONS (ordelo_config row; JSON object code -> label; optional, seed below)
-- REQUIRES      core/ordelo_config.sql
--               dispatch/delivery_dispatch.sql
--               agent_threads/rider_threads.sql (sets delivery_dispatch.thread_id)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE OR REPLACE. No BEGIN/COMMIT: each statement stands alone.
--               Apply it before deploying the code that calls it (ordelo/cancel_reasons.py).
-- SIDE EFFECTS  rider_cancel_reason_set writes delivery_dispatch.reason_for_decline and status_update_dtts only.
-- HOW IT FITS   Delivery order journey, stage 6 'deliver' (see dispatch/dispatch_cancel_before_pickup.sql): a cancel reason is
--               optional and comes after dispatch_cancel_before_pickup(); the rider thread is already closed, so a reason tap
--               needs no agent. Telegram shows the reasons as buttons on the job card, WhatsApp as a list message.
-- LIFECYCLE     reason_for_decline: NULL (= not given) -> a reason label. A real label is final. A legacy 'not given%' value
--               (written by rider_thread_open on older cancels) may be overwritten.
-- CALLED BY     rider_cancel_reasons:
--                 python    ordelo/cancel_reasons.py: reasons()
--               rider_cancel_reason_set:
--                 python    ordelo/cancel_reasons.py: record()
-- PYTHON MODEL  ordelo/cancel_reasons.py (CancelReason, ReasonOutcome)
-- SECURITY      RLS n/a (no table). Both functions: REVOKE ALL FROM PUBLIC, anon, authenticated; GRANT EXECUTE TO service_role;
--               called with client_ordelo_service.
-- TESTS         tests/sql/test_rider_cancel_reason_sql.py
--               tests/ordelo/test_cancel_reasons.py
-- GOTCHAS       Key order comes from json_each (not jsonb, which sorts keys). At most 10 rows (WhatsApp list limit); a label is
--               at most 24 characters (WhatsApp row title); a code matches ^[a-z][a-z0-9_]{0,15}$. Invalid entries are skipped;
--               bad JSON or an empty result falls back to the default list.
--               reason_for_decline stores the LABEL the rider saw.
--               A later rider's cancel of the same order deletes this dispatch row (dispatch_cancel_before_pickup), after which
--               a reason tap answers not_found.
-- SEE ALSO      dispatch/dispatch_cancel_before_pickup.sql
--               agent_threads/rider_threads.sql
-- =============================================================================================
-- Seed (operator SQL; the default also lives in rider_cancel_reasons(), so a missing key behaves exactly like this row):
--   INSERT INTO ordelo_config (config_key, config_value) VALUES ('RIDER_CANCEL_REASONS',
--     '{"vehicle":"Vehicle problem","far":"Too far / wrong area","personal":"Personal emergency","restaurant":"Restaurant delay","other":"Something else"}')
--   ON CONFLICT (config_key) DO NOTHING;

-- ---------------------------------------------------------------------------------------------
-- function rider_cancel_reasons() -> jsonb
--   [{"code": "vehicle", "label": "Vehicle problem"}, ...] in display order.
--   Reads ordelo_config RIDER_CANCEL_REASONS (a JSON OBJECT code -> label). Entries whose code does not match
--   ^[a-z][a-z0-9_]{0,15}$ or whose trimmed label is not 1-24 characters are skipped; at most 10 are kept. A missing,
--   invalid or empty value gives the default list.
--   Data: reads ordelo_config.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rider_cancel_reasons ()
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public
    AS $$
DECLARE
    v_config text;
    v_result jsonb;
BEGIN
    SELECT
        config_value INTO v_config
    FROM
        ordelo_config
    WHERE
        config_key = 'RIDER_CANCEL_REASONS';

    IF v_config IS NOT NULL THEN
        BEGIN
            SELECT
                jsonb_agg(jsonb_build_object('code', x.code, 'label', x.label) ORDER BY x.ord) INTO v_result
            FROM (
                SELECT
                    e.key AS code,
                    btrim(e.value #>> '{}') AS label,
                    e.ord
                FROM
                    json_each(v_config::json)
                    WITH ORDINALITY AS e (key, value, ord)
                WHERE
                    json_typeof(e.value) = 'string'
                    AND e.key ~ '^[a-z][a-z0-9_]{0,15}$'
                    AND length(btrim(e.value #>> '{}')) BETWEEN 1 AND 24
                ORDER BY
                    e.ord
                LIMIT 10) x;
        EXCEPTION
            WHEN OTHERS THEN
                v_result := NULL; -- bad JSON, or not an object
        END;
    END IF;
    RETURN coalesce(v_result, '[{"code":"vehicle","label":"Vehicle problem"},{"code":"far","label":"Too far / wrong area"},{"code":"personal","label":"Personal emergency"},{"code":"restaurant","label":"Restaurant delay"},{"code":"other","label":"Something else"}]'::jsonb);
END;
$$;

REVOKE ALL ON FUNCTION public.rider_cancel_reasons () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rider_cancel_reasons () TO service_role;

-- ---------------------------------------------------------------------------------------------
-- function rider_cancel_reason_set(p_dispatch_id bigint, p_rider_id text, p_code text) -> jsonb
--   Record a rider's reason for a cancellation they made. Returns
--   {"result", "dispatch_id", "order_number", "code", "label"} where result is
--     not_found      no such dispatch
--     not_yours      the dispatch belongs to another rider
--     not_cancelled  the dispatch is not 'declined', or never had a thread (a plain offer decline)
--     unknown_code   p_code is not in rider_cancel_reasons()
--     already_set    a real reason is already stored (label = the stored text); nothing changes
--     recorded       reason_for_decline = the label, status_update_dtts = now
--   Idempotent: a repeated tap returns already_set. The first reason wins; NULL and a legacy 'not given%' value are overwritten.
--   Data: reads rider_cancel_reasons(); locks and writes one delivery_dispatch row.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rider_cancel_reason_set (p_dispatch_id bigint, p_rider_id text, p_code text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    d delivery_dispatch%ROWTYPE;
    v_label text;
BEGIN
    SELECT
        * INTO d
    FROM
        delivery_dispatch
    WHERE
        dispatch_id = p_dispatch_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found', 'dispatch_id', p_dispatch_id);
    END IF;
    IF d.rider_id IS DISTINCT FROM p_rider_id THEN
        RETURN jsonb_build_object('result', 'not_yours', 'dispatch_id', p_dispatch_id);
    END IF;
    -- thread_id is set only when the dispatch is assigned (rider_thread_open); a plain offer decline has none.
    IF d.status <> 'declined' OR d.thread_id IS NULL THEN
        RETURN jsonb_build_object('result', 'not_cancelled', 'dispatch_id', p_dispatch_id, 'order_number', d.order_number);
    END IF;

    SELECT
        r ->> 'label' INTO v_label
    FROM
        jsonb_array_elements(rider_cancel_reasons ()) r
    WHERE
        r ->> 'code' = p_code;

    IF v_label IS NULL THEN
        RETURN jsonb_build_object('result', 'unknown_code', 'dispatch_id', p_dispatch_id, 'order_number', d.order_number, 'code', p_code);
    END IF;
    IF d.reason_for_decline IS NOT NULL AND d.reason_for_decline NOT LIKE 'not given%' THEN
        RETURN jsonb_build_object('result', 'already_set', 'dispatch_id', p_dispatch_id, 'order_number', d.order_number, 'code', p_code, 'label', d.reason_for_decline);
    END IF;

    UPDATE
        delivery_dispatch
    SET
        reason_for_decline = v_label,
        status_update_dtts = CURRENT_TIMESTAMP
    WHERE
        dispatch_id = p_dispatch_id;

    RETURN jsonb_build_object('result', 'recorded', 'dispatch_id', p_dispatch_id, 'order_number', d.order_number, 'code', p_code, 'label', v_label);
END;
$$;

REVOKE ALL ON FUNCTION public.rider_cancel_reason_set (bigint, text, text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rider_cancel_reason_set (bigint, text, text) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them. Applied to live only with owner approval; until then they exist only in this file.
-- ---------------------------------------------------------------------------------------------
COMMENT ON FUNCTION public.rider_cancel_reasons () IS 'The reasons in display order, from ordelo_config RIDER_CANCEL_REASONS, else the default list.';

COMMENT ON FUNCTION public.rider_cancel_reason_set (p_dispatch_id bigint, p_rider_id text, p_code text) IS 'Record the rider''s chosen reason (its label) on the cancelled dispatch; first reason wins.';
