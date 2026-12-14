-- =============================================================================================
-- ordelo_datamodels/rider_location/wa_location.sql
-- On-demand rider location from WhatsApp or Telegram: requests, observations and their correlation.
-- =============================================================================================
-- LIVE CHECK    R5 wa_location_observation_source_check allows 'telegram_current' (verified live on 2026-10-22);
--               other objects were last compared with live on 2026-10-16. The 'ordelo_wa' requester and wa_location_demand are
--               new on 2026-12-14 (plans/ordelo-wa-rider-location), applied to live with that change.
-- OBJECTS       table  wa_location_observation
--                   One rider location received on demand (rider GPS share, or the restaurant location inferred at confirmation).
--               table  wa_location_request
--                   One requester waiting for (or already sent) the rider's location for an order.
--               fn     wa_location_demand(p_requested_by text, p_requester_id text, p_order_number text, p_idempotency_key text, p_callback_url text) -> jsonb
--                   The one rider-location decision. result: not_found | forbidden | conflict | replay | pin | waiting
--                   | limit_reached | prompt
-- REQUIRES      dispatch/delivery_dispatch.sql
--               delivery/delivery_summary.sql
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  wa_location_demand inserts and updates wa_location_request rows (no HTTP; the caller sends the prompt).
-- HOW IT FITS   ordelo/wa_location.py (WaLocation) owns both tables:
--                   a customer or restaurant admin asks where the rider is -> wa_location_request (pending; coalesced with an open
--                   request for the same order/rider) -> one channel-appropriate 'share your location' prompt to the rider
--                   -> the rider shares current location (WhatsApp: watomation/on_wa_location_handler.py; Telegram, R5:
--                      channels/telegram/rider/location.py) -> wa_location_observation
--                   -> every pending request for that order is fulfilled and routed to its callback_url (delivered).
--                 /wa-location-hooks routes (watomation/routers/wa_location_hooks.py) open requests; see docs/location_overview.md.
--               Every ask goes through wa_location_demand (lock, requester and inflight checks, 5-minute reuse, 5-minute
--                 cooldown, and for the Ordelo WhatsApp chat ('ordelo_wa') at most 2 sent prompts per dispatch). The chat's
--                 rows are routed back through rider_location/ordelo_wa_rider_location.sql, not callback_url.
-- LIFECYCLE     wa_location_observation.source: whatsapp_current (WhatsApp "Share current location"), telegram_current (the rider
--                 bot's "Share current location" button, R5; wa_inbound_message_id holds 'tg:<chat>:<message>'), restaurant_confirmation
--                 (inferred at pickup). The callback to requesters keeps its two-value wire vocabulary: telegram_current is sent
--                 as 'whatsapp_current' ("rider's current GPS"; ordelo_datamodels/wa_location_pymodels.wire_source) until
--                 restaurant-agents accepts the new value.
--               wa_location_request.location_requested_by: customer | restaurant_admin (the open route) | ordelo_wa (the chat,
--                 requester_id = the chat phone, callback_url NULL).
--               wa_location_request.status: pending -> fulfilled -> delivered ; pending -> expired | failed
--               (wa_location_request_fulfilment_ck keeps observation_id / wa_location_res_time consistent with the status).
-- CALLED BY     wa_location_observation:
--                 python    ordelo/wa_location.py: WaLocation.observe_restaurant_confirmation(), WaLocation.receive_current_location(), WaLocation.request(), WaLocation.route_fulfilled_request()
--               wa_location_request:
--                 python    ordelo/wa_location.py: WaLocation._expire(), WaLocation._expire_pending_for_context(), WaLocation._fulfil(), WaLocation._mark_delivered(), WaLocation._mark_prompt_failed(), WaLocation._prompt_message_id(), WaLocation._request_status(), WaLocation._save_prompt_message_id(), +5 more
--               wa_location_demand:
--                 python    ordelo/wa_location.py: WaLocation.request()
--                 sql       rider_location/ordelo_wa_rider_location.sql: ordelo_wa_rider_location_request()
-- PYTHON MODEL  none
-- SECURITY      wa_location_observation: RLS ON; service role only (anon/authenticated revoked)
--               wa_location_request: RLS ON; service role only (anon/authenticated revoked)
-- TESTS         tests/sql/test_wa_location_demand_sql.py
--               tests/watomation/routers/test_wa_location_hooks.py
--               tests/sql/test_rider_telegram_r5_r6_migration_sql.py
--               tests/ordelo/test_wa_location.py
--               tests/channels/telegram/test_rider_location.py
-- GOTCHAS       wa_location_request_callback_url_length_ck is NOT VALID: older rows were never checked.
--               wa_location_demand is not SECURITY DEFINER and is revoked from PUBLIC, anon, authenticated: only the owner
--                 (the OrdeloAgent pool) and SECURITY DEFINER callers run it.
--               The trigger expire_wa_location_requests_on_inflight_delete in migrations/create_wa_location_tables.sql was never created live.
-- SEE ALSO      dispatch/delivery_inflight.sql
--               docs/location_overview.md
--               migrations/create_wa_location_tables.sql (history)
--               rider_location/ordelo_wa_rider_location.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table wa_location_observation
--   One rider location received on demand (rider GPS share, or the restaurant location inferred at confirmation).
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.wa_location_observation (
    observation_id uuid NOT NULL DEFAULT gen_random_uuid (),
    order_number character varying(100) NOT NULL,
    dispatch_id integer NOT NULL,
    rider_id character varying(12) NOT NULL,
    latitude double precision NOT NULL,
    longitude double precision NOT NULL,
    source character varying(40) NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    wa_inbound_message_id character varying(255),
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT wa_location_observation_pkey PRIMARY KEY (observation_id),
    CONSTRAINT wa_location_observation_latitude_check CHECK (((latitude >= ('-90'::integer)::double precision) AND (latitude <= (90)::double precision))),
    CONSTRAINT wa_location_observation_longitude_check CHECK (((longitude >= ('-180'::integer)::double precision) AND (longitude <= (180)::double precision))),
    CONSTRAINT wa_location_observation_source_check CHECK (((source)::text = ANY ((ARRAY['whatsapp_current'::character varying, 'telegram_current'::character varying, 'restaurant_confirmation'::character varying])::text[]))),
    CONSTRAINT wa_location_observation_dispatch_id_fkey FOREIGN KEY (dispatch_id) REFERENCES delivery_dispatch (dispatch_id) ON DELETE CASCADE,
    CONSTRAINT wa_location_observation_order_number_fkey FOREIGN KEY (order_number) REFERENCES delivery_summary (order_number) ON DELETE CASCADE
);

-- R5 (D50): the CHECK above for an existing table (CREATE TABLE IF NOT EXISTS does not change it).
ALTER TABLE public.wa_location_observation
    DROP CONSTRAINT IF EXISTS wa_location_observation_source_check;

ALTER TABLE public.wa_location_observation
    ADD CONSTRAINT wa_location_observation_source_check CHECK (((source)::text = ANY ((ARRAY['whatsapp_current'::character varying, 'telegram_current'::character varying, 'restaurant_confirmation'::character varying])::text[])));

CREATE UNIQUE INDEX IF NOT EXISTS wa_location_observation_inbound_message_uidx ON public.wa_location_observation USING btree (wa_inbound_message_id)
WHERE (wa_inbound_message_id IS NOT NULL);

CREATE INDEX IF NOT EXISTS wa_location_observation_order_observed_idx ON public.wa_location_observation USING btree (order_number, observed_at DESC);

CREATE INDEX IF NOT EXISTS wa_location_observation_rider_observed_idx ON public.wa_location_observation USING btree (rider_id, observed_at DESC);

ALTER TABLE public.wa_location_observation ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.wa_location_observation FROM anon, authenticated;

COMMENT ON TABLE public.wa_location_observation IS 'Point-in-time rider locations used by the on-demand WhatsApp WaLocation flow.';

COMMENT ON COLUMN public.wa_location_observation.source IS 'whatsapp_current / telegram_current are rider GPS; restaurant_confirmation is inferred and must be labelled last known at restaurant.';

-- ---------------------------------------------------------------------------------------------
-- table wa_location_request
--   One requester waiting for (or already sent) the rider's location for an order.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.wa_location_request (
    request_id uuid NOT NULL DEFAULT gen_random_uuid (),
    idempotency_key character varying(255),
    order_number character varying(100) NOT NULL,
    dispatch_id integer NOT NULL,
    rider_id character varying(12) NOT NULL,
    location_requested_by character varying(30) NOT NULL,
    requester_id character varying(50) NOT NULL,
    status character varying(20) NOT NULL DEFAULT 'pending' ::character varying,
    wa_location_req_time timestamp with time zone NOT NULL DEFAULT now(),
    wa_location_prompt_time timestamp with time zone,
    wa_location_res_time timestamp with time zone,
    wa_request_message_id character varying(255),
    observation_id uuid,
    route_attempt_count integer NOT NULL DEFAULT 0,
    last_route_attempt_time timestamp with time zone,
    route_error text,
    routed_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    updated_at timestamp with time zone NOT NULL DEFAULT now(),
    callback_url text,
    CONSTRAINT wa_location_request_pkey PRIMARY KEY (request_id),
    CONSTRAINT wa_location_request_delivery_ck CHECK (((((status)::text = 'delivered'::text) AND (routed_at IS NOT NULL)) OR ((status)::text <> 'delivered'::text))),
    CONSTRAINT wa_location_request_fulfilment_ck CHECK (((((status)::text = ANY ((ARRAY['fulfilled'::character varying, 'delivered'::character varying])::text[])) AND (observation_id IS NOT NULL) AND (wa_location_res_time IS NOT NULL)) OR (((status)::text = ANY ((ARRAY['pending'::character varying, 'failed'::character varying])::text[])) AND (observation_id IS NULL) AND (wa_location_res_time IS NULL)) OR (((status)::text = 'expired'::text) AND (((observation_id IS NULL) AND (wa_location_res_time IS NULL)) OR ((observation_id IS NOT NULL) AND (wa_location_res_time IS NOT NULL)))))),
    CONSTRAINT wa_location_request_location_requested_by_check CHECK (((location_requested_by)::text = ANY ((ARRAY['customer'::character varying, 'restaurant_admin'::character varying])::text[]))),
    CONSTRAINT wa_location_request_route_attempt_count_check CHECK ((route_attempt_count >= 0)),
    CONSTRAINT wa_location_request_status_check CHECK (((status)::text = ANY ((ARRAY['pending'::character varying, 'fulfilled'::character varying, 'delivered'::character varying, 'expired'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT wa_location_request_dispatch_id_fkey FOREIGN KEY (dispatch_id) REFERENCES delivery_dispatch (dispatch_id) ON DELETE CASCADE,
    CONSTRAINT wa_location_request_observation_id_fkey FOREIGN KEY (observation_id) REFERENCES wa_location_observation (observation_id) ON DELETE RESTRICT,
    CONSTRAINT wa_location_request_order_number_fkey FOREIGN KEY (order_number) REFERENCES delivery_summary (order_number) ON DELETE CASCADE
);

ALTER TABLE public.wa_location_request
    DROP CONSTRAINT IF EXISTS wa_location_request_callback_url_length_ck;

ALTER TABLE public.wa_location_request
    ADD CONSTRAINT wa_location_request_callback_url_length_ck CHECK (((callback_url IS NULL) OR (length(callback_url) <= 2048))) NOT VALID;

CREATE UNIQUE INDEX IF NOT EXISTS wa_location_request_idempotency_uidx ON public.wa_location_request USING btree (idempotency_key)
WHERE (idempotency_key IS NOT NULL);

CREATE INDEX IF NOT EXISTS wa_location_request_pending_order_idx ON public.wa_location_request USING btree (order_number, rider_id, wa_location_req_time)
WHERE ((status)::text = 'pending'::text);

CREATE INDEX IF NOT EXISTS wa_location_request_recent_prompt_idx ON public.wa_location_request USING btree (order_number, rider_id, wa_location_prompt_time DESC)
WHERE (((status)::text = 'pending'::text) AND (wa_location_prompt_time IS NOT NULL));

CREATE INDEX IF NOT EXISTS wa_location_request_unrouted_idx ON public.wa_location_request USING btree (status, last_route_attempt_time)
WHERE ((status)::text = 'fulfilled'::text);

ALTER TABLE public.wa_location_request ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.wa_location_request FROM anon, authenticated;

COMMENT ON TABLE public.wa_location_request IS 'One authorized requester/subscriber waiting for or delivered a WaLocation observation.';

COMMENT ON COLUMN public.wa_location_request.wa_location_req_time IS 'Time this caller requested the location.';

COMMENT ON COLUMN public.wa_location_request.wa_location_prompt_time IS 'Time an actual WhatsApp location prompt was sent; NULL for coalesced requests.';

COMMENT ON COLUMN public.wa_location_request.wa_location_res_time IS 'Time this request was paired with an observation.';

-- Rider location in the Ordelo WhatsApp chat (plans/ordelo-wa-rider-location, 14 Dec 2026): the chat is a third requester.
-- The CHECK above for an existing table (CREATE TABLE IF NOT EXISTS does not change it).
ALTER TABLE public.wa_location_request
    DROP CONSTRAINT IF EXISTS wa_location_request_location_requested_by_check;

ALTER TABLE public.wa_location_request
    ADD CONSTRAINT wa_location_request_location_requested_by_check CHECK (((location_requested_by)::text = ANY ((ARRAY['customer'::character varying, 'restaurant_admin'::character varying, 'ordelo_wa'::character varying])::text[])));

-- ---------------------------------------------------------------------------------------------
-- function wa_location_demand(p_requested_by, p_requester_id, p_order_number, p_idempotency_key, p_callback_url) -> jsonb
--   The one decision for every rider-location ask (the anti-spam rules live here only). Called by
--   ordelo/wa_location.py WaLocation.request (customer, restaurant_admin; over the psycopg pool) and by
--   ordelo_wa_rider_location_request (ordelo_wa, rider_location/ordelo_wa_rider_location.sql).
--   Order of checks (the same as WaLocation.request before 14 Dec 2026):
--     pg_advisory_xact_lock(hashtextextended(order, 0)) -> delivery context (summary + detail + dispatch)
--     -> requester check -> exact delivery_inflight row -> dispatch status -> idempotent replay -> INSERT
--     -> fresh observation (any source, observed in the last 5 minutes) -> pending prompt in the last 5 minutes (coalesce)
--     -> ordelo_wa only: 2 or more prompts actually sent on this dispatch (wa_request_message_id set, any requester)
--     -> otherwise the row gets wa_location_prompt_time = now() and the caller sends the prompt.
--   result  not_found      no delivery_summary/delivery_detail/delivery_dispatch row (active_dispatch_not_found)
--           forbidden      {code: customer_order_mismatch | restaurant_admin_not_authorized | unsupported_requester}
--           conflict       {code: delivery_not_inflight | food_not_picked_up | delivery_not_active}
--           replay         {request_id, status} the row of an earlier call with the same idempotency key
--           pin            {request_id, observation_id, source, observed_at}; the new row is 'fulfilled'
--           waiting        {request_id}; pending, coalesced with the open prompt
--           limit_reached  {request_id, observation_id?, source?, observed_at?}; ordelo_wa only. With the latest observation of
--                          the dispatch (any age) the row is 'fulfilled' with it; without one it is 'expired' (limit_reached).
--           prompt         {request_id, dispatch_id, rider_id}; pending with wa_location_prompt_time set
--   customer: requester_id = delivery_summary.customer_id, dispatch 'pickedup'. restaurant_admin: requester_id in
--   restaurant_master.admins, dispatch 'assigned' or 'pickedup'. ordelo_wa: the caller has checked the chat's
--   subscription; dispatch 'pickedup'. Writes wa_location_request only.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.wa_location_demand (p_requested_by text, p_requester_id text, p_order_number text, p_idempotency_key text, p_callback_url text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
DECLARE
    c_fresh CONSTANT interval := interval '5 minutes';
    c_cooldown CONSTANT interval := interval '5 minutes';
    c_prompt_cap CONSTANT integer := 2;
    v_customer text;
    v_dispatch integer;
    v_rider text;
    v_status text;
    v_admins text[];
    v_existing record;
    v_request uuid;
    v_obs record;
BEGIN
    PERFORM
        pg_advisory_xact_lock(hashtextextended (p_order_number, 0));
    SELECT
        summary.customer_id,
        detail.dispatch_id,
        dispatch.rider_id,
        dispatch.status,
        coalesce(restaurant.admins, ARRAY[]::text[]) INTO v_customer,
        v_dispatch,
        v_rider,
        v_status,
        v_admins
    FROM
        delivery_summary summary
        JOIN delivery_detail detail ON detail.order_number = summary.order_number
        JOIN delivery_dispatch dispatch ON dispatch.dispatch_id = detail.dispatch_id
        LEFT JOIN restaurant_master restaurant ON restaurant.rest_ref = summary.rest_ref
    WHERE
        summary.order_number = p_order_number
    ORDER BY
        EXISTS (
            SELECT
                1
            FROM
                delivery_inflight i
            WHERE
                i.dispatch_id = dispatch.dispatch_id) DESC,
        dispatch.dispatch_id DESC
    LIMIT 1;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF p_requested_by = 'customer' THEN
        IF p_requester_id IS DISTINCT FROM v_customer THEN
            RETURN jsonb_build_object('result', 'forbidden', 'code', 'customer_order_mismatch');
        END IF;
    ELSIF p_requested_by = 'restaurant_admin' THEN
        IF p_requester_id IS NULL OR NOT (p_requester_id = ANY (v_admins)) THEN
            RETURN jsonb_build_object('result', 'forbidden', 'code', 'restaurant_admin_not_authorized');
        END IF;
    ELSIF p_requested_by IS DISTINCT FROM 'ordelo_wa' THEN
        RETURN jsonb_build_object('result', 'forbidden', 'code', 'unsupported_requester');
    END IF;
    PERFORM
        1
    FROM
        delivery_inflight
    WHERE
        order_number = p_order_number
        AND dispatch_id = v_dispatch
        AND rider_id = v_rider
    FOR KEY SHARE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'conflict', 'code', 'delivery_not_inflight');
    END IF;
    IF p_requested_by IN ('customer', 'ordelo_wa') AND v_status IS DISTINCT FROM 'pickedup' THEN
        RETURN jsonb_build_object('result', 'conflict', 'code', 'food_not_picked_up');
    END IF;
    IF p_requested_by = 'restaurant_admin' AND v_status NOT IN ('assigned', 'pickedup') THEN
        RETURN jsonb_build_object('result', 'conflict', 'code', 'delivery_not_active');
    END IF;
    IF p_idempotency_key IS NOT NULL THEN
        SELECT
            r.request_id,
            r.status INTO v_existing
        FROM
            wa_location_request r
        WHERE
            r.idempotency_key = p_idempotency_key;
        IF FOUND THEN
            RETURN jsonb_build_object('result', 'replay', 'request_id', v_existing.request_id, 'status', v_existing.status);
        END IF;
    END IF;
    INSERT INTO wa_location_request (idempotency_key, order_number, dispatch_id, rider_id, location_requested_by, requester_id, callback_url)
        VALUES (p_idempotency_key, p_order_number, v_dispatch, v_rider, p_requested_by, p_requester_id, p_callback_url)
    RETURNING
        request_id INTO v_request;
    SELECT
        o.observation_id,
        o.source,
        o.observed_at INTO v_obs
    FROM
        wa_location_observation o
    WHERE
        o.order_number = p_order_number
        AND o.dispatch_id = v_dispatch
        AND o.rider_id = v_rider
        AND o.observed_at >= now() - c_fresh
    ORDER BY
        o.observed_at DESC
    LIMIT 1;
    IF FOUND THEN
        UPDATE
            wa_location_request
        SET
            status = 'fulfilled',
            observation_id = v_obs.observation_id,
            wa_location_res_time = now(),
            updated_at = now()
        WHERE
            request_id = v_request;
        RETURN jsonb_build_object('result', 'pin', 'request_id', v_request, 'observation_id', v_obs.observation_id, 'source', v_obs.source, 'observed_at', v_obs.observed_at);
    END IF;
    IF EXISTS (
        SELECT
            1
        FROM
            wa_location_request r
        WHERE
            r.order_number = p_order_number
            AND r.dispatch_id = v_dispatch
            AND r.rider_id = v_rider
            AND r.status = 'pending'
            AND r.wa_location_prompt_time >= now() - c_cooldown) THEN
        RETURN jsonb_build_object('result', 'waiting', 'request_id', v_request);
    END IF;
    IF p_requested_by = 'ordelo_wa' AND (
        SELECT
            count(*)
        FROM
            wa_location_request r
        WHERE
            r.dispatch_id = v_dispatch
            AND r.order_number = p_order_number
            AND r.wa_request_message_id IS NOT NULL) >= c_prompt_cap THEN
        SELECT
            o.observation_id,
            o.source,
            o.observed_at INTO v_obs
        FROM
            wa_location_observation o
        WHERE
            o.order_number = p_order_number
            AND o.dispatch_id = v_dispatch
            AND o.rider_id = v_rider
        ORDER BY
            o.observed_at DESC
        LIMIT 1;
        IF FOUND THEN
            UPDATE
                wa_location_request
            SET
                status = 'fulfilled',
                observation_id = v_obs.observation_id,
                wa_location_res_time = now(),
                updated_at = now()
            WHERE
                request_id = v_request;
            RETURN jsonb_build_object('result', 'limit_reached', 'request_id', v_request, 'observation_id', v_obs.observation_id, 'source', v_obs.source, 'observed_at', v_obs.observed_at);
        END IF;
        UPDATE
            wa_location_request
        SET
            status = 'expired',
            route_error = 'limit_reached',
            updated_at = now()
        WHERE
            request_id = v_request;
        RETURN jsonb_build_object('result', 'limit_reached', 'request_id', v_request);
    END IF;
    UPDATE
        wa_location_request
    SET
        wa_location_prompt_time = now(),
        updated_at = now()
    WHERE
        request_id = v_request;
    RETURN jsonb_build_object('result', 'prompt', 'request_id', v_request, 'dispatch_id', v_dispatch, 'rider_id', v_rider);
END;
$$;

REVOKE ALL ON FUNCTION public.wa_location_demand (text, text, text, text, text) FROM PUBLIC, anon, authenticated;

COMMENT ON FUNCTION public.wa_location_demand (text, text, text, text, text) IS 'The one rider-location decision (lock, checks, 5-minute reuse and cooldown, ordelo_wa prompt cap). result: not_found | forbidden | conflict | replay | pin | waiting | limit_reached | prompt.';
