-- =============================================================================================
-- ordelo_datamodels/dispatch/delivery_failure.sql
-- Failed Delivery: operations record that a collected order was not delivered, and the follow-up work is tracked once.
-- =============================================================================================
-- LIVE CHECK    New 2026-12 (restaurant-agents plans/elas-move-and-delivery-support.md, section 4.4). Not applied to live yet.
-- OBJECTS       table  delivery_failure
--                          One row per failed order: who recorded it and why, plus the progress of the four follow-up steps
--                          (customer released, customer told, rider thread closed, rider told) and the alerts already raised.
--               fn     delivery_record_failed(p_order_number text, p_dispatch_id bigint, p_reason text, p_operator text) -> jsonb
--                          result: recorded | already_failed | already_completed | not_picked_up | invalid | disabled. Operators only.
--               fn     delivery_failure_row(p_failure delivery_failure) -> jsonb
--                          internal: the row as the RPCs return it (never the operator).
--               fn     delivery_failure_get(p_order_number text) -> jsonb
--                          result: found | not_found
--               fn     delivery_failure_pending(p_limit integer) -> jsonb
--                          array of rows with unfinished steps, each with the delivery summary, rider and rider thread.
--               fn     delivery_failure_mark(p_event_key text, p_step text) -> jsonb
--                          result: marked | already_marked | not_found
--               fn     delivery_failure_claim_notice(p_event_key text, p_notice text) -> jsonb
--                          result: claimed | already_claimed | not_found. At most one 'claimed' per notice, ever.
--               fn     delivery_failure_finish_notice(p_event_key text, p_notice text, p_ok boolean) -> jsonb
--                          result: finished | not_found
--               fn     delivery_failure_claim_alerts() -> jsonb
--                          array of stuck steps a person must look at; each is returned once.
-- REQUIRES      dispatch/delivery_dispatch.sql, delivery/delivery_detail.sql, delivery/delivery_summary.sql (status 'failed'),
--               dispatch/delivery_inflight.sql, dispatch/rider_pickup_alert.sql, core/ordelo_config.sql, food_order,
--               notifications/order_customer_event.sql.
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent (IF NOT EXISTS, CREATE OR REPLACE). No BEGIN/COMMIT.
--               Apply migrations/2026-12-delivery-failed-status.sql first (the installed CHECKs reject 'failed').
--               Recording stays off until ordelo_config DELIVERY_FAILED_ENABLED is 'true': set it only when every reader of
--               the new status is deployed (both apps, the order page, the Ordelo chat).
-- SIDE EFFECTS  delivery_record_failed, in one transaction: dispatch, detail and summary become 'failed'; the inflight row is
--               deleted; pending rider_pickup_alert rows become 'superseded'; one order_customer_event 'delivery_failed' and
--               one delivery_failure row are written. No payment, refund, payout or HTTP call. No cron job of its own.
-- HOW IT FITS   Operator (database-operations skill) -> delivery_record_failed -> this row.
--                 /customer-hooks/outbox-sweep (every minute) and the operator command -> reconcile_failed_deliveries():
--                   delivery_failure_pending -> POST {app}/rider-event-hooks/{ref}/delivery-failed (WhatsApp orders)
--                     -> the restaurant app reads delivery_failure_get, releases the customer, claims and sends the notice
--                     -> its answer 'not_retained' -> delivery_failure_mark(.., 'customer_released')
--                   -> claim the rider notice, run the rider agent once, close its thread -> delivery_failure_mark(.., 'rider_closed')
--                   -> delivery_failure_claim_alerts -> Overwatch.
--                 The order page and the Ordelo chat read order_progress (state 'failed') and need nothing from here.
--               A web order has no restaurant-app chat (ADR 0003): its customer steps are 'not_applicable' from the start.
--               The customer event's webhook_type is 'delivery-failed-recorded', which no app route has, on purpose: the notifier
--                 then marks its outbox row 'skipped' and the only sender stays the sweep above.
-- LIFECYCLE     notice: pending -> claimed -> sent | failed; not_applicable is final. Claimed is never handed out again.
--               customer_released_at and rider_closed_at are set once. Rows are kept (deleted only with their dispatch).
-- CALLED BY     delivery_record_failed: operator command only (ordelo_ops, database-operations skill), over the direct connection.
--               delivery_failure_pending, _mark, _claim_notice (rider), _finish_notice (rider), _claim_alerts:
--                 utils_common/notify/failed_delivery.py (OrdeloAgent).
--               delivery_failure_get, _claim_notice (customer), _finish_notice (customer): restaurant-agents
--                 restaurant_agent_runtime/services/order_management/delivery_failure.py, directly over RPC.
-- PYTHON MODEL  utils_common/notify/failed_delivery.py; restaurant-agents delivery_failure.py
-- SECURITY      RLS on, no policies; table and functions revoked from PUBLIC, anon, authenticated; EXECUTE to service_role,
--               except delivery_record_failed and delivery_failure_row: owner only, so no REST client can record a failure.
--               Functions are SECURITY DEFINER with a pinned search_path. The operator name never leaves the table and
--               delivery_failure_pending removes both confirmation codes from the summary.
-- TESTS         tests/sql/test_delivery_failure_sql.py
-- GOTCHAS       Same lock order as dispatch_complete_func(): the dispatch row first. The first final outcome wins.
--               A rider's exit request, a customer complaint or a support case never records a failure.
--               A failed job is not 'completed', so it is absent from the completed-jobs list and the payout report; the
--                 payout is decided by hand.
-- SEE ALSO      dispatch/dispatch_complete_func.sql, notifications/order_progress.sql, docs/delivery_process.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table delivery_failure
--   One failed order. event_key = 'delivery_failed:<dispatch_id>' names it in every message and claim.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.delivery_failure (
    event_key text PRIMARY KEY,
    order_number text NOT NULL UNIQUE,
    dispatch_id integer NOT NULL REFERENCES public.delivery_dispatch (dispatch_id) ON DELETE CASCADE,
    reason text NOT NULL CHECK (reason IN ('refused_by_customer')),
    operator text NOT NULL, -- who recorded it; never returned by an RPC
    web boolean NOT NULL, -- food_order.origin_channel = 'web': no restaurant-app chat to release
    recorded_at timestamptz NOT NULL DEFAULT now(),
    customer_released_at timestamptz, -- the restaurant app no longer holds this order
    customer_notice_status text NOT NULL DEFAULT 'pending' CHECK (customer_notice_status IN ('pending', 'claimed', 'sent', 'failed', 'not_applicable')),
    customer_notice_at timestamptz, -- last change of customer_notice_status
    rider_closed_at timestamptz, -- the rider thread of the dispatch is closed
    rider_notice_status text NOT NULL DEFAULT 'pending' CHECK (rider_notice_status IN ('pending', 'claimed', 'sent', 'failed', 'not_applicable')),
    rider_notice_at timestamptz, -- last change of rider_notice_status
    alerted text[] NOT NULL DEFAULT '{}' -- alert kinds already handed out
);

CREATE INDEX IF NOT EXISTS delivery_failure_open_idx ON public.delivery_failure (recorded_at)
WHERE
    customer_released_at IS NULL OR rider_closed_at IS NULL;

COMMENT ON TABLE public.delivery_failure IS 'Failed Delivery: a collected order that operations recorded as not delivered, with the progress of each follow-up step.';

ALTER TABLE public.delivery_failure ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.delivery_failure FROM PUBLIC, anon, authenticated;

-- ---------------------------------------------------------------------------------------------
-- function delivery_record_failed(p_order_number text, p_dispatch_id bigint, p_reason text, p_operator text) -> jsonb
--   Record, once, that the current rider collected the order and could not hand it over.
--   result  invalid            a blank argument, an unknown reason, or a dispatch that is not this order's; nothing written
--           already_failed     recorded before: {event_key} of the first record; nothing written
--           already_completed  the delivery completed first; nothing written
--           not_picked_up      the dispatch is not 'pickedup'; nothing written (before pickup, use the cancel path)
--           disabled           ordelo_config DELIVERY_FAILED_ENABLED is not 'true'; nothing written
--           recorded           {event_key}
--   Locks the dispatch row first, as dispatch_complete_func() does, so a competing completion waits and then sees 'failed'.
--   Data: writes delivery_dispatch, delivery_detail, delivery_summary, delivery_inflight, rider_pickup_alert,
--   order_customer_event, delivery_failure.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_record_failed (p_order_number text, p_dispatch_id bigint, p_reason text, p_operator text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := nullif(btrim(p_order_number), '');
    v_operator text := left(nullif(btrim(p_operator), ''), 100);
    v_key text := 'delivery_failed:' || p_dispatch_id;
    v_dispatch public.delivery_dispatch;
    v_origin text;
    v_payload jsonb;
BEGIN
    IF v_order IS NULL OR p_dispatch_id IS NULL OR v_operator IS NULL OR p_reason IS DISTINCT FROM 'refused_by_customer' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    SELECT
        * INTO v_dispatch
    FROM
        public.delivery_dispatch d
    WHERE
        d.dispatch_id = p_dispatch_id
        AND d.order_number = v_order
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'invalid');
    ELSIF v_dispatch.status = 'failed' THEN
        RETURN jsonb_build_object('result', 'already_failed', 'event_key', v_key);
    ELSIF v_dispatch.status = 'completed' THEN
        RETURN jsonb_build_object('result', 'already_completed');
    ELSIF v_dispatch.status <> 'pickedup' THEN
        RETURN jsonb_build_object('result', 'not_picked_up');
    ELSIF NOT EXISTS (
        SELECT
            1
        FROM
            public.ordelo_config c
        WHERE
            c.config_key = 'DELIVERY_FAILED_ENABLED'
            AND lower(btrim(c.config_value)) = 'true') THEN
        RETURN jsonb_build_object('result', 'disabled');
    END IF;
    UPDATE
        public.delivery_dispatch
    SET
        status = 'failed',
        status_update_dtts = CURRENT_TIMESTAMP
    WHERE
        dispatch_id = p_dispatch_id;
    UPDATE
        public.delivery_detail
    SET
        status = 'failed'
    WHERE
        dispatch_id = p_dispatch_id;
    UPDATE
        public.delivery_summary
    SET
        status = 'failed'
    WHERE
        order_number = v_order;
    DELETE FROM public.delivery_inflight
    WHERE dispatch_id = p_dispatch_id;
    UPDATE
        public.rider_pickup_alert
    SET
        status = 'superseded'
    WHERE
        dispatch_id = p_dispatch_id
        AND status = 'pending';
    SELECT
        f.origin_channel INTO v_origin
    FROM
        public.food_order f
    WHERE
        f.order_number = v_order;
    IF FOUND THEN
        v_payload := jsonb_build_object('dispatch_id', p_dispatch_id);
        -- Same shape as CustomerOrderEvent.data() in utils_common/notify/customer_notifier.py.
        INSERT INTO public.order_customer_event (order_number, event_key, event_type, data)
            VALUES (v_order, v_key, 'delivery_failed', jsonb_build_object('webhook_type', 'delivery-failed-recorded', 'payload', v_payload, 'body_json', v_payload::text, 'path_suffix', '', 'follow_redirects', FALSE))
        ON CONFLICT (order_number, event_key)
            DO NOTHING;
    END IF;
    INSERT INTO public.delivery_failure (event_key, order_number, dispatch_id, reason, OPERATOR, web, customer_notice_status)
        VALUES (v_key, v_order, p_dispatch_id, p_reason, v_operator, coalesce(v_origin = 'web', FALSE), CASE WHEN v_origin = 'web' THEN
                'not_applicable'
            ELSE
                'pending'
            END);
    RETURN jsonb_build_object('result', 'recorded', 'event_key', v_key);
END;
$$;

COMMENT ON FUNCTION public.delivery_record_failed (text, bigint, text, text) IS 'Operators only: record a collected order as a Failed Delivery. result: recorded | already_failed | already_completed | not_picked_up | invalid | disabled.';

-- ---------------------------------------------------------------------------------------------
-- function delivery_failure_row(p_failure delivery_failure) -> jsonb
--   Internal: one row as the RPCs return it: order_number, dispatch_id, reason, recorded_at, event_key, customer_id, web and
--   the four progress fields. Never the operator. Data: reads delivery_summary (customer_id).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_failure_row (p_failure public.delivery_failure)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        jsonb_build_object('order_number', p_failure.order_number, 'dispatch_id', p_failure.dispatch_id, 'reason', p_failure.reason, 'recorded_at', p_failure.recorded_at, 'event_key', p_failure.event_key, 'web', p_failure.web, 'customer_released_at', p_failure.customer_released_at, 'customer_notice_status', p_failure.customer_notice_status, 'rider_closed_at', p_failure.rider_closed_at, 'rider_notice_status', p_failure.rider_notice_status, 'customer_id', (
                SELECT
                    s.customer_id
                FROM public.delivery_summary s
                WHERE
                    s.order_number = p_failure.order_number))
$$;

COMMENT ON FUNCTION public.delivery_failure_row (public.delivery_failure) IS 'Internal: a delivery_failure row as returned to callers, without the operator.';

-- ---------------------------------------------------------------------------------------------
-- function delivery_failure_get(p_order_number text) -> jsonb
--   The committed failure of one order: {result: found, ...delivery_failure_row} or {result: not_found}.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_failure_get (p_order_number text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    SELECT
        coalesce((
            SELECT
                jsonb_build_object('result', 'found') || public.delivery_failure_row (f)
            FROM public.delivery_failure f
            WHERE
                f.order_number = p_order_number), jsonb_build_object('result', 'not_found'))
$$;

COMMENT ON FUNCTION public.delivery_failure_get (text) IS 'The recorded Failed Delivery of one order. result: found | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function delivery_failure_pending(p_limit integer DEFAULT 20) -> jsonb
--   Failures with an unfinished step (customer not released, or rider thread not closed), oldest first, as an array of
--   delivery_failure_row plus rider_id, thread_id (the rider thread of the dispatch) and delivery_summary (without codes).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_failure_pending (p_limit integer DEFAULT 20)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    SELECT
        coalesce(jsonb_agg(public.delivery_failure_row (f) || jsonb_build_object('rider_id', d.rider_id, 'thread_id', d.thread_id, 'delivery_summary', to_jsonb (s) - 'rest_confirmation_code' - 'cust_confirmation_code')
            ORDER BY f.recorded_at, f.event_key), '[]'::jsonb)
    FROM (
        SELECT
            *
        FROM
            public.delivery_failure p
        WHERE (NOT p.web
            AND p.customer_released_at IS NULL)
        OR p.rider_closed_at IS NULL
    ORDER BY
        p.recorded_at,
        p.event_key
    LIMIT greatest(coalesce(p_limit, 20), 0)) o
    JOIN public.delivery_failure f ON f.event_key = o.event_key
    JOIN public.delivery_dispatch d ON d.dispatch_id = f.dispatch_id
    LEFT JOIN public.delivery_summary s ON s.order_number = f.order_number
$$;

COMMENT ON FUNCTION public.delivery_failure_pending (integer) IS 'Failed Deliveries with an unfinished follow-up step, oldest first, with summary (no codes), rider and rider thread.';

-- ---------------------------------------------------------------------------------------------
-- function delivery_failure_mark(p_event_key text, p_step text) -> jsonb
--   Finish one step: 'customer_released' or 'rider_closed'. result: marked | already_marked | not_found (also an unknown step).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_failure_mark (p_event_key text, p_step text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF p_step = 'customer_released' THEN
        UPDATE
            public.delivery_failure
        SET
            customer_released_at = now()
        WHERE
            event_key = p_event_key
            AND customer_released_at IS NULL;
    ELSIF p_step = 'rider_closed' THEN
        UPDATE
            public.delivery_failure
        SET
            rider_closed_at = now()
        WHERE
            event_key = p_event_key
            AND rider_closed_at IS NULL;
    ELSE
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF FOUND THEN
        RETURN jsonb_build_object('result', 'marked');
    END IF;
    RETURN jsonb_build_object('result', CASE WHEN EXISTS (
            SELECT
                1
            FROM public.delivery_failure
            WHERE
                event_key = p_event_key) THEN
            'already_marked'
        ELSE
            'not_found'
        END);
END;
$$;

COMMENT ON FUNCTION public.delivery_failure_mark (text, text) IS 'Finish one follow-up step (customer_released | rider_closed). result: marked | already_marked | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function delivery_failure_claim_notice(p_event_key text, p_notice text) -> jsonb
--   Take the right to send one notice ('customer' or 'rider'). One conditional UPDATE from 'pending', so exactly one caller
--   ever gets 'claimed' and a crash after it is never repeated. result: claimed | already_claimed | not_found.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_failure_claim_notice (p_event_key text, p_notice text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF p_notice = 'customer' THEN
        UPDATE
            public.delivery_failure
        SET
            customer_notice_status = 'claimed',
            customer_notice_at = now()
        WHERE
            event_key = p_event_key
            AND customer_notice_status = 'pending';
    ELSIF p_notice = 'rider' THEN
        UPDATE
            public.delivery_failure
        SET
            rider_notice_status = 'claimed',
            rider_notice_at = now()
        WHERE
            event_key = p_event_key
            AND rider_notice_status = 'pending';
    ELSE
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF FOUND THEN
        RETURN jsonb_build_object('result', 'claimed');
    END IF;
    RETURN jsonb_build_object('result', CASE WHEN EXISTS (
            SELECT
                1
            FROM public.delivery_failure
            WHERE
                event_key = p_event_key) THEN
            'already_claimed'
        ELSE
            'not_found'
        END);
END;
$$;

COMMENT ON FUNCTION public.delivery_failure_claim_notice (text, text) IS 'Claim one notice (customer | rider) before sending it, at most once ever. result: claimed | already_claimed | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function delivery_failure_finish_notice(p_event_key text, p_notice text, p_ok boolean) -> jsonb
--   Record how a claimed notice ended: 'sent' or 'failed'. result: finished | not_found (nothing claimed under that key).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_failure_finish_notice (p_event_key text, p_notice text, p_ok boolean)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_status text := CASE WHEN p_ok THEN
        'sent'
    ELSE
        'failed'
    END;
BEGIN
    IF p_notice = 'customer' THEN
        UPDATE
            public.delivery_failure
        SET
            customer_notice_status = v_status,
            customer_notice_at = now()
        WHERE
            event_key = p_event_key
            AND customer_notice_status = 'claimed';
    ELSIF p_notice = 'rider' THEN
        UPDATE
            public.delivery_failure
        SET
            rider_notice_status = v_status,
            rider_notice_at = now()
        WHERE
            event_key = p_event_key
            AND rider_notice_status = 'claimed';
    ELSE
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    RETURN jsonb_build_object('result', CASE WHEN FOUND THEN
            'finished'
        ELSE
            'not_found'
        END);
END;
$$;

COMMENT ON FUNCTION public.delivery_failure_finish_notice (text, text, boolean) IS 'Record the outcome of a claimed notice (sent | failed). result: finished | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function delivery_failure_claim_alerts() -> jsonb
--   Steps that need a person, each returned once: [{event_key, order_number, dispatch_id, kind}].
--     customer_release  the restaurant app still holds the order 10 minutes after the record (WhatsApp orders)
--     customer_notice   the customer was probably not told: the notice failed, stayed 'claimed' for 5 minutes, or was
--                       never claimed 5 minutes after the release
--     rider_notice      the same for the rider (never claimed: 10 minutes after the record)
--   Data: appends the kinds to delivery_failure.alerted (rows locked, SKIP LOCKED, so two sweeps never both get one).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_failure_claim_alerts ()
    RETURNS jsonb
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = public
    AS $$
    WITH open_rows AS (
        SELECT
            *
        FROM
            public.delivery_failure
        WHERE
            customer_released_at IS NULL
            OR rider_closed_at IS NULL
            OR customer_notice_status IN ('pending', 'claimed', 'failed')
            OR rider_notice_status IN ('pending', 'claimed', 'failed')
        FOR UPDATE
            SKIP LOCKED
),
due AS (
    SELECT
        o.event_key,
        o.order_number,
        o.dispatch_id,
        k.kind
    FROM
        open_rows o
        CROSS JOIN LATERAL (
            VALUES ('customer_release', NOT o.web
                    AND o.customer_released_at IS NULL
                    AND o.recorded_at <= now() - interval '10 minutes'),
                ('customer_notice', o.customer_notice_status = 'failed'
                    OR (o.customer_notice_status = 'claimed'
                        AND o.customer_notice_at <= now() - interval '5 minutes')
                    OR (o.customer_notice_status = 'pending'
                        AND o.customer_released_at <= now() - interval '5 minutes')),
                ('rider_notice', o.rider_notice_status = 'failed'
                    OR (o.rider_notice_status = 'claimed'
                        AND o.rider_notice_at <= now() - interval '5 minutes')
                    OR (o.rider_notice_status = 'pending'
                        AND o.recorded_at <= now() - interval '10 minutes'))) AS k (kind, is_due)
    WHERE
        k.is_due
        AND NOT k.kind = ANY (o.alerted)
),
marked AS (
    UPDATE
        public.delivery_failure f
    SET
        alerted = f.alerted || d.kinds
    FROM (
        SELECT
            event_key,
            array_agg(kind) AS kinds
        FROM
            due
        GROUP BY
            event_key) d
    WHERE
        f.event_key = d.event_key
    RETURNING
        f.event_key
)
SELECT
    coalesce(jsonb_agg(jsonb_build_object('event_key', due.event_key, 'order_number', due.order_number, 'dispatch_id', due.dispatch_id, 'kind', due.kind)
        ORDER BY due.event_key, due.kind), '[]'::jsonb)
FROM
    due
    JOIN marked USING (event_key)
$$;

COMMENT ON FUNCTION public.delivery_failure_claim_alerts () IS 'Failed Delivery steps that need a person, each returned once: customer_release | customer_notice | rider_notice.';

REVOKE ALL ON FUNCTION public.delivery_record_failed (text, bigint, text, text), public.delivery_failure_row (public.delivery_failure) FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.delivery_failure_get (text), public.delivery_failure_pending (integer), public.delivery_failure_mark (text, text), public.delivery_failure_claim_notice (text, text), public.delivery_failure_finish_notice (text, text, boolean), public.delivery_failure_claim_alerts () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.delivery_failure_get (text), public.delivery_failure_pending (integer), public.delivery_failure_mark (text, text), public.delivery_failure_claim_notice (text, text), public.delivery_failure_finish_notice (text, text, boolean), public.delivery_failure_claim_alerts () TO service_role;

-- =============================================================================================
-- EXAMPLES AND OPERATOR SQL (commented out: applying this file never runs them; copy what you need)
-- =============================================================================================
-- Switch recording on (only when every reader is deployed) or off again:
-- INSERT INTO ordelo_config (config_key, config_value, description) VALUES ('DELIVERY_FAILED_ENABLED', 'true', 'Operators may record a Failed Delivery (dispatch/delivery_failure.sql)')
--   ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value;
