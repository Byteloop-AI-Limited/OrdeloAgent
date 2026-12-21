-- Production apply script for the ELAS delivery-support release (21 Dec 2026). Applied: 21 Dec 2026 11:26 GMT.
-- Only the statements that differ from live (live = b70fe19c, compared 21 Dec 2026). Definitions live in ordelo_datamodels/.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '60s';

-- migrations/2026-12-delivery-failed-status.sql
ALTER TABLE public.delivery_dispatch DROP CONSTRAINT IF EXISTS delivery_dispatch_status_check;
ALTER TABLE public.delivery_dispatch ADD CONSTRAINT delivery_dispatch_status_check CHECK (((status)::text = ANY ((ARRAY['unassigned'::character varying, 'timedout'::character varying, 'declined'::character varying, 'accepted'::character varying, 'missed'::character varying, 'assigned'::character varying, 'pickedup'::character varying, 'completed'::character varying, 'failed'::character varying])::text[])));
ALTER TABLE public.delivery_detail DROP CONSTRAINT IF EXISTS delivery_detail_status_check1;
ALTER TABLE public.delivery_detail ADD CONSTRAINT delivery_detail_status_check1 CHECK (((status)::text = ANY ((ARRAY['unassigned'::character varying, 'assigned'::character varying, 'vehicle_type_timedout'::character varying, 'completed'::character varying, 'failed'::character varying])::text[])));
ALTER TABLE public.delivery_summary DROP CONSTRAINT IF EXISTS delivery_summary_status_check;
ALTER TABLE public.delivery_summary ADD CONSTRAINT delivery_summary_status_check CHECK (((status)::text = ANY ((ARRAY['restaurant_unconfirmed'::character varying, 'unassigned'::character varying, 'timedout'::character varying, 'assigned'::character varying, 'completed'::character varying, 'declined'::character varying, 'failed'::character varying])::text[])));

-- payment/record_payment_capture.sql
CREATE OR REPLACE FUNCTION public.record_payment_capture (p_order_number text, p_kind text, p_operation_key text, p_payload jsonb DEFAULT '{}'::jsonb)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order_id text;
    v_id bigint;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('capture_requested', 'capture_succeeded', 'capture_failed') OR coalesce(btrim(p_operation_key), '') = '' THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    SELECT
        f.order_id INTO v_order_id
    FROM
        public.food_order f
    WHERE
        f.order_number = p_order_number;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'unknown_order');
    END IF;
    INSERT INTO public.payment_event (provider_event_id, order_id, kind, payload)
        VALUES ('ordelo:' || p_kind || ':' || v_order_id || ':' || btrim(p_operation_key), v_order_id, p_kind, coalesce(p_payload, '{}'::jsonb))
    ON CONFLICT (provider_event_id)
        DO NOTHING
    RETURNING
        id INTO v_id;
    IF p_kind = 'capture_succeeded' THEN
        -- Same row as customer_notifier.publish(.. CustomerOrderEvent('payment_captured', 'payment_captured', 'web-payment-captured')).
        INSERT INTO public.order_customer_event (order_number, event_key, event_type, data)
            VALUES (p_order_number, 'payment_captured', 'payment_captured', jsonb_build_object('webhook_type', 'web-payment-captured', 'payload', '{}'::jsonb, 'body_json', '{}', 'path_suffix', '', 'follow_redirects', FALSE))
        ON CONFLICT (order_number, event_key)
            DO NOTHING;
    END IF;
    RETURN jsonb_build_object('result', CASE WHEN v_id IS NULL THEN
            'duplicate'
        ELSE
            'recorded'
        END);
END;
$$;
COMMENT ON FUNCTION public.record_payment_capture (text, text, text, jsonb) IS 'Record one capture step once; a success also writes the payment_captured customer event. result: recorded | duplicate | unknown_order | invalid.';
CREATE OR REPLACE FUNCTION public.payment_capture_state (p_order_number text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    SELECT
        coalesce((
            SELECT
                CASE e.kind
                WHEN 'capture_succeeded' THEN
                    jsonb_build_object('result', 'succeeded')
                WHEN 'capture_failed' THEN
                    jsonb_build_object('result', 'failed')
                ELSE
                    jsonb_build_object('result', 'requested', 'requested_at', e.received_at)
                END
            FROM public.payment_event e
            JOIN public.food_order f ON f.order_id = e.order_id
            WHERE
                f.order_number = p_order_number
                AND e.kind IN ('capture_requested', 'capture_succeeded', 'capture_failed')
            ORDER BY (e.kind = 'capture_succeeded') DESC, e.id DESC
            LIMIT 1), jsonb_build_object('result', 'none'))
$$;
COMMENT ON FUNCTION public.payment_capture_state (text) IS 'Whether an order was charged, from the payment ledger. result: none | requested | succeeded | failed.';
REVOKE ALL ON FUNCTION public.record_payment_capture (text, text, text, jsonb), public.payment_capture_state (text) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.record_payment_capture (text, text, text, jsonb), public.payment_capture_state (text) TO service_role;

-- dispatch/dispatch_complete_func.sql
CREATE OR REPLACE FUNCTION dispatch_complete_func (p_dispatch_id bigint)
    RETURNS text
    AS $$
DECLARE
    v_order_number text;
    v_status text;
BEGIN
    SELECT
        order_number,
        status INTO v_order_number,
        v_status
    FROM
        delivery_dispatch
    WHERE
        dispatch_id = p_dispatch_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'not_active';
    ELSIF v_status = 'completed' THEN
        RETURN 'already_completed';
    ELSIF v_status = 'failed' THEN
        RETURN 'already_failed';
    ELSIF v_status NOT IN ('assigned', 'pickedup') THEN
        RETURN 'not_active';
    END IF;
    UPDATE
        delivery_dispatch
    SET
        status = 'completed'
    WHERE
        dispatch_id = p_dispatch_id;
    UPDATE
        delivery_detail
    SET
        status = 'completed'
    WHERE
        dispatch_id = p_dispatch_id;
    UPDATE
        delivery_summary
    SET
        status = 'completed'
    WHERE
        order_number = v_order_number;
    DELETE FROM delivery_inflight
    WHERE dispatch_id = p_dispatch_id;
    RETURN 'completed';
END;
$$
LANGUAGE plpgsql;
COMMENT ON FUNCTION public.dispatch_complete_func (p_dispatch_id bigint) IS 'Complete the delivery for a dispatch_id, once: completed | already_completed | already_failed | not_active.';

-- dispatch/delivery_failure.sql
CREATE TABLE IF NOT EXISTS public.delivery_failure (
    event_key text PRIMARY KEY,
    order_number text NOT NULL UNIQUE,
    dispatch_id integer NOT NULL REFERENCES public.delivery_dispatch (dispatch_id) ON DELETE CASCADE,
    reason text NOT NULL CHECK (reason IN ('refused_by_customer')),
    operator text NOT NULL, 
    web boolean NOT NULL, 
    recorded_at timestamptz NOT NULL DEFAULT now(),
    customer_released_at timestamptz, 
    customer_notice_status text NOT NULL DEFAULT 'pending' CHECK (customer_notice_status IN ('pending', 'claimed', 'sent', 'failed', 'not_applicable')),
    customer_notice_at timestamptz, 
    rider_closed_at timestamptz, 
    rider_notice_status text NOT NULL DEFAULT 'pending' CHECK (rider_notice_status IN ('pending', 'claimed', 'sent', 'failed', 'not_applicable')),
    rider_notice_at timestamptz, 
    alerted text[] NOT NULL DEFAULT '{}' 
);
CREATE INDEX IF NOT EXISTS delivery_failure_open_idx ON public.delivery_failure (recorded_at)
WHERE
    customer_released_at IS NULL OR rider_closed_at IS NULL;
COMMENT ON TABLE public.delivery_failure IS 'Failed Delivery: a collected order that operations recorded as not delivered, with the progress of each follow-up step.';
ALTER TABLE public.delivery_failure ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.delivery_failure FROM PUBLIC, anon, authenticated;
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

-- ordering/restaurant_order_owned.sql
CREATE OR REPLACE FUNCTION public.restaurant_order_owned (p_brands text[], p_recipient text, p_order_number text)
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
                public.food_order f
            WHERE
                f.order_number = p_order_number
                AND f.origin_channel = 'whatsapp'
                AND f.recipient = p_recipient
                AND upper(split_part(f.order_number, '-', 1)) IN (
                    SELECT
                        upper(b)
                    FROM
                        unnest(p_brands) AS b))
$$;
COMMENT ON FUNCTION public.restaurant_order_owned (text[], text, text) IS 'Internal: the order is a WhatsApp order of one of the brands, placed by this recipient.';
REVOKE ALL ON FUNCTION public.restaurant_order_owned (text[], text, text) FROM PUBLIC, anon, authenticated, service_role;

-- ordering/rider_instruction_update.sql
CREATE OR REPLACE FUNCTION public.rider_instruction_store (p_order_number text, p_text text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := p_order_number;
    v_text text := p_text;
    v_food public.food_order;
    v_inflight bigint;
    v_revision integer;
    v_ticket uuid := gen_random_uuid ();
    v_base text;
BEGIN
    SELECT
        * INTO v_food
    FROM
        public.food_order f
    WHERE
        f.order_number = v_order
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    IF v_food.action IS DISTINCT FROM 'delivery' THEN
        RETURN jsonb_build_object('result', 'not_delivery');
    END IF;
    IF EXISTS (
        SELECT
            1
        FROM
            public.delivery_summary d
        WHERE
            d.order_number = v_order
            AND d.status IN ('completed', 'declined', 'timedout', 'cancelled', 'failed'))
        OR EXISTS (
            SELECT
                1
            FROM
                public.delivery_dispatch dd
            WHERE
                dd.order_number = v_order
                AND dd.status IN ('completed', 'failed'))
        OR EXISTS (
            SELECT
                1
            FROM
                public.order_customer_event e
            WHERE
                e.order_number = v_order
                AND e.event_type IN ('delivered', 'delivery_failed', 'restaurant_declined', 'no_rider_found', 'payment_released')
                AND NOT e.is_estimate) THEN
        RETURN jsonb_build_object('result', 'too_late');
    END IF;
    -- A web order's notes are always rebuilt from kitchen_note + instruction + pin line, so its NULL kitchen_note
    -- just means no kitchen note (its notes may already hold a pin line or an earlier revision). Only a non-web
    -- order's free-text notes cannot be split, unless an applied revision wrote them (then they hold only that text).
    IF v_food.origin_channel IS DISTINCT FROM 'web' AND v_food.kitchen_note IS NULL AND v_food.notes IS NOT NULL
        AND v_food.notes <> '' AND NOT EXISTS (
            SELECT
                1
            FROM
                public.rider_instruction_update u
            WHERE
                u.order_number = v_order
                AND u.applied_at IS NOT NULL) THEN
        RETURN jsonb_build_object('result', 'unclear');
    END IF;
    SELECT
        i.dispatch_id INTO v_inflight
    FROM
        public.delivery_inflight i
    WHERE
        i.order_number = v_order
    ORDER BY
        i.dispatch_id DESC
    LIMIT 1;
    SELECT
        coalesce(max(u.revision), 0) + 1 INTO v_revision
    FROM
        public.rider_instruction_update u
    WHERE
        u.order_number = v_order;
    INSERT INTO public.rider_instruction_update (order_number, revision, dispatch_id, text, ticket)
        VALUES (v_order, v_revision, v_inflight, v_text, v_ticket);
    SELECT
        rtrim(btrim(c.config_value), '/') INTO v_base
    FROM
        public.ordelo_config c
    WHERE
        c.config_key = 'ORDELO_APP_URL';
    v_base := coalesce(nullif(v_base, ''), 'https://agent.ordelo.app');
    BEGIN
        PERFORM
            net.http_post (url := v_base || '/customer-support/rider-instructions', body := '{}'::jsonb, headers := jsonb_build_object('Content-Type', 'application/json', 'X-Ordelo-Instructions', v_ticket::text));
    EXCEPTION
        WHEN OTHERS THEN
            -- keep the revision: the customer can send the instruction again
            RAISE WARNING 'rider_instruction_store: post failed for order %: %', v_order, SQLERRM;
    END;
    RETURN jsonb_build_object('result', 'saved', 'revision', v_revision, 'rider_assigned', v_inflight IS NOT NULL);
END;
$$;
COMMENT ON FUNCTION public.rider_instruction_store (text, text) IS 'Internal: save a delivery-instruction revision for an authorised order and queue the POST. result: saved | no_access | not_delivery | too_late | unclear.';
CREATE OR REPLACE FUNCTION public.rider_instruction_save (p_sender text, p_order_number text, p_text text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_sender text := nullif(btrim(p_sender), '');
    v_order text := nullif(btrim(p_order_number), '');
    v_text text := left(nullif(btrim(p_text, E' \t\r\n'), ''), 300);
BEGIN
    IF v_sender IS NULL OR v_order IS NULL OR v_text IS NULL THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    IF NOT EXISTS (
        SELECT
            1
        FROM
            public.ordelo_wa_subscription s
        WHERE
            s.destination = v_sender
            AND s.order_number = v_order
            AND s.stopped_at IS NULL
            AND s.expires_at > now()) THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    RETURN public.rider_instruction_store (v_order, v_text);
END;
$$;
CREATE OR REPLACE FUNCTION public.restaurant_rider_instruction_save (p_brands text[], p_recipient text, p_order_number text, p_text text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_recipient text := nullif(btrim(p_recipient), '');
    v_order text := nullif(btrim(p_order_number), '');
    v_text text := left(nullif(btrim(p_text, E' \t\r\n'), ''), 300);
BEGIN
    IF v_recipient IS NULL OR v_text IS NULL THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    IF NOT public.restaurant_order_owned (p_brands, v_recipient, v_order) THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    RETURN public.rider_instruction_store (v_order, v_text);
END;
$$;
COMMENT ON FUNCTION public.restaurant_rider_instruction_save (text[], text, text, text) IS 'A restaurant app saves a delivery-instruction revision for its own WhatsApp order. result: saved | invalid | no_access | not_delivery | too_late | unclear.';
CREATE OR REPLACE FUNCTION public.rider_instruction_apply (p_order_number text, p_revision integer, p_notes text, p_expected_kitchen text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_kitchen text;
BEGIN
    SELECT
        f.kitchen_note INTO v_kitchen
    FROM
        public.food_order f
    WHERE
        f.order_number = p_order_number
    FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (
        SELECT
            1
        FROM
            public.rider_instruction_update u
        WHERE
            u.order_number = p_order_number
            AND u.revision = p_revision) THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF EXISTS (
        SELECT
            1
        FROM
            public.rider_instruction_update u
        WHERE
            u.order_number = p_order_number
            AND u.revision > p_revision) THEN
        RETURN jsonb_build_object('result', 'stale');
    END IF;
    IF v_kitchen IS DISTINCT FROM p_expected_kitchen THEN
        RETURN jsonb_build_object('result', 'kitchen_changed');
    END IF;
    -- Same late rule as rider_instruction_save, checked again here: a delayed background run must not change the
    -- notes once the food is collected or the order is finished (review finding, 12 Dec).
    IF EXISTS (
        SELECT
            1
        FROM
            public.delivery_summary d
        WHERE
            d.order_number = p_order_number
            AND d.status IN ('completed', 'declined', 'timedout', 'cancelled', 'failed'))
        OR EXISTS (
            SELECT
                1
            FROM
                public.delivery_dispatch dd
            WHERE
                dd.order_number = p_order_number
                AND dd.status IN ('completed', 'failed'))
        OR EXISTS (
            SELECT
                1
            FROM
                public.order_customer_event e
            WHERE
                e.order_number = p_order_number
                AND e.event_type IN ('delivered', 'delivery_failed', 'restaurant_declined', 'no_rider_found', 'payment_released')
                AND NOT e.is_estimate) THEN
        RETURN jsonb_build_object('result', 'too_late');
    END IF;
    UPDATE
        public.food_order
    SET
        notes = p_notes
    WHERE
        order_number = p_order_number;
    UPDATE
        public.rider_instruction_update
    SET
        applied_at = now()
    WHERE
        order_number = p_order_number
        AND revision = p_revision;
    RETURN jsonb_build_object('result', 'applied');
END;
$$;
REVOKE ALL ON FUNCTION public.rider_instruction_store (text, text) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.rider_instruction_save (text, text, text), public.restaurant_rider_instruction_save (text[], text, text, text), public.rider_instruction_claim (uuid), public.rider_instruction_apply (text, integer, text, text), public.rider_instruction_mark_notified (text, integer, bigint), public.rider_instruction_acknowledge (text, integer, bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.rider_instruction_save (text, text, text), public.restaurant_rider_instruction_save (text[], text, text, text), public.rider_instruction_claim (uuid), public.rider_instruction_apply (text, integer, text, text), public.rider_instruction_mark_notified (text, integer, bigint), public.rider_instruction_acknowledge (text, integer, bigint) TO service_role;

-- notifications/ordelo_wa_support_case.sql
CREATE TABLE IF NOT EXISTS public.ordelo_wa_support_case (
    case_id uuid PRIMARY KEY DEFAULT gen_random_uuid (),
    case_key text NOT NULL,
    order_number text, 
    destination text NOT NULL, 
    category text NOT NULL CONSTRAINT ordelo_wa_support_case_category_check CHECK (category IN ('human_request', 'cancellation_request', 'missing_delivery', 'late_delivery', 'wrong_or_missing_items', 'food_quality', 'address_change', 'refund_request', 'payment_issue', 'restaurant_unreachable', 'refused_delivery', 'other')),
    summary text, 
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    raised_at timestamptz NOT NULL DEFAULT now(),
    last_reminder_at timestamptz,
    closed_at timestamptz,
    alert_ticket uuid, 
    alert_kind text CHECK (alert_kind IN ('raise', 'reminder')),
    recipients_ok integer NOT NULL DEFAULT 0,
    recipients_failed integer NOT NULL DEFAULT 0
);
ALTER TABLE public.ordelo_wa_support_case DROP CONSTRAINT IF EXISTS ordelo_wa_support_case_category_check;
ALTER TABLE public.ordelo_wa_support_case ADD CONSTRAINT ordelo_wa_support_case_category_check CHECK (category IN ('human_request', 'cancellation_request', 'missing_delivery', 'late_delivery', 'wrong_or_missing_items', 'food_quality', 'address_change', 'refund_request', 'payment_issue', 'restaurant_unreachable', 'refused_delivery', 'other'));
CREATE OR REPLACE FUNCTION public.support_case_category_ok (p_category text)
    RETURNS boolean
    LANGUAGE sql
    IMMUTABLE
    SET search_path = public
    AS $$
    SELECT
        coalesce(p_category IN ('human_request', 'cancellation_request', 'missing_delivery', 'late_delivery', 'wrong_or_missing_items', 'food_quality', 'address_change', 'refund_request', 'payment_issue', 'restaurant_unreachable', 'refused_delivery', 'other'), FALSE)
$$;
COMMENT ON FUNCTION public.support_case_category_ok (text) IS 'Internal: true for a support-case category.';
CREATE OR REPLACE FUNCTION public.support_case_open (p_order_number text, p_destination text, p_category text, p_summary text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := p_order_number;
    v_sender text := p_destination;
    v_summary text := left(nullif(btrim(p_summary), ''), 300);
    v_key text;
    v_recipients integer;
    v_case public.ordelo_wa_support_case;
    v_ticket uuid;
    v_kind text;
    v_base text;
    v_try integer := 0;
BEGIN
    SELECT
        count(*) INTO v_recipients
    FROM
        public.ordelo_wa_support_recipients ();
    IF v_recipients = 0 THEN
        RETURN jsonb_build_object('result', 'unavailable');
    END IF;
    v_key := coalesce(v_order, 'chat:' || v_sender) || ':' || p_category;
    SELECT
        rtrim(btrim(c.config_value), '/') INTO v_base
    FROM
        public.ordelo_config c
    WHERE
        c.config_key = 'ORDELO_APP_URL';
    v_base := coalesce(nullif(v_base, ''), 'https://agent.ordelo.app');
    LOOP
        v_try := v_try + 1;
        v_ticket := gen_random_uuid ();
        INSERT INTO public.ordelo_wa_support_case (case_key, order_number, destination, category, summary, alert_ticket, alert_kind)
            VALUES (v_key, v_order, v_sender, p_category, v_summary, v_ticket, 'raise')
        ON CONFLICT (case_key)
            WHERE status = 'open' DO NOTHING
        RETURNING * INTO v_case;
        IF FOUND THEN
            v_kind := 'raised';
            EXIT;
        END IF;
        v_ticket := gen_random_uuid ();
        UPDATE
            public.ordelo_wa_support_case
        SET
            last_reminder_at = now(),
            alert_ticket = v_ticket,
            alert_kind = 'reminder'
        WHERE
            case_key = v_key
            AND status = 'open'
            AND (coalesce(last_reminder_at, raised_at) <= now() - interval '5 minutes'
                -- no recipient has received an alert yet (OrdeloAgent down, every send failed): re-alert after 1 minute
                OR (recipients_ok = 0 AND coalesce(last_reminder_at, raised_at) <= now() - interval '1 minute'))
        RETURNING * INTO v_case;
        IF FOUND THEN
            v_kind := 'reminded';
            EXIT;
        END IF;
        SELECT
            * INTO v_case
        FROM
            public.ordelo_wa_support_case
        WHERE
            case_key = v_key
            AND status = 'open';
        IF FOUND THEN
            RETURN jsonb_build_object('result', 'recent', 'case_id', v_case.case_id, 'raised_at', v_case.raised_at, 'last_reminder_at', v_case.last_reminder_at);
        END IF;
        -- the open case was closed between the statements: try the insert again (once more at most)
        IF v_try >= 3 THEN
            RETURN jsonb_build_object('result', 'unavailable');
        END IF;
    END LOOP;
    BEGIN
        PERFORM
            net.http_post (url := v_base || '/customer-support/overwatch-alert', body := '{}'::jsonb, headers := jsonb_build_object('Content-Type', 'application/json', 'X-Ordelo-Support', v_ticket::text));
    EXCEPTION
        WHEN OTHERS THEN
            -- keep the case: a repeat request re-alerts after 1 minute while recipients_ok = 0
            RAISE WARNING 'support_case_open: alert post failed for case %: %', v_case.case_id, SQLERRM;
    END;
    RETURN jsonb_build_object('result', v_kind, 'case_id', v_case.case_id, 'recipients', v_recipients, 'raised_at', v_case.raised_at);
END;
$$;
COMMENT ON FUNCTION public.support_case_open (text, text, text, text) IS 'Internal: record or remind an authorised support case and queue the Overwatch alert. result: raised | reminded | recent | unavailable.';
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_raise (p_sender text, p_order_number text, p_category text, p_summary text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := nullif(btrim(p_order_number), '');
    v_sender text := nullif(btrim(p_sender), '');
BEGIN
    IF v_sender IS NULL OR NOT public.support_case_category_ok (p_category) THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    IF v_order IS NOT NULL AND NOT EXISTS (
        SELECT
            1
        FROM
            public.ordelo_wa_subscription s
        WHERE
            s.destination = v_sender
            AND s.order_number = v_order
            AND s.stopped_at IS NULL
            AND s.expires_at > now()) THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    RETURN public.support_case_open (v_order, v_sender, p_category, p_summary);
END;
$$;
CREATE OR REPLACE FUNCTION public.restaurant_support_raise (p_brands text[], p_recipient text, p_order_number text, p_category text, p_summary text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := nullif(btrim(p_order_number), '');
    v_recipient text := nullif(btrim(p_recipient), '');
BEGIN
    IF v_recipient IS NULL OR NOT public.support_case_category_ok (p_category) THEN
        RETURN jsonb_build_object('result', 'invalid');
    END IF;
    IF NOT public.restaurant_order_owned (p_brands, v_recipient, v_order) THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    RETURN public.support_case_open (v_order, v_recipient, p_category, p_summary);
END;
$$;
COMMENT ON FUNCTION public.restaurant_support_raise (text[], text, text, text, text) IS 'A restaurant app records or reminds an escalation for its own WhatsApp order. result: raised | reminded | recent | unavailable | no_access | invalid.';
REVOKE ALL ON FUNCTION public.ordelo_wa_support_recipients (), public.support_case_category_ok (text), public.support_case_open (text, text, text, text) FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.ordelo_wa_support_raise (text, text, text, text), public.restaurant_support_raise (text[], text, text, text, text), public.ordelo_wa_support_claim (uuid), public.ordelo_wa_support_record (uuid, integer, integer), public.ordelo_wa_support_close (uuid), public.ordelo_wa_support_purge () FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ordelo_wa_support_raise (text, text, text, text), public.restaurant_support_raise (text[], text, text, text, text), public.ordelo_wa_support_claim (uuid), public.ordelo_wa_support_record (uuid, integer, integer), public.ordelo_wa_support_close (uuid), public.ordelo_wa_support_purge () TO service_role;

-- ordering/order_closed_at.sql
COMMENT ON COLUMN public.delivery_summary.closed_at IS 'When status became terminal (completed, timedout, declined, failed); NULL while open or unknown. Stamped by order_summary_stamp_closed_at().';
CREATE OR REPLACE FUNCTION public.order_summary_stamp_closed_at ()
    RETURNS TRIGGER
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    IF NEW.status IN ('completed', 'timedout', 'declined', 'failed') THEN
        IF TG_OP = 'UPDATE' AND OLD.status IS NOT DISTINCT FROM NEW.status THEN
            NEW.closed_at := OLD.closed_at; -- a re-write never moves the stamp, and never invents one for history
        ELSE
            NEW.closed_at := now();
        END IF;
    ELSE
        NEW.closed_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;
COMMENT ON FUNCTION public.order_summary_stamp_closed_at () IS 'Trigger: stamp summary closed_at when status enters completed/timedout/declined/failed; clear it when status leaves them.';

-- restaurant_admin/customer_contact_reveal.sql
CREATE OR REPLACE FUNCTION public.order_contact_window (p_order_number varchar)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_status text;
    v_closed_at timestamptz;
    v_ordered_at timestamptz;
    v_closes timestamptz;
BEGIN
    SELECT
        coalesce(ds.status, ts.status),
        coalesce(ds.closed_at, ts.closed_at),
        f.order_dtts INTO v_status,
        v_closed_at,
        v_ordered_at
    FROM (
        SELECT
            p_order_number::text AS order_number) q
    LEFT JOIN public.delivery_summary ds ON ds.order_number = q.order_number
    LEFT JOIN public.takeaway_summary ts ON ts.order_number = q.order_number
    LEFT JOIN public.food_order f ON f.order_number = q.order_number;
    IF v_status IS NULL THEN
        RETURN jsonb_build_object('eligible', FALSE, 'closes_at', NULL, 'reason', 'not_found');
    END IF;

    IF v_status IN ('completed', 'timedout', 'declined', 'failed') THEN
        IF v_closed_at IS NULL THEN
            RETURN jsonb_build_object('eligible', FALSE, 'closes_at', NULL, 'reason', 'closed_unknown');
        END IF;
        v_closes := v_closed_at + interval '24 hours';
        RETURN jsonb_build_object('eligible', now() <= v_closes, 'closes_at', v_closes, 'reason', CASE WHEN now() <= v_closes THEN 'closed' ELSE 'closed_expired' END);
    END IF;

    IF v_ordered_at IS NULL THEN
        RETURN jsonb_build_object('eligible', FALSE, 'closes_at', NULL, 'reason', 'open_unknown_age');
    END IF;
    v_closes := v_ordered_at + interval '48 hours';
    RETURN jsonb_build_object('eligible', now() < v_closes, 'closes_at', v_closes, 'reason', CASE WHEN now() < v_closes THEN 'open' ELSE 'open_too_old' END);
END
$$;

-- restaurant_admin/restaurant_ready_adjust_notices.sql
CREATE OR REPLACE FUNCTION public.t_receipt_status (p_order_number text, p_order_type text, p_dispatch_id integer)
    RETURNS text
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
    SELECT
        CASE WHEN p_order_type = 'delivery' THEN
        (
            SELECT
                CASE WHEN s.order_number IS NULL
                    OR s.status = 'declined' THEN
                    'gone'
                WHEN s.status = 'completed' THEN
                    'done'
                WHEN s.status = 'failed' THEN
                    'failed'
                WHEN i.dispatch_id IS NULL THEN
                    'rider_cancelled'
                WHEN d.status IN ('pickedup', 'completed') THEN
                    'picked_up'
                WHEN s.ready_dispatch_id = i.dispatch_id THEN
                    'ready@' || hm.v
                ELSE
                    'open@' || hm.v
                END
            FROM (
                SELECT
                    1) one
            LEFT JOIN public.delivery_summary s ON s.order_number = p_order_number
            LEFT JOIN public.delivery_inflight i ON i.order_number = p_order_number
                AND i.dispatch_id = p_dispatch_id
        LEFT JOIN public.delivery_dispatch d ON d.dispatch_id = i.dispatch_id
        CROSS JOIN LATERAL (
            SELECT
                COALESCE(to_char(s.pickup_time AT TIME ZONE 'Europe/London', 'HH24:MI'), '--:--') AS v) hm)
        WHEN p_order_type = 'takeaway' THEN
        (
            SELECT
                CASE WHEN t.order_number IS NULL
                    OR t.status = 'declined' THEN
                    'gone'
                WHEN t.status = 'completed' THEN
                    'done'
                WHEN t.ready_at IS NOT NULL THEN
                    'ready@' || hm.v
                ELSE
                    'open@' || hm.v
                END
            FROM (
                SELECT
                    1) one
        LEFT JOIN public.takeaway_summary t ON t.order_number = p_order_number
        CROSS JOIN LATERAL (
            SELECT
                COALESCE(to_char(t.pickup_time AT TIME ZONE 'Europe/London', 'HH24:MI'), '--:--') AS v) hm)
        ELSE
            NULL
        END
$$;

-- dispatch/rider_offer_alert.sql
CREATE OR REPLACE FUNCTION public.rider_offer_order_open (p_order_number text)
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
                public.delivery_summary s
            WHERE
                s.order_number = p_order_number
                AND s.status = 'unassigned')
        AND NOT EXISTS (
            SELECT
                1
            FROM
                public.delivery_dispatch d
            WHERE
                d.order_number = p_order_number
                AND d.status IN ('accepted', 'assigned', 'pickedup', 'completed', 'failed'))
        AND NOT EXISTS (
            SELECT
                1
            FROM
                public.delivery_inflight i
            WHERE
                i.order_number = p_order_number)
$$;
CREATE OR REPLACE FUNCTION public.rider_offer_state (p_dispatch_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public
    AS $$
DECLARE
    v_order text;
    v_rider text;
    v_status text;
    v_channel text;
    v_summary text;
    v_rider_status text;
    v_in_shift boolean;
    v_tcid bigint;
BEGIN
    SELECT
        d.order_number::text,
        d.rider_id::text,
        d.status::text,
        d.channel INTO v_order,
        v_rider,
        v_status,
        v_channel
    FROM
        public.delivery_dispatch d
    WHERE
        d.dispatch_id = p_dispatch_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('state', 'closed', 'reason', 'gone');
    END IF;
    IF v_channel IS DISTINCT FROM 'telegram' THEN
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'not_telegram');
    END IF;
    -- ---- this offer was answered or ended ----
    IF v_status <> 'unassigned' THEN
        RETURN jsonb_build_object('state', 'closed', 'reason', CASE v_status
            WHEN 'accepted' THEN 'accepted'
            WHEN 'declined' THEN 'declined'
            WHEN 'missed' THEN 'taken'
            WHEN 'timedout' THEN 'expired'
            WHEN 'assigned' THEN 'assigned'
            WHEN 'pickedup' THEN 'assigned'
            WHEN 'completed' THEN 'assigned'
            WHEN 'failed' THEN 'assigned'
            ELSE 'gone'
        END);
    END IF;
    -- ---- the order stopped looking for a rider ----
    IF NOT public.rider_offer_order_open (v_order) THEN
        SELECT
            s.status::text INTO v_summary
        FROM
            public.delivery_summary s
        WHERE
            s.order_number = v_order;
        IF v_summary IS NULL THEN
            RETURN jsonb_build_object('state', 'closed', 'reason', 'gone');
        ELSIF EXISTS (
            SELECT
                1
            FROM
                public.delivery_inflight i
            WHERE
                i.order_number = v_order) OR v_summary IN ('assigned', 'completed', 'failed') THEN
            RETURN jsonb_build_object('state', 'closed', 'reason', 'taken');
        ELSIF v_summary = 'timedout' THEN
            RETURN jsonb_build_object('state', 'closed', 'reason', 'expired');
        ELSIF v_summary = 'declined' THEN
            RETURN jsonb_build_object('state', 'closed', 'reason', 'cancelled');
        ELSIF v_summary <> 'unassigned' THEN
            RETURN jsonb_build_object('state', 'closed', 'reason', 'gone');
        END IF;
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'accepted_elsewhere');
    END IF;
    -- ---- this rider can no longer take it (same gate as get_available_riders) ----
    SELECT
        r.status::text,
        r.is_in_shift,
        r.tcid INTO v_rider_status,
        v_in_shift,
        v_tcid
    FROM
        public.rider_master r
    WHERE
        r.rider_id = v_rider;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'no_rider');
    ELSIF v_tcid IS NULL THEN
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'no_chat');
    ELSIF v_rider_status IS DISTINCT FROM 'active' THEN
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'inactive');
    ELSIF v_in_shift IS NOT TRUE THEN
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'off_shift');
    ELSIF public.is_paused ('rider', v_rider, NULL) THEN
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'paused');
    ELSIF EXISTS (
        SELECT
            1
        FROM
            public.delivery_inflight i
        WHERE
            i.rider_id = v_rider) THEN
        RETURN jsonb_build_object('state', 'quiet', 'reason', 'on_another_job');
    END IF;
    RETURN jsonb_build_object('state', 'open', 'reason', NULL);
END
$$;

-- notifications/order_progress.sql
CREATE OR REPLACE FUNCTION public.order_progress(p_order_number text, p_at timestamptz DEFAULT now())
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
WITH milestone AS (
    -- Latest accurate customer milestone from committed facts only (plans/ordelo-wa-conversation/order-updates.md).
    -- Release needs a completed release job or release evidence, never the cancel attempt; capture needs its event.
    -- 'rider' (current dispatch) makes a reassignment a new snapshot even when the gap was never staged.
    WITH facts AS (
        SELECT
            f.action,
            f.payment_status IS DISTINCT FROM 'requires_payment' AS authorised,
            d.status AS d_status,
            t.status AS t_status,
            t.ready_at,
            coalesce(d.restaurant_confirmation_status, t.restaurant_confirmation_status) AS confirmation,
            coalesce(d.pickup_time, t.pickup_time) AS pickup,
            d.redispatch_dtts IS NOT NULL AS redispatched,
            dd.dispatch_id,
            dd.status AS dd_status,
            r.order_number IS NOT NULL AS release_job,
            (r.completed_at IS NOT NULL
                OR ev.released) AS released,
            coalesce(ev.captured, FALSE) AS captured,
            coalesce(ev.no_rider, FALSE) AS no_rider_event,
            coalesce(ev.declined, FALSE) AS declined_event
        FROM
            food_order f
        LEFT JOIN delivery_summary d USING (order_number)
        LEFT JOIN takeaway_summary t USING (order_number)
        LEFT JOIN web_payment_release r USING (order_number)
        LEFT JOIN LATERAL (
            SELECT
                dispatch_id, status
            FROM
                delivery_dispatch
            WHERE
                order_number = f.order_number
                AND status IN ('assigned', 'pickedup', 'completed', 'failed')
            ORDER BY
                dispatch_id DESC
            LIMIT 1) dd ON TRUE
        LEFT JOIN LATERAL (
            SELECT
                bool_or(e.event_type = 'payment_released'
                        OR e.data -> 'payload' ->> 'payment_cancelled' = 'true') AS released,
            bool_or(e.event_type = 'payment_captured') AS captured,
            bool_or(e.event_type = 'no_rider_found') AS no_rider,
            bool_or(e.event_type = 'restaurant_declined') AS declined
        FROM
            order_customer_event e
    WHERE
        e.order_number = f.order_number
        AND e.event_type IN ('payment_released', 'payment_captured', 'no_rider_found', 'restaurant_declined')) ev ON TRUE
    WHERE
        f.order_number = p_order_number
),
current_state AS (
    SELECT
        *,
        CASE WHEN d_status = 'failed' THEN
            'failed' -- recorded by operations after pickup; nothing later changes it
        WHEN coalesce(d_status, t_status) IN ('declined', 'timedout', 'cancelled')
            OR (authorised
                AND (release_job
                    OR no_rider_event
                    OR declined_event)) THEN
            'cancelled'
        WHEN d_status = 'completed' THEN
            'delivered'
        WHEN t_status = 'completed' THEN
            'collected'
        WHEN dd_status = 'pickedup' THEN
            'on_its_way'
        WHEN dd_status = 'assigned'
            OR d_status = 'assigned' THEN
            'rider_assigned'
        WHEN ready_at IS NOT NULL THEN
            'ready_for_collection'
        WHEN pickup IS NOT NULL
            AND action = 'delivery' THEN
            'looking_for_rider'
        WHEN pickup IS NOT NULL THEN
            'preparing'
        WHEN confirmation IN ('restaurant_accept', 'auto_accept', 'restaurant_pickuptime_adjusted') THEN
            'accepted'
        WHEN authorised THEN
            'waiting_for_restaurant'
        ELSE
            'awaiting_payment'
        END AS state
    FROM
        facts
)
SELECT
    jsonb_strip_nulls (jsonb_build_object('state', state, 'pickup', CASE WHEN state IN ('preparing', 'looking_for_rider', 'rider_assigned') THEN
                to_char(pickup AT TIME ZONE 'Europe/London', 'HH24:MI')
            END, 'collection', action = 'takeaway', 'rider', CASE WHEN state = 'rider_assigned' THEN
                dispatch_id
            END, 'rider_changed', CASE WHEN state IN ('looking_for_rider', 'rider_assigned')
                AND redispatched THEN
                TRUE
            END, 'reason', CASE WHEN state = 'cancelled' THEN
                CASE WHEN d_status = 'timedout'
                    OR no_rider_event THEN
                    'no_rider'
                WHEN confirmation = 'auto_decline' THEN
                    'not_answered'
                WHEN coalesce(d_status, t_status) = 'declined'
    OR declined_event THEN
                    'restaurant_declined'
            END
            END, 'payment', CASE WHEN state = 'cancelled'
                AND authorised THEN
                -- Charged first: refunds are made by hand outside Ordelo, so no fact here ever proves one (D11).
                CASE WHEN captured THEN
                    'refund_pending'
                WHEN released THEN
                    'released'
                ELSE
                    'release_pending'
            END
            END))
FROM
    current_state
), facts AS (
 SELECT f.order_number, f.action, f.origin_channel, f.order_dtts, f.payment_status,
        coalesce(d.status,t.status) AS status, coalesce(d.restaurant_confirmation_status,t.restaurant_confirmation_status) AS confirmation,
        coalesce(d.pickup_time,t.pickup_time) AS pickup, t.ready_at, d.redispatch_dtts,
        greatest(f.order_dtts,d.restaurant_update_dtts,t.restaurant_update_dtts,d.dtts,t.dtts,d.redispatch_dtts,r.updated_at,ev.last_at) AS updated_at,
        coalesce(d.dtts,t.dtts) AS summary_at, r.order_number IS NOT NULL AS release_job,
        coalesce(r.completed_at IS NOT NULL OR ev.released,false) AS released,
        coalesce(ev.captured,false) AS captured, coalesce(ev.handoff,false) AS handoff,
        coalesce(ev.last_id,0) AS last_id, coalesce(ev.timeline,'[]'::jsonb) AS timeline,
        ev.authorised_at,ev.captured_at,ev.delivered_at,ev.collected_at,ev.failed_at,ev.picked_up_at,
        m.jsonb_strip_nulls AS milestone
 FROM food_order f
 LEFT JOIN delivery_summary d USING(order_number)
 LEFT JOIN takeaway_summary t USING(order_number)
 LEFT JOIN web_payment_release r USING(order_number)
 CROSS JOIN milestone m
 LEFT JOIN LATERAL (
   SELECT bool_or(event_type='payment_released' OR data->'payload'->>'payment_cancelled'='true') AS released,
          bool_or(event_type='payment_captured') AS captured,
          bool_or(event_type='payment_handoff_started') AS handoff,
          max(id) AS last_id, max(occurred_at) AS last_at,
          min(occurred_at) FILTER (WHERE event_type='payment_authorised') AS authorised_at,
          min(occurred_at) FILTER (WHERE event_type='payment_captured') AS captured_at,
          min(occurred_at) FILTER (WHERE event_type='delivered') AS delivered_at,
          min(occurred_at) FILTER (WHERE event_type='collected') AS collected_at,
          min(occurred_at) FILTER (WHERE event_type='delivery_failed') AS failed_at,
          min(occurred_at) FILTER (WHERE event_type='food_collected') AS picked_up_at,
          jsonb_agg(jsonb_build_object('type',event_type,'at',occurred_at) ORDER BY id)
            FILTER (WHERE event_type IN ('payment_authorised','restaurant_accepted','pickup_time_set','pickup_time_updated','rider_assigned','food_collected','rider_near_customer','delivered','delivery_failed','no_rider_found','restaurant_declined','ready_for_collection','collected','payment_captured','payment_released')) AS timeline
   FROM order_customer_event WHERE order_number=f.order_number
 ) ev ON true
 WHERE f.order_number=p_order_number AND f.origin_channel IN ('web','whatsapp')
), projected AS (
 SELECT *, CASE WHEN milestone->>'state'='awaiting_payment' THEN
   CASE WHEN p_at >= order_dtts + interval '35 minutes' THEN 'payment_not_completed'
        WHEN origin_channel='whatsapp' THEN 'confirming_payment'
        WHEN handoff THEN 'payment_in_progress' ELSE 'awaiting_payment' END
   -- The page has no 'accepted' status (14 values): accepted without a pickup time reads as the next step.
   WHEN milestone->>'state'='accepted' THEN CASE WHEN action='delivery' THEN 'looking_for_rider' ELSE 'preparing' END
   ELSE milestone->>'state' END AS display_status
 FROM facts
)
SELECT jsonb_strip_nulls(jsonb_build_object(
 'order_number',order_number,'origin_channel',origin_channel,
 'mode',CASE WHEN action='delivery' THEN 'delivery' ELSE 'collection' END,
 'display_status',display_status,'milestone',milestone,'last_event_id',last_id,
 'updated_at',updated_at,'placed_at',order_dtts,'timeline',timeline,
 'payment',jsonb_build_object('captured',captured,'state',CASE
   WHEN display_status='cancelled' THEN coalesce(milestone->>'payment', CASE WHEN captured THEN 'refund_pending' WHEN released THEN 'released' ELSE 'release_pending' END)
   WHEN captured THEN 'captured' WHEN payment_status IS DISTINCT FROM 'requires_payment' THEN 'authorised'
   WHEN display_status='payment_not_completed' THEN 'not_completed' ELSE 'pending' END),
 'cancel_reason',CASE WHEN display_status='cancelled' THEN coalesce(milestone->>'reason','cancelled_by_restaurant') END,
 'pickup_time',CASE WHEN pickup IS NOT NULL THEN jsonb_build_object('at',pickup,'is_estimate',coalesce(confirmation NOT IN ('restaurant_accept','auto_accept','restaurant_pickuptime_adjusted'),true),'updated',coalesce(confirmation='restaurant_pickuptime_adjusted',false)) END,
 'confirmation',CASE WHEN display_status='waiting_for_restaurant' AND confirmation='restaurant_unconfirmed' AND summary_at IS NOT NULL AND policy.timeout_action='decline' THEN jsonb_build_object('deadline_at',summary_at + policy.timeout_minutes * interval '1 minute','on_timeout','decline') END,
 'timing',jsonb_strip_nulls(jsonb_build_object('placed_at',order_dtts,'pickup_at',pickup,'ready_at',ready_at,'payment_authorised_at',authorised_at,'payment_captured_at',captured_at,'rider_picked_up_at',CASE WHEN action='delivery' THEN picked_up_at END,'delivered_at',CASE WHEN action='delivery' AND display_status='delivered' THEN delivered_at END,'collected_at',CASE WHEN action='takeaway' AND display_status='collected' THEN collected_at END,'failed_at',CASE WHEN display_status='failed' THEN failed_at END))
)) FROM projected LEFT JOIN LATERAL public.restaurant_confirmation_policy(split_part(order_number,'-',1)) policy ON true;
$$;

-- notifications/ordelo_wa_progress.sql
CREATE OR REPLACE FUNCTION public.ordelo_wa_issue_invitation (p_order_number text, p_page_hash bytea, p_invite_hash bytea)
    RETURNS boolean
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF NOT ordelo_wa_progress_enabled (p_order_number) OR NOT ordelo_wa_full_grant (p_order_number, p_page_hash) THEN
        RETURN FALSE;
    END IF;

    PERFORM
        1
    FROM
        ordelo_wa_order
    WHERE
        order_number = p_order_number
    FOR UPDATE;
    IF EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_subscription
        WHERE
            order_number = p_order_number
            AND stopped_at IS NULL
            AND expires_at > now())
        OR (ordelo_wa_progress_state (p_order_number) ->> 'state') IN ('cancelled', 'delivered', 'collected', 'failed') THEN
        RETURN FALSE;
END IF;

INSERT INTO ordelo_wa_invitation (order_number, secret_hash, expires_at)
    VALUES (p_order_number, p_invite_hash, now() + interval '10 minutes')
ON CONFLICT (order_number)
    DO UPDATE SET
        secret_hash = EXCLUDED.secret_hash,
        expires_at = EXCLUDED.expires_at,
        redeemed_at = NULL;
    RETURN TRUE;
END;
$$;
CREATE OR REPLACE FUNCTION public.ordelo_wa_redeem_invitation (p_invite_hash text, p_sender text, p_chat_thread_id text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    target text;
    SNAPSHOT jsonb;
    binding_id uuid;
    receipt jsonb;
BEGIN
    IF p_sender IS NULL OR p_sender !~ '^[1-9][0-9]{6,14}$' OR p_invite_hash IS NULL OR p_invite_hash !~ '^[a-f0-9]{64}$' THEN
        RETURN NULL;
    END IF;
    SELECT
        order_number INTO target
    FROM
        ordelo_wa_invitation
    WHERE
        secret_hash = decode(p_invite_hash, 'hex');
    IF target IS NULL OR NOT ordelo_wa_progress_enabled (target) THEN
        RETURN NULL;
    END IF;

    PERFORM
        1
    FROM
        ordelo_wa_order
    WHERE
        order_number = target
    FOR UPDATE;
    SNAPSHOT := ordelo_wa_progress_state (target);
    IF SNAPSHOT ->> 'state' IN ('cancelled', 'delivered', 'collected', 'failed') THEN
        RETURN NULL;
    END IF;
    UPDATE
        ordelo_wa_invitation
    SET
        redeemed_at = now()
    WHERE
        order_number = target
        AND secret_hash = decode(p_invite_hash, 'hex')
        AND redeemed_at IS NULL
        AND expires_at > now();
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    UPDATE
        ordelo_wa_subscription
    SET
        stopped_at = now()
    WHERE
        order_number = target
        AND stopped_at IS NULL
        AND expires_at <= now();
    -- sent_state starts at the snapshot the chat already shows, so an event-only ticket does not repeat it.
    INSERT INTO ordelo_wa_subscription (order_number, destination, expires_at, staged_state, sent_state)
        VALUES (target, p_sender, now() + interval '23 hours 50 minutes', snapshot, snapshot)
    ON CONFLICT (order_number)
WHERE
    stopped_at IS NULL
        DO NOTHING;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    -- P2 invitation entry: a paid order gets its payment receipt here (no ticket is staged for this snapshot). Same
    -- once-only ordelo_wa_receipt row as ordelo_wa_receipt_claim; 'receipt' is absent when unpaid or already sent.
    SELECT
        id INTO binding_id
    FROM
        ordelo_wa_subscription
    WHERE
        order_number = target
        AND stopped_at IS NULL;
    receipt := ordelo_wa_receipt_take (binding_id, NULL);
    RETURN SNAPSHOT || jsonb_build_object('order_number', target) || CASE WHEN receipt IS NULL THEN
        '{}'::jsonb
    ELSE
        jsonb_build_object('receipt', receipt)
    END;
END;
$$;
CREATE OR REPLACE FUNCTION public.ordelo_wa_effective_milestone (p_subscription_id uuid)
    RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT CASE
        WHEN s.final_milestone IS NULL THEN fresh.milestone
        WHEN s.final_milestone->>'state' = 'cancelled'
          AND s.final_milestone->>'payment' = 'release_pending' AND fresh.milestone->>'payment' IN ('released', 'refund_pending')
          THEN jsonb_set(s.final_milestone, '{payment}', fresh.milestone->'payment')
        ELSE s.final_milestone END
    FROM ordelo_wa_subscription s
    CROSS JOIN LATERAL (SELECT ordelo_wa_progress_state(s.order_number) AS milestone) fresh
    WHERE s.id = p_subscription_id;
$$;
CREATE OR REPLACE FUNCTION public.ordelo_wa_stage_order_events (p_order_number text DEFAULT NULL)
    RETURNS SETOF uuid
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    binding ordelo_wa_subscription%ROWTYPE;
    SNAPSHOT jsonb;
    new_events jsonb;
    pending_events jsonb;
    next_version bigint;
BEGIN
    FOR binding IN
    SELECT
        *
    FROM
        ordelo_wa_subscription s
    WHERE
        s.stopped_at IS NULL
        AND s.expires_at > now()
        AND s.destination IS NOT NULL
        AND (p_order_number IS NULL
            OR s.order_number = p_order_number)
        AND ordelo_wa_progress_enabled (s.order_number)
    ORDER BY
        s.id
    FOR UPDATE LOOP
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'unconfirmed'
        WHERE
            subscription_id = binding.id
            AND outcome = 'attempted'
            AND attempted_at < now() - interval '5 minutes';
        SNAPSHOT := ordelo_wa_effective_milestone (binding.id);
        IF SNAPSHOT->>'state' IN ('delivered', 'collected', 'cancelled', 'failed') THEN
            UPDATE ordelo_wa_subscription SET final_milestone = SNAPSHOT WHERE id = binding.id;
        END IF;
        SELECT
            coalesce(jsonb_agg(jsonb_build_object('id', e.id, 'event_key', e.event_key, 'created_at', e.occurred_at)
                ORDER BY e.id), '[]'::jsonb) INTO new_events
        FROM
            order_customer_event e
        WHERE
            e.order_number = binding.order_number
            AND NOT EXISTS (
                SELECT
                    1
                FROM
                    ordelo_wa_order_event q
                WHERE
                    q.order_number = binding.order_number
                    AND q.events @> jsonb_build_array(jsonb_build_object('id', e.id)));

        IF SNAPSHOT IS NOT DISTINCT FROM binding.staged_state AND new_events = '[]'::jsonb THEN
            CONTINUE;
        END IF;

        SELECT
            coalesce(max(version), 0) + 1 INTO next_version
        FROM
            ordelo_wa_order_event
        WHERE
            order_number = binding.order_number;

        SELECT
            coalesce(jsonb_agg(d.event ORDER BY d.event_id), '[]'::jsonb) INTO pending_events
        FROM ( SELECT DISTINCT ON (event_id)
                (event ->> 'id')::bigint AS event_id,
                event
            FROM (
                SELECT
                    jsonb_array_elements(q.events) AS event
                FROM
                    ordelo_wa_order_event q
                WHERE
                    q.subscription_id = binding.id
                    AND q.outcome = 'pending'
                UNION ALL
                SELECT
                    jsonb_array_elements(new_events)) AS combined
            ORDER BY
                event_id) AS d;

        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'superseded'
        WHERE
            subscription_id = binding.id
            AND outcome = 'pending';
        INSERT INTO ordelo_wa_order_event (subscription_id, order_number, version, milestone, events)
            VALUES (binding.id, binding.order_number, next_version, snapshot, pending_events);
        UPDATE
            ordelo_wa_subscription
        SET
            staged_state = SNAPSHOT,
            event_version = next_version
        WHERE
            id = binding.id;
    END LOOP;

    RETURN QUERY
    SELECT
        q.id
    FROM
        ordelo_wa_order_event q
        JOIN ordelo_wa_subscription s ON s.id = q.subscription_id
    WHERE
        q.outcome = 'pending'
        AND s.stopped_at IS NULL
        AND s.expires_at > now()
        AND s.destination IS NOT NULL
        AND (p_order_number IS NULL
            OR s.order_number = p_order_number)
        AND ordelo_wa_progress_enabled (s.order_number)
    ORDER BY
        q.created_at,
        q.id
    LIMIT 50;
END;
$$;
CREATE OR REPLACE FUNCTION public.ordelo_wa_order_event_claim (p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    routing jsonb;
    binding ordelo_wa_subscription%ROWTYPE;
    candidate ordelo_wa_order_event%ROWTYPE;
    SNAPSHOT jsonb;
    due boolean;
    v_payment_status text;
    v_previous_thread_id text;
BEGIN
    SELECT
        s.* INTO binding
    FROM
        ordelo_wa_subscription s
        JOIN ordelo_wa_order_event q ON q.subscription_id = s.id
    WHERE
        q.id = p_ticket
    FOR UPDATE
        OF s;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;

    SELECT
        * INTO candidate
    FROM
        ordelo_wa_order_event
    WHERE
        id = p_ticket
    FOR UPDATE;
    IF NOT FOUND OR candidate.outcome NOT IN ('pending', 'superseded') THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;
    IF candidate.outcome = 'superseded' OR candidate.version < binding.event_version OR EXISTS (
        SELECT
            1
        FROM
            ordelo_wa_order_event q
        WHERE
            q.order_number = candidate.order_number AND q.version > candidate.version) THEN
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'superseded'
        WHERE
            id = p_ticket;
        RETURN jsonb_build_object('result', 'superseded');
    END IF;
    IF binding.stopped_at IS NOT NULL OR binding.expires_at <= now() OR binding.destination IS NULL OR NOT ordelo_wa_progress_enabled (binding.order_number) THEN
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'dropped'
        WHERE
            id = p_ticket;
        RETURN jsonb_build_object('result', 'dropped');
    END IF;

    SELECT f.payment_status INTO v_payment_status
    FROM food_order f WHERE f.order_number = binding.order_number;
    IF v_payment_status = 'requires_payment' THEN
        routing := ordelo_wa_thread_current(binding.destination);
        IF routing ->> 'result' IS DISTINCT FROM 'active' THEN
            UPDATE ordelo_wa_order_event SET outcome = 'dropped' WHERE id = p_ticket;
            RETURN jsonb_build_object('result', 'no_chat');
        END IF;
        routing := jsonb_build_object('chat_thread_id', routing ->> 'thread_id', 'thread_started', FALSE);
    ELSE
        routing := ordelo_wa_thread_for_destination(binding.destination);
    END IF;
    IF routing IS NULL THEN
        UPDATE
            ordelo_wa_order_event
        SET
            outcome = 'dropped'
        WHERE
            id = p_ticket;
        RETURN jsonb_build_object('result', 'dropped');
    END IF;
    IF (routing ->> 'thread_started')::boolean THEN
        SELECT t.thread_id INTO v_previous_thread_id
        FROM thread t
        WHERE t.agent = 'ORDELO_WA' AND t.recipient = binding.destination AND t.is_active IS FALSE
            AND t.thread_id <> routing ->> 'chat_thread_id'
        ORDER BY t.last_access_dtts DESC NULLS LAST, t.thread_id DESC
        LIMIT 1;
    END IF;
    SNAPSHOT := ordelo_wa_effective_milestone (binding.id);
    due := SNAPSHOT IS DISTINCT FROM binding.sent_state;
    UPDATE
        ordelo_wa_subscription
    SET
        final_milestone = CASE WHEN SNAPSHOT->>'state' IN ('delivered', 'collected', 'cancelled', 'failed') THEN SNAPSHOT ELSE final_milestone END,
        staged_state = SNAPSHOT,
        sent_state = CASE WHEN due THEN
            SNAPSHOT
        ELSE
            sent_state
        END
    WHERE
        id = binding.id;
    UPDATE
        ordelo_wa_order_event
    SET
        outcome = 'attempted',
        attempted_at = now(),
        milestone = SNAPSHOT,
        update_due = due
    WHERE
        id = p_ticket;

    -- 'town': the storefront town slug from the order's checkout session (web_session_meta.town_slug, checked against
    -- RESTAURANTS at checkout), for the order-page URL /town/{town}/orders/{order}; JSON null without a session row.
    RETURN jsonb_build_object('result', 'claimed', 'ticket', p_ticket, 'subscription_id', binding.id, 'order_number', binding.order_number, 'version', candidate.version, 'milestone', SNAPSHOT, 'dispatch_id', (SELECT dd.dispatch_id FROM delivery_dispatch dd WHERE dd.order_number = binding.order_number AND dd.status IN ('assigned', 'pickedup') ORDER BY dd.dispatch_id DESC LIMIT 1), 'events', candidate.events, 'update_due', due, 'destination', binding.destination, 'town', (
            SELECT
                m.town_slug
            FROM
                web_order_request r
                JOIN web_session_meta m USING (thread_id)
            WHERE
                r.order_number = binding.order_number), 'previous_thread_id', v_previous_thread_id, 'customer_name', (
            SELECT NULLIF(btrim(cm.cust_name), '')
            FROM food_order f JOIN customer_master cm ON cm.cust_id = f.recipient
            WHERE f.order_number = binding.order_number AND cm.cust_name IS DISTINCT FROM cm.cust_id), 'restaurant_name', (
            SELECT rm.rest_name FROM restaurant_master rm
            WHERE rm.rest_ref = split_part(binding.order_number, '-', 1)), 'restaurant_phone', (
            SELECT rm.public_phone FROM restaurant_master rm
            WHERE rm.rest_ref = split_part(binding.order_number, '-', 1))) || routing;
END;
$$;

COMMIT;
