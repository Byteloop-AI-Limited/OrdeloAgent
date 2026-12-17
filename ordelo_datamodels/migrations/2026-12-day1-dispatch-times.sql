-- MIGRATION (history; do not edit the statements below)
-- Applied to live: 17 Dec 2026 (conductor, owner-authorised; live body compared first; drift_check clean for these objects).
-- Current definitions now live in: dispatch/delivery_dispatch.sql and restaurant_admin/restaurant_ready_adjust_notices.sql.
-- Purpose: record future dispatch pickup and completion times without backfill.
-- Compare the snapshot body against live before applying; this also includes earlier pending snapshot changes.

ALTER TABLE public.delivery_dispatch ADD COLUMN IF NOT EXISTS picked_up_at timestamptz;
ALTER TABLE public.delivery_dispatch ADD COLUMN IF NOT EXISTS delivered_at timestamptz;

CREATE OR REPLACE FUNCTION public.delivery_dispatch_stamp_times ()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.status = 'pickedup' THEN
        NEW.picked_up_at := coalesce(OLD.picked_up_at, now());
    ELSIF NEW.status = 'completed' THEN
        NEW.delivered_at := coalesce(OLD.delivered_at, now());
    END IF;
    RETURN NEW;
END;
$$;

-- trigger trigger_delivery_dispatch_stamp_times on delivery_dispatch -> delivery_dispatch_stamp_times()
--   BEFORE UPDATE OF status when the status changes.
DROP TRIGGER IF EXISTS trigger_delivery_dispatch_stamp_times ON public.delivery_dispatch;
CREATE TRIGGER trigger_delivery_dispatch_stamp_times
    BEFORE UPDATE OF status ON public.delivery_dispatch
    FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status)
    EXECUTE FUNCTION public.delivery_dispatch_stamp_times ();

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
            END, 'customer_owner', v_disclosure -> 'customer_owner', 'customer_label', v_disclosure -> 'customer_label', 'ordelo_rider_line', v_disclosure -> 'ordelo_rider_line', 'items', v_items, 'small_order_fee', f.small_order_fee, 'total', f.total_price, 'notes', v_disclosure -> 'notes', 'pay_at_restaurant', (p_order_type = 'takeaway'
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
