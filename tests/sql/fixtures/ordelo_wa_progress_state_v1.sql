-- The ordelo_wa_progress_state shape live before the milestone change (7 Dec 2026), for the upgrade test.
CREATE OR REPLACE FUNCTION public.ordelo_wa_progress_state(p_order_number text)
RETURNS jsonb LANGUAGE sql STABLE SET search_path = public AS $$
    WITH current_state AS (
        SELECT CASE
            WHEN coalesce(d.status, t.status) IN ('declined','timedout','cancelled') THEN 'cancelled'
            WHEN d.status = 'completed' THEN 'delivered'
            WHEN t.status = 'completed' THEN 'collected'
            WHEN dd.status = 'pickedup' THEN 'on_its_way'
            WHEN dd.status = 'assigned' OR d.status = 'assigned' THEN 'rider_assigned'
            WHEN t.ready_at IS NOT NULL THEN 'ready_for_collection'
            WHEN coalesce(d.pickup_time, t.pickup_time) IS NOT NULL THEN 'preparing'
            WHEN f.payment_status <> 'requires_payment' THEN 'waiting_for_restaurant'
            ELSE 'awaiting_payment'
        END AS state,
        f.action,
        coalesce(d.pickup_time, t.pickup_time) AS pickup
        FROM food_order f
        LEFT JOIN delivery_summary d USING (order_number)
        LEFT JOIN takeaway_summary t USING (order_number)
        LEFT JOIN LATERAL (
            SELECT status FROM delivery_dispatch WHERE order_number = f.order_number
              AND status IN ('assigned','pickedup','completed')
            ORDER BY dispatch_id DESC LIMIT 1
        ) dd ON true
        WHERE f.order_number = p_order_number
    )
    SELECT jsonb_strip_nulls(jsonb_build_object('state', state, 'pickup',
        CASE WHEN state IN ('preparing','rider_assigned') THEN to_char(pickup AT TIME ZONE 'Europe/London', 'HH24:MI') END,
        'collection', action = 'takeaway'))
    FROM current_state;
$$;
