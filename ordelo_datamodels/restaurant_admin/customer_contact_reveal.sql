-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/customer_contact_reveal.sql
-- The audited Contact customer reveal: who may see an Ordelo customer's name and phone, until when, and the record of every attempt.
-- =============================================================================================
-- LIVE CHECK    matches the live database (2026-12-19): new file, applied to live on 2026-12-19 00:45 GMT
--               (migrations/2026-12-web-customer-contact.sql part D, stage 1 of plans/web-customer-contact/plan.md; ADR 0026) and compared with the live catalogue.
-- OBJECTS       table  customer_contact_reveal
--                   Audit of every Contact customer tap, refused or not (metadata only, never the contact itself).
--               fn     order_contact_window(p_order_number varchar) -> jsonb
--                   Whether the contact may still be revealed for the order: {eligible, closes_at, reason}.
--               fn     t_contact_reveal(p_bot_key text, p_tg_user_id bigint, p_order_number text) -> jsonb
--                   The reveal: authorise, check receipt and window, write the audit row, then release the contact.
--               fn     t_contact_reveal_delivered(p_audit_id bigint, p_delivered boolean) -> jsonb
--                   Record whether the private Telegram message carrying the contact was delivered.
-- REQUIRES      ordering/customer_contact.sql (order_customer_contact)
--               ordering/order_closed_at.sql (closed_at on both summaries)
--               restaurant_admin/restaurant_order_decision.sql (t_order_admin_phone)
--               telegram/t_sent_messages.sql (kind 'receipt' rows)
--               delivery/delivery_summary.sql
--               takeaway/takeaway_summary.sql
--               restaurant-agents: food_order (storefront, order_dtts)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  Creates one table. Every t_contact_reveal() call inserts one audit row.
-- HOW IT FITS   ADR 0026. The Telegram kitchen receipt for an Ordelo-storefront order has a Contact customer button. A tap calls
--               t_contact_reveal(); on 'ok' Python sends name and +phone as a PRIVATE message to the tapping admin and then calls
--               t_contact_reveal_delivered(). The decision lives here, once, so a stale button is still refused:
--                 checks, in this order (the first failing one is the result):
--                   not_found      no such order
--                   not_authorised t_order_admin_phone(bot, tuid, rest_ref) is NULL: the tapper is not a CURRENT admin of the restaurant
--                   not_ordelo     the order's storefront is not explicitly 'ordelo' (direct, NULL and unknown are refused)
--                   no_receipt     no t_sent_messages row with kind 'receipt' for the order (the kitchen never got one)
--                   expired        order_contact_window() says not eligible
--                   no_contact     order_customer_contact() has no phone
--                   ok             name, phone, phone_source are returned
--               The audit row is inserted on EVERY path, in the same transaction that returns the contact: if the insert fails,
--               nothing is released. Whether the private message arrived is recorded afterwards, separately.
--               WINDOW (order_contact_window): the terminal time is coalesce(delivery_summary.closed_at, takeaway_summary.closed_at)
--               (ordering/order_closed_at.sql). A closed order (completed, timedout, declined) is eligible while
--               now() <= closed_at + 24 h; a closed order with NULL closed_at is NOT eligible (ended at an unknown time). An open
--               order is eligible only while now() < food_order.order_dtts + 48 h, so an order stuck open cannot be revealed forever.
--               A rider withdrawing while the order continues never changes the summary status, so it does not start the clock.
-- LIFECYCLE     customer_contact_reveal rows are appended by t_contact_reveal(); delivered / delivered_at are filled once by
--               t_contact_reveal_delivered() for an 'ok' row. Rows are never updated otherwise. Retention of the audit (proposal 12
--               months) is not implemented here (plan §5.3).
-- CALLED BY     order_contact_window:
--                 sql       t_contact_reveal() (this file)
--                 sql       t_receipt_snapshot() (restaurant_admin/restaurant_ready_adjust_notices.sql, facts.can_reveal_contact)
--               t_contact_reveal:
--                 python    utils_common/order_management/customer_contact.py: reveal_contact()
--                 python    channels/telegram/rest_admin/receipts/__init__.py: Receipts.reveal()
--               t_contact_reveal_delivered:
--                 python    utils_common/order_management/customer_contact.py: reveal_delivered()
--                 python    channels/telegram/rest_admin/receipts/__init__.py: Receipts.reveal()
-- PYTHON MODEL  utils_common/order_management/customer_contact.py RevealOutcome
-- SECURITY      customer_contact_reveal: RLS ON, REVOKE ALL from PUBLIC/anon/authenticated (service_role reaches it only through the
--               functions and operator SQL). All three functions are SECURITY DEFINER with search_path = public, REVOKE ALL from
--               PUBLIC/anon/authenticated, EXECUTE for service_role only: call them with client_ordelo_service.
-- TESTS         tests/sql/test_customer_contact_reveal_sql.py
-- GOTCHAS       The 30-day ledger purge (telegram/t_housekeeping.sql: closed t_sent_messages rows after TGRAM_LEDGER_RETENTION_DAYS,
--               default 30) outlives the 24 h window, so 'no_receipt' cannot be caused by housekeeping inside the window.
--               The 24 h limit governs NEW reveals only; it does not erase a contact already sent in a Telegram message.
--               The snapshot's can_reveal_contact does not check the admin (it is per order); the reveal checks per tap.
--               The status-only receipt refresh scans 3 days, so a button can stay drawn after the window closes: the live
--               check here is what refuses it.
--               t_contact_reveal may be asked about any text: an unknown order still gets an audit row (result not_found).
-- SEE ALSO      ordering/customer_contact.sql
--               ordering/order_closed_at.sql
--               restaurant_admin/restaurant_customer_disclosure.sql
--               restaurant_admin/restaurant_ready_adjust_notices.sql
--               telegram/t_housekeeping.sql
--               docs/telegram-layer.md (section 6)
--               docs/adr/0026-restaurants-see-ordelo-customer-contact-only-by-an-audited-reveal.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table customer_contact_reveal
--   One row per Contact customer tap. Never holds the contact itself.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.customer_contact_reveal (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_number text, -- as asked (may not exist when result = not_found)
    rest_ref text, -- the order's restaurant
    bot_key text, -- the Telegram bot that took the tap
    tg_user_id bigint, -- the person who tapped (never the chat)
    admin_phone text, -- the roster phone t_order_admin_phone() matched; NULL when not authorised
    result text NOT NULL CHECK (result IN ('ok', 'not_authorised', 'not_ordelo', 'no_receipt', 'expired', 'no_contact', 'not_found')),
    delivered boolean, -- NULL until t_contact_reveal_delivered(); only for result = ok
    delivered_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS customer_contact_reveal_order ON public.customer_contact_reveal (order_number, created_at);

ALTER TABLE public.customer_contact_reveal ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.customer_contact_reveal FROM PUBLIC, anon, authenticated;

COMMENT ON TABLE public.customer_contact_reveal IS 'Audit of every Contact customer tap (ADR 0026): who, which order, the result and whether the private message was delivered. Never holds the contact.';

-- ---------------------------------------------------------------------------------------------
-- function order_contact_window(p_order_number varchar) -> jsonb
--   {eligible boolean, closes_at timestamptz|null, reason text}. reason:
--     'closed'         terminal status, inside 24 h of closed_at (closes_at = closed_at + 24 h)
--     'closed_expired' terminal status, past closed_at + 24 h
--     'closed_unknown' terminal status with NULL closed_at (not eligible)
--     'open'           not terminal and younger than 48 h (closes_at = order_dtts + 48 h)
--     'open_too_old'   not terminal and 48 h or older
--     'open_unknown_age' not terminal and order_dtts is NULL (not eligible)
--     'not_found'      no summary row for the order
--   Terminal statuses are completed, timedout and declined (ordering/order_closed_at.sql).
--   Reads delivery_summary, takeaway_summary, food_order; writes nothing.
-- ---------------------------------------------------------------------------------------------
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

-- ---------------------------------------------------------------------------------------------
-- function t_contact_reveal(p_bot_key text, p_tg_user_id bigint, p_order_number text) -> jsonb
--   {result, audit_id, name, phone, phone_source}
--     result ok | not_authorised | not_ordelo | no_receipt | expired | no_contact | not_found (checks in the order of the header)
--     audit_id      the customer_contact_reveal row written for THIS call (always set)
--     name, phone, phone_source  only when result is 'ok' (phone digits-only E.164, no '+'); JSON null otherwise
--   Reads food_order, delivery_summary, takeaway_summary, t_sent_messages; calls t_order_admin_phone(),
--   order_contact_window(), order_customer_contact(); writes customer_contact_reveal (one row, every path).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_contact_reveal (p_bot_key text, p_tg_user_id bigint, p_order_number text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_found boolean;
    v_storefront text;
    v_rest_ref text;
    v_admin text;
    v_result text;
    v_contact jsonb;
    v_audit bigint;
BEGIN
    SELECT
        TRUE,
        f.storefront,
        coalesce(ds.rest_ref, ts.rest_ref, split_part(f.order_number, '-', 1)) INTO v_found,
        v_storefront,
        v_rest_ref
    FROM
        public.food_order f
        LEFT JOIN public.delivery_summary ds ON ds.order_number = f.order_number
        LEFT JOIN public.takeaway_summary ts ON ts.order_number = f.order_number
    WHERE
        f.order_number = p_order_number;

    IF NOT coalesce(v_found, FALSE) THEN
        v_result := 'not_found';
    ELSE
        v_admin := public.t_order_admin_phone (p_bot_key, p_tg_user_id, v_rest_ref);
        IF v_admin IS NULL THEN
            v_result := 'not_authorised';
        ELSIF v_storefront IS DISTINCT FROM 'ordelo' THEN
            v_result := 'not_ordelo';
        ELSIF NOT EXISTS (
            SELECT
                1
            FROM
                public.t_sent_messages m
            WHERE
                m.subject_type = 'order'
                AND m.subject_ref = p_order_number
                AND m.kind = 'receipt') THEN
            v_result := 'no_receipt';
        ELSIF NOT coalesce((public.order_contact_window (p_order_number::varchar) ->> 'eligible')::boolean, FALSE) THEN
            v_result := 'expired';
        ELSE
            v_contact := public.order_customer_contact (p_order_number::varchar);
            v_result := CASE WHEN v_contact ->> 'result' = 'ok' THEN
                'ok'
            ELSE
                'no_contact'
            END;
        END IF;
    END IF;

    -- Same transaction as the return below: if this INSERT fails, the function raises and nothing is released.
    INSERT INTO public.customer_contact_reveal (order_number, rest_ref, bot_key, tg_user_id, admin_phone, result)
        VALUES (p_order_number, v_rest_ref, p_bot_key, p_tg_user_id, v_admin, v_result)
    RETURNING
        id INTO v_audit;

    RETURN jsonb_build_object('result', v_result, 'audit_id', v_audit, 'name', CASE WHEN v_result = 'ok' THEN
            v_contact -> 'name'
        END, 'phone', CASE WHEN v_result = 'ok' THEN
            v_contact -> 'phone'
        END, 'phone_source', CASE WHEN v_result = 'ok' THEN
            v_contact -> 'phone_source'
        END);
END
$$;

-- ---------------------------------------------------------------------------------------------
-- function t_contact_reveal_delivered(p_audit_id bigint, p_delivered boolean) -> jsonb
--   Record the outcome of the private message that carried the contact. {result ok | not_found}
--     'ok'         the audit row is a result-'ok' row; delivered / delivered_at are set (first outcome wins, a repeat changes nothing)
--     'not_found'  no such row, or the row is a refusal (a refusal released nothing, so has no delivery to record)
--   Writes customer_contact_reveal (delivered, delivered_at) only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_contact_reveal_delivered (p_audit_id bigint, p_delivered boolean)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF p_delivered IS NULL OR NOT EXISTS (
        SELECT
            1
        FROM
            public.customer_contact_reveal
        WHERE
            id = p_audit_id
            AND result = 'ok') THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    UPDATE
        public.customer_contact_reveal
    SET
        delivered = p_delivered,
        delivered_at = now()
    WHERE
        id = p_audit_id
        AND result = 'ok'
        AND delivered IS NULL;
    RETURN jsonb_build_object('result', 'ok');
END
$$;

COMMENT ON FUNCTION public.order_contact_window (varchar) IS 'Whether the customer contact may still be revealed for the order: {eligible, closes_at, reason}. 24 h after closed_at, or 48 h after the order while still open.';

COMMENT ON FUNCTION public.t_contact_reveal (text, bigint, text) IS 'Contact customer reveal: authorise the tapping admin, check storefront, sent receipt and window, write the audit row, then release name and phone. Service role only.';

COMMENT ON FUNCTION public.t_contact_reveal_delivered (bigint, boolean) IS 'Record whether the private message carrying a revealed contact was delivered (result-ok audit rows only).';

REVOKE ALL ON FUNCTION public.order_contact_window (varchar) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.t_contact_reveal (text, bigint, text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.t_contact_reveal_delivered (bigint, boolean) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.order_contact_window (varchar) TO service_role;

GRANT EXECUTE ON FUNCTION public.t_contact_reveal (text, bigint, text) TO service_role;

GRANT EXECUTE ON FUNCTION public.t_contact_reveal_delivered (bigint, boolean) TO service_role;
