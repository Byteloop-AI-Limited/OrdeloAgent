-- =============================================================================================
-- DESCRIPTION   Immutable order credit for checkouts started through the Ordelo WhatsApp storefront link.
-- LIVE CHECK    Additive expansion. Apply before enabling attributed checkout.
-- OBJECTS       table ordelo_wa_order
-- DOMAIN        Sales attribution; never used as payment, fulfilment or customer authority.
-- PARAMETERS    order_number references the web order created in the same transaction.
-- RETURNS       One credit row per attributed order.
-- VALIDATION    The backend creates this row only for an attributed WEB checkout session.
-- TRIGGERS      none
-- CALLED BY     utils_common/web_ordering/web_checkout.py::create
-- PYTHON MODEL  none
-- SECURITY      RLS without public policies. Service role can read, with no UPDATE grant.
-- TESTS         tests/sql/test_ordelo_wa_sql.py
-- GOTCHAS       Historical orders are not inferred from URLs or subscriptions.
-- SEE ALSO      admin_dashboard/ordelo_wa_sales.sql
-- =============================================================================================
CREATE TABLE IF NOT EXISTS public.ordelo_wa_order (
    order_number text PRIMARY KEY REFERENCES public.food_order (order_number) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.ordelo_wa_order ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ordelo_wa_order FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.ordelo_wa_order TO service_role;
