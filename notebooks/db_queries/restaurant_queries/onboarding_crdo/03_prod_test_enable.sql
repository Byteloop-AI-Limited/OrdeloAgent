-- Worked example: CRDO is already live. A new restaurant starts closed; after crdo_menu exists,
-- switch closed to test. This adds TEST3100, projects testers, 24-hour hours and city dummy,
-- and moves the shared test riders. Obtain approval before changing an existing restaurant.
-- Preferred: python -m ordelo_env plan --to test CRDO
--            python -m ordelo_env apply --to test CRDO
-- Guard: switches only a restaurant that is still closed (onboarding); a live restaurant is left alone.
SELECT public.restaurant_set_mode(rest_ref,'test','[]'::jsonb,'crdo-onboarding') AS result
FROM public.restaurant_master WHERE rest_ref='CRDO' AND mode='closed';
SELECT rest_ref,mode,city,cardinality(admins) AS admin_count FROM public.restaurant_master WHERE rest_ref='CRDO';
SELECT count(*) AS test_items FROM public.crdo_menu WHERE title='TEST3100';
-- Every test basket needs the exact TEST3100 item; ordinary accepted baskets use live payment.
SELECT fo.order_number, fo.origin_channel, fo.payment_mode, fo.order_dtts,
       EXISTS (SELECT 1 FROM public.order_item oi WHERE oi.order_id = fo.order_id AND oi.product_name = 'TEST3100') AS has_test_item
FROM public.food_order fo WHERE fo.order_number LIKE 'CRDO-%'
ORDER BY fo.order_dtts DESC LIMIT 20;
