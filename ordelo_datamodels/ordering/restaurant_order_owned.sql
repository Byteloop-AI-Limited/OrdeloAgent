-- =============================================================================================
-- ordelo_datamodels/ordering/restaurant_order_owned.sql
-- The one rule for "this WhatsApp customer owns this restaurant order".
-- =============================================================================================
-- LIVE CHECK    New 2026-12 (restaurant-agents plans/elas-move-and-delivery-support.md, OA-0). Not applied to live yet.
-- OBJECTS       fn     restaurant_order_owned(p_brands text[], p_recipient text, p_order_number text) -> boolean
--                          internal: true when the order is a WhatsApp order of one of the brands, placed by the recipient.
-- REQUIRES      food_order (origin_channel, recipient; owned by restaurant-agents)
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent. Apply before the two files that call it (CALLED BY).
-- SIDE EFFECTS  none
-- HOW IT FITS   A restaurant app sends its own brands and the verified sender; the brand of the order comes from the order-number
--               prefix, so a shared account (ELAS answers for CHKS too) reaches both brands and never a third one.
-- LIFECYCLE     none
-- CALLED BY     restaurant_order_owned:
--                 sql       restaurant_support_raise() (notifications/ordelo_wa_support_case.sql)
--                 sql       restaurant_rider_instruction_save() (ordering/rider_instruction_update.sql)
-- PYTHON MODEL  none
-- SECURITY      restaurant_order_owned(): owner only (revoked from PUBLIC, anon, authenticated, service_role).
-- TESTS         tests/sql/test_restaurant_support_sql.py
-- GOTCHAS       A web order is never owned here: its customer uses the order page and the Ordelo chat.
-- SEE ALSO      ordering/customer_contact.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function restaurant_order_owned(p_brands text[], p_recipient text, p_order_number text) -> boolean
--   True when the order exists, came from WhatsApp, its prefix is one of p_brands (any case) and its recipient is p_recipient.
--   False otherwise, NULL arguments included. Data: reads food_order.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_order_owned (p_brands text[], p_recipient text, p_order_number text)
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
                public.food_order f
            WHERE
                f.order_number = p_order_number
                AND f.origin_channel = 'whatsapp'
                AND f.recipient = p_recipient
                AND upper(split_part(f.order_number, '-', 1)) IN (
                    SELECT
                        upper(b)
                    FROM
                        unnest(p_brands) AS b))
$$;

COMMENT ON FUNCTION public.restaurant_order_owned (text[], text, text) IS 'Internal: the order is a WhatsApp order of one of the brands, placed by this recipient.';

REVOKE ALL ON FUNCTION public.restaurant_order_owned (text[], text, text) FROM PUBLIC, anon, authenticated, service_role;
