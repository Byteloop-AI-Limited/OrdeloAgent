-- =============================================================================================
-- ordelo_datamodels/rider_location/ordelo_wa_rider_location.sql
-- Rider location in the Ordelo WhatsApp chat: the chat's request, the rider prompt ticket and the pin ticket.
-- =============================================================================================
-- LIVE CHECK    New 2026-12-14 (docs/ordelo-wa-operations.md section 14). Applied to live with this change.
-- OBJECTS       fn     ordelo_wa_rider_location_request(p_sender text, p_order_number text, p_message_id text) -> jsonb
--                          result: pin | limit_reached | prompt | waiting | replay | not_picked_up | not_inflight
--                                  | no_access | not_delivery | invalid
--               fn     ordelo_wa_rider_location_prompt_claim(p_ticket uuid) -> jsonb
--                          result: claimed | expired | missing. One-time (OrdeloAgent sends the rider prompt).
--               fn     ordelo_wa_rider_location_claim(p_ticket uuid) -> jsonb
--                          result: claimed | expired | missing. One-time (the chat sends the pin).
--               fn     ordelo_wa_rider_location_finish(p_ticket uuid, p_sent boolean) -> jsonb
--                          result: delivered | send_failed | missing
--               fn     ordelo_wa_rider_location_unclaimed() -> TABLE(request_id uuid)
--                          fulfilled, unclaimed chat tickets of the last 10 minutes (at most 50), for the minute sweep.
-- REQUIRES      rider_location/wa_location.sql (wa_location_request, wa_location_observation, wa_location_demand),
--               notifications/ordelo_wa_progress.sql (ordelo_wa_subscription), agent_threads/ordelo_wa_threads.sql
--               (ordelo_wa_thread_for_destination), core/ordelo_config.sql, food_order, delivery_dispatch, delivery_inflight
--               (all read by plpgsql, resolved at run time), extension pg_net (net.http_post).
-- HOW TO RUN    Supabase SQL editor, whole file, after wa_location.sql. Idempotent (CREATE OR REPLACE). No BEGIN/COMMIT.
--               Apply before the peer code and the OrdeloAgent route that call it.
-- SIDE EFFECTS  request writes one wa_location_request row (location_requested_by 'ordelo_wa', requester_id = the chat
--               phone, callback_url NULL) through wa_location_demand and, on 'prompt' only, queues one pg_net POST to
--               {ORDELO_APP_URL}/customer-support/rider-location (header X-Ordelo-Location: <request_id>, body '{}'); pg_net
--               sends it after commit. The claims and finish update that row's status and route columns. No table, column
--               or cron job of its own.
-- HOW IT FITS   Chat tool share_rider_location -> ordelo_wa_rider_location_request -> wa_location_demand (the shared rules:
--                 5-minute reuse, 5-minute cooldown, at most 2 sent prompts per dispatch for the chat).
--               'prompt': POST -> OrdeloAgent /customer-support/rider-location (204) -> background
--                 ordelo_wa_rider_location_prompt_claim -> WaLocation.prompt_rider (rider agent, request_rider_current_location).
--               The rider shares -> WaLocation.receive_current_location fulfils every pending row -> route_fulfilled_request:
--                 an 'ordelo_wa' row POSTs {ORDELO_WA_APP_URL}/rider-location-wake (X-Ordelo-Location: <request_id>) ->
--                 chat ordelo_wa_rider_location_claim -> WhatsApp location pin -> ordelo_wa_rider_location_finish.
--               'pin' / 'limit_reached' with an observation: the chat tool claims, sends and finishes in the same turn.
--               The minute sweep (customer_outbox_sweep) re-wakes ordelo_wa_rider_location_unclaimed() tickets.
--               The random request_id is the only authority (same as X-Ordelo-Instructions); there is no signing scheme.
-- LIFECYCLE     wa_location_request (ordelo_wa): pending -> fulfilled -> (claim: last_route_attempt_time set) -> delivered
--                 | fulfilled with route_error 'send_failed' (never claimed again) | expired. A queued prompt is claimed once
--                 by setting route_attempt_count 0 -> 1 while pending.
-- CALLED BY     ordelo_wa_rider_location_request, _claim, _finish: restaurant-agents peer (apps/ordelo_agg support_tools.py
--                 rider_location, progress.py rider_location), directly over RPC.
--               ordelo_wa_rider_location_prompt_claim, _unclaimed: utils_common/ordelo_wa/rider_location.py (OrdeloAgent),
--                 from watomation/routers/customer_support_hooks.py and watomation/routers/sweep_hooks.py.
-- PYTHON MODEL  utils_common/ordelo_wa/rider_location.py (prompt_claim, unclaimed wrappers); ordelo/wa_location.py (WaLocation).
-- SECURITY      Functions are SECURITY DEFINER with a pinned search_path, revoked from PUBLIC, anon, authenticated;
--               EXECUTE to service_role. The POST carries no phone, order or location.
-- TESTS         tests/sql/test_ordelo_wa_rider_location_sql.py, tests/sql/test_wa_location_demand_sql.py
-- GOTCHAS       The open /wa-request-location route cannot ask as 'ordelo_wa' (its Pydantic Literal allows customer and
--                 restaurant_admin only); only this service-role RPC can.
--               A prompt that fails after 'prompt' is answered is marked failed by WaLocation (no message id, prompt time
--                 cleared): it frees the cooldown and does not count toward the cap; the customer is not told.
--               A lost pg_net POST for a prompt leaves the row pending with its prompt time: later asks coalesce for 5 minutes.
--               An ambiguous pin send is never repeated (finish false -> route_error 'send_failed').
--               The claim rechecks the chat's subscription, the exact inflight row and 'pickedup'; otherwise 'expired'.
-- SEE ALSO      ordering/rider_instruction_update.sql (the same ticket and POST pattern), docs/location_overview.md,
--               docs/ordelo-wa-operations.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_rider_location_request(p_sender text, p_order_number text, p_message_id text) -> jsonb
--   result  invalid        empty sender or order
--           no_access      no active subscription of this chat to the order (or no food_order row)
--           not_delivery   a collection order
--           not_picked_up  no rider yet, or the food is not picked up (no row is written)
--           not_inflight   the delivery is over (no row is written)
--           replay         the same message asked already (idempotency 'ordelo_wa:<order>:<message_id>'); {status}
--           waiting        coalesced with a prompt sent in the last 5 minutes
--           prompt         a rider prompt is queued (POST /customer-support/rider-location)
--           pin            {ticket, source, observed_at}: a fresh observation (<= 5 minutes); claim it to send
--           limit_reached  {ticket?, source?, observed_at?}: the rider was asked twice on this dispatch; the latest
--                          observation (any age) when there is one
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_rider_location_request (p_sender text, p_order_number text, p_message_id text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_sender text := nullif(btrim(p_sender), '');
    v_order text := nullif(btrim(p_order_number), '');
    v_message text := nullif(btrim(p_message_id), '');
    v_action text;
    v_decision jsonb;
    v_result text;
    v_base text;
BEGIN
    IF v_sender IS NULL OR v_order IS NULL THEN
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
    SELECT
        f.action INTO v_action
    FROM
        public.food_order f
    WHERE
        f.order_number = v_order;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'no_access');
    END IF;
    IF v_action IS DISTINCT FROM 'delivery' THEN
        RETURN jsonb_build_object('result', 'not_delivery');
    END IF;
    v_decision := public.wa_location_demand ('ordelo_wa', v_sender, v_order, CASE WHEN v_message IS NULL THEN
            NULL
        ELSE
            'ordelo_wa:' || v_order || ':' || v_message
        END, NULL);
    v_result := v_decision ->> 'result';
    IF v_result = 'not_found' OR (v_result = 'conflict' AND v_decision ->> 'code' = 'food_not_picked_up') THEN
        RETURN jsonb_build_object('result', 'not_picked_up');
    END IF;
    IF v_result = 'conflict' THEN
        RETURN jsonb_build_object('result', 'not_inflight');
    END IF;
    IF v_result = 'replay' THEN
        IF v_decision ->> 'status' = 'pending' THEN
            RETURN jsonb_build_object('result', 'waiting');
        END IF;
        RETURN jsonb_build_object('result', 'replay', 'status', v_decision ->> 'status');
    END IF;
    IF v_result = 'waiting' THEN
        RETURN jsonb_build_object('result', 'waiting');
    END IF;
    IF v_result IN ('pin', 'limit_reached') THEN
        IF v_decision ? 'observation_id' THEN
            RETURN jsonb_build_object('result', v_result, 'ticket', v_decision -> 'request_id', 'source', v_decision -> 'source', 'observed_at', v_decision -> 'observed_at');
        END IF;
        RETURN jsonb_build_object('result', v_result);
    END IF;
    IF v_result = 'prompt' THEN
        SELECT
            rtrim(btrim(c.config_value), '/') INTO v_base
        FROM
            public.ordelo_config c
        WHERE
            c.config_key = 'ORDELO_APP_URL';
        v_base := coalesce(nullif(v_base, ''), 'https://agent.ordelo.app');
        BEGIN
            PERFORM
                net.http_post (url := v_base || '/customer-support/rider-location', body := '{}'::jsonb, headers := jsonb_build_object('Content-Type', 'application/json', 'X-Ordelo-Location', v_decision ->> 'request_id'));
        EXCEPTION
            WHEN OTHERS THEN
                -- keep the row: its prompt time coalesces asks for 5 minutes, then the next ask prompts again
                RAISE WARNING 'ordelo_wa_rider_location_request: post failed for order %: %', v_order, SQLERRM;
        END;
        RETURN jsonb_build_object('result', 'prompt');
    END IF;
    -- forbidden cannot happen for 'ordelo_wa'; answer like an unknown order rather than raise
    RETURN jsonb_build_object('result', 'no_access');
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_rider_location_request (text, text, text) IS 'The chat asks for the rider location of a subscribed delivery order. result: pin | limit_reached | prompt | waiting | replay | not_picked_up | not_inflight | no_access | not_delivery | invalid.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_rider_location_prompt_claim(p_ticket uuid) -> jsonb
--   Claim a queued chat prompt once (route_attempt_count 0 -> 1 while pending, before any message id).
--   result  claimed  {request_id, order_number, dispatch_id, rider_id}
--           expired  the exact inflight row or 'pickedup' is gone; the row is expired (delivery_not_inflight)
--           missing  unknown ticket, not a chat row, already claimed, already sent or no longer pending
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_rider_location_prompt_claim (p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_row record;
BEGIN
    UPDATE
        public.wa_location_request r
    SET
        route_attempt_count = 1,
        updated_at = now()
    WHERE
        r.request_id = p_ticket
        AND r.location_requested_by = 'ordelo_wa'
        AND r.status = 'pending'
        AND r.wa_request_message_id IS NULL
        AND r.wa_location_prompt_time IS NOT NULL
        AND r.route_attempt_count = 0
    RETURNING
        * INTO v_row;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;
    IF NOT EXISTS (
        SELECT
            1
        FROM
            public.delivery_inflight i
            JOIN public.delivery_dispatch d ON d.dispatch_id = i.dispatch_id
        WHERE
            i.order_number = v_row.order_number
            AND i.dispatch_id = v_row.dispatch_id
            AND i.rider_id = v_row.rider_id
            AND d.status = 'pickedup') THEN
        UPDATE
            public.wa_location_request
        SET
            status = 'expired',
            route_error = 'delivery_not_inflight',
            updated_at = now()
        WHERE
            request_id = p_ticket;
        RETURN jsonb_build_object('result', 'expired');
    END IF;
    RETURN jsonb_build_object('result', 'claimed', 'request_id', v_row.request_id, 'order_number', v_row.order_number, 'dispatch_id', v_row.dispatch_id, 'rider_id', v_row.rider_id);
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_rider_location_prompt_claim (uuid) IS 'Claim a queued chat rider-location prompt once. result: claimed | expired | missing.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_rider_location_claim(p_ticket uuid) -> jsonb
--   Claim a fulfilled chat ticket once (last_route_attempt_time NULL -> now()), recheck, and return the pin and the thread.
--   One share fulfils every pending chat row on the job (a prompt plus "already asked" rows), so the claim takes every
--   fulfilled, unclaimed chat row with the same observation and destination together: the chat gets one pin, and a sibling
--   ticket's later claim (its own wake or the sweep) is 'missing'. An advisory lock on the observation serialises them.
--   result  claimed  {ticket, destination, order_number, latitude, longitude, source, observed_at, chat_thread_id,
--                     thread_started}
--           expired  the subscription is stopped or expired, the exact inflight row or 'pickedup' is gone, or no chat thread
--                    can be resolved; the row is expired (route_error not_active | no_thread)
--           missing  unknown ticket, not a chat row, not fulfilled, or already claimed (also by a sibling's claim)
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_rider_location_claim (p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_key record;
    v_ids uuid[];
    v_row record;
    v_obs record;
    v_routing jsonb;
BEGIN
    SELECT
        r.observation_id,
        r.requester_id INTO v_key
    FROM
        public.wa_location_request r
    WHERE
        r.request_id = p_ticket
        AND r.location_requested_by = 'ordelo_wa'
        AND r.observation_id IS NOT NULL;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;
    PERFORM
        pg_advisory_xact_lock(hashtextextended('ordelo_wa_pin:' || v_key.observation_id::text, 0));
    WITH claimed AS (
        UPDATE
            public.wa_location_request r
        SET
            last_route_attempt_time = now(),
            route_attempt_count = r.route_attempt_count + 1,
            updated_at = now()
        WHERE
            r.location_requested_by = 'ordelo_wa'
            AND r.status = 'fulfilled'
            AND r.last_route_attempt_time IS NULL
            AND r.observation_id = v_key.observation_id
            AND r.requester_id = v_key.requester_id
        RETURNING
            r.request_id)
    SELECT
        array_agg(request_id) INTO v_ids
    FROM
        claimed;
    IF v_ids IS NULL OR NOT p_ticket = ANY (v_ids) THEN
        RETURN jsonb_build_object('result', 'missing');
    END IF;
    SELECT
        * INTO v_row
    FROM
        public.wa_location_request
    WHERE
        request_id = p_ticket;
    IF NOT EXISTS (
        SELECT
            1
        FROM
            public.ordelo_wa_subscription s
        WHERE
            s.destination = v_row.requester_id
            AND s.order_number = v_row.order_number
            AND s.stopped_at IS NULL
            AND s.expires_at > now())
        OR NOT EXISTS (
            SELECT
                1
            FROM
                public.delivery_inflight i
                JOIN public.delivery_dispatch d ON d.dispatch_id = i.dispatch_id
            WHERE
                i.order_number = v_row.order_number
                AND i.dispatch_id = v_row.dispatch_id
                AND i.rider_id = v_row.rider_id
                AND d.status = 'pickedup') THEN
        UPDATE
            public.wa_location_request
        SET
            status = 'expired',
            route_error = 'not_active',
            updated_at = now()
        WHERE
            request_id = ANY (v_ids);
        RETURN jsonb_build_object('result', 'expired');
    END IF;
    v_routing := public.ordelo_wa_thread_for_destination (v_row.requester_id);
    IF v_routing IS NULL THEN
        UPDATE
            public.wa_location_request
        SET
            status = 'expired',
            route_error = 'no_thread',
            updated_at = now()
        WHERE
            request_id = ANY (v_ids);
        RETURN jsonb_build_object('result', 'expired');
    END IF;
    SELECT
        * INTO v_obs
    FROM
        public.wa_location_observation o
    WHERE
        o.observation_id = v_row.observation_id;
    RETURN jsonb_build_object('result', 'claimed', 'ticket', v_row.request_id, 'destination', v_row.requester_id, 'order_number', v_row.order_number, 'latitude', v_obs.latitude, 'longitude', v_obs.longitude, 'source', v_obs.source, 'observed_at', v_obs.observed_at) || v_routing;
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_rider_location_claim (uuid) IS 'Claim a fulfilled chat rider-location ticket once and return the pin and the chat thread. result: claimed | expired | missing.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_rider_location_finish(p_ticket uuid, p_sent boolean) -> jsonb
--   After the send of a claimed ticket. sent -> 'delivered' (routed_at); not sent -> route_error 'send_failed' (the row stays
--   fulfilled and claimed, so it is never sent again). Applies to the ticket and the siblings its claim took (same
--   observation and destination, claimed, not finished).
--   result  delivered | send_failed | missing (unknown, not a chat row, not claimed, or already finished)
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_rider_location_finish (p_ticket uuid, p_sent boolean)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    IF coalesce(p_sent, FALSE) THEN
        UPDATE
            public.wa_location_request
        SET
            status = 'delivered',
            routed_at = now(),
            route_error = NULL,
            updated_at = now()
        WHERE (request_id = p_ticket
            OR (observation_id, requester_id) = (
                SELECT
                    t.observation_id, t.requester_id
                FROM
                    public.wa_location_request t
                WHERE
                    t.request_id = p_ticket
                    AND t.location_requested_by = 'ordelo_wa'))
        AND location_requested_by = 'ordelo_wa'
        AND status = 'fulfilled'
        AND last_route_attempt_time IS NOT NULL
        AND route_error IS NULL;
        IF FOUND THEN
            RETURN jsonb_build_object('result', 'delivered');
        END IF;
    ELSE
        UPDATE
            public.wa_location_request
        SET
            route_error = 'send_failed',
            updated_at = now()
        WHERE (request_id = p_ticket
            OR (observation_id, requester_id) = (
                SELECT
                    t.observation_id, t.requester_id
                FROM
                    public.wa_location_request t
                WHERE
                    t.request_id = p_ticket
                    AND t.location_requested_by = 'ordelo_wa'))
        AND location_requested_by = 'ordelo_wa'
        AND status = 'fulfilled'
        AND last_route_attempt_time IS NOT NULL
        AND route_error IS NULL;
        IF FOUND THEN
            RETURN jsonb_build_object('result', 'send_failed');
        END IF;
    END IF;
    RETURN jsonb_build_object('result', 'missing');
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_rider_location_finish (uuid, boolean) IS 'Record the send of a claimed chat rider-location ticket. result: delivered | send_failed | missing.';

-- ---------------------------------------------------------------------------------------------
-- function ordelo_wa_rider_location_unclaimed() -> TABLE(request_id uuid)
--   Fulfilled chat tickets nobody has claimed, fulfilled in the last 10 minutes, oldest first, at most 50.
--   The minute sweep re-POSTs each to the chat (a lost wake, or the chat was down); the claim stays one-time.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.ordelo_wa_rider_location_unclaimed ()
    RETURNS TABLE (
        request_id uuid)
    LANGUAGE plpgsql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    -- plpgsql (not sql) so the file can be created before wa_location.sql, like the other functions here
    RETURN QUERY
    SELECT
        r.request_id
    FROM
        public.wa_location_request r
    WHERE
        r.status = 'fulfilled'
        AND r.location_requested_by = 'ordelo_wa'
        AND r.last_route_attempt_time IS NULL
        AND r.wa_location_res_time > now() - interval '10 minutes'
    ORDER BY
        r.wa_location_res_time,
        r.request_id
    LIMIT 50;
END;
$$;

COMMENT ON FUNCTION public.ordelo_wa_rider_location_unclaimed () IS 'Fulfilled, unclaimed chat rider-location tickets of the last 10 minutes (at most 50), for the minute sweep.';

REVOKE ALL ON FUNCTION public.ordelo_wa_rider_location_request (text, text, text), public.ordelo_wa_rider_location_prompt_claim (uuid), public.ordelo_wa_rider_location_claim (uuid), public.ordelo_wa_rider_location_finish (uuid, boolean), public.ordelo_wa_rider_location_unclaimed () FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.ordelo_wa_rider_location_request (text, text, text), public.ordelo_wa_rider_location_prompt_claim (uuid), public.ordelo_wa_rider_location_claim (uuid), public.ordelo_wa_rider_location_finish (uuid, boolean), public.ordelo_wa_rider_location_unclaimed () TO service_role;
