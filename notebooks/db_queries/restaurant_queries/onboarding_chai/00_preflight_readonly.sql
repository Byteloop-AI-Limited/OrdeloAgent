-- Read only; resolve collisions and inspect membership without exposing phone numbers.
SELECT rest_ref, rest_id FROM public.restaurant_master WHERE rest_ref='CHAI' OR rest_id='CHAI01';
SELECT count(*) AS strk_regular_members FROM public.restaurant_admin_membership WHERE rest_ref='STRK' AND removed_at IS NULL;
SELECT count(*) AS global_testers FROM public.restaurant_admin WHERE is_tester;
SELECT config_key, config_value FROM public.ordelo_config WHERE config_key LIKE 'CHAI\_%' ESCAPE '\' OR config_key LIKE 'STRK\_%' ESCAPE '\' ORDER BY config_key;
SELECT to_regclass('public.chai_menu') AS existing_menu;
