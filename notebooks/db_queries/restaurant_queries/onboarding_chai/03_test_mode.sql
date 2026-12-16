-- Run after 02 and after chai_menu exists (menu_seed.sql). Switches CHAI from closed to test:
-- adds TEST3100 to chai_menu, puts the tester roster, 24-hour hours and city dummy in force, and moves the
-- shared test riders. Preferred: python -m ordelo_env plan|apply --to test CHAI (it also resets the caches).
-- Guard: switches only a restaurant that is still closed (onboarding); a live restaurant is left alone.
SELECT public.restaurant_set_mode(rest_ref,'test','[]'::jsonb,'chai-onboarding') AS result
FROM public.restaurant_master WHERE rest_ref='CHAI' AND mode='closed';
SELECT rest_ref,mode,city,cardinality(admins) AS admin_count FROM public.restaurant_master WHERE rest_ref='CHAI';
SELECT count(*) AS test_items FROM public.chai_menu WHERE title='TEST3100';
