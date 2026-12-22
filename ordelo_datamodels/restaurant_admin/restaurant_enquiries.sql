-- Restaurant partnership enquiries from the public Ordelo website.
-- LIVE CHECK    Local change only. Verify before rollout.
-- OBJECTS       restaurant_enquiries, restaurant_enquiry_recipients(), submit_restaurant_enquiry(text,jsonb)
-- REQUIRES      ordering/web_rate_limit.sql, notifications/ordelo_wa_support_case.sql
-- HOW TO RUN    Apply this file before deploying the authenticated web route.
-- SIDE EFFECTS  One rate counter and at most one enquiry per submission. No external calls.
-- HOW IT FITS   The frontend verifies Turnstile. OrdeloAgent validates and saves, then alerts Overwatch.
-- LIFECYCLE     No onboarding, membership, marketing opt-in or CRM state is created.
-- CALLED BY     utils_common/web_ordering/enquiries.py submit()
-- PYTHON MODEL  Enquiry
-- SECURITY      Service only. Contains contact details. No browser table access.
-- TESTS         tests/sql/test_restaurant_enquiries.py
-- GOTCHAS       Replays within 24 hours are acknowledged without sending another alert.
-- SEE ALSO      notifications/ordelo_wa_support_case.sql for the Overwatch recipient lookup.

CREATE TABLE IF NOT EXISTS public.restaurant_enquiries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at timestamptz NOT NULL DEFAULT now(),
    restaurant text NOT NULL,
    town text NOT NULL,
    postcode text NOT NULL,
    contact_name text NOT NULL,
    phone text NOT NULL,
    email text NOT NULL,
    message text NOT NULL DEFAULT ''
);
ALTER TABLE public.restaurant_enquiries ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.restaurant_enquiries FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON public.restaurant_enquiries TO service_role;
CREATE INDEX IF NOT EXISTS restaurant_enquiries_recent ON public.restaurant_enquiries (phone, created_at);

CREATE OR REPLACE FUNCTION public.submit_restaurant_enquiry(p_identity text, p_data jsonb)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
    n integer;
    ref uuid;
BEGIN
    INSERT INTO public.web_rate_limit (identity_hash, window_start)
    VALUES ('enquiry:' || p_identity, date_trunc('hour', now()))
    ON CONFLICT (identity_hash, window_start) DO UPDATE
        SET attempts = web_rate_limit.attempts + 1 RETURNING attempts INTO n;
    IF n > 5 THEN
        RETURN jsonb_build_object('result', 'limited');
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('enquiry:' || (p_data->>'phone'), 0));
    IF EXISTS (
        SELECT FROM public.restaurant_enquiries
        WHERE phone = p_data->>'phone' AND postcode = p_data->>'postcode'
          AND lower(restaurant) = lower(p_data->>'restaurant')
          AND created_at > now() - interval '24 hours'
    ) THEN
        RETURN jsonb_build_object('result', 'duplicate');
    END IF;
    INSERT INTO public.restaurant_enquiries (restaurant, town, postcode, contact_name, phone, email, message)
    VALUES (p_data->>'restaurant', p_data->>'town', p_data->>'postcode', p_data->>'name',
            p_data->>'phone', p_data->>'email', coalesce(p_data->>'message', ''))
    RETURNING id INTO ref;
    RETURN jsonb_build_object('result', 'saved', 'id', ref);
END;
$$;
REVOKE ALL ON FUNCTION public.submit_restaurant_enquiry(text,jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.submit_restaurant_enquiry(text,jsonb) TO service_role;

-- The shared helper is owner-only. Expose only eligible chat IDs, never administrator records.
CREATE OR REPLACE FUNCTION public.restaurant_enquiry_recipients()
RETURNS TABLE(tcid bigint) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT r.tcid FROM public.ordelo_wa_support_recipients() AS r
$$;
REVOKE ALL ON FUNCTION public.restaurant_enquiry_recipients() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.restaurant_enquiry_recipients() TO service_role;
