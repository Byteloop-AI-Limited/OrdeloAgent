-- =============================================================================================
-- ordelo_datamodels/admin_dashboard/ordelo_wa_sales.sql
-- Sales views with exclusive credit: an Ordelo WhatsApp order counts for Ordelo, not for the restaurant that fulfilled it.
-- =============================================================================================
-- LIVE CHECK    Applied to live 7 Dec 2026 (first-release pass, owner approved); unchanged since.
-- OBJECTS       view   v_admin_sales_daily     restaurant Sales per day/type: count and gross exclude credited orders;
--                                              your_cut still includes them (the restaurant keeps its cut).
--               view   v_admin_sales_monthly   the same, rolled up by month.
--               view   v_ordelo_wa_sales_daily platform-only Ordelo WhatsApp Sales per day/type (count, gross).
-- REQUIRES      admin_dashboard/v_admin_orders.sql, ordering/ordelo_wa_order.sql.
-- HOW TO RUN    Supabase SQL editor, whole file, after ordering/ordelo_wa_order.sql. Idempotent (CREATE OR REPLACE VIEW).
-- SIDE EFFECTS  Replaces the restaurant Sales views (same columns; this file is now their owner).
-- HOW IT FITS   Same cohort, filters and item-gross definition as v_admin_orders. Example: a £20 STRK order placed
--                 from the Ordelo chat gives STRK Sales 0 / £0 (cut unchanged) and Ordelo Sales 1 / £20, while
--                 STRK Orders (v_admin_orders*) still shows 1 fulfilled order / £20.
-- LIFECYCLE     views only; no stored rows.
-- CALLED BY     restaurant-frontend app/api/rest-admin/reports/sales/route.ts -> v_admin_sales_daily, v_admin_sales_monthly
--               restaurant-frontend app/api/sys-admin/ordelo-wa-sales/route.ts -> v_ordelo_wa_sales_daily
-- PYTHON MODEL  none
-- SECURITY      Revoked from PUBLIC, anon, authenticated; service_role SELECT. The rest-admin API applies tenant scope;
--                 the sys-admin API checks the platform session before reading Ordelo Sales.
-- TESTS         tests/sql/test_ordelo_wa_sql.py (exclusive credit)
-- GOTCHAS       Operational Orders (v_admin_orders*) are unchanged. Credit goes to exactly one party; the
--                 ordelo_wa_order primary key prevents double counting.
-- SEE ALSO      ordering/ordelo_wa_order.sql; admin_dashboard/v_admin_orders.sql
-- =============================================================================================
CREATE OR REPLACE VIEW public.v_admin_sales_daily AS
SELECT o.rest_ref, o.sort_day_local AS day, o.type,
       count(*) FILTER (WHERE w.order_number IS NULL) AS count,
       coalesce(sum(o.total_price) FILTER (WHERE w.order_number IS NULL), 0) AS gross,
       sum(o.rest_cost) AS your_cut
FROM public.v_admin_orders o
LEFT JOIN public.ordelo_wa_order w USING (order_number)
GROUP BY o.rest_ref, o.sort_day_local, o.type;

CREATE OR REPLACE VIEW public.v_admin_sales_monthly AS
SELECT rest_ref, date_trunc('month', day::timestamp)::date AS month, type,
       sum(count)::bigint AS count, sum(gross) AS gross, sum(your_cut) AS your_cut
FROM public.v_admin_sales_daily
GROUP BY rest_ref, date_trunc('month', day::timestamp)::date, type;

CREATE OR REPLACE VIEW public.v_ordelo_wa_sales_daily AS
SELECT o.sort_day_local AS day, o.type, count(*) AS count, sum(o.total_price) AS gross
FROM public.v_admin_orders o
JOIN public.ordelo_wa_order w USING (order_number)
GROUP BY o.sort_day_local, o.type;

REVOKE ALL ON public.v_admin_sales_daily, public.v_admin_sales_monthly, public.v_ordelo_wa_sales_daily
    FROM PUBLIC, anon, authenticated;
GRANT SELECT ON public.v_admin_sales_daily, public.v_admin_sales_monthly, public.v_ordelo_wa_sales_daily
    TO service_role;
