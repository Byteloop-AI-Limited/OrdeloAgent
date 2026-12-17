-- =============================================================================================
-- ordelo_datamodels/test_support/clear_dispatch.sql
-- Test helper: delete every dispatch of the most recently dispatched order (so the rider offer can be sent again).
-- =============================================================================================
-- LIVE CHECK    matches the live database (2026-10-16): every object below was compared with the live catalogue.
-- OBJECTS       fn     clear_dispatch() -> void
--                   Delete the dispatches of the latest dispatched order.
-- REQUIRES      notifications/ordelo_wa_progress.sql (ordelo_wa_stop_order)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  Stops the selected order's chat subscription, then DELETEs delivery_dispatch rows.
-- HOW IT FITS   Developer and operator helpers for live testing. They change real rows, so they are run by hand (or by the WhatsApp
--                 /reset and /test utility commands in watomation/on_message_wa_handler.py), never by the application flow.
--                 See docs/live-order-test-harness.md and test_support/test_restaurant_notices.sql.
-- LIFECYCLE     none
-- CALLED BY     clear_dispatch:
--                 python    watomation/on_message_wa_handler.py: clear_dispatch()
-- PYTHON MODEL  none
-- SECURITY      clear_dispatch(): executable by PUBLIC (default)
--                 The stop RPC is service-role-only; invoke this helper as service_role or the database owner.
-- TESTS         tests/regressions/test_p7_msg_handler.py
-- GOTCHAS       Acts on whichever order was dispatched last, not on a chosen order.
-- SEE ALSO      test_support/test_reset_order_and_dispatch.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function clear_dispatch() -> void
--   Delete the dispatches of the latest dispatched order.
--   Data: writes delivery_dispatch.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION clear_dispatch ()
    RETURNS void
    AS $$
DECLARE
    v_order_number text;
BEGIN
    SELECT order_number INTO v_order_number FROM delivery_dispatch ORDER BY dtts DESC LIMIT 1;
    IF v_order_number IS NOT NULL THEN
        PERFORM public.ordelo_wa_stop_order(v_order_number, 'test_clear_dispatch');
        DELETE FROM delivery_dispatch WHERE order_number = v_order_number;
    END IF;
END;
$$
LANGUAGE plpgsql;

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them. Applied to live only with owner approval (plan Gate 2); until then they exist only in this file.
-- ---------------------------------------------------------------------------------------------
COMMENT ON FUNCTION public.clear_dispatch () IS 'Delete the dispatches of the latest dispatched order.';
