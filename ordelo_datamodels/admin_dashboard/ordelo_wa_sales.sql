-- =============================================================================================
-- DESCRIPTION   Commercial credit from the existing dashboard cohort and item-gross definition.
-- LIVE CHECK    Apply after the Ordelo WhatsApp attribution table.
-- OBJECTS       views v_admin_sales_daily, v_admin_sales_monthly, v_ordelo_wa_sales_daily
-- DOMAIN        Restaurant Sales and platform-only Ordelo WhatsApp Sales.
-- PARAMETERS    None. API applies tenant scope and date/type filters.
-- RETURNS       Credited order count and gross; restaurant cut remains the operational amount.
-- VALIDATION    Credit goes to exactly one party. The attribution primary key prevents multiplication.
-- TRIGGERS      none
-- CALLED BY     restaurant-frontend app/api/{rest-admin/reports/sales,sys-admin/ordelo-wa-sales}/route.ts
-- PYTHON MODEL  none
-- SECURITY      Service role only. Platform API verifies the sys-admin session separately.
-- TESTS         tests/sql/test_ordelo_wa_sql.py
-- GOTCHAS       Existing v_admin_orders* views still serve operational Orders.
-- SEE ALSO      ordering/ordelo_wa_order.sql, admin_dashboard/v_admin_orders.sql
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
