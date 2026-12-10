-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/t_admin_awaiting_order.sql
-- Restaurant demo guard: does this admin have a real order waiting for Accept / Decline right now?
-- =============================================================================================
-- LIVE CHECK    applied to live 10 Dec 2026 (service_role only; anon/authenticated denied). New with the restaurant demo
--               (plans/telegram-restaurant-demo-plan.md section 6). Needs restaurant_admin/admin_roster.sql and telegram/t_order_alerts.sql.
-- OBJECTS       fn     t_admin_awaiting_order(p_tuid bigint) -> jsonb
--                   Count the admin's real orders (delivery and takeaway) still awaiting Accept / Decline; read-only.
-- REQUIRES      restaurant_admin/admin_roster.sql (restaurant_admin, admin_roster)
--               telegram/t_order_alerts.sql (t_order_card_status)
--               delivery/delivery_summary.sql
--               takeaway/takeaway_summary.sql
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE OR REPLACE. Apply the REQUIRES files first.
--               No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  none (one read-only function).
-- HOW IT FITS   The practice /demo on the restaurant bot shows a lookalike order card with Accept and Decline buttons in the same
--                 chat as real order cards. While the admin has a real order waiting for a decision the demo must not start (and a
--                 run in progress must stop at its next tap), so a rehearsal can never be mistaken for the real card. The Python
--                 adapter asks this function before each demo step and fails closed when the answer is unknown.
--                 "Awaiting" is whatever the real card calls awaiting: t_order_card_status(restaurant_confirmation_status,
--                 pickup_time) = 'awaiting', so the guard and the card never disagree. Today that is restaurant_unconfirmed, plus
--                 restaurant_timedout / auto_accept with no pickup time yet. An accepted, declined, auto-declined or
--                 auto-accepted-with-pickup order is not awaiting.
--                 Whose orders: the restaurants whose admin list holds the admin's phone (restaurant_admin.tuid -> phone ->
--                 admin_roster.rest_ref), so a phone on several restaurants covers all of them. Both delivery_summary and
--                 takeaway_summary are read.
--                 Window: only orders created in the last 60 minutes (dtts), so a forgotten old restaurant_unconfirmed row cannot
--                 block /demo for ever. The reminder job uses 15 minutes; the guard is wider because a card with live buttons
--                 can outlive its reminders.
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, count})
--                 t_admin_awaiting_order: awaiting    count >= 1 order waiting for Accept / Decline
--                                         none        the admin is linked but nothing is waiting (count 0); also an admin who is
--                                                     on no restaurant's list
--                                         not_linked  no restaurant_admin row for the tuid, or it has no chat id (count 0)
--                 No order number is returned.
-- CALLED BY     t_admin_awaiting_order:
--                 python    ordelo_surveys/demo/restaurant/guard.py: awaiting_order()
-- PYTHON MODEL  ordelo_surveys/demo/restaurant/guard.py (AwaitingOutcome: result, count)
-- SECURITY      REVOKE ALL FROM PUBLIC, anon, authenticated; granted to service_role only. The function is not SECURITY DEFINER; it
--               reads tables and views that already deny anon and authenticated.
-- TESTS         tests/sql/test_t_admin_awaiting_order_sql.py
-- GOTCHAS       The 60-minute window is an open question (plan section 12). A phone that is linked but on no restaurant's list
--               gets none (the demo's own identity check, t_demo_identity in telegram/t_surveys.sql, refuses such a person first).
--               An order whose dtts is older than 60 minutes never counts, even if it is still restaurant_unconfirmed.
-- SEE ALSO      restaurant_admin/admin_roster.sql
--               telegram/t_order_alerts.sql
--               telegram/t_surveys.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function t_admin_awaiting_order(p_tuid bigint) -> jsonb
--   Returns {result, count}: 'awaiting' (count >= 1) | 'none' (count 0) | 'not_linked' (count 0).
--   Data: read-only (STABLE). Reads restaurant_admin, admin_roster, delivery_summary, takeaway_summary and t_order_card_status.
--   Why: see HOW IT FITS in the header; the one rule that keeps the practice card away from real orders.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.t_admin_awaiting_order (p_tuid bigint)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_phone text;
    v_count integer;
BEGIN
    SELECT ra.phone INTO v_phone
    FROM restaurant_admin ra
    WHERE ra.tuid = p_tuid
        AND ra.tcid IS NOT NULL;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_linked', 'count', 0);
    END IF;
    SELECT count(*) INTO v_count
    FROM (
        SELECT s.order_number
        FROM delivery_summary s
        WHERE s.rest_ref IN (
                SELECT ro.rest_ref
                FROM admin_roster ro
                WHERE ro.phone = v_phone)
            AND t_order_card_status (s.restaurant_confirmation_status, s.pickup_time) = 'awaiting'
            AND s.dtts > now() - interval '60 minutes'
        UNION ALL
        SELECT s.order_number
        FROM takeaway_summary s
        WHERE s.rest_ref IN (
                SELECT ro.rest_ref
                FROM admin_roster ro
                WHERE ro.phone = v_phone)
            AND t_order_card_status (s.restaurant_confirmation_status, s.pickup_time) = 'awaiting'
            AND s.dtts > now() - interval '60 minutes') o;
    IF v_count > 0 THEN
        RETURN jsonb_build_object('result', 'awaiting', 'count', v_count);
    END IF;
    RETURN jsonb_build_object('result', 'none', 'count', 0);
END;
$$;

REVOKE ALL ON FUNCTION public.t_admin_awaiting_order (bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.t_admin_awaiting_order (bigint) TO service_role;
COMMENT ON FUNCTION public.t_admin_awaiting_order (bigint) IS 'Count a linked admin''s real orders (delivery and takeaway, last 60 minutes) still awaiting Accept / Decline: awaiting, none or not_linked.';
