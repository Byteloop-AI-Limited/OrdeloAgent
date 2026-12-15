-- Optional test smoke; inspect RPC result before continuing.
SELECT public.restaurant_set_mode('CHAI','test','[]'::jsonb,'chai-onboarding') AS result;
SELECT rest_ref,mode,city,cardinality(admins) AS admin_count FROM public.restaurant_master WHERE rest_ref='CHAI';
SELECT count(*) AS test_items FROM public.chai_menu WHERE title='TEST3100';
