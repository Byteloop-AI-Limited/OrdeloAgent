-- =============================================================================================
-- ordelo_datamodels/payment/record_payment_capture.sql
-- Payment capture ledger: record a capture request and its result once, with the customer event in the same transaction.
-- =============================================================================================
-- LIVE CHECK    New 2026-12 (restaurant-agents plans/elas-move-and-delivery-support.md, OA-0 / OA-3). Not applied to live yet.
-- OBJECTS       fn     record_payment_capture(p_order_number text, p_kind text, p_operation_key text, p_payload jsonb) -> jsonb
--                          result: recorded | duplicate | unknown_order | invalid
--               fn     payment_capture_state(p_order_number text) -> jsonb
--                          result: none | requested | succeeded | failed
-- REQUIRES      payment/payment_event.sql, food_order, notifications/order_customer_event.sql,
--               notifications/order_progress.sql (apply its 2026-12 version first, see GOTCHAS)
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent (CREATE OR REPLACE). No BEGIN/COMMIT.
-- SIDE EFFECTS  record_payment_capture writes one payment_event row and, for capture_succeeded, one order_customer_event
--               'payment_captured'. No HTTP call and no charge: the caller talks to the payment provider.
-- HOW IT FITS   Rider accepted (delivery) or pickup confirmed (takeaway) -> OrdeloAgent
--                 record_payment_capture(order, 'capture_requested', key) -> 'recorded': call the provider once
--                 -> record_payment_capture(order, 'capture_succeeded' | 'capture_failed', key).
--               'duplicate' on the request means an earlier call already asked: read payment_capture_state() instead of
--                 charging again. 'requested' with no result is an unknown outcome for operations to check at the provider.
-- LIFECYCLE     food_order.payment_status is never touched (ADR 0002: no new values). The history is payment_event.
-- CALLED BY     record_payment_capture, payment_capture_state: utils_common/payment_ms/payment_events.py
-- PYTHON MODEL  none
-- SECURITY      Functions revoked from PUBLIC, anon, authenticated; EXECUTE to service_role. SECURITY DEFINER, pinned search_path.
-- TESTS         tests/sql/test_record_payment_capture_sql.py
-- GOTCHAS       p_payload must hold no customer data; mark a TEST3100 simulation with {"test": true}.
--               Before 2026-12 order_progress read a cancelled and captured order as 'refunded'. Recording WhatsApp captures
--                 needs the newer body, or the page would announce a refund nobody made.
-- SEE ALSO      payment/payment_event.sql, payment/record_payment_authorised.sql, notifications/order_progress.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function record_payment_capture(p_order_number text, p_kind text, p_operation_key text, p_payload jsonb DEFAULT '{}') -> jsonb
--   Record one step of one capture operation. provider_event_id = 'ordelo:<kind>:<order_id>:<operation_key>' is unique, so the
--   same step of the same operation is written once.
--   result  invalid        unknown kind or blank operation key; nothing written
--           unknown_order  no food_order with that number; nothing written
--           duplicate      this step was recorded before
--           recorded       written now
--   For capture_succeeded the 'payment_captured' customer event is written in the same transaction (its key makes it once
--   per order), so order_progress never sees one without the other.
--   Data: reads food_order; writes payment_event, order_customer_event.
-- ---------------------------------------------------------------------------------------------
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

-- ---------------------------------------------------------------------------------------------
-- function payment_capture_state(p_order_number text) -> jsonb
--   What the ledger knows about charging this order: {result}. A success always wins; otherwise the latest step counts.
--   result  none | succeeded | failed | requested {requested_at}. Data: reads food_order, payment_event.
-- ---------------------------------------------------------------------------------------------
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
