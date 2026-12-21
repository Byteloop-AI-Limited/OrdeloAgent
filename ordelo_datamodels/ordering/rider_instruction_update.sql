-- =============================================================================================
-- ordelo_datamodels/ordering/rider_instruction_update.sql
-- Customer delivery-instruction updates (from the Ordelo WhatsApp chat) and the rider's optional acknowledgement.
-- =============================================================================================
-- LIVE CHECK    New 2026-12 (plans/ordelo-wa-support-release, phase 4). The restaurant-app part and the Failed Delivery late rule
--               (restaurant-agents plans/elas-move-and-delivery-support.md, OA-0) are not applied to live yet.
-- OBJECTS       table  rider_instruction_update
--                          One row per saved revision (order_number, revision): customer text, the dispatch inflight at save time,
--                          applied_at (notes rebuilt), notified_at, acknowledged_at, the one-time ticket.
--               index  rider_instruction_update_ticket_uq
--                          UNIQUE (ticket) WHERE ticket IS NOT NULL: a ticket claims once.
--               fn     rider_instruction_store(p_order_number text, p_text text) -> jsonb
--                          internal: save a revision for an authorised order and queue the POST.
--               fn     rider_instruction_save(p_sender text, p_order_number text, p_text text) -> jsonb
--                          result: saved | invalid | no_access | not_delivery | too_late | unclear
--               fn     restaurant_rider_instruction_save(p_brands text[], p_recipient text, p_order_number text, p_text text) -> jsonb
--                          result: saved | invalid | no_access | not_delivery | too_late | unclear
--               fn     rider_instruction_claim(p_ticket uuid) -> jsonb
--                          result: claimed | not_found. One-time.
--               fn     rider_instruction_apply(p_order_number text, p_revision int, p_notes text, p_expected_kitchen text) -> jsonb
--                          result: applied | stale | kitchen_changed | too_late | not_found
--               fn     rider_instruction_mark_notified(p_order_number text, p_revision int, p_dispatch_id bigint) -> jsonb
--                          result: marked | not_found
--               fn     rider_instruction_acknowledge(p_order_number text, p_revision int, p_dispatch_id bigint) -> jsonb
--                          result: acknowledged | duplicate | stale | not_found
-- REQUIRES      notifications/ordelo_wa_progress.sql (ordelo_wa_subscription), core/ordelo_config.sql, food_order
--               (action, kitchen_note, notes; owned by restaurant-agents), ordering/web_order_request.sql (address snapshot),
--               delivery_summary, delivery_dispatch, delivery_inflight, notifications/order_customer_event.sql,
--               ordering/restaurant_order_owned.sql (all read by
--               plpgsql, resolved at run time), extension pg_net (net.http_post).
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent (IF NOT EXISTS, CREATE OR REPLACE). No BEGIN/COMMIT.
--               Apply before the peer code and the OrdeloAgent route and Telegram handler that call it.
-- SIDE EFFECTS  save inserts a revision and queues one pg_net POST to {ORDELO_APP_URL}/customer-support/rider-instructions
--               (header X-Ordelo-Instructions: <ticket uuid>, body '{}'); pg_net sends it after the transaction commits, so
--               the ticket is always visible to the claim. apply writes food_order.notes. No other table is changed; no
--               column is added to food_order, delivery_dispatch or ordelo_wa_subscription. No cron job, no purge yet.
-- HOW IT FITS   Peer tool update_delivery_instructions -> rider_instruction_save, or a restaurant app's tool ->
--                 restaurant_rider_instruction_save (service role, direct RPC) -> rider_instruction_store -> POST ->
--                 OrdeloAgent /customer-support/rider-instructions answers 204 -> background task:
--                 rider_instruction_claim(ticket) -> Python rebuilds the notes (utils_common/web_ordering/delivery_notes.py,
--                 kitchen_note + instruction + pin note, from the claim's kitchen_note and address) ->
--                 rider_instruction_apply -> ordelo.rider_instructions.notify_rider (rider agent graph, job card + optional
--                 "Got it" button) -> rider_instruction_mark_notified. The rider's tap (callback ri1:<dispatch_id>:<revision>,
--                 Telegram only) -> rider_instruction_acknowledge -> customer event rider_instructions_acknowledged.
--               The random one-time ticket is the only authority (same as X-Ordelo-Support); there is no signing scheme.
--               Address of the claim: web_order_request.address (jsonb snapshot written at checkout, the same object
--                 web_checkout.pin_note reads: pin_precision, street, postcode, ...). NULL for an order with no such row.
--               Deviation from the shared brief: app_hook_post() cannot set a header, so the POST uses net.http_post like
--                 ordelo_wa_support_raise, with the same base URL rule (ORDELO_APP_URL, default https://agent.ordelo.app).
-- LIFECYCLE     revision: saved -> applied -> notified -> acknowledged (each stamp is optional and set at most once; a
--               revision superseded by a newer one can no longer be applied or acknowledged).
-- CALLED BY     rider_instruction_save: restaurant-agents peer support_tools.py (update_delivery_instructions), directly over RPC.
--               restaurant_rider_instruction_save: restaurant-agents restaurant_agent_runtime/rest_agent/order_support/, directly over RPC.
--               rider_instruction_claim, rider_instruction_apply: utils_common/ordelo_wa/instructions.py (OrdeloAgent),
--                 from watomation/routers/customer_support_hooks.py process_instruction_ticket.
--               rider_instruction_mark_notified: ordelo/rider_instructions.py notify_rider (the only writer; the
--                 utils_common/ordelo_wa/instructions.py wrapper is kept for tests and operators).
--               rider_instruction_acknowledge: ordelo/rider_instructions.py acknowledge, from the channels/telegram/rider/jobs.py
--                 ack handler (callback family ri1); it also requires the dispatch to be the order's live inflight row.
-- PYTHON MODEL  utils_common/ordelo_wa/instructions.py (claim, apply, mark_notified wrappers; save is the peer's);
--               ordelo/rider_instructions.py (mark_notified, acknowledge, publish_acknowledged, notify_rider).
-- SECURITY      RLS on, no policies; table and functions revoked from PUBLIC, anon, authenticated; EXECUTE to service_role.
--               rider_instruction_store is for the owner only.
--               Functions are SECURITY DEFINER with a pinned search_path. The POST carries no text, phone or address.
-- TESTS         tests/sql/test_rider_instruction_update_sql.py, tests/sql/test_restaurant_support_sql.py
-- GOTCHAS       dispatch_id has no foreign key on purpose: it survives deletion of the dispatch row (a cancelled pre-pickup
--                 dispatch is deleted and reopened). Acknowledge compares it with the notified dispatch, so an old button
--                 pressed after the order moved to another rider is 'stale' (A -> B -> A included).
--               The text is stored trimmed and cut to 300 characters; it is customer text, send it as plain text only.
--               apply re-checks the late rule (completed or failed dispatch, finished delivery_summary, late customer event) and
--                 answers too_late, so a delayed background run cannot change the notes after delivery. Updates are
--                 allowed after pickup, while the rider is on the way (owner decision, 14 Dec 2026).
--               No retry if the pg_net POST is lost: the customer can send the instruction again (a new revision).
--               'unclear' (legacy): a non-web order whose kitchen_note IS NULL while notes is not empty, so the kitchen part
--                 cannot be told apart from older text; the notes are never parsed, so nothing is saved. A web order's notes
--                 are always kitchen_note + instruction + pin line, so its NULL kitchen_note means none (live fix 12 Dec).
-- SEE ALSO      notifications/ordelo_wa_support_case.sql (the raise / ticket / guarded POST pattern),
--               ordering/web_order_request.sql, utils_common/web_ordering/web_checkout.py (pin_note),
--               ordelo/rider_messaging/job_card.py (rider_note)
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table rider_instruction_update
--   dispatch_id is the inflight dispatch at save time (NULL when no rider yet), later the notified dispatch.
--   ticket is set by save and cleared by claim.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.rider_instruction_update (
    order_number text NOT NULL,
    revision integer NOT NULL,
    dispatch_id bigint, -- NO foreign key: survives dispatch-row deletes
    text text NOT NULL, -- customer text, trimmed, at most 300 characters
    saved_at timestamptz NOT NULL DEFAULT now(),
    applied_at timestamptz, -- notes rebuilt
    notified_at timestamptz,
    acknowledged_at timestamptz,
    ticket uuid, -- pending one-time claim ticket
    PRIMARY KEY (order_number, revision)
);

CREATE UNIQUE INDEX IF NOT EXISTS rider_instruction_update_ticket_uq ON public.rider_instruction_update (ticket)
WHERE
    ticket IS NOT NULL;

COMMENT ON TABLE public.rider_instruction_update IS 'Customer delivery-instruction revisions per order, with applied, notified and acknowledged stamps.';

ALTER TABLE public.rider_instruction_update ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.rider_instruction_update FROM PUBLIC, anon, authenticated;

-- ---------------------------------------------------------------------------------------------
-- function rider_instruction_store(p_order_number text, p_text text) -> jsonb
--   Internal: save a new revision for an order the caller has already been checked against, and queue the one-time POST.
--   p_text is trimmed, not empty and at most 300 characters.
--   result  no_access    the order does not exist; nothing written
--           not_delivery food_order.action is not 'delivery'
--           too_late     delivered, completed, failed, cancelled/declined/timed out (delivery_summary status, a completed or
--                        failed dispatch, or an order_customer_event delivered / delivery_failed /
--                        restaurant_declined / no_rider_found / payment_released)
--           unclear      legacy order: origin_channel <> 'web' AND food_order.kitchen_note IS NULL AND notes <> '', and no
--                        revision was applied before
--           saved        {revision, rider_assigned}; rider_assigned is true when a delivery_inflight row exists
--   Concurrency: the food_order row is locked FOR UPDATE, so concurrent saves on one order get consecutive revisions.
--   Writes rider_instruction_update; queues one pg_net POST (sent after commit). Reads food_order,
--   delivery_summary, delivery_dispatch, delivery_inflight, order_customer_event.
-- ---------------------------------------------------------------------------------------------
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

-- ---------------------------------------------------------------------------------------------
-- function rider_instruction_save(p_sender text, p_order_number text, p_text text) -> jsonb
--   The Ordelo chat's instruction update.
--   result  invalid      empty sender, order or text (after trimming); nothing written
--           no_access    p_sender has no active subscription to the order (stopped_at IS NULL, expires_at > now()), or the
--                        order does not exist; nothing written
--           saved | not_delivery | too_late | unclear   see rider_instruction_store
-- ---------------------------------------------------------------------------------------------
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

COMMENT ON FUNCTION public.rider_instruction_save (text, text, text) IS 'Save a customer delivery-instruction revision and queue the rider-instructions POST. result: saved | invalid | no_access | not_delivery | too_late | unclear.';

-- ---------------------------------------------------------------------------------------------
-- function restaurant_rider_instruction_save(p_brands text[], p_recipient text, p_order_number text, p_text text) -> jsonb
--   A restaurant app's instruction update for one of its own WhatsApp orders. p_brands: the brands the app answers for.
--   result  invalid      empty recipient or text (after trimming); nothing written
--           no_access    no order given, or not this customer's order (restaurant_order_owned); nothing written
--           saved | not_delivery | too_late | unclear   see rider_instruction_store
-- ---------------------------------------------------------------------------------------------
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

-- ---------------------------------------------------------------------------------------------
-- function rider_instruction_claim(p_ticket uuid) -> jsonb
--   Exchange the one-time ticket for what Python needs to rebuild the notes. Clears ticket atomically
--   (UPDATE ... WHERE ticket = p_ticket RETURNING), so a ticket claims once.
--   result  claimed    {order_number, revision, text, kitchen_note (food_order.kitchen_note), address (web_order_request.address
--                       jsonb, the checkout address snapshot; NULL when absent), is_latest}
--           not_found  unknown or used ticket
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rider_instruction_claim (p_ticket uuid)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_row public.rider_instruction_update;
    v_kitchen text;
    v_address jsonb;
    v_latest boolean;
BEGIN
    IF p_ticket IS NULL THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    UPDATE
        public.rider_instruction_update
    SET
        ticket = NULL
    WHERE
        ticket = p_ticket
    RETURNING * INTO v_row;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    SELECT
        f.kitchen_note INTO v_kitchen
    FROM
        public.food_order f
    WHERE
        f.order_number = v_row.order_number;
    SELECT
        r.address INTO v_address
    FROM
        public.web_order_request r
    WHERE
        r.order_number = v_row.order_number;
    SELECT
        v_row.revision = max(u.revision) INTO v_latest
    FROM
        public.rider_instruction_update u
    WHERE
        u.order_number = v_row.order_number;
    RETURN jsonb_build_object('result', 'claimed', 'order_number', v_row.order_number, 'revision', v_row.revision, 'text', v_row.text, 'kitchen_note', v_kitchen, 'address', v_address, 'is_latest', coalesce(v_latest, FALSE));
END;
$$;

COMMENT ON FUNCTION public.rider_instruction_claim (uuid) IS 'Claim a one-time instruction ticket: revision text, kitchen note, checkout address and latest flag. result: claimed | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function rider_instruction_apply(p_order_number text, p_revision int, p_notes text, p_expected_kitchen text) -> jsonb
--   Write the rebuilt notes to food_order.notes and stamp applied_at. food_order is locked FOR UPDATE.
--   result  applied          notes set, applied_at set
--           stale            a newer revision exists; nothing written
--           kitchen_changed  food_order.kitchen_note IS DISTINCT FROM p_expected_kitchen; nothing written
--           too_late         the save-time late rule now holds (finished order or a late customer event)
--           not_found        no such revision or order
-- ---------------------------------------------------------------------------------------------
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

COMMENT ON FUNCTION public.rider_instruction_apply (text, integer, text, text) IS 'Write rebuilt notes for the latest revision. result: applied | stale | kitchen_changed | too_late | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function rider_instruction_mark_notified(p_order_number text, p_revision int, p_dispatch_id bigint) -> jsonb
--   Stamp notified_at and the dispatch the rider card went to. result: marked | not_found.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rider_instruction_mark_notified (p_order_number text, p_revision integer, p_dispatch_id bigint)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
BEGIN
    UPDATE
        public.rider_instruction_update
    SET
        notified_at = now(),
        dispatch_id = p_dispatch_id
    WHERE
        order_number = p_order_number
        AND revision = p_revision;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    RETURN jsonb_build_object('result', 'marked');
END;
$$;

COMMENT ON FUNCTION public.rider_instruction_mark_notified (text, integer, bigint) IS 'Stamp notified_at and the notified dispatch. result: marked | not_found.';

-- ---------------------------------------------------------------------------------------------
-- function rider_instruction_acknowledge(p_order_number text, p_revision int, p_dispatch_id bigint) -> jsonb
--   Record the rider's "Got it". One conditional UPDATE: not yet acknowledged, notified, the latest revision, and
--   dispatch_id equal to the notified dispatch.
--   result  acknowledged  acknowledged_at set
--           duplicate     already acknowledged
--           stale         not the latest revision, not notified yet, or p_dispatch_id differs from the notified dispatch
--           not_found     no such revision
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.rider_instruction_acknowledge (p_order_number text, p_revision integer, p_dispatch_id bigint)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_acked timestamptz;
BEGIN
    UPDATE
        public.rider_instruction_update u
    SET
        acknowledged_at = now()
    WHERE
        u.order_number = p_order_number
        AND u.revision = p_revision
        AND u.acknowledged_at IS NULL
        AND u.notified_at IS NOT NULL
        AND u.dispatch_id = p_dispatch_id
        AND EXISTS (
            SELECT
                1
            FROM
                public.delivery_inflight i
            WHERE
                i.dispatch_id = p_dispatch_id
                AND i.order_number = p_order_number)
        AND u.revision = (
            SELECT
                max(m.revision)
            FROM
                public.rider_instruction_update m
            WHERE
                m.order_number = u.order_number);
    IF FOUND THEN
        RETURN jsonb_build_object('result', 'acknowledged');
    END IF;
    SELECT
        u.acknowledged_at INTO v_acked
    FROM
        public.rider_instruction_update u
    WHERE
        u.order_number = p_order_number
        AND u.revision = p_revision;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF v_acked IS NOT NULL THEN
        RETURN jsonb_build_object('result', 'duplicate');
    END IF;
    RETURN jsonb_build_object('result', 'stale');
END;
$$;

COMMENT ON FUNCTION public.rider_instruction_acknowledge (text, integer, bigint) IS 'Record the rider acknowledgement of the latest notified revision. result: acknowledged | duplicate | stale | not_found.';

REVOKE ALL ON FUNCTION public.rider_instruction_store (text, text) FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.rider_instruction_save (text, text, text), public.restaurant_rider_instruction_save (text[], text, text, text), public.rider_instruction_claim (uuid), public.rider_instruction_apply (text, integer, text, text), public.rider_instruction_mark_notified (text, integer, bigint), public.rider_instruction_acknowledge (text, integer, bigint) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.rider_instruction_save (text, text, text), public.restaurant_rider_instruction_save (text[], text, text, text), public.rider_instruction_claim (uuid), public.rider_instruction_apply (text, integer, text, text), public.rider_instruction_mark_notified (text, integer, bigint), public.rider_instruction_acknowledge (text, integer, bigint) TO service_role;
