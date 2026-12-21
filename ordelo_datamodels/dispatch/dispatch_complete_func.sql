-- =============================================================================================
-- ordelo_datamodels/dispatch/dispatch_complete_func.sql
-- Mark a delivery completed (dispatch, detail and summary) and remove the live-job row.
-- =============================================================================================
-- LIVE CHECK    Changed 2026-12 (plans/elas-move-and-delivery-support.md in restaurant-agents, section 4.4): guarded, first outcome wins. Applied 2026-12-21.
-- OBJECTS       fn     dispatch_complete_func(p_dispatch_id bigint) -> text
--                   Complete the delivery for a dispatch_id, once: completed | already_completed | already_failed | not_active.
-- REQUIRES      none
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  The first call sets delivery_dispatch / delivery_detail / delivery_summary to 'completed' and deletes the delivery_inflight row.
-- HOW IT FITS   Delivery order journey (statuses in delivery_summary.status unless noted):
--                 1 create   /payment-hooks/payment-complete -> init_delivery() inserts the summary:
--                            'restaurant_unconfirmed', or 'unassigned' with a pickup time when the restaurant auto-accepts.
--                 2 confirm  trigger_restaurant_updates -> POST /delivery-hooks/restaurant-confirmation-request -> admins asked
--                            (WhatsApp buttons; Telegram cards via job_t_order_alerts). restaurant_order_decide() records accept /
--                            decline ('declined' is terminal); restaurant_order_set_pickup() sets pickup_time and 'unassigned'.
--                            process_restaurant_confirmation() (cron 10 s) marks unanswered orders 'restaurant_timedout'; Python then
--                            sets a default pickup time and 'unassigned'.
--                 3 options  process_delivery() (cron 5 s) adds delivery_detail rows, one vehicle type at a time by delivery_option rank,
--                            and marks the summary 'timedout' when every vehicle type timed out (trigger -> /delivery-hooks/delivery-timedout).
--                 4 offers   job_create_dispatch() (cron 5 s) inserts delivery_dispatch offers for available riders
--                            (trigger -> /delivery-hooks/delivery-dispatch -> WhatsApp offer to each rider).
--                 5 assign   a rider taps Accept (dispatch 'accepted'); job_assign_dispatch() (cron 5 s) gives the order to the first
--                            acceptance: dispatch/detail/summary 'assigned' + delivery_inflight row
--                            (trigger -> /delivery-hooks/delivery-inflight-graph-init starts the rider agent; other riders told they missed it).
--                 6 deliver  rider agent: pickup code check ('pickedup'), dispatch_cancel_before_pickup() re-offers the order,
--                            dispatch_complete_func() marks everything 'completed' and removes the inflight row.
--                 Around it: job_rider_pickup_alerts() reminders, kitchen Ready / +10 / +20 (restaurant_admin/), Telegram receipts.
--                 Called by the rider agent tool terminate_delivery_job after the customer's code is verified
--                 (ordelo/agents/rider_agent.py), and by the WhatsApp /test utility.
-- LIFECYCLE     none
-- CALLED BY     dispatch_complete_func:
--                 python    ordelo/agents/rider_agent.py: verify_customer_confirmation_code()
--                 python    watomation/on_message_wa_handler.py: reset_thread()
-- PYTHON MODEL  none
-- SECURITY      dispatch_complete_func(): executable by PUBLIC (default)
-- TESTS         tests/sql/test_delivery_failure_sql.py
--               tests/ordelo/agents/test_rider_agent.py
--               tests/watomation/test_on_message_wa_handler.py
-- GOTCHAS       Until 2026-12 it returned 'Order <n> complete' and overwrote any status. No caller read that text. Same argument
--                 and return type, so CREATE OR REPLACE keeps the grants; never add a DROP here.
-- SEE ALSO      dispatch/delivery_failure.sql (the other final outcome; same lock order)
--               dispatch/delivery_inflight.sql
--               test_support/cleanup_delivery_order.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function dispatch_complete_func(p_dispatch_id bigint) -> text
--   Complete the delivery for a dispatch_id, once. Returns
--     completed          this call completed it: the caller may now tell the customer and the kitchen
--     already_completed  an earlier call did; nothing is written (publish only idempotent facts again)
--     already_failed     operations recorded a Failed Delivery first (dispatch/delivery_failure.sql); nothing is written
--     not_active         unknown dispatch, or one never assigned / cancelled; nothing is written
--   'assigned' is accepted as well as 'pickedup': the customer code can be given without the restaurant code.
--   The dispatch row is locked first, as in delivery_record_failed(), so of two competing outcomes the second one waits
--   and then sees the first. The order number comes from the dispatch row.
--   Data: writes delivery_dispatch, delivery_detail, delivery_summary, delivery_inflight.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION dispatch_complete_func (p_dispatch_id bigint)
    RETURNS text
    AS $$
DECLARE
    v_order_number text;
    v_status text;
BEGIN
    SELECT
        order_number,
        status INTO v_order_number,
        v_status
    FROM
        delivery_dispatch
    WHERE
        dispatch_id = p_dispatch_id
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 'not_active';
    ELSIF v_status = 'completed' THEN
        RETURN 'already_completed';
    ELSIF v_status = 'failed' THEN
        RETURN 'already_failed';
    ELSIF v_status NOT IN ('assigned', 'pickedup') THEN
        RETURN 'not_active';
    END IF;
    UPDATE
        delivery_dispatch
    SET
        status = 'completed'
    WHERE
        dispatch_id = p_dispatch_id;
    UPDATE
        delivery_detail
    SET
        status = 'completed'
    WHERE
        dispatch_id = p_dispatch_id;
    UPDATE
        delivery_summary
    SET
        status = 'completed'
    WHERE
        order_number = v_order_number;
    DELETE FROM delivery_inflight
    WHERE dispatch_id = p_dispatch_id;
    RETURN 'completed';
END;
$$
LANGUAGE plpgsql;

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them. Applied to live only with owner approval (plan Gate 2); until then they exist only in this file.
-- ---------------------------------------------------------------------------------------------
COMMENT ON FUNCTION public.dispatch_complete_func (p_dispatch_id bigint) IS 'Complete the delivery for a dispatch_id, once: completed | already_completed | already_failed | not_active.';

-- =============================================================================================
-- EXAMPLES AND OPERATOR SQL (commented out: applying this file never runs them; copy what you need)
-- =============================================================================================

----------------------------------------
-- TimeoutUnassignedDispatch
----------------------------------------
-- UPDATE delivery_dispatch
-- SET status = 'timedout'
-- WHERE status = 'unassigned'
-- AND (current_timestamp - dtts) > interval '30 seconds';

-- dispatch_complete_func
