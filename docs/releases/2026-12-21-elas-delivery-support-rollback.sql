-- Rollback for 2026-12-21-elas-delivery-support-apply.sql: the previous bodies of the functions it replaced.
-- New functions, the delivery_failure table and the wider CHECKs stay; nothing in the older code uses them.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '60s';

-- migrations/2026-12-delivery-failed-status.sql

-- payment/record_payment_capture.sql

-- dispatch/dispatch_complete_func.sql
CREATE OR REPLACE FUNCTION dispatch_complete_func (p_dispatch_id bigint)
    RETURNS text
    AS $$
DECLARE
    v_order_number text;
BEGIN
    -- Get the order number for this dispatch
    SELECT DISTINCT
        order_number INTO v_order_number
    FROM
        delivery_detail
    WHERE
        dispatch_id = p_dispatch_id
    LIMIT 1;
    -- Update delivery_dispatch status
    UPDATE
        delivery_dispatch
    SET
        status = 'completed'
    WHERE
        delivery_dispatch.dispatch_id = p_dispatch_id;
    -- Update delivery_detail status
    UPDATE
        delivery_detail
    SET
        status = 'completed'
    WHERE
        delivery_detail.dispatch_id = p_dispatch_id;
    -- Update delivery_summary status
    UPDATE
        delivery_summary
    SET
        status = 'completed'
    WHERE
        order_number = v_order_number;
    -- Update delivery_inflight status
    DELETE FROM delivery_inflight
    WHERE delivery_inflight.dispatch_id = p_dispatch_id;

    RETURN 'Order ' || v_order_number || ' complete';
END;
$$
LANGUAGE plpgsql;

-- dispatch/delivery_failure.sql

-- ordering/restaurant_order_owned.sql

-- ordering/rider_instruction_update.sql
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
    v_food public.food_order;
    v_inflight bigint;
    v_revision integer;
    v_ticket uuid := gen_random_uuid ();
    v_base text;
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
            AND d.status IN ('completed', 'declined', 'timedout', 'cancelled'))
        OR EXISTS (
            SELECT
                1
            FROM
                public.delivery_dispatch dd
            WHERE
                dd.order_number = v_order
                AND dd.status = 'completed')
        OR EXISTS (
            SELECT
                1
            FROM
                public.order_customer_event e
            WHERE
                e.order_number = v_order
                AND e.event_type IN ('delivered', 'restaurant_declined', 'no_rider_found', 'payment_released')
                AND NOT e.is_estimate) THEN
        RETURN jsonb_build_object('result', 'too_late');
    END IF;
    -- A web order's notes are always rebuilt from kitchen_note + instruction + pin line, so its NULL kitchen_note
    -- just means no kitchen note (its notes may already hold a pin line or an earlier revision). Only a non-web
    -- order's free-text notes cannot be split.
    IF v_food.origin_channel IS DISTINCT FROM 'web' AND v_food.kitchen_note IS NULL AND v_food.notes IS NOT NULL
        AND v_food.notes <> '' THEN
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
            RAISE WARNING 'rider_instruction_save: post failed for order %: %', v_order, SQLERRM;
    END;
    RETURN jsonb_build_object('result', 'saved', 'revision', v_revision, 'rider_assigned', v_inflight IS NOT NULL);
END;
$$;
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
            AND d.status IN ('completed', 'declined', 'timedout', 'cancelled'))
        OR EXISTS (
            SELECT
                1
            FROM
                public.delivery_dispatch dd
            WHERE
                dd.order_number = p_order_number
                AND dd.status = 'completed')
        OR EXISTS (
            SELECT
                1
            FROM
                public.order_customer_event e
            WHERE
                e.order_number = p_order_number
                AND e.event_type IN ('delivered', 'restaurant_declined', 'no_rider_found', 'payment_released')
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

-- notifications/ordelo_wa_support_case.sql
CREATE OR REPLACE FUNCTION public.ordelo_wa_support_raise (p_sender text, p_order_number text, p_category text, p_summary text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    SET search_path = public
    AS $$
DECLARE
    v_order text := nullif(btrim(p_order_number), '');
    v_sender text := nullif(btrim(p_sender), '');
    v_summary text := left(nullif(btrim(p_summary), ''), 300);
    v_key text;
    v_recipients integer;
    v_case public.ordelo_wa_support_case;
    v_ticket uuid;
    v_kind text;
    v_base text;
    v_try integer := 0;
BEGIN
    IF v_sender IS NULL OR p_category IS NULL OR p_category NOT IN ('human_request', 'cancellation_request', 'missing_delivery', 'late_delivery', 'wrong_or_missing_items', 'food_quality', 'address_change', 'refund_request', 'payment_issue', 'restaurant_unreachable', 'other') THEN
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
            RAISE WARNING 'ordelo_wa_support_raise: alert post failed for case %: %', v_case.case_id, SQLERRM;
    END;
    RETURN jsonb_build_object('result', v_kind, 'case_id', v_case.case_id, 'recipients', v_recipients, 'raised_at', v_case.raised_at);
END;
$$;

-- ordering/order_closed_at.sql
CREATE OR REPLACE FUNCTION public.order_summary_stamp_closed_at ()
    RETURNS TRIGGER
    LANGUAGE plpgsql
    SET search_path = public
    AS $$
BEGIN
    IF NEW.status IN ('completed', 'timedout', 'declined') THEN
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

    IF v_status IN ('completed', 'timedout', 'declined') THEN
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
                AND d.status IN ('accepted', 'assigned', 'pickedup', 'completed'))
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
                i.order_number = v_order) OR v_summary IN ('assigned', 'completed') THEN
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
                AND status IN ('assigned', 'pickedup', 'completed')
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
        CASE WHEN coalesce(d_status, t_status) IN ('declined', 'timedout', 'cancelled')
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
                CASE WHEN released
                    AND captured THEN
                    'refunded'
                WHEN released THEN
                    'released'
                WHEN captured THEN
                    'refund_pending'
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
        ev.authorised_at,ev.captured_at,ev.delivered_at,ev.collected_at,ev.picked_up_at,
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
          min(occurred_at) FILTER (WHERE event_type='food_collected') AS picked_up_at,
          jsonb_agg(jsonb_build_object('type',event_type,'at',occurred_at) ORDER BY id)
            FILTER (WHERE event_type IN ('payment_authorised','restaurant_accepted','pickup_time_set','pickup_time_updated','rider_assigned','food_collected','rider_near_customer','delivered','no_rider_found','restaurant_declined','ready_for_collection','collected','payment_captured','payment_released')) AS timeline
   FROM order_customer_event WHERE order_number=f.order_number
 ) ev ON true
 WHERE f.order_number=p_order_number AND f.origin_channel IN ('web','whatsapp')
), projected AS (
 SELECT *, CASE WHEN milestone->>'state'='awaiting_payment' THEN
   CASE WHEN p_at >= order_dtts + interval '35 minutes' THEN 'payment_not_completed'
        WHEN origin_channel='whatsapp' THEN 'confirming_payment'
        WHEN handoff THEN 'payment_in_progress' ELSE 'awaiting_payment' END
   -- The page has no 'accepted' status (13 values): accepted without a pickup time reads as the next step.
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
   WHEN display_status='cancelled' THEN coalesce(milestone->>'payment', CASE WHEN released AND captured THEN 'refunded' WHEN released THEN 'released' WHEN captured THEN 'refund_pending' ELSE 'release_pending' END)
   WHEN captured THEN 'captured' WHEN payment_status IS DISTINCT FROM 'requires_payment' THEN 'authorised'
   WHEN display_status='payment_not_completed' THEN 'not_completed' ELSE 'pending' END),
 'cancel_reason',CASE WHEN display_status='cancelled' THEN coalesce(milestone->>'reason','cancelled_by_restaurant') END,
 'pickup_time',CASE WHEN pickup IS NOT NULL THEN jsonb_build_object('at',pickup,'is_estimate',coalesce(confirmation NOT IN ('restaurant_accept','auto_accept','restaurant_pickuptime_adjusted'),true),'updated',coalesce(confirmation='restaurant_pickuptime_adjusted',false)) END,
 'confirmation',CASE WHEN display_status='waiting_for_restaurant' AND confirmation='restaurant_unconfirmed' AND summary_at IS NOT NULL AND policy.timeout_action='decline' THEN jsonb_build_object('deadline_at',summary_at + policy.timeout_minutes * interval '1 minute','on_timeout','decline') END,
 'timing',jsonb_strip_nulls(jsonb_build_object('placed_at',order_dtts,'pickup_at',pickup,'ready_at',ready_at,'payment_authorised_at',authorised_at,'payment_captured_at',captured_at,'rider_picked_up_at',CASE WHEN action='delivery' THEN picked_up_at END,'delivered_at',CASE WHEN action='delivery' AND display_status='delivered' THEN delivered_at END,'collected_at',CASE WHEN action='takeaway' AND display_status='collected' THEN collected_at END))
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
        OR (ordelo_wa_progress_state (p_order_number) ->> 'state') IN ('cancelled', 'delivered', 'collected') THEN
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
    IF SNAPSHOT ->> 'state' IN ('cancelled', 'delivered', 'collected') THEN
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
          AND ((s.final_milestone->>'payment' = 'release_pending' AND fresh.milestone->>'payment' = 'released')
            OR (s.final_milestone->>'payment' = 'refund_pending' AND fresh.milestone->>'payment' = 'refunded')
            OR (s.final_milestone->>'payment' = 'released' AND fresh.milestone->>'payment' = 'refunded'))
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
        IF SNAPSHOT->>'state' IN ('delivered', 'collected', 'cancelled') THEN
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
        final_milestone = CASE WHEN SNAPSHOT->>'state' IN ('delivered', 'collected', 'cancelled') THEN SNAPSHOT ELSE final_milestone END,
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
