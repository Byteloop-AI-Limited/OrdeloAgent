-- =============================================================================================
-- ordelo_datamodels/restaurant_admin/restaurant_customer_disclosure.sql
-- Restaurant-facing customer disclosure, determined by the order's storefront.
-- =============================================================================================
-- LIVE CHECK    matches the live database (2026-12-19): restaurant_customer_disclosure() (postcode-only Ordelo label, ADR 0026) applied
--               to live on 2026-12-19 00:45 GMT (migrations/2026-12-web-customer-contact.sql part E) and compared with the live body.
--               2026-12-11: all three functions applied and compared with the live bodies.
--               The overnight delivery-notes stopgap was ended the same morning (Ordelo orders: kitchen note only; the rider
--               job card shows the delivery instructions, ordelo/rider_messaging/job_card.py rider_note).
-- OBJECTS       fn     restaurant_owns_customer(p_storefront text) -> boolean
--                   True only for a direct storefront.
--               fn     outward_postcode(p_postcode text) -> text
--                   Return the normalized outward postcode or NULL.
--               fn     restaurant_customer_disclosure(p_order_number varchar) -> jsonb
--                   Return the restaurant-safe customer fields for one order; missing orders fail closed.
-- REQUIRES      ordering/food_order_additions.sql (food_order.kitchen_note)
--               restaurant-agents: food_order
--               core/customer_master.sql
--               delivery/delivery_summary.sql
--               takeaway/takeaway_summary.sql
-- HOW TO RUN    Apply the REQUIRES objects first, then run this whole file in the Supabase SQL editor.
--               Safe to rerun: CREATE OR REPLACE, REVOKE and GRANT.
-- SIDE EFFECTS  None when applied; calls read order, customer and summary data.
-- HOW IT FITS   ADR 0022: only a direct storefront owns the customer. The order's recipient joins the customer
--               snapshot; delivery_summary supplies the existing direct-delivery address, phone and name.
--               Ordelo orders expose only the delivery outward postcode (as customer_label and outward_postcode) and the kitchen
--               note: no name, no W-id (ADR 0026). The customer's contact is released only by the audited reveal
--               (restaurant_admin/customer_contact_reveal.sql).
-- LIFECYCLE     Missing orders and unknown or NULL storefronts fail closed as Ordelo-owned.
-- CALLED BY     t_receipt_snapshot (restaurant_admin/restaurant_ready_adjust_notices.sql)
--               v_admin_orders (admin_dashboard/v_admin_orders.sql)
--               python    utils_common/order_management/customer_disclosure.py: restaurant_customer_disclosure(), used by
--                         utils_common/waba_utils/wa_senders.py (WhatsApp kitchen receipts, Ready callback),
--                         utils_common/order_management/food_order_reciept.py (restaurant receipt text),
--                         utils_common/order_management/food_order_pymodel.py (capture / payment-intent payload notes),
--                         utils_common/payment_ms/payment.py (collection payment and print payload notes)
-- PYTHON MODEL  utils_common/order_management/customer_disclosure.py CustomerDisclosure
-- SECURITY      SECURITY DEFINER disclosure with fixed search_path; all functions are executable only by service_role.
-- TESTS         tests/sql/test_restaurant_customer_disclosure_sql.py
-- GOTCHAS       W-id customer_master rows are per checkout order. Kitchen notes are not scrubbed for personal data.
--               Before the web customer contact change the Ordelo label was 'name-or-W-id · outward'. Callers that print
--               customer_label now get 'BR6' or nothing for Ordelo orders (kitchen receipts, /manage 'Customer' column).
--               Apply the column before creating this SQL function and before deploying callers.
-- SEE ALSO      restaurant_admin/customer_contact_reveal.sql (the audited reveal of name and phone)
--               ADR 0026 (restaurants see Ordelo customer contact only by an audited reveal)
--               ADR 0022(storefront decides who sees customer details; pending integration)
--               ordering/create_food_order_with_items.sql
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- function restaurant_owns_customer(p_storefront text) -> boolean
--   Only 'direct' is restaurant-owned. Reads and writes no tables.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_owns_customer (p_storefront text)
    RETURNS boolean
    LANGUAGE sql
    IMMUTABLE
    AS $$
    SELECT
        coalesce(p_storefront, '') = 'direct'
$$;

-- ---------------------------------------------------------------------------------------------
-- function outward_postcode(p_postcode text) -> text
--   Uppercase and trim; use the part before a space, or strip the final three characters from
--   an unspaced postcode of at least five characters. Blank and short unspaced input return NULL.
--   Reads and writes no tables.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.outward_postcode (p_postcode text)
    RETURNS text
    LANGUAGE sql
    IMMUTABLE
    AS $$
    SELECT
        CASE
        WHEN p.value IS NULL OR p.value = '' THEN
            NULL
        WHEN strpos(p.value, ' ') > 0 THEN
            NULLIF (split_part(p.value, ' ', 1), '')
        WHEN length(p.value) < 5 THEN
            NULL
        ELSE
            left(p.value, length(p.value) - 3)
        END
    FROM (
        SELECT
            upper(trim(p_postcode)) AS value) p
$$;

-- ---------------------------------------------------------------------------------------------
-- function restaurant_customer_disclosure(p_order_number varchar) -> jsonb
--   Return customer_owner, customer_label, outward_postcode, address, phone,
--   location_url_allowed, notes and ordelo_rider_line. Missing orders return an empty,
--   Ordelo-owned disclosure. Reads food_order, customer_master and both summary tables.
--   Ordelo-owned: customer_label is the outward delivery postcode ONLY (no name, no W-id; ADR 0026, plan D6); an Ordelo
--   collection has no outward postcode, so its label is NULL (no customer line). Direct orders are unchanged.
-- ---------------------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.restaurant_customer_disclosure (p_order_number varchar)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SECURITY DEFINER
    SET search_path = public
    AS $$
    WITH facts AS (
        SELECT
            f.order_number,
            public.restaurant_owns_customer (f.storefront) AS restaurant_owned,
            ds.order_number IS NOT NULL AS is_delivery,
            f.notes,
            f.kitchen_note,
            cm.postcode,
            ds.customer_name AS delivery_name,
            ds.customer_address,
            ds.customer_id AS delivery_phone,
            ts.customer_name AS takeaway_name
        FROM
            public.food_order f
            LEFT JOIN public.customer_master cm ON cm.cust_id = f.recipient
            LEFT JOIN public.delivery_summary ds ON ds.order_number = f.order_number
            LEFT JOIN public.takeaway_summary ts ON ts.order_number = f.order_number
        WHERE
            f.order_number = p_order_number
    ),
    projected AS (
        SELECT
            *,
            CASE WHEN is_delivery THEN
                public.outward_postcode (postcode)
            END AS outward
        FROM
            facts
    )
    SELECT
        coalesce((
                SELECT
                    jsonb_build_object(
                        'customer_owner', CASE WHEN restaurant_owned THEN 'restaurant' ELSE 'ordelo' END,
                        'customer_label', CASE WHEN restaurant_owned THEN
                            CASE WHEN is_delivery THEN delivery_name ELSE takeaway_name END
                        ELSE
                            outward
                        END,
                        'outward_postcode', CASE WHEN restaurant_owned THEN NULL ELSE outward END,
                        'address', CASE WHEN restaurant_owned AND is_delivery THEN customer_address ELSE NULL END,
                        'phone', CASE WHEN restaurant_owned AND is_delivery THEN delivery_phone ELSE NULL END,
                        'location_url_allowed', restaurant_owned,
                        'notes', CASE WHEN restaurant_owned THEN notes ELSE kitchen_note END,
                        'ordelo_rider_line', NOT restaurant_owned AND is_delivery)
                FROM
                    projected),
            jsonb_build_object(
                'customer_owner', 'ordelo',
                'customer_label', NULL,
                'outward_postcode', NULL,
                'address', NULL,
                'phone', NULL,
                'location_url_allowed', FALSE,
                'notes', NULL,
                'ordelo_rider_line', FALSE))
$$;

COMMENT ON FUNCTION public.restaurant_owns_customer (text) IS 'True only for a direct storefront.';

COMMENT ON FUNCTION public.outward_postcode (text) IS 'Return the normalized outward postcode or NULL.';

COMMENT ON FUNCTION public.restaurant_customer_disclosure (varchar) IS 'Return restaurant-safe customer fields according to storefront ownership.';

REVOKE ALL ON FUNCTION public.restaurant_owns_customer (text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.outward_postcode (text) FROM PUBLIC, anon, authenticated;

REVOKE ALL ON FUNCTION public.restaurant_customer_disclosure (varchar) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.restaurant_owns_customer (text) TO service_role;

GRANT EXECUTE ON FUNCTION public.outward_postcode (text) TO service_role;

GRANT EXECUTE ON FUNCTION public.restaurant_customer_disclosure (varchar) TO service_role;
