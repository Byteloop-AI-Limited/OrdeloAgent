-- The ordelo_wa_progress_state body live before P4 (git HEAD 003d67c, notifications/ordelo_wa_progress.sql), verbatim,
-- for the P4 cutover-guard test (tests/sql/test_order_progress_sql.py; plan invariant 8). Never apply to live.
CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_state (p_order_number text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public
    AS $$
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
    current_state;
$$;
