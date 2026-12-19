-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 2026-12-19 00:45 GMT, one transaction after the whole files below (prepared 2026-12-19 for stage 1 of plans/web-customer-contact/plan.md; the owner applies it after the whole files
--   order_closed_at.sql, customer_master.sql, customer_contact.sql, customer_contact_reveal.sql and restaurant_customer_disclosure.sql, then runs drift_check.py).
-- Current definitions now live in: delivery/init_delivery.sql
-- takeaway/init_takeaway.sql
-- restaurant_admin/restaurant_ready_adjust_notices.sql
-- dispatch/delivery_dispatch.sql
-- dispatch/rider_offer_alert.sql
-- ordering/ordelo_wa_entry.sql
-- ordering/ordelo_wa_profile.sql
-- Purpose: Apply ONLY the changed objects of those owner files to live, so none of them has to be re-applied as a whole. Re-applying
--   dispatch/delivery_dispatch.sql whole would enable RLS and revoke anon on delivery_dispatch, and the Ordelo WhatsApp owner files are behind live
--   (docs/to-do.md "Commit the live-applied SQL"). Every statement is CREATE OR REPLACE / ADD COLUMN IF NOT EXISTS / DROP IF EXISTS, so it is safe to
--   re-run. It is compatible with the code deployed today: no signature that deployed code calls changes except remember/forget, whose new
--   trailing parameters have defaults.
-- The feature files above are the current truth; this file only records the one-off change.

-- ---------------------------------------------------------------------------------------------
-- 1. init_delivery / init_takeaway: a web key (W-id) keeps the key as customer_name (delivery/init_delivery.sql, takeaway/init_takeaway.sql).
--    CREATE OR REPLACE with the unchanged signature: the live grants are kept (no DROP).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.init_delivery (p_cust_id varchar, p_order_number varchar, p_rest_ref varchar DEFAULT NULL)
    RETURNS TABLE (
        order_number varchar,
        rest_id varchar,
        rest_name text,
        rest_lon double precision,
        rest_lat double precision,
        rest_address text,
        town varchar,
        customer_id varchar,
        customer_name text,
        customer_lon double precision,
        customer_lat double precision,
        customer_address text,
        restaurant_confirmation_status varchar,
        restaurant_update_dtts timestamp with time zone,
        restaurant_admin varchar,
        status varchar,
        rest_confirmation_code integer,
        cust_confirmation_code integer,
        rest_prep_time_minutes integer,
        rest_confirmation_method varchar,
        restaurant_msg_id varchar,
        rider_msg_id varchar,
        customer_msg_id varchar,
        pickup_time timestamp with time zone,
        pickup_date date,
        rest_ref varchar,
        dt date,
        dtts timestamp with time zone,
        redispatch_dtts timestamp with time zone
    )
    AS $$
DECLARE
    v_rest_ref varchar;
    v_rest_id varchar(12);
    v_rest_name text;
    v_rest_lon double precision;
    v_rest_lat double precision;
    v_rest_address text;
    v_town varchar(255);
    v_customer_name text;
    v_customer_lon double precision;
    v_customer_lat double precision;
    v_customer_address text;
    v_salt_number integer;
    v_rest_confirmation_code integer;
    v_cust_confirmation_code integer;
    v_created_at timestamp with time zone := CURRENT_TIMESTAMP;
    v_auto_accept boolean;
    v_pickup_minutes integer;
    v_pickup_time timestamp with time zone;
BEGIN
    -- Derive rest_ref from order_number, or use provided value
    v_rest_ref := COALESCE(p_rest_ref, SPLIT_PART(p_order_number, '-', 1));
    -- Fetch restaurant details
    SELECT
        rm.rest_id,
        rm.rest_name,
        rm.lon,
        rm.lat,
        TRIM(CONCAT_WS(' ', rm.house_number, rm.building_name, rm.street_name, rm.city, rm.postcode)),
        rm.city INTO v_rest_id,
        v_rest_name,
        v_rest_lon,
        v_rest_lat,
        v_rest_address,
        v_town
    FROM
        restaurant_master rm
    WHERE
        rm.rest_ref = v_rest_ref;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Restaurant details not found for rest_ref: %', v_rest_ref;
    END IF;
    -- Fetch customer details
    SELECT
        cm.cust_name,
        cm.lon,
        cm.lat,
        TRIM(CONCAT_WS(' ', cm.house_number, cm.building_name, cm.street_name, cm.city, cm.postcode)) INTO v_customer_name,
        v_customer_lon,
        v_customer_lat,
        v_customer_address
    FROM
        customer_master cm
    WHERE
        cm.cust_id = p_cust_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Customer details not found for cust_id: %', p_cust_id;
    END IF;
    -- A web customer key (W-id, ADR 0025) carries the checkout contact in customer_master, which is protected. The summary
    -- is readable with the anon key, so it keeps the W-id placeholder, never the real name. Direct WhatsApp keeps the name.
    IF p_cust_id ~ '^W[A-Z0-9]{11}$' THEN
        v_customer_name := p_cust_id;
    END IF;
    -- Fetch salt from config
    SELECT
        (config_value)::integer INTO v_salt_number
    FROM
        ordelo_config
    WHERE
        config_key = 'CONFIRMATION_CODE_SALT'
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Salt config not found for CONFIRMATION_CODE_SALT';
    END IF;
    -- Generate confirmation codes
    v_rest_confirmation_code := floor(random() * (90 - (v_salt_number - 100) + 1) + (v_salt_number - 100))::int;
    v_cust_confirmation_code := v_salt_number - v_rest_confirmation_code;

    SELECT
        acceptance.auto_accept,
        acceptance.pickup_minutes,
        acceptance.pickup_time INTO v_auto_accept,
        v_pickup_minutes,
        v_pickup_time
    FROM
        public.resolve_initial_restaurant_acceptance (v_rest_ref, 'delivery', v_created_at) AS acceptance;
    -- Insert summary record and return the complete record
    -- Configured auto-accept orders bypass the confirmation workflow with a
    -- non-null pickup_time; all other orders retain the existing flow.
    RETURN QUERY INSERT INTO delivery_summary (order_number, rest_id, rest_name, rest_lon, rest_lat, rest_address, town, customer_id, customer_name, customer_lon, customer_lat, customer_address, restaurant_confirmation_status, restaurant_update_dtts, status, rest_confirmation_code, cust_confirmation_code, rest_prep_time_minutes, rest_confirmation_method, pickup_time, dtts)
        VALUES (p_order_number, v_rest_id, v_rest_name, v_rest_lon, v_rest_lat, v_rest_address, v_town, p_cust_id, v_customer_name, v_customer_lon, v_customer_lat, v_customer_address, CASE WHEN v_auto_accept THEN
                'auto_accept'
            ELSE
                'restaurant_unconfirmed'
            END, CASE WHEN v_auto_accept THEN
                v_created_at
            ELSE
                NULL
            END, CASE WHEN v_auto_accept THEN
                'unassigned'
            ELSE
                'restaurant_unconfirmed'
            END, v_rest_confirmation_code, v_cust_confirmation_code, v_pickup_minutes, CASE WHEN v_auto_accept THEN
                'configured_auto'
            ELSE
                NULL
            END, v_pickup_time, v_created_at)
        -- Explicit list, qualified by table: RETURNING * breaks ("structure of query does not match function result type")
        -- the moment a column is added to delivery_summary, and bare names clash with the RETURNS TABLE output variables.
    RETURNING
        delivery_summary.order_number, delivery_summary.rest_id, delivery_summary.rest_name, delivery_summary.rest_lon, delivery_summary.rest_lat, delivery_summary.rest_address, delivery_summary.town, delivery_summary.customer_id, delivery_summary.customer_name, delivery_summary.customer_lon, delivery_summary.customer_lat, delivery_summary.customer_address, delivery_summary.restaurant_confirmation_status, delivery_summary.restaurant_update_dtts, delivery_summary.restaurant_admin, delivery_summary.status, delivery_summary.rest_confirmation_code, delivery_summary.cust_confirmation_code, delivery_summary.rest_prep_time_minutes, delivery_summary.rest_confirmation_method, delivery_summary.restaurant_msg_id, delivery_summary.rider_msg_id, delivery_summary.customer_msg_id, delivery_summary.pickup_time, delivery_summary.pickup_date, delivery_summary.rest_ref, delivery_summary.dt, delivery_summary.dtts, delivery_summary.redispatch_dtts;
    -- kick off process_delivery; May be add condition on pickup_time
    -- PERFORM process_delivery();
END;
$$
LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION public.init_takeaway (p_cust_id varchar, p_order_number varchar, p_rest_ref varchar DEFAULT NULL)
    RETURNS TABLE (
        order_number varchar,
        rest_id varchar,
        rest_name text,
        rest_address text,
        town varchar,
        customer_id varchar,
        customer_name text,
        restaurant_confirmation_status varchar,
        restaurant_update_dtts timestamp with time zone,
        restaurant_admin varchar,
        status varchar,
        rest_confirmation_code integer,
        rest_prep_time_minutes integer,
        rest_confirmation_method varchar,
        restaurant_msg_id varchar,
        customer_msg_id varchar,
        pickup_time timestamp with time zone,
        pickup_date date,
        rest_ref varchar,
        dt date,
        dtts timestamp with time zone
    )
    AS $$
DECLARE
    v_rest_ref varchar;
    v_rest_id varchar(12);
    v_rest_name text;
    v_rest_address text;
    v_town varchar(255);
    v_customer_name text;
    v_salt_number integer;
    v_rest_confirmation_code integer;
    v_created_at timestamp with time zone := CURRENT_TIMESTAMP;
    v_auto_accept boolean;
    v_pickup_minutes integer;
    v_pickup_time timestamp with time zone;
BEGIN
    v_rest_ref := COALESCE(p_rest_ref, SPLIT_PART(p_order_number, '-', 1));

    SELECT
        rm.rest_id,
        rm.rest_name,
        TRIM(CONCAT_WS(' ', rm.house_number, rm.building_name, rm.street_name, rm.city, rm.postcode)),
        rm.city INTO v_rest_id,
        v_rest_name,
        v_rest_address,
        v_town
    FROM
        restaurant_master rm
    WHERE
        rm.rest_ref = v_rest_ref;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Restaurant details not found for rest_ref: %', v_rest_ref;
    END IF;

    SELECT
        cm.cust_name INTO v_customer_name
    FROM
        customer_master cm
    WHERE
        cm.cust_id = p_cust_id;

    -- A web customer key (W-id, ADR 0025): the summary is anon-readable, so it keeps the placeholder, never cust_name.
    IF NOT FOUND OR v_customer_name IS NULL OR p_cust_id ~ '^W[A-Z0-9]{11}$' THEN
        v_customer_name := p_cust_id;
    END IF;

    SELECT
        (config_value)::integer INTO v_salt_number
    FROM
        ordelo_config
    WHERE
        config_key = 'CONFIRMATION_CODE_SALT'
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Salt config not found for CONFIRMATION_CODE_SALT';
    END IF;

    v_rest_confirmation_code := floor(random() * (90 - (v_salt_number - 100) + 1) + (v_salt_number - 100))::int;

    SELECT
        acceptance.auto_accept,
        acceptance.pickup_minutes,
        acceptance.pickup_time INTO v_auto_accept,
        v_pickup_minutes,
        v_pickup_time
    FROM
        public.resolve_initial_restaurant_acceptance (v_rest_ref, 'takeaway', v_created_at) AS acceptance;

    RETURN QUERY INSERT INTO takeaway_summary (order_number, rest_id, rest_name, rest_address, town, customer_id, customer_name, restaurant_confirmation_status, restaurant_update_dtts, status, rest_confirmation_code, rest_prep_time_minutes, rest_confirmation_method, pickup_time, dtts)
        VALUES (p_order_number, v_rest_id, v_rest_name, v_rest_address, v_town, p_cust_id, v_customer_name, CASE WHEN v_auto_accept THEN
                'auto_accept'
            ELSE
                'restaurant_unconfirmed'
            END, CASE WHEN v_auto_accept THEN
                v_created_at
            ELSE
                NULL
            END, CASE WHEN v_auto_accept THEN
                'pickup_confirmed'
            ELSE
                'restaurant_unconfirmed'
            END, v_rest_confirmation_code, v_pickup_minutes, CASE WHEN v_auto_accept THEN
                'configured_auto'
            ELSE
                NULL
            END, v_pickup_time, v_created_at)
        -- Explicit list, qualified by table: RETURNING * breaks ("structure of query does not match function result type")
        -- the moment a column is added to takeaway_summary, and bare names clash with the RETURNS TABLE output variables.
    RETURNING
        takeaway_summary.order_number, takeaway_summary.rest_id, takeaway_summary.rest_name, takeaway_summary.rest_address, takeaway_summary.town, takeaway_summary.customer_id, takeaway_summary.customer_name, takeaway_summary.restaurant_confirmation_status, takeaway_summary.restaurant_update_dtts, takeaway_summary.restaurant_admin, takeaway_summary.status, takeaway_summary.rest_confirmation_code, takeaway_summary.rest_prep_time_minutes, takeaway_summary.rest_confirmation_method, takeaway_summary.restaurant_msg_id, takeaway_summary.customer_msg_id, takeaway_summary.pickup_time, takeaway_summary.pickup_date, takeaway_summary.rest_ref, takeaway_summary.dt, takeaway_summary.dtts;
END;
$$
LANGUAGE plpgsql;

-- ---------------------------------------------------------------------------------------------
-- 2. t_receipt_snapshot: facts.can_reveal_contact (restaurant_admin/restaurant_ready_adjust_notices.sql). Needs steps A (order_closed_at.sql),
--    B (customer_master.sql), C (customer_contact.sql) and D (customer_contact_reveal.sql) of the apply list live first.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_receipt_snapshot (p_bot_key text, p_order_number text, p_order_type text, p_dispatch_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public
    AS $$
DECLARE
    v_rest_ref text;
    v_rest_name text;
    v_code integer;
    v_pickup timestamptz;
    v_initial timestamptz;
    v_adj_by text;
    v_ready_at timestamptz;
    v_ready_by text;
    v_disclosure jsonb;
    v_dispatch integer := p_dispatch_id;
    v_rider jsonb;
    v_completed timestamptz;
    f record;
    v_items jsonb;
    v_acc_by text;
    v_acc_at timestamptz;
    v_adj_at timestamptz;
    v_rcs text;
    v_ta_status text;
    v_can_collect boolean := FALSE;
    v_rider_picked_up_at timestamptz;
    v_can_reveal boolean;
BEGIN
    IF p_order_type = 'delivery' THEN
        SELECT
            s.rest_ref,
            s.rest_name,
            s.rest_confirmation_code,
            s.pickup_time,
            s.pickup_time_initial,
            s.pickup_adjusted_by,
            s.ready_at,
            s.ready_by,
            s.restaurant_admin,
            s.restaurant_update_dtts,
            s.pickup_adjusted_at,
            s.restaurant_confirmation_status INTO v_rest_ref,
            v_rest_name,
            v_code,
            v_pickup,
            v_initial,
            v_adj_by,
            v_ready_at,
            v_ready_by,
            v_acc_by,
            v_acc_at,
            v_adj_at,
            v_rcs
        FROM
            public.delivery_summary s
        WHERE
            s.order_number = p_order_number;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        IF v_dispatch IS NULL THEN
            SELECT
                i.dispatch_id INTO v_dispatch
            FROM
                public.delivery_inflight i
            WHERE
                i.order_number = p_order_number;
        END IF;
        SELECT
            jsonb_build_object('id', d.rider_id, 'name', (
                    SELECT
                        m.rider_name
                    FROM public.rider_master m
                    WHERE
                        m.rider_id = d.rider_id LIMIT 1)),
            d.picked_up_at,
            d.delivered_at INTO v_rider, v_rider_picked_up_at, v_completed
        FROM
            public.delivery_dispatch d
        WHERE
            d.dispatch_id = v_dispatch
            AND d.order_number = p_order_number;
    ELSIF p_order_type = 'takeaway' THEN
        SELECT
            s.rest_ref,
            s.rest_name,
            s.rest_confirmation_code,
            s.pickup_time,
            s.ready_at,
            s.ready_by,
            s.restaurant_admin,
            s.restaurant_update_dtts,
            s.restaurant_confirmation_status,
            s.status INTO v_rest_ref,
            v_rest_name,
            v_code,
            v_pickup,
            v_ready_at,
            v_ready_by,
            v_acc_by,
            v_acc_at,
            v_rcs,
            v_ta_status
        FROM
            public.takeaway_summary s
        WHERE
            s.order_number = p_order_number;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        -- P5: a ready takeaway can be marked Collected; once completed, the collected event's time (web orders) is completed_at
        v_can_collect := (v_ta_status = 'pickup_confirmed' AND v_ready_at IS NOT NULL);
        SELECT
            min(e.occurred_at) INTO v_completed
        FROM
            public.order_customer_event e
        WHERE
            e.order_number = p_order_number
            AND e.event_type = 'collected';
    ELSE
        RAISE EXCEPTION 't_receipt_snapshot: bad order type %', p_order_type;
    END IF;

    v_disclosure := public.restaurant_customer_disclosure (p_order_number::varchar);

    SELECT
        * INTO f
    FROM
        public.food_order fo
    WHERE
        fo.order_number = p_order_number;
    SELECT
        COALESCE(jsonb_agg(jsonb_build_object('qty', oi.quantity, 'name', oi.product_name, 'line_total', round((COALESCE(oi.price, 0) * oi.quantity)::numeric, 2), 'mods', COALESCE(to_jsonb (oi.modifications), '[]'::jsonb))
        ORDER BY oi.ctid), '[]'::jsonb) INTO v_items
    FROM
        public.order_item oi
    WHERE
        oi.order_id = f.order_id;

    -- Contact customer button (ADR 0026): an explicitly Ordelo storefront (the same test t_contact_reveal applies), a phone to reveal
    -- and an open window. The admin is not checked here (this is per order); t_contact_reveal checks the tapper on every tap.
    v_can_reveal := coalesce(f.storefront = 'ordelo'
        AND (public.order_customer_contact (p_order_number::varchar) ->> 'result') = 'ok'
        AND (public.order_contact_window (p_order_number::varchar) ->> 'eligible')::boolean, FALSE);

    RETURN jsonb_build_object('status', public.t_receipt_status (p_order_number, p_order_type, v_dispatch), 'rest_ref', v_rest_ref, 'dispatch_id', v_dispatch, 'facts', jsonb_build_object('order_number', p_order_number, 'order_type', p_order_type, 'rest_name', v_rest_name, 'rest_code', v_code, 'pickup_at', v_pickup, 'pickup_initial', v_initial, 'pickup_adjusted_by', CASE WHEN v_adj_by IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('label', public.restaurant_admin_label (v_adj_by), 'phone', v_adj_by)
            END, 'ready_at', v_ready_at, 'ready_by', CASE WHEN v_ready_by IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('label', public.restaurant_admin_label (v_ready_by), 'phone', v_ready_by)
            END, 'rider', v_rider, 'customer', CASE WHEN p_order_type = 'delivery' THEN
                jsonb_build_object('address', v_disclosure -> 'address', 'phone', v_disclosure -> 'phone')
            ELSE
                NULL
            END, 'customer_owner', v_disclosure -> 'customer_owner', 'can_reveal_contact', v_can_reveal, 'customer_label', v_disclosure -> 'customer_label', 'ordelo_rider_line', v_disclosure -> 'ordelo_rider_line', 'items', v_items, 'small_order_fee', f.small_order_fee, 'total', f.total_price, 'notes', v_disclosure -> 'notes', 'pay_at_restaurant', (p_order_type = 'takeaway'
                AND f.payment_status = 'pay_at_rest'), 'completed_at', v_completed, 'accepted_by', CASE WHEN v_acc_by IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('label', public.restaurant_admin_label (v_acc_by), 'phone', v_acc_by)
            END, 'accepted_at', CASE WHEN v_adj_at IS NULL THEN
                v_acc_at
            END, 'accepted_auto', COALESCE(v_rcs = 'auto_accept', FALSE), 'can_collect', v_can_collect, 'rider_picked_up_at', v_rider_picked_up_at), 'destinations', COALESCE((
            SELECT
                jsonb_agg(jsonb_build_object('tcid', d.tcid, 'tuid', d.tuid, 'phone', d.phone, 'label', d.label, 'reply_to', (
                            SELECT
                                m.message_id
                            FROM public.t_sent_messages m
                            WHERE
                                m.bot_key = p_bot_key
                                AND m.tcid = d.tcid
                                AND m.subject_type = 'order'
                                AND m.subject_ref = p_order_number
                                AND m.kind = 'order_card'
                                AND (m.state <> 'closed'
                                    OR m.close_reason = 'edited')
                        ORDER BY m.id DESC LIMIT 1))
        ORDER BY d.tcid)
        FROM public.t_alert_destinations (p_bot_key, v_rest_ref) d), '[]'::jsonb));
END
$$;

-- ---------------------------------------------------------------------------------------------
-- 3. Offer payloads: customer_postcode beside customer_name (dispatch/delivery_dispatch.sql, dispatch/rider_offer_alert.sql). The trigger and
--    the table's grants and RLS are NOT touched; delivery_dispatch.sql must not be re-applied as a whole (it turns RLS on for the table).
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.delivery_dispatch_whook_statement ()
    RETURNS TRIGGER
    AS $$
DECLARE
    response json;
    webhook_payload json;
    app_url varchar;
    hook_url varchar;
BEGIN
    PERFORM
        set_config('statement_timeout', '10000', TRUE);
    -- Build payload by joining new_rows with delivery_detail in one query
    SELECT
        json_build_object('bulk_dispatch', json_agg(row_to_json(t))) INTO webhook_payload
    FROM (
        SELECT
            nr.dispatch_id,
            nr.order_number,
            nr.rider_id,
            nr.rider_payout,
            nr.vehicle_type,
            nr.distance,
            summ.pickup_time,
            summ.rest_id,
            summ.rest_name,
            summ.rest_lon,
            summ.rest_lat,
            summ.rest_address,
            summ.town,
            summ.customer_id,
            summ.customer_name,
            summ.customer_lon,
            summ.customer_lat,
            summ.customer_address,
            -- Full delivery postcode for the offer (ADR 0025 D14); customer_name stays until every renderer uses the postcode.
            cm.postcode AS customer_postcode
        FROM
            new_rows nr
            JOIN delivery_detail det ON nr.order_number = det.order_number
                AND det.vehicle_type = nr.vehicle_type
            JOIN delivery_summary summ ON summ.order_number = nr.order_number
            LEFT JOIN customer_master cm ON cm.cust_id = summ.customer_id) t;
    -- Send single HTTP POST for all new rows
    SELECT
        config_value INTO app_url
    FROM
        ordelo_config
    WHERE
        config_key = 'ORDELO_APP_URL';

    IF app_url IS NULL OR length(app_url) = 0 THEN
        app_url := 'https://rider-agent.ordelo.app';
    END IF;
    -- Ensure no trailing slash before appending path
    IF
    RIGHT (app_url,
    1) = '/' THEN
        app_url :=
    LEFT (app_url,
        length(app_url) - 1);
    END IF;
    hook_url := app_url || '/delivery-hooks/delivery-dispatch';

    response := (
        SELECT
            content
        FROM
            http_post (hook_url, webhook_payload::text, 'application/json'));
    RAISE NOTICE 'Response from HTTP POST: %', response;

    RETURN NULL;
END;
$$
LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION public.rider_offer_reminder_snapshot (p_dispatch_id integer)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public
    AS $$
DECLARE
    v_state jsonb;
    v_out jsonb;
BEGIN
    v_state := public.rider_offer_state (p_dispatch_id);
    SELECT
        jsonb_build_object('dispatch_id', d.dispatch_id, 'order_number', d.order_number, 'rider_id', d.rider_id, 'tcid', r.tcid, 'msg_ref', d.channel_msg_ref, 'offer', CASE WHEN s.order_number IS NULL THEN
                NULL
            ELSE
                jsonb_build_object('dispatch_id', d.dispatch_id, 'order_number', d.order_number, 'rider_id', d.rider_id, 'rider_payout', d.rider_payout, 'vehicle_type', d.vehicle_type, 'distance', d.distance, 'pickup_time', s.pickup_time, 'rest_name', s.rest_name, 'rest_address', s.rest_address, 'customer_name', s.customer_name, 'customer_address', s.customer_address, 'customer_postcode', cm.postcode)
            END) INTO v_out
    FROM
        public.delivery_dispatch d
    LEFT JOIN public.delivery_summary s ON s.order_number = d.order_number
    LEFT JOIN public.customer_master cm ON cm.cust_id = s.customer_id
    LEFT JOIN public.rider_master r ON r.rider_id = d.rider_id
WHERE
    d.dispatch_id = p_dispatch_id;
    RETURN v_state || COALESCE(v_out, jsonb_build_object('dispatch_id', p_dispatch_id, 'offer', NULL));
END
$$;

-- ---------------------------------------------------------------------------------------------
-- 4. ordelo_wa_entry_prefill (ordering/ordelo_wa_entry.sql). A new function only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_entry_prefill (p_thread_id text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    SELECT
        coalesce((
            SELECT
                jsonb_build_object('result', 'ok', 'phone', e.destination)
            FROM
                ordelo_wa_entry_checkout c
                JOIN ordelo_wa_entry e ON e.token_hash = c.token_hash
            WHERE
                c.thread_id = p_thread_id
                AND e.expires_at > now()), jsonb_build_object('result', 'none', 'phone', NULL))
$$;

COMMENT ON FUNCTION public.ordelo_wa_entry_prefill (text) IS 'Backend: the chat number a checkout thread claimed through an unexpired shopping link, for the checkout phone prefill; {result none} otherwise.';

REVOKE ALL ON FUNCTION public.ordelo_wa_entry_prefill (text) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_entry_prefill (text) TO service_role;

-- ---------------------------------------------------------------------------------------------
-- 5. Saved contact and collection (ordering/ordelo_wa_profile.sql). Run these statements together (the Supabase SQL editor runs a script as one
--    transaction): the old 3-argument remember/forget are dropped and the 4-argument ones created in the same step, so a deployed 3-argument
--    call by name never sees a missing function. Only the objects below change; the other profile functions, tables and the cron job are untouched.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE public.ordelo_wa_profile
    ADD COLUMN IF NOT EXISTS contact jsonb;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_enabled(p_thread_id text, p_cust_id text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT EXISTS (
        SELECT 1 FROM web_session_meta
        WHERE thread_id = p_thread_id AND cust_id = p_cust_id AND expires_at > now()
    );
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_read(p_thread_id text, p_cust_id text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    how text := ordelo_wa_profile_proof(p_thread_id, p_cust_id);
    p ordelo_wa_profile%ROWTYPE;
    locked_postcode text;
    v_delivery boolean;
BEGIN
    -- "proof": "code" on not_verified tells the storefront to offer the code check.
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified', 'proof', 'code'); END IF;
    SELECT * INTO p FROM ordelo_wa_profile WHERE destination = chat;
    SELECT postcode, mode = 'delivery' INTO locked_postcode, v_delivery FROM web_session_meta WHERE thread_id = p_thread_id;
    -- A collection checkout gets the contact only: the address keys are absent and has_address is false (the saved
    -- delivery address stays in the row, untouched). "contact" is always present: the object, or JSON null.
    RETURN jsonb_strip_nulls(jsonb_build_object(
        'result', 'ok',
        'proof', how,
        'version', p.version,
        'has_address', coalesce(v_delivery AND p.address IS NOT NULL, false),
        'has_contact', p.contact IS NOT NULL,
        -- Prefill only for the same full postcode: address() keeps the locked postcode and checks only the sector.
        'address', CASE WHEN v_delivery AND p.address->>'postcode' = locked_postcode THEN p.address END,
        'saved_postcode', CASE WHEN v_delivery AND p.address IS NOT NULL AND p.address->>'postcode' IS DISTINCT FROM locked_postcode
                               THEN p.address->>'postcode' END))
        || jsonb_build_object('contact', p.contact);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_check_verify(p_thread_id text, p_cust_id text, p_code_hash bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    target ordelo_wa_profile_check%ROWTYPE;
    m web_session_meta%ROWTYPE;
    v_delivery boolean;
BEGIN
    IF NOT ordelo_wa_profile_enabled(p_thread_id, p_cust_id) THEN RETURN jsonb_build_object('result', 'unavailable'); END IF;
    SELECT * INTO target FROM ordelo_wa_profile_check
        WHERE thread_id = p_thread_id AND cust_id = p_cust_id AND claimed_at IS NOT NULL AND verified_at IS NULL
        ORDER BY claimed_at DESC LIMIT 1 FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'no_code'); END IF;
    IF target.expires_at <= now() THEN RETURN jsonb_build_object('result', 'expired'); END IF;
    IF target.failures >= 5 OR ordelo_wa_profile_locked(target.destination) THEN
        RETURN jsonb_build_object('result', 'locked');
    END IF;
    IF p_code_hash IS DISTINCT FROM target.code_hash THEN
        UPDATE ordelo_wa_profile_check SET failures = failures + 1 WHERE id = target.id;
        RETURN jsonb_build_object('result', 'wrong_code', 'attempts_left', greatest(0, 4 - target.failures));
    END IF;
    UPDATE ordelo_wa_profile_check SET verified_at = now() WHERE id = target.id;
    SELECT * INTO m FROM web_session_meta WHERE thread_id = p_thread_id;
    -- First verified use provisions the profile. A DELIVERY checkout's town/postcode become the last confirmed pair; a
    -- collection checkout only provisions or touches the row, so it never overwrites (or NULLs) the last delivery pair.
    v_delivery := m.mode = 'delivery';
    INSERT INTO ordelo_wa_profile(destination, town_slug, postcode)
        VALUES (target.destination, CASE WHEN v_delivery THEN m.town_slug END, CASE WHEN v_delivery THEN m.postcode END)
    ON CONFLICT (destination) DO UPDATE SET
        town_slug = CASE WHEN v_delivery THEN EXCLUDED.town_slug ELSE ordelo_wa_profile.town_slug END,
        postcode = CASE WHEN v_delivery THEN EXCLUDED.postcode ELSE ordelo_wa_profile.postcode END,
        last_used_at = now();
    RETURN ordelo_wa_profile_read(p_thread_id, p_cust_id) || jsonb_build_object('result', 'verified');
END;
$$;

DROP FUNCTION IF EXISTS public.ordelo_wa_profile_remember(text, text, integer);

DROP FUNCTION IF EXISTS public.ordelo_wa_profile_forget(text, text, integer);

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_remember(p_thread_id text, p_cust_id text, p_expected_version integer, p_contact jsonb DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    draft jsonb;
    saved jsonb;
    next_version integer;
    v_delivery boolean;
    v_contact jsonb := nullif(p_contact, 'null'::jsonb);
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    IF v_contact IS NOT NULL THEN
        IF jsonb_typeof(v_contact) <> 'object'
           OR jsonb_typeof(v_contact->'name') IS DISTINCT FROM 'string'
           OR jsonb_typeof(v_contact->'phone') IS DISTINCT FROM 'string'
           OR char_length(btrim(v_contact->>'name')) NOT BETWEEN 1 AND 60
           OR v_contact->>'phone' !~ '^[1-9][0-9]{6,14}$'
        THEN RETURN jsonb_build_object('result', 'invalid_contact'); END IF;
        v_contact := jsonb_build_object('name', btrim(v_contact->>'name'), 'phone', v_contact->>'phone');
    END IF;
    SELECT address, mode = 'delivery' INTO draft, v_delivery FROM web_session_meta WHERE thread_id = p_thread_id;
    IF v_delivery THEN
        IF draft IS NULL OR coalesce(draft->>'street', '') = '' OR coalesce(draft->>'postcode', '') = '' THEN
            RETURN jsonb_build_object('result', 'no_address');
        END IF;
        SELECT jsonb_strip_nulls(jsonb_build_object('flat', draft->'flat', 'building', draft->'building',
            'house_number', draft->'house_number', 'street', draft->'street', 'town', draft->'town',
            'postcode', draft->'postcode')) INTO saved;
    ELSIF v_contact IS NULL THEN
        RETURN jsonb_build_object('result', 'no_contact');
    END IF;
    -- A link-proven chat may have no profile yet (only check_verify provisions one): create it at version 1, the
    -- version the storefront assumes when read returned none. A collection checkout provisions no town/postcode.
    INSERT INTO ordelo_wa_profile(destination, town_slug, postcode)
        SELECT chat, CASE WHEN v_delivery THEN m.town_slug END, CASE WHEN v_delivery THEN m.postcode END
        FROM web_session_meta m WHERE m.thread_id = p_thread_id
    ON CONFLICT (destination) DO NOTHING;
    UPDATE ordelo_wa_profile SET address = CASE WHEN v_delivery THEN saved ELSE address END,
        contact = coalesce(v_contact, contact), version = version + 1, last_used_at = now()
        WHERE destination = chat AND version = p_expected_version
        RETURNING version INTO next_version;
    IF next_version IS NULL THEN
        RETURN jsonb_build_object('result', 'stale',
            'version', (SELECT version FROM ordelo_wa_profile WHERE destination = chat));
    END IF;
    RETURN jsonb_build_object('result', 'saved', 'version', next_version);
END;
$$;

CREATE OR REPLACE FUNCTION public.ordelo_wa_profile_forget(p_thread_id text, p_cust_id text, p_expected_version integer, p_scope text DEFAULT 'address')
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    chat text := ordelo_wa_profile_session(p_thread_id, p_cust_id);
    next_version integer;
BEGIN
    IF chat IS NULL THEN RETURN jsonb_build_object('result', 'not_verified'); END IF;
    IF p_scope IS NULL OR p_scope NOT IN ('address', 'contact', 'all') THEN RETURN jsonb_build_object('result', 'invalid_scope'); END IF;
    UPDATE ordelo_wa_profile SET
        address = CASE WHEN p_scope IN ('address', 'all') THEN NULL ELSE address END,
        contact = CASE WHEN p_scope IN ('contact', 'all') THEN NULL ELSE contact END,
        version = version + 1, last_used_at = now()
        WHERE destination = chat AND version = p_expected_version
        RETURNING version INTO next_version;
    IF next_version IS NULL THEN
        RETURN jsonb_build_object('result', 'stale',
            'version', (SELECT version FROM ordelo_wa_profile WHERE destination = chat));
    END IF;
    RETURN jsonb_build_object('result', 'forgotten', 'version', next_version);
END;
$$;

REVOKE ALL ON FUNCTION public.ordelo_wa_profile_remember(text, text, integer, jsonb), public.ordelo_wa_profile_forget(text, text, integer, text)
    FROM PUBLIC, anon, authenticated, service_role;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_profile_remember(text, text, integer, jsonb), public.ordelo_wa_profile_forget(text, text, integer, text)
    TO service_role;
