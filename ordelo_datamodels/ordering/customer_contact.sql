-- =============================================================================================
-- ordelo_datamodels/ordering/customer_contact.sql
-- The one reader of an order's customer contact (name and phone), and the rider's assignment-checked lookup.
-- =============================================================================================
-- LIVE CHECK    applied to live 2026-12-19 00:45 GMT and checked (was: not yet on live (written 2026-12-19, plans/web-customer-contact/plan.md §2.1 and §3.1); the owner applies this file in
--               stage 1 (after core/customer_master.sql), then runs scripts/datamodels/drift_check.py.
-- OBJECTS       fn     customer_display_name(p_name text, p_key text) -> text
--                   Internal helper: the name when it is a real name, else NULL.
--               fn     order_customer_contact(p_order_number varchar) -> jsonb
--                   The order's customer contact: {result ok|no_contact|not_found, name, phone, phone_source checkout|whatsapp_number}.
--               fn     rider_customer_contact(p_dispatch_id bigint, p_rider_id text) -> jsonb
--                   The contact for the rider who holds that dispatch: {result ok|not_assigned|no_contact|not_found, order_number, name, phone, phone_source}.
-- REQUIRES      core/customer_master.sql (cust_phone)
--               restaurant-agents: food_order (recipient, origin_channel)
--               dispatch/delivery_dispatch.sql
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE OR REPLACE, REVOKE and GRANT.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  none (read-only functions).
-- HOW IT FITS   Customer contact module (plan §2.1, ADR 0025). The WhatsApp customer key (customer_master.cust_id, food_order.recipient)
--               is OPAQUE: Meta business-scoped user IDs mean it may stop being a phone number. So code never infers "can I call
--               this customer" from the key's shape (isdigit, W-id, name = key). It asks order_customer_contact(), which names
--               where a phone came from:
--                 'checkout'         customer_master.cust_phone, typed at web checkout (digits-only E.164);
--                 'whatsapp_number'  TRANSITIONAL RULE, only when food_order.origin_channel = 'whatsapp' and the key is a plausible
--                                    E.164 digit string (^[1-9][0-9]{6,14}$). Delete this one rule when WhatsApp writers store a
--                                    Meta-supplied phone in cust_phone.
--               A BSUID-shaped key, or a W-id key on a WhatsApp-origin order, yields no phone. 'ok' REQUIRES a phone: a name-only
--               legacy row is 'no_contact', because both callers exist to place a call.
--               Actor checks stay at each caller's own seam, not here: t_contact_reveal() (restaurant_admin/customer_contact_reveal.sql)
--               checks the sent receipt, the current admin, the storefront and the window; rider_customer_contact() below checks
--               that this rider holds the live assignment for that dispatch, so a queued request after a reassignment is refused.
-- LIFECYCLE     Stateless: every call is a live read of customer_master, food_order and delivery_dispatch.
-- CALLED BY     customer_display_name:
--                 sql       order_customer_contact()
--               order_customer_contact:
--                 sql       rider_customer_contact(), t_contact_reveal() and order_contact_window consumers
--                           (restaurant_admin/customer_contact_reveal.sql), t_receipt_snapshot() (facts.can_reveal_contact)
--               rider_customer_contact:
--                 python    utils_common/order_management/customer_contact.py: rider_customer_contact()
--                 python    ordelo/agents/rider_agent.py: send_customer_contact() (through that wrapper)
-- PYTHON MODEL  utils_common/order_management/customer_contact.py CustomerContact (frozen dataclass: name, phone, phone_source)
-- SECURITY      All three functions: SECURITY DEFINER with search_path = public (they read customer_master, which anon and
--               authenticated cannot read for web rows). REVOKE ALL from PUBLIC, anon, authenticated; EXECUTE for service_role only.
--               Call them with client_ordelo_service.
-- TESTS         tests/sql/test_customer_contact_sql.py
-- GOTCHAS       p_dispatch_id is bigint (delivery_dispatch.dispatch_id is serial/integer; the comparison widens).
--               A dispatch that was deleted (cancel before pickup removes the row) is 'not_found'; a dispatch held by another rider,
--               or this rider's own dispatch in any status other than assigned / pickedup (accepted, missed, declined, completed...),
--               is 'not_assigned'. Both mean "send no contact".
--               'phone' is digits only, no '+': callers add the '+' for display and dialling.
--               A name that is blank, equals the key, or looks like a phone ('^\+?[0-9 ]{7,}$') is not a name: name is NULL then.
-- SEE ALSO      core/customer_master.sql
--               restaurant_admin/customer_contact_reveal.sql
--               restaurant_admin/restaurant_customer_disclosure.sql (its own phone-like regex is unchanged; it reads summaries, not this)
--               docs/adr/0025-web-checkout-captures-customer-contact-and-the-w-id-stays-the-key.md
--               docs/adr/0026-restaurants-see-ordelo-customer-contact-only-by-an-audited-reveal.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function customer_display_name(p_name text, p_key text) -> text
--   The trimmed name, or NULL when the name is blank, equals the customer key, or looks like a phone number
--   (digits and spaces, 7 or more, optional leading '+'). Pure; reads and writes no tables.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.customer_display_name (p_name text, p_key text)
    RETURNS text
    LANGUAGE sql
    IMMUTABLE
    AS $$
    SELECT
        CASE WHEN nullif(btrim(p_name), '') IS NULL
            OR btrim(p_name) = btrim(coalesce(p_key, ''))
            OR btrim(p_name) ~ '^\+?[0-9 ]{7,}$' THEN
            NULL
        ELSE
            btrim(p_name)
        END
$$;

-- ---------------------------------------------------------------------------------------------
-- function order_customer_contact(p_order_number varchar) -> jsonb
--   {result, name, phone, phone_source}
--     'ok'          a phone exists: phone (digits-only E.164), phone_source 'checkout' | 'whatsapp_number', name (may be NULL)
--     'no_contact'  the order exists but no phone is known (name-only legacy row, BSUID-shaped key, W-id without cust_phone)
--     'not_found'   no such order
--   name, phone and phone_source are JSON null unless result is 'ok'.
--   Joins food_order.recipient to customer_master. Reads food_order, customer_master; writes nothing.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.order_customer_contact (p_order_number varchar)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_key text;
    v_channel text;
    v_name text;
    v_cust_phone text;
    v_phone text;
    v_source text;
BEGIN
    SELECT
        f.recipient,
        f.origin_channel,
        cm.cust_name,
        cm.cust_phone INTO v_key,
        v_channel,
        v_name,
        v_cust_phone
    FROM
        public.food_order f
        LEFT JOIN public.customer_master cm ON cm.cust_id = f.recipient
    WHERE
        f.order_number = p_order_number;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found', 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;

    IF v_cust_phone IS NOT NULL THEN
        v_phone := v_cust_phone;
        v_source := 'checkout';
    ELSIF v_channel = 'whatsapp' AND v_key ~ '^[1-9][0-9]{6,14}$' THEN
        -- TRANSITIONAL RULE (see header): a WhatsApp customer's digit key is their number. Remove when cust_phone is filled for them.
        v_phone := v_key;
        v_source := 'whatsapp_number';
    END IF;

    IF v_phone IS NULL THEN
        RETURN jsonb_build_object('result', 'no_contact', 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'name', public.customer_display_name (v_name, v_key), 'phone', v_phone, 'phone_source', v_source);
END
$$;

-- ---------------------------------------------------------------------------------------------
-- function rider_customer_contact(p_dispatch_id bigint, p_rider_id text) -> jsonb
--   For the rider's Contact Customer button. {result, order_number, name, phone, phone_source}
--     'ok'            this rider holds the dispatch (status assigned or pickedup) and order_customer_contact() is ok
--     'not_assigned'  the dispatch exists but belongs to another rider, or is not assigned / pickedup (losing, missed, declined,
--                     completed...): nothing is released
--     'no_contact'    assigned, but the order has no phone (order_number is returned, the rest is null)
--     'not_found'     no such dispatch (never existed, or deleted by a cancel before pickup), or its order is gone
--   Reads delivery_dispatch; calls order_customer_contact(); writes nothing.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rider_customer_contact (p_dispatch_id bigint, p_rider_id text)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text;
    v_rider text;
    v_status text;
    v_contact jsonb;
BEGIN
    SELECT
        d.order_number,
        d.rider_id,
        d.status INTO v_order,
        v_rider,
        v_status
    FROM
        public.delivery_dispatch d
    WHERE
        d.dispatch_id = p_dispatch_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found', 'order_number', NULL, 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;
    IF p_rider_id IS NULL OR v_rider IS DISTINCT FROM p_rider_id OR v_status NOT IN ('assigned', 'pickedup') THEN
        RETURN jsonb_build_object('result', 'not_assigned', 'order_number', NULL, 'name', NULL, 'phone', NULL, 'phone_source', NULL);
    END IF;

    v_contact := public.order_customer_contact (v_order::varchar);
    RETURN jsonb_build_object(
        'result', v_contact ->> 'result',
        'order_number', v_order,
        'name', v_contact -> 'name',
        'phone', v_contact -> 'phone',
        'phone_source', v_contact -> 'phone_source');
END
$$;

COMMENT ON FUNCTION public.customer_display_name (text, text) IS 'Internal: the trimmed name, or NULL when it is blank, equals the key or looks like a phone number.';

COMMENT ON FUNCTION public.order_customer_contact (varchar) IS 'The order''s customer contact {result ok|no_contact|not_found, name, phone, phone_source checkout|whatsapp_number}; ok requires a phone. Service role only.';

COMMENT ON FUNCTION public.rider_customer_contact (bigint, text) IS 'The customer contact for the rider holding that dispatch (assigned or pickedup): {result ok|not_assigned|no_contact|not_found, order_number, name, phone, phone_source}. Service role only.';

REVOKE ALL ON FUNCTION public.customer_display_name (text, text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.order_customer_contact (varchar) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.rider_customer_contact (bigint, text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.customer_display_name (text, text) TO service_role;

GRANT EXECUTE ON FUNCTION public.order_customer_contact (varchar) TO service_role;

GRANT EXECUTE ON FUNCTION public.rider_customer_contact (bigint, text) TO service_role;
