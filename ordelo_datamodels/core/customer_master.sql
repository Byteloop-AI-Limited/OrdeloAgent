-- =============================================================================================
-- ordelo_datamodels/core/customer_master.sql
-- One row per customer: id (phone or web W-key), name, checkout contact phone and delivery address with coordinates.
-- =============================================================================================
-- LIVE CHECK    matches the live database (2026-12-19): cust_phone, its CHECK, RLS, the grants and policy customer_master_anon_non_web
--               and the comments were applied to live on 2026-12-19 00:45 GMT (migrations/2026-12-web-customer-contact.sql part B, stage 1 of
--               plans/web-customer-contact/plan.md) and compared with the live catalogue afterwards.
--               The columns and primary key below matched the live database on 2026-10-16.
-- OBJECTS       table  customer_master
--                   Customer identity, checkout contact phone and address. cust_id is a phone number (WhatsApp) or a W-key (web; one per order).
--               alter  customer_master ADD COLUMN cust_phone (+ CHECK customer_master_cust_phone_check)
--               alter  customer_master ENABLE ROW LEVEL SECURITY (+ policy customer_master_anon_non_web FOR ALL TO anon)
--                   Stage-1 fallback: the anon key reaches only rows whose cust_id does not start with 'W'.
-- REQUIRES      none
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE / DROP ... IF EXISTS.
--               Apply the REQUIRES files first. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  ADD COLUMN cust_phone is nullable and rewrites nothing. ENABLE ROW LEVEL SECURITY and the REVOKEs change who
--               can read the table: see SECURITY. Existing rows keep NULL cust_phone (no backfill).
-- HOW IT FITS   init_delivery() and init_takeaway() read the customer's name and address from here to build the order summary.
--                 WhatsApp customers are keyed by phone; web checkout creates a fresh 'W...' key per order
--                 (utils_common/web_ordering/web_checkout.py) so each order keeps the address it was placed with.
--                 cust_rest_map links a customer to the restaurants they consented to.
--                 Web checkout also stores the customer's contact here (ADR 0025): the name in cust_name and the phone, as digits-only
--                 E.164, in cust_phone. The W-id stays the key. Readers of the contact use ordering/customer_contact.sql
--                 (order_customer_contact), never this table directly.
-- LIFECYCLE     Upserted by the customer address flows (watomation/routers/customer_hooks.py, WhatsApp flows) and by web checkout.
--               cust_phone is written only by web checkout. Retention of the per-order contact is decided separately
--               (plans/web-customer-contact/plan.md §5.3).
-- CALLED BY     customer_master:
--                 sql       init_delivery(), init_takeaway(), insert_delivery_detail()
--                 sql       order_customer_contact() (ordering/customer_contact.sql), restaurant_customer_disclosure(), ordelo_wa_order_event_claim()
--                 python    utils_common/order_management/food_order_pymodel.py: FoodOrder.update_final_order_value_in_db()
--                 python    utils_common/web_ordering/web_checkout.py: create()
--                 python    watomation/routers/customer_hooks.py: create_or_update_customer(), update_address()
--                 python    watomation/routers/order_hooks.py: capture_address()
--                 r-agents  restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/rest_agent/agents/delivery.py
--                 r-agents  restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/ordelo_service/datamodels/customer_master_pymodel.py
--                 r-agents  restaurant-agents/packages/restaurant-agent-runtime/src/restaurant_agent_runtime/services/ordelo_service/ordelo_service.py
--                 r-agents  restaurant-agents/tests/legacy_contract/rest_agent/test_delivery_agent.py
--                 r-agents  restaurant-agents/tests/services/ordelo_service/test_datamodels.py
--                 elai      the live ELAS app (App Runner elas-agg) reads and writes it with the ANON key
-- PYTHON MODEL  ordelo_datamodels/customer_master_pymodel.py CustomerMaster
-- SECURITY      customer_master: RLS ON (stage-1 FALLBACK, plan §5.1). authenticated: no access (REVOKE ALL). anon: keeps
--               SELECT/INSERT/UPDATE/DELETE but only through policy customer_master_anon_non_web (USING and WITH CHECK
--               cust_id !~ '^W'), so the live ELAS app, which still uses the anon key, keeps working on WhatsApp rows while every
--               web (W-id) row, which holds the checkout contact, is invisible and unwritable to anon. TRUNCATE, REFERENCES and
--               TRIGGER are revoked from anon (TRUNCATE ignores RLS). service_role and postgres bypass RLS.
--               The full REVOKE from anon follows the ELAS move to the service key (docs/to-do.md).
--               SECURITY INVOKER readers called as anon see no W rows now: init_delivery(), init_takeaway() (both executable by
--               PUBLIC; the backend calls them with the service key or as postgres) and insert_delivery_detail() (orphan file).
--               The SECURITY DEFINER readers (restaurant_customer_disclosure, order_customer_contact, ordelo_wa_order_event_claim,
--               the profile RPCs) are unaffected.
-- TESTS         tests/sql/test_customer_master_sql.py
--               tests/ordelo_datamodels/test_master_pymodels.py
--               tests/utils_common/order_management/test_food_order_pymodel.py
--               tests/watomation/routers/test_customer_hooks.py
--               tests/watomation/routers/test_order_hooks.py
--               tests/watomation/test_customer_notification_contracts.py
-- GOTCHAS       cust_phone is checkout contact data. It is never a customer key and is never copied from a WhatsApp wa_id: a WhatsApp
--               key is opaque (Meta business-scoped user IDs). Only order_customer_contact() decides which phone may be used.
--               The policy tests the key's first letter, not the channel: any future non-W key starting with 'W' would be hidden.
--               When the full revoke lands, DROP POLICY customer_master_anon_non_web and REVOKE ALL FROM anon in this file.
--               ADD CONSTRAINT has no IF NOT EXISTS: the DO block checks pg_constraint first.
-- SEE ALSO      core/cust_rest_map.sql
--               delivery/init_delivery.sql
--               ordering/customer_contact.sql
--               docs/web-ordering-playground.md (identity)
--               docs/adr/0025-web-checkout-captures-customer-contact-and-the-w-id-stays-the-key.md
-- =============================================================================================

-- ---------------------------------------------------------------------------------------------
-- table customer_master
--   Customer identity, checkout contact phone and address. cust_id is a phone number (WhatsApp) or a W-key (web; one per order).
-- ---------------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.customer_master (
    cust_id character varying(12) NOT NULL,
    cust_name text,
    cust_email text,
    house_number text,
    building_name text,
    street_name text,
    city text,
    postcode text,
    lat double precision,
    lon double precision,
    dt date NOT NULL DEFAULT CURRENT_DATE,
    dtts timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT customer_master_pkey PRIMARY KEY (cust_id)
);

-- The checkout contact phone: digits-only E.164 (no '+'), set by web checkout only. NULL for every existing row.
ALTER TABLE public.customer_master
    ADD COLUMN IF NOT EXISTS cust_phone text;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT
            1
        FROM
            pg_constraint
        WHERE
            conrelid = 'public.customer_master'::regclass
            AND conname = 'customer_master_cust_phone_check') THEN
        ALTER TABLE public.customer_master
            ADD CONSTRAINT customer_master_cust_phone_check CHECK (cust_phone ~ '^[1-9][0-9]{6,14}$');
    END IF;
END
$$;

-- ---------------------------------------------------------------------------------------------
-- Access (stage-1 fallback, plans/web-customer-contact/plan.md §5.1 and §8.1)
--   RLS on. authenticated gets nothing. anon keeps its table grants but one policy limits it to non-web rows.
--   Explicit grants make the intended anon rights independent of Supabase's default privileges.
-- ---------------------------------------------------------------------------------------------
ALTER TABLE public.customer_master ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.customer_master FROM PUBLIC, authenticated;

REVOKE TRUNCATE, REFERENCES, TRIGGER ON public.customer_master FROM anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON public.customer_master TO anon;

DROP POLICY IF EXISTS customer_master_anon_non_web ON public.customer_master;

CREATE POLICY customer_master_anon_non_web ON public.customer_master
    FOR ALL TO anon
        USING (cust_id !~ '^W')
        WITH CHECK (cust_id !~ '^W');

-- ---------------------------------------------------------------------------------------------
-- Database comments (COMMENT ON): the one-line descriptions above, stored in the catalogue so Supabase Studio
-- shows them. Applied to live with the rest of this file on 2026-12-19 (stage 1 of plans/web-customer-contact/plan.md).
-- ---------------------------------------------------------------------------------------------
COMMENT ON TABLE public.customer_master IS 'Customer identity, checkout contact phone and address. cust_id is the customer key (a WhatsApp number or a web W-id, one per order); cust_phone is the checkout contact phone.';

COMMENT ON COLUMN public.customer_master.cust_phone IS 'Checkout contact phone, digits-only E.164 (no +). Set by web checkout only; never copied from a WhatsApp wa_id. Read through order_customer_contact().';

COMMENT ON POLICY customer_master_anon_non_web ON public.customer_master IS 'Stage-1 fallback: anon reaches only non-web rows (cust_id not starting with W) until ELAS uses the service key.';
