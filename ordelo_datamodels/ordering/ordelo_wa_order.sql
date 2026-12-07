-- =============================================================================================
-- ordelo_datamodels/ordering/ordelo_wa_order.sql
-- Ordelo WhatsApp Sales credit: one immutable row per order placed from a ?via=wa (Ordelo chat) basket.
-- =============================================================================================
-- LIVE CHECK    Applied to live 7 Dec 2026 (first-release pass, owner approved); unchanged since.
-- OBJECTS       table  ordelo_wa_order    order_number -> food_order; created_at. One row = Ordelo gets the order's
--                                         Sales credit (count and item gross) instead of the restaurant.
-- REQUIRES      food_order (restaurant-agents).
-- HOW TO RUN    Supabase SQL editor, whole file. Idempotent (CREATE TABLE IF NOT EXISTS, REVOKE/GRANT).
-- SIDE EFFECTS  none
-- HOW IT FITS   Chat link <storefront>/town?via=wa -> the storefront marks the basket (web_session_meta.utm
--                 'ordelo_wa_basket') -> web_checkout.create() inserts this row in the same transaction as the order
--                 -> admin_dashboard/ordelo_wa_sales.sql moves the credit from the restaurant's Sales to Ordelo's.
--               The restaurant still fulfils the order, keeps it on Orders and keeps its cut; payments are unchanged.
-- LIFECYCLE     inserted once at order creation, never updated; deleted only with its food_order (ON DELETE CASCADE).
--               Ordinary web orders that opt in to WhatsApp updates later (S5) never get a row.
-- CALLED BY     python    utils_common/web_ordering/web_checkout.py: create() (direct INSERT in the order transaction)
--               sql       admin_dashboard/ordelo_wa_sales.sql (views)
-- PYTHON MODEL  none
-- SECURITY      RLS on, no policies. Revoked from PUBLIC, anon, authenticated and service_role; service_role may SELECT
--                 only. The backend's direct Postgres role writes it.
-- TESTS         tests/sql/test_ordelo_wa_sql.py (exclusive credit, £20 fixture); tests/utils_common/web_ordering
-- GOTCHAS       Credit follows the basket marker only: historical orders are never inferred from URLs or subscriptions.
-- SEE ALSO      admin_dashboard/ordelo_wa_sales.sql; ordering/ordelo_wa_entry.sql; docs/ordelo-wa-operations.md
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_order (
    order_number text PRIMARY KEY REFERENCES public.food_order (order_number) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.ordelo_wa_order ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_order FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.ordelo_wa_order TO service_role;
